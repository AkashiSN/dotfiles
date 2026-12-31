"""m2ts を先頭から 1 回だけ通して読む。読んだ値が BD の決まりに合うかは rules.py で確かめる。

拠り所は次のとおり。作った側（tsMuxeR）の書き方には合わせない。
  多重化  ITU-T H.222.0 | ISO/IEC 13818-1（パケット 2.4.3、PSI 2.4.4、受信側のバッファ 2.4.2、PCR の間隔 2.7.2）
  映像    ITU-T H.264（構文 7.3、アクセスユニットの並び 7.4.1.2.3、絵の番号 7.4.3 と 8.2.1、復号器のバッファの付録 C、
          SEI の付録 D、VUI と HRD の付録 E）
  音声    ETSI TS 102 366（AC-3 のヘッダー 4.3、フレームの大きさ 表 4.13、CRC 6.1.7、PMT の記述子 A.2.3）
  BD      PID と AC-3 の PES の形は FFmpeg の libavformat/mpegts.h・mpegtsenc.c、clpi / mpls の形式の番号と
          EP_map の使われ方は libbluray の bluray.h・bdnav/clpi_parse.c
ここが読み方を知らない構造は、規格が許していても FormatError にする（不合格の側に倒す）。

m2ts は、4 バイトの到着時刻（ATS。上 2 ビットはコピーの制限、下 30 ビットが 27MHz の時刻）と 188 バイトの
TS パケットの繰り返し。ATS は約 40 秒で一周するので、差を足して通しの時刻にする。PCR も 27MHz で、ATS との差は
クリップの中で変わらない。これで、パケットの届く時刻を PTS / DTS（90kHz）と比べられる。
"""

import collections
import re
import struct

from bdmv import ASPECT_16_9, CODING_AC3, CODING_H264, PCR_PID, PMT_PID, StreamAttr
from udf import FormatError, need

PACKET = 192
# BD の読み取り単位（6144 バイト = 32 パケット）の倍数で読む
ALIGNED = 6144
CHUNK = ALIGNED * 200
PAT_PID, SIT_PID, VIDEO_PID, AUDIO_PID, NULL_PID = 0x0000, 0x001F, 0x1011, 0x1100, 0x1FFF
ATS_MASK = (1 << 30) - 1
# 1 パケットを 27MHz の目盛りで数えた転送量。レートで割ると、かかる目盛りの数になる
PACKET_BIT_TICKS = 188 * 8 * 27_000_000
# 1 ピクチャーの上限。CPB の上限 30Mbit に入らないピクチャーは復号できない
MAX_CPB = MAX_BITRATE = 30_000_000
MAX_PES_BYTES = MAX_CPB // 8 + 1024
# ピクチャーの数の上限（29.97 で約 9 時間）。壊れたデータでメモリを使い切らないための歯止め
MAX_PICTURES = 1_000_000
AC3_FRAME_TICKS = 2880
STEREO_48K = 3, 1  # clpi / mpls での音声の形式とレート

Sps = collections.namedtuple(
    "Sps",
    "profile level chroma depth width height progressive refs aspect full_range color ticks scale fixed hrd "
    "pic_struct reorder dpb initial_bits delay_bits frame_num_bits poc_bits id",
)
Pps = collections.namedtuple("Pps", "id bottom_order")
# head は SPS を持つ（GOP の先頭である）こと、recovery はその SEI があること。initial_delay はバッファの SEI に書かれた、
# 復号を始める前にためる時間（90kHz。SEI が無ければ None）、size は映像のバイト数。
# order は表示の順で、（何番目の IDR からか, その中での番号）
AU = collections.namedtuple(
    "AU",
    "packet pts dts idr intra last_arrival first_arrival head initial_delay recovery pic_struct slices size order",
)
Ac3 = collections.namedtuple("Ac3", "rate channels bitrate")
Pmt = collections.namedtuple("Pmt", "pcr_pid streams")
# pcr_gap（最後の 1 回を除いた間隔の最大）・pcr_last_gap・pcr_tail・pcr_drift・audio_early・audio_margin・
# psi_gap（PAT か PMT の無い時間の最大。終わりまでを含む）は 27MHz の目盛り、max_rate はビット/秒。
# differs は、元のファイルと比べた PID ごとの、最初に違う位置（同じなら None）
Scan = collections.namedtuple(
    "Scan",
    "packets streams pmt sps aus ac3 audio_start audio_end audio_early audio_margin audio_steps_ok "
    "max_rate pcr_ok pcr_gap pcr_last_gap pcr_tail pcr_drift pts_ok psi_gap differs",
)


# ---------- ビット列 ----------
class Bits:
    """H.264 の構文を、上の桁から読む。"""

    def __init__(self, data, name):
        # エミュレーション防止バイト（7.4.1）を除く
        data = bytes(data).replace(b"\0\0\3", b"\0\0")
        self.value = int.from_bytes(data, "big")
        self.left = len(data) * 8
        self.name = name

    def u(self, n):
        need(n <= self.left, f"{self.name}: 途中で切れている")
        self.left -= n
        return self.value >> self.left & (1 << n) - 1

    def ue(self):
        zeros = 0
        while not self.u(1):
            zeros += 1
            need(zeros <= 32, f"{self.name}: 値が大きすぎる")
        return (1 << zeros) - 1 + self.u(zeros)

    def se(self):
        n = self.ue()
        return (n + 1) // 2 if n & 1 else -(n // 2)

    def more(self):
        """終わりの印（1 の後ろに 0）より前に、まだ項目があるか（7.2 の more_rbsp_data）。"""
        rest = self.value & (1 << self.left) - 1
        return rest & rest - 1 != 0

    def end(self):
        """残りが終わりの印（7.3.2.11）だけであること。"""
        rest = self.value & (1 << self.left) - 1
        need(0 < self.left <= 8 and rest == 1 << self.left - 1, f"{self.name}: 終わりの印が、あるはずの位置に無い")


# ---------- H.264 ----------
def read_scaling_lists(b, count):
    for i in range(count):
        if b.u(1):
            last = following = 8
            for _ in range(16 if i < 6 else 64):
                if following:
                    delta = b.se()
                    need(-128 <= delta <= 127, f"{b.name}: 量子化の表の値がおかしい")
                    following = (last + delta) % 256
                last = following or last


def read_hrd(b):
    """（最大レート, CPB の大きさ, 最初にためる時間の桁数, 復号と表示の時刻の桁数の和）。"""
    count = b.ue() + 1
    need(count == 1, f"SPS: HRD の設定が 1 組でない（{count}）")
    rate_scale, size_scale = b.u(4), b.u(4)
    rate, size = b.ue() + 1 << 6 + rate_scale, b.ue() + 1 << 4 + size_scale
    b.u(1)  # CBR か VBR か
    initial = b.u(5) + 1
    removal, output = b.u(5) + 1, b.u(5) + 1
    b.u(5)
    return rate, size, initial, removal + output


def parse_sps(data):
    b = Bits(data[1:], "SPS")
    profile, constraints, level, number = b.u(8), b.u(8), b.u(8), b.ue()
    need(constraints & 3 == 0, "SPS: 予備の領域が 0 でない")
    need(number <= 31, f"SPS: 番号 {number} が範囲の外")
    need(profile == 100, f"SPS: プロファイルが High（100）でない（{profile}）")
    chroma = b.ue()
    need(chroma == 1, f"SPS: 色の形式が 4:2:0 でない（{chroma}）")
    depth = 8 + b.ue(), 8 + b.ue()
    need(b.u(1) == 0, "SPS: ロスレスの指定がある")
    if b.u(1):
        read_scaling_lists(b, 8)
    frame_num_bits = b.ue() + 4
    order = b.ue()
    need(order in (0, 2), f"SPS: 表示順の数え方 {order} を読めない")
    poc_bits = b.ue() + 4 if order == 0 else None
    need(frame_num_bits <= 16 and (poc_bits or 0) <= 16, "SPS: 絵の番号の桁数が多すぎる")
    refs = b.ue()
    need(b.u(1) == 0, "SPS: フレーム番号の欠けを許している")
    width, height = (b.ue() + 1) * 16, (b.ue() + 1) * 16
    progressive = bool(b.u(1))
    if not progressive:
        height *= 2
        b.u(1)
    need(b.u(1) or progressive, "SPS: インターレースなのに、8x8 単位の予測の指定が無い")
    if b.u(1):
        left, right, top, bottom = b.ue(), b.ue(), b.ue(), b.ue()
        need(left == top == 0, "SPS: 左か上を切り取っている")
        width -= right * 2
        height -= bottom * (2 if progressive else 4)
    need(b.u(1), "SPS: VUI が無い")

    aspect = b.u(8) if b.u(1) else 0
    need(aspect != 255, "SPS: 画素の縦横比が数値で書かれている")
    if b.u(1):
        b.u(1)
    full_range, color = 0, None
    if b.u(1):
        need(b.u(3) <= 5, "SPS: 映像の種類を読めない")
        full_range = b.u(1)
        if b.u(1):
            color = b.u(8), b.u(8), b.u(8)
    if b.u(1):
        need(max(b.ue(), b.ue()) <= 5, "SPS: 色の位置を読めない")
    need(b.u(1), "SPS: フレームレートが無い")
    ticks, scale, fixed = b.u(32), b.u(32), b.u(1)
    need(ticks and scale, "SPS: フレームレートが 0")
    need(b.u(1), "SPS: NAL の HRD が無い")
    rate, size, initial_bits, delay_bits = read_hrd(b)
    if b.u(1):
        read_hrd(b)
    need(b.u(1) == 0, "SPS: 低遅延の HRD になっている")
    pic_struct = b.u(1)
    reorder = dpb = None
    if b.u(1):
        b.u(1)
        limits = b.ue() <= 16, b.ue() <= 16, b.ue() <= 15, b.ue() <= 15
        reorder, dpb = b.ue(), b.ue()
        need(all(limits) and max(reorder, refs) <= dpb, "SPS: ビット列の制限の値が範囲の外")
    b.end()
    return Sps(
        profile, level, chroma, depth, width, height, progressive, refs, aspect, full_range, color, ticks, scale,
        fixed, (rate, size), pic_struct, reorder, dpb, initial_bits, delay_bits, frame_num_bits, poc_bits,
        number,
    )  # fmt: skip


def parse_pps(data, sps):
    """PPS（7.3.2.2）。High プロファイルで許す形（A.2.4）だけを読む。"""
    b = Bits(data[1:], "PPS")
    number, sps_number = b.ue(), b.ue()
    need(number <= 255, f"PPS: 番号 {number} が範囲の外")
    need(sps_number == sps.id, f"PPS: 無い SPS（番号 {sps_number}）を指している")
    b.u(1)  # CABAC か CAVLC か
    bottom_order = b.u(1)
    need(b.ue() == 0, "PPS: スライスグループに分かれている")
    # 参照する絵の数（2 方向）と、重みを付けた予測の種類。その間の 1 ビットは、P の重みの有無
    good = b.ue() <= 31, b.ue() <= 31, b.u(1) <= 1, b.u(2) <= 2
    # 量子化の初期値（ふつうの絵、切り替え用の絵）と、色の量子化のずれ
    good += -26 <= b.se() <= 25, -26 <= b.se() <= 25, abs(b.se()) <= 12
    b.u(2)  # スライスごとのデブロッキングの設定の有無、イントラ予測の制限
    need(b.u(1) == 0, "PPS: 予備の絵の番号がある")
    if b.more():
        transform = b.u(1)
        if b.u(1):
            read_scaling_lists(b, 6 + 2 * transform)
        good += (abs(b.se()) <= 12,)
    need(all(good), "PPS: 値が範囲の外")
    b.end()
    return Pps(number, bottom_order)


def read_sei(data):
    """SEI の（種類, 中身）を順に返す。"""
    data = bytes(data[1:]).replace(b"\0\0\3", b"\0\0")
    pos = 0
    while data[pos:].rstrip(b"\0") != b"\x80":
        numbers = []
        for _ in range(2):
            value = 0
            while data[pos] == 0xFF:
                value += 255
                pos += 1
            numbers.append(value + data[pos])
            pos += 1
        kind, size = numbers
        need(pos + size < len(data), "SEI: 途中で切れている")
        yield kind, data[pos : pos + size]
        pos += size


# 映像の続きのパケットの、連続番号を除いたヘッダー（中身だけがあり、PES の先頭でない）
VIDEO_HEAD = 0x47000010 | VIDEO_PID << 8
NAL_START = re.compile(rb"\x00\x00\x01")
SLICE, IDR_SLICE, SEI, SPS, PPS, AUD = 1, 5, 6, 7, 8, 9
SEI_BUFFERING, SEI_TIMING, SEI_RECOVERY = 0, 1, 6
# AUD、SPS と PPS の組（GOP の先頭だけ）、SEI、スライスの順（7.4.1.2.3）。スライスは IDR かそれ以外のどちらかに揃う
NAL_ORDER = re.compile(rb"\x09(\x07\x08)?\x06*(\x01+|\x05+)\Z")
SLICE_I = 2


class Pictures:
    """アクセスユニットを 1 つずつ受け取って読む。SPS と PPS は最初のものを覚え、途中で変わらないことを確かめる。"""

    def __init__(self):
        self.sps = None
        self.pps = None
        self.headers = None
        self.idrs = 0
        # 直前の絵の IDR の番号（IDR でなければ None）、直前の参照される絵の frame_num と POC の（上の桁, 下の桁）
        self.idr_id = None
        self.frame_num = 0
        self.poc = 0, 0

    def read_headers(self, sps, pps):
        if self.headers is None:
            self.headers = sps, pps
            self.sps = parse_sps(sps)
            self.pps = parse_pps(pps, self.sps)
        need(self.headers == (sps, pps), "SPS か PPS が途中で変わっている")

    def read_slice(self, nal):
        """スライスヘッダー（7.3.3）の頭を読み、（最初のマクロブロック, 種類, 絵の番号の組）を返す。"""
        b = Bits(nal[1:32], "スライス")
        first, kind = b.ue(), b.ue() % 5
        need(b.ue() == self.pps.id, "スライスが、無い PPS を指している")
        frame_num = b.u(self.sps.frame_num_bits)
        if not self.sps.progressive:
            need(b.u(1) == 0, "1 枚の絵が、2 つのフィールドに分けて符号化されている")
        idr_id = b.ue() if nal[0] & 31 == IDR_SLICE else None
        lsb = bottom = 0
        if self.sps.poc_bits:
            lsb = b.u(self.sps.poc_bits)
            bottom = b.se() if self.pps.bottom_order else 0
        return first, kind, (frame_num, idr_id, lsb, bottom)

    def number(self, numbers, reference):
        """絵の番号の続きを確かめ、表示の順（8.2.1）を返す。reference は、他の絵から参照されること。

        参照の印を途中で全部消す指定（memory_management_control_operation 5）は読まない。使われていれば番号が
        合わなくなり、不合格になる。
        """
        frame_num, idr_id, lsb, bottom = numbers
        if idr_id is not None:
            need(idr_id != self.idr_id, "続いた 2 枚の IDR の番号が同じ")
            self.idrs += 1
            self.poc = 0, 0
        # 参照される絵のたびに 1 つ進む。飛んでいれば、参照される絵が抜けている（7.4.3）
        want = 0 if idr_id is not None else (self.frame_num + 1) % (1 << self.sps.frame_num_bits)
        need(frame_num == want, f"絵の番号（frame_num）が続いていない（{frame_num}、期待 {want}）")
        self.idr_id = idr_id
        if reference:
            self.frame_num = frame_num
        if not self.sps.poc_bits:
            # 復号した順に表示する形式（種類 2）
            self.poc = 0, self.poc[1] + 1
            return self.idrs, self.poc[1]
        high, low = self.poc
        whole = 1 << self.sps.poc_bits
        if low - lsb >= whole // 2:
            high += whole
        elif lsb - low > whole // 2:
            high -= whole
        if reference:
            self.poc = high, lsb
        return self.idrs, high + lsb + min(0, bottom)

    def read(self, data):
        """AU の項目のうち、中身から決まるものを dict で返す。"""
        heads = [m.end() for m in NAL_START.finditer(data)]
        need(heads[:1] == [4] and data[0] == 0, "ピクチャーの先頭が区切り（AUD）でない")
        nals = [data[a:b] for a, b in zip(heads, [h - 3 for h in heads[1:]] + [len(data)])]
        need(all(nals), "映像に空の NAL がある")
        kinds = bytes(nal[0] & 31 for nal in nals)
        need(not any(nal[0] & 0x80 for nal in nals), "映像の NAL が壊れている")
        need(NAL_ORDER.match(kinds), f"1 つの PES に、読める並びのピクチャーが 1 つ入っていない（NAL の種類 {list(kinds[:12])}）")
        # 参照される印（nal_ref_idc）は、SPS・PPS・IDR では 0 でなく、AUD と SEI では 0（7.4.1）
        marked = all((nal[0] >> 5 > 0) == (kind not in (SEI, AUD)) for nal, kind in zip(nals, kinds) if kind != SLICE)
        need(marked, "映像の NAL の、参照される印が種類と合わない")
        head = kinds[1] == SPS
        if head:
            self.read_headers(nals[1].rstrip(b"\0"), nals[2].rstrip(b"\0"))
        need(self.headers, "最初のピクチャーに SPS と PPS が無い")

        messages = [m for nal in nals if nal[0] & 31 == SEI for m in read_sei(nal)]
        found = dict(messages)
        pic_struct = None
        if self.sps.pic_struct and SEI_TIMING in found:
            timing = Bits(found[SEI_TIMING], "SEI の表示方法")
            timing.u(self.sps.delay_bits)
            pic_struct = timing.u(4)

        initial_delay = None
        if messages and messages[0][0] == SEI_BUFFERING:
            b = Bits(messages[0][1], "SEI のバッファ")
            need(b.ue() == self.sps.id, "SEI のバッファ: 無い SPS を指している")
            initial_delay = b.u(self.sps.initial_bits)

        slices = [nal for nal in nals if nal[0] & 31 in (SLICE, IDR_SLICE)]
        blocks, types, numbers = zip(*map(self.read_slice, slices))
        # 参照されるかどうか（nal_ref_idc）も、1 枚の絵の中では揃う
        same = len(set(numbers)) == 1 and len({nal[0] >> 5 == 0 for nal in slices}) == 1
        need(same, "1 枚の絵の中で、スライスの絵の番号が揃っていない")
        need(blocks[0] == 0 and all(a < b for a, b in zip(blocks, blocks[1:])), "スライスが絵の上から順に並んでいない")
        intra = set(types) == {SLICE_I}
        need((nals[0][1] >> 5 == 0) == intra, "AUD に書かれたピクチャーの種類が、スライスと合わない")
        return dict(
            idr=kinds[-1] == IDR_SLICE,
            intra=intra,
            head=head,
            initial_delay=initial_delay,
            recovery=found.get(SEI_RECOVERY, b"\0")[0] >> 7 == 1,
            pic_struct=pic_struct,
            slices=len(blocks),
            size=len(data),
            order=self.number(numbers[0], slices[0][0] >> 5 > 0),
        )


# ---------- AC-3 ----------
# 表 4.13 の公称のビットレート（kbps）。48kHz のフレームの大きさは、これの 4 倍のバイト数
AC3_KBPS = (32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 384, 448, 512, 576, 640)
AC3_CHANNELS = (2, 1, 2, 3, 3, 4, 4, 5)


def make_crc16_table():
    """AC-3 の CRC（多項式 x^16 + x^15 + x^2 + 1）を、2 バイトずつ進める表。"""
    single = []
    for value in range(256):
        value <<= 8
        for _ in range(8):
            value = (value << 1 ^ (0x18005 if value & 0x8000 else 0)) & 0xFFFF
        single.append(value)
    # 上のバイトを進めた結果と下のバイトを足し合わせて、もう 1 バイト進める
    return [(first << 8 ^ single[first >> 8 ^ low]) & 0xFFFF for first in single for low in range(256)]


CRC16 = make_crc16_table()


def check_ac3_crc(frame):
    """2 つの CRC（6.1.7）。同期語の後ろから計算し、前の 5/8 と全体のそれぞれの終わりで 0 になれば正しい。"""
    words = struct.unpack(f">{len(frame) // 2}H", frame)
    first = (len(words) >> 1) + (len(words) >> 3)
    crc = 0
    for word in words[1:first]:
        crc = CRC16[crc ^ word]
    need(crc == 0, "音声: AC-3 のフレームの CRC1 が合わない")
    for word in words[first:]:
        crc = CRC16[crc ^ word]
    need(crc == 0, "音声: AC-3 のフレームの CRC2 が合わない")


def read_ac3(data):
    """AC-3 のフレームが隙間なく並ぶデータを読み、（形式, フレームの数）を返す。"""
    pos = 0
    starts = []
    form = None
    while pos < len(data):
        need(data[pos : pos + 2] == b"\x0b\x77", "音声: AC-3 のフレームの先頭でない")
        fscod, size = data[pos + 4] >> 6, data[pos + 4] & 63
        bsid, bsmod, acmod = data[pos + 5] >> 3, data[pos + 5] & 7, data[pos + 6] >> 5
        need(fscod == 0, f"音声: 48kHz でない（{('48', '44.1', '32', '不明')[fscod]}kHz）")
        need(size >> 1 < len(AC3_KBPS), "音声: AC-3 のフレームの大きさを読めない")
        need(bsid <= 8 and bsmod == 0, f"音声: ふつうの AC-3 の主音声でない（bsid {bsid}、bsmod {bsmod}）")
        need(acmod != 0, "音声: ステレオでなく、別々の 2 音声（デュアルモノ）")
        # LFE のフラグは、チャンネルの配置で決まる項目（前 3 本なら 2 ビット、後ろがあれば 2 ビット、2/0 なら 2 ビット）の次
        extra = 2 * (acmod & 1 and acmod != 1) + 2 * bool(acmod & 4) + 2 * (acmod == 2)
        lfe = int.from_bytes(data[pos + 6 : pos + 8], "big") >> (12 - extra) & 1
        kbps = AC3_KBPS[size >> 1]
        got = Ac3(48000, AC3_CHANNELS[acmod] + lfe, kbps * 1000)
        need(form in (None, got), "音声: 形式が途中で変わっている")
        form = got
        starts.append(pos)
        pos += kbps * 4
    need(starts and pos == len(data), "音声: AC-3 のフレームが途中で切れている")
    for a, b in zip(starts, [*starts[1:], pos]):
        check_ac3_crc(data[a:b])
    return form, len(starts)


# ---------- TS ----------
def crc32(data):
    """PSI の CRC（H.222.0 付録 A）。CRC まで含めて計算すると、正しければ 0 になる。"""
    crc = 0xFFFFFFFF
    for byte in data:
        crc ^= byte << 24
        for _ in range(8):
            crc = (crc << 1 ^ (0x04C11DB7 if crc >> 31 else 0)) & 0xFFFFFFFF
    return crc


def read_section(body, table, name):
    """1 パケットに収まる PSI の表の、（番組か伝送の番号, 番号の 5 バイトの後ろから CRC の前まで）を返す。"""
    need(body[0] == 0 and body[1] == table, f"{name}: 先頭が表の始まりでない")
    size = int.from_bytes(body[2:4], "big")
    need(size >> 12 == 0b1011, f"{name}: ヘッダーを読めない")
    section = body[1 : 4 + (size & 0xFFF)]
    need(9 + 3 <= len(section) == 3 + (size & 0xFFF), f"{name}: 1 パケットに収まっていない")
    need(crc32(section) == 0, f"{name}: CRC が合わない")
    need(not body[1 + len(section) :].strip(b"\xff"), f"{name}: 表の後ろに読み方を知らない続きがある")
    need(section[5] >> 6 == 0b11, f"{name}: 予約のビットが 1 でない")
    # 今有効な表であることと、分割の番号が 0 / 0 であること
    need(section[5] & 1 and section[6:8] == b"\0\0", f"{name}: 分割されているか、まだ有効でない")
    return section[3] << 8 | section[4], section[8:-4]


def read_descriptors(data, name):
    out = []
    while data:
        need(len(data) >= 2 and len(data) >= 2 + data[1], f"{name}: 記述子が途中で切れている")
        out.append((data[0], data[2 : 2 + data[1]]))
        data = data[2 + data[1] :]
    return out


def parse_pat(body):
    """ただ 1 つの番組の番号を返す。番号 0 は番組でなく、番組の情報（SIT）の PID を指す。"""
    _, data = read_section(body, 0, "PAT")
    need(len(data) % 4 == 0, "PAT: 途中で切れている")
    pairs = [(number, pid & 0x1FFF) for number, pid in struct.iter_unpack(">HH", data)]
    programs = [(number, pid) for number, pid in pairs if (number, pid) != (0, SIT_PID)]
    listed = "、".join(f"{number} は 0x{pid:04X}" for number, pid in programs)
    good = len(programs) == 1 and programs[0][0] and programs[0][1] == PMT_PID
    need(good, f"PAT: 番組が PID 0x{PMT_PID:04X} の 1 つだけでない（{listed}）")
    return programs[0][0]


def described_attr(pid, kind, descriptors):
    """PMT の記述子に書かれた形式を、clpi / mpls と同じ番号で返す。書かれていないか違う種類なら None。"""
    form = rate = None
    for tag, data in descriptors:
        if kind == CODING_H264 and tag == 5 and len(data) == 8 and data[:6] == b"HDMV\xff\x1b":
            # 形式・レート・縦横比が 4 ビットずつと、1 の詰め物。並びを書いた公開の資料は見当たらないので、
            # clpi のストリームの形式と同じ並びとして読み、clpi・mpls・実際の映像と一致することを求める
            need(data[7] == ASPECT_16_9 << 4 | 15, "PMT: 映像の縦横比が 16:9 でない")
            form, rate = data[6] >> 4, data[6] & 15
        elif kind == CODING_AC3 and tag == 0x81 and len(data) >= 3:
            # 標本化周波数 3 ビット、bsid 5、ビットレート 6、サラウンド 2、bsmod 3、チャンネルの配置 4（A.2.3）
            if data[0] >> 5 == 0 and data[1] >> 2 == AC3_KBPS.index(448) and data[2] >> 1 & 15 == 2:
                form, rate = STEREO_48K
    return StreamAttr(pid, kind, form, rate)


def parse_pmt(body, program):
    """PCR の PID と、ストリームの形式の列。program は、PAT に書かれた番組の番号。"""
    number, data = read_section(body, 2, "PMT")
    need(number == program, f"番組の番号が、PAT（{program}）と PMT（{number}）で違う")
    pcr_pid, size = (x & y for x, y in zip(struct.unpack_from(">HH", data), (0x1FFF, 0xFFF)))
    marks = read_descriptors(data[4 : 4 + size], "PMT")
    need((5, b"HDMV") in marks, "PMT: BD の印（HDMV）が無い")
    # もう 1 つ書けるのはコピーの制限（FFmpeg の hdmv_copy_control_descriptor）で、制限の無い値だけを認める
    copy = [data for tag, data in marks if tag == 0x88]
    need(len(marks) == 1 + len(copy), "PMT: 読み方を知らない記述子がある")
    need(all(data == b"\x0f\xff\xfc\xfc" for data in copy), "PMT: コピーの制限が付いている")
    pos = 4 + size
    streams = []
    while pos < len(data):
        kind, pid, size = struct.unpack_from(">BHH", data, pos)
        pos += 5 + (size & 0xFFF)
        need(pos <= len(data), "PMT: 途中で切れている")
        descriptors = read_descriptors(data[pos - (size & 0xFFF) : pos], "PMT")
        streams.append(described_attr(pid & 0x1FFF, kind, descriptors))
    return Pmt(pcr_pid, streams)


def read_time(data, mark, name):
    """PTS か DTS。5 バイトの、上の 4 ビットの印と 3 つのマーカービットも確かめる。"""
    value = int.from_bytes(data[:5], "big")
    need(value >> 36 == mark and value & 0x100010001 == 0x100010001, f"{name}: PTS / DTS を読めない")
    return (value >> 33 & 7) << 30 | (value >> 17 & 0x7FFF) << 15 | value >> 1 & 0x7FFF


def read_pes(data, stream_id, extension, name):
    """PES のヘッダーを読み、（PTS, DTS, 中身）を返す。extension は PES の拡張のうち、必ずあるはずの部分。"""
    need(data[:3] == b"\0\0\1" and len(data) >= 9, f"{name}: PES の先頭でない")
    need(data[3] == stream_id, f"{name}: PES の stream_id が 0x{stream_id:02X} でない（0x{data[3]:02X}）")
    size = data[4] << 8 | data[5]
    # 映像だけは、大きさを 0（書かない）にできる（2.4.3.7）
    need(size == len(data) - 6 or size == 0 and stream_id == 0xE0, f"{name}: PES の大きさが中身と合わない")
    need(data[6] >> 4 == 0b1000, f"{name}: PES が暗号化されているか、ヘッダーを読めない")
    flags, body = data[7], 9 + data[8]
    need(flags & 0x3F == bool(extension) and flags >> 6 in (2, 3), f"{name}: PES に PTS が無いか、読み方を知らない項目がある")
    header = data[9:body]
    pts = dts = read_time(header, flags >> 6, name)
    rest = header[5:]
    if flags >> 6 == 3:
        dts = read_time(rest, 1, name)
        rest = rest[5:]
    need(rest[: len(extension)] == extension, f"{name}: PES の拡張が BD の AC-3 の形（{extension.hex()}）でない")
    need(not rest[len(extension) :].strip(b"\xff"), f"{name}: PES のヘッダーに読み方を知らない続きがある")
    return pts, dts, data[body:]


class Unit:
    """組み立て中の PES。"""

    def __init__(self, packet, now, body):
        self.packet = packet
        self.first = self.last = now
        self.parts = [body]


class Original:
    """m2ts に入れる前のファイル。取り出した中身を順に受け取り、同じかを少しずつ比べる。"""

    def __init__(self, file):
        self.file = file
        self.pos = 0
        self.wrong = None

    def compare(self, data):
        if self.wrong is None:
            want = self.file.read(len(data))
            if want != data:
                same = next((i for i, (a, b) in enumerate(zip(want, data)) if a != b), len(want))
                self.wrong = self.pos + same
        self.pos += len(data)

    def finish(self):
        """最初に違う位置を返す。同じなら None。"""
        if self.wrong is None and self.file.read(1):
            self.wrong = self.pos
        return self.wrong


class Demux:
    """パケットを順に受け取り、PSI・PCR・PES を読む。時刻は 27MHz で、PCR の時計に合わせる。"""

    def __init__(self, originals):
        self.originals = originals
        self.program = self.pmt = None
        # 最初に届いた PAT と PMT の中身と、最後に届いた時刻
        self.tables, self.table_at, self.psi_gap = {}, {}, 0
        self.counters = {}
        self.units = {VIDEO_PID: None, AUDIO_PID: None}
        self.pcr = self.offset = None
        self.pcr_at = self.pcr_gap = self.pcr_last_gap = self.pcr_drift = 0
        self.pcr_ok = self.pts_ok = self.audio_steps_ok = True
        self.pictures = Pictures()
        self.aus = []
        self.ac3 = None
        self.audio_start = self.audio_end = None
        self.audio_last = None
        # 音声が復号の何目盛り（27MHz）前に届くか。一番早く届き始めたものと、一番遅く届き終わったもの
        self.audio_early, self.audio_margin = 0, float("inf")

    def packet(self, n, t, head, data):
        pid = head >> 8 & 0x1FFF
        need(head >> 24 == 0x47, f"パケット {n}: 同期バイトが 0x47 でない")
        need(not head & 0x8000C0, f"パケット {n}: 壊れている印か、暗号化の印がある")
        if pid == NULL_PID:
            return
        start, kind, counter = head >> 22 & 1, head >> 4 & 3, head & 15
        need(kind, f"パケット {n}: 中身の種類を読めない")
        # 中身の無いパケットでは増えない
        want = self.counters.get(pid, counter - (kind & 1)) + (kind & 1) & 15
        need(counter == want, f"パケット {n}: PID 0x{pid:04X} のパケットが抜けている（連続番号 {counter}、期待 {want}）")
        self.counters[pid] = counter
        if kind & 2:
            size = data[0]
            need(size <= 183 and (size == 183) == (kind == 2), f"パケット {n}: アダプテーションフィールドの大きさがおかしい")
            if size:
                self.adaptation(n, t, pid, data[1 : 1 + size])
            data = data[1 + size :]
        if not kind & 1:
            return
        if pid in self.units:
            if start:
                self.finish(pid)
                need(self.pmt, "最初の映像か音声より前に、PAT と PMT が揃っていない")
                need(self.offset is not None, "最初の PCR より前に映像か音声がある")
                self.units[pid] = Unit(n, t, data)
            else:
                unit = self.units[pid]
                need(unit, f"PID 0x{pid:04X}: 途中から始まっている")
                unit.parts.append(data)
                unit.last = t
        elif pid in (PAT_PID, PMT_PID) and not start:
            raise FormatError(f"{'PMT' if pid else 'PAT'}: パケット {n} に、表の先頭がある印が無い")
        elif pid in (PAT_PID, PMT_PID):
            if pid not in self.tables:
                self.tables[pid] = data
                if pid == PAT_PID:
                    self.program = parse_pat(data)
                else:
                    need(self.program, "PMT が PAT より前にある")
                    self.pmt = parse_pmt(data, self.program)
            need(data == self.tables[pid], f"{'PMT' if pid else 'PAT'} が途中で変わっている")
            self.psi_gap = max(self.psi_gap, t - self.table_at.get(pid, t))
            self.table_at[pid] = t
        else:
            # SIT は放送の番組の情報で、再生には使わない
            need(pid == SIT_PID, f"パケット {n}: 知らない PID 0x{pid:04X} がある")

    def adaptation(self, n, t, pid, data):
        flags = data[0]
        # 0x40（ここから復号できる）と 0x20（優先）は手がかりで、読まない。残りは 0x80 が時刻の切れ目、0x0F が追加の項目
        need(not flags & 0x8F, f"パケット {n}: 時刻の切れ目の印か、読み方を知らない項目がある（0x{flags:02X}）")
        if not flags & 0x10:
            return
        need(pid == PCR_PID, f"PCR が PID 0x{PCR_PID:04X} でなく 0x{pid:04X} にある")
        need(len(data) >= 7, f"パケット {n}: PCR が途中で切れている")
        value = int.from_bytes(data[1:7], "big")
        need(value & 511 < 300, f"パケット {n}: PCR の値がおかしい")
        pcr = (value >> 15) * 300 + (value & 511)
        if self.pcr is None:
            self.offset = pcr - t
        else:
            self.pcr_ok = self.pcr_ok and pcr > self.pcr
            self.pcr_gap = max(self.pcr_gap, self.pcr_last_gap)
            self.pcr_last_gap = t - self.pcr_at
            self.pcr_drift = max(self.pcr_drift, abs(pcr - t - self.offset))
        self.pcr, self.pcr_at = pcr, t

    def finish(self, pid):
        unit = self.units[pid]
        if unit is None:
            return
        data = b"".join(unit.parts)
        first, last = unit.first + self.offset, unit.last + self.offset
        if pid == VIDEO_PID:
            need(len(self.aus) < MAX_PICTURES, f"映像のピクチャーが {MAX_PICTURES} 枚より多い")
            pts, dts, body = read_pes(data, 0xE0, b"", "映像")
            if pid in self.originals:
                self.originals[pid].compare(body)
            self.pts_ok = self.pts_ok and (not self.aus or dts > self.aus[-1].dts)
            self.aus.append(
                AU(unit.packet, pts, dts, last_arrival=last, first_arrival=first, **self.pictures.read(body))
            )
            return
        pts, _, body = read_pes(data, 0xFD, b"\x01\x81\x71", "音声")
        if pid in self.originals:
            self.originals[pid].compare(body)
        form, count = read_ac3(body)
        if self.ac3 is None:
            self.ac3, self.audio_start = form, pts
        else:
            self.pts_ok = self.pts_ok and pts > self.audio_last
            self.audio_steps_ok = self.audio_steps_ok and pts == self.audio_end
        need(form == self.ac3, "音声: 形式が途中で変わっている")
        self.audio_last, self.audio_end = pts, pts + count * AC3_FRAME_TICKS
        self.audio_early = max(self.audio_early, pts * 300 - first)
        self.audio_margin = min(self.audio_margin, pts * 300 - last)


def scan(file, originals=None):
    """m2ts を 1 回だけ通して読み、Scan を返す。読み方を知らない構造なら FormatError。

    originals は PID ごとの元のファイル（読み込み用に開いたもの）。あれば、取り出した中身と比べる。
    """
    need(file.size and file.size % ALIGNED == 0, f"大きさ {file.size} が {ALIGNED} バイトの倍数でない")
    demux = Demux({pid: Original(f) for pid, f in (originals or {}).items()})
    # パケットの大半は映像の続きなので、次に来るはずのヘッダーと一致したら中身をためるだけにする。
    # 比べる前に、読まない項目（優先のビット 0x00200000）を除く
    expected, parts, unit = None, None, None
    n = t = 0
    previous = None
    smallest = ATS_MASK
    for offset in range(0, file.size, CHUNK):
        chunk = file.read(offset, CHUNK)
        at = 0
        for ats, head in struct.iter_unpack(">II184x", chunk):
            if previous is not None:
                gap = (ats - previous) & ATS_MASK
                t += gap
                if gap < smallest:
                    smallest = gap
            previous = ats
            if ats > ATS_MASK:
                raise FormatError(f"パケット {n}: コピーの制限が付いている")
            if head & 0xFFDFFFFF == expected:
                parts.append(chunk[at + 8 : at + PACKET])
                unit.last = t
                expected = VIDEO_HEAD | expected + 1 & 15
            else:
                if expected is not None and head >> 8 & 0x1FFF == VIDEO_PID:
                    demux.counters[VIDEO_PID] = expected - 1 & 15
                demux.packet(n, t, head, chunk[at + 8 : at + PACKET])
                unit = demux.units[VIDEO_PID]
                if unit:
                    parts = unit.parts
                    if head >> 8 & 0x1FFF == VIDEO_PID:
                        expected = VIDEO_HEAD | demux.counters[VIDEO_PID] + 1 & 15
            n += 1
            at += PACKET
        for pid, waiting in demux.units.items():
            need(not waiting or len(waiting.parts) * 184 <= MAX_PES_BYTES, f"PID 0x{pid:04X}: 1 つの PES が大きすぎる")
    demux.finish(VIDEO_PID)
    demux.finish(AUDIO_PID)
    need(demux.aus, "映像が無い")
    need(demux.ac3, "音声が無い")
    return Scan(
        packets=n,
        streams={s.pid: s.coding for s in demux.pmt.streams},
        pmt=demux.pmt,
        sps=demux.pictures.sps,
        aus=demux.aus,
        ac3=demux.ac3,
        audio_start=demux.audio_start,
        audio_end=demux.audio_end,
        audio_early=demux.audio_early,
        audio_margin=demux.audio_margin,
        audio_steps_ok=demux.audio_steps_ok,
        max_rate=PACKET_BIT_TICKS / max(smallest, 1),
        pcr_ok=demux.pcr_ok,
        pcr_gap=demux.pcr_gap,
        pcr_last_gap=demux.pcr_last_gap,
        pcr_tail=t - demux.pcr_at,
        pcr_drift=demux.pcr_drift,
        pts_ok=demux.pts_ok,
        psi_gap=max(demux.psi_gap, *(t - at for at in demux.table_at.values())),
        differs={pid: original.finish() for pid, original in demux.originals.items()},
    )
