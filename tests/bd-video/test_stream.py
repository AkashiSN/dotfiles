import json
import os
import shutil
import struct
import subprocess
import time

import bdmv
import pytest
import rules
import stream
import udf
from conftest import CHECK_ISO, TSMUXER
from test_bdmv import CLIP_INFO, CLPI, EP_FINE, M2TS, MPLS, PLAY_ITEM, PROGRAM, SEQUENCE, STN, mark, read
from test_udf import assert_ng, ng_lines

ISOS = ["iso_30p", "iso_24p", "iso_60i"]
PMT, PCR, VIDEO, AUDIO = 0x0100, 0x1001, 0x1011, 0x1100
SECOND = 27_000_000
# 27MHz の目盛り。PCR の間隔の上限は途中で 29.97 の 3 フレーム、最後の 1 回だけ 7000 + 2880（90kHz）
MIDDLE, LAST, FOUR_FRAMES = 3 * 3003 * 300, 9880 * 300, 4 * 3003 * 300


class Memory:
    """メモリの上のデータを、udf.File と同じように読ませる。"""

    def __init__(self, data):
        self.data = data
        self.size = len(data)

    def read(self, offset=0, n=-1):
        return self.data[offset:] if n < 0 else self.data[offset : offset + n]


def parts(iso):
    """（m2ts, プレイリスト, クリップ情報）。"""
    return read(iso, M2TS), bdmv.parse_mpls(read(iso, MPLS)), bdmv.parse_clpi(read(iso, CLPI))


def judge(scan, playlist, clip):
    """rules.check の NG の文言。"""
    lines = []
    rules.check(scan, playlist, clip, lambda ok, msg, **_: ok or lines.append(msg))
    return lines


def assert_only(lines, *words):
    """NG が 1 つだけで、words を全部含むこと。words が無ければ、NG が無いこと。"""
    assert len(lines) == bool(words), lines
    assert all(word in line for line in lines for word in words), lines


def pid_of(packet):
    return (packet[1] & 0x1F) << 8 | packet[2]


class Stream:
    """本物の m2ts をパケットに分け、時刻や中身を書き換えて組み直す。検査のプログラムは使わない。"""

    def __init__(self, data):
        self.times, self.packets = [], []
        now = previous = 0
        for at in range(0, len(data), 192):
            (ats,) = struct.unpack_from(">I", data, at)
            now = now + (ats - previous) % (1 << 30) if at else ats
            previous = ats
            self.times.append(now)
            self.packets.append(bytearray(data[at + 4 : at + 192]))
        pcrs = self.where(PCR)
        self.pcr_times = [self.times[n] for n in pcrs]
        self.offset = self.pcr(pcrs[0]) - self.times[pcrs[0]]

    def where(self, pid):
        return [n for n, p in enumerate(self.packets) if pid_of(p) == pid]

    def video_starts(self):
        return [n for n in self.where(VIDEO) if self.packets[n][1] & 0x40]

    def pcr(self, n):
        value = int.from_bytes(self.packets[n][6:12], "big")
        return (value >> 15) * 300 + (value & 511)

    def set_pcr(self, n, value):
        self.packets[n][6:12] = (value // 300 << 15 | 0x7E00 | value % 300).to_bytes(6, "big")

    def place_pcrs(self, times):
        """PCR のパケットを全部取り除き、times に置き直す。近すぎる前後のパケットは、間が空くまでずらす。"""
        keep = [(t, p) for t, p in zip(self.times, self.packets) if pid_of(p) != PCR]
        fixed = [(t, bytearray(b"\x47\x10\x01\x20\xb7\x10" + bytes(6) + b"\xff" * 176)) for t in times]
        both = sorted([*keep, *fixed], key=lambda x: x[0])
        self.times, self.packets = [t for t, _ in both], [p for _, p in both]
        for n in self.where(PCR):
            self.set_pcr(n, self.times[n] + self.offset)
            for a in range(n - 1, -1, -1):
                if self.times[a] <= self.times[a + 1] - 846:
                    break
                self.times[a] = self.times[a + 1] - 846
            for a in range(n + 1, len(self.times)):
                if self.times[a] >= self.times[a - 1] + 846:
                    break
                self.times[a] = self.times[a - 1] + 846

    def pes(self, pid, nth):
        """nth 番目の PES の、（パケット番号, パケット内の位置）をバイトごとに並べたもの。"""
        where = self.where(pid)
        starts = [i for i, n in enumerate(where) if self.packets[n][1] & 0x40]
        out = []
        for n in where[starts[nth] : [*starts, len(where)][nth + 1] if nth >= 0 else None]:
            p = self.packets[n]
            if p[3] & 0x10:
                out += [(n, i) for i in range(5 + p[4] if p[3] & 0x20 else 4, 188)]
        return out

    def body(self, pid, nth):
        return bytes(self.packets[n][i] for n, i in self.pes(pid, nth))

    def patch(self, pid, nth, offset, data):
        for (n, i), byte in zip(self.pes(pid, nth)[offset : offset + len(data)], data):
            self.packets[n][i] = byte

    def set_section(self, pid, change):
        """PSI の表を全部、change が返した中身（CRC を除く）に差し替える。"""
        for n in self.where(pid):
            p = self.packets[n]
            size = int.from_bytes(p[6:8], "big") & 0xFFF
            section = change(bytearray(p[5 : 8 + size - 4]))
            section[1:3] = (0xB000 | len(section) + 4 - 3).to_bytes(2, "big")
            p[5:] = (section + mpeg_crc(section)).ljust(183, b"\xff")

    def data(self):
        """パケットの数が 32 の倍数になるよう、間の広いところに空のパケットを足して組み直す。"""
        times, packets = list(self.times), list(self.packets)
        for _ in range(-len(times) % 32):
            n = max(range(1, len(times)), key=lambda n: times[n] - times[n - 1])
            times.insert(n, (times[n] + times[n - 1]) // 2)
            packets.insert(n, b"\x47\x1f\xff\x10" + b"\xff" * 184)
        return b"".join(struct.pack(">I", t % (1 << 30)) + p for t, p in zip(times, packets))

    def scan(self):
        return stream.scan(Memory(self.data()))


def mpeg_crc(data):
    """多項式 0x04C11DB7 の割り算をそのまま行う。"""
    value = int.from_bytes(data, "big") << 32 ^ 0xFFFFFFFF << len(data) * 8
    for n in range(len(data) * 8 + 31, 31, -1):
        if value >> n & 1:
            value ^= 0x104C11DB7 << n - 32
    return value.to_bytes(4, "big")


@pytest.fixture(scope="module")
def genuine(iso_60i):
    data, playlist, clip = parts(iso_60i)
    return data, playlist, clip, stream.scan(Memory(data))


@pytest.fixture
def ts(genuine):
    return Stream(genuine[0])


@pytest.fixture
def verdict(genuine):
    """Stream を読んだ NG の文言。EP_map とパケットの数は、動かしたパケットに合わせておく。"""

    def run(ts):
        _, playlist, clip, _ = genuine
        data = ts.data()
        starts = Stream(data).video_starts()
        original = {n: i for i, n in enumerate(Stream(genuine[0]).video_starts())}
        ep_map = [(pts, starts[original[n]]) for pts, n in clip.ep_map]
        return judge(stream.scan(Memory(data)), playlist, clip._replace(packets=len(data) // 192, ep_map=ep_map))

    return run


# ---------- 正しい ISO ----------
@pytest.mark.parametrize("name", ISOS)
def test_good(request, check, name):
    iso = request.getfixturevalue(name)
    r = check(iso)
    assert r.returncode == 0, r.stdout + r.stderr
    data, playlist, clip = parts(iso)
    scan = stream.scan(Memory(data))
    assert judge(scan, playlist, clip) == []

    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
         "frame=pict_type,key_frame:packet=pts,dts", "-of", "json", str(iso.with_suffix(".work") / "v.264")],
        check=True, capture_output=True, text=True,
    ).stdout  # fmt: skip
    frames = [x for x in json.loads(out)["packets_and_frames"] if x["type"] == "frame"]
    assert len(scan.aus) == len(frames)
    # 表示順に並べたときの I ピクチャーの位置が、ffmpeg の復号した結果と同じ
    shown = sorted(scan.aus, key=lambda au: au.pts)
    assert [au.intra for au in shown] == [f["pict_type"] == "I" for f in frames]
    assert scan.packets == len(data) // 192
    assert scan.streams == {VIDEO: 0x1B, AUDIO: 0x81}
    assert (scan.sps.width, scan.sps.height, scan.sps.level) == (1920, 1080, 41)
    assert scan.sps.hrd == (30_000_000, 5_000_000)
    assert scan.ac3 == stream.Ac3(48000, 2, 448_000)
    assert scan.pcr_ok and scan.pts_ok
    assert 0 < scan.max_rate < 48_000_000


def test_times_match_ffprobe(iso_60i, genuine, tmp_path):
    """PTS と DTS、パケットの位置が ffprobe の読んだものと同じ。"""
    data, _, _, scan = genuine
    path = tmp_path / "a.m2ts"
    path.write_bytes(data)
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=pts,dts,pos",
         "-of", "json", str(path)],
        check=True, capture_output=True, text=True,
    ).stdout  # fmt: skip
    packets = [(p["pts"], p["dts"], int(p["pos"]) // 192) for p in json.loads(out)["packets"]]
    assert [(au.pts, au.dts, au.packet) for au in scan.aus] == packets


def test_rebuilt(genuine, ts, verdict):
    """組み直すだけなら元と同じ。以下のテストの前提。"""
    assert ts.data() == genuine[0]
    assert verdict(ts) == []
    ts.place_pcrs(ts.pcr_times)
    assert verdict(ts) == []


# ---------- クリップ情報・プレイリストとの照合 ----------
def test_ep_map_shifted(iso_30p, damage, check):
    (value,) = struct.unpack_from(">I", read(iso_30p, CLPI), EP_FINE + 4 * 3)
    r = check(damage(iso_30p, CLPI, EP_FINE + 4 * 3, struct.pack(">I", value + 1)))
    assert_ng(r, "EP_map", "4 番目")
    assert len(ng_lines(r)) == 1


def test_packet_count(iso_30p, damage, check):
    (count,) = struct.unpack_from(">I", read(iso_30p, CLPI), CLIP_INFO + 16)
    r = check(damage(iso_30p, CLPI, CLIP_INFO + 16, struct.pack(">I", count + 1)))
    assert_ng(r, "パケットの数", str(count + 1), str(count))
    assert len(ng_lines(r)) == 1


def test_attr_mismatch(iso_30p, damage, check):
    """clpi と mpls が揃って 720p と言っている。"""
    assert read(iso_30p, CLPI)[PROGRAM + 18] == read(iso_30p, MPLS)[STN + 28] == 0x44
    r = check(damage(damage(iso_30p, CLPI, PROGRAM + 18, b"\x54"), MPLS, STN + 28, b"\x54"))
    assert_ng(r, "mpls", "形式")
    assert_ng(r, "clpi", "形式")
    assert len(ng_lines(r)) == 2


def test_chapter_not_idr(iso_30p, damage, check):
    (time_,) = struct.unpack_from(">I", read(iso_30p, MPLS), mark(1) + 4)
    r = check(damage(iso_30p, MPLS, mark(1) + 4, struct.pack(">I", time_ + 3003 // 2)))
    assert_ng(r, "チャプター 2", "IDR")
    assert len(ng_lines(r)) == 1


@pytest.mark.parametrize("ticks, ok", [(-1, False), (0, True), (45, True), (46, False)])
def test_chapter_tolerance(genuine, ticks, ok):
    _, playlist, clip, scan = genuine
    first, second = playlist.marks
    (idr,) = [au.pts for au in scan.aus if au.idr and 0 <= second.time * 2 - au.pts < 2]
    moved = playlist._replace(marks=[first, second._replace(time=(idr + 1) // 2 + ticks)])
    # 2 本目の先頭の PTS が奇数だと、45kHz に切り上げた分でちょうど 90 目盛りにはならない
    assert idr % 2 == 0
    assert_only(judge(scan, moved, clip), *([] if ok else ["チャプター 2", "IDR"]))


def test_chapter_on_open_gop(genuine):
    """GOP の先頭でも、IDR でなければ前の絵を参照する絵が続くので、チャプターにできない。"""
    _, playlist, clip, scan = genuine
    au = next(au for au in scan.aus if au.head and not au.idr)
    moved = playlist._replace(marks=[playlist.marks[0], bdmv.Mark(1, 0, au.pts // 2)])
    assert_only(judge(scan, moved, clip), "チャプター 2", "IDR")


def test_chapter_without_entry(genuine):
    _, playlist, clip, scan = genuine
    n = next(n for n, au in enumerate(au for au in scan.aus if au.head) if au.idr and n)
    lines = judge(scan, playlist, clip._replace(ep_map=clip.ep_map[:n] + clip.ep_map[n + 1 :]))
    assert len(lines) == 2
    assert "EP_map" in lines[0] and "GOP" in lines[0]
    assert "チャプター 2" in lines[1] and "EP_map" in lines[1]


@pytest.mark.parametrize("change", ["pts", "packet", "extra", "missing", "last"])
def test_ep_map(genuine, change):
    _, playlist, clip, scan = genuine
    entries = list(clip.ep_map)
    pts, packet = entries[1]
    if change == "pts":
        entries[1] = pts + 512, packet
    elif change == "packet":
        entries[1] = pts, packet - 1
    elif change == "extra":
        # GOP の途中のピクチャー
        au = next(au for au in scan.aus if packet < au.packet and not au.intra)
        entries.insert(2, (au.pts // 512 * 512, au.packet))
    elif change == "missing":
        del entries[1]
    else:
        del entries[-1]
    lines = judge(scan, playlist, clip._replace(ep_map=entries))
    assert any("EP_map が GOP の先頭と" in line for line in lines), lines


@pytest.mark.parametrize("n, field, value", [
    (0, "pid", 0x1012), (0, "format", 6), (0, "rate", 1), (0, "coding", 0x81),
    (1, "pid", 0x1101), (1, "format", 1), (1, "rate", 4), (1, "coding", 0x1B),
])  # fmt: skip
def test_attributes(genuine, n, field, value):
    _, playlist, clip, scan = genuine

    def changed(streams):
        out = list(streams)
        out[n] = out[n]._replace(**{field: value})
        return out

    assert_only(judge(scan, playlist, clip._replace(streams=changed(clip.streams))), "clpi", "形式")
    item = playlist.items[0]
    other = playlist._replace(items=[item._replace(streams=changed(item.streams))])
    assert_only(judge(scan, other, clip), "mpls", "形式")
    other = scan._replace(pmt=scan.pmt._replace(streams=changed(scan.pmt.streams)))
    assert_only(judge(other, playlist, clip), "PMT", "形式")


def test_missing_attribute(genuine):
    _, playlist, clip, scan = genuine
    assert_only(judge(scan, playlist, clip._replace(streams=clip.streams[:1])), "clpi", "形式")


def test_24p_called_60i(iso_24p):
    """どちらも 1080 本だが、走査方式が違う。"""
    data, playlist, clip = parts(iso_24p)
    wrong = clip._replace(streams=[clip.streams[0]._replace(format=4, rate=4), clip.streams[1]])
    assert_only(judge(stream.scan(Memory(data)), playlist, wrong), "clpi", "形式")


@pytest.mark.parametrize("name", ISOS)
def test_shortened(request, damage, check, name):
    """プレイリストとクリップ情報が揃って、最後の 1 秒を隠している。"""
    iso = request.getfixturevalue(name)
    (end,) = struct.unpack_from(">I", read(iso, CLPI), SEQUENCE + 22)
    data = struct.pack(">I", end - 45_000)
    r = check(damage(damage(iso, CLPI, SEQUENCE + 22, data), MPLS, PLAY_ITEM + 18, data))
    assert_ng(r, "クリップの終了", "最後の絵の終わり")
    assert len(ng_lines(r)) == 1


@pytest.mark.parametrize("name", ISOS)
def test_clip_range(request, name):
    data, playlist, clip = parts(request.getfixturevalue(name))
    scan = stream.scan(Memory(data))
    for delta in (-1, 1):
        assert_only(judge(scan, playlist, clip._replace(start=clip.start + delta)), "クリップの開始")
        assert_only(judge(scan, playlist, clip._replace(end=clip.end + delta)), "クリップの終了")


# ---------- 終了コード ----------
def fast_packet(iso):
    """直前のパケットとの間を 48Mbps より 1 目盛りだけ詰めた、（位置, 4 バイト）。"""
    data = read(iso, M2TS)
    at = 5000 * 192
    (before,) = struct.unpack_from(">I", data, at - 192)
    return at, struct.pack(">I", (before + 845) % (1 << 30))


def test_exit_code_for_rate(iso_30p, damage, check):
    fast = damage(iso_30p, M2TS, *fast_packet(iso_30p))
    r = check(fast)
    assert r.returncode == 3, r.stdout
    (line,) = ng_lines(r)
    assert "転送レート" in line and "48.1Mbps" in line
    # ほかにも誤りがあれば、作り直しても直らない
    (count,) = struct.unpack_from(">I", read(iso_30p, CLPI), CLIP_INFO + 16)
    r = check(damage(fast, CLPI, CLIP_INFO + 16, struct.pack(">I", count + 1)))
    assert_ng(r, "パケットの数")
    assert_ng(r, "転送レート")


def test_unreadable_stream(iso_30p, damage, check):
    r = check(damage(iso_30p, M2TS, 192 * 4000 + 4, b"\x48"))
    assert_ng(r, "BDMV/STREAM/00000.m2ts", "パケット 4000", "同期")
    assert len(ng_lines(r)) == 1


# ---------- 転送の時刻 ----------
@pytest.mark.parametrize("gap, ok", [(846, True), (845, False)])
def test_arrival_rate(ts, verdict, gap, ok):
    n = next(n for n in ts.where(VIDEO) if n > 1000)
    ts.times[n] = ts.times[n - 1] + gap
    assert_only(verdict(ts), *([] if ok else ["転送レートが 48Mbps 以下", "48.1Mbps"]))


def test_rate_limit_of_clip(genuine):
    """上限は clpi に書かれたレート。"""
    _, playlist, clip, scan = genuine
    assert_only(judge(scan, playlist, clip._replace(rate=int(scan.max_rate / 8) - 1)), "転送レート")


def decode_time(body):
    """PES の DTS（無ければ PTS）。"""
    t = body[14:19] if body[7] & 0x40 else body[9:14]
    return (t[0] >> 1 & 7) << 30 | (t[1] << 8 | t[2]) >> 1 << 15 | (t[3] << 8 | t[4]) >> 1


def margins(ts, pid):
    """（一番早く届き始める PES, 一番遅く届き終わる PES）が、復号の何目盛り（27MHz）前か。"""
    first, last, starts = [], [], 0
    where = [n for n in ts.where(pid) if ts.packets[n][3] & 0x10]
    starts = [i for i, n in enumerate(where) if ts.packets[n][1] & 0x40]
    for a, b in zip(starts, [*starts[1:], len(where)]):
        p = ts.packets[where[a]]
        due = decode_time(p[5 + p[4] if p[3] & 0x20 else 4 :]) * 300 - ts.offset
        first.append(due - ts.times[where[a]])
        last.append(due - ts.times[where[b - 1]])
    return max(first), min(last)


@pytest.mark.parametrize("pid, name", [(VIDEO, "映像"), (AUDIO, "音声")])
def test_late_arrival(ts, verdict, pid, name):
    """時計（PCR）を進めて、パケットの届くのが復号の時刻ちょうどのときと、1 目盛り過ぎたときを比べる。"""
    _, margin = margins(ts, pid)
    pcrs = {n: ts.pcr(n) for n in ts.where(PCR)}
    for extra in (0, 1):
        for n, value in pcrs.items():
            ts.set_pcr(n, value + margin + extra)
        late = [line for line in verdict(ts) if name in line and "間に合う" in line]
        assert len(late) == extra


@pytest.mark.parametrize("pid, name", [(VIDEO, "映像"), (AUDIO, "音声")])
def test_early_arrival(ts, verdict, pid, name):
    margin, _ = margins(ts, pid)
    pcrs = {n: ts.pcr(n) for n in ts.where(PCR)}
    for extra in (0, 1):
        for n, value in pcrs.items():
            ts.set_pcr(n, value - (SECOND - margin) - extra)
        early = [line for line in verdict(ts) if name in line and "より前に届かない" in line]
        assert len(early) == extra


def test_pcr_backwards(ts, verdict):
    a, b = ts.where(PCR)[4:6]
    ts.set_pcr(b, ts.pcr(a) - 1)
    lines = verdict(ts)
    assert any("PCR が後戻りしない" in line for line in lines), lines
    ts.set_pcr(b, ts.pcr(a))
    assert any("PCR が後戻りしない" in line for line in verdict(ts))


@pytest.mark.parametrize("drift, ok", [(13, True), (-13, True), (14, False), (-14, False)])
def test_pcr_drift(ts, verdict, drift, ok):
    n = ts.where(PCR)[4]
    ts.set_pcr(n, ts.pcr(n) + drift)
    assert_only(verdict(ts), *([] if ok else ["PCR と到着時刻"]))


def with_gap(ts, place, gap):
    """PCR を置き直し、place（途中・最後の 1 回・最後の後ろ）の間隔だけを gap にする。"""
    times, end = ts.pcr_times, ts.times[-1]
    if place == "middle":
        a = times[len(times) // 2]
        return [t for t in times if t <= a or t > a + gap] + [a + gap]
    if place == "last":
        a = max(t for t in times if t + gap <= end)
        return [t for t in times if t <= a] + [a + gap]
    return [t for t in times if t < end - gap] + [end - gap]


@pytest.mark.parametrize(
    "place, gap, ok",
    [
        ("middle", MIDDLE, True),
        ("middle", MIDDLE + 1, False),
        ("middle", LAST, False),
        ("middle", FOUR_FRAMES, False),
        ("last", LAST, True),
        ("last", LAST + 300, False),
        ("last", FOUR_FRAMES, False),
        ("tail", LAST, True),
        ("tail", LAST + 300, False),
        ("tail", FOUR_FRAMES, False),
    ],
)
def test_pcr_gap(ts, verdict, place, gap, ok):
    ts.place_pcrs(with_gap(ts, place, gap))
    now = [ts.times[n] for n in ts.where(PCR)]
    assert gap in ([ts.times[-1] - now[-1]] if place == "tail" else [b - a for a, b in zip(now, now[1:])])
    assert_only(verdict(ts), *([] if ok else ["PCR の間隔", f"{gap / 27000:.1f}"]))


def test_one_pcr(ts):
    """PCR が 1 つしか無い。間隔は無くても、後ろの長さで分かる。"""
    ts.place_pcrs(ts.pcr_times[:1])
    scan = ts.scan()
    assert (scan.pcr_gap, scan.pcr_last_gap) == (0, 0)
    assert scan.pcr_tail > SECOND


# ---------- 絵の並び ----------
def with_au(scan, n, **changes):
    return scan._replace(aus=[au._replace(**changes) if i == n else au for i, au in enumerate(scan.aus)])


def test_missing_picture(genuine):
    _, playlist, clip, scan = genuine
    lines = judge(scan._replace(aus=scan.aus[:40] + scan.aus[41:]), playlist, clip)
    assert any("等間隔" in line for line in lines), lines


@pytest.mark.parametrize("field, delta", [("pts", 2), ("dts", 3), ("dts", -3)])
def test_uneven_times(genuine, field, delta):
    _, playlist, clip, scan = genuine
    n = next(n for n, au in enumerate(scan.aus) if n > 5 and not au.head and au.pts > au.dts + 3)
    assert_only(judge(with_au(scan, n, **{field: getattr(scan.aus[n], field) + delta}), playlist, clip), "等間隔")


def swapped(aus, a, b):
    """a 番目と b 番目の絵の PTS を入れ替えた列。"""
    out = list(aus)
    out[a], out[b] = aus[a]._replace(pts=aus[b].pts), aus[b]._replace(pts=aus[a].pts)
    return out


def test_display_order(genuine):
    """PTS の集まりは同じで、どの絵に付いているかだけが違う。復号より前に表示する絵もできない。"""
    _, playlist, clip, scan = genuine
    aus = scan.aus
    pairs = [
        (a, b)
        for a in range(len(aus))
        for b in range(a + 1, min(a + 5, len(aus)))
        if not aus[a].head and not aus[b].head and aus[a].pts >= aus[b].dts and aus[b].pts >= aus[a].dts
    ]
    assert len(pairs) > 20
    for a, b in pairs:
        assert_only(judge(scan._replace(aus=swapped(aus, a, b)), playlist, clip), "表示の順", "番目")


def test_display_order_in_stream(ts, verdict):
    """PES の PTS のバイトを入れ替える。"""
    due = [(ts.body(VIDEO, n)[7] >> 6 == 3, decode_time(ts.body(VIDEO, n)), show_time(ts.body(VIDEO, n))) for n in range(90)]
    a, b = next(
        (a, b)
        for a in range(5, 90)
        for b in range(a + 1, min(a + 5, 90))
        if due[a][0] and due[b][0] and due[a][2] >= due[b][1] and due[b][2] >= due[a][1]
        and b"\0\0\1\x67" not in ts.body(VIDEO, a) + ts.body(VIDEO, b)
    )  # fmt: skip
    first, second = ts.body(VIDEO, a)[9:14], ts.body(VIDEO, b)[9:14]
    ts.patch(VIDEO, a, 9, second)
    ts.patch(VIDEO, b, 9, first)
    assert_only(verdict(ts), "表示の順")


def show_time(body):
    t = body[9:14]
    return (t[0] >> 1 & 7) << 30 | (t[1] << 8 | t[2]) >> 1 << 15 | (t[3] << 8 | t[4]) >> 1


def test_order_across_idr(genuine):
    """IDR より前の絵が、IDR より後に表示される。絵の番号は IDR で数え直すので、区切りをまたいでも確かめる。"""
    _, playlist, clip, scan = genuine
    idr = next(n for n, au in enumerate(scan.aus) if au.idr and n)
    lines = judge(scan._replace(aus=swapped(scan.aus, idr - 1, idr + 1)), playlist, clip)
    assert any("表示の順" in line for line in lines), lines


def test_shown_before_decoded(genuine):
    """DTS が揃って遅れ、復号する前に表示する絵がある。"""
    _, playlist, clip, scan = genuine
    late = scan._replace(aus=[au._replace(dts=au.dts + 6006) for au in scan.aus])
    assert_only(judge(late, playlist, clip), "等間隔")


def test_dts_backwards(ts, verdict):
    """前のピクチャーと同じ DTS。"""
    nth = next(n for n in range(40, 90) if ts.body(VIDEO, n)[7] >> 6 == 3)
    before = decode_time(ts.body(VIDEO, nth - 1))
    data = 1 << 36 | (before >> 30) << 33 | (before >> 15 & 0x7FFF) << 17 | (before & 0x7FFF) << 1 | 0x100010001
    ts.patch(VIDEO, nth, 14, data.to_bytes(5, "big"))
    assert decode_time(ts.body(VIDEO, nth)) == before
    assert any("DTS" in line and "後戻り" in line for line in verdict(ts))


def test_audio_backwards(ts, verdict):
    ts.patch(AUDIO, 21, 9, ts.body(AUDIO, 20)[9:14])
    lines = verdict(ts)
    assert any("音声の PTS" in line and "後戻り" in line for line in lines), lines
    assert any("隙間なく" in line for line in lines), lines


def test_audio_gap(ts, verdict):
    """音声の PTS が 1 目盛りだけ進んでいる。"""
    body = ts.body(AUDIO, 20)
    ts.patch(AUDIO, 20, 13, bytes([body[13] + 2]))
    lines = verdict(ts)
    assert_only(lines, "音声", "隙間なく")


@pytest.mark.parametrize("field, delta, ok, words", [
    ("audio_end", 0, True, []),
    ("audio_end", -2, False, ["音声の終わり"]),
    ("audio_end", 2881, False, ["音声の終わり"]),
    ("audio_start", 1, False, ["音声の始まり"]),
    ("audio_start", -2879, True, []),
    ("audio_start", -2880, False, ["音声の始まり"]),
])  # fmt: skip
def test_audio_range(genuine, field, delta, ok, words):
    _, playlist, clip, scan = genuine
    base = clip.end * 2 if field == "audio_end" else clip.start * 2
    assert_only(judge(scan._replace(**{field: base + delta}), playlist, clip), *words)


@pytest.mark.parametrize("find, changes, words", [
    (lambda au: au.idr, dict(idr=False), ["最初が IDR"]),
    # 途中からでも復号を始められるが、IDR ではない
    (lambda au: au.idr, dict(idr=False, recovery=True), ["最初が IDR"]),
    (lambda au: au.idr and au.dts > 0, dict(initial_delay=None), ["GOP の先頭"]),
    (lambda au: au.head and not au.idr, dict(recovery=False), ["GOP の先頭"]),
    (lambda au: au.head and not au.idr, dict(intra=False), ["GOP の先頭"]),
    (lambda au: not au.head, dict(idr=True), ["GOP の先頭"]),
    (lambda au: not au.head, dict(slices=3), ["4 スライス以上", "3"]),
    (lambda au: not au.head, dict(pic_struct=5), ["フィールドの順"]),
    (lambda au: not au.head, dict(pic_struct=None), ["フィールドの順"]),
])  # fmt: skip
def test_picture_rules(genuine, find, changes, words):
    _, playlist, clip, scan = genuine
    n = next(n for n, au in enumerate(scan.aus) if find(au))
    lines = judge(with_au(scan, n, **changes), playlist, clip)
    assert any(all(word in line for word in words) for line in lines), lines


@pytest.mark.parametrize("changes, words", [
    (dict(refs=5), ["参照フレーム", "5 枚"]),
    (dict(dpb=5), ["参照フレーム", "5 枚"]),
    (dict(level=42), ["レベル", "4.2"]),
    (dict(depth=(8, 10)), ["8 ビット"]),
    (dict(aspect=14), ["正方形"]),
    (dict(full_range=1), ["限定レンジ"]),
    (dict(color=(9, 16, 9)), ["BT.709"]),
    (dict(color=None), ["BT.709"]),
    (dict(hrd=(30_000_001, 5_000_000)), ["30Mbps", "30000001"]),
    (dict(hrd=(30_000_000, 30_000_001)), ["30Mbit", "30000001"]),
    (dict(width=1440), ["1920x1080", "1440x1080"]),
    (dict(height=1088), ["1920x1080", "1920x1088"]),
    (dict(fixed=0), ["固定フレームレート"]),
    (dict(scale=50000), ["59.94i", "インターレース"]),
    (dict(progressive=True), ["59.94i", "プログレッシブ"]),
])  # fmt: skip
def test_sps_rules(genuine, changes, words):
    _, playlist, clip, scan = genuine
    assert_only(judge(scan._replace(sps=scan.sps._replace(**changes)), playlist, clip), *words)


def test_pcr_pid_in_pmt(ts, verdict):
    def change(section):
        section[8:10] = b"\xf0\x11"
        return section

    ts.set_section(PMT, change)
    assert_only(verdict(ts), "PMT の PCR", "0x1011")


# ---------- 復号器のバッファ ----------
def test_buffer_margin(genuine):
    """宣言されたバッファを、収まるぎりぎりまで小さくしたときと、その下。"""
    _, playlist, clip, scan = genuine
    rate, size = scan.sps.hrd
    n = max(range(1, len(scan.aus)), key=lambda n: scan.aus[n].size)
    assert_only(judge(with_au(scan, n, size=size // 8 + 1), playlist, clip), "バッファ", f"{n + 1} 枚目", "間に合わない")


def test_buffer_drains(genuine):
    """1 枚ずつは収まるが、続くと最大レートでは追いつかない。"""
    _, playlist, clip, scan = genuine
    frame = scan.sps.hrd[0] * 1001 // 30000 // 8
    heavy = scan._replace(aus=[au if n < 40 else au._replace(size=frame * 6 // 5) for n, au in enumerate(scan.aus)])
    assert_only(judge(heavy, playlist, clip), "バッファ")


def test_buffer_exact(genuine):
    """最初の遅れの分だけたまった量ちょうどの絵は間に合い、1 バイト多いと間に合わない。"""
    _, playlist, clip, scan = genuine
    first = scan.aus[0].initial_delay * scan.sps.hrd[0] // 90000 // 8
    small = [au._replace(size=100) for au in scan.aus]
    for extra in (0, 1):
        aus = [small[0]._replace(size=first + extra), *small[1:]]
        # 使い切った後の GOP の先頭が、宣言どおりたまっているかも見られるので、そこまでに満たしておく
        lines = judge(scan._replace(aus=aus), playlist, clip)
        assert_only(lines, *(["バッファ", "1 枚目", "間に合わない"] if extra else []))


@pytest.mark.parametrize("change, words", [
    (lambda delay, full: full + 1, ["バッファ", "より多く"]),
    (lambda delay, full: 0, ["バッファ", "時間が 0"]),
])  # fmt: skip
def test_initial_delay(genuine, change, words):
    _, playlist, clip, scan = genuine
    full = scan.sps.hrd[1] * 90000 // scan.sps.hrd[0]
    lines = judge(with_au(scan, 0, initial_delay=change(scan.aus[0].initial_delay, full)), playlist, clip)
    assert_only(lines, *words)


def test_initial_delay_promises_too_much(genuine):
    """GOP の先頭で、実際にたまっているより多くたまっていると言う。そこから再生を始めると足りなくなる。"""
    _, playlist, clip, scan = genuine
    rate, size = scan.sps.hrd
    n = next(n for n, au in enumerate(scan.aus) if au.head and n)
    full = size * 90000 // rate
    aus = list(scan.aus)
    aus[n - 1] = aus[n - 1]._replace(size=size // 8 * 3 // 4)
    aus[n] = aus[n]._replace(initial_delay=full)
    assert_only(judge(scan._replace(aus=aus), playlist, clip), "バッファ", f"{n + 1} 枚目", "より多く")


def test_24p_with_field_order(iso_24p):
    """プログレッシブの絵に、上のフィールドが先という印が付いている。"""
    data, playlist, clip = parts(iso_24p)
    scan = stream.scan(Memory(data))
    for value, ok in ((0, True), (3, False)):
        marked = scan._replace(aus=[au._replace(pic_struct=value) for au in scan.aus])
        assert_only(judge(marked, playlist, clip), *([] if ok else ["フィールドの順", "3"]))


# ---------- 読めない構造 ----------
def at_packet(offset, data, pid=VIDEO, nth=500):
    def change(ts):
        ts.packets[ts.where(pid)[nth]][offset : offset + len(data)] = data

    return change


def on_packet(offset, mask, pid=VIDEO, nth=500):
    """パケットの 1 バイトの、mask のビットを反転する。"""

    def change(ts):
        ts.packets[ts.where(pid)[nth]][offset] ^= mask

    return change


def on_pes(pid, nth, offset, data):
    return lambda ts: ts.patch(pid, nth, offset, data)


def on_es(find, skip, data):
    """2 枚目からのピクチャーのうち、find が最初にある 1 枚の、find から skip バイト目を data にする。"""

    def change(ts):
        nth = next(n for n in range(1, 90) if find in ts.body(VIDEO, n))
        at = ts.body(VIDEO, nth).index(find) + skip
        ts.patch(VIDEO, nth, at, data)

    return change


def on_slice(ts):
    """2 番目と 3 番目のスライスの先頭（first_mb_in_slice から始まる）を入れ替える。"""
    body = ts.body(VIDEO, 5)
    heads = [n + 4 for n in range(len(body) - 4) if body[n : n + 3] == b"\0\0\1" and body[n + 3] & 31 == 1]
    a, b = heads[1:3]
    ts.patch(VIDEO, 5, a, body[b : b + 4])
    ts.patch(VIDEO, 5, b, body[a : a + 4])


def on_section(pid, change):
    def run(ts):
        def edit(section):
            change(section)
            return section

        ts.set_section(pid, edit)

    return run


def put(offset, data):
    def change(section):
        section[offset : offset + len(data)] = data

    return change


def on_second_slice(ts):
    """2 番目のスライスだけ frame_num を変える。first_mb の長さが違っても、後ろの項目の値は同じはず。"""
    nth = next(n for n in range(3, 90) if b"\0\0\1\x01" in ts.body(VIDEO, n))
    body = ts.body(VIDEO, nth)
    at = body.index(b"\0\0\1\x01", body.index(b"\0\0\1\x01") + 4) + 4
    value = int.from_bytes(body[at : at + 8], "big")
    bits = f"{value:064b}"
    pos = 0
    for _ in range(3):  # first_mb、slice_type、PPS
        zeros = bits.index("1", pos) - pos
        pos += 2 * zeros + 1
    ts.patch(VIDEO, nth, at, (value ^ 1 << 63 - pos).to_bytes(8, "big"))


def drop(pid, part=slice(None)):
    """パケットを全部（part があれば、そこだけ）、空のパケットに変える。"""

    def change(ts):
        assert len(ts.where(pid)) > 3
        for n in ts.where(pid)[part]:
            ts.packets[n][:] = b"\x47\x1f\xff\x10" + b"\xff" * 184

    return change


def on_every_audio(offset, mask):
    """どの AC-3 のフレームも、同じところのビットを反転する。offset は同期語からの位置（負なら後ろから）。"""

    def change(ts):
        for nth in range(sum(ts.packets[n][1] >> 6 & 1 for n in ts.where(AUDIO))):
            at = 17 + offset if offset >= 0 else len(ts.body(AUDIO, nth)) + offset
            ts.patch(AUDIO, nth, at, bytes([ts.body(AUDIO, nth)[at] ^ mask]))

    return change


def ac3_residue(data):
    """x^16 + x^15 + x^2 + 1 の割り算をそのまま行った余り。"""
    value = int.from_bytes(data, "big") << 16
    for n in range(len(data) * 8 + 15, 15, -1):
        if value >> n & 1:
            value ^= 0x18005 << n - 16
    return value


def sign_ac3(frame):
    """2 つの CRC を正しい値にする。"""
    frame = bytearray(frame)
    words = len(frame) // 2
    middle = 2 * (words // 2 + words // 8)
    frame[2:4] = b"\0\0"
    want = ac3_residue(frame[2:middle])
    # CRC1 は先頭にあるので、余りがちょうど打ち消し合うビットの組を選ぶ
    combos = {0: 0}
    for bit in range(16):
        effect = ac3_residue((1 << bit).to_bytes(2, "big") + bytes(middle - 4))
        combos.update({have ^ effect: used | 1 << bit for have, used in combos.items()})
    frame[2:4] = combos[want].to_bytes(2, "big")
    frame[-2:] = ac3_residue(frame[2:-2]).to_bytes(2, "big")
    return bytes(frame)


def mono_frame(ts):
    """1 つのフレームだけがモノラル。CRC は正しい。"""
    frame = bytearray(ts.body(AUDIO, 30)[17:])
    assert sign_ac3(frame) == frame
    frame[6] = 0x20
    ts.patch(AUDIO, 30, 17, sign_ac3(frame))


def on_every_pps(data):
    """どの PPS も、NAL のヘッダーのすぐ後ろを data にする。"""

    def change(ts):
        found = [n for n in range(len(ts.video_starts())) if b"\0\0\1\x68" in ts.body(VIDEO, n)]
        assert len(found) > 2
        for n in found:
            ts.patch(VIDEO, n, ts.body(VIDEO, n).index(b"\0\0\1\x68") + 4, data)

    return change


def after_first(pid, change):
    """最初の表だけは元のまま、残りを変える。"""

    def run(ts):
        first = ts.where(pid)[0]
        keep = bytes(ts.packets[first])
        change(ts)
        ts.packets[first][:] = keep

    return run


def long_adaptation(ts):
    """パケットに収まらない大きさのアダプテーションフィールド。"""
    p = ts.packets[ts.where(VIDEO)[500]]
    p[3] |= 0x20
    p[4:6] = b"\xc8\x00"


def short_pcr(ts):
    """PCR があると言いながら、大きさが 1 バイトしか無いアダプテーションフィールド。"""
    p = ts.packets[ts.where(PCR)[5]]
    p[3:6] = bytes([0x30 | (p[3] + 1) & 15, 1, 0x10])


def on_section_size(value):
    return at_packet(6, value.to_bytes(2, "big"), PMT, 0)


def pcr_on_video(ts):
    n = ts.where(PCR)[5]
    before = max(v for v in ts.where(VIDEO) if v < n)
    ts.packets[n][1:4] = b"\x10\x11" + bytes([0x20 | ts.packets[before][3] & 15])


ANOTHER_AUDIO = bytes.fromhex("81f101f00a050441432d33810208 3c".replace(" ", ""))
BROKEN = {
    "sync": (at_packet(0, b"\x46"), ["同期"]),
    "error": (on_packet(1, 0x80), ["壊れている印"]),
    "scrambled": (on_packet(3, 0x80), ["暗号化"]),
    "no-payload-kind": (on_packet(3, 0x10), ["中身の種類"]),
    "adaptation-long": (long_adaptation, ["アダプテーション"]),
    "psi-start": (on_packet(1, 0x40, PMT, 1), ["PMT", "先頭がある印"]),
    "psi-pointer": (at_packet(4, b"\1", PMT, 0), ["PMT", "先頭"]),
    "psi-syntax": (on_section_size(0x7000), ["PMT", "ヘッダー"]),
    "psi-long": (on_section_size(0xB0F0), ["PMT", "1 パケット"]),
    "psi-short": (on_section_size(0xB008), ["PMT", "1 パケット"]),
    "counter": (on_packet(3, 0x01), ["PID 0x1011", "抜けて"]),
    "audio-counter": (on_packet(3, 0x01, AUDIO, 50), ["PID 0x1100", "抜けて"]),
    "unknown-pid": (at_packet(1, b"\x12\x00", 0x1F, 0), ["知らない PID 0x1200"]),
    "discontinuity": (on_packet(5, 0x80, PCR, 5), ["時刻の切れ目"]),
    "adaptation-extension": (on_packet(5, 0x01, PCR, 5), ["読み方を知らない項目"]),
    "adaptation-size": (at_packet(4, b"\xb6", PCR, 5), ["アダプテーション"]),
    "pcr-elsewhere": (pcr_on_video, ["0x1011", "PCR が PID"]),
    "pcr-value": (at_packet(10, b"\x7f\xff", PCR, 5), ["PCR の値"]),
    "pcr-cut": (short_pcr, ["PCR が途中で切れて"]),
    "no-pcr": (drop(PCR), ["最初の PCR より前"]),
    "no-pat": (drop(0), ["PMT が PAT より前"]),
    "no-pmt": (drop(PMT), ["最初の映像か音声より前", "PMT"]),
    "late-pat": (drop(0, slice(1)), ["PMT が PAT より前"]),
    "late-pmt": (drop(PMT, slice(1)), ["最初の映像か音声より前", "PMT"]),
    "no-video": (drop(VIDEO), ["映像が無い"]),
    "no-audio": (drop(AUDIO), ["音声が無い"]),
    "headless-audio": (on_packet(1, 0x40, AUDIO, 0), ["PID 0x1100", "途中から"]),
    "pat-crc": (at_packet(14, b"\x02", 0, 0), ["PAT", "CRC"]),
    "pat-table": (on_section(0, put(0, b"\x01")), ["PAT", "先頭"]),
    "pat-program": (on_section(0, put(14, b"\xe1\x01")), ["PAT", "番組"]),
    "pat-number": (on_section(0, put(12, b"\0\2")), ["番組の番号", "PAT", "PMT"]),
    "pmt-number": (on_section(PMT, put(3, b"\0\2")), ["番組の番号", "PAT", "PMT"]),
    "pat-sit": (on_section(0, put(10, b"\xe0\x10")), ["PAT", "番組"]),
    "pat-changes": (after_first(0, on_section(0, put(3, b"\0\1"))), ["PAT が途中で"]),
    "pat-later-pid": (after_first(0, on_section(0, put(14, b"\xe1\x01"))), ["PAT が途中で"]),
    "pat-stuffing": (at_packet(100, b"\0", 0, 0), ["PAT", "続き"]),
    "pat-reserved": (on_section(0, put(5, b"\x01")), ["PAT", "予約"]),
    "pat-reserved-high": (on_section(0, put(5, b"\x41")), ["PAT", "予約"]),
    "pmt-reserved": (on_section(PMT, put(5, b"\x81")), ["PMT", "予約"]),
    "pat-odd": (on_section(0, lambda s: s.extend(b"\0\0")), ["PAT", "切れて"]),
    "pmt-copy-never": (on_section(PMT, put(22, b"\xfd")), ["PMT", "コピー"]),
    "pmt-unknown-descriptor": (on_section(PMT, put(18, b"\x89")), ["PMT", "記述子"]),
    "pat-two": (on_section(0, lambda s: s.extend(b"\0\2\xe1\1")), ["PAT", "番組"]),
    "pmt-crc": (at_packet(20, b"\x7f", PMT, 0), ["PMT", "CRC"]),
    "pmt-section": (on_section(PMT, put(6, b"\x01")), ["PMT", "分割"]),
    "pmt-next": (on_section(PMT, put(5, b"\xc0")), ["PMT", "有効"]),
    "pmt-hdmv": (on_section(PMT, put(14, b"XXXX")), ["PMT", "HDMV"]),
    "pmt-descriptor": (on_section(PMT, put(13, b"\x7f")), ["PMT", "記述子"]),
    "pmt-end": (on_section(PMT, lambda s: s.extend(b"\x81\xf1\x01\xf0\x7f")), ["PMT", "切れて"]),
    "video-stream-id": (on_pes(VIDEO, 30, 3, b"\xe1"), ["映像", "stream_id", "0xE1"]),
    "audio-stream-id": (on_pes(AUDIO, 30, 3, b"\xbd"), ["音声", "stream_id", "0xBD"]),
    "audio-extension": (on_pes(AUDIO, 30, 16, b"\x72"), ["音声", "拡張"]),
    "pes-time-mark": (on_pes(AUDIO, 30, 9, b"\x31"), ["音声", "PTS / DTS を読めない"]),
    "pes-padding": (on_pes(AUDIO, 30, 8, b"\x09"), ["音声", "知らない続き"]),
    "es-first-byte": (on_es(b"\0\0\0\1\x09", 0, b"\1"), ["AUD", "先頭"]),
    "pes-start": (on_pes(VIDEO, 30, 2, b"\x02"), ["映像", "PES の先頭"]),
    "pes-size": (on_pes(AUDIO, 30, 5, b"\x00"), ["音声", "大きさ"]),
    "pes-scrambled": (on_pes(AUDIO, 30, 6, b"\x94"), ["音声", "暗号化"]),
    "pes-no-pts": (on_pes(AUDIO, 30, 7, b"\x01"), ["音声", "PTS が無い"]),
    "pes-flags": (on_pes(AUDIO, 30, 7, b"\x91"), ["音声", "読み方を知らない"]),
    "pes-marker": (on_pes(AUDIO, 30, 13, b"\x00"), ["音声", "PTS / DTS を読めない"]),
    "no-aud": (on_es(b"\0\0\1\x09", 3, b"\x0a"), ["NAL の種類"]),
    "late-aud": (on_es(b"\0\0\0\1\x09", 3, b"\x02"), ["AUD", "先頭"]),
    "aud-type": (on_es(b"\0\0\1\x09", 4, b"\x10"), ["AUD", "スライスと合わない"]),
    "forbidden-bit": (on_es(b"\0\0\1\x09", 3, b"\x89"), ["NAL が壊れて"]),
    "filler": (on_es(b"\0\0\1\x06", 3, b"\x0c"), ["NAL の種類"]),
    "sps-changes": (on_es(b"\0\0\1\x67", 5, b"\x10"), ["SPS か PPS が途中で"]),
    "pps-changes": (on_es(b"\0\0\1\x68", 5, b"\xff"), ["SPS か PPS が途中で"]),
    "pps-review": (on_every_pps(b"\xe0\0\0\0"), ["PPS", "切れて"]),
    "pps-id": (on_every_pps(b"\x59"), ["PPS"]),
    "sei-sps": (on_es(b"\0\0\1\x06\0", 6, b"\x5f"), ["SEI", "無い SPS"]),
    "sps-unreferenced": (on_es(b"\0\0\1\x67", 3, b"\x07"), ["参照"]),
    "slice-order": (on_slice, ["上から順"]),
    "slice-mixed": (on_second_slice, ["1 枚の絵", "番号"]),
    "slice-pps": (on_es(b"\0\0\1\x01", 4, b"\xd7"), ["PPS"]),
    "ac3-sync": (on_pes(AUDIO, 30, 17, b"\0"), ["音声", "フレームの先頭"]),
    "ac3-rate": (on_pes(AUDIO, 30, 21, b"\x5e"), ["音声", "44.1kHz"]),
    "ac3-crc1": (on_every_audio(2, 0xFF), ["音声", "CRC1"]),
    "ac3-first-part": (on_every_audio(1100, 0x01), ["音声", "CRC1"]),
    "ac3-crc2": (on_every_audio(-1, 0x01), ["音声", "CRC2"]),
    "ac3-last-part": (on_every_audio(1120, 0x01), ["音声", "CRC2"]),
    "ac3-one-frame": (on_pes(AUDIO, 60, 700, b"\x12\x34\x56"), ["音声", "CRC1"]),
    "ac3-size": (on_pes(AUDIO, 30, 21, b"\x3f"), ["音声", "大きさ"]),
    "ac3-kind": (on_pes(AUDIO, 30, 22, b"\x41"), ["音声", "bsmod 1"]),
    "ac3-bsid": (on_pes(AUDIO, 30, 22, b"\x50"), ["音声", "bsid 10"]),
    "ac3-dual-mono": (on_pes(AUDIO, 30, 23, b"\x00"), ["音声", "デュアルモノ"]),
    "ac3-mono-midway": (mono_frame, ["音声", "途中で変わって"]),
    "ac3-cut": (on_pes(AUDIO, 30, 21, b"\x20"), ["音声", "切れて"]),
}


@pytest.mark.parametrize("name", BROKEN)
def test_unreadable(ts, name):
    change, words = BROKEN[name]
    change(ts)
    with pytest.raises(udf.ERRORS) as e:
        ts.scan()
    assert all(word in str(e.value) for word in words), e.value


def test_pmt_changes(ts):
    """2 回目からの PMT だけが違う。"""
    whole = [bytes(ts.packets[n]) for n in ts.where(PMT)]
    ts.set_section(PMT, lambda s: s + b"")
    assert whole == [bytes(ts.packets[n]) for n in ts.where(PMT)]
    first = ts.where(PMT)[0]
    keep = bytes(ts.packets[first])
    on_section(PMT, put(8, b"\xf0\x11"))(ts)
    ts.packets[first][:] = keep
    with pytest.raises(udf.FormatError, match="PMT が途中で"):
        ts.scan()


@pytest.mark.parametrize("pid", [0, PMT])
@pytest.mark.parametrize("part", [slice(1, None), slice(5, 6), slice(-2, None)])
def test_missing_tables(ts, verdict, pid, part):
    """最初のものだけ、途中の 1 つだけ、終わりの 2 つだけの欠け。"""
    drop(pid, part)(ts)
    # 送られなかっただけで、途中で失われたのではないので、連続番号は続いている
    for count, n in enumerate(ts.where(pid)):
        ts.packets[n][3] = ts.packets[n][3] & 0xF0 | count & 15
    assert_only(verdict(ts), "PAT と PMT", "間隔")


@pytest.mark.parametrize("gap, ok", [(150 * 27_000, True), (150 * 27_000 + 1, False)])
def test_table_gap(genuine, gap, ok):
    _, playlist, clip, scan = genuine
    assert_only(judge(scan._replace(psi_gap=gap), playlist, clip), *([] if ok else ["PAT と PMT", "150"]))


@pytest.mark.parametrize("bit", [30, 31])
def test_copy_protection(genuine, bit):
    data = bytearray(genuine[0])
    data[192 * 100] |= 1 << bit - 24
    with pytest.raises(udf.FormatError, match="パケット 100.*コピー"):
        stream.scan(Memory(bytes(data)))


@pytest.mark.parametrize("size", [0, 192, 6144 * 3 + 192, 6144 * 3 + 1])
def test_size(genuine, size):
    with pytest.raises(udf.FormatError, match="6144"):
        stream.scan(Memory(genuine[0][:size]))


def test_cut_at_any_unit(genuine):
    """途中で切れた m2ts は、どこで切れていても合格にならない。"""
    data, playlist, clip, _ = genuine
    for size in range(6144, len(data), 6144 * 97):
        try:
            scan = stream.scan(Memory(data[:size]))
        except udf.ERRORS:
            continue
        assert judge(scan, playlist, clip._replace(packets=scan.packets)), size


def test_second_audio_in_pmt(ts, verdict):
    ts.set_section(PMT, lambda s: s + ANOTHER_AUDIO)
    assert_only(verdict(ts), "PMT", "形式")


@pytest.mark.parametrize("find, skip, data", [
    (b"HDMV\xff\x1b", 6, b"\x54"),  # 720p
    (b"HDMV\xff\x1b", 6, b"\x41"),  # 23.976
    (b"\x1b\xf0\x11", 0, b"\x02"),  # MPEG-2
    (b"\x81\xf1\x00", 1, b"\xf1\x01"),  # PID
    (b"\x81\x04\x08", 2, b"\x28"),  # 44.1kHz
    (b"\x81\x04\x08", 4, b"\x02"),  # モノラル
    (b"\x81\x04\x08", 3, b"\x28"),  # 192kbps
])  # fmt: skip
def test_pmt_attributes(ts, verdict, find, skip, data):
    def change(section):
        at = section.index(find) + skip
        section[at : at + len(data)] = data

    on_section(PMT, change)(ts)
    assert_only(verdict(ts), "PMT", "形式")


def test_pmt_aspect(ts):
    def change(section):
        section[section.index(b"HDMV\xff\x1b") + 7] = 0x2F

    on_section(PMT, change)(ts)
    with pytest.raises(udf.FormatError, match="PMT.*16:9"):
        ts.scan()


@pytest.mark.parametrize("kind", [0, 6])
def test_missing_sei(ts, verdict, kind):
    """GOP の先頭の、バッファの SEI（0）か復号を始められる印の SEI（6）を、別の種類に変える。"""
    nth = next(n for n in range(1, 90) if b"\0\0\1\x67" in ts.body(VIDEO, n) and b"\0\0\1\x65" not in ts.body(VIDEO, n))
    body = ts.body(VIDEO, nth)
    at = body.index(b"\0\0\1\x06" + bytes([kind]))
    ts.patch(VIDEO, nth, at + 4, b"\x2f")
    assert_only(verdict(ts), "GOP の先頭から", f"{nth + 1} 枚目")


def test_huge_picture(ts):
    """終わらない PES で、メモリを使い切らない。"""
    head = bytes(ts.packets[ts.video_starts()[0]])
    packets = [bytes(ts.packets[ts.where(pid)[0]]) for pid in (PCR, 0, PMT)] + [head]
    for n in range(1, 32 * 700 - 3):
        packets.append(b"\x47\x10\x11" + bytes([0x10 | (head[3] + n) & 15]) + b"\xaa" * 184)
    out = [struct.pack(">I", n * 900) + p for n, p in enumerate(packets)]
    with pytest.raises(udf.FormatError, match="PES が大きすぎる"):
        stream.scan(Memory(b"".join(out)))


@pytest.mark.parametrize("call, words", [
    (lambda: stream.Pictures().read(b"\0\0\0\1\x09\x10\0\0\1\0\0\1\x65"), "空の NAL"),
    (lambda: stream.Pictures().read(b"\0\0\0\1\x09\x10\0\0\1\x65\x88"), "SPS と PPS が無い"),
    (lambda: list(stream.read_sei(b"\x06\x00\x20\x80")), "SEI: 途中"),
    (lambda: stream.read_ac3(b""), "切れて"),
    (lambda: stream.read_ac3(ac3_frame(30, 448) + ac3_frame(20, 192)), "途中で変わって"),
    (lambda: stream.read_descriptors(b"\5", "PMT"), "PMT: 記述子"),
    (lambda: stream.read_time(b"\x10\0\1", 1, "映像"), "映像: PTS / DTS"),
    (lambda: stream.read_pes(b"\0\0\1\xe0", 0xE0, b"", "映像"), "映像: PES の先頭"),
    (lambda: stream.Bits(bytes(8), "SPS").ue(), "SPS: 値が大きすぎる"),
])  # fmt: skip
def test_short_or_odd_data(call, words):
    with pytest.raises(udf.FormatError, match=words):
        call()


def ac3_frame(code, kbps):
    return (b"\x0b\x77\0\0" + bytes([code, 0x40, 0x40])).ljust(kbps * 4, b"\0")


def test_too_many_pictures(genuine, monkeypatch):
    monkeypatch.setattr(stream, "MAX_PICTURES", 89)
    with pytest.raises(udf.FormatError, match="89 枚より多い"):
        stream.scan(Memory(genuine[0]))


# ---------- SPS と PPS ----------
# H.264 7.3.2.1.1 と付録 E の並び。値が None の項目は、書かないもの
SPS_FIELDS = [
    ("profile", 8, 100), ("constraints", 8, 0), ("level", 8, 41), ("sps_id", "ue", 0), ("chroma", "ue", 1),
    ("luma_depth", "ue", 0), ("chroma_depth", "ue", 0), ("lossless", 1, 0), ("scaling", 1, 0), ("lists", "raw", ""),
    ("frame_num", "ue", 0), ("poc_type", "ue", 0), ("poc_lsb", "ue", 2), ("refs", "ue", 4), ("gaps", 1, 0),
    ("width", "ue", 119), ("height", "ue", 33), ("frame_mbs_only", 1, 0), ("mbaff", 1, 1), ("direct", 1, 1),
    ("crop", 1, 1), ("left", "ue", 0), ("right", "ue", 0), ("top", "ue", 0), ("bottom", "ue", 2), ("vui", 1, 1),
    ("aspect", 1, 1), ("aspect_idc", 8, 1), ("overscan", 1, 0), ("signal", 1, 1), ("format", 3, 5), ("range", 1, 0),
    ("color", 1, 1), ("primaries", 8, 1), ("transfer", 8, 1), ("matrix", 8, 1), ("chroma_loc", 1, 0), ("loc_top", "ue", None), ("loc_bottom", "ue", None),
    ("timing", 1, 1), ("ticks", 32, 1001), ("scale", 32, 60000), ("fixed", 1, 1), ("nal_hrd", 1, 1),
    ("cpb_count", "ue", 0), ("rate_scale", 4, 0), ("size_scale", 4, 0), ("rate", "ue", 468749), ("size", "ue", 312499),
    ("cbr", 1, 0), ("initial", 5, 23), ("removal", 5, 9), ("output", 5, 6), ("offset", 5, 24), ("vcl_hrd", 1, 0),
    ("low_delay", 1, 0), ("pic_struct", 1, 1), ("restriction", 1, 1), ("motion", 1, 1), ("bytes", "ue", 0),
    ("bits", "ue", 0), ("mv_h", "ue", 11), ("mv_v", "ue", 11), ("reorder", "ue", 2), ("dpb", "ue", 4),
]  # fmt: skip


def ue_code(value):
    code = f"{value + 1:b}"
    return "0" * (len(code) - 1) + code


# 7.3.2.2 の並び。既定は、x264 が 23.976p で書く PPS
PPS_FIELDS = [
    ("pps_id", "ue", 0), ("sps_id", "ue", 0), ("cabac", 1, 1), ("bottom", 1, 0), ("groups", "ue", 0),
    ("l0", "ue", 3), ("l1", "ue", 0), ("weighted", 1, 1), ("bipred", 2, 2), ("qp", "se", -10), ("qs", "se", 0),
    ("chroma", "se", -2), ("deblocking", 1, 1), ("intra", 1, 0), ("redundant", 1, 0),
    ("transform", 1, 1), ("scaling", 1, 0), ("lists", "raw", ""), ("second", "se", -2),
]  # fmt: skip


def write_sps(**changes):
    return write_nal(0x67, SPS_FIELDS, changes)


def write_pps(**changes):
    return write_nal(0x68, PPS_FIELDS, changes)


def write_nal(head, fields, changes):
    names = [name for name, _, _ in fields]
    assert set(changes) <= set(names)
    bits = ""
    for name, kind, value in fields:
        value = changes.get(name, value)
        if value is None:
            continue
        if kind == "raw":
            bits += value
        elif kind == "ue":
            bits += ue_code(value)
        elif kind == "se":
            bits += ue_code(2 * value - 1 if value > 0 else -2 * value)
        else:
            bits += f"{value:0{kind}b}"
    bits += "1"
    bits += "0" * (-len(bits) % 8)
    raw = int(bits, 2).to_bytes(len(bits) // 8, "big")
    # エミュレーション防止バイト（7.4.1）
    out = bytearray([head])
    for byte in raw:
        if out[-2:] == b"\0\0" and byte <= 3:
            out.append(3)
        out.append(byte)
    return bytes(out)


def test_sps_same_as_genuine(genuine):
    sps = genuine[3].sps
    same = dict(refs=sps.refs, frame_num=sps.frame_num_bits - 4, poc_lsb=sps.poc_bits - 4, initial=sps.initial_bits - 1)
    same["reorder"] = sps.reorder
    assert stream.parse_sps(write_sps(**same)) == sps


NO_CROP = dict(crop=0, left=None, right=None, top=None, bottom=None)


@pytest.mark.parametrize("changes, expected", [
    (dict(right=4), dict(width=1912)),
    (NO_CROP, dict(height=1088)),
    (dict(frame_mbs_only=1, mbaff=None, height=67, bottom=4), dict(height=1080, progressive=True)),
    (dict(poc_type=2, poc_lsb=None), dict(poc_bits=None)),
    (dict(poc_lsb=12, frame_num=3), dict(poc_bits=16, frame_num_bits=7)),
    (dict(luma_depth=2), dict(depth=(10, 8))),
    (dict(aspect=0, aspect_idc=None), dict(aspect=0)),
    (dict(signal=0, format=None, range=None, color=None, primaries=None, transfer=None, matrix=None), dict(color=None)),
    (dict(range=1), dict(full_range=1)),
    (dict(chroma_loc=1, loc_top=5, loc_bottom=0), {}),
    (dict(primaries=9, transfer=16, matrix=9), dict(color=(9, 16, 9))),
    (dict(rate_scale=1, size_scale=2), dict(hrd=(60_000_000, 20_000_000))),
    (dict(removal=23, output=23), dict(delay_bits=48)),
    (dict(initial=15), dict(initial_bits=16)),
    (dict(restriction=0, motion=None, bytes=None, bits=None, mv_h=None, mv_v=None, reorder=None, dpb=None),
     dict(reorder=None, dpb=None)),
    # 量子化の表が 1 つだけあり、2 つ目の値から先は同じ（delta_scale が -8 で終わり）
    (dict(scaling=1, lists="1" + "1" + "000010001" + "0" * 7), {}),
])  # fmt: skip
def test_sps_fields(changes, expected):
    plain = stream.parse_sps(write_sps())
    assert stream.parse_sps(write_sps(**changes)) == plain._replace(**expected)


@pytest.mark.parametrize("changes, words", [
    (dict(profile=77), "77"),
    (dict(chroma=2), "4:2:0"),
    (dict(lossless=1), "ロスレス"),
    (dict(poc_type=1), "表示順"),
    (dict(gaps=1), "フレーム番号"),
    (dict(left=1), "左か上"),
    (dict(top=1), "左か上"),
    (dict(vui=0), "VUI"),
    (dict(aspect_idc=255), "縦横比"),
    (dict(timing=0), "フレームレートが無い"),
    (dict(frame_num=13), "桁数"),
    (dict(poc_lsb=13), "桁数"),
    (dict(ticks=0), "フレームレートが 0"),
    (dict(scale=0), "フレームレートが 0"),
    (dict(nal_hrd=0), "HRD が無い"),
    (dict(cpb_count=1), "1 組でない"),
    (dict(low_delay=1), "低遅延"),
    (dict(constraints=1), "予備"),
    (dict(sps_id=32), "番号"),
    (dict(frame_mbs_only=0, direct=0), "8x8"),
    (dict(format=6), "映像の種類"),
    (dict(chroma_loc=1, loc_top=6, loc_bottom=0), "色の位置"),
    (dict(chroma_loc=1, loc_top=0, loc_bottom=6), "色の位置"),
    (dict(bytes=17), "範囲"),
    (dict(bits=17), "範囲"),
    (dict(mv_h=16), "範囲"),
    (dict(mv_v=16), "範囲"),
    (dict(reorder=5), "範囲"),
    (dict(refs=5), "範囲"),
    (dict(scaling=1, lists="1" + ue_code(257) + "0" * 300), "量子化"),
])  # fmt: skip
def test_bad_sps(changes, words):
    with pytest.raises(udf.FormatError, match=f"SPS: .*({words})"):
        stream.parse_sps(write_sps(**changes))


@pytest.mark.parametrize("name, parse, whole", [
    ("SPS", stream.parse_sps, write_sps()),
    ("PPS", lambda data: stream.parse_pps(data, stream.parse_sps(write_sps())), write_pps()),
])  # fmt: skip
def test_cut_or_extended_headers(name, parse, whole):
    """途中で切れたものも、後ろに続きがあるものも読まない。"""
    parse(whole)
    for size in range(1, len(whole)):
        with pytest.raises(udf.FormatError, match=name):
            parse(whole[:size])
    for more in (b"\x80", b"\1", b"\0\x80", b"\xff\xff"):
        with pytest.raises(udf.FormatError, match=f"{name}: .*終わり"):
            parse(whole + more)


def test_pps_same_as_genuine(genuine):
    """write_pps の並びが、本物の PPS をバイト単位で再現する。"""
    es = Stream(genuine[0]).body(VIDEO, 0)
    at = es.index(b"\0\0\1\x68") + 3
    assert es[at : es.index(b"\0\0\1", at)].rstrip(b"\0") == write_pps(bottom=1, weighted=0)


OLD_PPS = dict(transform=None, scaling=None, lists=None, second=None)


@pytest.mark.parametrize("changes, expected", [
    ({}, dict(id=0, bottom_order=0)),
    (dict(pps_id=255, bottom=1), dict(id=255, bottom_order=1)),
    (OLD_PPS, {}),
    (dict(l0=31, l1=31, qp=25, qs=25, chroma=12, second=12), {}),
    (dict(qp=-26, qs=-26, chroma=-12, second=-12), {}),
    (dict(scaling=1, lists="0" * 8), {}),
    (dict(transform=0, scaling=1, lists="0" * 6), {}),
])  # fmt: skip
def test_pps_fields(changes, expected):
    plain = stream.parse_pps(write_pps(), stream.parse_sps(write_sps()))
    assert stream.parse_pps(write_pps(**changes), stream.parse_sps(write_sps())) == plain._replace(**expected)


@pytest.mark.parametrize("changes, words", [
    (dict(pps_id=256), "番号"),
    (dict(sps_id=1), "無い SPS"),
    (dict(groups=1), "スライスグループ"),
    (dict(l0=32), "範囲"),
    (dict(l1=32), "範囲"),
    (dict(bipred=3), "範囲"),
    (dict(qp=26), "範囲"),
    (dict(qp=-27), "範囲"),
    (dict(qs=26), "範囲"),
    (dict(qs=-27), "範囲"),
    (dict(chroma=13), "範囲"),
    (dict(chroma=-13), "範囲"),
    (dict(second=13), "範囲"),
    (dict(second=-13), "範囲"),
    (dict(redundant=1), "予備の絵"),
    (dict(scaling=1, lists="0" * 6), "終わり|切れて"),
])  # fmt: skip
def test_bad_pps(changes, words):
    with pytest.raises(udf.FormatError, match=f"PPS: .*({words})"):
        stream.parse_pps(write_pps(**changes), stream.parse_sps(write_sps()))


# ---------- 絵の番号 ----------
def picture(kind, frame_num, lsb, *, ref=1, idr_id=0, bottom=None, first=0, field=0):
    """1 枚の絵の頭だけの映像。frame_num は 4 ビット、POC は 4 ビットで書く。"""
    # first_mb、slice_type 5・6・7、PPS 0
    code = ue_code(first) + {"P": "00110", "B": "00111", "I": "0001000"}[kind] + "1" + f"{frame_num:04b}"
    nal = 5 if idr_id is not None and kind == "I" and not frame_num and not lsb else 1
    code += str(field)  # field_pic_flag
    if nal == 5:
        code += ue_code(idr_id)
    code += f"{lsb:04b}" + ("" if bottom is None else ue_code(2 * bottom - 1 if bottom > 0 else -2 * bottom))
    code += "1" * 64
    data = int(code[: len(code) // 8 * 8], 2).to_bytes(len(code) // 8, "big")
    aud = bytes([0x09, {"I": 0x10, "P": 0x30, "B": 0x50}[kind]])
    out = b"\0\0\0\1" + aud
    if nal == 5:
        out += b"\0\0\1" + write_sps(poc_lsb=0) + b"\0\0\1" + write_pps(bottom=int(bottom is not None))
    return out + b"\0\0\1" + bytes([ref << 5 | nal]) + data


def orders(*pictures):
    reader = stream.Pictures()
    return [reader.read(p)["order"] for p in pictures]


def test_picture_order_wraps():
    """POC は 4 ビットで一周し、参照されない絵は次の基準にならない。IDR で数え直す。"""
    assert orders(
        picture("I", 0, 0),
        picture("P", 1, 6),
        picture("B", 2, 2, ref=0),
        picture("B", 2, 4, ref=0),
        picture("P", 2, 12),
        picture("P", 3, 2),  # 18
        picture("B", 4, 14, ref=0),  # 一周する前の 14
        picture("I", 4, 8),  # 24。IDR でない I は数え直さない
        picture("B", 5, 4, ref=0),  # 20
        picture("I", 0, 0, idr_id=1),
        picture("P", 1, 4),
    ) == [(1, 0), (1, 6), (1, 2), (1, 4), (1, 12), (1, 18), (1, 14), (1, 24), (1, 20), (2, 0), (2, 4)]


def test_picture_order_before_idr():
    """IDR のすぐ後ろで、IDR より前の番号になる絵。"""
    assert orders(picture("I", 0, 0), picture("B", 1, 14, ref=0)) == [(1, 0), (1, -2)]


def test_picture_order_of_fields():
    """2 つのフィールドの番号のうち、早い方がその絵の番号。"""
    assert orders(picture("I", 0, 0, bottom=1), picture("P", 1, 4, bottom=-1)) == [(1, 0), (1, 3)]


@pytest.mark.parametrize("pictures, words", [
    ([picture("I", 0, 0), picture("P", 2, 4)], "frame_num"),
    ([picture("I", 0, 0), picture("P", 1, 4, ref=0), picture("P", 2, 8)], "frame_num"),
    ([picture("I", 0, 0), picture("I", 0, 0)], "IDR の番号"),
    ([picture("I", 0, 0), picture("P", 1, 4, first=1)], "上から順"),
    ([picture("I", 0, 0), picture("P", 1, 4, field=1)], "2 つのフィールド"),
])  # fmt: skip
def test_bad_picture_numbers(pictures, words):
    """参照される絵や IDR が抜けると、番号が飛ぶ。絵の途中から始まるもの、フィールドごとの絵も読めない。"""
    with pytest.raises(udf.FormatError, match=words):
        orders(*pictures)


# ---------- 元のファイルとの照合 ----------
@pytest.fixture
def originals(iso_60i, tmp_path):
    """ISO に入れた映像と音声の写し。"""
    paths = []
    for name in ("v.264", "a.ac3"):
        shutil.copyfile(iso_60i.with_suffix(".work") / name, tmp_path / name)
        paths.append(tmp_path / name)
    return paths


def test_originals_same(check, iso_60i, originals):
    video, audio = originals
    r = check(iso_60i, "--video", video, "--audio", audio)
    assert r.returncode == 0, r.stdout + r.stderr
    same = [line for line in r.stdout.splitlines() if "元のファイル" in line]
    assert len(same) == 2 and "映像" in same[0] and "音声" in same[1]
    # 渡さなければ、比べない
    assert "元のファイル" not in check(iso_60i).stdout


@pytest.mark.parametrize("which", [0, 1])
@pytest.mark.parametrize("change", ["byte", "last", "short", "long", "empty"])
def test_originals_differ(check, iso_60i, originals, which, change):
    path = originals[which]
    data = bytearray(path.read_bytes())
    at = {"byte": 5000, "last": len(data) - 1, "short": len(data) - 1, "long": len(data), "empty": 0}[change]
    if change in ("byte", "last"):
        data[at] ^= 1
    else:
        data = data[:at] + bytes(change == "long")
    path.write_bytes(data)
    r = check(iso_60i, "--video", originals[0], "--audio", originals[1])
    assert_ng(r, ("映像", "音声")[which], "元のファイル", f"{at} バイト目")
    assert len(ng_lines(r)) == 1


@pytest.mark.parametrize("option", ["--video", "--audio"])
def test_one_original(check, iso_60i, originals, option):
    r = check(iso_60i, option, originals[option == "--audio"])
    assert r.returncode == 0
    assert r.stdout.count("元のファイル") == 1


@pytest.mark.parametrize("option", ["--video", "--audio"])
def test_original_missing(check, iso_60i, tmp_path, option):
    for path in (tmp_path / "無い", tmp_path):
        r = check(iso_60i, option, path)
        assert r.returncode == 2
        assert "開けません" in r.stderr and "結果" not in r.stdout


# ---------- 規格外の ISO ----------
X264 = (
    "bluray-compat=1:vbv-maxrate=30000:vbv-bufsize=5000:open-gop=1:slices=4:nal-hrd=vbr:aud=1:force-cfr=1"
    ":bframes=3:ref=4:min-keyint=1:keyint=30"
)
COLOR = "setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709"
INTERLACED = X264 + ":fake-interlaced=1:pic-struct=1"
FREE = INTERLACED.replace("bluray-compat=1:", "")
AC3 = "-c:a ac3 -b:a 448k -ar 48000 -ac 2"


@pytest.fixture
def build(run_make, tmp_path):
    """ffmpeg と tsMuxeR を直接動かして ISO を作る関数。既定では make と同じ正しい形になる。"""

    def run(
        x264=INTERLACED, *, size="1920x1080", vf="null", rate="30000/1001", vargs="", aargs=AC3, sound=2.0, audios=1
    ):  # fmt: skip
        video = f"testsrc2=size={size}:rate={rate},{vf},{COLOR}"
        subprocess.run(
            ["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-t", "2", "-i", video,
             "-f", "lavfi", "-t", str(sound), "-i", "sine=frequency=440", "-map", "0:v", "-c:v", "libx264", "-preset", "veryfast", "-crf", "16", "-pix_fmt", "yuv420p", "-profile:v", "high", "-level", "4.1",
             *vargs.split(),
             "-x264-params", x264, str(tmp_path / "v.264"), "-map", "1:a", *aargs.split(), str(tmp_path / "a.ac3")],
            check=True,
        )  # fmt: skip
        fps = {"30000/1001": "29.97", "24000/1001": "23.976"}.get(rate, rate)
        meta = "MUXOPT --no-pcr-on-video-pid --new-audio-pes --blu-ray --label=BAD\n"
        meta += f'V_MPEG4/ISO/AVC, "v.264", fps={fps}\n' + 'A_AC3, "a.ac3"\n'
        if audios == 2:
            shutil.copyfile(tmp_path / "a.ac3", tmp_path / "b.ac3")
            meta += 'A_AC3, "b.ac3"\n'
        (tmp_path / "bd.meta").write_text(meta)
        done = subprocess.run([str(TSMUXER), "bd.meta", "bd.iso"], cwd=tmp_path, capture_output=True, text=True)
        assert done.returncode == 0, done.stdout
        return tmp_path / "bd.iso"

    return run


BAD = {
    "720p": (dict(size="1280x720"), ["1920x1080", "1280x720"]),
    "1440": (dict(size="1440x1080", vf="setsar=4/3"), ["1920x1080", "1440x1080"]),
    "level-5.1": (dict(x264=FREE, vargs="-level 5.1"), ["レベル 5.1"]),
    "refs": (dict(x264=FREE.replace("ref=4", "ref=6"), vargs="-level 4.1"), ["参照 6 枚"]),
    "keyint": (dict(x264=INTERLACED.replace("keyint=30", "keyint=120").replace("min-keyint=120", "min-keyint=1")),
               ["GOP が 30 フレーム以内", "60"]),
    "hrd": (dict(x264=FREE.replace("30000", "60000").replace("bufsize=5000", "bufsize=60000"), vargs="-level 5.1"),
            ["HRD", "60000000"]),
    "no-hrd": (dict(x264=FREE.replace("nal-hrd=vbr:", "")), ["HRD が無い"]),
    "progressive-30": (dict(x264=X264), ["59.94i", "29.970", "プログレッシブ"]),
    "25p": (dict(x264=X264, rate="25"), ["23.976p", "25.000"]),
    "slices": (dict(x264=FREE.replace("slices=4", "slices=2")), ["4 スライス以上", "最少は 2"]),
    "bottom-first": (dict(x264=X264 + ":bff=1:pic-struct=1", vargs="-flags +ilme+ildct"), ["フィールドの順", "4"]),
    "main": (dict(vargs="-profile:v main"), ["プロファイル", "77"]),
    "10bit": (dict(x264=INTERLACED, vargs="-pix_fmt yuv420p10le -profile:v high10"), ["プロファイル", "110"]),
    "full-range": (dict(vf="setparams=range=pc"), ["限定レンジ", "全域 1"]),
    "bt2020": (dict(x264=INTERLACED + ":colorprim=bt2020"), ["BT.709", "(9, 1, 1)"]),
    "ac3-192": (dict(aargs=AC3.replace("448k", "192k")), ["448kbps", "192kbps"]),
    "ac3-mono": (dict(aargs=AC3.replace("-ac 2", "-ac 1")), ["2 チャンネル", "1 チャンネル"]),
    "ac3-5.1": (dict(aargs=AC3.replace("-ac 2", "-ac 6")), ["2 チャンネル", "6 チャンネル"]),
    "ac3-44.1": (dict(aargs=AC3.replace("48000", "44100")), ["48kHz でない", "44.1kHz"]),
    "short-audio": (dict(sound=1.5), ["音声の終わり"]),
    "long-audio": (dict(sound=2.5), ["音声の終わり"]),
    "two-audios": (dict(audios=2), ["映像 1 本、音声 2 本"]),
}  # fmt: skip


def test_build_is_good(build, check):
    """以下の規格外の ISO は、変えた 1 点のほかは正しい。"""
    r = check(build())
    assert r.returncode == 0, r.stdout


@pytest.mark.parametrize("name", BAD)
def test_bad_streams(build, check, name):
    opts, words = BAD[name]
    assert_ng(check(build(**opts)), *words)


# ---------- 速さ ----------
@pytest.fixture(scope="module")
def heavy(run_make, tmp_path_factory):
    """約 30Mbps の 60 秒の ISO。"""
    folder = tmp_path_factory.mktemp("heavy")
    subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-t", "60",
         "-i", "testsrc2=size=1920x1080:rate=30000/1001,noise=alls=40:allf=t," + COLOR,
         "-f", "lavfi", "-t", "60", "-i", "sine",
         "-map", "0:v", "-c:v", "libx264", "-preset", "ultrafast", "-b:v", "30M", "-profile:v", "high", "-level", "4.1",
         "-pix_fmt", "yuv420p", "-x264-params", INTERLACED + ":8x8dct=1", str(folder / "v.264"),
         "-map", "1:a", *AC3.split(), str(folder / "a.ac3")],
        check=True,
    )  # fmt: skip
    (folder / "bd.meta").write_text(
        "MUXOPT --no-pcr-on-video-pid --new-audio-pes --blu-ray --label=HEAVY\n"
        'V_MPEG4/ISO/AVC, "v.264", fps=29.97\nA_AC3, "a.ac3"\n'
    )
    subprocess.run([str(TSMUXER), "bd.meta", "bd.iso"], cwd=folder, check=True, capture_output=True)
    yield folder / "bd.iso"
    for name in ("bd.iso", "v.264"):
        (folder / name).unlink()


@pytest.mark.parametrize("python", ["python3", "/usr/bin/python3"])
def test_speed(heavy, python):
    assert heavy.stat().st_size > 200_000_000
    began = time.monotonic()
    with subprocess.Popen([python, "-I", str(CHECK_ISO), str(heavy)], stdout=subprocess.PIPE, text=True) as p:
        out = p.stdout.read()
        _, status, usage = os.wait4(p.pid, 0)
        p.returncode = os.waitstatus_to_exitcode(status)
    assert time.monotonic() - began < 60
    # macOS の ru_maxrss はバイト
    assert usage.ru_maxrss < 300_000_000
    # 絵が細かいので、転送レートだけは超えることがある
    assert p.returncode in (0, 3), out
    assert "GOP の先頭と 1 対 1" in out
