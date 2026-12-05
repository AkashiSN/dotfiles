# immich-export チートシート

Immich の写真・動画（アルバム単位・ユーザ単位・全部）を、Immich のホスト（TrueNAS など）に挿した
外付けディスクの `immich/` フォルダへ**原本のまま**コピーする。API は使わず、ホスト上で DB からパスを引いて、
ストレージのファイルを rsync で直接コピーする。

スクリプト: `dot_local/bin/executable_immich-export`（`~/.local/bin/immich-export`）

## 使い方

```sh
# 手元（ssh でホストへ入れる端末）から実行する
immich-export --disk-label SANDISK <アルバムID>        # アルバム（複数並べてよい）
immich-export --disk-label SANDISK --user alice        # ユーザの全部（--user は何度でも）
immich-export --disk-label SANDISK --all               # 全ユーザの全部
immich-export --disk-label SANDISK --user alice <アルバムID> # 組み合わせると、どれかに入るものすべて

# 何をコピーするかだけ見る（ディスクは読み取り専用でマウントする）
immich-export --disk-label SANDISK --dry-run --all

# 今回の対象に無いものをディスクからも消す
immich-export --disk-label SANDISK --prune <アルバムID1> <アルバムID2>

# 最後の照合を中身（cmp）でも行う（全ファイルを読むので遅い）
immich-export --disk-label SANDISK --checksum <アルバムID>
```

- コピー・削除・片付けの前に、件数・容量・空き容量（コピー後の残り）を表示して `[y/N]` で確かめる。
  ディスクを変えるものが 1 つも無ければ確かめない。空き容量が足りないときは、確かめる前に
  何も書かずに止まる。`--yes` で確認を省ける。
- アルバムID は Immich の Web でアルバムを開いたときの URL の末尾（UUID）。
- `--user` には保存用ラベル（storage label。ディスク上のフォルダ名になるもの）・名前・
  メールアドレスのどれを書いてもよい。見つからないアルバム・ユーザや、複数のユーザに一致する
  指定があれば何もせず止まる。
- 2 回目以降は、ディスクに無いもの・サイズが違うものだけをコピーする（追加分の反映）。
- 途中で失敗しても、ディスクは必ずアンマウントされる。最後に「アンマウントしました」と出たら
  取り外してよい。

| オプション / 環境変数 | 意味 | 既定 |
| --- | --- | --- |
| `--host` / `IMMICH_EXPORT_HOST` | Immich が動いているホスト（ssh 先） | `truenas` |
| `--disk-label` / `IMMICH_EXPORT_DISK_LABEL` | コピー先ディスクのボリュームラベル（Mac で見えるディスクの名前。`mkfs.exfat -L` で付けたもの）。Immich の storage label とは別物 | なし（必須） |
| `--dir` / `IMMICH_EXPORT_DIR` | コピー先のフォルダ（ディスクのルートからの相対パス） | `immich` |
| `--dry-run` | 件数と容量を表示するだけ | |
| `-y` / `--yes` | コピー・削除の前の確認を省く | 確認する |
| `<アルバムID>...` | そのアルバムの写真・動画 | |
| `--user <ユーザ>` | そのユーザの写真・動画すべて（何度でも指定できる） | |
| `--all` | 全ユーザの写真・動画すべて | |
| `--prune` | 今回の対象に無いファイルを `--dir` のフォルダから消す | 消さない |
| `--checksum` | 照合をサイズに加えて中身でも行う | サイズのみ |
| `IMMICH_SERVER_CONTAINER` | サーバのコンテナ名 | イメージ名 `immich-app/immich-server` で検出 |
| `IMMICH_DB_CONTAINER` | postgres のコンテナ名 | イメージ名 `immich-app/postgres` で検出 |

## 何をコピーするか

- 指定したアルバム・ユーザ・全部のどれかに入る写真・動画。同じものが複数に入っていても 1 つ。
- Immich のゴミ箱に入っているものは除く。アーカイブしたものは含む。
- `--user` / `--all` では、ロックフォルダ（暗証番号で隠すフォルダ）の中と、削除済みユーザの
  ものは除く。アルバムにはロックフォルダの写真を入れられない。
- 外部ライブラリなど、Immich のストレージの外にある原本はコピーしない（件数を表示する）。
- DB にあって原本が見つからないものは、残りをコピーしたうえで最後にエラーで知らせる。
- iPhone の Live Photo の動き部分（`.mov`）。写真と同じフォルダに置かれる。
  複数の写真が同じ動画を共有していることがあり、その場合は 1 本になる。
- Android のモーションフォトから Immich が取り出した動画（`encoded-video/` 下）はコピーしない。
  元の写真ファイルに埋め込まれたまま残っている。

ディスク上の構成:

```
/（ディスクのルート）
├── .metadata_never_index
├── immich/                 ← --dir。このスクリプトが触るのは基本この中だけ
│   └── <ユーザ>/<年>/<日付>/<ファイル>   ← Immich の library/ 以下と同じ
└── （別の用途のファイルは immich/ の外に自由に置いてよい）
```

別のフォルダに同じファイル名があっても上書きされない。storage template を使っていない
アセット（`upload/` 下）は、ストレージの最上位からの構成（`immich/upload/...`）のまま置く。
`--prune` で消すのも、`._*` / `.DS_Store` を消すのも `immich/` の中だけ。`immich/` の外で触るのは
ルートの `.Spotlight-V100` / `.fseventsd`（消す）と `.metadata_never_index`（置く）の 3 つだけ。

次のときは、何も書かずに止まる（1 行 1 ファイルで扱うため、取り違えて `immich/` の外を消さないように）。

- 対象の原本のパスに改行・タブがある、または `.` / `..` の要素を含む
- 別々の原本がディスク上の同じパスになる（`library/` 下とそれ以外が重なる）
- `immich/` までの途中や `immich/` の中にシンボリックリンクがある、または中に改行・タブを含む名前がある

`--prune` は「今回の実行で指定した対象」に無いものを消す。アルバム A と B をコピーしたあとで
A だけを指定して `--prune` を付けると B の分が消えるので、残したいものは同じ実行でまとめて指定する。

## 空き容量の見積もり

コピーの途中で容量が尽きないよう、始める前に必要な容量を見積もる。

```
  コピー        : 70257 件（新規 70257 / サイズ違い 0）702.4 GB
  対象に無いファイル: 0 件（残す。消すなら --prune）
  Mac のファイル: 0 件（消す）
  空き容量      : 964.1 GB → コピー後 261.7 GB

コピーしますか？ [y/N]:
```

- ファイルはクラスタ単位で場所を取るので、1 ファイルずつクラスタサイズ（`stat -f` の値。
  1.8TB の exFAT なら 128KiB）の倍数に切り上げて足す。小さい写真が多いと、実サイズの合計より
  数 GB 大きくなる。
- サイズ違いのファイルは、rsync が一時ファイルに書いてから置き換えるので、新しいサイズの分を丸ごと見込む。
- ディレクトリなどの分として、コピー後に 1 GiB 以上残ることを条件にする。
- `--prune` のときは削除をコピーより先に行い、削除で空く分も空きに足す。

## Mac で使うディスクの片付け

毎回、Mac が作るファイルを消す。`immich/` の中の `._*` / `.DS_Store` と、ルートの `.Spotlight-V100`
（Spotlight の索引）/ `.fseventsd`（変更履歴）が対象で、どれも Mac が作り直せる。ルートの `.Trashes`
などには別の用途で消したファイルが残っていることがあるので触らない。ルートに `.metadata_never_index` を置く。最近の macOS はこれを無視して索引を作ることが
あるので、そのときは Mac で次を実行する。

```sh
sudo mdutil -i off /Volumes/SANDISK
```

## ディスクを初期化する（初回だけ）

Mac と Windows の両方で読めるよう exFAT にする（Linux から APFS には書き込めない）。
TrueNAS には `mkfs.exfat` が無いので、コンテナの中でフォーマットする。ホスト上で root で実行する。

```sh
# デバイスは抜き差しで sdX が変わるので by-id で指定する
ls -l /dev/disk/by-id/ | grep usb
D=/dev/disk/by-id/usb-...-0:0

wipefs -a "$D"-part* "$D"
sgdisk -Z "$D"
sgdisk -n 1:0:0 -t 1:0700 -c 1:SANDISK "$D"
partprobe "$D"
docker run --rm --privileged -v /dev:/dev alpine:3 \
  sh -c "apk add -q exfatprogs && mkfs.exfat -L SANDISK ${D}-part1"
```

exFAT は所有者・パーミッションを持てないので、コピーするのは中身と更新日時だけ。

## 仕組み

1. 手元でスクリプト自身をホストの一時ファイルへ ssh で送り、`ssh -t <host> sudo bash <一時ファイル>`
   で動かす（sudo のパスワードを聞かれても答えられる）。一時ファイルは終わったら消す。
2. ホスト上で、サーバコンテナの `IMMICH_MEDIA_LOCATION`（既定 `/data`）にマウントされている
   ホストのディレクトリを原本の読み出し元にし、postgres コンテナで `album_asset` / `asset` / `user` を引く。
   アルバムID・ユーザは psql の変数（改行区切り）で渡し、SQL の文には埋め込まない。
3. ボリュームラベルでディスクを探し（`blkid -L`）、`/mnt/immich-export.XXXXXX` にマウントする。
   既にどこかにマウントされていれば止める。以降のコピー・照合・削除は `--dir` のフォルダの中で行う。
4. 原本とディスクのサイズはまとめて取り（`stat` / `find -printf`）、awk で突き合わせる。
   空き容量を見積もって確認をとり、`--prune` なら先に消してから、無いもの・サイズ違いを
   `rsync -rt --files-from` でコピーする。そのあと片付け・照合・アンマウントする。

## 経緯

- sudo に base64 にしたスクリプトを引数で渡す方式は、TrueNAS の sudo が
  `argv[2] mismatch` で拒否したため使っていない。
- 最初はアルバム 1 つだけを扱う `immich-album-export` として作り、ディスクのルートに
  ユーザのフォルダを直接置いていた。ディスクを別の用途にも使えるよう `immich/` の下へ移し、
  `--user` / `--all` / 複数アルバムに対応したときに `immich-export` へ改名した。
- codex のレビューを受けて、ルートの片付けを `.Spotlight-V100` / `.fseventsd` に絞り（`.Trashes` なども
  消していた）、片付けだけのときも確認をとるようにした。あわせて、改行・タブ・`..` を含むパス、
  シンボリックリンク、置き場所の重複、複数のユーザに一致する指定で止まるようにした。
- ファイルごとに `stat` を呼ぶ照合は、`--all`（約 8 万件）では遅いため、まとめて取って
  awk で突き合わせる形にしている。
