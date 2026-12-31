#!/usr/bin/env python3
"""24 コマのまま圧縮した MPEG-2 に、29.97fps で表示するための目印（2-3 プルダウン）を付ける。

DVD（NTSC）の映像は 29.97fps でなければならない。23.976fps のコマを、1 枚おきに 3 フィールドと 2 フィールドずつ
表示させると、4 コマが 5 フレーム分の時間になり、29.97fps に合う。絵は増やさず、プレーヤーへの指示だけを書く。

  コマ            0    1    2    3
  top_field_first 1    0    0    1
  repeat_first    1    0    1    0     （1 のコマは 3 フィールド）

ほかに、シーケンスヘッダーのフレームレートを 29.97 に、バッファの大きさ（vbv_buffer_size）を DVD の上限に、
progressive_sequence を 0 にし、GOP の時刻を
29.97fps で数え直す。絵のデータには触れず、ファイルの大きさも変わらない。

コマの表示時刻（PTS / DTS）は、呼び出す側が同じ 2-3 の並びで付けておく。

使い方: pulldown.py <映像と音声.mpg>（MPEG-2 プログラムストリーム。上書きする）
終了コード: 0 = 付けた、1 = 23.976fps のプログレッシブの MPEG-2 ではない（ファイルは変えない）、2 = 使い方の誤り
"""
import bisect
import mmap
import re
import sys

TFF = (1, 0, 0, 1)
RFF = (1, 0, 1, 0)
FIELDS_BEFORE = (0, 3, 5, 8)  # 4 コマ（10 フィールド）の中で、そのコマより前にあるフィールドの数
RATE_23_976, RATE_29_97 = 1, 4

# ピクチャー、シーケンス、拡張、GOP のヘッダー
HEADERS = re.compile(rb"\x00\x00\x01[\x00\xb3\xb5\xb8]", re.S)
HEADER_SIZE = 12  # 見るのは、開始コードから 12 バイト目まで
# DVD の上限の 1,835,008 ビット（単位は 16,384 ビット）。コマの表示時間が均等でない分、圧縮では小さめに見積もっている。
# その値のままだと、書かれた大きさの上ではデータが間に合わないコマができる
VBV_BUFFER_SIZE = 112
CHUNK = 8 << 20


class Unsupported(Exception):
    pass


def timecode(first):
    """表示順で first 番目のコマが始まる時刻を、GOP ヘッダーの 25 ビット（ドロップなし）にする"""
    frame = (first // 4 * 10 + FIELDS_BEFORE[first % 4]) // 2
    s, f = divmod(frame, 30)
    return (s // 3600 % 24) << 19 | (s // 60 % 60) << 13 | 1 << 12 | (s % 60) << 6 | f


def video_parts(m):
    """プログラムストリームの中の、映像のデータの (先頭, 終わり) を順に返す"""
    p = 0
    while p < len(m):
        if m[p:p + 3] != b"\0\0\1":
            raise Unsupported("MPEG-2 のプログラムストリームとして読めません")
        code = m[p + 3]
        if code == 0xB9:  # 終わり
            return
        if code == 0xBA:  # パック
            p += 14 + (m[p + 13] & 7)
            continue
        end = p + 6 + int.from_bytes(m[p + 4:p + 6], "big")
        if end > len(m):
            raise Unsupported("ファイルが途中で切れています")
        if 0xE0 <= code <= 0xEF:
            yield p + 9 + m[p + 8], end
        p = end


def headers(m):
    """映像のヘッダーを (先頭の 12 バイト, 各バイトのファイル内の位置) で順に返す。

    ヘッダーはパケットの境目で分かれることがあるので、映像だけをつないで探す。
    """
    data, starts, places = bytearray(), [], []

    def found(last):
        for h in HEADERS.finditer(data):
            p = h.start()
            if p + HEADER_SIZE > len(data):
                if last:
                    raise Unsupported("ヘッダーが途中で切れています")
                break
            if not last and p >= len(data) - HEADER_SIZE:
                break
            where = []
            for q in range(p, p + HEADER_SIZE):
                i = bisect.bisect_right(starts, q) - 1
                where.append(places[i] + q - starts[i])
            yield bytes(data[p:p + HEADER_SIZE]), where

    for a, b in video_parts(m):
        starts.append(len(data))
        places.append(a)
        data += m[a:b]
        if len(data) >= CHUNK:
            yield from found(False)
            # 境目にかかったヘッダーを次の回で見るため、終わりの 12 バイトを残す
            cut = len(data) - HEADER_SIZE
            i = bisect.bisect_right(starts, cut) - 1
            places = [places[i] + cut - starts[i]] + places[i + 1:]
            starts = [0] + [s - cut for s in starts[i + 1:]]
            del data[:cut]
    yield from found(True)


def plan(m):
    """書き換える (位置, 値) を順に返す。前提と違うところがあれば Unsupported"""
    base = count = 0  # この GOP の先頭のコマの番号と、GOP の中のコマ数
    number = None  # 直前のピクチャーヘッダーの、表示順の番号
    sequences = pictures = 0
    for h, where in headers(m):
        code = h[3]
        if code == 0xB3:
            if h[7] & 15 != RATE_23_976:
                raise Unsupported("23.976fps（24 コマ）の映像ではありません")
            sequences += 1
            yield where[7], h[7] & 0xF0 | RATE_29_97
            yield where[10], h[10] & 0xE0 | VBV_BUFFER_SIZE >> 5
            yield where[11], h[11] & 0x07 | (VBV_BUFFER_SIZE & 31) << 3
        elif code == 0xB8:
            base, count = base + count, 0
            t = timecode(base) << 7 | h[7] & 0x7F  # 下位は closed_gop と broken_link
            for i in range(4):
                yield where[4 + i], t >> (24 - 8 * i) & 0xFF
        elif code == 0x00:
            if number is not None:
                raise Unsupported("ピクチャーの拡張ヘッダーがありません")
            number = base + (h[4] << 2 | h[5] >> 6)
            count += 1
            pictures += 1
        elif h[4] >> 4 == 1:  # シーケンス拡張
            if not h[5] & 0x08:
                raise Unsupported("24 コマのプログレッシブの映像ではありません")
            yield where[5], h[5] & ~0x08
        elif h[4] >> 4 == 8:  # ピクチャー符号化拡張
            if number is None or h[6] & 3 != 3 or not h[8] & 0x80 or h[7] & 0x82:
                raise Unsupported("24 コマのプログレッシブの映像ではありません")
            yield where[7], h[7] | TFF[number % 4] << 7 | RFF[number % 4] << 1
            number = None
    if not sequences or not pictures or number is not None:
        raise Unsupported("MPEG-2 の映像として読めません")


def main(path):
    with open(path, "r+b") as f, mmap.mmap(f.fileno(), 0) as m:
        edits = list(plan(m))  # 最後まで読めると分かってから書く
        for pos, value in edits:
            m[pos] = value


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print(__doc__.strip().splitlines()[-2], file=sys.stderr)
        sys.exit(2)
    try:
        main(sys.argv[1])
    except (Unsupported, IndexError, ValueError, OSError) as e:
        print(f"pulldown: {sys.argv[1]}: {e}", file=sys.stderr)
        sys.exit(1)
