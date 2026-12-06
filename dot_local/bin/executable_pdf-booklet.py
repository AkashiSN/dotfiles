#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["pypdf>=5"]
# ///
"""小さい判型の冊子 PDF を、試し刷り用・入稿用の PDF に変換する.

試し刷り（既定）: 大きい用紙に中綴じで刷って裁断する。例: A5 の冊子を A3 で刷り、A5 に裁断する。

1. 配置 (`<名前>-a4.pdf`)
   各ページを拡縮せず A4 などの大きいページに置く。仕上がり線のノド側を
   ページ端（= 折り目）に揃え、天地は中央に置く。中綴じは留めた側を裁断できないので、
   余白は小口と天地にだけ付ける。ノド側の塗り足しは折り目で切り落とし、残りは
   クリップで描画範囲を仕上がり＋塗り足しに限る（はみ出しが隣のページに重ならない）。
   小口と天地には塗り足しを付け、その外に裁断用のトンボを描く。
2. 面付け (`<名前>-a3.pdf`)
   配置したページを、見開き 2 ページずつ用紙 1 面に中綴じの順で並べる。
   プリンタドライバの製本機能を使わずに「実際のサイズ」・両面（短辺綴じ）で刷れば、
   ドライバが配置ページ単位で印刷可能範囲を削る（折り目側が欠ける）ことがない。

入稿用（`--submit`）: 印刷所に渡す PDF (`<名前>-submit.pdf`)。各ページを冊子の仕上がりサイズ＋四辺の
塗り足しのページにする（大きい用紙への配置はしない）。見開きを分けたページの折り目側の塗り足しには、
もう半分の絵柄がそのまま入る。`--impose` で中綴じの順に 2 ページずつ並べた面付け
(`<名前>-submit-imposed.pdf`) にする。トンボは `--marks` を付けたときだけ描く。
元ページは Form XObject としてそのまま使うので、画像の再圧縮や解像度の低下は起きない。

仕上がりサイズは TrimBox から取る。TrimBox が無ければ CropBox を仕上がりとみなす
（Canva などで塗り足し・トンボを付けずに書き出した、仕上がりちょうどの PDF）。`--trim A5` を付けると、
各ページの中央を A5 で切り取って仕上がりにする（拡縮しない。Canva の 560×794px の A5 は 148.17×210.08mm
なので、四辺を均等に少し落として A5 ちょうどにする）。
塗り足しは PDF に塗り足し（BleedBox / MediaBox が仕上がりより広い分）があればそれを使い、
無ければ仕上がりの縁の内側を仕上がり線で折り返して写した「ミラー塗り足し」を作る。
ページ数が 4 の倍数でなければ、裏表紙の手前に白ページを足す。

見開きを 1 ページで作った PDF（A5 の冊子に A4 横のページが混じる Canva の書き出しなど）は、
幅が単ページの約 2 倍で高さが同じページを見開きとみなし、配置の前に左右の 2 ページへ分ける。
分けたページは折り目側でちょうど切れるので、絵柄は折り目をまたいで続く。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from pypdf import PageObject, PdfWriter, Transformation
from pypdf.generic import (
    ContentStream,
    DictionaryObject,
    IndirectObject,
    NameObject,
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
MARK_GAP = 3 * MM  # 塗り足しの外側からトンボまでの間隔
MARK_LEN = 10 * MM
MARK_WIDTH = 0.25
DEFAULT_BLEED = 3.0  # mm
SEAM = 0.5  # pt。ミラー塗り足しの継ぎ目を仕上がり線から内側へ離す幅
SPREAD_TOL = 0.02  # 見開きとみなす幅・高さの許容誤差（比率）
SIDES = ("left", "right", "bottom", "top")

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


def set_trim(pages: list[PageObject], size: tuple[float, float]) -> list[str]:
    """各ページの TrimBox を、今の仕上がり枠の中央で size（pt の幅, 高さ）にする.

    拡縮はせず、はみ出す分を四辺から均等に落とす（落とした外側は塗り足しの扱いになる）。幅が size の
    1.5 倍を超えるページは見開きとみなし、天地だけ揃える（左右は split_spreads が折り目から単ページの幅ずつ
    取る）。ページが size より小さい辺は今の枠のままにする（枠を広げると絵柄の無い白が仕上がりに入る）。
    戻り値は、小さくて揃えられなかったページの警告文。
    """
    w, h = size
    warnings: list[str] = []
    for no, page in enumerate(pages, 1):
        if page.rotation:
            page.transfer_rotation_to_content()
        x0, y0, x1, y1 = page_trim(page)
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        half_w = (x1 - x0) / 2 if x1 - x0 > 1.5 * w else min(w, x1 - x0) / 2
        half_h = min(h, y1 - y0) / 2
        short = [
            f"{name} {have / MM:.2f}mm"
            for name, have, want in (("幅", x1 - x0, w), ("高さ", y1 - y0, h))
            if want - have > 0.01 and not (name == "幅" and have > 1.5 * w)
        ]
        if short:
            warnings.append(f"注意: {no} ページ目は仕上がりより小さい（{'、'.join(short)}）。その辺は元の大きさのまま")
        page.trimbox = RectangleObject([cx - half_w, cy - half_h, cx + half_w, cy + half_h])
    return warnings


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

    辺ごとの値: "none"（塗り足しなし。仕上がり線で切る）/ "real"（元ページの絵柄が仕上がりの外へ
    続いているのでそのまま使う）/ "mirror"（縁を折り返して作る）。spine は塗り足しを付けない辺
    （配置で折り目に当たる辺）。None なら四辺とも付ける。
    """
    _, existing = trim_and_bleed(src, trim)
    modes = dict.fromkeys(SIDES, "real" if existing >= 0.1 * MM else "mirror")
    bleed = min(existing, bleed_want) if existing >= 0.1 * MM else bleed_want
    if trim is not None:
        # 見開きの半分の折り目側には、もう半分の絵柄が続いている
        modes[fold_side(src, trim)] = "real"
    if spine is not None:
        modes[spine] = "none"
    if bleed <= 0:
        modes = dict.fromkeys(SIDES, "none")
    return modes, bleed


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

    描画は辺ごとの modes に従って「仕上がり＋塗り足し」にクリップする。page の TrimBox / BleedBox も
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

    def draw(rx0: float, ry0: float, rx1: float, ry1: float, flip_x: float | None, flip_y: float | None) -> None:
        """矩形でクリップして元ページを描く。flip_x / flip_y はその座標の線で折り返す."""
        a, e = (1, dx) if flip_x is None else (-1, 2 * flip_x - dx)
        d, f = (1, dy) if flip_y is None else (-1, 2 * flip_y - dy)
        ops.append(
            f"q {rx0:.3f} {ry0:.3f} {rx1 - rx0:.3f} {ry1 - ry0:.3f} re W n {a} 0 0 {d} {e:.3f} {f:.3f} cm /Fx Do Q"
        )

    # ミラーの折り返し線（継ぎ目）は仕上がり線より SEAM だけ内側に置く。仕上がり線の上は元ページの図形の
    # 端が重なっていて、継ぎ目をそこに置くと表示でアンチエイリアスの細線が出る。継ぎ目の両側が元ページの
    # 内側の絵柄になれば線は出ない。仕上がり線から SEAM 内側までは裁断で落ちる幅に入る。
    # 帯は後から重ねるものの下へ潜るように SEAM 広く描き、角と本体は継ぎ目でちょうど切る:
    # 左右の帯 → 天地の帯 → 角 → 本体の順。
    edge = {"left": x0, "right": x1, "bottom": y0, "top": y1}
    sign = {"left": -1, "right": 1, "bottom": -1, "top": 1}  # 外側の向き
    axis = {s: edge[s] - sign[s] * SEAM for s in SIDES}
    outer = {s: edge[s] + sign[s] * ext[s] for s in SIDES}
    cut = {s: axis[s] if modes[s] == "mirror" else outer[s] for s in SIDES}  # 本体のクリップ

    def span(a: float, b: float) -> tuple[float, float]:
        return min(a, b), max(a, b)

    for s in ("left", "right"):
        if modes[s] == "mirror":
            bx0, bx1 = span(axis[s] - sign[s] * SEAM, outer[s])
            draw(bx0, outer["bottom"], bx1, outer["top"], axis[s], None)
    for s in ("bottom", "top"):
        if modes[s] == "mirror":
            by0, by1 = span(axis[s] - sign[s] * SEAM, outer[s])
            draw(outer["left"], by0, outer["right"], by1, None, axis[s])
    for sx in ("left", "right"):
        for sy in ("bottom", "top"):
            if modes[sx] == "mirror" and modes[sy] == "mirror":
                cx0, cx1 = span(axis[sx], outer[sx])
                cy0, cy1 = span(axis[sy], outer[sy])
                draw(cx0, cy0, cx1, cy1, axis[sx], axis[sy])
    draw(cut["left"], cut["bottom"], cut["right"], cut["top"], None, None)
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
    marks: bool,
    bleed_want: float,
    forms: dict[int, IndirectObject],
) -> PageObject:
    """1 ページ分を、ノド側をページ端（折り目）に揃えて size のページに配置し writer に追加する."""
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
    (x0, y0, x1, y1), ops = draw_src(writer, page, item, origin, modes, bleed, forms)
    if marks:
        fore = [(x1, 1)] if spine_left else [(x0, -1)]
        ops += mark_ops(x0, y0, x1, y1, bleed, fore)
    return finish(writer, page, ops)


def place_submit(
    writer: PdfWriter, item: Item, marks: bool, bleed_want: float, forms: dict[int, IndirectObject]
) -> PageObject:
    """入稿用: 1 ページを「仕上がり＋四辺の塗り足し（＋トンボの余白）」のページにして writer に追加する."""
    src, trim_override = item  # type: ignore[misc]
    (tx0, ty0, tx1, ty1), _ = trim_and_bleed(src, trim_override)
    tw, th = tx1 - tx0, ty1 - ty0
    modes, bleed = bleed_modes(src, trim_override, bleed_want, None)
    margin = bleed + (MARK_GAP + MARK_LEN if marks else 0.0)
    page = writer.add_blank_page(width=tw + 2 * margin, height=th + 2 * margin)
    (x0, y0, x1, y1), ops = draw_src(writer, page, item, (margin, margin), modes, bleed, forms)  # type: ignore[arg-type]
    if marks:
        ops += mark_ops(x0, y0, x1, y1, bleed, [(x0, -1), (x1, 1)])
    return finish(writer, page, ops)


def mark_ops(x0: float, y0: float, x1: float, y1: float, bleed: float, sides: list[tuple[float, int]]) -> list[str]:
    """トンボ（仕上がり線の延長）を描く PDF オペレータ.

    天地には常に描き、左右は sides に挙げた辺（(x 座標, 外向き ±1)）にだけ描く。
    """
    g = bleed + MARK_GAP
    ops = [f"q {MARK_WIDTH} w 0 0 0 1 K"]

    def line(a: float, b: float, c: float, d: float) -> None:
        ops.append(f"{a:.3f} {b:.3f} m {c:.3f} {d:.3f} l S")

    for fore, s in sides:
        for y in (y0, y1):
            line(fore + s * g, y, fore + s * (g + MARK_LEN), y)
    for x in (x0, x1):
        line(x, y0 - g, x, y0 - g - MARK_LEN)
        line(x, y1 + g, x, y1 + g + MARK_LEN)
    ops.append("Q")
    return ops


def impose(placed: list[PageObject], size: tuple[float, float], right_binding: bool) -> PdfWriter:
    """配置済みページを中綴じの順に 2 ページずつ用紙 1 面へ並べる.

    用紙の TrimBox / BleedBox は左右のページの枠を合わせたものにする（入稿用の面付けで使う）。
    """
    pw, ph = size
    n = len(placed)
    writer = PdfWriter()
    for k in range(n // 4):
        # 左綴じの 1 枚目: 表 n|1、裏 2|n-1（ページ番号は 1 始まり）
        for left, right in ((n - 2 * k, 1 + 2 * k), (2 + 2 * k, n - 1 - 2 * k)):
            if right_binding:
                left, right = right, left
            sheet = writer.add_blank_page(width=2 * pw, height=ph)
            boxes: dict[str, list[float]] = {}
            for no, shift in ((left, 0.0), (right, pw)):
                src = placed[no - 1]
                sheet.merge_transformed_page(src, Transformation().translate(shift, 0))
                for name in ("/TrimBox", "/BleedBox"):
                    if name in src:
                        b = [float(v) for v in src[name]]
                        b = [b[0] + shift, b[1], b[2] + shift, b[3]]
                        cur = boxes.get(name)
                        boxes[name] = (
                            b
                            if cur is None
                            else [min(cur[0], b[0]), min(cur[1], b[1]), max(cur[2], b[2]), max(cur[3], b[3])]
                        )
            for name, b in boxes.items():
                sheet[NameObject(name)] = RectangleObject(b)
    return writer


def size_tag(w: float, h: float) -> str:
    """pt の (幅, 高さ) を `a4` のような名前（無ければ `210x297`）にする. 縦横どちらの向きでも引く."""
    for k, (sw, sh) in SIZES.items():
        if {round(w / MM), round(h / MM)} == {sw, sh}:
            return k.lower()
    return f"{w / MM:.0f}x{h / MM:.0f}"


def main() -> None:
    ap = argparse.ArgumentParser(
        description="小さい判型の冊子 PDF を、試し刷り（大きい用紙で中綴じ→裁断）や入稿用に配置・面付けする",
    )
    ap.add_argument("file", type=Path, help="入力 PDF（例: Canva から仕上がりサイズで書き出した A5 冊子）")
    ap.add_argument(
        "--submit",
        action="store_true",
        help="入稿用: 各ページを仕上がり＋四辺の塗り足しのページにする（大きい用紙への配置はしない）",
    )
    ap.add_argument(
        "--page", type=parse_size, default="A4", help="試し刷り: 配置先のページサイズ（既定 A4。用紙はこの 2 倍）"
    )
    ap.add_argument("--right-binding", action="store_true", help="右綴じ（縦書きの冊子など）")
    ap.add_argument(
        "--marks",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="トンボを描く / 描かない（既定: 試し刷りは描く、入稿用は描かない）",
    )
    ap.add_argument(
        "--bleed",
        type=float,
        default=DEFAULT_BLEED,
        help=f"塗り足しの幅 mm（既定 {DEFAULT_BLEED:g}）。PDF に塗り足しが無ければミラーで作り、あればこの幅までを使う。0 で付けない",
    )
    ap.add_argument(
        "--impose",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="中綴じの順に 2 ページずつ面付けする / しない（既定: 試し刷りはする、入稿用はしない）",
    )
    ap.add_argument(
        "--trim",
        type=parse_size,
        default=None,
        help="仕上がりサイズ（A5 や 148x210 mm）。各ページの中央をこの大きさで切り取って仕上がりにする（拡縮しない）。"
        "見開きは天地だけ揃える。既定は PDF の TrimBox（無ければ CropBox）",
    )
    ap.add_argument("--no-split", dest="split", action="store_false", help="見開きのページを左右に分けない")
    ap.add_argument("-o", "--outdir", type=Path, default=None, help="出力先ディレクトリ（既定: 入力と同じ）")
    args = ap.parse_args()
    marks = (not args.submit) if args.marks is None else args.marks
    do_impose = (not args.submit) if args.impose is None else args.impose

    src = args.file.resolve()
    outdir = (args.outdir or src.parent).resolve()
    outdir.mkdir(parents=True, exist_ok=True)

    # 回転の正規化で元ページの内容を書き換えるので、writer に属したページとして読む
    source_pages = list(PdfWriter(clone_from=src).pages)
    if args.trim is not None:
        for warning in set_trim(source_pages, args.trim):
            print(warning, file=sys.stderr)
    if args.split:
        pages, spreads = split_spreads(source_pages, args.right_binding)
        if spreads:
            print(f"見開きを左右に分けた: {', '.join(map(str, spreads))} ページ目（元 PDF）", file=sys.stderr)
    else:
        pages = [(p, None) for p in source_pages]
    added = -len(pages) % 4
    if do_impose:
        pages = pad_to_multiple_of_4(pages)
    bleed_want = args.bleed * MM
    forms: dict[int, IndirectObject] = {}
    outputs: list[Path] = []

    if args.submit and not do_impose:
        writer = PdfWriter()
        for p in pages:
            place_submit(writer, p, marks, bleed_want, forms)
        outputs.append(outdir / f"{src.stem}-submit.pdf")
        writer.write(outputs[-1])
    else:
        if args.submit:
            # 入稿用の面付け: 配置先は「最大の仕上がり＋小口の塗り足し（＋トンボの余白）」×「天地も同様」
            trims = [trim_and_bleed(p[0], p[1])[0] for p in pages if p is not None]
            margin = args.bleed * MM + (MARK_GAP + MARK_LEN if marks else 0.0)
            size = (max(t[2] - t[0] for t in trims) + margin, max(t[3] - t[1] for t in trims) + 2 * margin)
        else:
            size = args.page
        placed_writer = PdfWriter()
        placed = [
            place(placed_writer, p, i, size, args.right_binding, marks, bleed_want, forms) for i, p in enumerate(pages)
        ]
        if args.submit:
            out = outdir / f"{src.stem}-submit-imposed.pdf"
        else:
            out = outdir / f"{src.stem}-{size_tag(*size)}.pdf"
            placed_writer.write(out)
            outputs.append(out)
            out = outdir / f"{src.stem}-{size_tag(2 * size[0], size[1])}.pdf" if do_impose else None
        if do_impose and out is not None:
            impose(placed, size, args.right_binding).write(out)
            outputs.append(out)

    for out in outputs:
        print(out)
    if added:
        if do_impose:
            print(f"注意: 4 の倍数にするため白ページを {added} 枚、裏表紙の手前に足した", file=sys.stderr)
        elif args.submit:
            print(
                f"注意: ページ数 {len(pages)} が 4 の倍数でない（中綴じなら {added} ページ足りない）", file=sys.stderr
            )


if __name__ == "__main__":
    main()
