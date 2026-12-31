"""BDMV の自動再生（index / MovieObject）、プレイリスト（mpls）、クリップ情報（clpi）を読む・確かめる。

項目の並びと命令の符号化の拠り所は libbluray（https://code.videolan.org/videolan/libbluray）の
src/libbluray/ にある次のファイル。作った側（tsMuxeR）の書き方には合わせない。
  bdnav/bdmv_parse.c、bdnav/index_parse.c、bdnav/mpls_parse.c、bdnav/clpi_parse.c、bdnav/extdata_parse.c、
  bdnav/uo_mask.c、hdmv/mobj_parse.c、hdmv/hdmv_insn.h、hdmv/hdmv_vm.c
PCR と PMT の PID は、FFmpeg の libavformat/mpegts.h の M2TS_*_PID による。
この検査が読み方を知らない構造は、規格が許していても FormatError にする（不合格の側に倒す）。

数はどれもビッグエンディアン。時刻は mpls と clpi の開始・終了が 45kHz、EP_map が 90kHz。
"""

import collections

from udf import FormatError, attempt, check_overlap, need

VERSION = b"0200"
# ファイル 1 つの大きさの上限。壊れた値で大量に読み込まないための歯止め
MAX_FILE_BYTES = 1 << 20
MAX_COMMANDS = 1000
# TS の最大レート 48Mbps をバイト/秒で表したもの
MAX_TS_RATE = 6_000_000
NO_OBJECT = 0xFFFF
CODING_H264, CODING_AC3 = 0x1B, 0x81
PMT_PID, PCR_PID = 0x0100, 0x1001
ASPECT_16_9 = 3
MARK_ENTRY = 1
EP_STREAM_VIDEO = 1

StreamAttr = collections.namedtuple("StreamAttr", "pid coding format rate")
PlayItem = collections.namedtuple("PlayItem", "clip in_time out_time streams")
Mark = collections.namedtuple("Mark", "type item time")
Playlist = collections.namedtuple("Playlist", "items marks")
# ep_map は（PTS, パケット番号）の列。PTS は 512 の倍数に切り捨てた値で記録されている
ClipInfo = collections.namedtuple("ClipInfo", "packets rate start end streams ep_map")


# ---------- 共通の形 ----------
class Reader:
    """データを先頭から順に読む。足りなければ FormatError にする。"""

    def __init__(self, data, name):
        self.data = data
        self.name = name
        self.pos = 0

    def take(self, n):
        end = self.pos + n
        need(end <= len(self.data), f"{self.name}: 途中で切れている")
        out = self.data[self.pos : end]
        self.pos = end
        return out

    def uint(self, size):
        return int.from_bytes(self.take(size), "big")

    def reserved(self, n):
        need(not any(self.take(n)), f"{self.name}: 予備の領域が 0 でない")

    def block(self, size, name):
        """先頭の size バイトに長さが書かれた、入れ子の構造。"""
        return Reader(self.take(self.uint(size)), f"{self.name} の {name}")

    def end(self):
        """残りが 0 の詰め物だけであること。"""
        need(not any(self.data[self.pos :]), f"{self.name}: 読み方を知らない続きがある")


def read_sections(data, file, magic, fixed, names):
    """ファイルを、長さで始まる区画に分け、中身の Reader の列で返す。

    file は文言に使う名前。fixed は 40 バイト目に決まって置かれる区画の名前。names は、8 バイト目から並ぶ番地が
    指す区画の名前。番地の最後は拡張データで、あれば読み方を知らないので不合格にする。
    """
    header = Reader(data, file)
    need(header.take(4) == magic, f"{file}: 先頭が {magic.decode()} でない")
    version = header.take(4)
    need(version == VERSION, f"{file}: 版が 0200 でない（{version.decode('latin-1')!r}）")
    starts = [(40, fixed), *((header.uint(4), section) for section in names)]
    extension = header.uint(4)
    header.reserved(40 - header.pos)
    if extension:
        starts.append((extension, "ExtensionData"))

    sections = []
    regions = []
    for start, section in starts:
        name = f"{file} の {section}"
        need(40 <= start <= len(data) - 4, f"{name}: 番地 {start} がヘッダーの中かファイルの外")
        at = Reader(data, name)
        at.take(start)
        size = at.uint(4)
        need(at.pos + size <= len(data), f"{name}: 終わりがファイルの外に出ている")
        sections.append(Reader(at.take(size), name))
        regions.append((start, 4 + size, name))
    check_overlap(regions)
    if extension:
        need(not sections.pop().data, f"{file}: 拡張データがあり、読み方を知らない")
    return sections


def read_attr(r, pid):
    """ストリームの形式。映像と音声は、どちらも形式とレートが 4 ビットずつ。"""
    coding = r.uint(1)
    need(coding in (CODING_H264, CODING_AC3), f"{r.name}: ストリームの形式 0x{coding:02X} が H.264 でも AC-3 でもない")
    value = r.uint(1)
    return StreamAttr(pid, coding, value >> 4, value & 15)


# ---------- index / MovieObject ----------
def read_object_ref(r, name):
    """index の 1 項目を読み、MovieObject の番号を返す。"""
    # 上から 種類 2 ビット（1 = HDMV）、タイトルなら選択の制限 2 ビット、予備
    kind = r.uint(4)
    need(kind == 1 << 30, f"{name}: 制限の無い HDMV の項目でない（0x{kind:08X}）")
    # 上から 再生の種類 2 ビット、予備
    value = r.uint(2)
    playback = value >> 14
    need(playback in (0, 1), f"{name}: 再生の種類 {playback} を読めない")
    need(value & 0x3FFF == 0, f"{name}: 予備の領域が 0 でない")
    ref = r.uint(2)
    r.reserved(4)
    return ref


def parse_index(b):
    """（First Playback, タイトル番号順の列）を MovieObject の番号で返す。タイトル 0 は Top Menu。"""
    app, r = read_sections(b, "index.bdmv", b"INDX", "AppInfoBDMV", ["Indexes"])
    # 3D の出力の指定と、UHD の明るさの範囲
    need(app.take(34)[0] == 0, f"{app.name}: 3D か UHD の指定がある")
    app.end()
    first = read_object_ref(r, "First Playback")
    titles = [read_object_ref(r, "Top Menu")]
    titles += [read_object_ref(r, f"Title {n + 1}") for n in range(r.uint(2))]
    r.end()
    return first, titles


def parse_mobj(b):
    """MovieObject ごとの、命令（操作, 送り先, 元）の列を返す。"""
    (r,) = read_sections(b, "MovieObject.bdmv", b"MOBJ", "MovieObjects", [])
    r.reserved(4)
    objects = []
    for n in range(r.uint(2)):
        # 上から 再開の可否、メニュー呼び出しの禁止、タイトル選択の禁止、予備
        need(r.uint(2) & 0x7FFF == 0, f"MovieObject {n}: リモコンの操作を禁止しているか、予備の領域が 0 でない")
        objects.append([(r.uint(4), r.uint(4), r.uint(4)) for _ in range(r.uint(2))])
    r.end()
    return objects


# 操作の 32 ビットは、上から オペランドの数 3、グループ 2、小グループ 3、送り先が即値 1、元が即値 1、予備 2、
# 分岐の種類 4、予備 4、比較の種類 4、予備 3、代入の種類 5。即値の 2 ビットを除いた残りで命令を見分ける
IMM_DST, IMM_SRC = 0x00800000, 0x00400000
OP_BREAK = 0x00020000
OP_JUMP_TITLE = 0x21010000
OP_PLAY_PL = 0x22000000
OP_PLAY_PL_PM = 0x42020000
OP_NE = 0x48000300
OP_MOVE = 0x50000001


def operand(registers, value, immediate, where):
    if immediate:
        return value
    need(value in registers, f"{where}: レジスター 0x{value:X} の値が決まっていない")
    return registers[value]


def trace_first_play(index, mobj):
    """First Playback から命令をたどり、止まるまでに再生するプレイリストの番号を順に返す。

    読める命令は、メニューの無いディスクに要るものだけ。レジスターは、この流れの中で値を入れたものだけを読める。
    """
    first, titles = parse_index(index)
    objects = parse_mobj(mobj)
    need(first != NO_OBJECT, "First Playback が無い")
    refs = [("First Playback", first), *((f"Title {n}" if n else "Top Menu", ref) for n, ref in enumerate(titles))]
    for name, ref in refs:
        # Top Menu は無くてもよい
        absent = name == "Top Menu" and ref == NO_OBJECT
        need(absent or ref < len(objects), f"{name}: 指している MovieObject {ref} が無い")

    registers = {}
    plays = []
    current, pc = first, 0
    for _ in range(MAX_COMMANDS):
        need(pc < len(objects[current]), f"MovieObject {current} が BREAK に着かずに終わる")
        where = f"MovieObject {current} の命令 {pc}"
        op, dst, src = objects[current][pc]
        pc += 1

        kind = op & ~(IMM_DST | IMM_SRC)
        if kind == OP_BREAK:
            return plays
        if kind == OP_MOVE:
            need(not op & IMM_DST and dst < 4096, f"{where}: 書き込み先が汎用レジスターでない")
            registers[dst] = operand(registers, src, op & IMM_SRC, where)
        elif kind == OP_NE:
            # 成り立たなければ次の命令を飛ばす
            pc += operand(registers, dst, op & IMM_DST, where) == operand(registers, src, op & IMM_SRC, where)
        elif kind == OP_JUMP_TITLE:
            title = operand(registers, dst, op & IMM_DST, where)
            need(title < len(titles) and titles[title] != NO_OBJECT, f"{where}: 移動先のタイトル {title} が無い")
            current, pc = titles[title], 0
        elif kind == OP_PLAY_PL:
            plays.append(operand(registers, dst, op & IMM_DST, where))
        elif kind == OP_PLAY_PL_PM:
            mark = operand(registers, src, op & IMM_SRC, where)
            need(mark == 0, f"{where}: 先頭でないチャプター（{mark + 1} 番目）から再生を始める")
            plays.append(operand(registers, dst, op & IMM_DST, where))
        else:
            raise FormatError(f"{where}: 知らない命令 0x{op:08X}")
    raise FormatError(f"命令を {MAX_COMMANDS} 回たどっても止まらない（再生 {len(plays)} 回）")


# ---------- プレイリスト ----------
def check_user_operations(r):
    need(not any(r.take(8)), f"{r.name}: リモコンの操作を禁止している")


def read_stn(r):
    """再生するストリームの一覧（STN_table）を読む。映像 1 本、音声 1 本の順に並ぶ。"""
    r.reserved(2)
    videos, audios = r.uint(1), r.uint(1)
    need(not any(r.take(6)), f"{r.name}: 映像と音声のほか（字幕・メニュー・副音声など）がある")
    need((videos, audios) == (1, 1), f"{r.name}: 映像と音声が 1 本ずつでない（映像 {videos} 本、音声 {audios} 本）")
    r.reserved(4)
    streams = []
    for name, coding in (("映像", CODING_H264), ("音声", CODING_AC3)):
        entry = r.block(1, "ストリーム")
        kind = entry.uint(1)
        need(kind == 1, f"{entry.name}: 置き場所の種類 {kind} を読めない")
        pid = entry.uint(2)
        entry.end()
        attr = r.block(1, "ストリーム")
        stream = read_attr(attr, pid)
        need(stream.coding == coding, f"{r.name}: {name}の形式が 0x{coding:02X} でない（0x{stream.coding:02X}）")
        attr.end()
        streams.append(stream)
    r.end()
    return streams


def read_play_item(r):
    clip = r.take(5)
    need(clip.isdigit(), f"{r.name}: クリップの名前 {clip.decode('latin-1')!r} が 5 桁の数字でない")
    need(r.take(4) == b"M2TS", f"{r.name}: クリップの種類が M2TS でない")
    # 予備 11 ビット、アングルの有無 1 ビット、前の項目とのつなぎ方 4 ビット
    flags = r.uint(2)
    need(flags == 1, f"{r.name}: アングルがあるか、つなぎ方が 1 でない（0x{flags:04X}）")
    need(r.uint(1) == 0, f"{r.name}: STC の番号が 0 でない")
    in_time, out_time = r.uint(4), r.uint(4)
    check_user_operations(r)
    need(r.uint(1) == 0, f"{r.name}: 頭出しを禁止している")
    need(r.uint(1) == 0, f"{r.name}: 最後で静止する指定がある")
    r.reserved(2)
    streams = read_stn(r.block(2, "STN_table"))
    r.end()
    return PlayItem(clip.decode(), in_time, out_time, streams)


def read_mark(r, n):
    name = f"チャプター {n}"
    need(r.uint(1) == 0, f"{name}: 予備の領域が 0 でない")
    mark = Mark(r.uint(1), r.uint(2), r.uint(4))
    need(mark.type == MARK_ENTRY, f"{name}: 種類 {mark.type} が頭出し（1）でない")
    need(r.uint(2) == 0xFFFF, f"{name}: 特定のストリームに付いている")
    need(r.uint(4) == 0, f"{name}: 長さが付いている")
    return mark


def parse_mpls(b):
    app, r, marks = read_sections(b, "mpls", b"MPLS", "AppInfoPlayList", ["PlayList", "PlayListMark"])
    app.reserved(1)
    playback = app.uint(1)
    need(playback == 1, f"{app.name}: 順に再生する種類（1）でない（{playback}）")
    app.reserved(2)
    check_user_operations(app)
    # 上から 頭出しの禁止、音声の混合の許可、ロスレス音声、3D、SDR への変換、予備。許すのは音声の混合だけ
    flags = app.uint(2)
    need(flags & ~0x4000 == 0, f"{app.name}: 読み方を知らない設定がある（0x{flags:04X}）")
    app.end()

    r.reserved(2)
    items, subpaths = r.uint(2), r.uint(2)
    need(subpaths == 0, f"{r.name}: サブパスがあり、読み方を知らない")
    items = [read_play_item(r.block(2, f"PlayItem {n}")) for n in range(items)]
    r.end()

    found = [read_mark(marks, n + 1) for n in range(marks.uint(2))]
    marks.end()
    return Playlist(items, found)


# ---------- クリップ情報 ----------
def read_clip_info(r):
    """（パケットの数, 最大レート）を返す。"""
    r.reserved(2)
    kinds = r.uint(1), r.uint(1)
    need(kinds == (1, 1), f"{r.name}: 種類が映画の本編（1, 1）でない（{kinds[0]}, {kinds[1]}）")
    need(r.uint(4) == 0, f"{r.name}: ATC の継ぎ目の情報があり、読み方を知らない")
    rate, packets = r.uint(4), r.uint(4)
    need(0 < rate <= MAX_TS_RATE, f"{r.name}: 最大レート {rate} バイト/秒が 48Mbps（{MAX_TS_RATE}）以下でない")
    r.reserved(128)
    kind = r.block(2, "TS_type_info_block")
    need(kind.take(5) == b"\x80HDMV", f"{kind.name}: 種類が HDMV でない")
    kind.end()
    r.end()
    return packets, rate


def read_sequence_info(r):
    """途中で切れ目の無い 1 続きのクリップであることを確かめ、（開始, 終了）の時刻を返す。"""
    r.reserved(1)
    # ATC の並びの数・先頭のパケット、STC の並びの数・最初の番号
    whole = (r.uint(1), r.uint(4), r.uint(1), r.uint(1)) == (1, 0, 1, 0)
    pcr_pid = r.uint(2)
    whole = whole and r.uint(4) == 0
    need(whole, f"{r.name}: 時刻の切れ目があるか、先頭のパケットから始まっていない")
    need(pcr_pid == PCR_PID, f"{r.name}: PCR の PID が 0x{PCR_PID:04X} でない（0x{pcr_pid:04X}）")
    start, end = r.uint(4), r.uint(4)
    r.end()
    return start, end


def read_program_info(r):
    r.reserved(1)
    need((r.uint(1), r.uint(4)) == (1, 0), f"{r.name}: 先頭のパケットから始まるプログラムが 1 つだけでない")
    pmt_pid = r.uint(2)
    need(pmt_pid == PMT_PID, f"{r.name}: PMT の PID が 0x{PMT_PID:04X} でない（0x{pmt_pid:04X}）")
    count = r.uint(1)
    r.reserved(1)
    streams = []
    for _ in range(count):
        pid = r.uint(2)
        # 続きには言語や ISRC が入っている。再生には使わない
        attr = r.block(1, "ストリーム")
        streams.append(read_attr(attr, pid))
        if streams[-1].coding == CODING_H264:
            need(attr.uint(1) >> 4 == ASPECT_16_9, f"{attr.name}: 映像の縦横比が 16:9 でない")
    r.end()
    return streams


def read_ep_map(r, streams):
    """EP_map（頭出しできる位置の表）を、（90kHz の PTS, パケット番号）の列で返す。

    粗い表に PTS の上位 14 ビットとパケット番号の全部、細かい表に PTS の 9〜19 ビット目とパケット番号の
    下位 17 ビットがある。粗い表の 1 行は、細かい表の何行目から有効かを持つ。

    細かい表の 28〜30 ビット目（I_end_position_offset）は、I ピクチャーの終わりのおおよその位置を示す手がかりで、
    頭出しの位置には関わらないので見ない。
    """
    kind = r.uint(2)
    need(kind >> 4 == 0, f"{r.name}: 予備の領域が 0 でない")
    base = r.pos
    r.reserved(1)
    need((kind, r.uint(1)) == (1, 1), f"{r.name}: 1 本のストリームの EP_map でない")
    pid = r.uint(2)
    counts = r.uint(6)
    stream_type, coarse_count, fine_count = counts >> 34 & 15, counts >> 18 & 0xFFFF, counts & 0x3FFFF
    need(counts >> 38 == 0, "EP_map: 予備の領域が 0 でない")
    videos = [s.pid for s in streams if s.coding == CODING_H264]
    need(stream_type == EP_STREAM_VIDEO and pid in videos, "EP_map: 映像のストリームの表でない")
    start = base + r.uint(4)
    need(start >= r.pos, "EP_map: 表の番地がおかしい")

    table = Reader(r.data, "EP_map")
    table.take(start)
    fine_start = start + table.uint(4)
    coarse = [(table.uint(4), table.uint(4)) for _ in range(coarse_count)]
    need(fine_start >= table.pos, "EP_map: 細かい表の番地がおかしい")
    table.take(fine_start - table.pos)
    fine = [table.uint(4) for _ in range(fine_count)]
    table.end()

    need(not any(value >> 31 for value in fine), "EP_map: アングルの切り替え点がある")

    refs = [head >> 14 for head, _ in coarse]
    need(
        fine and refs[:1] == [0] and all(a < b for a, b in zip(refs, [*refs[1:], fine_count])),
        "EP_map: 粗い表が細かい表の行を順に指していないか、空",
    )
    points = []
    for (head, packet), first, last in zip(coarse, refs, [*refs[1:], fine_count]):
        same = (head & 1, packet & 0x1FFFF) == (fine[first] >> 27 & 1, fine[first] & 0x1FFFF)
        need(same, f"EP_map: 粗い表が、指している細かい表の {first + 1} 行目と合わない")
        for value in fine[first:last]:
            pts = (head & 0x3FFE) << 19 | (value >> 17 & 0x7FF) << 9
            points.append((pts, (packet & ~0x1FFFF) | value & 0x1FFFF))
    need(
        all(a[0] < b[0] and a[1] < b[1] for a, b in zip(points, points[1:])),
        "EP_map: PTS とパケット番号が順に増えていない",
    )
    return points


def parse_clpi(b):
    info, sequence, program, cpi, marks = read_sections(
        b, "clpi", b"HDMV", "ClipInfo", ["SequenceInfo", "ProgramInfo", "CPI", "ClipMark"]
    )
    packets, rate = read_clip_info(info)
    start, end = read_sequence_info(sequence)
    streams = read_program_info(program)
    ep_map = read_ep_map(cpi, streams)
    need(ep_map[-1][1] < packets, f"EP_map: パケットの数 {packets} より後ろを指している")
    need(ep_map[0][0] <= start * 2, "EP_map: クリップの先頭から頭出しできない")
    need(not marks.data, f"{marks.name}: 中身があり、読み方を知らない")
    return ClipInfo(packets, rate, start, end, streams, ep_map)


# ---------- 検査 ----------
def read_file(vol, path):
    need(path in vol.files, f"{path} が無いか読めない")
    file = vol.files[path]
    need(file.size <= MAX_FILE_BYTES, f"{path} が大きすぎる（{file.size} バイト）")
    return file.read()


def find_playlist(vol):
    """自動再生で流れる、ただ 1 つのプレイリストの番号を返す。"""
    plays = trace_first_play(read_file(vol, "BDMV/index.bdmv"), read_file(vol, "BDMV/MovieObject.bdmv"))
    need(plays, "再生する命令が無いまま止まる")
    need(len(plays) == 1, f"再生が 1 回で終わらず、{len(plays)} 回続く")
    return plays[0]


def check_marks(playlist, path, report, chapters):
    items, marks = playlist
    times = [m.time for m in marks]
    report(
        bool(marks) and (marks[0].item, times[0]) == (0, items[0].in_time),
        f"{path}: 最初のチャプターが再生の先頭にある",
    )
    for n, mark in enumerate(marks, 1):
        name = f"{path}: チャプター {n}"
        if mark.item >= len(items):
            report(False, f"{name} が指す PlayItem {mark.item} が無い")
        elif mark.time >= items[mark.item].out_time:
            report(False, f"{name} の時刻 {mark.time} が再生の範囲の外")
    report(all(a < b for a, b in zip(times, times[1:])), f"{path}: チャプターが時刻の順に並ぶ")
    if chapters is not None:
        report(len(marks) == chapters, f"{path}: チャプターの数が {chapters}（実際は {len(marks)}）")


def check(vol, report, chapters):
    """検査 3（自動再生）・4（プレイリストとチャプター）。

    chapters は、あるはずのチャプターの数（分からなければ None）。プレイリストとクリップ情報を両方読めれば返す。
    チャプターが IDR にあるかは、映像を読む検査が見る。
    """
    number = attempt(report, "自動再生: First Playback から 1 回だけ再生して止まる", find_playlist, vol)
    # 自動再生をたどれなくても、残りの項目を調べる
    path = f"BDMV/PLAYLIST/{number or 0:05}.mpls"
    playlist = attempt(report, f"{path} を読める", lambda: parse_mpls(read_file(vol, path)))
    if not playlist:
        return None
    count = len(playlist.items)
    report(count == 1, f"{path}: 再生するクリップが 1 つ（実際は {count}）")
    if count != 1:
        return None
    check_marks(playlist, path, report, chapters)

    item = playlist.items[0]
    report(f"BDMV/STREAM/{item.clip}.m2ts" in vol.files, f"参照するクリップ BDMV/STREAM/{item.clip}.m2ts がある")
    clip_path = f"BDMV/CLIPINF/{item.clip}.clpi"
    clip = attempt(report, f"{clip_path} を読める", lambda: parse_clpi(read_file(vol, clip_path)))
    if not clip:
        return None
    report(
        clip.start < clip.end and (item.in_time, item.out_time) == (clip.start, clip.end),
        f"{path}: クリップの最初から最後まで再生する"
        f"（再生 {item.in_time}〜{item.out_time}、クリップ {clip.start}〜{clip.end}）",
    )
    return playlist, clip
