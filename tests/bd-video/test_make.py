import array
import json
import os
import random
import re
import shutil
import struct
import subprocess

import pytest
import udf
from conftest import CHECK_ISO, ROOT

AC3_FRAME = 1536 / 48000


# ---------- 作ったものを読む ----------
def work_of(iso):
    return iso.with_suffix(".work")


def video_info(path):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_frames", "-show_streams",
         "-of", "json", str(path)],
        check=True, capture_output=True, text=True,
    ).stdout  # fmt: skip
    return json.loads(out)["streams"][0]


def sps(path):
    """v.264 の先頭の SPS を ffmpeg に読ませ、項目名から値を引ける関数にして返す。"""
    trace = subprocess.run(
        ["ffmpeg", "-v", "trace", "-i", str(path), "-c", "copy", "-frames:v", "1",
         "-bsf:v", "trace_headers", "-f", "null", "-"],
        check=True, capture_output=True, text=True,
    ).stderr  # fmt: skip
    return lambda name: int(re.search(rf"\b{re.escape(name)}\s+\S+ = (\d+)", trace).group(1))


def fps(path):
    """SPS に書かれた 1 秒あたりのフレーム数（分子, 分母）。固定であることも見る。"""
    field = sps(path)
    assert field("fixed_frame_rate_flag") == 1
    return field("time_scale") // 2, field("num_units_in_tick")


def hrd(path):
    """SPS に書かれた最大レートとバッファ（ビット）。"""
    field = sps(path)
    return (
        (field("bit_rate_value_minus1[0]") + 1) << (6 + field("bit_rate_scale")),
        (field("cpb_size_value_minus1[0]") + 1) << (4 + field("cpb_size_scale")),
    )


def frame_count(path):
    return int(video_info(path)["nb_read_frames"])


def pcm(path, *filters):
    """48kHz モノラルのサンプル列。"""
    af = ",".join([*filters, "aformat=sample_fmts=s16:channel_layouts=mono:sample_rates=48000"])
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(path), "-af", af, "-f", "s16le", "-"],
        check=True, capture_output=True,
    ).stdout  # fmt: skip
    return array.array("h", raw)


def peak(samples, start, end):
    return max(map(abs, samples[int(start * 48000) : int(end * 48000)]))


def onset(samples, threshold=1000):
    """しきい値を最初に超える時刻（秒）。"""
    return next(i for i, s in enumerate(samples) if abs(s) > threshold) / 48000


def pixels(path, at=0):
    """at 番目のフレームの RGB を、(x, y) で引ける関数にして返す。"""
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(path), "-vf", f"select=eq(n\\,{at})", "-frames:v", "1",
         "-pix_fmt", "rgb24", "-f", "rawvideo", "-"],
        check=True, capture_output=True,
    ).stdout  # fmt: skip
    assert len(raw) == 1920 * 1080 * 3
    return lambda x, y: tuple(raw[(y * 1920 + x) * 3 : (y * 1920 + x) * 3 + 3])


def is_black(rgb):
    return max(rgb) < 24


def slice_types(path):
    """AUD で区切ったフレームごとの、最初のスライスの nal_unit_type と、スライスの数。"""
    frames = []
    for m in re.finditer(rb"\x00\x00\x01(.)", path.read_bytes(), re.S):
        t = m.group(1)[0] & 0x1F
        if t == 9:
            frames.append([])
        elif t in (1, 5):
            frames[-1].append(t)
    return [(f[0], len(f)) for f in frames]


def chapters(work):
    meta = (work / "bd.meta").read_text()
    marks = re.search(r"--custom-chapters=(\S+)", meta).group(1).split(";")
    return [int(h) * 3600 + int(m) * 60 + float(s) for h, m, s in (x.split(":") for x in marks)]


def mpls_marks(iso):
    """ISO の中の 00000.mpls のチャプターの時刻（45kHz）。"""
    data = iso.read_bytes()
    head = data.index(b"MPLS0200")
    marks = head + struct.unpack_from(">I", data, head + 12)[0]
    count = struct.unpack_from(">H", data, marks + 4)[0]
    return [struct.unpack_from(">I", data, marks + 6 + 14 * i + 4)[0] for i in range(count)]


def video_pts(iso):
    """ISO の中の m2ts から、フレームごとの (PTS（90kHz）, IDR か) を取り出す。"""
    data = iso.read_bytes()
    # m2ts は 192 バイト単位で、5 バイト目が 0x47。32 個続く位置を先頭とみなす
    start = next(
        o for o in range(0, len(data) - 6144, 2048)
        if all(data[o + 192 * i + 4] == 0x47 for i in range(32))
    )  # fmt: skip
    frames = []
    for o in range(start, len(data) - 191, 192):
        p = data[o + 4 : o + 192]
        if p[0] != 0x47:
            break
        # 映像の PID で、中身のあるパケットだけを見る
        if (p[1] & 0x1F) << 8 | p[2] != 0x1011 or not p[3] & 0x10:
            continue
        payload = p[5 + p[4] :] if p[3] & 0x20 else p[4:]
        if p[1] & 0x40:
            t = payload[9:14]
            pts = (t[0] >> 1 & 7) << 30 | t[1] << 22 | t[2] >> 1 << 15 | t[3] << 7 | t[4] >> 1
            frames.append((pts, bytearray(payload[9 + payload[8] :])))
        else:
            frames[-1][1].extend(payload)

    def is_idr(es):
        types = (m.group(1)[0] & 0x1F for m in re.finditer(rb"\x00\x00\x01(.)", es, re.S))
        return next(t for t in types if t in (1, 5)) == 5

    return [(pts, is_idr(es)) for pts, es in frames]


def read_files(iso, *paths):
    with open(iso, "rb") as f:
        files = udf.Volume(f, iso.stat().st_size).files
        return [files[path].read() for path in paths]


def ts_packets(m2ts):
    """m2ts のパケットごとの (PID, PES の先頭か, PCR があるか, 中身)。"""
    for o in range(0, len(m2ts), 192):
        p = m2ts[o + 4 : o + 192]
        field = p[4] if p[3] & 0x20 else 0
        start = 4 + (1 + field if p[3] & 0x20 else 0)
        body = p[start:] if p[3] & 0x10 else b""
        yield (p[1] & 0x1F) << 8 | p[2], bool(p[1] & 0x40), bool(field and p[5] & 0x10), body


def label(work):
    return re.search(r"--label=(\S+)", (work / "bd.meta").read_text()).group(1)


def leftovers(folder):
    return sorted(p.name for p in folder.iterdir())


# ---------- 形式 ----------
def test_30p(iso_30p):
    v = work_of(iso_30p) / "v.264"
    info = video_info(v)
    assert (info["width"], info["height"]) == (1920, 1080)
    assert (info["profile"], info["level"], info["pix_fmt"]) == ("High", 41, "yuv420p")
    assert fps(v) == (30000, 1001)
    assert (info["color_primaries"], info["color_transfer"], info["color_space"]) == ("bt709",) * 3
    assert int(info["nb_read_frames"]) == 180 + 120

    field = sps(v)
    assert field("frame_mbs_only_flag") == 0
    assert field("nal_hrd_parameters_present_flag") == 1
    assert field("cbr_flag[0]") == 0
    assert hrd(v) == (30_000_000, 5_000_000)
    assert {n for _, n in slice_types(v)} == {4}


@pytest.mark.parametrize("name, limit", [("iso_30p", 30), ("iso_24p", 24)])
def test_gop_limit(request, name, limit):
    v = work_of(request.getfixturevalue(name)) / "v.264"
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "frame=pict_type", "-of", "csv=p=0", str(v)],
        check=True, capture_output=True, text=True,
    ).stdout  # fmt: skip
    types = [line.strip(",") for line in out.split()]
    heads = [i for i, t in enumerate(types) if t == "I"] + [len(types)]
    assert heads[0] == 0
    assert max(b - a for a, b in zip(heads, heads[1:])) <= limit


def test_ac3(iso_30p):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_name,sample_rate,channels,bit_rate",
         "-of", "json", str(work_of(iso_30p) / "a.ac3")],
        check=True, capture_output=True, text=True,
    ).stdout  # fmt: skip
    assert json.loads(out)["streams"] == [
        {"codec_name": "ac3", "sample_rate": "48000", "channels": 2, "bit_rate": "448000"}
    ]


def test_24p_native(iso_24p):
    v = work_of(iso_24p) / "v.264"
    info = video_info(v)
    assert fps(v) == (24000, 1001)
    assert int(info["nb_read_frames"]) == 72
    assert info["field_order"] == "progressive"


def test_24_exact(clip, run_make, tmp_path):
    src = clip("film.mov", rate="24", dur=10)
    out = tmp_path / "o.iso"
    r = run_make(src, "-o", out, "--keep")
    assert r.returncode == 0, r.stderr
    v = work_of(out) / "v.264"
    assert fps(v) == (24000, 1001)
    assert frame_count(v) == 240
    audio = pcm(work_of(out) / "a.ac3")
    assert len(audio) / 48000 == pytest.approx(10.01, abs=AC3_FRAME)
    # 音声も遅くなっているので、終わりの直前まで音がある
    assert peak(audio, 9.98, 10.0) > 1000


@pytest.mark.parametrize("rate, frames", [("60000/1001", 61), ("60", 60)])
def test_60p_to_60i(clip, run_make, tmp_path, rate, frames):
    # 1 フィールドごとに明るさが変わる絵。2 つのフィールドが別の時刻であることを見る
    num, _, den = rate.partition("/")
    dur = (frames - 0.25) * int(den or 1) / int(num)
    src = clip(
        "fast.mov", rate=rate, dur=dur, video="color=c=black",
        vf="geq=lum='if(mod(N,2),180,60)':cb=128:cr=128",
    )  # fmt: skip
    assert frame_count(src) == frames
    out = tmp_path / "o.iso"
    r = run_make(src, "-o", out, "--keep")
    assert r.returncode == 0, r.stderr
    assert "59.94i" in r.stderr
    v = work_of(out) / "v.264"
    info = video_info(v)
    assert info["field_order"] == "tt"
    assert fps(v) == (30000, 1001)
    assert int(info["nb_read_frames"]) == (frames + 1) // 2
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(v), "-vf", "separatefields", "-frames:v", "2",
         "-pix_fmt", "gray", "-f", "rawvideo", "-"],
        check=True, capture_output=True,
    ).stdout  # fmt: skip
    half = 1920 * 540
    top, bottom = (sum(raw[i : i + half : 997]) / len(raw[i : i + half : 997]) for i in (0, half))
    assert bottom - top > 80


# ---------- 多重化 ----------
ALL_ISOS = pytest.mark.parametrize("name", ["iso_30p", "iso_24p", "iso_60i"])


@ALL_ISOS
def test_pcr_pid(request, name):
    """PCR の PID が、clpi・PMT・実際のパケットのどれでも 0x1001。"""
    m2ts, clpi = read_files(
        request.getfixturevalue(name), "BDMV/STREAM/00000.m2ts", "BDMV/CLIPINF/00000.clpi"
    )
    (sequence,) = struct.unpack_from(">I", clpi, 8)
    in_clpi = struct.unpack_from(">H", clpi, sequence + 12)[0]
    in_pmt, in_packets = set(), set()
    for pid, _, has_pcr, body in ts_packets(m2ts):
        if pid == 0x0100:
            in_pmt.add(struct.unpack_from(">H", body, 9)[0] & 0x1FFF)
        if has_pcr:
            in_packets.add(pid)
    assert (in_clpi, in_pmt, in_packets) == (0x1001, {0x1001}, {0x1001})


@ALL_ISOS
def test_streams_unchanged(request, name):
    """多重化しても映像と音声が元のまま。AC-3 の PES は BD の形（stream_id 0xFD、拡張 0x71）。"""
    iso = request.getfixturevalue(name)
    streams = {0x1011: [], 0x1100: []}
    heads = {0x1011: set(), 0x1100: set()}
    for pid, start, _, body in ts_packets(*read_files(iso, "BDMV/STREAM/00000.m2ts")):
        if pid not in streams:
            continue
        if start:
            # 音声のヘッダーは PTS の 5 バイトの後ろに拡張が続く
            extension = body[14 : 9 + body[8]].hex() if pid == 0x1100 else None
            heads[pid].add((body[3], extension))
            body = body[9 + body[8] :]
        streams[pid].append(body)
    assert b"".join(streams[0x1011]) == (work_of(iso) / "v.264").read_bytes()
    assert b"".join(streams[0x1100]) == (work_of(iso) / "a.ac3").read_bytes()
    assert heads == {0x1011: {(0xE0, None)}, 0x1100: {(0xFD, "018171")}}


# ---------- 複数の動画 ----------
def test_chapters(iso_30p):
    work = work_of(iso_30p)
    first = 180
    marks = chapters(work)
    assert len(marks) == 2
    assert marks[0] == 0
    assert marks[1] == pytest.approx(first * 1001 / 30000, abs=0.001)
    types = slice_types(work / "v.264")
    assert len(types) == 300
    assert types[0][0] == 5
    assert types[first][0] == 5


@pytest.mark.parametrize("rate", ["24000/1001", "30000/1001"])
def test_marks_not_before_idr(clip, run_make, tmp_path, rate):
    """チャプターが IDR より前にあると、前の動画の終わりから再生が始まる機種がありうる。

    境目の 33 / 66 フレーム目は 1ms の倍数でなく、PTS（90kHz）も 45kHz では表せない位置を含む。
    """
    num, den = map(int, rate.split("/"))
    src = clip("a.mov", rate=rate, dur=32.75 * den / num)
    assert frame_count(src) == 33
    out = tmp_path / "o.iso"
    r = run_make(src, src, src, "-o", out)
    assert r.returncode == 0, r.stderr
    frames = sorted(video_pts(out))
    assert len(frames) == 99
    heads = [frames[i] for i in (0, 33, 66)]
    assert [idr for _, idr in heads] == [True] * 3
    late = [mark * 2 - pts for mark, (pts, _) in zip(mpls_marks(out), heads, strict=True)]
    # 許されるのは 1ms（90 目盛り）まで。45kHz に切り上げた分だけなら 2 目盛り未満に収まる
    assert late[0] == 0
    assert all(0 <= x < 2 for x in late), late


def test_check_gets_chapter_count(clip, run_make, tmp_path):
    a = clip("a.mov", dur=1)
    out = tmp_path / "o.iso"
    r = run_make(a, a, a, "-o", out)
    assert r.returncode == 0, r.stderr
    assert re.search(r"^fake-check: (\S+)/bd\.iso --chapters 3 --video \1/v\.264 --audio \1/a\.ac3$", r.stdout, re.M)
    assert leftovers(tmp_path) == ["o.iso"]


def test_mixed_rates(clip, run_make, tmp_path):
    a = clip("opening.mov", rate="24000/1001", dur=1)
    b = clip("profile.mov", dur=1)
    r = run_make(a, b, "-o", tmp_path / "o.iso")
    assert r.returncode == 1
    for s in ("opening.mov", "24000/1001", "profile.mov", "30000/1001", "DaVinci Resolve"):
        assert s in r.stderr
    assert leftovers(tmp_path) == []


REJECTED = {
    "25/1": (dict(rate="25"), "25/1"),
    "50/1": (dict(rate="50"), "50/1"),
    "vfr": (
        dict(rate="30", vf="setpts='if(lt(N,10),N,10+(N-10)*1.5)/30/TB'", vargs=["-fps_mode", "vfr"]),
        "可変",
    ),
    "interlaced": (dict(vf="setfield=tff", vargs=["-flags", "+ilme+ildct"]), "インターレース"),
    "hdr": (dict(vargs=["-color_trc", "smpte2084"], vf="setparams=color_trc=smpte2084"), "smpte2084"),
    "bt2020": (
        dict(vargs=["-color_primaries", "bt2020"], vf="setparams=color_primaries=bt2020"),
        "bt2020",
    ),
}


@pytest.mark.parametrize("kind", REJECTED)
def test_rejected(clip, run_make, tmp_path, kind):
    opts, reason = REJECTED[kind]
    src = clip("bad.mov", dur=1, size="640x360", **opts)
    r = run_make(src, "-o", tmp_path / "o.iso")
    assert r.returncode == 1
    assert "bad.mov" in r.stderr
    assert reason in r.stderr
    assert leftovers(tmp_path) == []


def test_rejected_gap_in_timestamps(clip, run_make, tmp_path):
    """長さの欄は一定のまま、途中のコマが抜けている mkv。"""
    src = clip(
        "gap.mkv", dur=2, size="640x360",
        vf="select='not(between(n,20,25))'", vargs=["-fps_mode", "passthrough", "-bf", "0"],
    )  # fmt: skip
    r = run_make(src, "-o", tmp_path / "o.iso")
    assert r.returncode == 1
    assert "可変" in r.stderr


def test_not_a_movie(run_make, tmp_path):
    src = tmp_path / "memo.mov"
    src.write_text("動画ではない")
    r = run_make(src)
    assert r.returncode == 1
    assert "memo.mov" in r.stderr
    assert leftovers(tmp_path) == ["memo.mov"]


def damage(path, stream):
    """選んだストリームのパケットの中身を、いくつも乱数で上書きする。"""
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", stream, "-show_entries", "packet=pos,size",
         "-of", "json", str(path)],
        check=True, capture_output=True, text=True,
    ).stdout  # fmt: skip
    rng = random.Random(1)
    with path.open("r+b") as f:
        for p in json.loads(out)["packets"][5:25]:
            size = int(p["size"])
            f.seek(int(p["pos"]) + size // 3)
            f.write(rng.randbytes(size // 2))


HEVC = ["-c:v", "libx265", "-tag:v", "hvc1", "-x265-params", "log-level=none"]


@pytest.mark.parametrize(
    "vargs, stream",
    [([], "V:0"), ([*HEVC, "-preset", "medium"], "V:0"), ([], "a:0")],
    ids=["h264", "hevc", "aac"],
)
def test_damaged_source(clip, run_make, tmp_path, vargs, stream):
    good = clip("good.mov", dur=1, size="640x360")
    bad = clip("bad.mov", dur=2, size="1280x720", vargs=vargs)
    damage(bad, stream)
    out = tmp_path / "o.iso"
    out.write_text("前の ISO")
    r = run_make(good, bad, "-o", out)
    assert r.returncode == 1
    reasons = [x for x in r.stderr.splitlines() if "壊れています" in x]
    assert len(reasons) == 1
    assert "bad.mov" in reasons[0]
    # ffmpeg の表示も見せる
    assert re.search(r"^\[.* @ 0x", r.stderr, re.M)
    assert out.read_text() == "前の ISO"
    assert leftovers(tmp_path) == ["o.iso"]


@pytest.mark.parametrize("name", ["cut.mov", "cut.mkv"])
def test_source_cut_between_packets(clip, run_make, tmp_path, name):
    """コピーの途中で切れた動画。パケットの境目で切れていると、残りは正常に読める。"""
    src = clip(name, dur=2, size="640x360", vargs=["-movflags", "+faststart"] if name == "cut.mov" else [])
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "packet=pos,size", "-of", "json", str(src)],
        check=True, capture_output=True, text=True,
    ).stdout  # fmt: skip
    packets = sorted((int(p["pos"]), int(p["size"])) for p in json.loads(out)["packets"])
    pos, size = packets[len(packets) // 2]
    with src.open("r+b") as f:
        f.truncate(pos if name == "cut.mov" else pos + size // 2)
    r = run_make(src, "-o", tmp_path / "o.iso")
    assert r.returncode == 1
    assert re.search(rf"{re.escape(name)}: 動画が(途中で切れて|壊れて)います", r.stderr)
    assert leftovers(tmp_path) == []


def test_edit_list_that_trims_the_end(clip, run_make, tmp_path):
    """終わりを編集情報だけで切り詰めた mov。中のフレームの方が多いのは正常。"""
    src = clip("trimmed-end.mov", dur=3, size="640x360", audio=False)
    data = bytearray(src.read_bytes())
    # 編集情報の長さ（1/1000 秒）を 2 秒にする
    elst = data.index(b"elst")
    assert struct.unpack_from(">II", data, elst + 8)[0] == 1
    struct.pack_into(">I", data, elst + 12, 2000)
    src.write_bytes(data)
    out = tmp_path / "o.iso"
    r = run_make(src, "-o", out, "--keep")
    assert r.returncode == 0, r.stderr
    assert 59 <= frame_count(work_of(out) / "v.264") <= 62


@pytest.mark.parametrize(
    "vargs",
    [["-preset", "veryfast", "-x264-params", "open-gop=1:keyint=30"], [*HEVC, "-preset", "medium"]],
    ids=["h264", "hevc"],
)
def test_trimmed_source_is_not_damaged(clip, run_make, tmp_path, vargs):
    """圧縮し直さずに途中から切り出した動画。切り落とした部分の参照が無く、ffmpeg が警告を出すことがある。"""
    whole = clip("whole.mov", dur=4, size="1280x720", vargs=vargs)
    src = tmp_path / "trimmed.mov"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-ss", "2.3", "-i", str(whole), "-c", "copy", str(src)],
        check=True,
    )  # fmt: skip
    r = run_make(src, "-o", tmp_path / "o.iso")
    assert r.returncode == 0, r.stderr


def test_audio_probe_failure(clip, run_make, tmp_path):
    """音声を調べられないときに、音声なしとして扱わない。"""
    fake = tmp_path / "bash_env"
    fake.write_text('ffprobe() { [[ "$*" != *a:0* ]] && command ffprobe "$@"; }\n')
    out = tmp_path / "out"
    out.mkdir()
    r = run_make(clip("a.mov", dur=1), "-o", out / "o.iso", env={"BASH_ENV": str(fake)})
    assert r.returncode == 1
    assert re.search(r"a\.mov: 音声を調べられません", r.stderr)
    assert leftovers(out) == []


# ---------- 音声 ----------
def test_no_audio(clip, run_make, tmp_path):
    a = clip("silent.mov", dur=1.16, audio=False)
    b = clip("sound.mov", dur=2)
    frames = [frame_count(a), frame_count(b)]
    assert frames == [35, 60]
    out = tmp_path / "o.iso"
    r = run_make(a, b, "-o", out, "--keep")
    assert r.returncode == 0, r.stderr
    cut = 35 * 1001 / 30000
    audio = pcm(work_of(out) / "a.ac3")
    assert len(audio) / 48000 == pytest.approx(95 * 1001 / 30000, abs=AC3_FRAME)
    assert peak(audio, 0, cut - 0.04) < 10
    assert peak(audio, cut + 0.04, cut + 1.9) > 1000


BEEP = "sine=frequency=4000"


@pytest.mark.parametrize(
    "first",
    [
        dict(audio_dur=1),
        dict(audio_dur=3),
        dict(audio_delay=0.5),
        dict(video_delay=0.5, audio_dur=2.5),
        dict(rate="30", audio_dur=1),
    ],
    ids=["short", "long", "late", "late-video", "short-30"],
)
def test_audio_alignment(clip, run_make, tmp_path, first):
    a = clip("a.mov", **{"dur": 2, "sound": "sine=frequency=440", **first})
    b = clip("b.mov", dur=1, sound=BEEP)
    frames = frame_count(a)
    assert frames == 60
    out = tmp_path / "o.iso"
    r = run_make(a, b, "-o", out, "--keep")
    assert r.returncode == 0, r.stderr
    cut = frames * 1001 / 30000
    ac3 = work_of(out) / "a.ac3"
    high = pcm(ac3, *["highpass=f=2500"] * 3)
    assert onset(high) == pytest.approx(cut, abs=0.04)
    low = pcm(ac3, *["lowpass=f=1000"] * 3)
    assert onset(low) == pytest.approx(first.get("audio_delay", 0), abs=0.04)
    # 1 本目の音は 2 本目に食い込まない
    assert peak(low, cut + 0.04, cut + 0.9) < 1000


@pytest.mark.parametrize(
    "opts, cut",
    [
        (dict(video_delay=0.5, audio_dur=1.5), "0.500 秒"),
        (dict(audio_delay=0.5), None),
        (dict(), None),
    ],
    ids=["late-video", "late-audio", "together"],
)
def test_message_when_leading_audio_is_cut(clip, run_make, tmp_path, opts, cut):
    src = clip("lead.mov", dur=1, **opts)
    r = run_make(src, "-o", tmp_path / "o.iso")
    assert r.returncode == 0, r.stderr
    lines = [x for x in r.stderr.splitlines() if "音声を切ります" in x]
    if cut:
        assert len(lines) == 1
        assert "lead.mov" in lines[0] and cut in lines[0]
    else:
        assert lines == []


# ---------- 絵の収め方 ----------
def test_rotated(clip, run_make, tmp_path):
    # 左半分が赤、右半分が青の横長の絵を、時計回りに 90 度回して見せる → 上が赤、下が青
    src = clip(
        "phone.mov", dur=1, video="color=c=red", rotation=-90,
        vf="drawbox=x=iw/2:y=0:w=iw/2:h=ih:color=blue:t=fill",
    )  # fmt: skip
    out = tmp_path / "o.iso"
    r = run_make(src, "-o", out, "--keep")
    assert r.returncode == 0, r.stderr
    px = pixels(work_of(out) / "v.264")
    # 絵の幅は 1080 * 1080 / 1920 = 608
    for x in (0, 640, 1280, 1919):
        assert is_black(px(x, 200)) and is_black(px(x, 900))
    for x in (670, 960, 1250):
        r_, _, b_ = px(x, 200)
        assert r_ > 200 and b_ < 60
        r_, _, b_ = px(x, 900)
        assert b_ > 200 and r_ < 60


@pytest.mark.parametrize(
    "size, vf, left",
    [("1440x1080", None, 240), ("1440x1080", "setsar=4/3", 0)],
    ids=["square", "anamorphic"],
)
def test_4x3(clip, run_make, tmp_path, size, vf, left):
    src = clip("old.mov", dur=1, size=size, video="color=c=white", vf=vf)
    out = tmp_path / "o.iso"
    r = run_make(src, "-o", out, "--keep")
    assert r.returncode == 0, r.stderr
    px = pixels(work_of(out) / "v.264")
    row = [px(x, 540) for x in range(1920)]
    black = [x for x, rgb in enumerate(row) if is_black(rgb)]
    assert black == [*range(left), *range(1920 - left, 1920)]
    assert min(row[960]) > 240


# ---------- 出力 ----------
def test_odd_names(clip, run_make):
    src = clip('結婚式 "A" 100%.mov', dur=1)
    r = run_make(src, "--keep")
    assert r.returncode == 0, r.stderr
    out = src.with_name('結婚式 "A" 100%_BD.iso')
    assert out.stat().st_size > 0
    assert re.fullmatch(r"[A-Z0-9_]{1,32}", label(work_of(out)))


@pytest.mark.parametrize("name", ["12:30 it's $HOME 'x' `y`.mov", "結婚式.mov"])
def test_more_odd_names(clip, run_make, name):
    src = clip("a.mov", dur=1)
    src = src.rename(src.with_name(name))
    r = run_make(src, "--keep")
    assert r.returncode == 0, r.stderr
    out = src.with_name(src.stem + "_BD.iso")
    assert out.stat().st_size > 0
    assert re.fullmatch(r"[A-Z0-9_]{1,32}", label(work_of(out)))


def test_relative_output_with_colon(clip, run_make, tmp_path):
    src = clip("a.mov", dur=1)
    r = run_make(src, "-o", "12:30.iso", "--keep", cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "12:30.iso").stat().st_size > 0
    assert leftovers(tmp_path / "12:30.work") == ["a.ac3", "bd.meta", "check.log", "ffmpeg.log", "tsmuxer.log", "v.264"]


def test_label_option(clip, run_make, tmp_path):
    src = clip("a.mov", dur=1)
    out = tmp_path / "o.iso"
    bad = run_make(src, "-o", out, "--label", "MY WEDDING")
    assert bad.returncode == 1
    assert "--label" in bad.stderr
    assert leftovers(tmp_path) == []
    r = run_make(src, "-o", out, "--label", "WEDDING_2026", "--keep")
    assert r.returncode == 0, r.stderr
    assert label(work_of(out)) == "WEDDING_2026"


def says_old_iso(result, out):
    """前からある ISO は今回のものでない、と 1 回だけ伝えた。"""
    return result.stderr.count(f"{out} は前に作ったもので、今回は変えていません") == 1


def test_rejected_source_with_previous_iso(run_make, tmp_path):
    src = tmp_path / "memo.mov"
    src.write_text("動画ではない")
    out = tmp_path / "o.iso"
    out.write_text("前の ISO")
    r = run_make(src, "-o", out, "--keep")
    assert r.returncode == 1
    assert says_old_iso(r, out)
    assert out.read_text() == "前の ISO"


def test_success_keeps_old_failed_isos(clip, run_make, tmp_path):
    """前からある .failed.iso は、名前が合っていても誰のものか分からないので、消さずに知らせる。"""
    others = ["o.failed.iso", "o.2.failed.iso", "o.failed.iso.txt", "o2.failed.iso", "x.failed.iso"]
    for name in ["o.iso", *others]:
        (tmp_path / name).write_text("前の ISO")
    out = tmp_path / "o.iso"
    r = run_make(clip("a.mov", dur=1), "-o", out)
    assert r.returncode == 0, r.stderr
    assert not says_old_iso(r, out)
    assert out.stat().st_size > 1_000_000
    assert leftovers(tmp_path) == sorted(["o.iso", *others])
    assert all((tmp_path / name).read_text() == "前の ISO" for name in others)
    said = [line for line in r.stderr.splitlines() if "残っています" in line]
    assert [line.split()[1] for line in said] == [str(tmp_path / name) for name in others[:2]]


@pytest.mark.parametrize("name", ["o.failed.iso", "o.FAILED.iso", "o.2.FaIlEd.iso"])
def test_output_named_like_a_failed_iso(run_make, tmp_path, name):
    """burn が断る名前なので、作る前に断る。大文字と小文字が違っても、macOS では前の失敗作と同じファイルになる。"""
    src = tmp_path / "a.mov"
    src.write_text("")
    old = tmp_path / name.lower()
    old.write_text("前の失敗作")
    r = run_make(src, "-o", tmp_path / name)
    assert r.returncode == 1
    assert ".failed.iso" in r.stderr and "名前" in r.stderr
    assert old.read_text() == "前の失敗作"


def test_old_failed_isos_are_listed_in_any_case(clip, run_make, tmp_path):
    names = ["O.FAILED.ISO", "o.2.FaIlEd.iso"]
    for name in names:
        (tmp_path / name).write_text("前の失敗作")
    r = run_make(clip("a.mov", dur=1), "-o", tmp_path / "o.iso")
    assert r.returncode == 0, r.stderr
    said = [line.split()[1] for line in r.stderr.splitlines() if "残っています" in line]
    assert said == [str(tmp_path / name) for name in names]


def test_keep_previous_iso(clip, run_make, tmp_path):
    src = clip("a.mov", dur=1)
    out = tmp_path / "o.iso"
    out.write_text("前の ISO")
    r = run_make(src, "-o", out, env={"TSMUXER": "/usr/bin/false"})
    assert r.returncode == 1
    assert "tsMuxeR" in r.stderr
    assert says_old_iso(r, out)
    assert out.read_text() == "前の ISO"
    assert leftovers(tmp_path) == ["o.iso"]


def test_check_failure(clip, run_make, tmp_path):
    src = clip("a.mov", dur=1)
    out = tmp_path / "o.iso"
    r = run_make(src, "-o", out, check_ok=False)
    assert r.returncode == 1
    assert "o.failed.iso" in r.stderr
    assert not says_old_iso(r, out)
    assert leftovers(tmp_path) == ["o.failed.iso"]

    out.write_text("前の ISO")
    r = run_make(src, "-o", out, check_ok=False)
    assert r.returncode == 1
    assert says_old_iso(r, out)
    assert out.read_text() == "前の ISO"
    assert str(tmp_path / "o.2.failed.iso") in r.stderr
    assert leftovers(tmp_path) == ["o.2.failed.iso", "o.failed.iso", "o.iso"]


@pytest.mark.parametrize("kind", ["file", "folder", "link", "dangling"])
def test_failed_iso_does_not_touch_what_was_there(clip, run_make, tmp_path, kind):
    folder = tmp_path / "out"
    folder.mkdir()
    memo = tmp_path / "memo"
    taken = folder / "o.failed.iso"
    if kind == "file":
        taken.write_text("大事")
    elif kind == "folder":
        taken.mkdir()
    elif kind == "link":
        memo.write_text("大事")
        taken.symlink_to(memo)
    else:
        taken.symlink_to(memo)
    r = run_make(clip("a.mov", dur=1), "-o", folder / "o.iso", check_ok=False)
    assert r.returncode == 1
    assert (folder / "o.2.failed.iso").stat().st_size > 1_000_000
    assert str(folder / "o.2.failed.iso") in r.stderr
    assert leftovers(folder) == ["o.2.failed.iso", "o.failed.iso"]
    if kind == "folder":
        assert leftovers(taken) == []
    elif kind == "dangling":
        assert not memo.exists()
    else:
        assert taken.read_text() == "大事"


def test_failed_items_are_repeated_at_the_end(clip, run_make, tmp_path):
    """OK に埋もれないよう、最後の検査で落ちた項目だけを終わりにもう一度出す。"""
    fake = tmp_path / "fake.py"
    seen = tmp_path / "seen"
    fake.write_text(
        "import pathlib, sys\n"
        f"seen = pathlib.Path({str(seen)!r})\n"
        "again = seen.exists()\n"
        "seen.touch()\n"
        "print('OK   容量')\n"
        "print('NG   2 回目' if again else 'NG   1 回目')\n"
        "print('OK   NG   ではない')\n"
        "sys.exit(1 if again else 3)\n"
    )
    r = run_make(clip("a.mov", dur=1), "-o", tmp_path / "o.iso", env={"BD_CHECK_ISO": str(fake)})
    assert r.returncode == 1
    # 検査の表示は、そのまま標準出力に出る
    assert r.stdout.splitlines() == [
        "OK   容量", "NG   1 回目", "OK   NG   ではない", "OK   容量", "NG   2 回目", "OK   NG   ではない"
    ]  # fmt: skip
    end = r.stderr.splitlines()[-3:]
    assert end[:2] == ["検査に落ちた項目:", "NG   2 回目"]
    assert "検査に落ちました" in end[2]


@pytest.mark.parametrize(
    "codes, ok, buffer",
    [
        ((3, 0), True, 2_500_000),
        ((3, 3, 0), True, 1_500_000),
        ((3, 3, 3), False, 1_500_000),
        ((3, 1), False, 2_500_000),
        ((3, 3, 1), False, 1_500_000),
        ((1,), False, 5_000_000),
    ],
)
def test_retry_when_rate_is_too_high(clip, run_make, tmp_path, codes, ok, buffer):
    """転送レートだけで落ちたとき（終了コード 3）に限り、バッファを段階的に小さくして作り直す。"""
    calls = tmp_path / "calls"
    calls.mkdir()
    fake = tmp_path / "fake.py"
    fake.write_text(
        "import pathlib, sys\n"
        f"calls = pathlib.Path({str(calls)!r})\n"
        "n = len(list(calls.iterdir()))\n"
        "(calls / str(n)).touch()\n"
        f"sys.exit({codes}[n])\n"
    )
    folder = tmp_path / "out"
    folder.mkdir()
    out = folder / "o.iso"
    out.write_text("前の ISO")
    r = run_make(clip("a.mov", dur=1), "-o", out, "--keep", env={"BD_CHECK_ISO": str(fake)})
    assert len(leftovers(calls)) == len(codes)
    # 作り直すたびに、理由と次のバッファを 1 行で知らせる
    said = [line for line in r.stderr.splitlines() if "作り直します" in line]
    assert len(said) == len(codes) - 1
    assert all("転送レートの上限" in line and f"{size}Mbit" in line for size, line in zip(("2.5", "1.5"), said))
    assert hrd(work_of(out) / "v.264") == (30_000_000, buffer)
    # 一番小さいバッファでも超えたときだけ、直し方を知らせる
    advice = [line for line in r.stderr.splitlines() if "ノイズ" in line]
    assert len(advice) == (codes == (3, 3, 3))
    assert all("減らして" in line and "書き出し直して" in line for line in advice)
    if ok:
        assert r.returncode == 0, r.stderr
        assert out.stat().st_size > 1_000_000
        assert leftovers(folder) == ["o.iso", "o.work"]
    else:
        assert r.returncode == 1
        assert "検査に落ちました" in r.stderr
        assert out.read_text() == "前の ISO"
        assert leftovers(folder) == ["o.failed.iso", "o.iso", "o.work"]


# ---------- 本物の検査 ----------
def test_end_to_end(clip, run_make, tmp_path):
    """本物の検査で、作るところから合格まで通す。圧縮も既定の設定。"""
    a = clip("opening.mov", dur=2)
    b = clip("profile.mov", rate="30", dur=1.5, size="1440x1080", audio=False)
    out = tmp_path / "o.iso"
    r = run_make(a, b, "-o", out, env={"BD_CHECK_ISO": str(CHECK_ISO), "BD_X264_PRESET": None})
    assert r.returncode == 0, r.stdout + r.stderr
    assert "結果: 合格" in r.stdout
    assert re.search(r"^OK .*チャプターの数が 2", r.stdout, re.M)
    assert "NG   " not in r.stdout
    assert leftovers(tmp_path) == ["o.iso"]


@pytest.mark.parametrize("rate", ["24000/1001", "30000/1001", "60000/1001"])
def test_noisy_opening(clip, run_make, tmp_path, rate):
    """ノイズで始まり、B フレームが 2MB より後で初めて現れる動画。

    tsMuxeR は並べ替えの深さを先頭の 2MB で決める。途中で深くなると DTS が 1 フレームずれ、同じ DTS の絵ができる。
    """
    noisy = 48 if rate.startswith("6") else 24
    src = clip(
        "fade.mov", rate=rate, dur=4, video="color=gray", vf=f"noise=alls=100:allf=t:enable='lt(n,{noisy})'", vargs=["-qp", "6"]
    )  # fmt: skip
    out = tmp_path / "o.iso"
    r = run_make(src, "-o", out, "--keep", env={"BD_CHECK_ISO": str(CHECK_ISO), "BD_X264_PRESET": None})
    assert r.returncode == 0, r.stdout + r.stderr
    v = work_of(out) / "v.264"
    kinds = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "frame=pict_type", "-of", "csv=p=0", str(v)],
        check=True, capture_output=True, text=True,
    ).stdout.replace(",", "").split()  # fmt: skip
    first = kinds.index("B")
    sizes = [len(x) for x in v.read_bytes().split(b"\0\0\0\1\x09")[1:]]
    assert sum(sizes[: first - 1]) > 2 << 20
    assert "B-pyramid" not in (work_of(out) / "tsmuxer.log").read_text()


def test_fine_detail(clip, run_make, tmp_path):
    """粒状のノイズが乗った絵。5Mbit のバッファでは転送レートを超え、小さくすると本物の検査に通る。"""
    src = clip("grain.mov", rate="24000/1001", dur=5, vf="noise=alls=12:allf=t", vargs=["-qp", "6"])
    out = tmp_path / "o.iso"
    r = run_make(src, "-o", out, "--keep", env={"BD_CHECK_ISO": str(CHECK_ISO), "BD_X264_PRESET": None})
    assert r.returncode == 0, r.stdout + r.stderr
    results = re.findall(r"^結果: .*$", r.stdout, re.M)
    assert len(results) > 1
    assert results[-1] == "結果: 合格"
    # 落ちた回の理由は、どれも転送レートだけ
    ng = re.findall(r"^NG .*$", r.stdout, re.M)
    assert len(ng) == len(results) - 1
    assert all("転送レート" in line for line in ng)
    assert hrd(work_of(out) / "v.264")[1] < 5_000_000


def test_too_big(clip, run_make, tmp_path):
    src = clip("a.mov", dur=1)
    r = run_make(src, "-o", tmp_path / "o.iso", env={"BD_MAX_BYTES": "1000000"})
    assert r.returncode == 1
    assert "1000000" in r.stderr and "収まりません" in r.stderr
    assert leftovers(tmp_path) == []


OWN_FILES = ["a.ac3", "bd.iso", "bd.meta", "check.log", "ffmpeg.log", "tsmuxer.log", "v.264"]


@pytest.mark.parametrize("linked", [False, True])
@pytest.mark.parametrize("tsmuxer", [None, "/usr/bin/false"])
def test_work_folder_of_someone_else(clip, run_make, tmp_path, linked, tsmuxer):
    """同じ名前のフォルダやそのリンク先に、make が使うのと同じ名前のファイルがあっても触らない。"""
    real = tmp_path / ("elsewhere" if linked else "o.work")
    real.mkdir()
    if linked:
        (tmp_path / "o.work").symlink_to(real)
    for name in OWN_FILES:
        (real / name).write_text("大事")
    env = {"TSMUXER": tsmuxer} if tsmuxer else {}
    r = run_make(clip("a.mov", dur=1), "-o", tmp_path / "o.iso", env=env)
    assert r.returncode == (1 if tsmuxer else 0), r.stderr
    assert leftovers(real) == OWN_FILES
    assert all((real / name).read_text() == "大事" for name in OWN_FILES)
    assert not [name for name in leftovers(tmp_path) if name.startswith(".")]


def test_source_inside_the_work_folder(clip, run_make, tmp_path):
    """元の動画が <出力名>.work/v.264 でも、消さずに作れる。"""
    work = tmp_path / "test.work"
    work.mkdir()
    src = shutil.copyfile(clip("a.mov", dur=1), work / "v.264")
    before = src.read_bytes()
    r = run_make(src, "-o", tmp_path / "test.iso")
    assert r.returncode == 0, r.stderr
    assert src.read_bytes() == before
    assert leftovers(work) == ["v.264"]


@pytest.mark.parametrize("kind", ["folder", "file", "link", "dangling"])
def test_keep_refuses_when_the_work_name_is_taken(run_make, tmp_path, kind):
    src = tmp_path / "a.mov"
    src.write_text("動画ではない")
    work = tmp_path / "o.work"
    if kind == "folder":
        work.mkdir()
        (work / "memo.txt").write_text("大事")
    elif kind == "file":
        work.write_text("大事")
    else:
        work.symlink_to(src if kind == "link" else tmp_path / "nothing")
    before = leftovers(tmp_path)
    r = run_make(src, "-o", tmp_path / "o.iso", "--keep")
    assert r.returncode == 1
    assert str(work) in r.stderr and "前からあります" in r.stderr
    assert "動画として読めません" not in r.stderr  # 調べ始める前に断る
    assert leftovers(tmp_path) == before


def test_keep_after_a_failure(clip, run_make, tmp_path):
    r = run_make(clip("a.mov", dur=1), "-o", tmp_path / "o.iso", "--keep", env={"TSMUXER": "/usr/bin/false"})
    assert r.returncode == 1
    assert leftovers(tmp_path) == ["o.work"]
    assert "v.264" in leftovers(tmp_path / "o.work")


@pytest.mark.parametrize("how", ["same", "hardlink", "other-spelling"])
def test_output_is_the_source(clip, run_make, tmp_path, how):
    src = tmp_path / "movie.iso"
    shutil.copyfile(clip("a.mov", dur=1), src)
    before = src.read_bytes()
    out = src
    if how == "hardlink":
        out = tmp_path / "o.iso"
        os.link(src, out)
    elif how == "other-spelling":
        (tmp_path / "sub").mkdir()
        out = f"{tmp_path}/sub/../movie.iso"
    r = run_make(src, "-o", out)
    assert r.returncode == 1
    assert "同じファイル" in r.stderr
    assert src.read_bytes() == before


@pytest.mark.parametrize("kind", ["folder", "link", "folder-link", "dangling", "fifo"])
def test_output_is_not_a_plain_file(run_make, tmp_path, kind):
    src = tmp_path / "a.mov"
    src.write_text("動画ではない")
    out = tmp_path / "o.iso"
    if kind == "folder":
        out.mkdir()
    elif kind == "fifo":
        os.mkfifo(out)
    else:
        out.symlink_to({"link": src, "folder-link": tmp_path, "dangling": tmp_path / "nothing"}[kind])
    r = run_make(src, "-o", out)
    assert r.returncode == 1
    assert str(out) in r.stderr
    assert "動画として読めません" not in r.stderr
    assert leftovers(tmp_path) == ["a.mov", "o.iso"]


def test_output_becomes_a_folder_while_making(clip, run_make, tmp_path):
    out = tmp_path / "o.iso"
    fake = tmp_path / "fake.py"
    fake.write_text(f"import os; os.mkdir({str(out)!r})")
    r = run_make(clip("a.mov", dur=1), "-o", out, env={"BD_CHECK_ISO": str(fake)})
    assert r.returncode == 1
    assert "フォルダです" in r.stderr
    assert leftovers(out) == []


def test_tsmuxer_is_a_folder(run_make, tmp_path):
    src = tmp_path / "a.mov"
    src.write_text("")
    r = run_make(src, env={"TSMUXER": str(tmp_path)})
    assert r.returncode == 1
    assert "tsMuxeR がありません" in r.stderr


# ---------- 前提が揃わないとき ----------
@pytest.mark.parametrize("var", ["TSMUXER", "BD_CHECK_ISO"])
def test_missing_tool(clip, run_make, tmp_path, var):
    missing = tmp_path / "nothing-here"
    r = run_make(clip("a.mov", dur=1), "-o", tmp_path / "o.iso", env={var: str(missing)})
    assert r.returncode == 1
    assert str(missing) in r.stderr
    assert "変換:" not in r.stderr
    assert leftovers(tmp_path) == []


def test_how_to_bring_back_a_deleted_tsmuxer(run_make, tmp_path):
    """導入スクリプトは run_onchange なので、消したあとは、実行した記録も消さないと入らない。"""
    src = tmp_path / "a.mov"
    src.write_text("")
    r = run_make(src, env={"TSMUXER": str(tmp_path / "nothing-here")})
    assert r.returncode == 1
    command = 'chezmoi state delete --bucket=entryState --key="$HOME/.chezmoiscripts/53-tsmuxer.sh"'
    assert command in r.stderr
    # 記録の名前は、run_onchange_after_ と .tmpl を除いたもの
    assert (ROOT / ".chezmoiscripts/run_onchange_after_53-tsmuxer.sh.tmpl").is_file()


def test_other_platform(run_make, tmp_path):
    fake = tmp_path / "uname"
    fake.write_text("#!/bin/sh\necho x86_64\n")
    fake.chmod(0o755)
    r = run_make("a.mov", env={"PATH": f"{tmp_path}:/usr/bin:/bin"})
    assert r.returncode == 1
    assert "Apple Silicon" in r.stderr
