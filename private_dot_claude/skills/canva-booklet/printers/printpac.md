# プリントパック（printpac.co.jp）の中綴じ冊子

確認日: 2026-12-21。出典:

- 公式動画「データ不備対策 中綴じ冊子の印刷データ作成時の注意点とデータ入稿の流れ」
  <https://www.youtube.com/watch?v=jBbtF4ZFnDQ>（入稿形式・クイックデータチェックの流れ）
- Canva 印刷データ作成・ご注文ガイド <https://www.printpac.co.jp/contents/pdc/point_c_guide.html>
- データ作成の基礎（塗り足し・トンボ） <https://www.printpac.co.jp/contents/technicalguide/kiso.html>
- Illustrator のページ物・トンボ <https://www.printpac.co.jp/contents/technicalguide/illustrator.html>

## 決まっていること（スキルの質問を省く）

| 項目 | 値 | 根拠 |
| --- | --- | --- |
| 入稿の形式 | **見開き（ページ順）**: 1 面目が 裏表紙｜表紙（左綴じ。右綴じは 表紙｜裏表紙）、続けて 2｜3、4｜5 … | 動画。「単ページ」「見開き（ページ順）」「見開き（ページ組）」から選べ、仕上がりの分かりやすいページ順の見開きを勧めている |
| 塗り足し | 天地左右 3mm | 基礎ガイド「ヌリタシを上下左右3ｍｍずつ」 |
| トンボ | 付ける | PDF 入稿ガイド「トラブルの約 60% がトリムマークが付いていない」 |
| フラット化 | **しない**（フラット化なしの書き出し 1 回だけ。単ページ・試し刷り用もこれから作る） | Canva ガイド。フラット化は「高品質な印刷には向かない」（文字のふちがぼやける・細い文字が潰れる） |
| 仕上げ | Acrobat Pro で PDF/X-1a（Japan Color 2001 Coated）に変換したものを入稿する | Canva ガイドの方法 1。変換しないままの Canva の PDF は「印刷上の不具合について保証いたしかねます」 |
| 色 | CMYK / RGB どちらも可（スキルで聞く。既定 CMYK） | Canva ガイド |

Canva ガイドは書き出しで「トリムマークと塗り足し」を**オフ**にするよう書いているが、このスキルでは**オン**に
する。オフでは塗り足しの絵柄が出ず、`pdf-booklet.py` が塗り足しとトンボを作れない（Canva のトンボは
`pdf-booklet.py` が切り落として描き直す）。

## 入稿用 PDF を作る

```sh
pdf-booklet.py <フォルダ名>_印刷確認用-非フラット.pdf --trim A5 --submit --spreads --marks --name <フォルダ名>_入稿用 [--right-binding]
```

出力は `<フォルダ名>_入稿用-spreads.pdf`。各面は仕上がり 2 ページ分＋外周 3 辺の塗り足し 3mm＋トンボ
（A5 なら 1 面 328×242mm、TrimBox 296×210mm）。Canva で見開きに作ったページは分けずにそのまま 1 面になる。
白ページを足したときや、見開きが奇数ページから始まって止まったときは、ユーザに伝える。

## Acrobat Pro で PDF/X-1a に変換してもらう

`<フォルダ名>_入稿用-spreads.pdf` を Acrobat Pro で開き、次を案内する（Acrobat Pro は 7 日間の無料体験でもよい）。

1. 「すべてのツール」→「さらに表示」→「印刷工程を使用」→「プリフライト」
2. 「PDF/X」の中の「PDF/X-1a（Japan Color 2001 Coated）に変換」をダブルクリック
3. 保存先を聞かれたら `~/Documents/<フォルダ名>/<フォルダ名>_入稿用-X1a.pdf` で保存
4. プリフライトの結果に赤い ✕ が無いことを確かめる

保存されたら、次で確かめる（PDF/X が `PDF/X-1:2001 PDF/X-1a:2001` か `PDF/X-1a:2003`、OutputIntent が
Japan Color 2001 Coated、ページの大きさと TrimBox が変換前と同じ）。

```sh
uv run -q --with pypdf python -I -c '
import sys; from pypdf import PdfReader
r = PdfReader(sys.argv[1]); pt = 25.4 / 72
info = r.metadata or {}
print("PDF/X:", info.get("/GTS_PDFXVersion"), info.get("/GTS_PDFXConformance"))
for oi in r.trailer["/Root"].get("/OutputIntents", []):
    oi = oi.get_object(); print("OutputIntent:", oi.get("/OutputConditionIdentifier"), oi.get("/Info"))
for i, p in enumerate(r.pages, 1):
    m, t = p.mediabox, p.trimbox
    print(i, f"{float(m.width)*pt:.1f}x{float(m.height)*pt:.1f}mm", f"(trim {float(t.width)*pt:.1f}x{float(t.height)*pt:.1f})")
' <フォルダ名>_入稿用-X1a.pdf
```

保存した名前が違っても（例: `_入稿用-spreads-X1a.pdf`）そのまま使う。見つからなければ、`_入稿用-spreads.pdf`
より新しい PDF を `find ~/Documents/<フォルダ名> -maxdepth 1 -newer <フォルダ名>_入稿用-spreads.pdf` で探す。
プリフライトのレポート PDF も置かれていれば、1 ページ目の「結果 (概要)」が「問題なし」かを読む。

### 変換前と見比べる

X-1a への変換では、Acrobat が透明を統合し、埋め込まれていないフォントを Mac にあるフォントで埋め込む
（レポートの「欠落しているフォントを埋め込む」）。Canva と違うフォントで埋め込まれると、プリフライトは
通っても字形が変わる。そこで、フォントがすべて埋め込まれているかを確かめ、変換前後を描画して比べる。

```sh
uv run -q --with pypdf --with pypdfium2 --with pillow --with numpy python -I -c '
import sys, numpy as np, pypdfium2 as pdfium
from pypdf import PdfReader
from PIL import Image
pre, x1a, out = sys.argv[1:4]
fonts = set()
def walk(res, seen):
    if res is None or id(res) in seen: return
    seen.add(id(res)); res = res.get_object()
    for f in (res.get("/Font") or {}).values():
        f = f.get_object(); fd = f.get("/FontDescriptor")
        if fd is None and "/DescendantFonts" in f: fd = f["/DescendantFonts"][0].get_object().get("/FontDescriptor")
        fonts.add((str(f.get("/BaseFont")), fd is not None and any(k in fd.get_object() for k in ("/FontFile", "/FontFile2", "/FontFile3"))))
    for x in (res.get("/XObject") or {}).values():
        x = x.get_object()
        if x.get("/Subtype") == "/Form": walk(x.get("/Resources"), seen)
for p in PdfReader(x1a).pages: walk(p.get("/Resources"), set())
print("フォント", len(fonts), "未埋め込み", [n for n, e in fonts if not e])
a, b = pdfium.PdfDocument(pre), pdfium.PdfDocument(x1a)
for i in range(len(a)):
    x = np.asarray(a[i].render(scale=150/72).to_pil().convert("RGB")).astype(int)
    y = np.asarray(b[i].render(scale=150/72).to_pil().convert("RGB")).astype(int)
    d = np.abs(x - y).max(axis=2)
    print(i + 1, f"平均差 {d.mean():.2f}", f"大きな差の画素 {(d > 40).mean() * 100:.3f}%")
    Image.fromarray(np.clip(d * 3, 0, 255).astype("uint8")).save(f"{out}/diff{i + 1}.png")
' <フォルダ名>_入稿用-spreads.pdf <変換後の PDF> <スクラッチの出力先>
```

- 未埋め込みのフォントがあれば入稿できない。Acrobat でアウトライン化してもらう。
- 差の画像（`diff<面>.png`。差が明るく出る）を Read で見る。写真の輪郭に沿った細い線やタイル状の境目は、
  透明の統合での再サンプリングなので問題ない。**文字が字形ごと明るく浮く**箇所があれば、その範囲を変換前後とも
  400dpi ほどで切り出して横に並べ、字形・太さ・位置が同じかを見る。違えばフォントが置き換わっているので、
  Canva でその文字のフォントを変えるか、Acrobat でアウトライン化してから変換し直す。
- 平均差は 3 前後まで、大きな差の画素は 1% 未満が目安（A5 8 ページ、写真の多い冊子で確かめた値）。

## 入稿（クイックデータチェック）

報告で次を案内する。

1. 注文時の入稿方法は「クイックデータチェック」
2. 注文後、マイページ → その注文の「データのご入稿 その場でチェック」→ 形式は「**見開き（ページ順）**」
3. 「まとめてアップロード」で `<フォルダ名>_入稿用-X1a.pdf` を選ぶ → 「全てのページを配置します」
4. 「このデータをチェックする」→ 並び順を確かめる（違えば Ctrl を押しながらドラッグで直せる）
5. 「確認用画像ダウンロード」の PDF で、色・文字・画像と、**端に白いすき間が無いか**を確かめる
6. 「3D データで確認」で、ページ順とページ番号の位置を確かめる → 「このデータで印刷をする」

## 報告に添える注意

- 文字や大事な絵柄は仕上がり線から 3mm 以上内側に（中綴じは内側のページほど小口が短く断裁される）。
  文字は 8pt 以上（Canva ガイド）。絵文字や特殊記号は使わない。
- 真ん中の見開き以外（8 ページなら 6｜7 など）は、刷ると別々の紙になって折り目で合わさる。中央をまたぐ
  細い文字や線は、少しずれて見えることがある。
- 大部数の注文では、Canva のデータは推奨されていない（黒が 4 色の掛け合わせになり、版ズレの原因になる）。
