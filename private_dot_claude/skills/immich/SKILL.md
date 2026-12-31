---
name: immich
description: |
  持ち主の自分用 Immich（写真サーバ）を immich-api CLI で操作する。アルバムの作成・改名・写真の追加、タグ付け、
  重複の整理、ゴミ箱送り、撮影日時の修正、JPEG と RAW のスタック、Google Takeout 由来の日時・位置の修復を行う。
  MANDATORY TRIGGERS: /immich, Immich, イミッチ, 写真のアルバム整理, アルバムを作って, 写真の重複, 重複を整理, スタック, 撮影日時を直して, 日時がずれている, Takeout。
  DO NOT TRIGGER: immich-export での原本コピー（immich-export を直接使う）, Immich 以外の写真管理, Immich サーバ自体の構築・設定。
---

# Immich を immich-api で操作する

`immich-api`（`~/.local/bin/immich-api`）は Immich の REST API を呼ぶ CLI。使い方の全体はリポジトリの
`docs/immich-api-cheatsheet.md`。ここは Claude が守る手順とルールだけを書く。

## ログイン

- 事前に `IMMICH_URL`（`~/.env`）が要る。無いと CLI が書き方を出して止まる。
- 終了コード **3**（未ログイン・期限切れ）が出たら、持ち主に断ってから `immich-api login` を実行する。
  ブラウザが開き、持ち主がログインする（`--no-browser` なら認可 URL を表示するだけ）。終わるまで待つ。
- 状態は `immich-api status` で見る。
- **トークンを読まない・表示しない。** `${XDG_STATE_HOME:-~/.local/state}/immich-api/session.json` は
  `cat` も `Read` もしない。応答や出力にトークンが混ざっても貼らない。

## 素の API 呼び出し

```sh
immich-api <METHOD> <path> [JSON | -]     # 本体は引数の JSON か、- で標準入力
```

- `path` は `/albums` でも `/api/albums` でもよい。クエリはパスに書く（`/albums?shared=true`）。日本語や空白は
  CLI が `%XX` にして送る。
- `POST /search/metadata` は 1 回で全件を返さない。この版のサーバは応答の `assets.nextPage` が null でなければ、同じ本体に
  `"page": <nextPage を整数にした値>` を足して次のページを取る（`size` は 1 ページの件数）。`nextCursor` を返すサーバなら
  `"cursor": "<nextCursor>"` を足す（この版では常に null）。件数を数えるときも全ページを見る。
- 成功は整形 JSON が標準出力、失敗は `HTTP <code>: <message>` が標準エラー。終了コードは 0 成功 / 1 失敗 /
  2 使い方の誤り / 3 未ログイン。
- バイナリ応答（`/assets/{id}/original` など）は `-o <file>` が要る。

エンドポイントやフィールドが不確かなときは、推測せずサーバの版の OpenAPI を引く。

```sh
immich-api GET /server/version        # {"major":..,"minor":..,"patch":..}
# → https://raw.githubusercontent.com/immich-app/immich/v<major>.<minor>.<patch>/open-api/immich-openapi-specs.json
```

よく使う呼び出し:

```sh
immich-api POST /albums '{"albumName":"2019 京都","assetIds":["<assetId>"]}'   # アルバム作成
immich-api PATCH /albums/<albumId> '{"albumName":"2019 京都旅行"}'              # 改名
immich-api PUT /albums/<albumId>/assets '{"ids":["<assetId>","<assetId>"]}'    # 追加
immich-api POST /tags '{"name":"京都"}'                                         # タグ作成（応答の id を使う）
immich-api PUT /tags/<tagId>/assets '{"ids":["<assetId>"]}'                    # タグ付与
immich-api DELETE /assets '{"ids":["<assetId>"]}'                              # ゴミ箱へ送る（force 無し）
immich-api POST /search/metadata '{"takenAfter":"2019-08-01T00:00:00+09:00","takenBefore":"2019-09-01T00:00:00+09:00","withExif":true,"size":100}'
immich-api POST /search/smart '{"query":"京都の寺","size":50}'                  # 意味検索
immich-api GET /albums                                                         # アルバム一覧
immich-api DELETE /duplicates/<duplicateId>                                    # 「重複ではない」として組を外す
```

資産の更新（`/assets`・`/assets/{id}`）は、サーバが v3 なら `PUT`、v4 以降なら `PATCH`。素の API 呼び出しでは
CLI が読み替えないので、版を見て選ぶ（専用サブコマンドは自動で選ぶ）。アルバムやタグへの追加は v4 でも `PUT`。

撮影日時の個別修正は素の API でなく `set-time` を使う（下）。

## 専用サブコマンド

どれも**既定は表示だけ**。`--apply` を付けたときだけ書く。`--help` で全オプションが出る。

| コマンド | 用途 |
| --- | --- |
| `stack-raw [--album ID] [--taken-after ISO] [--taken-before ISO] [--raw-ext CR2,CR3] [--primary jpeg\|raw] [--ignore-camera] [--json] [--apply]` | JPEG と RAW の組をスタックにする |
| `dupes [list] [--json]` | 重複の組を一覧する。撮影日時が 1 分以上食い違う組に印が付き、解消の対象かどうか（`--json` は `target`）と対象の組数も出る |
| `dupes resolve <duplicateId> --keep ID... [--date-from ID] [--apply]` / `dupes resolve --suggested [--apply]` | 残す以外をゴミ箱へ送る。**全資産が同じ名前（大文字小文字を区別しない）・同じ拡張子（JPEG は JPG と同じ）の組だけ**が対象。JPEG と RAW の組や連写は飛ばす。JPEG と RAW は `stack-raw` でスタックにする |
| `set-time <ISO> --ids ID... [--apply]` / `set-time --from ID --ids ID... [--apply]` | 撮影日時を指定の瞬間にする（スタックの仲間も） |
| `shift-time --by +1h30m (--ids ID... \| --album ID \| --taken-after/--taken-before ISO) [--apply]` | 撮影日時を一律にずらす（カメラの時計ずれ。全ライブラリ一括は不可） |
| `fix-offset scan \| review [--port N] [--no-open] \| apply [--limit N] [--apply]` | 撮影時刻が 9 時間先に記録された写真（Canon など。iPhone は除く）を、前後の番号から見つけて確認ページで確かめ、確認済みのものだけ 9 時間戻す |
| `takeout index [--host HOST] [--src DIR]` | NAS で Google Takeout の索引を作る・進捗を見る・回収する（何度でも叩く） |
| `takeout fix [--index FILE] [--min-diff 24h] [--no-dates] [--no-geo] [--json] [--apply]` | Takeout の `.json` で撮影日時と位置を直す |

- `set-time` の日時はオフセット必須（`2019-08-12T14:03:00+09:00`）。オフセットが無い値は受け付けない。
  渡したオフセットのまま書く（海外の写真は現地のオフセットで渡すと、現地の日付が保たれる）。`--from` は日本時間で書く。
- `--by` は `+1h30m` / `-90` / `-2h`（単位なしは分）。
- `takeout index` は ssh で NAS を操作する。ホストは `--host` か `IMMICH_TAKEOUT_HOST`、フォルダは `--src` か
  `IMMICH_TAKEOUT_SRC`（NAS 上の絶対パス。`~` は展開されない）。数時間かかるので、始めたら持ち主に伝え、
  あとで同じコマンドを叩いて進捗を見る。同じ tgz がログに出て再起動を繰り返すなら、その tgz が壊れている
  （持ち主に伝え、`--src` の外へ移してもらう）。
- `takeout fix` は索引（`takeout index` が回収した `takeout-index.jsonl`）が要る。`--json` は
  `{"plan": [...], "partners": [...]}` で、`partners` は日時を合わせるスタックの仲間。
- `stack-raw` は原名とカメラで組み、同じ名前が複数ある（カメラの連番の一周）ときは撮影時刻が 2 秒以内で
  1 対 1 の組だけを組む。組めない理由に「同じ拡張子が複数ある」「撮影日時が離れている」（1 組だけだが撮影日時が
  1 日より離れていて別の写真とみなした）などが出る。どちらも機械で選ばない方が正しいので、無理に組まない。
- 「スタックの有無を確かめられない」と出たら、その資産は Immich の応答から判断できなかった。組まない・書かない
  のが正しい動きなので、無理に通さず持ち主に伝える。

## 守るルール

1. **一括の変更は、先に表示だけで件数と例を見せ、持ち主の了承を得てから `--apply`。** 素の API で複数の
   資産を変えるときも、対象の件数と中身を先に見せる。
2. **削除はゴミ箱送り**（`DELETE /assets` に `force` を付けない）。`--force` は、持ち主が**完全削除を
   はっきり言った**ときだけ付ける。ゴミ箱が無効なサーバでは、削除系は `--force` 無しで止まる。
3. **既存のスタックを壊さない・吸収しない。** `DELETE /stacks` は `--force` が要る呼び出しで、頼まれない限り
   使わない。`POST /stacks` は既に入っている資産を吸収するので、`stack-raw` を使う。
4. **日時はオフセット付きで書く。** オフセットの無い値は比べも直しもしない。Immich は日時を UTC で返すので、
   比べるときは瞬間どうしで比べる。表示は日本時間。
5. 実行した操作と結果（件数・失敗）を持ち主に報告する。失敗があれば `--apply` をやり直す前に理由を伝える。
6. **`shift-time --apply` が途中で失敗したら、同じコマンドを叩き直さない。** ずらしは足し算なので、書けた資産が
   二重にずれる。CLI が保存した `shift-time-failed-<時刻>.txt`（パスは標準エラーに出る）の「書けなかった」
   「送っていない」の id だけを `--ids` に渡す。「未確認」の資産は撮影日時を見て、ずれていないものだけ足す。
   このファイルは id の一覧で秘密ではないので読んでよい。
7. **`takeout fix --apply` は、チートシートの「実機で確かめること」にある `photoTakenTime` が真の UTC かの
   確認が済み、その結果がチートシートに書かれるまで実行しない。** 未確認なら表示だけ（`--apply` なし）に留め、
   確認が先だと持ち主に伝える。
8. `dupes resolve --apply` で「未確認」の組や「解消された可能性があります」が出たら、叩き直す前に
   `immich-api dupes list` で残っている組を確かめる。
9. **`fix-offset apply --apply` は、持ち主が確認ページ（`fix-offset review`）でまとまりを確認済みにしてから。**
   初回は `--limit 1` で 1 件だけ書き、持ち主に Web で位置と情報欄を見てもらってから残りを書く。
   値を書くので、途中で失敗したら同じコマンドを叩き直してよい（既に直った分は書かずに数える）。
   「打ち切り: n 件」（失敗が 5 件続いた）が出たら、サーバの様子を見てから叩き直す。
   確認ページの URL は実行ごとの秘密を含む（`http://127.0.0.1:8766/<秘密>/`）。CLI が出した URL をそのまま持ち主に渡す。
