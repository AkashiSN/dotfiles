# cd-audio チートシート

音源や動画の音から、トラック間に隙間のない音楽 CD（CD-DA）を作って焼く。無音の動画と同時に再生して
重ねる、つながった曲を途切れさせずにトラックだけ分ける、といった用途向け。

実体は `dot_local/bin/executable_cd-audio`（`~/.local/bin/cd-audio`）。CUE の作成と突き合わせは
`dot_local/libexec/cd-audio/executable_cue.py`（`~/.local/libexec/cd-audio/cue.py`）。

## 使い方

```sh
cd-audio make movie.mov                          # 動画の音を 1 トラックに → movie_CD.cue / movie_CD.wav
cd-audio make movie.mov --split 3:32.92          # 全体の頭から 3:32.92 で 2 トラックに分ける
cd-audio make a.flac b.wav -o disc.cue           # 1 曲 1 トラック。曲の間に隙間は入らない
cd-audio check disc.cue                          # 隙間なしで焼ける形か（make の最後でも走る）
cd-audio burn disc.cue                           # テスト書き込み → 本番（8 倍速）→ 突き合わせ
cd-audio burn disc.cue --speed 16 --no-test
cd-audio verify disc.cue                         # 焼いた CD を後から突き合わせる
cd-audio status                                  # ドライブとディスクの状態
```

| オプション | 意味 |
| --- | --- |
| `make -o <cue>` | 出力先。WAV は同じ名前で隣に置く。既定は `<最初の入力>_CD.cue` |
| `make --split <時刻>` | 全体の頭からの時刻でトラックを分ける（`212.9` / `3:32.9`）。何回でも書ける |
| `burn --speed <n>` | 書き込み速度（既定 8）。ドライブが対応する速度に下げて焼く（4 / 10 / 16 倍速…のドライブなら 8 は 4 倍速） |
| `burn --no-test` | レーザーを点けないテスト書き込みを省く |

## make がすること

1. **ffmpeg** で 44.1kHz / 16bit / ステレオにする（ディザあり）。もともとこの形式の音は変えない。音量も変えない
2. 音を **1 本の WAV** につなぎ、**CUE** にトラックの頭の番地だけを書く。音を切らないので、続けて再生すると
   つなぎ目は分からない
3. 終わりの端数だけ、CD の番地の単位（1/75 秒）に合うまで無音で埋める
4. **check** を通す: 形式、隙間の指定（`PREGAP` / `INDEX 00`）が無いこと、トラックが 4 秒以上、全体が 80 分以内

区切りは 1/75 秒単位に切り捨てる。頭出しで音の頭が欠けないよう、`--split` は音の出る 0.04 秒ほど手前にする。

## burn がすること

1. `check` を通し、空の CD-R が入っているか確かめる
2. `cdrecord -dao -dummy`（レーザーを点けずに一連の流れを通す）
3. `cdrecord -dao`（SAO。ディスクを一度に書く）。トラックごとに書く方式（TAO）は間に 2 秒の無音が入るので使わない
4. **verify**: macOS が見せるトラックごとの AIFF を読み、トラックの長さと音の中身を WAV と 1 サンプルずつ比べる。
   焼いた直後に音楽 CD として見えないときは、ディスクを出して入れ直しを頼む（5 分待つ）

CD ドライブは音の読み書きの位置が機種ごとに一定数ずれるので、verify はずれを求めてから比べ、サンプル数を出す
（千サンプル = 23 ミリ秒くらいまでなら正常。Pioneer BDR-UD02 では 667）。

cdrecord は `Insufficient … privileges` / `Cannot set priority` / `high risk for buffer underruns` の警告を出す。
管理者権限なしで動かすと必ず出るもので、失敗ではない。`sudo` は使わず、データの供給が途切れても続きから
書けるドライブの機能（`driveropts=burnfree`。cdrecord の既定はオフ）で防ぎ、結果は verify で確かめる。

## ディスクとドライブ

- **CD-R** を使う。DVD-R に焼いても音楽 CD にはならない
- 外付けドライブは、直挿しで認識しないとき USB ハブ経由で繋ぐ（[dvd-cheatsheet.md](dvd-cheatsheet.md) と同じ）
- 焼いたら CD プレーヤーで再生を確かめる

## 動画と同時に再生するとき

- CD と DVD は別の機械なので、頭は人が合わせる。再生ボタンから出るまでの間が機械ごとに違うので、本番の機械で試す
- 途中のトラックからでは合わない。必ずトラック 1 の頭から再生する
- 1 枚に別々の動画の音を入れると、隙間が無いので続けて鳴る。動画ごとにディスクを分ける
