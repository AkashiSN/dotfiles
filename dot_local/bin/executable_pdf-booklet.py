#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["pypdf>=5", "pypdfium2>=4", "numpy>=1.26"]
# ///
"""小さい判型の冊子 PDF を、印刷所に渡す入稿用 PDF にする.

出力（`--name` を付けると <name>、無ければ <入力名>-submit を元にした名前）:

- `<name>.pdf`: 1 ページずつ。各ページを冊子の仕上がりサイズ＋四辺の塗り足しのページにする。見開きを 1 ページで
  作った PDF は左右に分け、分けたページの折り目側の塗り足しには、もう半分の絵柄がそのまま入る。
- `<name>-imposed.pdf`（`--impose`）: ページ組。中綴じの順（刷る用紙の並び）に 2 ページずつ並べた面付け。
- `<name>-spreads.pdf`（`--spreads`）: 見開き（ページ順）。1 面目が 裏表紙｜表紙（右綴じは 表紙｜裏表紙）、
  続けて 2｜3、4｜5 … とページ順に 2 ページずつ並べ、元から見開きのページは分けずに 1 面にする。

元ページは Form XObject としてそのまま使うので、画像の再圧縮や解像度の低下は起きない。色も変換しない。

仕上がりサイズは TrimBox から取る。TrimBox が無ければ CropBox を仕上がりとみなす。`--trim A5` を付けると、
各ページの中央を A5（見開きは A5 2 枚分）で切り取って仕上がりにする（拡縮しない）。Canva の「トリムマークと
塗り足し」付きの書き出しは、仕上がりの四辺に塗り足しとトンボの余白を均等に足したページなので、`--trim` で
中央を切ると仕上がり線に重なる。フラット化ありの書き出しは TrimBox を持たない。フラット化なしの書き出しは
TrimBox と BleedBox を持つが TrimBox が仕上がりより少し狭いので、`--trim` は CropBox の範囲まで広げ、広げた
ページは元の BleedBox を外して塗り足しを CropBox までの絵柄から取る。

塗り足しは、元の PDF の仕上がりの外にある絵柄（BleedBox、無ければ MediaBox まで）をそのまま使う。絵柄を
作り足すことはしない。仕上がりの外の絵柄が `--bleed` の幅に足りないページがあれば、ページ番号を挙げて止まる。
描画は「仕上がり＋塗り足し」でクリップするので、その外にある元の PDF のトンボは消える。

`--fit-bleed` を付けると、各ページを描画して四辺それぞれで絵柄が仕上がり線の外に何 mm あるかを測り、足りない辺が
あれば、反対の辺に余りがある範囲で仕上がり枠を絵柄の側へ寄せる（既定で最大 0.3mm）。Canva の書き出しは、絵柄が
仕上がり線に対して 0.1〜0.2mm ずれていて、ある辺の塗り足しが 3mm にわずかに足りないことがある。そのまま切ると
塗り足しの外端に細い白い線が残るので、それを防ぐ。測るのは仕上がり線のすぐ内側に絵柄がある部分だけで、端が白い辺は
制約にしない。見開きは分ける前の 1 ページとして寄せる。

トンボは `--marks` を付けたときだけ描き、ページはトンボより外まで広げる。見開き・面付けでは面全体の仕上がりに
描く。形は Illustrator の「トリムマークを作成」（日本式）と同じ: 四隅は二重線（内トンボが仕上がり線、外トンボが
その 3mm 外の線）で、各辺の中央に十字のセンタートンボ、色はレジストレーション。印刷所の自動チェック
（プリントパックのクイックデータチェックなど）はこの形のトンボで仕上がりと塗り足しを見分ける。

ページ数が 4 の倍数でなければ、面付けでは裏表紙の手前に白ページを足し、それ以外では警告だけ出す。
"""

from __future__ import annotations

import argparse
import io
import math
import sys
from pathlib import Path

import numpy as np
import pypdfium2 as pdfium
from pypdf import PageObject, PdfWriter, Transformation
from pypdf.generic import (
    ArrayObject,
    ContentStream,
    DictionaryObject,
    FloatObject,
    IndirectObject,
    NameObject,
    NumberObject,
    RectangleObject,
    StreamObject,
)

MM = 72 / 25.4
SIZES = {  # 縦置きの (幅, 高さ) mm
    "A3": (297, 420),
    "A4": (210, 297),
    "A5": (148, 210),
    "A6": (105, 148),
    "B4": (257, 364),
    "B5": (182, 257),
    "B6": (128, 182),
}
MARK_GAP = 3 * MM  # 内トンボ（仕上がり線）と外トンボの間隔（Illustrator の日本式トンボと同じ）
MARK_LEN = 10 * MM  # 外トンボの線から外へ伸ばす長さ
MARK_PAD = MARK_GAP + MARK_LEN + 5 * MM  # 入稿用: 塗り足しの外に取る余白（トンボより 5mm 大きいページにする）
MARK_WIDTH = 0.3
DEFAULT_BLEED = 3.0  # mm
SPREAD_TOL = 0.02  # 見開きとみなす幅・高さの許容誤差（比率）
BLEED_TOL = 0.05 * MM  # 塗り足しの幅の不足として扱わない誤差
SIDES = ("left", "right", "bottom", "top")
DEFAULT_FIT = 0.3  # mm。--fit-bleed で仕上がり枠を寄せる上限
FIT_DPI = 600  # --fit-bleed で絵柄を測る解像度（1 画素 0.04mm）
FIT_INSET = 0.5 * MM  # 絵柄があるかを見る線: 仕上がり線のこれだけ内側
FIT_WHITE = 250  # これより明るい画素は白（絵柄の外）
FIT_INK = 230  # これ以下の画素は絵柄
FIT_MIN_SHARE = 0.01  # 辺の長さに対して絵柄のある部分がこれ未満なら、その辺は測らない
FIT_PERCENTILE = 1  # 辺の各列の絵柄の幅のうち、この百分位を辺の幅とする（細い線のかすれを拾わない）
SIDE_JA = {"left": "左", "right": "右", "bottom": "下", "top": "上"}

# 配置するページ: 元ページと、仕上がり枠の上書き（見開きを分けた半分。None なら元の枠）
Trim = tuple[float, float, float, float]
Item = tuple[PageObject, Trim | None] | None


def parse_size(s: str) -> tuple[float, float]:
    """`A4` や `210x297`（mm）を pt の (幅, 高さ) にする."""
    key = s.upper()
    if key in SIZES:
        w, h = SIZES[key]
    else:
        try:
            w, h = (float(v) for v in key.split("X"))
        except ValueError:
            raise argparse.ArgumentTypeError(f"用紙サイズが読めない: {s}（A4 や 210x297 の形で指定）") from None
    return w * MM, h * MM


def box_has(page: PageObject, name: str) -> bool:
    return NameObject(name) in page


def page_trim(page: PageObject) -> Trim:
    trim = page.trimbox if box_has(page, "/TrimBox") else page.cropbox
    return tuple(float(v) for v in (trim.left, trim.bottom, trim.right, trim.top))  # type: ignore[return-value]


def fold_side(page: PageObject, trim: Trim) -> str:
    """見開きの半分 trim のうち、折り目に当たる辺（"right" か "left"）を返す.

    半分は折り目から単ページの幅だけ取るので、見開きが単ページ 2 枚分より広いと、左半分の左端も
    見開きの左端より内側になる。端の一致では判定できないので、中心が見開きの中心より左かで決める。
    """
    full = page_trim(page)
    return "right" if trim[0] + trim[2] < full[0] + full[2] else "left"


def trim_and_bleed(page: PageObject, trim: Trim | None = None) -> tuple[Trim, float]:
    """仕上がり枠 (x0, y0, x1, y1) と、その外側に確保されている塗り足し幅を返す.

    見開きの半分を渡したとき（trim を指定）の折り目側は、もう半分の絵柄なので塗り足しの計算に
    入れない（配置で折り目側の塗り足しは使わないので、残り 3 辺だけで決まればよい）。
    """
    split = trim is not None
    x0, y0, x1, y1 = trim if split else page_trim(page)
    outer = page.bleedbox if box_has(page, "/BleedBox") else page.mediabox
    ox0, oy0, ox1, oy1 = (float(v) for v in (outer.left, outer.bottom, outer.right, outer.top))
    sides = [y0 - oy0, oy1 - y1]
    if split:
        sides += [x0 - ox0] if fold_side(page, trim) == "right" else [ox1 - x1]
    else:
        sides += [x0 - ox0, ox1 - x1]
    bleed = max(0.0, min(sides))
    return (x0, y0, x1, y1), bleed


def set_trim(pages: list[PageObject], size: tuple[float, float]) -> tuple[list[str], list[int]]:
    """各ページの TrimBox を、今の仕上がり枠の中央で size（pt の幅, 高さ）にする.

    拡縮はせず、はみ出す分を四辺から均等に落とす（落とした外側は塗り足しの扱いになる）。幅が size の
    1.5 倍を超えるページは見開きとみなし、幅を size の 2 倍にする。

    今の TrimBox が size より小さければ、CropBox の範囲まで広げる（Canva のフラット化なしの書き出しは、
    TrimBox が A5 より 0.1mm ほど狭く、その外に塗り足しの絵柄がある）。広げたページの元の BleedBox は
    元の仕上がりに対する塗り足しなので外し、塗り足しは CropBox までの絵柄から取る。CropBox より小さい辺は CropBox の
    ままにする（枠を広げると絵柄の無い白が仕上がりに入る）。
    戻り値は、小さくて揃えられなかったページの警告文と、TrimBox より広げたページ番号（1 始まり）。
    """
    w, h = size
    warnings: list[str] = []
    widened: list[int] = []
    for no, page in enumerate(pages, 1):
        if page.rotation:
            page.transfer_rotation_to_content()
        x0, y0, x1, y1 = page_trim(page)
        crop = page.cropbox
        px0, py0, px1, py1 = (float(v) for v in (crop.left, crop.bottom, crop.right, crop.top))
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        want_w = 2 * w if x1 - x0 > 1.5 * w else w
        room_w = 2 * min(cx - px0, px1 - cx)
        room_h = 2 * min(cy - py0, py1 - cy)
        half_w = min(want_w, room_w) / 2
        half_h = min(h, room_h) / 2
        short = [
            f"{name} {have / MM:.2f}mm"
            for name, have, want in (("幅", room_w, want_w), ("高さ", room_h, h))
            if want - have > 0.01
        ]
        if short:
            warnings.append(f"注意: {no} ページ目は仕上がりより小さい（{'、'.join(short)}）。その辺は元の大きさのまま")
        if 2 * half_w - (x1 - x0) > 0.01 or 2 * half_h - (y1 - y0) > 0.01:
            widened.append(no)
            for name in ("/BleedBox", "/ArtBox"):
                if box_has(page, name):
                    del page[NameObject(name)]
        page.trimbox = RectangleObject([cx - half_w, cy - half_h, cx + half_w, cy + half_h])
    return warnings, widened


def art_extents(lum: np.ndarray, page: PageObject, scale: float) -> dict[str, float | None]:
    """描画した page（lum は CropBox を描いた明るさの配列）で、四辺それぞれ絵柄が仕上がり線の外に何 pt あるか.

    辺ごとに、仕上がり線の FIT_INSET 内側の線で絵柄がある列だけを見て、仕上がり線から外へ白になるまでの
    画素数を数え、その FIT_PERCENTILE 百分位を辺の幅とする。絵柄のある列が FIT_MIN_SHARE 未満の辺は None。
    """
    crop = page.cropbox
    cx0, cy1 = float(crop.left), float(crop.top)
    x0, y0, x1, y1 = page_trim(page)

    def col(x: float) -> float:
        return (x - cx0) * scale

    def row(y: float) -> float:
        return (cy1 - y) * scale

    inset = FIT_INSET * scale
    c0, c1 = math.ceil(col(x0) + inset), math.floor(col(x1) - inset)
    r0, r1 = math.ceil(row(y1) + inset), math.floor(row(y0) - inset)
    if c1 <= c0 or r1 <= r0:
        return dict.fromkeys(SIDES)
    # 辺ごとに、外へ向かう画素の並び（仕上がり線のすぐ外から CropBox の端まで）と、内側の線
    top, bottom = math.floor(row(y1)) - 1, math.ceil(row(y0))
    left, right = math.floor(col(x0)) - 1, math.ceil(col(x1))
    strips = {
        "top": (lum[top::-1, c0:c1] if top >= 0 else lum[0:0, c0:c1], lum[round(row(y1) + inset), c0:c1]),
        "bottom": (lum[bottom:, c0:c1], lum[round(row(y0) - inset), c0:c1]),
        "left": (lum[r0:r1, left::-1].T if left >= 0 else lum[r0:r1, 0:0].T, lum[r0:r1, round(col(x0) + inset)]),
        "right": (lum[r0:r1, right:].T, lum[r0:r1, round(col(x1) - inset)]),
    }
    extents: dict[str, float | None] = {}
    for side, (out, inside) in strips.items():
        ink = inside <= FIT_INK
        if ink.mean() < FIT_MIN_SHARE:
            extents[side] = None
            continue
        sub = out[:, ink] > FIT_WHITE
        if sub.shape[0] == 0:
            extents[side] = 0.0
            continue
        # 列ごとに最初の白い画素の位置（白が無ければ CropBox の端まで絵柄）
        first = np.where(sub.any(axis=0), sub.argmax(axis=0), sub.shape[0])
        extents[side] = float(np.percentile(first, FIT_PERCENTILE)) / scale
    return extents


def axis_shift(
    low: float | None, high: float | None, room_low: float, room_high: float, want: float, limit: float
) -> float | None:
    """1 つの軸で仕上がり枠を動かす量 d（高い側＝右・上へ動かす向きが正）を返す. 寄せきれなければ None.

    low / high は軸の低い側・高い側で絵柄が仕上がり線の外にある幅（None は制約なし）、room_* は仕上がり線から
    CropBox の端までの幅。枠を d 動かすと、低い側の幅は d 増え、高い側は d 減る。両側とも want 以上になる
    d のうち、絶対値が最小のものを選ぶ。
    """
    lo = max(want - room_low, -math.inf if low is None else want - low)
    hi = min(room_high - want, math.inf if high is None else high - want)
    if lo > hi:
        return None
    d = 0.0 if lo <= 0 <= hi else (lo if lo > 0 else hi)
    return d if abs(d) <= limit else None


def fit_bleed(doc: bytes, pages: list[PageObject], bleed_want: float, limit: float) -> tuple[list[str], list[str]]:
    """各ページの仕上がり枠を、四辺とも絵柄が bleed_want 以上外にあるよう、最大 limit pt まで寄せる.

    doc は pages を持つ PDF のバイト列（描画に使う）。寄せたページは TrimBox を動かし、BleedBox があれば
    同じだけ動かす（BleedBox の外に絵柄が無いことは描画で測っている）。戻り値は寄せた内容と、寄せきれなかった警告。
    """
    scale = FIT_DPI / 72
    want = bleed_want + 1 / scale  # 1 画素の余裕（測った幅は画素単位で丸まる）
    pdf = pdfium.PdfDocument(doc)
    done: list[str] = []
    warnings: list[str] = []
    for no, page in enumerate(pages, 1):
        img = pdf[no - 1].render(scale=scale).to_numpy()
        lum = np.asarray(img)[..., :3].min(axis=2)
        ext = art_extents(lum, page, scale)
        x0, y0, x1, y1 = page_trim(page)
        crop = page.cropbox
        px0, py0, px1, py1 = (float(v) for v in (crop.left, crop.bottom, crop.right, crop.top))
        dx = axis_shift(ext["left"], ext["right"], x0 - px0, px1 - x1, want, limit)
        dy = axis_shift(ext["bottom"], ext["top"], y0 - py0, py1 - y1, want, limit)
        for d, pair in ((dx, ("left", "right")), (dy, ("bottom", "top"))):
            if d is None:
                short = [f"{SIDE_JA[s]} {ext[s] / MM:.2f}mm" for s in pair if ext[s] is not None and ext[s] < want]
                warnings.append(
                    f"注意: {no} ページ目は絵柄が仕上がり線の外に足りず、{limit / MM:g}mm 以内に寄せても塗り足しに"
                    f"届かない（{'、'.join(short)}）。塗り足しの外端に白い線が残る"
                )
        sx, sy = dx or 0.0, dy or 0.0
        if sx == 0 and sy == 0:
            continue
        for name in ("/TrimBox", "/BleedBox"):
            if box_has(page, name):
                b = [float(v) for v in page[NameObject(name)]]
                page[NameObject(name)] = RectangleObject([b[0] + sx, b[1] + sy, b[2] + sx, b[3] + sy])
        moves = []
        if sx:
            moves.append(f"{'右' if sx > 0 else '左'} {abs(sx) / MM:.2f}mm")
        if sy:
            moves.append(f"{'上' if sy > 0 else '下'} {abs(sy) / MM:.2f}mm")
        done.append(f"{no} ページ目 {'・'.join(moves)}")
    return done, warnings


def split_spreads(pages: list[PageObject], right_binding: bool) -> tuple[list[Item], list[int]]:
    """幅が単ページの約 2 倍のページを左右 2 ページに分ける.

    単ページの大きさは、ページの中で最も多い仕上がりサイズとする。分けた見開きの元のページ番号
    （1 始まり）も返す。左綴じでは左半分が若いページ、右綴じでは右半分が若いページになる。

    半分の幅は折り目から単ページの幅だけ取る（見開きのほうが少し広ければ、余りは小口の外に残って
    塗り足しになる）。Canva の A4 横（1123px）は A5 2 枚分（1120px）より少し広いが、これで全ページの
    仕上がりが揃う。
    """
    trims = [page_trim(p) for p in pages]
    sizes = [(round(t[2] - t[0]), round(t[3] - t[1])) for t in trims]
    base = max(set(sizes), key=sizes.count)
    base_w, base_h = base
    exact_w = next(t[2] - t[0] for t, sz in zip(trims, sizes) if sz == base)
    items: list[Item] = []
    spreads: list[int] = []
    for no, (page, (w, h)) in enumerate(zip(pages, sizes), 1):
        if abs(w - 2 * base_w) <= 2 * base_w * SPREAD_TOL and abs(h - base_h) <= base_h * SPREAD_TOL:
            if page.rotation:
                page.transfer_rotation_to_content()
            x0, y0, x1, y1 = page_trim(page)
            mid = (x0 + x1) / 2
            half = min(exact_w, mid - x0)
            halves = [(mid - half, y0, mid, y1), (mid, y0, mid + half, y1)]
            if right_binding:
                halves.reverse()
            # 見開きの若いほうは偶数ページ（表紙が 1 ページ目）でないと、分けた 2 ページが別の紙に分かれる
            if len(items) % 2 == 0:
                print(
                    f"注意: 元 PDF の {no} ページ目の見開きが奇数ページから始まる（見開きにならない）", file=sys.stderr
                )
            items += [(page, halves[0]), (page, halves[1])]
            spreads.append(no)
        else:
            items.append((page, None))
    return items, spreads


def pad_to_multiple_of_4(pages: list[Item]) -> list[Item]:
    """白ページ（None）を裏表紙の手前に足して 4 の倍数にする."""
    missing = -len(pages) % 4
    if missing == 0 or len(pages) < 2:
        return pages + [None] * missing
    return pages[:-1] + [None] * missing + pages[-1:]


def as_form(writer: PdfWriter, src: PageObject, cache: dict[int, IndirectObject]) -> IndirectObject:
    """元ページを writer 内の Form XObject にする（見開きの左右で共有するため id でキャッシュ）."""
    if id(src) not in cache:
        form = StreamObject()
        contents = src.get_contents()  # ContentStream は dict なので真偽値で判定しない
        form.set_data(b"" if contents is None else contents.get_data())
        mb = src.mediabox
        form.update(
            {
                NameObject("/Type"): NameObject("/XObject"),
                NameObject("/Subtype"): NameObject("/Form"),
                NameObject("/BBox"): RectangleObject([mb.left, mb.bottom, mb.right, mb.top]),
                NameObject("/Resources"): src["/Resources"].get_object().clone(writer)
                if "/Resources" in src
                else DictionaryObject(),
            }
        )
        cache[id(src)] = writer._add_object(form)
    return cache[id(src)]


def bleed_modes(
    src: PageObject, trim: Trim | None, bleed_want: float, spine: str | None
) -> tuple[dict[str, str], float]:
    """四辺それぞれの塗り足しの作り方と幅を決める.

    辺ごとの値: "none"（塗り足しなし。仕上がり線で切る）/ "real"（元ページの仕上がりの外の絵柄を
    そのまま使う）。spine は塗り足しを付けない辺（配置で折り目に当たる辺）。None なら四辺とも付ける。
    元ページの塗り足しが bleed_want に足りるかは、main が先に check_bleed で確かめている。
    """
    _, existing = trim_and_bleed(src, trim)
    bleed = min(existing, bleed_want)
    modes = dict.fromkeys(SIDES, "real")
    if spine is not None:
        modes[spine] = "none"
    if bleed <= 0:
        modes = dict.fromkeys(SIDES, "none")
    return modes, bleed


def check_bleed(pages: list[Item], bleed_want: float) -> list[str]:
    """仕上がりの外の絵柄が bleed_want に足りないページの説明を返す（足りていれば空）."""
    short: list[str] = []
    for no, item in enumerate(pages, 1):
        if item is None:
            continue
        _, existing = trim_and_bleed(*item)
        if existing < bleed_want - BLEED_TOL:
            short.append(f"{no} ページ目 {existing / MM:.2f}mm")
    return short


def draw_src(
    writer: PdfWriter,
    page: PageObject,
    item: tuple[PageObject, Trim | None],
    origin: tuple[float, float],
    modes: dict[str, str],
    bleed: float,
    forms: dict[int, IndirectObject],
) -> tuple[Trim, list[str]]:
    """元ページを、仕上がり枠の左下が origin に来るように描く PDF オペレータを返す.

    描画は辺ごとの modes に従って「仕上がり＋塗り足し」にクリップする（その外の元ページのトンボなどは
    描かれない）。page の TrimBox / BleedBox も
    設定する。戻り値は配置後の仕上がり枠とオペレータ。
    """
    src, trim_override = item
    if src.rotation:
        src.transfer_rotation_to_content()
    (tx0, ty0, tx1, ty1), _ = trim_and_bleed(src, trim_override)
    nx0, ny0 = origin
    x0, y0, x1, y1 = nx0, ny0, nx0 + (tx1 - tx0), ny0 + (ty1 - ty0)
    dx, dy = nx0 - tx0, ny0 - ty0
    ext = {s: (0.0 if m == "none" else bleed) for s, m in modes.items()}
    page.trimbox = RectangleObject([x0, y0, x1, y1])
    page.bleedbox = RectangleObject([x0 - ext["left"], y0 - ext["bottom"], x1 + ext["right"], y1 + ext["top"]])
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/XObject"): DictionaryObject({NameObject("/Fx"): as_form(writer, src, forms)})}
    )
    ops: list[str] = []

    ops.append(
        f"q {x0 - ext['left']:.3f} {y0 - ext['bottom']:.3f} {x1 - x0 + ext['left'] + ext['right']:.3f} "
        f"{y1 - y0 + ext['bottom'] + ext['top']:.3f} re W n 1 0 0 1 {dx:.3f} {dy:.3f} cm /Fx Do Q"
    )
    return (x0, y0, x1, y1), ops


def finish(writer: PdfWriter, page: PageObject, ops: list[str]) -> PageObject:
    content = ContentStream(None, writer)
    content.set_data("\n".join(ops).encode())
    page.replace_contents(content)
    return page


def place(
    writer: PdfWriter,
    item: Item,
    index: int,
    size: tuple[float, float],
    right_binding: bool,
    bleed_want: float,
    forms: dict[int, IndirectObject],
) -> PageObject:
    """1 ページ分を、ノド側をページ端（折り目）に揃えて size のページに配置し writer に追加する（面付け・見開き用）."""
    pw, ph = size
    page = writer.add_blank_page(width=pw, height=ph)
    if item is None:
        return page
    src, trim_override = item
    (tx0, ty0, tx1, ty1), _ = trim_and_bleed(src, trim_override)
    tw, th = tx1 - tx0, ty1 - ty0
    if tw > pw + 0.5 or th > ph + 0.5:
        sys.exit(f"{index + 1} ページの仕上がり ({tw / MM:.1f}x{th / MM:.1f}mm) が配置先より大きい")

    # 1 ページ目（表紙）は右側に来る（右綴じなら左側）。ノドはその反対側。
    spine_left = (index % 2 == 0) != right_binding
    modes, bleed = bleed_modes(src, trim_override, bleed_want, "left" if spine_left else "right")
    origin = (0.0 if spine_left else pw - tw, (ph - th) / 2)
    _, ops = draw_src(writer, page, item, origin, modes, bleed, forms)
    return finish(writer, page, ops)


def place_submit(
    writer: PdfWriter, item: Item, marks: bool, bleed_want: float, forms: dict[int, IndirectObject]
) -> PageObject:
    """入稿用: 1 ページを「仕上がり＋四辺の塗り足し（＋トンボの余白）」のページにして writer に追加する."""
    src, trim_override = item  # type: ignore[misc]
    (tx0, ty0, tx1, ty1), _ = trim_and_bleed(src, trim_override)
    tw, th = tx1 - tx0, ty1 - ty0
    modes, bleed = bleed_modes(src, trim_override, bleed_want, None)
    margin = bleed + (MARK_PAD if marks else 0.0)
    page = writer.add_blank_page(width=tw + 2 * margin, height=th + 2 * margin)
    (x0, y0, x1, y1), ops = draw_src(writer, page, item, (margin, margin), modes, bleed, forms)  # type: ignore[arg-type]
    if marks:
        set_registration(page)
        ops += mark_ops(x0, y0, x1, y1)
    return finish(writer, page, ops)


def mark_ops(x0: float, y0: float, x1: float, y1: float) -> list[str]:
    """仕上がり枠に Illustrator の「トリムマークを作成」（日本式）と同じ形のトンボを描く PDF オペレータ.

    四隅は二重線: 内トンボは仕上がり線、外トンボは MARK_GAP 外の線の延長で、どちらも外トンボの線から
    MARK_LEN 外へ伸ばす（外トンボの縦横は角で L 字につながる）。各辺の中央には十字のセンタートンボを描く。
    色はレジストレーション（/CSReg。set_registration でページのリソースに足す）。
    """
    g, n = MARK_GAP, MARK_LEN
    ops = [f"q {MARK_WIDTH} w 0 J /CSReg CS 1 SCN"]

    def line(a: float, b: float, c: float, d: float) -> None:
        ops.append(f"{a:.3f} {b:.3f} m {c:.3f} {d:.3f} l S")

    for cx, sx in ((x0, -1), (x1, 1)):
        for cy, sy in ((y0, -1), (y1, 1)):
            for x in (cx, cx + sx * g):  # 縦: 内トンボと外トンボ
                line(x, cy + sy * g, x, cy + sy * (g + n))
            for y in (cy, cy + sy * g):  # 横: 内トンボと外トンボ
                line(cx + sx * g, y, cx + sx * (g + n), y)
    xm, ym = (x0 + x1) / 2, (y0 + y1) / 2
    for y, sy in ((y0, -1), (y1, 1)):  # 天地のセンタートンボ
        line(xm, y + sy * g, xm, y + sy * (g + n))
        yc = y + sy * (g + n / 2)
        line(xm - n / 2, yc, xm + n / 2, yc)
    for x, sx in ((x0, -1), (x1, 1)):  # 左右のセンタートンボ
        line(x + sx * g, ym, x + sx * (g + n), ym)
        xc = x + sx * (g + n / 2)
        line(xc, ym - n / 2, xc, ym + n / 2)
    ops.append("Q")
    return ops


def set_registration(page: PageObject) -> None:
    """page のリソースにレジストレーションの色空間 /CSReg（全版 100% の Separation /All）を足す."""
    registration = ArrayObject(
        [
            NameObject("/Separation"),
            NameObject("/All"),
            NameObject("/DeviceCMYK"),
            DictionaryObject(
                {
                    NameObject("/FunctionType"): NumberObject(2),
                    NameObject("/Domain"): ArrayObject([FloatObject(0), FloatObject(1)]),
                    NameObject("/C0"): ArrayObject([FloatObject(0)] * 4),
                    NameObject("/C1"): ArrayObject([FloatObject(1)] * 4),
                    NameObject("/N"): FloatObject(1),
                }
            ),
        ]
    )
    res = page[NameObject("/Resources")].get_object()
    cs = res.get(NameObject("/ColorSpace"))
    if cs is None:
        cs = DictionaryObject()
        res[NameObject("/ColorSpace")] = cs
    cs.get_object()[NameObject("/CSReg")] = registration


def add_sheet_marks(writer: PdfWriter) -> None:
    """writer の全ページ（見開き・面付けの面）に、TrimBox（面全体の仕上がり）を囲むトンボを重ねる."""
    for page in writer.pages:
        x0, y0, x1, y1 = (float(v) for v in page.trimbox)
        set_registration(page)
        contents = page.get_contents()
        old = contents.get_data() if contents is not None else b""
        content = ContentStream(None, writer)
        content.set_data(b"q\n" + old + b"\nQ\n" + "\n".join(mark_ops(x0, y0, x1, y1)).encode())
        page.replace_contents(content)


def pair_sheet(writer: PdfWriter, left: PageObject, right: PageObject, size: tuple[float, float]) -> None:
    """配置済みの 2 ページを、折り目で突き合わせて用紙 1 面に並べる.

    用紙の TrimBox / BleedBox は左右のページの枠を合わせたものにする（入稿用の面付けで使う）。
    """
    pw, ph = size
    sheet = writer.add_blank_page(width=2 * pw, height=ph)
    boxes: dict[str, list[float]] = {}
    for src, shift in ((left, 0.0), (right, pw)):
        sheet.merge_transformed_page(src, Transformation().translate(shift, 0))
        for name in ("/TrimBox", "/BleedBox"):
            if name in src:
                b = [float(v) for v in src[name]]
                b = [b[0] + shift, b[1], b[2] + shift, b[3]]
                cur = boxes.get(name)
                boxes[name] = (
                    b if cur is None else [min(cur[0], b[0]), min(cur[1], b[1]), max(cur[2], b[2]), max(cur[3], b[3])]
                )
    for name, b in boxes.items():
        sheet[NameObject(name)] = RectangleObject(b)


def impose(placed: list[PageObject], size: tuple[float, float], right_binding: bool) -> PdfWriter:
    """配置済みページを中綴じの順（刷る用紙の並び。印刷所の言う「ページ組」）に 2 ページずつ用紙 1 面へ並べる."""
    n = len(placed)
    writer = PdfWriter()
    for k in range(n // 4):
        # 左綴じの 1 枚目: 表 n|1、裏 2|n-1（ページ番号は 1 始まり）
        for left, right in ((n - 2 * k, 1 + 2 * k), (2 + 2 * k, n - 1 - 2 * k)):
            if right_binding:
                left, right = right, left
            pair_sheet(writer, placed[left - 1], placed[right - 1], size)
    return writer


def is_spread(page: PageObject, single_w: float) -> bool:
    """仕上がりの幅が単ページの約 2 倍なら見開きとみなす."""
    x0, _, x1, _ = page_trim(page)
    return abs((x1 - x0) - 2 * single_w) <= 2 * single_w * SPREAD_TOL


def spread_sheets(units: list[Item], single_w: float, right_binding: bool) -> list[tuple[str, Item, Item]]:
    """見開き（ページ順）の面の並びを決める.

    1 面目は表紙と裏表紙（左綴じなら 裏表紙｜表紙）、続けて 2｜3、4｜5 … とページ順に並べる。元から
    見開きのページはそのまま 1 面にする（("spread", 元ページ, None)）。単ページ 2 枚の面は
    ("pair", 左, 右)。白ページ（None）は単ページとして数える。並びが合わない（表紙や裏表紙が見開き、
    見開きが奇数ページから始まる、単ページが相手なしで残る）ときは理由を挙げて止まる。
    """

    def width(u: Item) -> int:
        return 2 if u is not None and is_spread(u[0], single_w) else 1

    if len(units) < 2 or width(units[0]) == 2 or width(units[-1]) == 2:
        sys.exit("見開き（ページ順）: 表紙と裏表紙は単ページで、2 つ以上のページが要る")

    def ordered(even: Item, odd: Item) -> tuple[str, Item, Item]:
        # 左綴じは偶数ページが左、右綴じは偶数ページが右
        return ("pair", odd, even) if right_binding else ("pair", even, odd)

    # 2 ページ目から 2 ページずつ進むので、各面の若いほうは常に偶数ページ
    sheets = [ordered(units[-1], units[0])]
    no, i, middle = 2, 1, len(units) - 1
    while i < middle:
        if width(units[i]) == 2:
            sheets.append(("spread", units[i], None))
            no, i = no + 2, i + 1
        elif i + 1 < middle and width(units[i + 1]) == 1:
            sheets.append(ordered(units[i], units[i + 1]))
            no, i = no + 2, i + 2
        elif i + 1 < middle:
            sys.exit(f"見開き（ページ順）: {no + 1}〜{no + 2} ページの見開きが奇数ページから始まる")
        else:
            sys.exit(f"見開き（ページ順）: {no} ページ目の単ページが、組になる相手が無い")
    return sheets


def place_spread(
    writer: PdfWriter,
    item: tuple[PageObject, Trim | None],
    size: tuple[float, float],
    bleed_want: float,
    forms: dict[int, IndirectObject],
) -> PageObject:
    """元から見開きのページを分けずに、単ページ 2 枚分（size の 2 倍幅）の面へ置く. 塗り足しは四辺に付ける."""
    pw, ph = size
    page = writer.add_blank_page(width=2 * pw, height=ph)
    (tx0, ty0, tx1, ty1), _ = trim_and_bleed(*item)
    tw, th = tx1 - tx0, ty1 - ty0
    modes, bleed = bleed_modes(item[0], item[1], bleed_want, None)
    _, ops = draw_src(writer, page, item, (pw - tw / 2, (ph - th) / 2), modes, bleed, forms)
    return finish(writer, page, ops)


def exit_short_bleed(short: list[str], bleed_mm: float, note: str) -> None:
    sys.exit(
        f"仕上がりの外の絵柄が塗り足し {bleed_mm:g}mm に足りない（{note}）: {'、'.join(short)}\n"
        "Canva なら「PDF（印刷）」で「トリムマークと塗り足し」をオンにして書き出し、--trim で仕上がりサイズを"
        "指定する。塗り足しを付けない出力は --bleed 0"
    )


def spreads_submit(args: argparse.Namespace, source_pages: list[PageObject], marks: bool, out: Path) -> None:
    """入稿用の見開き（ページ順）を out に書く."""
    widths = [page_trim(p)[2] - page_trim(p)[0] for p in source_pages]
    single_w = args.trim[0] if args.trim is not None else min(widths)
    units: list[Item] = [(p, None) for p in source_pages]
    total = sum(2 if is_spread(p, single_w) else 1 for p in source_pages)
    added = -total % 4
    if added:
        units = units[:-1] + [None] * added + units[-1:]
    bleed_want = args.bleed * MM
    short = check_bleed(units, bleed_want)
    if short:
        exit_short_bleed(short, args.bleed, "元 PDF のページ番号。白ページを足したときはその分ずれる")
    sheets = spread_sheets(units, single_w, args.right_binding)

    # 面の半分の大きさ: 単ページの仕上がり＋小口の塗り足し（＋トンボの余白）× 天地も同様
    heights = [page_trim(p)[3] - page_trim(p)[1] for p in source_pages]
    margin = bleed_want + (MARK_PAD if marks else 0.0)
    size = (single_w + margin, max(heights) + 2 * margin)
    forms: dict[int, IndirectObject] = {}
    placed_writer = PdfWriter()
    writer = PdfWriter()
    for kind, a, b in sheets:
        if kind == "spread":
            spread = place_spread(placed_writer, a, size, bleed_want, forms)  # type: ignore[arg-type]
            writer.add_page(spread)
            continue
        # place は index が偶数のページの折り目を左に置く。左の半分は折り目が右、右の半分は折り目が左
        # トンボは面全体の仕上がりに描くので、半分の配置では描かない
        left = place(placed_writer, a, 1, size, False, bleed_want, forms)
        right = place(placed_writer, b, 0, size, False, bleed_want, forms)
        pair_sheet(writer, left, right, size)
    if marks:
        add_sheet_marks(writer)
    writer.write(out)
    print(out)
    if added:
        print(f"注意: 4 の倍数にするため白ページを {added} 枚、裏表紙の手前に足した", file=sys.stderr)


def main() -> None:
    ap = argparse.ArgumentParser(
        description="小さい判型の冊子 PDF を、印刷所に渡す入稿用 PDF（仕上がり＋塗り足し、トンボ）にする",
    )
    ap.add_argument("file", type=Path, help="入力 PDF（例: Canva から「トリムマークと塗り足し」付きで書き出した A5 冊子）")
    ap.add_argument(
        "--trim",
        type=parse_size,
        default=None,
        help="仕上がりサイズ（A5 や 148x210 mm）。各ページの中央をこの大きさ（見開きはこの 2 枚分）で切り取って"
        "仕上がりにする（拡縮しない）。既定は PDF の TrimBox（無ければ CropBox）",
    )
    ap.add_argument(
        "--bleed",
        type=float,
        default=DEFAULT_BLEED,
        help=f"塗り足しの幅 mm（既定 {DEFAULT_BLEED:g}）。元の PDF の仕上がりの外の絵柄をこの幅まで使う。足りなければ止まる。0 で付けない",
    )
    ap.add_argument(
        "--fit-bleed",
        type=float,
        nargs="?",
        const=DEFAULT_FIT,
        default=None,
        metavar="MM",
        help="各ページを描画して絵柄が仕上がり線の外に何 mm あるかを測り、塗り足しの幅に足りない辺があれば、"
        f"仕上がり枠を絵柄の側へ最大 MM（既定 {DEFAULT_FIT:g}）まで寄せる。端が白い辺は制約にしない",
    )
    ap.add_argument(
        "--marks",
        action="store_true",
        help="トンボ（Illustrator の日本式と同じ形、レジストレーション色）を描く。ページはトンボより外まで広げる",
    )
    form = ap.add_mutually_exclusive_group()
    form.add_argument(
        "--spreads",
        action="store_true",
        help="見開き（ページ順）にする。1 面目が 裏表紙｜表紙、続けて 2｜3、4｜5 … の順。"
        "元から見開きのページは分けずにそのまま 1 面にする。出力は <name>-spreads.pdf",
    )
    form.add_argument(
        "--impose",
        action="store_true",
        help="ページ組: 中綴じの順（刷る用紙の並び）に 2 ページずつ面付けする。出力は <name>-imposed.pdf",
    )
    ap.add_argument("--right-binding", action="store_true", help="右綴じ（縦書きの冊子など）")
    ap.add_argument("-o", "--outdir", type=Path, default=None, help="出力先ディレクトリ（既定: 入力と同じ）")
    ap.add_argument(
        "--name",
        default=None,
        help="出力ファイル名の元（拡張子なし）。<name>.pdf / <name>-imposed.pdf / <name>-spreads.pdf"
        "（既定: <入力名>-submit）",
    )
    args = ap.parse_args()
    marks = args.marks

    src = args.file.resolve()
    outdir = (args.outdir or src.parent).resolve()
    outdir.mkdir(parents=True, exist_ok=True)
    name = args.name or f"{src.stem}-submit"

    # 回転の正規化で元ページの内容を書き換えるので、writer に属したページとして読む
    source = PdfWriter(clone_from=src)
    source_pages = list(source.pages)
    if args.trim is not None:
        warnings, widened = set_trim(source_pages, args.trim)
        for warning in warnings:
            print(warning, file=sys.stderr)
        if widened:
            print(
                f"元の TrimBox より広げて仕上がりサイズにした: {', '.join(map(str, widened))} ページ目（元 PDF）",
                file=sys.stderr,
            )
    if args.fit_bleed is not None and args.bleed > 0:
        for page in source_pages:
            if page.rotation:
                page.transfer_rotation_to_content()
        buf = io.BytesIO()
        source.write(buf)
        done, warnings = fit_bleed(buf.getvalue(), source_pages, args.bleed * MM, args.fit_bleed * MM)
        for warning in warnings:
            print(warning, file=sys.stderr)
        if done:
            print(f"絵柄に合わせて仕上がり枠を寄せた（元 PDF）: {'、'.join(done)}", file=sys.stderr)
    if args.spreads:
        spreads_submit(args, source_pages, marks, outdir / f"{name}-spreads.pdf")
        return
    pages, spreads = split_spreads(source_pages, args.right_binding)
    if spreads:
        print(f"見開きを左右に分けた: {', '.join(map(str, spreads))} ページ目（元 PDF）", file=sys.stderr)
    added = -len(pages) % 4
    if args.impose:
        pages = pad_to_multiple_of_4(pages)
    bleed_want = args.bleed * MM
    short = check_bleed(pages, bleed_want)
    if short:
        exit_short_bleed(short, args.bleed, "見開きを分けた後のページ番号")
    forms: dict[int, IndirectObject] = {}

    if args.impose:
        # 配置先は「最大の仕上がり＋小口の塗り足し（＋トンボの余白）」×「天地も同様」。トンボは面全体に描く
        trims = [trim_and_bleed(p[0], p[1])[0] for p in pages if p is not None]
        margin = bleed_want + (MARK_PAD if marks else 0.0)
        size = (max(t[2] - t[0] for t in trims) + margin, max(t[3] - t[1] for t in trims) + 2 * margin)
        placed_writer = PdfWriter()
        placed = [place(placed_writer, p, i, size, args.right_binding, bleed_want, forms) for i, p in enumerate(pages)]
        writer = impose(placed, size, args.right_binding)
        if marks:
            add_sheet_marks(writer)
        out = outdir / f"{name}-imposed.pdf"
    else:
        writer = PdfWriter()
        for p in pages:
            place_submit(writer, p, marks, bleed_want, forms)
        out = outdir / f"{name}.pdf"
    writer.write(out)
    print(out)
    if added:
        if args.impose:
            print(f"注意: 4 の倍数にするため白ページを {added} 枚、裏表紙の手前に足した", file=sys.stderr)
        else:
            print(
                f"注意: ページ数 {len(pages)} が 4 の倍数でない（中綴じなら {added} ページ足りない）", file=sys.stderr
            )


if __name__ == "__main__":
    main()
