import struct

import bdmv
import pytest
import udf
from test_udf import assert_ng, ng_lines

INDEX = "BDMV/index.bdmv"
MOBJ = "BDMV/MovieObject.bdmv"
MPLS = "BDMV/PLAYLIST/00000.mpls"
CLPI = "BDMV/CLIPINF/00000.clpi"
M2TS = "BDMV/STREAM/00000.m2ts"

START = 27_000_000
EP_START = START * 2 // 512 * 512

# iso_30p の中の位置。test_layout が確かめる
FIRST_PLAY, TOP_MENU, TITLE_1 = 0x52, 0x5E, 0x6C  # index の項目の先頭。オブジェクトの番号は +6
OBJECT_0, OBJECT_1, OBJECT_2 = 0x36, 0x76, 0xE6  # 最初の命令。命令は 12 バイトずつ
PLAY_ITEM = 0x44
STN = PLAY_ITEM + 34
MARKS = 0x96
CLIP_INFO, SEQUENCE, PROGRAM, CPI = 0x28, 0xDC, 0xF8, 0x138
EP_COARSE, EP_FINE = CPI + 24, CPI + 48


def command(first, n):
    return first + 12 * n


def mark(n):
    return MARKS + 6 + 14 * n


def read(iso, path):
    with open(iso, "rb") as f:
        return udf.Volume(f, iso.stat().st_size).files[path].read()


# ---------- 正しい ISO ----------
def test_layout(iso_30p):
    index, mobj, mpls, clpi = (read(iso_30p, p) for p in (INDEX, MOBJ, MPLS, CLPI))
    assert [index[at : at + 8].hex() for at in (FIRST_PLAY, TOP_MENU, TITLE_1)] == [
        "4000000040000002",
        "4000000040000001",
        "4000000000000000",
    ]
    assert mobj[command(OBJECT_0, 4) :][:4].hex() == "00020000"
    assert mobj[command(OBJECT_1, 8) :][:8].hex() == "2181000000000001"
    assert mobj[command(OBJECT_2, 4) :][:8].hex() == "2181000000000000"
    assert mpls[PLAY_ITEM + 2 :][:9] == b"00000M2TS"
    assert mpls[STN : STN + 6].hex() == "002e00000101"
    assert struct.unpack_from(">I", mpls, 12)[0] == MARKS
    assert struct.unpack_from(">III", clpi, 8) == (SEQUENCE, PROGRAM, CPI)
    assert struct.unpack_from(">HH", clpi, CPI + 6)[1] == 0x1011
    assert struct.unpack_from(">I", clpi, CPI + 20)[0] == EP_FINE - (CPI + 20)


def test_parse(iso_30p):
    video, audio = bdmv.StreamAttr(0x1011, 0x1B, 4, 4), bdmv.StreamAttr(0x1100, 0x81, 3, 1)
    playlist = bdmv.parse_mpls(read(iso_30p, MPLS))
    (item,) = playlist.items
    assert (item.clip, item.in_time) == ("00000", START)
    # 6 秒と 4 秒は 180 と 120 フレーム
    assert item.out_time == START + 300 * 45045 // 30
    assert item.streams == [video, audio]
    assert playlist.marks == [bdmv.Mark(1, 0, START), bdmv.Mark(1, 0, 27_270_270)]

    clip = bdmv.parse_clpi(read(iso_30p, CLPI))
    assert clip.packets * 192 == len(read(iso_30p, M2TS))
    assert clip.rate == 6_000_000
    assert (clip.start, clip.end) == (item.in_time, item.out_time)
    assert clip.streams == [video, audio]

    assert bdmv.trace_first_play(read(iso_30p, INDEX), read(iso_30p, MOBJ)) == [0]


def test_parse_24p(iso_24p):
    playlist = bdmv.parse_mpls(read(iso_24p, MPLS))
    assert playlist.items[0].streams[0] == bdmv.StreamAttr(0x1011, 0x1B, 6, 1)
    assert [m.time for m in playlist.marks] == [START]


@pytest.mark.parametrize("name", ["iso_30p", "iso_24p"])
def test_ep_map(name, request):
    """EP_map の番地に、映像の PES の先頭があり、その PTS が（512 単位で切り捨てて）同じ。"""
    iso = request.getfixturevalue(name)
    stream = read(iso, M2TS)
    ep_map = bdmv.parse_clpi(read(iso, CLPI)).ep_map
    assert len(ep_map) >= 3
    for pts, packet in ep_map:
        ts = stream[packet * 192 + 4 : (packet + 1) * 192]
        assert ts[0] == 0x47 and struct.unpack_from(">H", ts, 1)[0] == 0x4000 | 0x1011
        pes = ts[4 + (1 + ts[4] if ts[3] & 0x20 else 0) :]
        assert pes[:3] == b"\0\0\1" and pes[7] & 0x80
        a, b, c = pes[9], *struct.unpack_from(">HH", pes, 10)
        real = (a >> 1 & 7) << 30 | (b >> 1) << 15 | c >> 1
        assert pts == real // 512 * 512


def with_ep_map(clpi, points, packets):
    """EP_map を points（PTS, パケット番号）に差し替えた clpi。"""
    fine = [(pts >> 9 & 0x7FF) << 17 | spn & 0x1FFFF for pts, spn in points]
    coarse, last = [], None
    for n, (pts, spn) in enumerate(points):
        if last != (pts >> 20, spn >> 17):
            last = pts >> 20, spn >> 17
            coarse.append(struct.pack(">II", n << 14 | pts >> 19, spn))
    counts = (1 << 34 | len(coarse) << 18 | len(fine)).to_bytes(6, "big")
    body = b"\0\1\0\1\x10\x11" + counts + struct.pack(">II", 14, 4 + 8 * len(coarse))
    body += b"".join(coarse) + b"".join(struct.pack(">I", x) for x in fine)
    out = bytearray(clpi[:CPI]) + struct.pack(">I", len(body)) + body
    struct.pack_into(">II", out, 20, len(out), 0)
    struct.pack_into(">I", out, CLIP_INFO + 16, packets)
    return bytes(out + b"\0\0\0\0")


def test_ep_map_carry(iso_30p):
    """PTS とパケット番号の下の桁が一周しても、通しの値になる。"""
    points = [(EP_START + n * 90_112, 4 + n * 50_001) for n in range(40)]
    assert points[-1][1] > 10 << 17
    clip = bdmv.parse_clpi(with_ep_map(read(iso_30p, CLPI), points, 3_000_000))
    assert clip.ep_map == points


@pytest.mark.parametrize("points", [[], [(EP_START, 4), (EP_START, 90)], [(EP_START, 90), (EP_START + 512, 90)]])
def test_ep_map_order(iso_30p, points):
    with pytest.raises(udf.FormatError, match="EP_map"):
        bdmv.parse_clpi(with_ep_map(read(iso_30p, CLPI), points, 3_000_000))


def test_chapter_count(iso_30p, check):
    for args in ((), ("--chapters", 2)):
        r = check(iso_30p, *args)
        assert r.returncode == 0, r.stdout + r.stderr
    r = check(iso_30p, "--chapters", 3)
    assert_ng(r, MPLS, "チャプターの数", "2", "3")
    assert len(ng_lines(r)) == 1


# ---------- 自動再生 ----------
MOVE_0 = "50400001 00000000 00000000"
PLAY = "42820000 00000000 0000000a"
JUMP_TITLE_1 = "21810000 00000001 00000000"


def test_loop(iso_30p, damage, check):
    r = check(damage(iso_30p, MOBJ, command(OBJECT_0, 4), bytes.fromhex(JUMP_TITLE_1)))
    assert_ng(r, "自動再生", "止まらない")
    assert len(ng_lines(r)) == 1


@pytest.mark.parametrize("n", range(5))
def test_unknown_command(iso_30p, damage, check, n):
    r = check(damage(iso_30p, MOBJ, command(OBJECT_0, n), b"\xff" * 12))
    assert_ng(r, "自動再生", f"MovieObject 0 の命令 {n}", "知らない命令")


def test_no_first_play(iso_30p, damage, check):
    r = check(damage(iso_30p, INDEX, FIRST_PLAY + 6, b"\xff\xff"))
    assert_ng(r, "自動再生", "First Playback が無い")


@pytest.mark.parametrize(
    "path, offset, data, words",
    [
        # index
        (INDEX, 0, "494e4459", ["index.bdmv", "INDX"]),
        (INDEX, 4, "30333030", ["index.bdmv", "版", "0300"]),
        (INDEX, 8, "00007000", ["index.bdmv", "外"]),
        (INDEX, 8, "00000028", ["index.bdmv", "重な"]),
        (INDEX, 12, "0000004e", ["index.bdmv", "重な"]),
        (INDEX, 0x10, "01", ["index.bdmv", "予備"]),
        (INDEX, FIRST_PLAY + 3, "01", ["First Playback", "HDMV"]),
        (INDEX, FIRST_PLAY + 8, "01", ["index.bdmv", "予備"]),
        (INDEX, TITLE_1, "50", ["Title 1", "HDMV"]),
        (INDEX, 0x28, "00000004", ["index.bdmv", "AppInfoBDMV", "切れて"]),
        (INDEX, 0x2C, "40", ["index.bdmv", "3D"]),
        (INDEX, 0x4E, "00000020", ["index.bdmv", "切れて"]),
        (INDEX, 0x4E, "00007000", ["index.bdmv", "外"]),
        (INDEX, 0x6A, "0000", ["index.bdmv", "続き"]),
        (INDEX, FIRST_PLAY, "80", ["First Playback", "HDMV"]),
        (INDEX, FIRST_PLAY + 4, "80", ["First Playback", "再生の種類"]),
        (INDEX, FIRST_PLAY + 4, "4001", ["First Playback", "予備"]),
        (INDEX, TITLE_1 + 4, "2000", ["Title 1", "予備"]),
        (INDEX, FIRST_PLAY + 6, "0003", ["First Playback", "MovieObject 3"]),
        (INDEX, TOP_MENU + 6, "ffff", ["タイトル 0"]),
        (INDEX, TITLE_1 + 6, "ffff", ["Title 1", "MovieObject 65535"]),
        # MovieObject の形
        (MOBJ, 0, "4e", ["MovieObject.bdmv", "MOBJ"]),
        (MOBJ, 4, "30313030", ["MovieObject.bdmv", "版", "0100"]),
        (MOBJ, 8, "00000028", ["MovieObject.bdmv", "重な"]),
        (MOBJ, 0x28, "000000f7", ["MovieObject.bdmv", "外"]),
        (MOBJ, 0x2C, "01", ["MovieObject.bdmv", "予備"]),
        (MOBJ, OBJECT_0 - 4, "c000", ["MovieObject 0", "リモコンの操作"]),
        (MOBJ, 0x30, "0004", ["MovieObject.bdmv", "切れて"]),
        (MOBJ, 0x30, "0002", ["MovieObject.bdmv", "続き"]),
        # 命令の流れ
        (MOBJ, command(OBJECT_0, 1), PLAY, ["自動再生", "2 回"]),
        (MOBJ, command(OBJECT_0, 3), MOVE_0, ["自動再生", "再生する命令が無い"]),
        (MOBJ, command(OBJECT_0, 4), MOVE_0, ["自動再生", "MovieObject 0", "BREAK"]),
        (MOBJ, command(OBJECT_0, 1) + 1, "c0", ["自動再生", "MovieObject 0 の命令 1", "書き込み先"]),
        (MOBJ, command(OBJECT_0, 1) + 4, "00001000", ["自動再生", "MovieObject 0 の命令 1", "書き込み先"]),
        (MOBJ, command(OBJECT_0, 1) + 1, "50", ["自動再生", "MovieObject 0 の命令 1", "知らない命令"]),
        (MOBJ, command(OBJECT_0, 0) + 8, "80000004", ["自動再生", "MovieObject 0 の命令 0", "レジスター"]),
        (MOBJ, command(OBJECT_2, 0) + 4, "00000005", ["自動再生", "MovieObject 0 の命令 0", "レジスター"]),
        (MOBJ, command(OBJECT_2, 0) + 8, "00000001", ["自動再生", "先頭でないチャプター"]),
        (MOBJ, command(OBJECT_1, 8) + 4, "00000002", ["自動再生", "タイトル 2"]),
        (MOBJ, command(OBJECT_1, 8) + 4, "00000000", ["自動再生", "止まらない"]),
        (MOBJ, command(OBJECT_0, 3) + 4, "00000001", ["BDMV/PLAYLIST/00001.mpls", "無い"]),
    ],
)
def test_bad_navigation(iso_30p, damage, check, path, offset, data, words):
    r = check(damage(iso_30p, path, offset, bytes.fromhex(data)))
    assert_ng(r, *words)
    assert len(ng_lines(r)) == 1


def test_register_flow(iso_30p, damage, check):
    """再生するプレイリストと移動先のタイトルを、レジスターの値と比較から決める。"""
    # Object 2 の GPR3 をプレイリスト 0 にすると、Object 1 が PLAY_PL で再生し、その後 Title 1 でもう 1 回再生する
    r = check(damage(iso_30p, MOBJ, command(OBJECT_2, 2) + 8, bytes(4)))
    assert_ng(r, "自動再生", "2 回")
    # Object 2 の GPR4 を 1 にすると、比較で飛ばされなくなった JUMP_TITLE が Title 1 へ行く
    r = check(damage(iso_30p, MOBJ, command(OBJECT_2, 3) + 8, bytes.fromhex("00000001")))
    assert r.returncode == 0, r.stdout


# ---------- プレイリストとチャプター ----------
def test_mark_out_of_range(iso_30p, damage, check):
    out_time = bdmv.parse_mpls(read(iso_30p, MPLS)).items[0].out_time
    r = check(damage(iso_30p, MPLS, mark(1) + 4, struct.pack(">I", out_time)))
    assert_ng(r, MPLS, "チャプター 2", "範囲")
    # 範囲の中でも、IDR に無いので映像の検査には落ちる
    r = check(damage(iso_30p, MPLS, mark(1) + 4, struct.pack(">I", out_time - 1)))
    (line,) = ng_lines(r)
    assert "チャプター 2" in line and "IDR" in line


def test_first_mark_not_start(iso_30p, damage, check):
    r = check(damage(iso_30p, MPLS, mark(0) + 4, struct.pack(">I", START + 1)))
    assert_ng(r, MPLS, "最初のチャプター", "先頭")
    assert len(ng_lines(r)) == 1


def test_no_marks(iso_30p, damage, check):
    r = check(damage(iso_30p, MPLS, MARKS, struct.pack(">IH", 30, 0) + bytes(28)))
    assert_ng(r, MPLS, "最初のチャプター", "先頭")


@pytest.mark.parametrize("field, delta", [(14, -1), (14, 1), (18, 1), (18, -1)])
def test_out_time_beyond_clip(iso_30p, damage, check, field, delta):
    """開始・終了時刻がクリップの外に出る、またはクリップの一部しか再生しない。"""
    at = PLAY_ITEM + field
    (old,) = struct.unpack_from(">I", read(iso_30p, MPLS), at)
    r = check(damage(iso_30p, MPLS, at, struct.pack(">I", old + delta)))
    assert_ng(r, MPLS, "クリップの最初から最後まで", str(old + delta))


def test_empty_range(iso_30p, damage, check):
    """プレイリストとクリップ情報が揃って、長さ 0 と言っている。"""
    start = struct.pack(">I", START)
    iso = damage(damage(iso_30p, MPLS, PLAY_ITEM + 18, start), CLPI, SEQUENCE + 22, start)
    assert_ng(check(iso), MPLS, "クリップの最初から最後まで")


def test_no_items(iso_30p, damage, check):
    r = check(damage(iso_30p, MPLS, 0x3A, struct.pack(">I", 6) + bytes(6)))
    assert_ng(r, MPLS, "再生するクリップが 1 つ", "実際は 0")
    assert len(ng_lines(r)) == 1


def test_missing_clip(iso_30p, damage, check):
    r = check(damage(iso_30p, MPLS, PLAY_ITEM + 2, b"00009"))
    assert_ng(r, "BDMV/CLIPINF/00009.clpi", "無い")
    assert_ng(r, "BDMV/STREAM/00009.m2ts", "ある")


@pytest.mark.parametrize(
    "offset, data, words",
    [
        (0, "00", ["MPLS"]),
        (4, "30333030", ["版", "0300"]),
        (8, "00007000", ["外"]),
        (12, "0000003a", ["重な"]),
        (16, "0000003a", ["重な"]),
        (0x14, "01", ["予備"]),
        # AppInfoPlayList
        (0x2C, "01", ["AppInfoPlayList", "予備"]),
        (0x2D, "03", ["順に再生"]),
        (0x30, "0c", ["リモコンの操作"]),
        (0x38, "c0", ["AppInfoPlayList", "設定"]),
        (0x38, "50", ["AppInfoPlayList", "設定"]),
        # PlayList
        (0x3A, "00000020", ["切れて"]),
        (0x3E, "01", ["PlayList", "予備"]),
        (0x40, "0000", ["PlayList", "続き"]),
        (0x40, "0002", ["切れて"]),
        (0x42, "0001", ["サブパス"]),
        # PlayItem
        (PLAY_ITEM, "0020", ["PlayItem", "切れて"]),
        (PLAY_ITEM + 2, "2e2e2f2e2e", ["クリップの名前"]),
        (PLAY_ITEM + 7, "464d5453", ["M2TS"]),
        (PLAY_ITEM + 11, "0011", ["つなぎ方"]),
        (PLAY_ITEM + 11, "0005", ["つなぎ方"]),
        (PLAY_ITEM + 13, "01", ["STC"]),
        (PLAY_ITEM + 22, "0c", ["リモコンの操作"]),
        (PLAY_ITEM + 30, "80", ["頭出し"]),
        (PLAY_ITEM + 31, "02", ["静止"]),
        (PLAY_ITEM + 32, "0001", ["PlayItem", "予備"]),
        # ストリームの一覧
        (STN + 2, "01", ["STN", "予備"]),
        (STN + 12, "01", ["STN", "予備"]),
        (STN + 4, "0100", ["STN", "映像 1 本、音声 0 本"]),
        (STN + 4, "0102", ["STN", "映像 1 本、音声 2 本"]),
        (STN + 4, "0002", ["STN", "映像 0 本、音声 2 本"]),
        (STN + 4, "0200", ["STN", "映像 2 本、音声 0 本"]),
        (STN + 27, "81", ["STN", "映像", "0x81"]),
        (STN + 43, "1b", ["STN", "音声", "0x1B"]),
        (STN + 6, "01", ["映像と音声のほか"]),
        (STN + 42, "028131000001", ["STN", "続き"]),
        (STN + 17, "02", ["種類 2"]),
        (STN + 27, "24", ["形式 0x24"]),
        # PlayListMark
        (MARKS, "0000001f", ["外"]),
        (MARKS + 4, "0001", ["PlayListMark", "続き"]),
        (MARKS + 4, "0003", ["PlayListMark", "切れて"]),
        (mark(1), "01", ["チャプター 2", "予備"]),
        (mark(1) + 1, "02", ["チャプター 2", "種類 2"]),
        (mark(1) + 2, "0001", ["チャプター 2", "PlayItem 1"]),
        (mark(1) + 4, "019bfcc0", ["時刻の順"]),
        (mark(1) + 8, "1011", ["チャプター 2", "ストリーム"]),
        (mark(1) + 10, "00000001", ["チャプター 2", "長さ"]),
    ],
)
def test_bad_playlist(iso_30p, damage, check, offset, data, words):
    r = check(damage(iso_30p, MPLS, offset, bytes.fromhex(data)))
    assert_ng(r, MPLS, *words)
    assert len(ng_lines(r)) == 1


# ---------- クリップ情報 ----------
@pytest.mark.parametrize(
    "offset, data, words",
    [
        (0, "00", ["HDMV"]),
        (4, "30323430", ["版", "0240"]),
        (8, "00000028", ["重な"]),
        (12, "00007000", ["外"]),
        (16, "00000000", ["CPI", "ヘッダー"]),
        (20, "00000138", ["重な"]),
        (24, "00000138", ["重な"]),
        (0x1C, "01", ["予備"]),
        # ClipInfo
        (CLIP_INFO + 20, "01", ["ClipInfo", "予備"]),
        (CLIP_INFO, "00000010", ["ClipInfo", "切れて"]),
        (CLIP_INFO + 6, "02", ["ClipInfo", "種類"]),
        (CLIP_INFO + 7, "06", ["ClipInfo", "種類"]),
        (CLIP_INFO + 11, "01", ["ClipInfo", "ATC"]),
        (CLIP_INFO + 12, "005b8d81", ["6000001", "48Mbps"]),
        (CLIP_INFO + 12, "00000000", ["48Mbps"]),
        (CLIP_INFO + 150, "00", ["ClipInfo", "HDMV"]),
        (CLIP_INFO + 151, "20", ["ClipInfo", "HDMV"]),
        # SequenceInfo
        (SEQUENCE + 5, "02", ["SequenceInfo", "切れ目"]),
        (SEQUENCE + 6, "00000001", ["SequenceInfo", "切れ目"]),
        (SEQUENCE + 10, "02", ["SequenceInfo", "切れ目"]),
        (SEQUENCE + 11, "01", ["SequenceInfo", "切れ目"]),
        (SEQUENCE + 14, "00000001", ["SequenceInfo", "切れ目"]),
        (SEQUENCE + 12, "1011", ["SequenceInfo", "PCR", "0x1011"]),
        # ProgramInfo
        (PROGRAM + 10, "0101", ["ProgramInfo", "PMT", "0x0101"]),
        (PROGRAM + 19, "20", ["ProgramInfo", "16:9"]),
        (PROGRAM + 5, "02", ["ProgramInfo", "1 つ"]),
        (PROGRAM + 6, "00000001", ["ProgramInfo", "1 つ"]),
        (PROGRAM + 12, "01", ["ProgramInfo", "続き"]),
        (PROGRAM + 12, "03", ["ProgramInfo", "切れて"]),
        (PROGRAM + 17, "02", ["ProgramInfo", "形式 0x02"]),
        # CPI
        (CPI, "00000000", ["CPI", "切れて"]),
        (CPI + 5, "02", ["CPI", "EP_map"]),
        (CPI + 4, "0011", ["CPI", "予備"]),
        (CPI + 7, "02", ["CPI", "EP_map"]),
        (CPI + 8, "1100", ["EP_map", "映像"]),
        (CPI + 11, "0c", ["EP_map", "映像"]),
        (CPI + 10, "80", ["EP_map", "予備"]),
        (CPI + 11, "44", ["EP_map", "予備"]),
        (CPI + 16, "00000005", ["EP_map", "番地"]),
        (CPI + 16, "00007000", ["EP_map", "切れて"]),
        (CPI + 20, "00000004", ["EP_map", "番地"]),
        (CPI + 20, "00007000", ["EP_map", "切れて"]),
        (EP_COARSE, "00004066", ["EP_map", "粗い"]),
        (EP_COARSE + 8, "7fff4067", ["EP_map", "粗い"]),
        (EP_COARSE + 8, "00004066", ["EP_map", "粗い"]),
        (EP_COARSE + 4, "00000005", ["EP_map", "粗い"]),
        (EP_FINE + 4 * 2, "00000004", ["EP_map", "順"]),
        (CLIP_INFO + 16, "00000100", ["EP_map", "パケットの数"]),
    ],
)
def test_bad_clip_info(iso_30p, damage, check, offset, data, words):
    r = check(damage(iso_30p, CLPI, offset, bytes.fromhex(data)))
    assert_ng(r, CLPI, *words)
    assert len(ng_lines(r)) == 1


def test_angle_change(iso_30p, damage, check):
    at = EP_FINE + 4 * 2
    first = read(iso_30p, CLPI)[at]
    r = check(damage(iso_30p, CLPI, at, bytes([first | 0x80])))
    assert_ng(r, CLPI, "EP_map", "アングル")
    assert len(ng_lines(r)) == 1


def test_swapped_streams(iso_30p, damage, check):
    """本数は合っているが、映像と音声の形式が入れ替わっている。"""
    r = check(damage(damage(iso_30p, MPLS, STN + 27, b"\x81"), MPLS, STN + 43, b"\x1b"))
    assert_ng(r, MPLS, "STN", "映像", "0x81")
    assert len(ng_lines(r)) == 1


def test_ep_map_after_start(iso_30p, damage, check):
    """クリップの先頭を指す項目が EP_map に無いと、頭から再生を始められない。"""
    clpi = read(iso_30p, CLPI)
    (first,) = struct.unpack_from(">I", clpi, EP_FINE)
    r = check(damage(iso_30p, CLPI, EP_FINE, struct.pack(">I", first + (1 << 17))))
    assert_ng(r, CLPI, "EP_map", "先頭")
    assert len(ng_lines(r)) == 1


def test_clip_mark(iso_30p, damage, check):
    iso = damage(iso_30p, CLPI, 24, bytes(4))  # 後ろの空の拡張データを ClipMark の中身にする
    assert check(iso).returncode == 0
    r = check(damage(iso, CLPI, 0x198, bytes.fromhex("00000004")))
    assert_ng(r, CLPI, "ClipMark", "中身")
    assert len(ng_lines(r)) == 1


def parser(iso, path):
    """path のファイルの中身を受け取って読む関数。"""
    index, mobj = read(iso, INDEX), read(iso, MOBJ)
    return {
        INDEX: lambda b: bdmv.trace_first_play(b, mobj),
        MOBJ: lambda b: bdmv.trace_first_play(index, b),
        MPLS: bdmv.parse_mpls,
        CLPI: bdmv.parse_clpi,
    }[path]


@pytest.mark.parametrize("path, field", [(INDEX, 12), (MOBJ, 8), (MPLS, 16), (CLPI, 24)])
def test_extension_data(iso_30p, path, field):
    """中身のある拡張データは読み方を知らない。長さ 0 なら無いのと同じ。"""
    parse, whole = parser(iso_30p, path), read(iso_30p, path)
    data = bytearray(whole)
    struct.pack_into(">I", data, field, len(whole))
    parse(bytes(data) + bytes(4))
    with pytest.raises(udf.FormatError, match="拡張データ"):
        parse(bytes(data) + struct.pack(">I", 12) + bytes(12))


def test_huge_file(iso_30p):
    """大きさの値が壊れていても、全体を読み込まない。"""
    with open(iso_30p, "rb") as f:
        vol = udf.Volume(f, iso_30p.stat().st_size)
        vol.files[INDEX] = vol.files[M2TS]
        with pytest.raises(udf.FormatError, match="大きすぎる"):
            bdmv.read_file(vol, INDEX)


@pytest.mark.parametrize("path", [INDEX, MOBJ, MPLS, CLPI])
def test_truncated(iso_30p, path):
    """どこで切れていても、解釈できない構造として扱う。"""
    parse, whole = parser(iso_30p, path), read(iso_30p, path)
    parse(whole)
    for size in range(len(whole)):
        with pytest.raises(udf.FormatError):
            parse(whole[:size])


def test_missing_files(iso_30p):
    """読めないファイルがあっても例外を出さず、ほかの項目を調べ続ける。"""
    lines = []
    with open(iso_30p, "rb") as f:
        vol = udf.Volume(f, iso_30p.stat().st_size)
        files = dict(vol.files)
        for path in (INDEX, MOBJ, MPLS, CLPI, M2TS):
            vol.files = {k: v for k, v in files.items() if k != path}
            lines.clear()
            got = bdmv.check(vol, lambda ok, msg: lines.append((ok, msg)), None)
            assert any(not ok and path in msg for ok, msg in lines)
            assert (got is None) == (path in (MPLS, CLPI))
            assert any(ok and MPLS in msg for ok, msg in lines) == (path != MPLS)
