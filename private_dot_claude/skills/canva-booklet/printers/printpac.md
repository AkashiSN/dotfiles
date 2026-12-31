# プリントパック（printpac.co.jp）の中綴じ冊子

確認日: 2026-12-21。出典:

- 公式動画「データ不備対策 中綴じ冊子の印刷データ作成時の注意点とデータ入稿の流れ」
  <https://www.youtube.com/watch?v=jBbtF4ZFnDQ>（入稿形式・クイックデータチェックの流れ）
- Canva 印刷データ作成・ご注文ガイド <https://www.printpac.co.jp/contents/pdc/point_c_guide.html>
- データ作成の基礎（塗り足し・トンボ） <https://www.printpac.co.jp/contents/technicalguide/kiso.html>
- Illustrator のページ物・トンボ <https://www.printpac.co.jp/contents/technicalguide/illustrator.html>
- クイックデータチェック ご利用手順 <https://www.printpac.co.jp/contents/pdc/point.html>（Canva は「トリムマークと
  塗り足し」なしの仕上がりサイズで入稿、トンボの色はレジストレーション 100% か CMYK 400%）
- クイックデータチェックの機能 <https://www.printpac.co.jp/contents/pdc/index.html>（ページサイズ修正は「拡大・縮小」）
- 2026-12-21 に A5 中綴じ 8 ページで実際にクイックデータチェックへ入稿して確かめた挙動（下の「クイックデータチェックの
  挙動」）

## 決まっていること（スキルの質問を省く）

| 項目 | 値 | 根拠 |
| --- | --- | --- |
| 入稿の形式 | **見開き（ページ順）**: 1 面目が 裏表紙｜表紙（左綴じ。右綴じは 表紙｜裏表紙）、続けて 2｜3、4｜5 … | 動画。「単ページ」「見開き（ページ順）」「見開き（ページ組）」から選べ、仕上がりの分かりやすいページ順の見開きを勧めている |
| 塗り足し | 天地左右 3mm | 基礎ガイド「ヌリタシを上下左右3ｍｍずつ」 |
| トンボ | **日本式トンボを付ける**（`--marks`。Illustrator の「トリムマークを作成」と同じ形、レジストレーション色） | クイックデータチェックはこの形のトンボで仕上がりを読み取り、塗り足しを切り落とす（実際に確かめた。下の「クイックデータチェックの挙動」） |
| フラット化 | **しない**（フラット化なしで書き出す。透明は PDF/X-1a への変換で統合される） | Canva ガイド。フラット化は「高品質な印刷には向かない」（文字のふちがぼやける・細い文字が潰れる） |
| 仕上げ | Acrobat Pro で PDF/X-1a（Japan Color 2001 Coated）に変換したものを入稿する | Canva ガイドの方法 1。変換しないままの Canva の PDF は「印刷上の不具合について保証いたしかねます」 |
| 色 | CMYK / RGB どちらも可（スキルで聞く。既定 CMYK） | Canva ガイド |

Canva ガイドは書き出しで「トリムマークと塗り足し」を**オフ**にし、仕上がりサイズで入稿するよう書いている（塗り足しは
プリントパックのシステムが自動で作る。作り方は非公開）。このスキルでは**オン**にして Canva の実際の絵柄を塗り足しに
使い、`pdf-booklet.py` が Canva のトンボを切り落として日本式トンボを描き直す。

### クイックデータチェックの挙動（2026-12-21 に確かめた）

| 入稿したデータ（A5 見開き 1 面） | 結果 |
| --- | --- |
| 塗り足し 3mm ＋ K 100% だけの 1 本線のトンボ（328×242mm。旧 `pdf-booklet.py`） | 「ご注文用紙サイズとご入稿データサイズが異なっております」「アップロードし直してください」（入稿の用紙サイズ 164×242。トンボを認識せず、ページ全体の半分で比べた） |
| 塗り足し 3mm、トンボなし（302×216mm） | 「データを自動的にご注文用紙サイズに修正しますか？」（151×216）。修正すると塗り足しごと 296×210mm に**縮小**される（確認用画像で確かめた）ので、選ばない |
| 塗り足し 3mm ＋ 日本式トンボ（338×252mm。`--marks`） | エラーなしで通り「UPLOAD:(296x210)」。確認用画像は仕上がり線で切り落としたものと一致（縮小なし） |

仕上がりサイズちょうど（296×210mm、塗り足しなし）なら通るはずだが、塗り足しはプリントパックが自動で作ったものになる。

## 入稿用 PDF を作る

```sh
pdf-booklet.py <フォルダ名>_印刷確認用-非フラット.pdf --trim A5 --spreads --marks --fit-bleed --name <フォルダ名>_入稿用-<版> [--right-binding]
```

出力は `<フォルダ名>_入稿用-<版>-spreads.pdf`。各面は仕上がり 2 ページ分＋外周の塗り足し 3mm＋日本式トンボ
（A5 なら 1 面 338×252mm、TrimBox 296×210mm、BleedBox 302×216mm）。Canva で見開きに作ったページは分けずにそのまま 1 面になる。
白ページを足したときや、見開きが奇数ページから始まって止まったときは、ユーザに伝える。

## Acrobat Pro で PDF/X-1a に変換してもらう

`<フォルダ名>_入稿用-<版>-spreads.pdf` を Acrobat Pro で開き、次を案内する（Acrobat Pro は 7 日間の無料体験でもよい）。

1. 「すべてのツール」→「さらに表示」→「印刷工程を使用」→「プリフライト」
2. 「PDF/X」の中の「PDF/X-1a（Japan Color 2001 Coated）に変換」をダブルクリック
3. 保存先を聞かれたら `~/Documents/<フォルダ名>/<フォルダ名>_入稿用-<版>-X1a.pdf` で保存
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
' <フォルダ名>_入稿用-<版>-X1a.pdf
```

保存した名前が違っても（例: `_入稿用-<版>-spreads-X1a.pdf`）そのまま使う。見つからなければ、`_入稿用-<版>-spreads.pdf`
より新しい PDF を `find ~/Documents/<フォルダ名> -maxdepth 1 -newer <フォルダ名>_入稿用-<版>-spreads.pdf` で探す。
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
' <フォルダ名>_入稿用-<版>-spreads.pdf <変換後の PDF> <スクラッチの出力先>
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
3. 「まとめてアップロード」で `<フォルダ名>_入稿用-<版>-X1a.pdf` を選ぶ → 「全てのページを配置します」
4. 「このデータをチェックする」→ 「UPLOAD:(296x210)」のように仕上がり 2 ページ分が出ること（トンボが
   認識された）と並び順を確かめる（違えば Ctrl を押しながらドラッグで直せる）。「データを自動的にご注文用紙サイズに
   修正しますか？」や「アップロードし直してください」が出たら、トンボが認識されていない。自動修正は選ばずに、
   メッセージの「入稿の用紙サイズ」を貼ってもらう
5. 「確認用画像ダウンロード」の PDF で、色・文字・画像と、**端に白いすき間が無いか**を確かめる。保存した場所を
   聞き、下の「確認用画像を見比べる」で縮小されていないかも確かめる
6. 「3D データで確認」で、ページ順とページ番号の位置を確かめる → 「このデータで印刷をする」

### 確認用画像を見比べる

確認用画像（`<注文番号>-sample.pdf`。各面は仕上がりの 296×210mm）を、入稿した X-1a の PDF を TrimBox で切り
落としたものと比べる。差が 2 前後なら切り落とし（期待どおり）。TrimBox で切った位置から 1px ほどずれることが
あるので、±3px の範囲でいちばん小さい差を取る。BleedBox ごと縮小したものとの差のほうが小さければ縮小されている。

```sh
uv run -q --with pypdf --with pypdfium2 --with pillow --with numpy python -I -c '
import sys, numpy as np, pypdfium2 as pdfium
from pypdf import PdfReader
from PIL import Image
smp, ours = sys.argv[1:3]
r = PdfReader(ours); s = 150 / 72
S, O = pdfium.PdfDocument(smp), pdfium.PdfDocument(ours)
for i in range(len(S)):
    sm = np.asarray(S[i].render(scale=s).to_pil().convert("RGB")).astype(int); H, W = sm.shape[:2]
    o = O[i].render(scale=s).to_pil().convert("RGB"); oa = np.asarray(o).astype(int); oh = o.size[1]
    t = [float(v) for v in r.pages[i].trimbox]; b = [float(v) for v in r.pages[i].bleedbox]
    X, Y = round(t[0] * s), round(oh - t[3] * s)
    crop = min(np.abs(sm - oa[Y + dy:Y + dy + H, X + dx:X + dx + W]).max(axis=2).mean() for dx in range(-3, 4) for dy in range(-3, 4))
    sc = np.asarray(o.crop((round(b[0] * s), round(oh - b[3] * s), round(b[2] * s), round(oh - b[1] * s))).resize((W, H), Image.LANCZOS)).astype(int)
    print(i + 1, f"切り落とし 差 {crop:.2f}", f"縮小 差 {np.abs(sm - sc).max(axis=2).mean():.2f}")
' <確認用画像の PDF> <フォルダ名>_入稿用-<版>-X1a.pdf
```

## 報告に添える注意

- 文字や大事な絵柄は仕上がり線から 3mm 以上内側に（中綴じは内側のページほど小口が短く断裁される）。
  文字は 8pt 以上（Canva ガイド）。絵文字や特殊記号は使わない。
- 真ん中の見開き以外（8 ページなら 6｜7 など）は、刷ると別々の紙になって折り目で合わさる。中央をまたぐ
  細い文字や線は、少しずれて見えることがある。
- 大部数の注文では、Canva のデータは推奨されていない（黒が 4 色の掛け合わせになり、版ズレの原因になる）。
