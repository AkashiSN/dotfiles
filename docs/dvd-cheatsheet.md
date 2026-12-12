# dvd-video チートシート

動画ファイルから、家庭用の DVD プレーヤーで再生できる DVD-Video（NTSC）を作って焼く。
結婚式場など「DVD-Video で持ち込み」と指定される上映向け。メニューは作らず、ディスクを入れると
本編が始まり、終わると止まる。

実体は `dot_local/bin/executable_dvd-video`（`~/.local/bin/dvd-video`）。

## 使い方

```sh
dvd-video make movie.mov              # → movie_DVD.iso（同じフォルダ）
dvd-video make movie.mov -o out.iso --label MY_MOVIE --keep
dvd-video status                      # ドライブとディスクの状態
dvd-video burn movie_DVD.iso          # テスト書き込み → 本番（4 倍速・ファイナライズ・照合）
dvd-video burn movie_DVD.iso --speed 8 --no-test
```

| オプション | 意味 |
| --- | --- |
| `make -o <iso>` | 出力先。既定は `<動画名>_DVD.iso` |
| `make --label <名前>` | ディスクのボリューム名（英数字と `_`、32 文字まで）。既定は動画名から作り、英数字が無ければ `DVD_VIDEO` |
| `make --keep` | 途中のファイル（`movie.mpg` / `VIDEO_TS` / `dvdauthor.log`）を `<出力名>.work/` に残す |
| `burn --speed <n>` | 書き込み速度（既定 4）。DVD-R は 4 倍くらいが無難 |
| `burn --no-test` | レーザーを点けないテスト書き込みを省く |

## make がすること

1. **ffmpeg** で MPEG-2 の DVD 用ストリームにする
   - 720×480。4:3 に近い横長の動画は 4:3、それ以外（16:9・縦長）は 16:9 ワイド。比率が合わない分は黒帯
   - 色は HD の BT.709 から SD の BT.601 へ変換
   - 23.976 / 24fps は 2-3 プルダウンで 29.97i（トップフィールド先）。29.97fps はそのまま、ほかは 29.97fps に変換
   - 映像は最大 7Mbps（ピーク 8Mbps）。長い動画は 4.3GB に収まるよう下げ、2Mbps を切るなら止まる
   - 音声は LPCM 48kHz 16bit ステレオ。音声の無い動画は音声なし
2. **dvdauthor** で `VIDEO_TS` にまとめる（first play で本編へ、終わったら `exit`）
3. **hdiutil makehybrid -udf** で ISO にする

元動画は高画質のマスター（ProRes など、1920×1080）を渡す。DaVinci Resolve なら QuickTime /
ProRes 422 HQ / タイムラインと同じフレームレート / 音声 Linear PCM 48kHz で書き出す。
29.97fps に変えて書き出さない（プルダウンはこちらでかける）。

## burn がすること

1. ドライブと空の DVD-R があるか確かめる
2. `hdiutil burn -testburn`（レーザーを点けずに一連の流れを通す）
3. `hdiutil burn -speed 4 -forceclose -verifyburn`（ファイナライズして、書いた内容を照合）
4. 焼いたディスクと ISO の中の `VIDEO_TS` を 1 ファイルずつハッシュで突き合わせ、取り出す

テスト書き込みのあとにディスクが出てくることがある。入れ直せば本番が始まる（それまで待っている）。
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
# 抜き出したフレームを見る（プルダウンを戻して正方形の画素に）
ffmpeg -ss 60 -i out.work/DVD/VIDEO_TS/VTS_01_1.VOB \
  -vf "fieldmatch,decimate,scale=854:480:in_color_matrix=bt601" -frames:v 1 check.png
# 映像・音声の形式
ffprobe -v error -show_entries stream=codec_name,display_aspect_ratio,field_order,r_frame_rate movie.mpg
```

テレビでは画面の端が切れることがあるので、文字は上下左右 5% より内側に置く。
