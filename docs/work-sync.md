# work 用 dotfiles との同期

この dotfiles には対になる **work 用 dotfiles**（`cloudsa-dotfiles`。work 用の GitHub Enterprise にある）が
ある。同じ役割のスクリプトを両方が持っていて、片方で直した改良をもう一方へ運ぶ。ここはその
運び方と、揃えると決めた規約をまとめたもの。

> このリポジトリは公開なので、**work 側の組織名・ホスト名・サーバ上のパス・ユーザ名は書かない**。
> 以下では次の 2 つを使う。実際の値は手元の `~/.ssh/config` と `ghq` のパスから補う。
>
> - `$WORK` … work 用 dotfiles の**手元の読み取り用クローン**（`ghq` 管理のパス）
> - `$RWORK` … **サーバ上の実体**のパス（`cloudsa` のホームの下）
>
> ```sh
> WORK=$(ghq list -p | grep cloudsa-dotfiles)
> RWORK=$(ssh cloudsa 'ls -d ~/Project/src/*/*/cloudsa-dotfiles')
> ```

## work 環境の識別子の置き場

サーバのインスタンス ID・ユーザ名・uid・AWS プロファイル・GitHub Enterprise のホスト名は、
**ソースに書かず** `~/.config/chezmoi/chezmoi.toml` の `[data.work]` に置く（`chezmoi init` が
`promptStringOnce` で聞いて生成する。一度答えれば再実行しても聞かれない）。

| キー | 使うところ |
| --- | --- |
| `user` / `instance` / `uid` | `private_dot_ssh/private_config.tmpl` の `cloudsa` ブロックと鍵の参照 |
| `profile` | 同上の `ProxyCommand`（ssh の踏み台で使う AWS プロファイル）と `dot_aws/create_config.tmpl` |
| `bedrock` | `dot_aws/create_config.tmpl` と `create_dot_env.tmpl`（Bedrock の接続先プロファイル） |
| `ghe` | `private_dot_ssh/private_config.tmpl` の GitHub Enterprise ブロック |

値が無いマシンでは、これらを使う Host 定義とプロファイル定義をまるごと出力しない。

## リポジトリの場所

| どれ | 場所 | 用途 |
| --- | --- | --- |
| このリポジトリ | `~/.local/share/chezmoi` | 個人用。公開リポジトリ |
| work（実体） | `cloudsa:$RWORK` | 作業も commit もここでする |
| work（手元のクローン） | `$WORK` | 比較用。`git pull` で GHE から引くだけ |

`cloudsa` への SSH は `ssm-proxy.sh` 経由なので、先に AWS の認証が要る
（[aws-cheatsheet.md](aws-cheatsheet.md#aws-auth-ensure)）。使うプロファイルは `~/.ssh/config` の
`ProxyCommand` の引数にある。

```sh
aws-auth-ensure <ProxyCommand のプロファイル> "ssh cloudsa"
ssh cloudsa
```

## 揃えると決めたこと

| 項目 | どちらに揃えるか | 理由 |
| --- | --- | --- |
| OS 依存の書き方（`ps` / `lsof` / `date` / bash 3.2） | **この dotfiles** | mac と Linux の両方で動く superset。work（Linux）でもそのまま動く |
| 整形 | **`shfmt` の既定（`-i 0` = タブ）** | フラグ無しで回せる。詳細は [shell-lint-cheatsheet.md](shell-lint-cheatsheet.md#このリポジトリの整形規約) |
| Bedrock 用 AWS プロファイル | **既定を持たず `~/.env` から解決** | 公開リポジトリにアカウント名を焼かない。意図しないアカウントを触らない |
| 環境固有の機能 | **揃えない** | work の AWS MCP / Grafana / EKS、こちらの superpowers / ghostty / 個人ツールなど。共有コアの外に置く |
| AI CLI（claude / codex / codegraph）の版 | **マシンで 1 つ（それぞれの `aqua.yaml` のピン）** | 共有ストアの導入で、同じマシンの全ユーザが同じ版を使う。こちらと work は別の repo なので、ピンの版は Renovate の更新タイミングで一時的にずれてよい。Kiro CLI は両方 `registry.yaml` の local 定義（Linux のみ）で、macOS だけこちらが公式インストーラ |
| Claude Code の設定の置き場 | **揃えない** | work は policy 層（`managed-settings.json`）へまとめて置く。こちらの policy 層は sudo が要るうえ「忘れても破れない禁止事項」の場所なので、機能設定（`awsAuthRefresh` など）は `private_dot_claude/modify_settings.json.tmpl` のユーザ層に置く |

**どちらの向きにも持ち込まないもの**: work へは個人リポジトリの名前や URL を、こちらへは
組織名・サーバのパス・アカウント名を書かない。取り込むときはコード本体だけを取り、
コメントの固有名詞は落とす。

## work → こちらへ取り込む

work 側の変更は GHE に push されているので、手元のクローンを更新してから読む。

```sh
git -C "$WORK" pull
git -C "$WORK" log --oneline -10
git -C "$WORK" show <commit>
```

まだ push されていないなら、サーバで直接見る:

```sh
ssh cloudsa "cd $RWORK && git log --oneline -5"
```

取り込むときは**そのまま貼らない**。この repo 側の携帯実装（`ps` / BSD `date` 互換）へ寄せ、
公開リポジトリに置けない固有名詞を落としたうえで移植する。移植したら mac で実際に動かし、
`shellcheck` と `shfmt -l` を通してからコミットする。

## こちらから work へ配る

work は `scp` で直接置き換える（実体はサーバ側）。

```sh
scp dot_local/bin/executable_aws-login "cloudsa:$RWORK/dot_local/bin/executable_aws-login"

ssh cloudsa "export PATH=\$HOME/.local/share/aquaproj-aqua/bin:\$PATH; cd $RWORK \
  && git diff --name-only | xargs shellcheck -f gcc \
  && git diff --name-only | xargs shfmt -l \
  && git status --porcelain"
```

コミットメッセージは長くなるのでファイルにして渡す（`scp msg.txt cloudsa:/tmp/` →
`git commit -F /tmp/msg.txt`）。**push は自分でする**。

## 差分の測り方

work のツリーを手元へ取ってから、コメントと空行を除いた行数で並べる。整形は揃えてあるので、
ここに出る行がそのまま「実装の違い」になる。

```sh
SP=$(mktemp -d)
scp -q -r "cloudsa:$RWORK/dot_local/bin" "$SP/work-bin"

for f in "$SP"/work-bin/*; do
  n=$(basename "$f")
  [ -f "dot_local/bin/$n" ] || continue
  c=$(diff -u "$f" "dot_local/bin/$n" | grep '^[+-][^+-]' | sed 's/^[+-][[:space:]]*//' | grep -vc '^\(#\|$\)')
  [ "$c" -gt 0 ] && printf '%4s  %s\n' "$c" "$n"
done | sort -rn
```

`0` 行のファイルは byte 単位で同じか、コメントだけの差。片側にしか無いファイルは
`diff -rq --exclude=.git` の `Only in` で見る。

**意図して残している差分**（次に測るときに取り込み漏れと取り違えないように）。

| ファイル | 差分の中身 |
| --- | --- |
| `dot_local/bin` / `dot_local/libexec/codex-dispatch` / `private_dot_claude/hooks` / `private_dot_claude/skills/codex-review` / `dot_config/herdr/config.toml` / `.chezmoitemplates/{aqua-shared-env,tenv-link.sh}` | **2026-12-01 に byte 単位で揃えた**（片側にしか無いスクリプトを除く）。登録場所やドキュメントの置き場が違うものは、コメントを「policy 層かユーザ層。どちらかはリポジトリの CLAUDE.md の対応表」のような両方で通る書き方にしてある。次に差が出たら、それは取り込み漏れ |
| `executable_claude-bedrock` | **こちらにだけ**、SSH 接続先の引数なし起動に `--remote-control` を足す 3 行がある。work の zsh の `claude` 関数にはこの規則が無く、Bedrock 既定の共有サーバで常に付くことになるので持ち込まない |
| `bootstrap/lib.sh` / `run-all.sh` / `20`〜`25` / `31` | 起動の仕方が違う（work は deploy のたびに `run-all.sh` を流す初期構築、こちらは apply のたびの `--check` とキー・state・ロック）。**古い版を使用中なら残して消す仕組み（`running_*`）は 2026-12-01 に work へ入れた**。違いは、work の `gc_defer` が「次の deploy で再確認」と知らせるだけ（`pending/NN` が無い）こと、work の `20` が参照を**全ユーザの `~/.config/aquaproj-aqua/aqua.yaml` との和集合**で取ること（ユーザが自分で別の版を指せる共有サーバのため）。uv（`24`）と Rust（`25`）は組の形が違うので揃えない（2026-12-04 に lockfile から入れる形は両方で揃えた。uv の venv の並べ方は違う）。`bootstrap/npm/package.json` と `bootstrap/uv/<tool>/` の中身は環境ごと（こちらは npm が `difit`、`cline`、`cf`、uv が `ansible` と `graphifyy` だけ） |
| `bootstrap/tenv-versions.txt` / `bootstrap/21-shared-tenv.sh` | どちらも zip をリポジトリの SHA256 と照合して入れるが、書式が違う。work は linux_amd64 だけなので「`<版> <sha256>`」、こちらは macOS と Linux の 4 つのプラットフォームを持つので「`<版> <os>_<arch> <sha256>`」。21 はこちらだけ `--check` とキー（版の一覧だけから作る）・使用中の版を残す GC を持つ。版の行（とその根拠のコメント）は環境ごと |
| `.chezmoiscripts/run_after_21-tenv-verify.sh.tmpl` | 共有側が使えるかの判定だけ違う（こちらはキー `/opt/dotfiles-shared/keys/21` も見る。work にはキーが無いので `/opt/tenv/Terraform` の有無だけ） |
| `.chezmoiscripts/run_after_40-ai-assistants.sh.tmpl` | 共有側が無い間の fallback・macOS の Kiro・`once_step` のマーカー（こちら）と、work だけの登録。`DOTFILES_SKIP_AI_INSTALL` は 2026-12-01 に取り込んだ。`once_step` を work へ配るのは未着手 |
| `.chezmoiscripts/run_after_45-herdr-integration.sh.tmpl` | SessionStart hook の扱い（こちらは `modify_settings.json.tmpl` に焼き込み、work は install に任せる）と aqua の PATH |
| `.chezmoiscripts/run_once_after_90-final-notice.sh.tmpl` / `run_after_56-portfwd-schtask.ps1.tmpl` | 初回の案内と Windows の Python の入れ方。work の内容は組織固有 |
| `.chezmoiscripts/run_onchange_after_45-agmsg-reset.sh.tmpl` | **こちらには無い。** 共有ホストの全ユーザで agmsg の状態（チーム登録・履歴・一時 home）を一掃するための管理スクリプト。こちらは単一ユーザで登録も既にリポジトリごとに 1 チームなので持ち込まない（`docs/admin-runbook.md` も同様） |

## 経緯

2026-09-10 に、それまで別々に育っていた共有スクリプトを次の 3 段階で揃えた。

1. 両リポジトリを `shfmt` の既定（タブ）へ一括整形（このリポジトリ `8f7c21c`）
2. OS 依存の実装をこのリポジトリの移植版へ統一
3. Bedrock 用プロファイルの既定ハードコードを外し `~/.env` 解決へ（このリポジトリ `ab2a248`）

これで `dot_local/bin` の共有スクリプトはコメントを含めてほぼ同一になり、以後は差分＝実装の
違いだけになる。

同日、揃えたあとに work 側で育っていた分を取り込んだ。

| 取り込んだもの | 中身 |
| --- | --- |
| `aws-login` の委譲と判断ログ | 認証切れの委譲を herdr の popup へ（`aws-auth-handoff` / `herdr-api` / `dot_config/herdr/plugins/aws-login` を新規に持ち込み、`platforms` に `darwin` を足した）。更新の直列化・リトライ・見送り判定と `~/.aws/.aws-login.log` |
| `aws-auth-ensure --wait` | Claude Code の `awsAuthRefresh` から呼ばれる待ちモード。設定はこちらではユーザ層へ置いた |
| difit 一式 | `difit` / `difit-port` / `herdr-difit` と `<prefix> d` / `shift+d` の入れ替え（`close_workspace` は `shift+q` へ退避）。`/proc` 依存を `ps` へ寄せた |
| `tf-cache-prune` | `TF_PLUGIN_CACHE_DIR` の所在を指すコメントの修正（`.zshenv` → `~/.config/shell/env.sh`） |

`mo` / `mo-port` の 371b26a（ポート決定の説明を mac も含む書き方へ）は、こちらの文面へ揃えた
変更だったので取り込むものが無かった。work 側の `eice` / `windows-setup` はこちらに対応する
ファイルが無いので対象外。

2026-09-11 に、翌日分（work の 6c35d82 / b00f450 / de6b11c）を取り込んだ。

| 取り込んだもの | 中身 |
| --- | --- |
| `codex-spawn` のチーム解決 | `whoami.sh` が `agent=` / `multiple=` を返すときだけ採用し、`suggest=` / `not_joined=`（未参加）では止める。`suggest=` の `teams=` を拾うと別リポのチームへ join させていた |
| `codex-spawn` の配信モード | 起動先が `monitor` でなければ `delivery.sh set monitor codex` してから spawn する（`.codex/hooks.json` は gitignore 済みで worktree に付いてこない）。こちらではマーカー判定より前に置き、素の `spawn.sh` へ委譲する経路でも効くようにした。同日 work へも配った（work の d9f52d3） |
| `codex-spawn` の `TMPDIR` | `spawn.sh` へ `TMPDIR=${XDG_RUNTIME_DIR:-~/.cache/agmsg}` を渡す。共有ホストで `${TMPDIR:-/tmp}/agmsg-spawn` が他ユーザの所有になる問題。mac では `$TMPDIR` が元からユーザ専用だが、差分を作らないためそのまま揃えた |
| `codex-bedrock` の `sessions` | 一時 home の `sessions` symlink のリンク先 `~/.codex/sessions` を先に作る（無いと `thread-store internal error: File exists`） |
| `aws-login` のリージョン | 先頭で `AWS_REGION` / `AWS_DEFAULT_REGION` を捨てる。`claude-bedrock` の `AWS_REGION=us-east-1` 配下では signin の更新が毎回 `INVALID_REQUEST` で弾かれていた。「更新が一瞬だけ弾かれる」と読んでいた失敗はこれだった（aws-cheatsheet の節を書き換えた） |
| docs / codex-review スキル | 「チームはリポジトリごとに 1 つ」「worktree では新チームを作らない」「フックは worktree ごとに要る」と、未参加時・`mode: off` 時の分岐 |

work の `docs/claude-settings.md` に足された「popup へ来るのはログインセッションが切れたときだけ」は、
こちらでは `docs/herdr-cheatsheet.md` の popup の節に置いた。

2026-11-09 に、2026-09-17 以降の work 側（b23ba02..6c03a76）を取り込んだ。

| 取り込んだもの | 中身 |
| --- | --- |
| `herdr-here`（aaec3cc） | popup をフォーカス中ペインの前面プロセスの cwd で開く（Claude Code が worktree へ移っていればその worktree）。`config.toml` の popup 5 つを経由させた |
| `herdr-difit` の `base`（aaec3cc） | 一覧の先頭にベースブランチとの差分（`--merge-base --include-untracked`） |
| worktree へ移らせる hook と指示（a193a18） | `worktree-enter-reminder.sh`。登録はユーザ層、指示は `modify_CLAUDE.md` |
| `claude` 関数の `rehash` | 覚えている実体が消えていたら PATH を引き直す |
| `.gitignore_global` の `.superpowers/` | — |
| `claude-bedrock` の既定モデル | 5-5 系へ。work の Haiku の誤記（`[1m}`）は直して取り込んだ |
| herdr integration の `run_after_`（8937733） | apply のたびにフックを入れ直し、herdr 本体の更新に追従 |
| `git-commit` / `gh-pr-create` スキル（7cf1373） | そのまま |
| Renovate（f762ad7 / 8602da7 の一部） | minor / patch を 1 本の PR にまとめる・月曜だけ新規 PR・`NPM_GLOBALS` / `UV_TOOLS` / `RUST_VERSION` / `AGMSG_VERSION`（`AGMSG_COMMIT` を `currentDigest` として一緒に上げる）の custom manager。CodeArtifact・自前 workflow・Kiro の manager は取り込まない |

取り込まなかったもの: `/opt` へ寄せる複数ユーザ化（共有 aqua ストア、`/opt/npm-global` / `/opt/uv` /
`/opt/rustup` / `/opt/agmsg`、`bootstrap/` 一式、各ラッパーの `AQUA_GLOBAL_CONFIG`。のち 2026-11-10 の共有ストア導入で `aqua` 系と `/opt/npm-global`（`bootstrap/23-shared-npm.sh`）、`/opt/uv`（`bootstrap/24-shared-uv.sh`）、`/opt/rustup`（`bootstrap/25-shared-rust.sh`。work は `--profile default`、こちらは `minimal` に現行のコンポーネントを足し、`RUSTUP_HOME` / `CARGO_HOME` がホームの `~/.local/share` 配下なので、掃除もそこを対象にする）、`/opt/tenv`（`bootstrap/21-shared-tenv.sh`。work は `/opt/tenv` を `TENV_ROOT` として共有し、各ユーザが `~/.tenv` の版のディレクトリへ terraform を symlink する。こちらも同じ形で、`SHARED_ROOT` 基準・`--check` とキー・失敗時に前の版を残す・一覧に無い版は動いていなければ消す点が違う。版は `tenv-versions.txt`）、`/opt/agmsg`（`bootstrap/22-shared-agmsg.sh`。work との違いは、`SHARED_ROOT` 基準・`--check` とキー・取得した commit が違えば `current` を動かさない・1 つ前の版を残し動いている版は消さない・`swap_symlink` で付け替える点。ユーザ側は `run_after_40` が共有の `install.sh` を流し、共有側が無い間は従来の `setup.sh`）は取り込んだ。uv の `UV_TOOLS` は work の AWS MCP サーバー（`mcp-proxy-for-aws-cli` / `awslabs.aws-pricing-mcp-server`）を入れず、ansible と graphifyy だけ。work は Python を `/opt/uv/python` に直接入れるが、こちらは組（`<key>`）で切り替えるのでツールを組の中へ、Python は組の外の固定の場所へ置く）は、Mac での設計を
別に詰めてから入れる。Splunk / `tunnel` / Grafana / gcx / deploy の CI / dnf-automatic / EC2 /
sshd / `create-slides` / `drawio` スキル / Windows は work 固有なので対象外。

2026-11-10 に、work が先に入れていた `/opt` の共有ストアを、こちらにも入れた（上の 2026-11-09 で「Mac での設計を別に詰めてから」とした分）。aqua（`/opt/aquaproj-aqua`）・tenv・agmsg・npm の CLI・uv・Rust を `bootstrap/NN-*.sh` のステップにし、各ユーザの `chezmoi apply`（`run_after_15-shared-store`）が食い違いを見つけたときだけ sudo で `bootstrap/run-all.sh` を流す。work との違いは次のとおり。

| 違い | 中身 |
| --- | --- |
| 起動の仕方 | work は手で `sudo bootstrap/run-all.sh`。こちらは apply のたびに `--check`（root 不要）で調べ、食い違うときだけ sudo。非対話で sudo を使えなければ警告だけで apply は止めない |
| ダウングレード防止 | `/opt/dotfiles-shared/state` に版を出したかもしれない最も新しいコミットを置き、`HEAD` が `origin/main` に含まれ、かつ state の子孫のときだけ更新する（`bootstrap/guard.sh`。`DOTFILES_SHARED_FORCE=1` で無視）。更新は `/opt/dotfiles-shared/lock` の flock で 1 本に絞り、ロックを取ってから state が判定時のままかを確かめ、ステップを流す前に state を進める（2026-11-13、PR #124 の codex レビューで同時 apply と部分失敗の巻き戻しを指摘されて追加） |
| キー | 各ステップはピンのハッシュを `/opt/dotfiles-shared/keys/NN` に書き、`--check` はこれと比べる |
| 古い版 | 1 つ前を残し、どのユーザのプロセスでも使用中のものは消さない（Linux `/proc/*/exe`、macOS `ps`）。消し残しは `pending/NN` で次の apply に回す |
| macOS | bash 3.2 / BSD コマンドで動かし、所有者は `root:wheel`。Kiro CLI だけ `/Applications` の公式インストーラ |
| 自己更新 | Claude Code / Codex / CodeGraph / Kiro の自己更新を止め、版は Renovate が上げる |

通しの検証は `tests/docker/run.sh`（Ubuntu 24.04 で 2 ユーザ。[shared-store-cheatsheet.md](shared-store-cheatsheet.md#2-ユーザでの通し検証docker)）。その中で次を直した: 初回の apply で `~/.local/bin/aqua` が PATH に無く共有側が作られない、arm64 の Linux で amd64 の aqua を取得する、`aqua-checksums.json` に arm64 Linux の rustup-init が無い、root の npm が `/dev/null` を user / global の両方の設定にして止まる、使用中で残した古い版がピンが変わるまで消えない、Linux arm64 で Chrome for Testing の取得が apply を止める、`fnm env` が作る空のディレクトリを apply のたびに「削除」する。macOS の 2 ユーザでの確認は手で行う。

2026-12-01 に、残っていた差分のうち揃えられるものを両方向に揃えた（work は `chore/sync-shared-scripts` の 2 コミット）。

| 向き | 中身 |
| --- | --- |
| work → こちら | codex-review の返信待ち（`since` 以降の `<reviewer> → <self>` を待つ）、`portfwd` / `portfwd-open` の `--vscode`（手元の daemon がこの版でないと work の `<prefix> v` が拒否される）、`herdr-code` と `<prefix> v`（縦分割は `<prefix> \`）、`tf-cache-prune --unshared`、`run_after_40` の `DOTFILES_SKIP_AI_INSTALL`、zsh 補完の gcx の行（gcx が無ければ何もしない） |
| こちら → work | aqua の判定ブロック（4 本）、`herdr-difit` の `ps` での pid 確認、`difit` の fallback、`worktree-enter-reminder.sh` の新しい判定、bootstrap の「使用中なら残して消す」掃除（`20`〜`23`、`run_after_21` の symlink 化、`.chezmoitemplates/tenv-link.sh`）、`21` の失敗時の片付け、`22` の git の切り離しと配布物の検証、`31` の置き換え |
| 両方の書き換え | `herdr-code` は逆チャネルに届かなければこのホストの `code --new-window` で開く（手元の mac で herdr を直接使うとき）。`claude-wrapper` の AWS MCP の認証確認は `aws-mcp-launch` があるときだけ（こちらでは何もしない）。登録場所などを指すコメントを、両方で通る書き方にした |

同日、`portfwd-open` と `aws-login` に「2 台の PC から同時に使う」送り先の選び方を足し、work へも同じものを運んだ（work は `chore/sync-shared-scripts` に続けてコミット）。PC 側の ssh config（クライアント名とソケット）はこちらのテンプレートだけが持つ。work の `tunnel` と Windows のセットアップ案内は従来の `portfwd.sock` のままで、互換で動く。

work の `20` は、こちらの実装をそのまま持ち込むと、ユーザが自分の `aqua.yaml` で指している版を消してしまう（work の admin-runbook が `aqua vacuum` を禁じている理由と同じ）。そこで、参照を全ユーザの `aqua.yaml` との和集合で取る形にした。deploy は `run-all.sh` の後に全ユーザを追従させるので、外れた版はユーザが追従した次の deploy で消える。検証は Amazon Linux 2023 のコンテナ（work サーバと同じ OS）で、各ステップの「残す・消す・失敗時の片付け」を確かめた。

2026-12-04 に、2026-12-01 以降の work 側（e507a8a..d59d3df）を取り込んだ。

| 取り込んだもの | 中身 |
| --- | --- |
| `aws-login`（e761099） | 呼び出し元の `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` / `AWS_SESSION_TOKEN` / `AWS_CREDENTIAL_EXPIRATION` を捨てる。更新のたびに STS のアカウントを `-signin` の `login_session` のアカウントと照合し、違えばキャッシュへ書かずに失敗する（`account-mismatch`）。byte 単位で同じ |
| npm の CLI の lockfile 化（6a8022e / 99663ff） | `bootstrap/npm/`（`package.json` / `package-lock.json` / `.npmrc` / `bins.js`）を足し、`23-shared-npm.sh` を `npm ci` に替えた。ラッパーは `dependencies` の bin だけ。こちらは組（`<key>`）・`--check` とキー・空の `.npmrc`・失敗時に組を消す形のまま、key を node のピンと lockfile から取る |
| uv の CLI の lockfile 化（6d8ff56 / b86c116） | `bootstrap/uv/<tool>/`（`requirements.in` / ハッシュ付き `requirements.txt`）と `lib.py` を足し、`24-shared-uv.sh` を `uv venv` + `uv pip sync --require-hashes` に替えた。work はツールごとに `venvs/<tool>/<組>` と `current` を持つが、こちらは 1 組の中に `tools/<tool>` の venv を並べる形のまま（全ツールを作り終えてから `current` を切り替える点は元から同じ）。lockfile は mac と Linux の両方で使うので `--universal` を付け、`--python-version` は `dot_python-version` の 3.13 |
| Renovate（36dcc32） | regex manager をやめ、npm manager（`rangeStrategy: pin`）と pip-compile manager、週 1 回の lockFileMaintenance。こちらは Mend の hosted app なので、work の workflow（aqua で uv を用意する手順）は要らない |

ユーザ単位の fallback（`run_after_30` / `run_after_35`）は、版を `package.json` の `dependencies` と各 `requirements.in` のトップレベルの行から読む（`bootstrap/lib.sh` の `npm_pin_specs` / `uv_pin_specs`）。fallback なので推移的な依存は lockfile に従わない。

取り込まなかったもの: `aws-exec` の更新（a6a5251 / 03775b8 / 237d164。こちらに `aws-exec` が無い）、Session Manager Plugin の dnf（1132d1d）、Windows のセットアップと `tunnel`（2c74f36）、deps-smoke / deps-review の CI（83cdcc7 / 99663ff / cf85e0a の CI 部分）、Renovate workflow のトークン（d074fb1）。どれも work 固有。

2026-12-08 に、2026-12-04 以降の work 側（7cd5780..a014ce9）を取り込んだ。

| 取り込んだもの | 中身 |
| --- | --- |
| terraform の provider を registry から取らない（74d9f88） | HCSEC-2026-64（HashiCorp の CI の侵害で署名・配布の認証情報が漏れた可能性）への対応。`~/.terraformrc` から `direct` を外し、各自の provider キャッシュを filesystem mirror として読む。キャッシュを mirror と `plugin_cache_dir` の両方にすると `init` が「to itself」で失敗するので、`plugin_cache_dir` を外し `env.sh` は `TF_PLUGIN_CACHE_DIR` を `unset` する。こちらには共有 mirror（`/opt/terraform/providers`）が無いので、その節は持ち込まない。`tf-cache-prune` はコメントだけの変更で、byte 単位で同じ |
| tenv で terraform 本体を自動取得しない（8c9dfe6） | `TENV_AUTO_INSTALL=false`。`tenv-versions.txt` の見出しのコメントも揃えた |
| lockFileMaintenance の作り直し（31e6b8f） | `rebaseWhen: behind-base-branch`。deps の PR がトップレベルを上げた後に、古い前提で解決した lockfile が残らないようにする |

取り込まなかったもの: OSV の検査（7cd5780 ほか）と deps-review の変更（0e62331 / cc33fb0）は work の CI。lockFileMaintenance の `minimumReleaseAge: null`（b05861b）は、こちらが `minimumReleaseAge` を設定していないので要らない。`hashicorp/**` を上げない Renovate のルール（a014ce9）は、こちらの `aqua.yaml` に HashiCorp のパッケージが無いので要らない。依存の更新（71b12fc / 14f7627 / 6616a99 / 76e3dcb と pip-compile の作り直し）は Renovate がこちらで別に出す。

同日、work の cde405d（共有ストアの terraform と provider の zip をリポジトリの SHA256 と照合する）を取り込んだ。上流の SHA256SUMS と署名は HCSEC-2026-64 で信じられなくなったため。

| 取り込んだもの | 中身 |
| --- | --- |
| `21-shared-tenv.sh` の照合 | tenv をやめ、zip を取得して `tenv-versions.txt` の SHA256 と照合してから展開する。導入済みの版は取得しない。work は linux_amd64 だけだが、こちらは macOS（arm64 / amd64）と docker の通し検証（Linux の amd64 / arm64）で動くので、行を「`<版> <os>_<arch> <sha256>`」にした。キーは版の一覧だけから作るので、既存のマシンで共有側の作り直し（sudo）は起きない。共有 aqua への依存も無くなった |
| 1.15.8 の値 | releases.hashicorp.com の SHA256SUMS から取った。darwin_arm64 は、検知前（2026-11-13）に入れた `/opt/tenv/Terraform/1.15.8/terraform` と zip の中身が byte 単位で一致することを確かめた。ほかの 3 つは確かめる手段が無かった |

`26-shared-terraform-providers.sh` と `terraform-providers.txt`（provider の共有 mirror）は、こちらに無いので対象外。

2026-12-22 に、2026-12-08 以降の work 側（cde405d..43ba770）を取り込んだ。

| 取り込んだもの | 中身 |
| --- | --- |
| `portfwd` の中継（49c3697 / 6ea3a08 / ef7adae / 585c190） | 許可した宛先への `CONNECT`、`GET /ca-bundle`、PC で MCP サーバを起動して stdio を中継する `GET /stdio/<name>`、`POST` の本文を `Content-Length` まで読み切る修正。byte 単位で同じ。手元の mac も SSH 先から見れば PC なので、daemon を揃えておく。テスト（`tests/portfwd/test_connect.py` / `test_stdio.py`）も持ち込み、mac で通した |
| Node.js 26.15.1（47c3646） | CVE-2026-143945 の修正。`aqua-checksums.json` の値は work と一致することを確かめた |
| Node.js を deps と別の PR に（39dbcdf） | `groupName: nodejs` を曜日を問わず出す。こちらは `minimumReleaseAge` を設定していないので、その行は持ち込まない。`aqua.yaml` の Node の行の上下にコメントを挟み、ほかの行と隣り合わせない |

取り込まなかったもの: 許可リストの `dot_config/remote-mcp/services.json` と `remote-mcp` 本体（work の MCP サービスの定義。mac で使うときは手で置く。portfwd-cheatsheet の「リモート MCP の中継」）、Windows のセットアップ（Node.js / PC で動かす MCP サーバ / AWS ツールの更新）、PC で動かす MCP サーバの書き込み系ツールの deny、`/tmp` を tmpfs として扱う policy（work サーバの事情）、`11-system-timezone.sh`、uv の `extract-msg`、`create-slides` スキル、OSV / deps-review の CI、Renovate の実行回数と Dashboard の更新（work の自前 workflow）、Kiro / LibreOffice の `minimumReleaseAge: null`（こちらは `minimumReleaseAge` を設定していない）、依存の更新（Renovate がこちらで別に出す）。

逆向きの差分として、`herdr-mo` の「Linux で xdg-open が無ければ警告する」（こちらの 7bd154b）がまだ work に無い。
