# Terraform チートシート

`tenv` によるバージョン管理、provider のダウンロードキャッシュ、`tflint` による lint について。

対象ファイル: `dot_terraformrc.tmpl` / `dot_config/shell/env.sh.tmpl` /
`.chezmoiscripts/run_onchange_after_36-terraform-plugin-cache.sh.tmpl` /
`.chezmoiscripts/run_after_21-tenv-verify.sh.tmpl` / `.chezmoitemplates/tenv-link.sh` /
`bootstrap/21-shared-tenv.sh` / `bootstrap/tenv-versions.txt` /
`dot_local/bin/executable_tf-cache-prune` / `dot_config/zsh/rc.d/40-tools.zsh` /
`dot_config/aquaproj-aqua/aqua.yaml`

## provider キャッシュ

`terraform init` は既定でプロジェクトごとに provider をダウンロードし、
`.terraform/providers/` へ展開する。同じ provider を使うプロジェクトが増えるほど
ダウンロードと容量が重複するため、ユーザー共通のキャッシュを 1 か所に置く。

```
${XDG_CACHE_HOME:-$HOME/.cache}/terraform/plugin-cache
```

キャッシュに存在する provider は再ダウンロードされず、可能な場合は
プロジェクト側の `.terraform/providers/` から **symlink** が張られる（実体は 1 つだけ）。

### 設定は 2 か所

| 場所 | 設定 | 効く範囲 |
| --- | --- | --- |
| `~/.terraformrc`（`dot_terraformrc.tmpl`） | `plugin_cache_dir` | terraform 本体が読むので、zsh を経由しない実行でも効く |
| `~/.config/shell/env.sh`（`dot_config/shell/env.sh.tmpl`） | `TF_PLUGIN_CACHE_DIR` | zsh / bash を起点とする全プロセス（非インタラクティブ含む。`.zshenv` と `.bashrc` がここを source する） |

両方に同じパスを書いている。**環境変数のほうが CLI 設定ファイルより優先される**ため、
仮に食い違っても環境変数側の値が使われる。

### ディレクトリは事前に作る

terraform はキャッシュディレクトリを自分では作らず、存在しないと
`Invalid plugin cache directory` で `init` が失敗する。
`chezmoi apply` 時に `run_onchange_after_36-terraform-plugin-cache.sh.tmpl` が `mkdir -p` する。

### 依存ロックファイルとの関係

terraform はロックファイル（`.terraform.lock.hcl`）のチェックサムと一致する
キャッシュのみを使うので、キャッシュを有効にしてもロックファイルの整合性は保たれる。
`plugin_cache_may_break_dependency_lock_file` は公式が「例外的な状況専用・将来のバージョンでは
無視される」としているため設定していない。

## tf-cache-prune

terraform はキャッシュに置いた provider を**自分では削除しない**ので、古いバージョンが
溜まり続ける。掃除は `tf-cache-prune`（`dot_local/bin/executable_tf-cache-prune`）で行う。

```sh
tf-cache-prune                # ドライラン: provider ごとのサイズ・バージョン一覧と削除候補
tf-cache-prune -y             # 各 provider の最新 1 バージョンだけ残して削除
tf-cache-prune --keep 2 -y    # 最新 2 バージョンを残す
tf-cache-prune --unshared -y  # 共有 mirror に無い版をすべて削除
tf-cache-prune --all -y       # キャッシュを丸ごと空にする
```

| オプション | 意味 |
| --- | --- |
| `--keep N` | provider ごとに残す最新バージョン数（既定: 1）。共有 mirror の版は数えない |
| `--unshared` | 共有 mirror（`/opt/terraform/providers`）に無い版をすべて削除する（`--keep 0` と同じ） |
| `--all` | キャッシュを丸ごと空にする |
| `-y` / `--yes` | 実際に削除する。**付けない限りドライラン** |
| `-h` / `--help` | ヘルプ |

共有 mirror（`/opt/terraform/providers`）は work 用 dotfiles の共有サーバにだけある。このリポジトリは
mirror を作らないので、mirror への symlink の版を数えない・消さない処理は何もせず、`--unshared` は
`--keep 0` と同じになる（スクリプトは work と同じものを共有している）。

出力例:

```
terraform provider cache: /Users/you/.cache/terraform/plugin-cache (合計 1.2G)

registry.terraform.io/hashicorp/aws
  delete  5.9.0                  300M
  delete  5.20.0                 310M
  keep    5.31.0                 320M

削除対象: 2 バージョン / 約 610M
ドライランです。実際に削除するには -y を付けてください。
```

ポイント:

- キャッシュの構造は `<host>/<namespace>/<name>/<version>/<os_arch>/` で、
  `<version>` の階層を単位に削除する。
- 新旧の比較は `sort -V`（辞書順ではないので `5.9.0 < 5.20.0 < 5.31.0` が正しく並ぶ）。
- 削除で空になった `<name>` / `<namespace>` / `<host>` の階層も畳む。
- **削除するとリンク切れが起きる。** キャッシュは symlink の実体側なので、消した provider を
  使っていたプロジェクトは `.terraform/providers/` が壊れる。そのプロジェクトで
  `terraform init` をやり直せば復旧する。

## バージョン管理（tenv）

| 変数 / コマンド | 役割 |
| --- | --- |
| `tenv` | Terraform / OpenTofu のバージョン管理（aqua 管理パッケージ） |
| `TENV_AUTO_INSTALL=true` | 必要なバージョンを自動インストール（`40-tools.zsh`） |
| `TENV_VALIDATION=sha` | ダウンロードを SHA で検証（`40-tools.zsh`） |

### 共有 tenv ストア

terraform の実体は aqua ではなく tenv が取得する（aqua が配るのは tenv 本体だけ）。共有しないと各ユーザが初回に
`releases.hashicorp.com` から個別に取得して待たされる。terraform は Tab 補完でも起動されるので、補完のたびに待つこともある。
そこで、よく使う版は root が共有に置く（[shared-store-cheatsheet.md](shared-store-cheatsheet.md#terraform-の版bootstrap21-shared-tenvsh)）。

- 版の一覧は `bootstrap/tenv-versions.txt`（1 行 1 版）。ここに無い版をプロジェクトが要求したときは、従来どおり tenv が
  ユーザ単位で取得する（`~/.tenv`）。プロジェクトの `required_version` を増やしたら、この一覧に足す。
- ユーザ側は `run_after_21-tenv-verify.sh.tmpl`（毎回実行）。共有側が揃っている（`/opt/dotfiles-shared/keys/21` と `/opt/tenv/Terraform` が在る）間、
  `~/.tenv/Terraform/<版>/terraform` を共有の実体への symlink にする。版のディレクトリはユーザ所有のままなので、tenv が書く
  `last-use.txt` はホーム側に落ち、読み取り専用の共有側への書込警告は出ない。
- ホームに同じ版の実ファイルがあれば、動いていない限り symlink に替える（動いていれば次の apply）。共有に無い版と
  provider のキャッシュ（`~/.cache/terraform/plugin-cache`）は触らない。共有から消えた版の symlink は外す。
- 共有側が揃っていない間は何もしない（従来どおり。ホームのものは消さない）。

## lint（tflint）

`terraform validate` は構文と型しか見ない。使っていない変数・非推奨の書き方・命名規約
といった「動くが直したい」ものは `tflint`（aqua 管理パッケージ）で拾う。

| コマンド | 役割 |
| --- | --- |
| `tflint` | カレントディレクトリを検査 |
| `tflint --chdir=DIR` | 別ディレクトリを検査 |
| `tflint --recursive` | サブディレクトリまで再帰的に検査 |
| `tflint --init` | `.tflint.hcl` で宣言した plugin を導入（`~/.tflint.d/plugins`） |
| `tflint --fix` | 自動修正できる issue を直す |
| `tflint -f compact` | 1 issue 1 行で出力（他に `json` / `checkstyle` / `junit` / `sarif`） |
| `tflint --langserver` | language server として起動 |

ポイント:

- **同梱されているのは terraform ruleset だけ。** aws / google / azurerm など provider 固有の
  ルール（存在しないインスタンスタイプの検出など）は plugin で、プロジェクトの `.tflint.hcl` に
  宣言して `tflint --init` で入れる。plugin の実体はユーザのホーム配下（`~/.tflint.d/plugins`）に
  入るので、このリポジトリでは配らない。
- issue が残ると終了コードが非ゼロになる。重大なものだけで落としたいときは
  `--minimum-failure-severity=error`、落としたくないときは `--force`。
- バージョンは `dot_config/aquaproj-aqua/aqua.yaml` でピンしている。

## エイリアス・補完

| 項目 | 内容 |
| --- | --- |
| `tf` | `terraform` のエイリアス（`~/.config/shell/aliases.sh`、terraform がある場合のみ） |
| 補完 | terraform は bash 動的補完（`complete -o nospace -C terraform terraform`）。tenv は fpath へ事前生成 |

## トラブルシュート

| 症状 | 対処 |
| --- | --- |
| `terraform` が返ってこない（`terraform version` でも／Tab を押すと固まる） | `TENV_AUTO_INSTALL=true` なので、未導入バージョンを tenv が黙ってダウンロード中。**terraform は Tab 補完でも起動される**（`40-tools.zsh` の `complete -o nospace -C terraform`）ので補完のたびに待たされる。`tenv tf list` で手元の版を確認し、`tenv tf install <ver>` で先に入れておく |
| `Invalid plugin cache directory` | キャッシュディレクトリが無い。`chezmoi apply` するか `mkdir -p "$TF_PLUGIN_CACHE_DIR"` |
| `.terraform/providers` のリンク切れ | `tf-cache-prune` で消した後に起きる。該当プロジェクトで `terraform init` |
| キャッシュが効いていない | `echo $TF_PLUGIN_CACHE_DIR` を確認。空なら `env.sh` が読まれていない（新しいシェルを開く） |
| キャッシュを一時的に無効化したい | `TF_PLUGIN_CACHE_DIR= terraform init`（その実行だけ空にする） |

## 関連

- [uv-cheatsheet.md](uv-cheatsheet.md) — 同じ流儀の `uv-cache-prune`（uv のキャッシュ掃除）
