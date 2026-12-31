# immich-api チートシート

自分の Immich サーバの API を、ブラウザ OAuth の**期限付きトークン**で操作する CLI。Claude（Claude Code）に
アルバム整理・重複の整理・撮影日時の修正・スタック作成・Google Takeout 由来の日時と位置の修復を頼める
ようにするために作った。Python 3 の標準ライブラリだけで動く。

- 起動: `dot_local/bin/executable_immich-api`（`~/.local/bin/immich-api`）
- 本体: `dot_local/libexec/immich-api/`（`~/.local/libexec/immich-api/`）。試験は `tests/immich-api/`
- Claude 向けの手順: `private_dot_claude/skills/immich/SKILL.md`（`~/.claude/skills/immich/`）
- 原本のコピー（API を使わない）は別物: [immich-export](immich-export-cheatsheet.md)

## 設定と初回の準備

| 環境変数 | 意味 | 既定 |
| --- | --- | --- |
| `IMMICH_URL` | サーバの URL（末尾の `/` と `/api` は落として正規化する） | なし（必須。無ければ書き方を出して止まる） |
| `IMMICH_API_PORT` | ログインの戻りを待つポート | `8765` |
| `IMMICH_TAKEOUT_HOST` | `takeout index` の ssh 先 | `truenas` |
| `IMMICH_TAKEOUT_SRC` | NAS 上の `takeout-*.tgz` のあるフォルダ | なし（`--src` で渡す） |

`~/.env`（`create_dot_env.tmpl`）に書く。例:

```sh
export IMMICH_URL=https://photos.example.com
export IMMICH_TAKEOUT_SRC=/path/to/google-photos
```

**初回だけ**: Cloudflare Zero Trust の Immich 用 SaaS（OIDC）アプリの Redirect URLs に
`http://127.0.0.1:8765/callback` を足す（`IMMICH_API_PORT` を変えたらそのポートの URL を足す）。

状態は `${XDG_STATE_HOME:-~/.local/state}/immich-api/`（ディレクトリ `0700`、ファイル `0600`）。

| ファイル | 中身 |
| --- | --- |
| `session.json` | `url` / 子のトークン / 子の `sessionId` / 親の `parentSessionId` / `expiresAt` / ユーザ名・メール（表示用）。**親のトークンは保存しない** |
| `takeout-index.jsonl` | `takeout index` が作る Takeout の索引 |
| `fix-offset.json` | `fix-offset scan` の判定結果と、持ち主の判断（外した・確認済み・書き済み）。再 scan しても、今回も有効な判断は引き継ぐ |
| `set-time-failed-<時刻>.txt` / `shift-time-failed-<時刻>.txt` / `dupes-date-from-failed-<時刻>.txt` | `--apply` で書けなかった資産の id（下の「書き込みの途中で失敗したとき」） |

`session.json` の `url` が今の `IMMICH_URL` と違えば、そのトークンは使わない（別のサーバへ送らない）。

## 使い方

```sh
# ログイン（ブラウザが開く。期限は既定 12 時間）
immich-api login
immich-api login --duration 7d       # 30m / 12h / 7d / 秒数
immich-api login --no-browser        # 認可 URL を表示するだけ
immich-api status                    # ログイン中か・期限・残り時間（GET /users/me で実際に通るかも見る）
immich-api logout                    # サーバに親セッションが無い（404）ときも、保存した情報を消して伝える

# 素の API（Immich の全機能に手が届く）
immich-api GET /albums
immich-api POST /albums '{"albumName":"2019 京都","assetIds":["<assetId>"]}'
immich-api PATCH /albums/<albumId> '{"albumName":"2019 京都旅行"}'
immich-api PUT /albums/<albumId>/assets '{"ids":["<assetId>"]}'
immich-api POST /tags '{"name":"京都"}'
immich-api PUT /tags/<tagId>/assets '{"ids":["<assetId>"]}'
immich-api DELETE /assets '{"ids":["<assetId>"]}'               # ゴミ箱へ送る
immich-api POST /search/metadata '{"takenAfter":"2019-08-01T00:00:00+09:00","withExif":true,"size":100}'
immich-api POST /search/smart '{"query":"京都の寺","size":50}'
echo '{"ids":["<assetId>"]}' | immich-api PUT /albums/<albumId>/assets -     # 本体を標準入力から
immich-api GET /assets/<assetId>/original -o photo.jpg          # バイナリは -o
immich-api GET "/albums?q=京都"                                  # 日本語・空白は %XX にして送る（既にある %XX はそのまま）

# JPEG と RAW をスタックにする
immich-api stack-raw --album <albumId>                          # 組める数・組めない理由を表示するだけ
immich-api stack-raw --album <albumId> --apply

# 重複
immich-api dupes                                                # 一覧（= dupes list）
immich-api dupes resolve <duplicateId> --keep <assetId>         # 残す以外をゴミ箱へ（表示だけ）
immich-api dupes resolve <duplicateId> --keep <assetId> --date-from <assetId> --apply
immich-api dupes resolve --suggested --apply                    # 全組をサーバの提案どおりに

# 撮影日時
immich-api set-time 2019-08-12T14:03:00+09:00 --ids <assetId> <assetId>
immich-api set-time --from <assetId> --ids <assetId> --apply    # その資産の撮影日時を写す
immich-api shift-time --by +1h30m --album <albumId> --apply     # カメラの時計ずれ

# 撮影時刻が 9 時間先の写真（Canon など。iPhone は除く）を直す（前後の番号の写真から見つける）
immich-api fix-offset scan                                      # 全画像を判定して、候補を fix-offset.json に保存（書かない）
immich-api fix-offset review                                    # 確認ページで候補を見て、外す・確認済みにする（127.0.0.1:8766 の秘密の URL）
immich-api fix-offset apply [--limit N] [--apply]               # 確認済みの候補を書く。表示だけが既定、--apply で書く

# Google Takeout の .json で日時と位置を直す
immich-api takeout index                                        # NAS で索引づくり（数時間）。叩き直すと進捗、終わると回収
immich-api takeout fix                                          # 件数と例を表示するだけ
immich-api takeout fix --apply
```

- 一括で変えるサブコマンド（`stack-raw` / `dupes resolve` / `set-time` / `shift-time` / `takeout fix`）は
  **既定が表示だけ**。`--apply` で書く。
- `set-time` / `shift-time` / `takeout fix` の日時は、**スタックの仲間も一緒に**直す（JPEG だけ動いて
  RAW が元のまま残るのを防ぐ）。
- Immich の API を調べるには、`immich-api GET /server/version` の版の OpenAPI
  （`https://raw.githubusercontent.com/immich-app/immich/v<版>/open-api/immich-openapi-specs.json`）を引く。

### 終了コード

| コード | 意味 |
| --- | --- |
| 0 | 成功 |
| 1 | API・実行の失敗（`HTTP <code>: <message>` を標準エラーへ。`--apply` で一部が失敗したときも） |
| 2 | 使い方の誤り |
| 3 | 未ログイン・期限切れ（401）。`immich-api login` を促す。Claude がここで持ち主に頼めるよう区別している |

### オプション

素の API: `immich-api [-o FILE] [--force] <METHOD> <path> [JSON | -]`

| オプション | 意味 |
| --- | --- |
| `-o`, `--output FILE` | バイナリ応答の保存先 |
| `--force` | 取り返しのつかない呼び出しのガードを外す（下の「ガード」） |

`stack-raw`

| オプション | 意味 | 既定 |
| --- | --- | --- |
| `--album ID` | 組の起点にするアルバム（複数可） | 全部 |
| `--taken-after ISO` / `--taken-before ISO` | 起点にする撮影時刻の範囲 | 全部 |
| `--raw-ext CR2,CR3,...` | RAW の拡張子（カンマ区切り） | `CR2,CR3,NEF,ARW,DNG,RAF,ORF,RW2` |
| `--primary jpeg\|raw` | スタックの代表（先頭） | `jpeg` |
| `--ignore-camera` | make/model を鍵に使わない（持ち主の中で原名が一意のときだけ原名で組む） | 使う |
| `--json` | 全件を JSON で出す | |
| `--apply` | 実際にスタックを作る | 表示だけ |

`dupes list` は `--json` だけ。`dupes resolve`

| オプション | 意味 |
| --- | --- |
| `<duplicateId>` | 解消する組 |
| `--keep ID...` | 残す資産。それ以外をゴミ箱へ送る |
| `--suggested` | 全組をサーバの提案（`suggestedKeepAssetIds`）どおりに解消する |
| `--date-from ID` | 解消の前に、その資産の撮影日時を残す側へ写す |
| `--apply` | 実際に解消する（既定は表示だけ） |
| `--force` | ゴミ箱が無効でも実行する（完全に削除される） |

`set-time <ISO> | --from ID`: `--ids ID...`（対象）/ `--apply`。`<ISO>` はオフセット必須（`2019-08-12T14:03:00+09:00`）。
オフセットの無い日時はエラーにして、何も書かない。

- `<ISO>` で渡した日時は、**そのオフセットのまま**書く。`set-time 2019-08-12T23:00:00+02:00` は
  `2019-08-12T23:00:00.000+02:00` を書き、現地の日付（12 日）を保つ。表示は日本時間で、`+09:00` 以外の
  ときは「（… として書く）」と書く値も出す。
- `--from` は日本時間（`+09:00`）で書く。Immich が返す値は UTC へ正規化されていて、元のオフセットが
  分からないため。`dupes resolve --date-from` と `takeout fix` も同じ。

`shift-time`

| オプション | 意味 |
| --- | --- |
| `--by SHIFT` | `+1h30m` / `-90` / `-2h`（単位なしは分）。必須 |
| `--ids ID...` / `--album ID` / `--taken-after ISO` / `--taken-before ISO` | 対象の範囲。どれか必須（全ライブラリ一括は受け付けない） |
| `--apply` | 実際に書く（500 件ずつ） |

### 書き込みの途中で失敗したとき

`set-time` / `shift-time` / `dupes resolve --date-from` の `--apply` は 500 件ずつ書く（`PUT /assets`、サーバが v4 以降なら `PATCH /assets`）。
一部の組が失敗しても残りは送り、最後に「書きました: N 件（失敗 M 件）」を出す。失敗があれば、
書けなかった資産の id を状態ディレクトリの `<コマンド>-failed-<時刻>.txt`（`0600`）に保存してパスを出す
（保存できなければ id を標準エラーへ並べる）。ファイルは `#` で始まる行が見出しで、その下に id が 1 行ずつ並ぶ。

| 見出し | 意味 |
| --- | --- |
| `# 書けなかった: HTTP …` | サーバが断った。書かれていない |
| `# 未確認（サーバでは書かれた可能性がある）: …` | 応答が無かった（時間切れ・切断）。書かれたかどうか分からない |
| `# 送っていない（401 で止めた）` | 途中で 401 を受けたので送っていない（終了コード 3） |

**`shift-time` は同じ範囲で叩き直さない**。`dateTimeRelative` は足し算なので、書けた資産へもう一度送ると
二重にずれる。ファイルの「書けなかった」「送っていない」の id だけを `--ids` に渡す。「未確認」の資産は、
撮影日時を見て、ずれていないものだけを足す。`set-time` は同じ値を書くだけなので叩き直してよい。

`fix-offset apply --apply` も値（撮影時刻 − 9 時間）を書くので、**同じコマンドを叩き直してよい**。1 件ずつ
`GET` で今の撮影時刻を見て、scan のときの値のままなら書き、既に直っていれば書かずに「既に直っていた」へ数え、
どちらでもなければ「scan の後に変わったので飛ばした」へ数える。書けた分は 1 回の実行ごとに `fix-offset.json`
の `written` へ保存する（401 や途中の例外でも保存する）。失敗（HTTP エラー・応答なし）は 1 件ずつ標準エラーに出し、
終了コードは 401 が 3、失敗があれば 1。応答が無かった件は書かれたか分からないが、次の実行の `GET` が直った値を見て
「既に直っていた」にするので、そのまま叩き直せる。失敗（`GET` の取り直しの後も含む）が 5 件続いたらサーバが不調とみて
残りを試さず、「打ち切り: n 件。サーバの様子を見てから同じコマンドを叩き直してください」を標準エラーに出して終了コード 1
（成功が 1 件あれば連続は数え直す）。対象が 500 件を超えると 500 件ごとに標準エラーへ
「書いています: n/N」を出す。

`takeout index [--host HOST] [--src DIR]`（既定は上の環境変数）。`--src` は NAS 上の**絶対パス**で渡す
（`~` は NAS のシェルで展開されない）。

`takeout fix`

| オプション | 意味 | 既定 |
| --- | --- | --- |
| `--index FILE` | 索引ファイル | 状態ディレクトリの `takeout-index.jsonl` |
| `--min-diff 期間` | これ以上ずれた撮影日時だけ直す | `24h` |
| `--no-dates` / `--no-geo` | 撮影日時 / 位置を直さない（両方は不可） | 両方直す |
| `--json` | 計画を JSON で出す（`{"plan": [...], "partners": [...]}`） | |
| `--apply` | 実際に書く | 表示だけ |

`--json` の `plan` は資産ごとの `{id, dateTimeOriginal?, diff_s?, latitude?, longitude?}`、`partners` は
日時を合わせるスタックの仲間の `{id, dateTimeOriginal, from}`（`from` は日時を写す元の資産）。`--apply` が書くのは
この 2 つを合わせたもので、1 つの資産への書き込みは 1 回にまとめる。

## ガード（安全のしくみ）

セッショントークンは API キーと違って権限を絞れず、持ち主は管理者。なので安全は CLI の側で守る。

- 一括で変えるサブコマンドは既定が表示だけ。削除はゴミ箱送りで、完全削除は `--force`。
- **`--force` が無ければ送らずに止まる呼び出し**: `DELETE /assets` に `force`（無い・`false`・`null` 以外は
  `"true"` や `1` も完全削除の指示と見なす）、`POST /trash/empty`、`/admin/users` 配下の `DELETE`、
  `DELETE /stacks` と `DELETE /stacks/{id}`（既存スタックの解体）。パスは大文字小文字と `%XX` を戻してから比べる
  （`/Trash/Empty` や `/%74rash/empty` も止める）。
- **ゴミ箱の確認**: ゴミ箱へ送るつもりの操作（`DELETE /assets`（`force` 無し）、`POST /duplicates/resolve`、
  `dupes resolve --apply`）の前に `GET /server/features` の `trash` を見る。`false` なら完全削除になるので、
  `--force` 無しでは止める。
- **既存のスタックに触らない**。`POST /stacks` は既存のスタックを吸収するので、`stack-raw` はスタックに
  入っている資産を組の候補にしない。`dupes resolve` は、ゴミ箱へ送る側にスタックの仲間が入っている組を
  理由を出して飛ばす。
- **`stack` / `exifInfo` が無いことを「無い」と読まない**。検索や重複一覧の応答に `stack` キーが無い資産は
  `GET /assets/{id}` で引き直し、それでも分からなければ「スタックの有無を確かめられない」として扱う:
  `stack-raw` と `dupes resolve` はその組を飛ばし、`set-time` / `shift-time` / `takeout fix` は何も書かずに
  終了コード 1 で止める（スタックの一部だけ日時が動くのを防ぐ）。`exifInfo` の無い資産には `takeout fix` は
  位置を入れない。

## 日時の扱い（全コマンド共通）

- Immich は資産ごとに、撮った瞬間（`exifInfo.dateTimeOriginal` / `fileCreatedAt`）、タイムゾーン
  （`exifInfo.timeZone`）、現地の壁時計（`localDateTime`。タイムゾーンを持たず、タイムラインの日・月の
  振り分けと表示に使う）を持つ。
- Immich は日時を **UTC へ正規化して返す**。比較は必ず**瞬間どうし**で行い、文字列で比べない。
- **オフセットの無い値は比べも直しもしない**。今の撮影日時は `fileCreatedAt`（瞬間）を使い、
  `localDateTime` を瞬間として扱わない。書き込む値は必ずオフセット付き。
- 値の形から素性を推定しない（`Z` が付いていても UTC とは限らない）。
- 表示は日本時間（`+09:00`）。

## `stack-raw` の組の決め方

- 候補は `POST /search/metadata`（`type: IMAGE`、`withExif`、`withStacked`）で自分のライブラリを読む。
  ゴミ箱のものは除く。範囲（`--album` など）は「組の起点」を絞るだけで、相方は範囲の外でも探す。
- **鍵**: 持ち主・拡張子を除いた原名（大文字小文字は無視）・EXIF の make/model。**撮影時刻は鍵に
  使わない**（日時を直すと JPEG だけ書き換わって RAW が元のままになりうるため）。撮影時刻は同点を割るときだけ使う。
- **撮影時刻**は `exifInfo.dateTimeOriginal` を瞬間として読んだもの。無い・読めない・オフセットが無い値は
  「時刻なし」とし、タイムゾーンを補わない。`fileCreatedAt` は使わない。
- 鍵に JPEG と RAW が 1 つずつ: 時刻を問わず組む。ただし**両方の時刻があって 1 日（86400 秒）より離れて
  いれば**、連番が一周した別の写真とみなして組まない（理由「撮影日時が離れている」）。時差の間違いや片側だけの
  日付修正くらいの差では組む。どちらかの時刻が無ければ組む。
- 鍵に JPEG か RAW が 2 つ以上（カメラの連番は 1 万枚で一周するので、同じ名前・同じカメラの別の年の写真が
  入る）: 撮影時刻が **2 秒以内**の (JPEG, RAW) を候補にし、その JPEG にとって 2 秒以内の RAW がただ 1 つ、
  その RAW にとって 2 秒以内の JPEG もただ 1 つのときだけ組む（1 対 1。代表は `--primary`）。こうして組んだ組は
  表示に「うち撮影時刻で同点を割った: N 組」と出て、`--json` の組に `"byTime": true` が付く。
  組めなかった残り（時刻なし・相手が 2 つ以上・2 秒以内に相手が無い）は「同じ拡張子が複数ある」として出す。
  どれかを機械に選ばせない。
- 組まない（理由を出す）: 同じ拡張子が複数ある（上）、撮影日時が離れている（上）、相方が無い、
  既存スタックに入っている、カメラ情報が無い（`--ignore-camera` で原名が一意のときだけ組める）、
  スタックの有無を確かめられない（検索が `stack` を返さず、`GET /assets/{id}` でも分からなかった）。
  スタックの 2 つは時刻で決めた組にも効き、「撮影日時が離れている」より先に判定する。スタックに入っている
  資産は `POST /stacks` に決して入らない。
- 範囲を絞ったときは、時刻で決めた組も起点を含むものだけを組み、「同じ拡張子が複数ある」に出すのも起点の資産だけ。
- 表示の「組めない」の件数は理由の行の数で数える（資産の数ではない）。1 つの鍵から、時刻で決めた組の
  スタックの理由と、残りの「同じ拡張子が複数ある」の 2 行が出ることがある。

## `dupes` の見方

- `GET /duplicates` の各組を、資産ごとの原名・サイズ・解像度・撮影日時・スタックの有無・提案で残す側かどうかで
  一覧する。**組の中で撮影日時が 1 分以上食い違えば印**（同じ写真が別の日付で登録されている）。
  索引があれば Takeout 由来の資産に「Takeout」と出る。
- **解消の対象は、組の全資産が同じ語幹・同じ拡張子（大文字小文字を区別せず、JPEG は JPG と同じ）の組だけ**。
  それ以外は「名前か拡張子が違う（同じ写真の別形式や連写の可能性）」で飛ばす（`resolve <duplicateId>` も
  `--suggested` も同じ）。一覧は組ごとに対象かどうかを印で示し（`--json` は `target`）、対象と対象外の組数を出す。
  理由（2026-12-14、持ち主のライブラリの重複 4,215 組）: 約 1,500 組は JPEG とその RAW（IMG_1282.JPG と
  IMG_1282.CR2）で、サーバの提案は JPEG を残すので RAW がゴミ箱へ行ってしまう。これは `stack-raw` でスタックに
  する対象。約 1,300 組は名前が違う連写（IMG_1902.CR2 / IMG_1903.CR2、6 秒差）で別の写真。本当の対象は、
  元と同じ名前・同じ拡張子で、チェックサム・サイズ・日付だけが違う Google Takeout の再アップロード。
- `GET /duplicates` の資産には `stack` が無いことがあるので、資産ごとに引き直す。ゴミ箱へ送る側が不明・
  スタック入りの組は解消しない。
- 解消は `POST /duplicates/resolve`。アルバム・タグ・お気に入りなどのメタデータが残す側へ同期されうる
  （OpenAPI の説明: "synchronizing metadata across assets"）ので、`dupes resolve` は一行注意を出す。
- 正しい日付を持つのがゴミ箱へ送る側だけなら `--date-from` で残す側へ写してから解消する。日時を書けなかったら
  解消しない。
- 解消の結果は組の id で応答と突き合わせる。応答に結果の無い組や、一覧でない応答は「未確認」として
  終了コード 1。`POST` の後に応答が途切れたときは、解消された可能性があると出して終了コード 1。
  どちらも `immich-api dupes list` で残っている組を確かめる。

## `fix-offset review` の確認ページ

`immich-api fix-offset review [--port N] [--no-open]` は `127.0.0.1:8766`（ログインの 8765 とは別）で小さな
HTTP サーバを立て、`webbrowser.open` でページを開く（`$BROWSER` 経由で portfwd が手元のブラウザへ中継する）。
URL は `http://127.0.0.1:8766/<秘密>/` で、秘密は実行ごとに作り直す（標準エラーにも出す）。
開けなければ URL を表示する。`--no-open` は開かずに URL だけ出す。先に `fix-offset scan` が要る（保存が無ければ
案内して終了コード 1）。Ctrl-C で終了し、「確認済み: n まとまり / 書く対象: m 件」を出す。

ページの操作:

- 上部: 候補・確認済みのまとまり・外した・書いた の件数。カメラ・年（直したあとの日付の年）・「未確認だけ」で絞り込む。
- まとまりごとの段: 見出しはカメラ・番号の範囲・日付・候補数。「確認済みにする / 取り消す」は 1 クリックで保存する。
  `apply` が書くのは確認済みのまとまりの候補だけ。
- 段の中は、候補と前後の写真を番号順に並べる。各カードはサムネイル（クリックで Immich の写真を新しいタブで開く）・
  ファイル名・記録された時刻（JST）。候補は枠と色で目立たせ、直したあとの時刻と「直す / 外す」を出す。外したものは薄く、
  書いたものは「書いた」と出す。
- 変更はその場でサーバへ送って `fix-offset.json` に保存する。失敗したら段に赤字で出し、ボタンは元の状態に戻る。
- まとまりは 20 個ずつ表示し、下までスクロールすると続きを足す。サムネイルは見えたものから読む。

守り方:

- ページ・サムネイル・API はすべて実行ごとの秘密 `/<秘密>/` の下に置き、秘密が合わない・無い要求は Immich へも保存へも
  触れずに 404。127.0.0.1 は同じマシンのほかのユーザからも届き、Host や Content-Type も自由に付けられるので、
  下の Host・Origin の確かめだけでは、確認済みにされたり（それを `apply` が書く）、持ち主のトークンでサムネイルを
  読まれたりする。ページの中の URL は相対パスなので、秘密の下でそのまま動く。
- 受け付けるのは Host が `127.0.0.1:<port>` / `localhost:<port>` の要求だけ。POST は Origin がこのサーバか無しで、
  Content-Type が `application/json` のものだけ。違えば 403（DNS rebinding とほかのサイトからのフォーム送信を防ぐ）。
- サムネイルはサーバが `GET /assets/{id}/thumbnail?size=thumbnail` をトークン付きで取って返す。ブラウザへトークンを
  渡さない。返すのは scan の保存に載っている id だけで、ほかは Immich へ送らずに 404。Immich が失敗したら 502。
  `size` は `thumbnail` / `preview` / `fullsize` / `original`（v3.4.2 の OpenAPI。`original` は v4 で削除）で、一覧には
  いちばん小さい `thumbnail` を使う。
- 外せるのは候補の id、確認済みにできるのは保存にあるまとまりだけ（ほかは 400）。保存は 1 つずつ行う。

## Takeout の索引と修復

背景: 元のファイルを持っているのに Google フォトの Takeout 経由でも再アップロードしたため、同じ写真が別の
日付で 2 枚入っていることがある。Takeout の画像は撮影日時を写真ごとの `.json` に持ち、画像の EXIF からは
日時が落ちている・再圧縮されていることが多い。`.json` を読まずに上げると、Immich はファイルの日付（書き出した日）を
撮影日とみなす。

1. **`takeout index`**（一度だけ）: NAS 上で動く索引づくり。tgz を `tarfile` のストリームで頭から読み、
   **展開しない**（ディスクを使わない）。写真・動画ごとに SHA1 を取り、同じフォルダの `.json` と組にして、
   1 行 1 写真の JSON Lines にする。状態を見て次の一歩を 1 つ行うので、**同じコマンドを何度でも叩く**:
   動いていなければ NAS で `nohup` 起動 → 動いていれば進捗表示 → 全 tgz が終われば手元の
   `takeout-index.jsonl` へ回収。tgz 単位でやり直せる。約 400GB で数時間かかる。NAS に `python3`（3.11）が要る。
   - NAS 側の作業場所は `~/.cache/immich-api-takeout/`（スクリプト・`pid`・`log`・`out/` の途中結果）。
     **索引を作り直す**ときは、走っていないことを確かめてからこのフォルダを消し、`takeout index` を叩き直す。
   - **壊れた tgz があると終わらない**。読めない本はログに出して飛ばすが、完了の印が付かないので、叩き直すたびに
     また始まる。「前回のログ」に同じ本が出続けたら、その tgz を `--src` の外へ移す（または消す）。
   - `.json` の `photoTakenTime` が 0 以下のものは日時なしとして扱い、日時は直さない（位置は使う）。
2. **`takeout fix`**: 自分のライブラリを `POST /search/metadata`（`withExif`）で読み、`checksum` が索引にある資産を
   Takeout 由来とみなして直す。**名前では突き合わせない**（同じ名前が年をまたいで多数ある）。
   - 日時: 今の撮影日時（`fileCreatedAt`）と `.json` の日時の差が `--min-diff`（24 時間）以上のものだけ。
     Takeout の時刻はタイムゾーンを持たず、数時間の差は時差と区別できないため。書く値は UTC の時刻を日本時間
     （`+09:00`）にしたもの。海外で撮った写真は時差の分ずれるが、少ないので日本時間に固定した。
   - 位置: Immich に位置が無い資産にだけ `PUT /assets/{id}`（v4 以降は `PATCH`）で入れる。既にあるものは上書きしない
     （元の EXIF の GPS の方が確かで、手で直したものを壊さないため）。
   - 日時はスタックの仲間も一緒に直す。`dupes` は索引があれば Takeout 由来に印を付ける。

索引の組の規則（Takeout の名前の癖に合わせる）: そのまま `<名前>.json` / `IMG.jpg(1).json`（`IMG(1).jpg` ↔）/
46 文字で切られた名前 / `-edited`（`-編集済み`）版は元の `.json` / 一意の `title` / ちょうど 1 枚の画像を持つ
Live Photo。主張が曖昧なものは組まず、組めなかった数と例を出す。位置は `geoData`（`0.0` は「無し」とみなし、
そのときは `geoDataExif`）。同じ SHA1 が複数のフォルダ（アルバムと年）に出るので SHA1 で 1 つに重ねる。

## 実機で確かめること

2026-12-13 の時点で、下の「確認済み」以外は未確認。確かめたらここへ結果を書く。

確認済み（2026-12-15、`fix-offset` 用）:

- 撮影時刻が 9 時間先の写真は、`exifInfo.timeZone` が `UTC+9` のままで、`dateTimeOriginal` の瞬間だけが 9 時間先にある。
  IMG_1282（EOS Kiss X4、2010-06-05）の JPEG（誤）は `dateTimeOriginal` 11:43:06Z・`timeZone` UTC+9・`localDateTime` 20:43:06、
  CR2（正）は 02:43:06Z・UTC+9・`localDateTime` 11:43:06。

確認済み（2026-12-13、Immich v3.4.2）:

- `POST /search/metadata` は `page` / `nextPage` でページを送る。`nextCursor` は常に null で、`{"cursor": "2"}` は
  `HTTP 400: Invalid cursor`。CLI は `nextCursor` があればそれを、無ければ `nextPage` を `page` に整数で送る（どちらも無ければ終わり）。
- 検索の結果は `withExif: true` で各資産に `exifInfo`（`make` / `model` / `dateTimeOriginal` など）を含む。
- 検索の結果は `withStacked: true` でも `stack` キーを返さない。`GET /assets/{id}` は、スタックに入っていない資産で
  `"stack": null` を返す。そのためコマンドは資産ごとにスタックを引く（正しいが、資産が多いと遅い）。
- 全ライブラリ（71,845 枚）への `stack-raw` の予行を 12 分流すと、数千回の `GET /assets/{id}` のうち 3,722 件が一時的に失敗して
  「スタックの有無を確かめられない」で断られた（範囲を絞った実行では 0 件）。CLI は 429・5xx・接続の失敗を 1・2・4 秒待って
  最大 3 回取り直し（429 の `Retry-After` は秒で従う）、それでも取れなかった分は従来どおり不明として扱い、stderr に
  「スタックの確認に失敗: N 件（429: x, 接続: y）」と 1 行出す。出たら時間をおいてやり直すか、`--album` / `--taken-after` で範囲を絞る。
- 失敗が続くと 1 件ごとに最大 4 回 x 60 秒待つ。全ライブラリの `stack-raw` の予行は、取り直しを入れた版で 9 時間 17 分
  何も出さずに止まったように見え、強制終了した（その後のサーバは正常で、500 件の確認が 9.8 秒・取り直し 0 回）。
  そのため CLI は、取り直しの後でも失敗した資産が 5 件続いたら残りの確認を打ち切り（残りは不明のまま。失敗の内訳に
  「打ち切り: N」と出て、1 行目に打ち切ったと添える）、成功が 1 件あれば連続は数え直す。確認する資産が 500 件を超えるときは
  500 件ごとに stderr へ「スタックを確認中: 1500/8000」と出す。`Retry-After` が nan / inf のときは既定の待ち時間に従う。

未確認:


- `photoTakenTime` が真の UTC の瞬間か。重複している組の元ファイル（EXIF の瞬間・オフセット付き）と Takeout 版の
  `.json` を数組比べる。一定時間ずれていれば、壁時計を UTC として書いている可能性があり、`takeout fix` に読み替えが要る。
- `dupes resolve` で何が残す側へ同期されるか、ゴミ箱に入るか。
- `set-time` / `shift-time` 後の `exifInfo.dateTimeOriginal` / `localDateTime` とタイムライン上の位置。
- `stack-raw --apply` で Web 上に JPEG が代表で出るか。
- `takeout index` の `.json` との組の成功率と、索引の SHA1 が Immich の `checksum` と一致するか。
- `takeout fix --apply` 1 枚で、Web の表示日時が日本時間になるか、位置を入れた写真が地図と地名に出るか。

## 経緯と設計の判断

### ログインの仕組み（親子セッション）

サーバは Immich v3.4.2。パスワードログインは無効で、OAuth（IdP は Cloudflare Access の SaaS アプリ OIDC）だけ。
Immich の API は Cloudflare Access の門の外にあり、CLI から直接届く。

1. `login` が `127.0.0.1:<port>` で待ち受け、ブラウザで認可 URL を開く（待つのは 3 分。戻りの `state` が cookie の
   state と一致しなければ拒む）。Immich の OAuth は `http://127.0.0.1:8765/callback` に戻る。
2. `POST /oauth/callback` で**親**のセッショントークンを得る。
3. 親トークンで `POST /sessions {duration, deviceType, deviceOS}` を呼び、`expiresAt` 付きの**子**のセッションを作る。
4. 子のトークンと子・親のセッション id だけを保存し、親トークンはメモリから捨てる（長命の秘密をディスクに置かない）。

試作を実機で動かして分かったこと: **親をログアウトすると子も消える**。だから親はサーバ側に残し（トークンは保存しない）、
`logout` と次の `login` で、子のトークンを使って親を `DELETE /sessions/{parentSessionId}` する（子も一緒に消えて溜まらない）。
期限切れで子が使えないときは state を消すだけで、親は Immich の「ログイン中のデバイス」から消す。

モバイル用の戻り先を流用して URL を貼る案は、毎回の手間で退けた。手元で待ち受ける案は、Cloudflare の Redirect URLs に
1 つ足すだけで済む。

### Cloudflare と User-Agent

Cloudflare は既定の `Python-urllib` の User-Agent を 403（error 1010）で弾く。すべてのリクエストに
`User-Agent: immich-api/<版>` を付けている。

### 専用サブコマンドを作った理由

素の API だけだと、込み入った一括処理を毎回手書きすることになり事故のもとになる。ロジックが要る
`stack-raw` / `dupes` / `set-time` / `shift-time` / `takeout` だけ専用にし、残りは素の API に任せる。
操作ごとのツールにする MCP サーバは、常駐と登録が要るので見合わなかった（必要なら後から包める）。

### 資産の更新は版で PUT と PATCH を使い分ける

Immich v4 は `PUT /assets` と `PUT /assets/{id}` を削除し、`PATCH` に置き換えた（v3.4.2 と v4.0.1 の OpenAPI の比較で確認。
v4 の移行ガイドには載っていない）。v3.4.2 には `PATCH` が無いので、両方で使える書き方は無い。書く前に
`GET /server/version` を 1 回だけ読み、メジャー版が 4 以上なら `PATCH`、それより前なら `PUT` を送る。版が読めなければ
書かずに止める。専用サブコマンドだけの扱いで、素の API 呼び出しは渡したメソッドをそのまま送る。

実機の v4.0.1 では、`set-time --apply` で 1 件に今と同じ日時を書き、`updatedAt` 以外が変わらないことを確かめた
（2026-12-31。1 件ずつ書く `takeout fix` と `fix-offset apply` の `PATCH /assets/{id}` は、v4 の実機ではまだ試していない）。

### 日時の判断（mediaferry から）

持ち主の以前のツール mediaferry で実測して決めたことを持ち込んだ: 瞬間どうしで比べる / オフセットの無い値は
比べも直しもしない / 値の形から素性を推定しない（Canon の動画が実例で、`Z` は UTC の証拠にならない）/
`stack-raw` は撮影時刻で組まない / 既存のスタックを吸収しない。撮影時刻はのちに同点を割るときだけ使うことにした
（下の「`stack-raw` で撮影時刻を同点の割り方に使う」）。

### 欠けた値と途中の失敗を「不明」として扱う

全体レビューで、応答に `stack` / `exifInfo` のキーが無いのを「スタックに入っていない」「位置が無い」と読んでいる
箇所が `dupes` 以外に残っていると分かった。`library.fill_stacks` に寄せ、分からないものは組まない・書かない側に
倒した。同じく、`shift-time` が途中の 401 や時間切れで書けた件数を言わずに終わっていたのを、id をファイルに
残す形にした（足し算なので叩き直すと二重にずれる）。`set-time` は指定のオフセットを日本時間へ直して書いていて、
`+02:00` の夜が日本の翌日に移っていたので、指定の値はそのまま書くことにした。

### `stack-raw` で撮影時刻を同点の割り方に使う

2026-12-13 に持ち主のライブラリ（71,845 資産）で `stack-raw` を表示だけで動かすと、組めるのが 1,749 組に対し、
「同じ拡張子が複数ある」で組めない資産が 3,488 あった。原因はカメラのファイル番号が 1 万枚で一周すること
（同じ Canon EOS 70D が 2015 年と 2026 年にそれぞれ `IMG_0110.JPG` を作っている）。鍵（持ち主・原名・make/model）に
年の違う別の写真が集まり、名前とカメラだけでは分けられない。一方、1 回のシャッターの JPEG と CR2 は EXIF の
`DateTimeOriginal` が同じ。

持ち主の判断で、撮影時刻は**同点を割るときだけ**使うことにした。同じ拡張子が複数ある鍵では 2 秒以内・1 対 1 の
組だけを組み、1 組だけの鍵は従来どおり時刻を問わず組む（時刻を直すと JPEG だけ書き換わることがあるため）。
ただし 1 組だけの鍵でも、両方の時刻が 1 日より離れていれば連番の一周とみなして「撮影日時が離れている」で
組まない（数時間の差は時差の間違いでありうるので通す）。

### `fix-offset` を作った理由と判定の限界

Canon の一部の写真は、撮影時刻（`dateTimeOriginal`）の瞬間だけが 9 時間先に記録されている（`timeZone` は `UTC+9` のまま）。
`shift-time` は選んだ全部を一律にずらし、スタックの仲間も一緒に動かす。ずれた JPEG だけを直したいときは、仲間の RAW が
元のままなのでそのまま使えない。そこで、ファイル番号が近い（±5）同機種の写真の撮影時刻（中央値）と比べ、8〜10 時間先のものを
候補にして、確認ページで人が見てから書く形にした。

判定の限界:

- 近くの写真の半分以上が同じようにずれている区間は、基準がずれるので見逃す。
- ちょうど 9 時間空けて撮った写真（夜に撮って翌朝また撮るなど）は、ずれと区別できずに候補へ拾う。確認ページで外す。
- 1 回目の試算は、基準を「候補の時刻を 9 時間戻した値」にしたため、全件を拾ってしまった。基準は、近くの写真の記録された時刻そのまま
  （中央値）にしている。
- iPhone も `IMG_nnnn` の連番なので、初回の実機 scan（2026-12-16、候補 3,554 件）では 9 時間ほど空けて撮った iPhone の写真を
  57 件拾った（持ち主が見て、すべて誤検出）。iPhone は撮影時刻をタイムゾーン付きで正しく記録するので、メーカーが Apple の写真は
  判定から除く（`offset.SKIP_MAKES`）。Canon に絞るのではなく Apple を除く形にしたのは持ち主の決定。
- 機種名は、model が make で始まるとき（`Canon` / `Canon EOS 70D`）は model だけを使う（表示とまとまりの鍵）。

確認ページのまとまりは、同機種の候補を先に撮影時刻で分け（2 日より空いたら別）、その中を番号で分ける（10 より空いたら別）。
最初は番号順に並べて前の候補とだけ比べていたが、番号が一周して別の年に同じ番号がある機種（Kiss X4 の 2010 年と 2013 年など）
では年が交互に並び、1 件ずつのまとまりに砕けた。時刻で先に分けるようにして直した。

確認ページの守りは、最初は `song-sections serve`（今の `beatcut`）と同じ Host・Origin・Content-Type の確かめだけだった。これはほかのサイト
（ブラウザ）からの要求は防ぐが、同じマシンのほかのユーザは Host などを自由に付けて 127.0.0.1 へ送れるので、実行ごとの秘密の
URL の下に限るようにした。

`apply` は最初、失敗しても最後まで 1 件ずつ試していた。サーバが落ちていると全件が取り直しを待つので、`stack-raw` などの
スタックの確認と同じく、5 件続けて失敗したら打ち切るようにした。

### やらないこと

写真ファイル名の変更（リネームはアルバム名だけで、`PATCH /albums/{id}` で足りる）、`shift-time` のタイムゾーン付け替え、
Takeout の `.json` の説明の反映、API キー方式、アップロード、他ユーザの資産の操作、管理者向けの一括操作の専用コマンド。
