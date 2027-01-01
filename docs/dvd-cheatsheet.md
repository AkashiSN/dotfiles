# dvd-video チートシート

動画ファイルから、家庭用の DVD プレーヤーで再生できる DVD-Video（NTSC）を作って焼く。
結婚式場など「DVD-Video で持ち込み」と指定される上映向け。メニューは作らず、ディスクを入れると
本編が始まり、終わると止まる。画質を優先し、相手が BD を再生できるなら `bd-video`（[bd-cheatsheet.md](bd-cheatsheet.md)）を使う。

実体は `dot_local/bin/executable_dvd-video`（`~/.local/bin/dvd-video`）。ISO の確認は
`dot_local/libexec/dvd-video/executable_check-iso.py`（`~/.local/libexec/dvd-video/check-iso.py`）、
24p の動画に表示の目印を付けるのは同じ場所の `executable_pulldown.py`。テストは `tests/dvd-video/`
（`uv run --with pytest pytest tests/dvd-video -q`）。

## 使い方

```sh
dvd-video make movie.mov              # → movie_DVD.iso（同じフォルダ）
dvd-video make movie.mov -o out.iso --label MY_MOVIE --keep
dvd-video check movie_DVD.iso         # 家庭用プレーヤーで読める並びか確かめる（make の最後でも走る）
dvd-video status                      # ドライブとディスクの状態
dvd-video burn movie_DVD.iso          # 焼く（4 倍速・ファイナライズ・照合）
dvd-video burn movie_DVD.iso --speed 8 --test   # 先にテスト書き込みをする
```

| オプション | 意味 |
| --- | --- |
| `make -o <iso>` | 出力先。名前は `.iso` で終わらせる。既定は `<動画名>_DVD.iso` |
| `make --label <名前>` | ディスクのボリューム名（英数字と `_`、32 文字まで）。既定は動画名から作り、英数字が無ければ `DVD_VIDEO` |
| `make --keep` | 途中のファイル（`movie.mpg` / `VIDEO_TS` / `dvdauthor.log`）を `<出力名>.work/` に残す。その名前のものが前からあれば、何もせずに止まる |
| `burn --speed <n>` | 書き込み速度（既定 4）。DVD-R は 4 倍くらいが無難 |
| `burn --test` | 先に、レーザーを点けないテスト書き込みをする（途中でディスクの入れ直しが要ることがある） |

## make がすること

1. **ffmpeg** で MPEG-2 の DVD 用ストリームにする
   - 720×480。4:3 に近い横長の動画は 4:3、それ以外（16:9・縦長）は 16:9 ワイド。比率が合わない分は黒帯
   - 色は HD の BT.709 から SD の BT.601 へ変換
   - 23.976 / 24fps は **24 コマのまま圧縮**し、29.97fps で表示する目印を付ける（ソフトプルダウン）。
     コマごとの RFF（`repeat_first_field`）と TFF（`top_field_first`）で、1 枚おきに 3 フィールドと 2 フィールドずつ
     表示させる。4 コマが 5 フレーム分の時間になる。コマの時刻（PTS / DTS）は ffmpeg の `setts` で同じ並びにし、
     目印は `pulldown.py` ができたファイルの中に書き込む。`setts` の `prescale` が要るので、古い ffmpeg では
     理由を示して止まる（8.1 で確認）
   - 29.97fps はそのまま、ほかは 29.97fps に変換
   - 映像は 2 パスで平均 8Mbps（ピーク 8.5Mbps）まで。量子化の下限は 1（`-qmin 1 -lmin 118`）。
     写真が止まっている場面が多い動画は下限で頭打ちになり、平均は 4〜5Mbps 程度になる（容量の不足ではない）。
     長い動画は 4.3GB に収まるよう平均を下げ、2Mbps を切るなら止まる
   - 音声は AC-3 448kbps ステレオ 48kHz。音声の無い動画は音声なし
2. **dvdauthor** で `VIDEO_TS` にまとめる（first play で本編へ、終わったら `exit`）
3. **mkisofs -dvd-video -udf**（cdrtools）で ISO にする。UDF 1.02 + ISO9660 のブリッジで、
   `VIDEO_TS.IFO → VIDEO_TS.BUP → VTS_01_0.IFO → VTS_01_1.VOB → VTS_01_0.BUP` を IFO の番地どおりに並べる
4. **check** を通す（下）。合格してから、`<出力名>.iso` に置く

検査に落ちた ISO は `<出力名>.failed.iso`（前からあれば `<出力名>.2.failed.iso` …）になり、`burn` はこの名前を断る。

`make` が書き換えるのは、合格したあとの `<出力名>.iso` だけ。途中のファイルは、出力と同じ場所に毎回新しく作る隠しフォルダ
（`.dvd-video.XXXXXX`）に置き、終わると消す。失敗しても前の ISO は残る。前からある `<出力名>.work` や `.failed.iso` には触らない。
出力が元の動画と同じファイルだったり、フォルダやリンクだったりすると、作り始める前に断る。

## check がすること

家庭用プレーヤーは、ファイル名で探さず、IFO に書かれたセクタの番地で VOB や BUP を読みにいく。
`check` は ISO9660 のディレクトリから各ファイルの実際の位置を読み、`VIDEO_TS.IFO`・`VTS_xx_0.IFO` に
書かれた番地と 1 つずつ照らし合わせる。UDF 1.02（NSR02）と ISO9660 があるかも見る。外部ツールは使わない
（python3 だけ）。終了コードは合格 0・不合格 1。

**パソコンの再生ソフト（ffmpeg・VLC・Mac の DVD プレーヤーなど）で再生できても、家庭用プレーヤーで
読めるとは限らない。** それらはファイル名でファイルを探すので、番地がずれていても再生できてしまう。
焼く前の確認には `check` を使う。

元動画は高画質のマスター（ProRes など、1920×1080）を渡す。DaVinci Resolve なら QuickTime /
ProRes 422 HQ / タイムラインと同じフレームレート / 音声 Linear PCM 48kHz で書き出す。
29.97fps に変えて書き出さない（24 コマのまま渡すと、1 コマに使えるデータが増える）。

## burn がすること

1. ISO を、同じ場所の隠しフォルダに複製する。検査から突き合わせまで同じ複製を使い、終わると消す。
   - ISO と同じ場所にフォルダを作れないとき（書き込めない場所など）は、`TMPDIR`（無ければ `/tmp`）に作る
   - 同じボリュームの APFS なら一瞬で複製できる。できないときは普通に写し、複製を置く側に ISO の大きさを超える空きが要る。
     足りなければ焼かずに止まる
2. `check` を通す。不合格の ISO は焼かない。`.failed.iso` で終わる名前は、検査もせずに断る（大文字と小文字は区別しない。
   リンクなら、その先の名前も見る）
3. ドライブが 1 台だけで、空の DVD-R が入っていて、ISO が収まるか確かめる。DVD+R・DVD-RW・BD-R・CD-R などほかの種類は断り、
   `drutil` が失敗したときや、表示に重複や食い違いがあるときも焼かない。焼く直前（`--test` のときは入れ直したあと）にも、
   ドライブの数を含めて、同じことをもう一度確かめる
4. `--test` を付けたときだけ、`hdiutil burn -testburn`（レーザーを点けずに一連の流れを通す）
5. `hdiutil burn -speed 4 -forceclose -verifyburn`（ファイナライズして、書いた内容を照合）
6. 焼いたディスクと ISO の中の `VIDEO_TS` を 1 ファイルずつ、数も含めて突き合わせ、同じなら取り出す
   （書き込み直後はディスクがすぐ見えないので、マウントされるまで最大 60 回・1 秒おきに待つ）

テスト書き込みのあとは、`-noeject` を付けていてもディスクが出てくることがある。入れ直せば本番が始まる（それまで待っている）。
本番は照合込みで十数分かかることがあり、終わるまで進み具合は出ない。**途中で抜かない。**

## ディスクとドライブ

- **国内メーカーの「データ用」DVD-R（4.7GB）** を使う。DVD+R・DVD-RW・「録画用」「CPRM 対応」は避ける
  （家庭用プレーヤーで読めないことがある）
- 外付けドライブは Mac に直挿しだと認識されないことがある（USB の接続記録すら出ない）。
  そのときは **USB ハブ経由**で繋ぐと認識した（Pioneer BDR-UD02 で確認）。`drutil list` に出れば使える。
  `SupportLevel` が `Unsupported` でも書き込めた
- 焼いたら **家庭用の DVD プレーヤーとテレビで再生を確かめる**。PC での確認だけでは足りない

## 確認のしかた

```sh
# 抜き出したフレームを見る（正方形の画素に）
ffmpeg -ss 60 -i out.work/DVD/VIDEO_TS/VTS_01_1.VOB \
  -vf "scale=854:480:in_color_matrix=bt601" -frames:v 1 check.png
# 24p の目印（top_field_first と repeat_pict）。1,1 → 0,0 → 0,1 → 1,0 を繰り返す
ffprobe -v error -select_streams v:0 -show_entries frame=top_field_first,repeat_pict -of csv=p=0 movie.mpg | head
# 映像・音声の形式
ffprobe -v error -show_entries stream=codec_name,display_aspect_ratio,field_order,r_frame_rate movie.mpg
```

24p の動画では、`r_frame_rate` が 60000/1001 と出ることがある。ffprobe がコマの間隔（2 と 3 フィールド）から推測した
値で、ヘッダーに書かれているのは 29.97。

テレビでは画面の端が切れることがあるので、文字は上下左右 5% より内側に置く。

## 経緯

- **2026-12（ISO の作り方を変えた）**: 以前は `hdiutil makehybrid -udf` で ISO を作っていた。これは UDF だけで、
  VIDEO_TS のファイルも IFO の番地と関係ない位置に置く（`VIDEO_TS.IFO` が最後に来るなど）。この ISO を焼いた
  DVD-R は、パナソニックの BD レコーダーとポータブル DVD プレーヤーの 2 台とも、AUDIO_TS / VIDEO_TS の
  フォルダが出るだけで再生できなかった（パソコンでは再生できていた）。`hdiutil makehybrid -iso -udf
  -udf-version 1.02` にしても並びは直らない。`mkisofs -dvd-video -udf`（cdrtools）に替え、焼く前の `check` を
  足した。作り直した DVD-R はポータブル DVD プレーヤーで再生できた。xorriso は `-dvd-video` と UDF に
  対応していないので使えない。
- **2026-12（音声を AC-3 に）**: 以前は LPCM 48kHz 16bit だった。ffmpeg の dvd 形式に LPCM を入れると、
  dvdauthor が `Audio pts for channel … moves backwards … please remultiplex input` を約 10 万行出していた
  （音声パケットの時刻がわずかに前後する）。家庭用プレーヤーで音が途切れるおそれがあるので、DVD 標準の
  AC-3 448kbps にした（警告 0 件）。
- **2026-12（画質）**: 以前は 1 パスで平均 7Mbps（ピーク 8Mbps）、量子化の下限 2 だった。2 パス・平均 8Mbps
  （ピーク 8.5Mbps）・下限 1 にした。
- **2027-01（ソフトプルダウンに）**: 以前は 24p の動画を ffmpeg の `telecine` で 29.97i に増やしてから圧縮していた。
  増えたコマにデータを取られ、2 枚の絵が縞に混ざったコマは圧縮もしにくく、動きの細かい場面でブロックノイズが
  目立っていた。24 コマのまま圧縮して目印を付ける方式に替えた。1 分の実写では、同じ 8Mbps で PSNR の平均が
  38.0 → 39.4dB、一番悪い 1 秒が 31.8 → 32.9dB
  （前者は 30 コマに増やした絵、後者は 24 コマの絵を基準にした値）。水面や石畳が動く場面のブロックノイズは減るが、MPEG-2 と
  9.8Mbps の上限があるので無くならない。目印を付けた映像を後から ffmpeg の `-c copy` でまとめると、コマの時刻が
  最大 1 フィールドほどずれ、GOP の先頭に時刻の無いところができたため、時刻は圧縮と同時に `setts` で付けている。
  この方式で焼いた DVD-R は、ポータブル DVD プレーヤー（9DCB5PDV-BK）とパナソニックの
  BD レコーダー（DMR-2X301）で再生でき、見た目の画質も以前の方式の DVD より良かった。
- **2027-01（前からあるファイルを触らないようにした）**: 以前は `<出力名>.work/` を中身ごと消してから使い、前の ISO も
  新しい ISO を作る前に消していた。検査に落ちた ISO も `<出力名>.iso` のまま残っていた。
- **2027-01（テスト書き込みを既定から外した）**: 以前は毎回テスト書き込みをしていた。`-noeject` を付けても終わると
  ディスクが出てきて、入れ直すまで本番が始まらなかった。焼いた後の照合で失敗は分かるので、`--test` を付けた
  ときだけにした。
