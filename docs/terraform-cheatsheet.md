# Terraform チートシート

`tenv` によるバージョン管理、provider の取得元とキャッシュ、`tflint` による lint について。

対象ファイル: `dot_terraformrc.tmpl` / `dot_config/shell/env.sh.tmpl` /
`.chezmoiscripts/run_onchange_after_36-terraform-plugin-cache.sh.tmpl` /
`.chezmoiscripts/run_after_21-tenv-verify.sh.tmpl` / `.chezmoitemplates/tenv-link.sh` /
`bootstrap/21-shared-tenv.sh` / `bootstrap/tenv-versions.txt` /
`dot_local/bin/executable_tf-cache-prune` / `dot_config/zsh/rc.d/40-tools.zsh` /
`dot_config/aquaproj-aqua/aqua.yaml`

## provider の取得元

`terraform init` は provider を **registry から取らない**。`~/.terraformrc`（`dot_terraformrc.tmpl`）の
`provider_installation` は `direct` を持たず、手元の provider キャッシュだけを filesystem mirror として読む。

```hcl
provider_installation {
  filesystem_mirror {
    path    = "~/.cache/terraform/plugin-cache"   # 実際は ${XDG_CACHE_HOME:-$HOME/.cache} を展開した絶対パス
    include = ["registry.terraform.io/*/*"]
  }
}
```

HashiCorp の CI が侵害され、ビルド・署名・配布に使う認証情報が漏れた可能性がある
（[HCSEC-2026-64](https://discuss.hashicorp.com/t/hcsec-2026-64-security-update-regarding-hashicorp-ci-systems/78844)、
2026-12-05 検知）。registry の provider は正規の署名が付いていても安全とは言えないので、
新しい provider・バージョンを手元へ入れる経路を塞いでいる。terraform 本体も同じ理由で取得しない
（下の「バージョン管理（tenv）」）。

- **キャッシュに無い provider・バージョンは `init` が失敗する**（`was not found in any of the search locations`）。
  registry から取り直す手段は用意していない。必要になったら、この方針を見直してから入れる
- 入れた provider は `.terraform.lock.hcl` のチェックサムと照合され、合わなければ `init` が失敗する
- `init` はキャッシュへ書き込まない。プロジェクトの `.terraform/providers/` からキャッシュの
  実体へ symlink が張られる（表示は `Installed hashicorp/aws v6.74.0 (unauthenticated)`）
- `terraform providers lock` と `tfupdate lock` はこの設定に関係なく registry から取るので、使わない
- `tf-cache-prune` で消したバージョンは取り直せない。消す前に、使っているプロジェクトが無いか確かめる

### キャッシュを plugin_cache_dir にしない

キャッシュを filesystem mirror として読むため、`plugin_cache_dir` と `TF_PLUGIN_CACHE_DIR` は
設定しない。同じディレクトリを両方に指定すると、`init` が
`cannot install existing provider directory ... to itself` で失敗する。`env.sh`（`dot_config/shell/env.sh.tmpl`）は
親プロセスから引き継いだ `TF_PLUGIN_CACHE_DIR` も `unset` する。シェルを開き直していない端末で同じエラーが出たら
`unset TF_PLUGIN_CACHE_DIR` する。

キャッシュの中身は、この設定にする前の `init` が registry から取ったものである。

```
${XDG_CACHE_HOME:-$HOME/.cache}/terraform/plugin-cache
```

ディレクトリが無いと `init` が失敗するので、`chezmoi apply` 時に
`run_onchange_after_36-terraform-plugin-cache.sh.tmpl` が `mkdir -p` する。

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
  使っていたプロジェクトは `.terraform/providers/` が壊れる。registry から取らない設定なので
  （「provider の取得元」）、`terraform init` をやり直しても消した版は戻らない。

## バージョン管理（tenv）

| 変数 / コマンド | 役割 |
| --- | --- |
| `tenv` | Terraform / OpenTofu のバージョン管理（aqua 管理パッケージ） |
| `TENV_AUTO_INSTALL=false` | 無いバージョンを自動で取得しない（`40-tools.zsh`。「provider の取得元」と同じ理由） |
| `TENV_VALIDATION=sha` | ダウンロードを SHA で検証（`40-tools.zsh`） |

### 共有 tenv ストア

terraform の実体は aqua ではなく tenv が取得する（aqua が配るのは tenv 本体だけ）。共有しないと各ユーザが初回に
`releases.hashicorp.com` から個別に取得して待たされる。terraform は Tab 補完でも起動されるので、補完のたびに待つこともある。
そこで、よく使う版は root が共有に置く（[shared-store-cheatsheet.md](shared-store-cheatsheet.md#terraform-の版bootstrap21-shared-tenvsh)）。

- 版の一覧は `bootstrap/tenv-versions.txt`（1 行 1 版）。**共有ストアにも `~/.tenv` にも無い版は使えない。**
  `TENV_AUTO_INSTALL=false` なので tenv は取得せずにエラーで止まる。terraform 本体も HashiCorp の配布物なので、
  「provider の取得元」と同じ理由で新しい版を入れない。
- **共有ストアの terraform は、`bootstrap/tenv-versions.txt` の SHA256 と照合したものだけ。**
  `bootstrap/21-shared-tenv.sh` は tenv を使わずに zip を `releases.hashicorp.com` から取り、その値と照合してから
  展開する。値は版ごと・プラットフォームごと（darwin_arm64 / darwin_amd64 / linux_amd64 / linux_arm64）に書く。
  導入済みの版は取得しない。取るのは一覧に新しく足した版と、まだ共有ストアが無いマシンだけなので、
  この方針のあいだは一覧に版を足さない。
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
| tenv が版が無いと言って止まる | `TENV_AUTO_INSTALL=false` なので取得しない（「provider の取得元」）。`tenv tf list` で手元の版を確認し、プロジェクトの `required_version` を手元の版に合わせる |
| `Failed to query available provider packages ... plugin-cache` | キャッシュのディレクトリが無い。`chezmoi apply` するか `mkdir -p ~/.cache/terraform/plugin-cache` |
| `was not found in any of the search locations` | キャッシュに無い provider・バージョン。registry からは取らない（「provider の取得元」） |
| `cannot install existing provider directory ... to itself` | `TF_PLUGIN_CACHE_DIR` が残っている。`unset TF_PLUGIN_CACHE_DIR` するか、新しいシェルを開く |
| `.terraform/providers` のリンク切れ | `tf-cache-prune` で消した後に起きる。消した版は取り直せないので、キャッシュにある版へ `.terraform.lock.hcl` を合わせて `terraform init` |

## 関連

- [uv-cheatsheet.md](uv-cheatsheet.md) — 同じ流儀の `uv-cache-prune`（uv のキャッシュ掃除）
