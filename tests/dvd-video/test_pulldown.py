"""dvd-video の 24p のソフトプルダウン（RFF / TFF の目印）を、できた ISO の中身で確かめる。"""
import json
import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / "dot_local/bin/executable_dvd-video"
LIB = ROOT / "dot_local/libexec/dvd-video"


def run(*cmd, **kw):
    return subprocess.run([str(c) for c in cmd], check=True, capture_output=True, text=True, **kw).stdout


def clip(path, rate, seconds, audio=True, cuts=False, late=0):
    """1 秒ごと（24 コマごと）に白く光り、同時に鳴る動画"""
    period = "1.001" if "1001" in rate else "1"
    # cuts は、画面の上半分の絵柄を 31 コマごとに切り替える
    picture = "drawbox=c=black:t=fill,"
    if cuts:
        picture += "geq=lum='if(lt(Y,H/2),if(mod(floor(N/31),2),mod(X*7+Y*3,200),mod(X*3+Y*11,120)),16)':cb=128:cr=128,"
    cmd = ["ffmpeg", "-v", "error", "-y", *(["-itsoffset", str(late * 1001 / 24000)] if late else []), "-f", "lavfi", "-i",
           f"testsrc2=s=640x360:r={rate}:d={seconds},{picture}"
           f"drawbox=c=white:t=fill:enable='lt(mod(n,{24 if rate.startswith('24') else 30}),2)'"]
    if audio:
        cmd += ["-f", "lavfi", "-i",
                f"aevalsrc='0.5*sin(6283*t)*lt(mod(t,{period}),0.08)':s=48000:d={seconds}", "-c:a", "pcm_s16le"]
    run(*cmd, "-c:v", "prores_ks", "-profile:v", "0", path)


@pytest.fixture(scope="module")
def make(tmp_path_factory):
    """本物の make を、配布したときと同じ置き方で動かす"""
    base = tmp_path_factory.mktemp("dvd")
    (base / "bin").mkdir()
    (base / "libexec/dvd-video").mkdir(parents=True)
    (base / "bin/dvd-video").symlink_to(TOOL)
    for f in LIB.iterdir():
        if f.is_file():
            (base / "libexec/dvd-video" / f.name.removeprefix("executable_")).symlink_to(f)
    tool = base / "bin/dvd-video-copy"
    tool.write_text(TOOL.read_text())

    def go(name, *args, **kw):
        src = base / f"{name}.mov"
        clip(src, *args, **kw)
        run("bash", tool, "make", src, "-o", base / f"{name}.iso", "--keep")
        return base / f"{name}.work"
    return go


def vob(work):
    return work / "DVD/VIDEO_TS/VTS_01_1.VOB"


def frames(path):
    out = run("ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
              "frame=pts,repeat_pict,top_field_first,interlaced_frame", "-of", "json", path)
    return json.loads(out)["frames"]


def onsets(path):
    """白く光り始める時刻と、鳴り始める時刻（秒）"""
    p = subprocess.run(["ffmpeg", "-hide_banner", "-i", str(path), "-vf", "negate,blackdetect=d=0.03:pix_th=0.2",
                        "-af", "silencedetect=n=-30dB:d=0.3", "-f", "null", "-"], capture_output=True, text=True).stderr
    return ([float(x) for x in re.findall(r"black_start:([\d.]+)", p)],
            [float(x) for x in re.findall(r"silence_end: ([\d.]+)", p)])


@pytest.fixture(scope="module")
def film(make):
    return make("film", "24000/1001", 10)


def test_flags_follow_the_2_3_pattern(film):
    fr = frames(vob(film))
    assert len(fr) in (239, 240)  # 24 コマのまま入っている（30 コマに増やしていない）
    want = [(1, 1), (0, 0), (0, 1), (1, 0)]  # (TFF, RFF)
    assert [(f["top_field_first"], int(f["repeat_pict"] > 0)) for f in fr] == [want[i % 4] for i in range(len(fr))]
    assert not any(f["interlaced_frame"] for f in fr)


def test_times_follow_the_fields(film):
    """3 フィールドのコマは 4504.5、2 フィールドのコマは 3003（90kHz）だけ表示する。

    1 つのパケットで 2 つ目に始まるコマの時刻は省かれる（プログラムストリームの決まり）ので、書かれているものを見る。
    """
    for name in ("movie.mpg", "DVD/VIDEO_TS/VTS_01_1.VOB"):
        out = run("ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=pts", "-of", "csv=p=0",
                  film / name)
        pts = sorted(int(p) for p in out.replace(",", "").split() if p != "N/A")
        schedule = [pts[0] + (5 * i + 1) // 2 * 1501.5 for i in range(240)]
        assert len(pts) > 180
        assert all(min(abs(p - s) for s in schedule) <= 1 for p in pts)


def test_sequence_says_29_97(film):
    data = vob(film).read_bytes()
    heads = [data[m.start() + 4:m.start() + 8] for m in re.finditer(rb"\x00\x00\x01\xb3", data)]
    heads = [h.hex() for h in heads if h[:3] == b"\x2d\x01\xe0"]  # 720x480。ほかは、データの中の偶然の並び
    assert len(heads) >= 18 and set(heads) == {"2d01e034"}  # 16:9（3）、29.97（4）


def test_every_gop_starts_with_a_time(film):
    """GOP の先頭のコマには、必ず表示時刻が付いている"""
    out = run("ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=pts,dts,flags",
              "-of", "json", vob(film))
    keys = [p for p in json.loads(out)["packets"] if "K" in p["flags"]]
    assert len(keys) >= 18 and all("pts" in p and "dts" in p for p in keys)


def test_sound_stays_in_sync(film):
    light, sound = onsets(vob(film))
    pairs = [(a, min(sound, key=lambda s: abs(s - a))) for a in light if a > 0.5]
    assert len(pairs) >= 8
    assert max(abs(a - b) for a, b in pairs) < 0.045


def test_dvdauthor_is_quiet(film):
    log = (film / "dvdauthor.log").read_text()
    assert not re.search(r"WARN|ERR", log), log[-2000:]


def pictures(work):
    """映像のヘッダーを自前で読み、(GOP の時刻の 25 ビット, [(表示順の番号, TFF, RFF)]) を GOP ごとに返す"""
    es = work / "check.m2v"
    run("ffmpeg", "-v", "error", "-y", "-i", vob(work), "-map", "0:v:0", "-c", "copy", "-f", "mpeg2video", es)
    data, gops = es.read_bytes(), []
    for m in re.finditer(rb"\x00\x00\x01([\x00\xb3\xb5\xb8])", data):
        b = data[m.end():m.end() + 8]
        if m[1] == b"\xb8":
            gops.append((int.from_bytes(b[:4], "big") >> 7, []))
        elif m[1] == b"\x00":
            number = b[0] << 2 | b[1] >> 6
        elif m[1] == b"\xb3":
            assert (b[6] & 31) << 5 | b[7] >> 3 == 112  # 書かれたバッファの大きさは DVD の上限（1,835,008 ビット）
        elif b[0] >> 4 == 8:
            gops[-1][1].append((number, b[3] >> 7, b[3] >> 1 & 1))
    return gops


def check_structure(work):
    """フィールドの上下が最後まで交互に続き、GOP の時刻と長さが合っているか"""
    fields = 0
    for code, pics in pictures(work):
        assert [n for n, _, _ in sorted(pics)] == list(range(len(pics)))
        frame = fields // 2
        s = frame // 30
        assert (code >> 19 & 31, code >> 13 & 63, code >> 6 & 63, code & 63) == (s // 3600, s // 60 % 60, s % 60, frame % 30)
        start = fields
        for _, tff, rff in sorted(pics):
            assert tff == (fields % 2 == 0)
            fields += 2 + rff
        assert fields - start <= 36  # NTSC の DVD の GOP の上限
    return fields


def test_structure(film):
    assert check_structure(film) in range(597, 602)


def test_long_clip_with_scene_cuts(make):
    """場面の切り替わりで GOP の長さが 4 の倍数でなくなっても、目印・時刻・音が 1 分先まで合う"""
    work = make("cuts", "24000/1001", 70, cuts=True)
    assert check_structure(work) > 4100
    assert any(len(p) % 4 for _, p in pictures(work)[:-1])
    light, sound = onsets(vob(work))
    pairs = [(a, min(sound, key=lambda s: abs(s - a))) for a in light if a > 0.5]
    assert len(pairs) >= 60
    assert max(abs(a - b) for a, b in pairs) < 0.045


def test_video_that_starts_late(make):
    """映像が音声より 2 コマ遅れて始まる動画"""
    work = make("late", "24000/1001", 5, late=2)
    check_structure(work)
    light, sound = onsets(vob(work))
    pairs = [(a, min(sound, key=lambda s: abs(s - a))) for a in light if a > 0.5]
    # 元の動画で、光が音より 2 コマ（83ms）遅い
    assert len(pairs) >= 3 and all(abs(a - b - 0.083) < 0.045 for a, b in pairs)


@pytest.mark.parametrize("n", [1, 2, 3, 5])
def test_very_short(make, n):
    check_structure(make(f"short{n}", "24000/1001", n * 1001 / 24000))


def test_old_ffmpeg_is_refused_with_a_reason(tmp_path):
    """setts に prescale が無い ffmpeg では、変換を始める前に止まる"""
    src = tmp_path / "a.mov"
    clip(src, "24000/1001", 1)
    # スクリプトは PATH の先頭に Homebrew などを足すので、関数で置き換える
    code = "ffmpeg() { [[ $* == *bsf=setts* ]] || exit 99; }; export -f ffmpeg; exec bash \"$@\""
    p = subprocess.run(["bash", "-c", code, "x", str(TOOL), "make", str(src)], capture_output=True, text=True,
                       env={**os.environ, "DVD_CHECK_ISO": str(LIB / "executable_check-iso.py")})
    assert p.returncode == 1 and "ffmpeg が古く" in p.stderr


def test_no_audio(make):
    work = make("mute", "24000/1001", 3, audio=False)
    assert sum(f["repeat_pict"] > 0 for f in frames(vob(work))) >= 34


def test_exactly_24(make):
    work = make("just24", "24", 5)
    fr = frames(vob(work))
    assert [f["top_field_first"] for f in fr[:8]] == [1, 0, 0, 1] * 2
    assert 118 <= len(fr) <= 121


def test_30p_is_unchanged(make):
    work = make("video", "30000/1001", 3)
    fr = frames(vob(work))
    assert len(fr) in (89, 90)
    assert not any(f["repeat_pict"] for f in fr)


def test_not_a_progressive_24p_stream_is_refused(tmp_path):
    bad = tmp_path / "v.mpg"
    run("ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=720x480:r=30000/1001:d=1", "-c:v", "mpeg2video", "-f", "dvd", bad)
    before = bad.read_bytes()
    p = subprocess.run(["python3", "-I", LIB / "executable_pulldown.py", bad], capture_output=True, text=True)
    assert p.returncode == 1 and "24" in p.stderr
    assert bad.read_bytes() == before


def test_headers_split_across_packets(tmp_path):
    """ヘッダーがパケットのどこで分かれても、同じ目印が付く"""
    es, ps = tmp_path / "v.m2v", tmp_path / "v.mpg"
    run("ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=720x480:r=24000/1001:d=1", "-c:v", "mpeg2video",
        "-g", "12", "-bf", "2", es)
    data = es.read_bytes()

    def patched(size):
        out = b""
        for i in range(0, len(data), size):
            body = data[i:i + size]
            out += b"\0\0\1\xe0" + (len(body) + 3).to_bytes(2, "big") + b"\x80\0\0" + body
        ps.write_bytes(out)
        run("python3", "-I", LIB / "executable_pulldown.py", ps)
        got, p = b"", 0
        out = ps.read_bytes()
        while p < len(out):
            n = int.from_bytes(out[p + 4:p + 6], "big")
            got += out[p + 9:p + 6 + n]
            p += 6 + n
        return got

    whole = patched(60000)
    assert whole != data and len(whole) == len(data)
    assert all(patched(n) == whole for n in (7, 11, 13, 2025))


def test_headers_split_across_chunks(tmp_path):
    """まとめて読む大きさの境目でも、ヘッダーを落とさず、二重にも数えない"""
    src, a = tmp_path / "a.mpg", tmp_path / "b.mpg"
    run("ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=720x480:r=24000/1001:d=2", "-c:v", "mpeg2video",
        "-g", "12", "-bf", "2", "-f", "dvd", src)
    code = (LIB / "executable_pulldown.py").read_text()
    results = set()
    for chunk in ("8 << 20", "50", "1000", "4099"):
        a.write_bytes(src.read_bytes())
        prog = tmp_path / "p.py"
        prog.write_text(code.replace("CHUNK = 8 << 20", f"CHUNK = {chunk}"))
        run("python3", "-I", prog, a)
        results.add(a.read_bytes())
    assert len(results) == 1


def test_cut_file_is_refused_unchanged(tmp_path):
    bad = tmp_path / "v.mpg"
    run("ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=720x480:r=24000/1001:d=1", "-c:v", "mpeg2video",
        "-f", "dvd", bad)
    bad.write_bytes(bad.read_bytes()[:-3000])
    before = bad.read_bytes()
    p = subprocess.run(["python3", "-I", LIB / "executable_pulldown.py", bad], capture_output=True, text=True)
    assert p.returncode == 1 and "Traceback" not in p.stderr
    assert bad.read_bytes() == before
