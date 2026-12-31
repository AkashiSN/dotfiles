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


def clip(path, rate, seconds, audio=True, extra=()):
    """1 秒ごと（24 コマごと）に白く光り、同時に鳴る動画"""
    period = "1.001" if "1001" in rate else "1"
    cmd = ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
           f"testsrc2=s=1280x720:r={rate}:d={seconds},drawbox=c=black:t=fill,"
           f"drawbox=c=white:t=fill:enable='lt(mod(n,{24 if rate.startswith('24') else 30}),2)'"]
    if audio:
        cmd += ["-f", "lavfi", "-i",
                f"aevalsrc='0.5*sin(6283*t)*lt(mod(t,{period}),0.08)':s=48000:d={seconds}", "-c:a", "pcm_s16le"]
    run(*cmd, "-c:v", "prores_ks", "-profile:v", "0", *extra, path)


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


def test_gop_is_short_enough(film):
    """NTSC の DVD の GOP は 36 フィールドまで"""
    data = vob(film).read_bytes()
    assert data.count(b"\x00\x00\x01\xb8") >= 240 / 14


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
