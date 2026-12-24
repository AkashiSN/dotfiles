# zsh チートシート

zsh 設定（`dot_zshrc` / `dot_zshenv.tmpl` / `dot_config/shell/`）のエイリアス・関数・キーバインドをまとめたリファレンス。

- プラグイン管理: **sheldon**（`zsh-completions` の fpath 追加と compinit）
- プロンプト: **starship**（SSH/root 接続時はプロンプト先頭に `user@host` を表示。ローカル通常時は非表示）
- ディレクトリ移動: zsh 既定どおり（`AUTO_PUSHD` は外した。`cd -` は直前のディレクトリへ戻るだけ）
- エディタ: `nvim`（`EDITOR` / `VISUAL`。`dot_config/shell/env.sh.tmpl` で設定。zsh・bash 共通、非インタラクティブ実行にも適用）
- ロケール: `LANG=ja_JP.UTF-8`（`dot_config/shell/env.sh.tmpl` で設定。全シェル/スクリプトに適用）
- Python: `~/.local/bin` を `dot_config/shell/env.sh.tmpl` で `/usr/bin` より前に置くので、`python` / `python3` は uv が `--default` で入れた版（`dot_config/uv/dot_python-version` の 3.13）になる。`env.sh` に置くのは非対話シェル（ssh の一発実行・スクリプト・他ツールからの起動）や bash でも同じ処理系を引かせるため。詳細は [uv-cheatsheet.md](uv-cheatsheet.md)
- npm の CLI（difit / cline / cf）: 共有側が揃っている（`/opt/npm-global/current/bin` と `/opt/dotfiles-shared/keys/23` が在る）ときだけ、`env.sh` が `/opt/npm-global/current/bin` を `~/.local/bin` の**後ろ**に足す。判定は実行時の `[ -d ]` / `[ -f ]` だけ。詳細は [shared-store-cheatsheet.md](shared-store-cheatsheet.md#npm-の-clibootstrap23-shared-npmsh)
- macOS のパッケージ: Apple Silicon は **Homebrew**、Intel Mac は **MacPorts**（[macOS のパッケージ管理](#macos-のパッケージ管理)）
- Rust: 共有側が揃っている（`/opt/rustup/toolchains` と `/opt/cargo/bin/cargo` と `/opt/dotfiles-shared/keys/25` が在る）ときは、`env.sh` が `RUSTUP_HOME=/opt/rustup`（読み取り専用）にして、`/opt/cargo/bin` を `$CARGO_HOME/bin` の**後ろ**に足す。`CARGO_HOME`（=`~/.local/share/cargo`）はユーザごとのままなので `cargo install` は各自のホームに入る。判定は実行時の `[ -d ]` / `[ -x ]` / `[ -f ]` だけ。揃っていない間は `rustup`（aqua 管理）で各ユーザの `RUSTUP_HOME`（=`~/.local/share/rustup`）に入れる。実体は `run_after_32-rust-default` が用意する（下の「Rust の共有 toolchain」）
- Terraform: `dot_config/shell/env.sh.tmpl` は `TF_PLUGIN_CACHE_DIR` を `unset` する（provider キャッシュは `~/.terraformrc` が filesystem mirror として読む）。詳細は [terraform-cheatsheet.md](terraform-cheatsheet.md#provider-の取得元)
- 構成: 環境変数と alias は zsh・bash 共通の `~/.config/shell/{env,aliases}.sh`（[シェルの役割分担](#シェルの役割分担)）。`dot_zshrc` はローダーで、対話専用の実体は `~/.config/zsh/rc.d/*.zsh`（`00-options` / `10-path` / `20-completion` / `25-ssh-agent` / `30-plugins` / `40-tools` / `50-functions` / `60-aliases` / `70-keybindings`）を番号順に zcompile + source

> 表記: `C-]` = Ctrl+]、`S-...` = Shift。エイリアス/関数の一部は対応ツール（terraform/kubectl 等）が
> インストールされている場合のみ有効。CLI は aqua（`dot_config/aquaproj-aqua/aqua.yaml`）で管理。

---

## エイリアス

### 共通

| エイリアス | 実体 |
| --- | --- |
| `vi` / `vim` | `nvim` |
| `tf` | `terraform`（terraform がある場合） |
| `k` | `kubectl`（kubectl がある場合） |
| `rsync` | `rsync -azP` |
| `conv-utf8` | カレント以下の全ファイルを UTF-8 / LF へ変換（nkf） |

### macOS

| エイリアス | 実体 |
| --- | --- |
| `ls` | `ls -G`（色付き） |
| `ll` | `ls -lG` |
| `la` | `ls -laG` |
| `brew` | Homebrew を素の PATH で実行（Apple Silicon。Intel は MacPorts なので使わない）。zsh では関数が `umask 002` を付けて呼ぶ |

### Linux

| エイリアス | 実体 |
| --- | --- |
| `ls` | `ls --color=auto` |
| `ll` | `ls -alF` |
| `la` | `ls -A` |
| `l` | `ls -CF` |
| `ffmpeg-qsv` | Intel QSV ハードウェアエンコード付き ffmpeg |

---

## 関数

| コマンド | 動作 |
| --- | --- |
| `latex [args]` | Docker（akashisn/latexmk）で latexmk をビルド |
| `pdfcrop [args]` | Docker で PDF の余白をクロップ |
| `search <word>...` | カレント以下のファイルパスを複数語で AND 絞り込み（クォート出力） |
| `convert-crlf-to-lf` | CRLF のファイルを検出して LF へ一括変換（nkf） |
| `peco-src` | `ghq` 管理リポジトリを peco で選んで `cd`（キー: `C-]`） |
| `agmsg-bridge-reap` | agmsg Codex monitor の残留 `codex-bridge.js`（孤児のみ）を回収。ログイン時に自動実行。詳細は [agmsg チートシート](agmsg-cheatsheet.md#codex-monitor-モードbeta) |
| `claude [args]` | `~/.local/bin/claude-wrapper` に PATH 上の `claude` を渡す関数。**Bedrock か素かは wrapper がマーカー（`~/.config/zsh/no-claude-bedrock`）で決める**（下の「2 階層」節）。関数自身は、**SSH 接続先で引数なしの起動**のときだけ `--remote-control` を付ける（claude.ai / モバイル等のリモートからそのインタラクティブセッションを操作可能）。引数付き（プロンプト・`-p`/`--print`・`mcp`/`update` 等のサブコマンド・`-c`/`--resume` 等）は素通し。一度だけマーカーごと迂回するなら `command claude` |
| `claude-wrapper <claude 実行ファイル> [args]` | マーカーを見て振り分けるだけのスクリプト（`~/.local/bin/claude-wrapper`）。マーカーが有れば渡された実行ファイルをそのまま exec（claude.ai 認証。AWS MCP の launcher `aws-mcp-launch` がある環境＝work 用 dotfiles では、その前に `AWS_PROFILE` の認証を確かめる。ここには launcher が無いので何もしない）、無ければ `claude-bedrock --bin <実行ファイル>` へ渡す。第 1 引数に実行ファイルを取るのは VS Code 拡張の `claudeProcessWrapper` の契約で、対話シェルの `claude` と VS Code 拡張の両方がここを通る |
| `claude-bedrock [--bin <path>] [args]` | Claude Code を Amazon Bedrock（グローバル推論プロファイル）で起動するスクリプト（`~/.local/bin/claude-bedrock`）。**名前のとおり常に Bedrock で、マーカーは見ない。** 起動する claude は既定で PATH 上のもの、`--bin` で実行ファイルを指定できる（`claude-wrapper` が VS Code 同梱版を渡す口）。使う AWS プロファイルは `CLAUDE_CODE_BEDROCK_AWS_PROFILE`。設定しておけば対話中に `aws-switch` で選んでいるプロファイルに影響されず、未設定なら `AWS_PROFILE`（無ければ `~/.env`）に従う。既定値はハードコードしていないので、どちらも無ければ起動しない。認証は `aws-login`（credential_process）が担う（追加ログイン不要）。ただし**起動前に `aws-auth-ensure` でそのプロファイルが認証済みかを確かめ、未認証なら起動しない**（[aws-cheatsheet.md](aws-cheatsheet.md#aws-auth-ensure)）。リージョン/モデルは下表の `CLAUDE_CODE_BEDROCK_*` で上書き可。SSH 接続先の引数なし起動には `claude`（関数）と同じ規則で `--remote-control` を足す |
| `codex [args]` | `~/.local/bin/codex-wrapper` へ渡す関数。**Bedrock か素かは wrapper がマーカー（`~/.config/zsh/no-codex-bedrock`）で決める**（agmsg の spawn も一緒に切り替わる）。`command codex` でもシムの先の PATH ラッパー（次々行）が同じマーカーを見るので、一度だけ迂回するなら `CODEX_HOME=~/.codex command codex` |
| `codex-wrapper [args]` | マーカーを見て振り分けるだけのスクリプト（`~/.local/bin/codex-wrapper`）。マーカーが無ければ `codex-bedrock` へ渡す。有れば素の codex（OpenAI サブスク認証）を PATH 解決のまま exec するが、その前に `codex-appserver-evict` で共有 app-server の `CODEX_HOME` を照合し、食い違う app-server（＝ Bedrock 用に残ったもの）を畳んで作り直させる（素の codex が黙って Bedrock で走るのを防ぐ）。app-server に繋がない呼び出し（`exec` / `login` / `--version` など）では何もしない |
| `codex-bedrock [args]` | codex を Amazon Bedrock で起動するスクリプト（`~/.local/bin/codex-bedrock`）。**名前のとおり常に Bedrock で、マーカーは見ない。** `CODEX_HOME` をプロジェクトごとの一時 home へ向け、その `config.toml` を「素の config ＋ `~/.codex/bedrock.config.toml`」にする。使う AWS プロファイルは `CODEX_BEDROCK_AWS_PROFILE`、無ければ `AWS_PROFILE`（どちらも無ければ起動しない）。それを `AWS_PROFILE` として渡し、その `credential_process = aws-login` が認証を担う。ただし**起動前に `aws-auth-ensure` でそのプロファイルが認証済みかを確かめ、未認証なら起動しない**（[aws-cheatsheet.md](aws-cheatsheet.md#aws-auth-ensure)）。リージョン/モデルを変えるときは `dot_codex/private_bedrock.config.toml` を編集 |
| `codex`（PATH ラッパー） | `~/.local/libexec/codex-dispatch/codex`。agmsg のシム（`~/.agents/bin/codex`）と `codex-monitor.sh` は「PATH 上でシムでない最初の `codex`」を本体として app-server と TUI を起動するので、その位置（シムの後ろ、`~/.local/bin` の前）に置いてある。`CODEX_HOME` が設定済みならそのまま本体を exec（`codex-bedrock` から来た判定済みの経路）、マーカーが有れば本体を exec、無ければ `codex-bedrock --print-home` の一時 home を `CODEX_HOME` に載せ、Bedrock 用プロファイル（`CODEX_BEDROCK_AWS_PROFILE` → `AWS_PROFILE` → `~/.env`）と `AWS_LOGIN_NO_INTERACTIVE=1` を export して本体を exec する。認証確認と app-server の照合はしない（呼び出し元の仕事）。agmsg の spawn 先の codex が Bedrock になるのはここのおかげ（下の「agmsg spawn」節） |
| `codex-spawn <name> [opts]` | agmsg の codex エージェントを herdr のペインに立ち上げる（`~/.local/bin/codex-spawn`）。内部で `spawn.sh` を呼ぶ。**Bedrock か素かはマーカー（`~/.config/zsh/no-codex-bedrock`）で決める**: 有れば `spawn.sh` へそのまま委譲（＝ OpenAI サブスクの codex）、無ければ `aws-auth-ensure` で Bedrock 用プロファイルの認証を済ませ、`codex-bedrock --print-home` で一時 home を用意してプロジェクトの信頼設定を書き、食い違う app-server を畳んでから `spawn.sh` へ委譲する（spawn 先を Bedrock にするのは PATH ラッパー）。どちらの経路でも spawn 後に seat（役 → codex スレッド）を記録する。`--team` / `--project` / `--direction` 以外の引数は spawn.sh へ素通し（`--boot-prompt` など）。片付けは素の agmsg と同じ `despawn.sh <team> <self> <name> --force` |
| `term-reset` | 端末のマウス報告 / フォーカス報告 / 括弧付き貼り付け / Kitty keyboard protocol（`\e[<u` で pop、`\e[=0;1u` でフラグ 0）を無効化して端末状態を復旧。SSH 異常切断でリモートの nvim 等が有効化した端末モードが居残り、キー入力で `15;1:3u` 等・マウスで `0;129;39M` 等が漏れたときに叩く（素の端末でも無害）。詳細は [herdr チートシート](herdr-cheatsheet.md#ssh-異常切断後の端末化けterm-reset) |
| `herdr [args]` / `ssh [args]` | ローカルシェルでのみ実バイナリをラップし、戻り際に必ず `term-reset` する（`herdr --remote` / `ssh` 先の異常切断による端末化けを自動復旧）。herdr は内部で自前の ssh を exec するため `herdr` 自体もラップ対象。リモートシェル（`$SSH_CONNECTION` あり）ではラップしない |

### claude / codex の起動は 2 階層（マーカー判定 → Bedrock）

`claude` と `codex` は対称な 2 階層になっている。**`-bedrock` と名の付くものは `claude-bedrock` /
`codex-bedrock` の 2 つだけで、どちらも常に Bedrock（マーカーを見ない）。** マーカーの判定は
その手前の入口だけが持ち、マーカーが無いときにこの 2 つへ落ちる。

```
層 1: マーカー判定だけ（Bedrock の中身は持たない）
  対話 zsh `claude` ──┐
  VS Code 拡張 ───────┴─▶ claude-wrapper <claude 実行ファイル> [args]
  対話 zsh `codex` ──────▶ codex-wrapper [args]
  agmsg の spawn ────────▶ codex-spawn <name> [opts]
  シム / codex-monitor.sh の本体解決 ─▶ ~/.local/libexec/codex-dispatch/codex（PATH ラッパー）

層 2: 常に Bedrock
  claude-bedrock [--bin <path>] [args]
  codex-bedrock [args]（codex-spawn は --print-home で一時 home だけ借りる）
```

| 層 1 の入口 | マーカー有り | マーカー無し |
| --- | --- | --- |
| `claude-wrapper <bin> [args]` | `exec <bin> args`（claude.ai サブスク） | `claude-bedrock --bin <bin> args` |
| `codex-wrapper [args]` | `codex-appserver-evict` → `exec codex args`（OpenAI サブスク） | `codex-bedrock args` |
| `codex-spawn <name> [opts]` | 配信モードを monitor にして `spawn.sh codex` へ委譲 | 認証確認 → `codex-bedrock --print-home` で一時 home と信頼設定 → evict → `spawn.sh codex` へ委譲 |
| PATH ラッパー `codex` | 本体を exec | `codex-bedrock --print-home` の一時 home を `CODEX_HOME` に載せて本体を exec（`CODEX_HOME` 設定済みなら判定せず本体を exec） |

`claude-bedrock` / `codex-bedrock` / `codex-wrapper` / PATH ラッパー `codex` の 4 本は、claude / codex が aqua 管理の実体
（共有ストア `/opt/aquaproj-aqua`、揃っていない間はホームの aqua）のため、冒頭で aqua の設定を渡す。
`AQUA_GLOBAL_CONFIG` が未設定のとき（VS Code 拡張ホストなどシェルを経由しない起動元）だけ、`env.sh` と同じ判定
（共有ストアが揃い、ホームの pkgs が共有側への symlink なら共有側の設定、それ以外はホームの設定）で
`AQUA_GLOBAL_CONFIG` / `AQUA_POLICY_CONFIG` / `AQUA_ROOT_DIR`（共有側のときは `AQUA_DISABLE_LAZY_INSTALL=true` も）を export する。
`env.sh` は `CODEGRAPH_NO_UPDATE_CHECK=1` と `KIRO_NO_AUTO_UPDATE=1` も export し、aqua が入れた CodeGraph / Kiro CLI の更新確認・自動更新を止める。
設定済みなら触らない。4 本のブロックは同一で、`tests/bootstrap/ai-assistants.test.sh` が一致を確かめる。

どれもシェル関数ではなくスクリプトなのは、シェルを経由しない起動（VS Code 拡張の spawn / agmsg の
`spawn.sh` / 非対話 bash）に関数が届かないため。zsh の `claude` / `codex` 関数は wrapper へ渡す
一行で、判定を持たない。`claude-wrapper` だけ第 1 引数に実行ファイルを取るのは VS Code 拡張の
`claudeCode.claudeProcessWrapper` が**シェルを経由せず `<wrapper> <同梱の claude> <引数...>` の形で
spawn する**契約のため（codex 側にその消費者は無く、PATH 前段の agmsg シムを踏む必要があるので
実行ファイルを固定しない）。

> **VS Code 拡張は常に `claude-wrapper` を指定しておく。** Bedrock か素かはマーカーで決まるので、
> 切り替えのたびに設定を出し入れしなくてよい。`Library/Application Support/Code/User/settings.json`
> （Remote なら `~/.vscode-server/data/Machine/settings.json`）に次を足す。拡張はシェルを経由しない
> ので、zsh の `claude` 関数（Remote Control 付与）は通らない。
>
> ```json
> "claudeCode.claudeProcessWrapper": "/Users/<user>/.local/bin/claude-wrapper"
> ```
>
> なお `claudeProcessWrapper` が効くのは**拡張自身が spawn するプロセス**だけで、エディタ右上の
> Claude Code アイコン（`claude-vscode.terminal.open`）は統合ターミナルへリテラル `claude` を流す
> 別実装のため、この設定を見ない。統合ターミナルは対話 zsh なので、そちらは `claude` 関数が
> 同じ `claude-wrapper` を通す。

### SSH セッションでの `$BROWSER` 自動切替（portfwd）

portfwd でオプトインした SSH セッションでは `$BROWSER` が自動で `~/.local/bin/portfwd-open` にセットされ、`aws login` / `gh auth` 等がブラウザを開こうとするとローカルのブラウザが開く（`dot_config/shell/env.sh.tmpl` の `LC_PORTFWD_HOST` チェックによる）。`$BROWSER` が既にセットされている場合（VSCode Remote 等が自前のヘルパを仕込んでいる場合）は上書きしない。mac（portfwd の daemon を動かす手元側）ではこの処理自体を展開せず、親プロセスから引き継いだ `LC_PORTFWD_HOST` と、`portfwd-open` を指す `$BROWSER` を消す。以前 mac に `~/.config/portfwd/host` が残っていたとき、mac のシェルでも `$BROWSER` が `portfwd-open` になり、herdr の `<prefix> d` などで手元のブラウザが開かなくなったため。詳細は [portfwd-cheatsheet.md](portfwd-cheatsheet.md) を参照。

### bedrock 起動で使う AWS プロファイル

`claude-bedrock` / `codex-bedrock` はそれぞれ専用の環境変数で `AWS_PROFILE` を決める。専用変数を
`~/.env` に書いておけば、対話中に `aws-switch` で切り替えても bedrock 用はそこに固定される
（`claude-bedrock` は自分のプロセス内、`codex-bedrock` はサブシェルに閉じ込めるので、どちらも
対話シェルの `AWS_PROFILE` は不変）。**既定のプロファイルはハードコードしていない**ので、専用変数も
`AWS_PROFILE` も無ければ起動せずに終わる（意図しないアカウントを黙って触らないため）。
**マーカーが無ければ `claude-wrapper` / `codex-wrapper` / `codex-spawn` / PATH ラッパーの `codex` はこの経路へ落ちる**ので、素で使いたいときは下のマーカーを置く。

| 変数 | 未設定のとき | 対象 |
| --- | --- | --- |
| `CLAUDE_CODE_BEDROCK_AWS_PROFILE` | `AWS_PROFILE` →（それも無ければ）`~/.env` の値 | `claude-bedrock` |
| `CODEX_BEDROCK_AWS_PROFILE` | `AWS_PROFILE`（PATH ラッパーはそれも無ければ `~/.env` の値） | `codex-bedrock` / `codex-spawn` / PATH ラッパーの `codex` |

`claude-bedrock` と `codex-bedrock` は起動前に `aws-auth-ensure` を通す。未認証のまま起動すると、
TUI が立ったあとで `credential_process`（`aws-login`）がログイン URL を `/dev/tty` へ出して画面が
崩れるため。未認証ならそこで止まる（Bedrock 用プロファイルが無いと動かないので、警告では済ませない）。
確かめるのはどちらも Bedrock 用の 1 つだけ。あわせて配下へ `AWS_LOGIN_NO_INTERACTIVE=1` を撒き、
走行中に期限が切れても画面の中に URL を描かせない。切れたときは herdr のタブと statusLine で人へ渡る
（[aws-cheatsheet.md](aws-cheatsheet.md#走行中に認証が切れたとき)）。

> `.expired` を読む statusLine は Claude Code にしか無いので、codex で走行中に切れたときに気づく
> 手掛かりは herdr のタブだけになる。

#### 素のバイナリへ戻す（マーカー）

| 置くファイル | 効果 |
| --- | --- |
| `~/.config/zsh/no-claude-bedrock` | `claude-wrapper`（＝対話シェルの `claude` と VS Code 拡張）が claude.ai 認証の素のバイナリで起動する |
| `~/.config/zsh/no-codex-bedrock` | `codex-wrapper`（＝対話シェルの `codex`）・`codex-spawn`・PATH ラッパーの `codex`（＝ monitor 経路の本体）が OpenAI サブスク認証の素の codex で起動する |

マーカーを見るのは層 1 の入口だけで、`claude-bedrock` / `codex-bedrock` を直接叩けばマーカーが
あっても Bedrock で起動する。一度だけ素で迂回するなら `command claude`、codex は
`CODEX_HOME=~/.codex command codex`（`command codex` だけではシムの先の PATH ラッパーがマーカーを
見る。`CODEX_HOME` が設定済みならラッパーは判定せず本体を exec する）。どちらも関数ごと素通しするので、
起動前の認証確認は通らない。マーカーは chezmoi の管理外なので、
置く / 消すのはマシンごとの判断。

**関数が効くのは対話 zsh だけ。** Claude Code 自身が走らせるシェルは `CLAUDE_CODE_SHELL=/bin/bash`
なので、Claude Code の Bash ツールから `claude` を叩いても素のバイナリが動く（`git-aicommit` /
`gh-pr-aicreate` の `claude --print` も同じ）。VS Code 拡張の spawn は `claudeProcessWrapper` に
`claude-wrapper` を通すことで手当てしている。codex は PATH ラッパーがマーカーを見るので、非対話
シェルから叩いてもマーカーに従う（ただし認証確認と app-server の照合は通らない）。agmsg の spawn は
`codex-spawn` がその 2 つを済ませてから `spawn.sh` へ渡す。

### `claude-bedrock` のリージョン/モデル上書き変数

呼び出し前に export しておくと既定値を上書きできる（未設定なら既定値）。
`AWS_REGION` はグローバルプロファイルでも SigV4 署名用に具体リージョンが必要（ルーティングは
グローバルプロファイルが自動）。

| 変数 | 既定値 |
| --- | --- |
| `CLAUDE_CODE_BEDROCK_REGION` | `us-east-1` |
| `CLAUDE_CODE_BEDROCK_OPUS_MODEL` | `global.anthropic.claude-opus-5-5[1m]` |
| `CLAUDE_CODE_BEDROCK_SONNET_MODEL` | `global.anthropic.claude-sonnet-5-5[1m]` |
| `CLAUDE_CODE_BEDROCK_HAIKU_MODEL` | `global.anthropic.claude-haiku-5-5[1m]` |

> 内部で `CLAUDE_CODE_USE_BEDROCK=1` と上記モデルを `ANTHROPIC_DEFAULT_{OPUS,SONNET,HAIKU}_MODEL` に
> 渡して `claude` を起動する。Bedrock 連携の詳細は [AWS チートシート](aws-cheatsheet.md) の認証フロー（`aws-switch` / `aws-login`）も参照。

> 素の `claude`（サブスク）の既定は `settings.json` の `"model": "claude-opus-5-6"`（Opus 5.6）だが、
> `claude-bedrock` は `ANTHROPIC_MODEL` を export するのでそちらが優先され、Opus 5.5 のままになる。
> Bedrock の `global.anthropic.claude-opus-5-6` は推論プロファイルこそあるものの、呼ぶと
> `400 data retention mode 'default' is not available for this model` で拒否される（2026-12-22 時点。
> AWS アカウント側のデータ保持モードの設定が要る）。使えるようになったら `CLAUDE_CODE_BEDROCK_OPUS_MODEL`
> で試し、通れば既定を上げる。

### `codex-bedrock` のリージョンとモデル

`~/.codex/bedrock.config.toml`（`dot_codex/private_bedrock.config.toml`）に直接書く。既定は
`us-east-1` / `openai.gpt-6.2-sol`。**`openai.gpt-6.2-sol` が通るのは `us-east-1`** で、
`us-east-2` は `list-foundation-models` に載っているのに `bedrock-mantle` エンドポイントが
`404 The model 'openai.gpt-6.2-sol' does not exist` を返す（2026-12-22 時点）。
`openai.gpt-5.6-sol` は `us-east-1` / `us-east-2` の両方で通る。

`aws bedrock list-foundation-models` にモデルが載っていても mantle エンドポイントで使えるとは
限らないので、リージョンやモデルを変えるときは `bedrock-mantle.<region>.api.aws/openai/v1/responses`
へ実際に投げて 200 が返ることを確認する。

### 素の `~/.codex/config.toml` は初回だけ撒く

`dot_codex/create_config.toml` は `~/.codex/config.toml` が無いときに初期値を置くだけで、既にあれば
`.chezmoiignore` で内容もモードも管理から外す。codex が実行時に `projects` / `tui` などを追記し、
自分の決めたモードで書き直すため、chezmoi が何かを管理し続けると `chezmoi apply` のたびに
「.codex/config.toml has changed since chezmoi last wrote it?」と聞かれる。

> **経緯**: `create_` でもモードだけは管理され続ける。最初は `private_`（0600）を宣言していて、
> codex が 0644 で書き直すたびに差分になったので `private_` を外した。その後 codex が 0600 で
> 書き直すようになり逆向きの差分（`old mode 100600 / new mode 100644`）が出たため、モードを
> 追いかけるのをやめ、既存ファイルは丸ごと ignore するようにした。

### `codex-bedrock` が一時 `CODEX_HOME` を使う理由

Bedrock 設定を渡す経路に `--profile` は使えない。`--profile` は runtime コマンド専用で `codex app-server`
が受け取らないためだ（付けると許可コマンドの一覧を添えてエラーになる）。agmsg の monitor モードが有効な
プロジェクトでは `~/.agents/bin/codex`（shim）が対話起動を `codex-monitor.sh` へ流し、共有 app-server を
立てて TUI を `codex --remote ws://...` で繋ぐので、モデル解決と認証は app-server 側の設定で決まる。
`--profile bedrock` は TUI にしか効かず、表示だけ Bedrock provider になって実際はサブスク側で走り、
`The 'openai.gpt-5.6-sol' model is not supported when using Codex with a ChatGPT account.` になる。

`--profile` を環境変数で渡すこともできない。codex 0.149.0 に `--profile` 相当の環境変数は無く
（`CODEX_PROFILE` / `CODEX_CONFIG_PROFILE` は無視される）、旧 v1 の `profile = "..."` キーも
`legacy 'profile = "..."' config is no longer supported` で拒否される。

そこで `CODEX_HOME` を使う。これは環境変数なので子プロセスへ継承され、app-server にも同じ設定が乗る。
`codex-bedrock` はプロジェクトごとに `~/.cache/codex-bedrock/<sha1(プロジェクトパス)>`
（`$XDG_CACHE_HOME` があればその下）を用意し、そこへ:

- `config.toml` — 素の `~/.codex/config.toml` に `~/.codex/bedrock.config.toml` を被せて生成。MCP サーバ・
  フックの trust hash・`projects` の trust_level・サンドボックスの writable roots はそのまま引き継ぐ
- `AGENTS.md` / `hooks.json` / `skills/` — 実 home からコピー
- `sessions` — 実 home の `sessions` への symlink。agmsg の codex ドライバが rollout を
  `$HOME/.codex/sessions` に決め打ちで探すため、張らないと Bedrock セッションのトランスクリプトを見失う。
  リンク先の `~/.codex/sessions` は素の codex を起動したことがなければ無いので先に作る（dangling の
  ままだと codex の `sessions/<日付>` 作成が EEXIST になり `thread-store internal error: File exists`
  でトランスクリプトを書けない）
- `auth.json` — **置かない**。Bedrock は SigV4 認証なので不要で、一時領域に資格情報を撒かずに済む

`config.toml` を合成するとき、`hooks.state` のうち**グローバル `hooks.json` を指す信頼キーは一時 home の
パスへ付け替える**。信頼キーはフックファイルの絶対パスを含むので、付け替えないと `~/.codex/hooks.json`
（herdr の agent-state フック）が毎回「Hooks need review」で止まる。中身が変わっていればハッシュが合わず
従来どおり確認が出るので、信頼を素通しにしているわけではない。

置き場をホーム配下にしているのは、**codex が一時ディレクトリ配下の `CODEX_HOME` を「一時的なもの」と
みなし、PATH ヘルパー（`apply_patch` など）を作らない**ため。`$TMPDIR` に置くとこれらが効かない。

一時 home のパスは `pwd -P` で**シンボリックリンクを解決した形**にする。codex は信頼キーを解決後の絶対
パスで持つため、macOS の `/var` → `/private/var` のような表記違いがあるとキーが一致しない。

#### `config.toml` の合成

TOML はトップレベルキーを最初のテーブルヘッダより前にしか書けないので、両ファイルを「テーブル前」と
「テーブル以降」に割って組み直す。オーバレイで定義済みのトップレベルキー（`model`）は素の config 側から
落とす（重複キーは TOML のエラーになる）。読み込んで書き直すのではなく**行を並べ替える**ので、コメントと
codex 自身が書いた整形はそのまま残る。

割る位置は行の見た目では決められない。素の `config.toml` は codex が書き換えるファイルで、複数行配列や
複数行文字列の中に `[` で始まる行が来ることがあるからだ。実際、行ベースで判定した初版は次の入力で
`Cannot overwrite a value` の壊れた TOML を吐いた:

```toml
matrix = [
[1, 2],          # ← ここをテーブルヘッダと誤読する
]
model = "gpt-5.6-sol"   # ← 以降はテーブル部扱いになり、落とされない
```

そこで**位置決めを `tomllib` にさせている**。「先頭から N 行がパースできる」＝ N 行目は文の切れ目、という
性質を使い、切れ目でありかつ `[` で始まる行だけをテーブルヘッダと見なす。値の途中の行は prefix が
パースできないので自動的に除かれる。同じ性質でトップレベル部を文単位に割り、各文が定義したキーを
パース結果の差分から取る（キー名の正規表現も要らない）。最後に合成結果をもう一度パースし、オーバレイの
値がそのまま出ているかまで確かめてから書き出す。

`tomllib` は Python 3.11 以降の標準ライブラリ。macOS 同梱の `python3` は 3.9 なので、
共有の uv（`/opt/uv/bin`。揃っていない間は `run_after_35-uv-tools.sh.tmpl` がユーザ単位に入れる `~/.local/bin`）の `python3` が 3.11+ を確保する
（[uv チートシート](uv-cheatsheet.md#uv-管理の-python)）。合成に third-party パッケージは使わない
（オフラインで動かなくなるのを避けるため）。実 config で実測 15ms 程度。

#### 一時 home の回収と作り直し

回収も作り直しも起動時に行う（終了時ではないので、異常終了して残ったものも次の起動で片付く）。判断は
3 つの条件を組み合わせる:

- **参照している codex が居るか** — 生きている `codex` プロセスの `CODEX_HOME` を `ps eww` で集めて照合する。
  走っている codex の下で `config.toml` を書き換えると、codex が書き戻す実行時状態を壊す
- **用意してから 2 分（`FRESH_MIN`）以内か** — home を用意し終えてから codex がプロセス一覧に出るまでの窓を
  守る。この間の home は「誰も使っていない」ように見えるが、これから使われる
- **合成のもとが新しいか** — 素の `config.toml` か `bedrock.config.toml` が合成済みより新しいときだけ
  作り直す。毎回作り直すと、codex がその home に書いた信頼（プロジェクト・フックの trust）が起動のたびに
  失われ、そのつど確認を聞かれる

同時起動は `~/.cache/codex-bedrock/.lock` の `flock` で直列化する。無いと、並行起動した 2 つが揃って
「誰も使っていない」と判定し、同じ home を消して作り直し、一方の作りかけをもう一方が消してしまう。
作るときは別ディレクトリ（`.build.<pid>`）で組み立ててから rename するので、途中で失敗しても欠けたものが
home として残らない。

セッション履歴やスレッド DB は実 home と別になる（`sessions` だけ共有）。

### app-server の取り合いを防ぐ（`codex-appserver-evict`）

app-server は `$SKILL_DIR/run/codex-app-server.<sha1(プロジェクトパス)>` でキーされ、再利用の判定は
「pid 生存 / ポート応答 / コマンド名一致」だけで設定を見ていない。よって同じプロジェクトで素の codex と
Bedrock 版を混ぜると、先に起動した側の app-server を後から起動した側が黙って再利用する。**素の codex が
Bedrock 用 app-server を拾う向き**は課金先が変わるので特に厄介。

`codex-appserver-evict <期待する CODEX_HOME> [codex の引数...]` が起動直前にこれを潰す。`pgrep` と
プロセスの cwd（Linux は `/proc/<pid>/cwd`、mac は `lsof`）でそのプロジェクト（＝ cwd 一致）の
app-server を特定し、`ps eww` でその `CODEX_HOME` を読んで、期待と
違えば畳む。候補は `ps -o args=` で**argv がちょうど `codex app-server ...` の形か**まで確かめる。
`pgrep -f` はコマンドライン全体への部分一致なので、その文字列を含むだけの無関係なプロセス（このスクリプトを
探して走らせているシェル自身を含む）まで挙がり、cwd もプロジェクトと一致してしまうため。agmsg の run ディレクトリ名には依存せず codex 自身のプロセス署名だけを見ているので、agmsg 側の
命名が変わっても壊れない。`codex-wrapper`（素へ戻す側）と `codex-bedrock` の両方から呼ぶので、どちら向きの取り違えも防げる。

同じ種類（同じ `CODEX_HOME`）なら畳まないため、同一プロジェクトで codex-bedrock を並行起動しても
app-server を共有できる。逆に、種類をまたいで切り替えるときは**開いていた側のセッションが切れる**。

### agmsg spawn で Bedrock の codex をペインに出す

`codex-spawn <name>` を使う。herdr のペインの中から実行すること。`~/.config/zsh/no-codex-bedrock`
があるときは素の `spawn.sh` へ委譲するので、**手打ちの `codex` と spawn がマーカー 1 つで一緒に
切り替わる**。委譲する前に、起動先の配信モードが `monitor` でなければ `delivery.sh set monitor codex`
しておく（配信フック `.codex/hooks.json` は gitignore 済みで clone や worktree に付いてこず、無いと
bridge が上がらず依頼が届かない。冪等なので既に `monitor` なら何もしない）。

チームは `--team` が無ければ `whoami.sh` から解決するが、採用するのは `agent=` / `multiple=`（この
プロジェクト自身の登録）のときだけ。`suggest=` / `not_joined=`（未参加）では止まる——`suggest=` の
`teams=` は他プロジェクトの登録からの提案で、それを使うと別リポジトリのチームへ codex を join
させてしまうため。先に cwd で `/agmsg` から join する
（[agmsg-cheatsheet.md](agmsg-cheatsheet.md#チームへの参加プロジェクトごとに一度)）。

```sh
codex-spawn reviewer
#   → spawned codex 'reviewer' (team dotfiles) in herdr pane wQ:p7
#       CODEX_HOME  /Users/<user>/.cache/codex-bedrock/<sha1>
#       AWS_PROFILE <bedrock 用プロファイル>
```

送信・確認・片付けは素の agmsg と同じ（`delivery.sh status` → `send.sh` →
`despawn.sh ... --force`）。手順の全体は [~/.claude/CLAUDE.md](../private_dot_claude/modify_CLAUDE.md)
の「codex にレビューを依頼するときの手順」にある。

**seat（役 → codex スレッド）は `codex-spawn` が書く。** マーカーの有無によらず、spawn のあと
app-server にロード中のスレッドを見て、「spawn 開始より後に作られ、どの役の seat にもなっていない
スレッド」がちょうど 1 つになったらそれを `run/role-session.<team>__<name>` に記録する
（`CODEX_THREAD_ID=<id> codex-record-session.sh <team> <name> <project>`）。codex のスレッド id は
UUIDv7 で作成時刻を含むので、旧スレッドは時刻で、他の役のスレッドは seat で除ける。候補が複数
見える間は待つ（codex は起動直後にスレッド名を付ける短命なスレッドを数秒だけ載せる）。成功すると
`codex-spawn: seat を記録した: <team>/<name> → <id>` と出る。

monitor モードの bridge は seat に書かれたスレッドへ配信する。seat は codex 自身が actas の中で
`codex-record-session.sh <team> <name>` を実行して書く建前だが、その実行は codex（モデル）任せで、
引数を落として実行すると何も記録せず黙って成功する。seat が前回のスレッドを指したままだと bridge は
そちらを app-server に resume して配信し、依頼は誰も見ていない旧スレッドで処理される（ペインの
codex には何も届かず、返信だけが旧スレッドから来ることもある）。spawn 側で書くのはそのため。
`codex-spawn` が seat を記録できなかったと警告したときは、ペインの codex が動き出してから
`delivery.sh status codex "$(pwd)"` で `alive` を確認し、seat の `session=` がペインの
スレッドと違えば上のコマンドで手で記録する（スレッド id は `~/.codex/sessions/<日付>/` の
最新 rollout のファイル名にある）。

素の `spawn.sh codex <name>` だけでは Bedrock にならない。TUI が共有 app-server へ `--remote` で繋がる
以上、`CODEX_HOME` を Bedrock 用の一時 home へ向けるしかないが、spawn.sh 側にその隙が無い:

- spawn.sh の herdr driver は `herdr pane split` を **`--env` 無しで**呼び、herdr は分割元ペインの
  env も `herdr` を呼んだプロセスの env も新しいペインへ継承しない（実測）
- マニフェスト（`drivers/types/codex/type.conf`）の `cli=codex` は固定で差し替えられない
- codex に `--profile` 相当の環境変数は無い

そこで env をペインへ運ぶのではなく、**本体の解決点で付ける**。boot script は agmsg のシム
（`~/.agents/bin/codex`）→ `codex-monitor.sh` と進み、monitor は「PATH 上でシムでない最初の `codex`」を
本体として app-server と TUI を起動する。その位置（シムの後ろ、`~/.local/bin` の前。
`~/.config/shell/env.sh` の `_path_add`）に PATH ラッパー `~/.local/libexec/codex-dispatch/codex` を
置き、マーカーが無ければ `codex-bedrock --print-home` の一時 home を `CODEX_HOME` に載せて本体を exec
させる。`CODEX_HOME` が設定済み（`codex-bedrock` から来た判定済みの経路や、Bedrock 版 app-server の子）
なら判定せず本体を exec するので、二重に判定したりループしたりしない。

`codex-spawn` が Bedrock 経路でやっていることは 5 つ:

1. `aws-auth-ensure` で Bedrock 用プロファイルの認証を済ませる（未認証ならここでログインし、
   通らなければ spawn しない）
2. `codex-bedrock --print-home` で一時 home を用意（codex は起動しない）
3. 一時 home の `config.toml` にこのプロジェクトの `trust_level = "trusted"` を書く
4. `codex-appserver-evict` で食い違う app-server を畳む（app-server の cwd は Linux では
   `/proc/<pid>/cwd`、mac では `lsof` で読む）
5. `spawn.sh codex <name> --split h|v` へ委譲し（`--direction right|down` を写す）、seat を記録する
   （上述。マーカー有りの経路と同じ）

1 が要るのは、PATH ラッパーが認証確認をしないため。app-server は monitor がバックグラウンドで
起動するので対話できず、未認証のままだと立ち上がった TUI の中へ `credential_process`（`aws-login`）が
ログイン URL を描いて画面が崩れる。ラッパーが `AWS_LOGIN_NO_INTERACTIVE=1` を撒くのは、走行中に
期限が切れたときも同じ理由（代わりに herdr のタブへ委譲される）。

3 は agmsg の配信フックのため。codex はプロジェクトを信頼するまでプロジェクトローカルの config /
hooks / exec policy を読まないので、`.codex/hooks.json` が効かない。書くのは揮発する一時 home の
`config.toml` だけで、素の `~/.codex/config.toml` には触らない（信頼するのは agmsg が立ち上げた
この codex に限る）。一時 home を作り直した直後や、そのプロジェクトで初めて配信フックを置いた
直後は、codex が一度だけフックの確認（`Hooks need review`）を出す。`Trust all and continue` を選ぶまで
TUI はスレッドを開かないので、seat の記録もそこで待つ（最長 90 秒。過ぎたら警告を出して終わり、
`delivery.sh status` で `alive` を確かめる）。

`spawn.sh` へ渡す `TMPDIR` は `${XDG_RUNTIME_DIR:-~/.cache/agmsg}` に向ける。`spawn.sh` が boot script を
`${TMPDIR:-/tmp}/agmsg-spawn` という固定名のディレクトリに置くため。共有ホストでは最初に spawn した
人の所有になり、他のユーザが `mktemp` の permission denied で止まる。この `TMPDIR` は boot script の
置き場にだけ効き、ペインの codex には届かない。

placement レコード（`despawn --force` が読む）は herdr driver が書くので、`codex-spawn` は触らない。

> **経緯**: agmsg 1.3.0（terminal driver v1、2026-09-14）より前は、`codex-spawn` が
> `herdr pane split --env CODEX_HOME=...` で env 付きのペインを自分で作り、
> `spawn.sh ... --terminal "herdr pane run <pane> {cmd}"` で「そのペインで boot script を走らせろ」と
> だけ指示し、placement レコードも自前で書いていた（`HERDR_ENV` / `HERDR_PANE_ID` を落として
> herdr パスより `--terminal` テンプレートを勝たせる細工つき）。1.3.0 で `{cmd}` テンプレートは
> plain driver の担当になり、起動したウィンドウの witness として macOS の iTerm / Terminal
> （`/dev/ttysN`）しか受け付けなくなったため、Linux の herdr では
> `plain: spawned window returned an unsupported emulator or tty` で失敗するようになった。
> herdr driver に env を渡す口も無いので、env をペインへ運ぶ設計をやめ、本体の解決点に
> PATH ラッパーを置く形へ移した（2026-09-16）。

> **経緯**: 以前は codex の AWS プロファイルを `dot_codex/private_bedrock.config.toml` に
> `profile = "<profile>"` とハードコードし、`claude-bedrock` は `aws-switch` で選んだ
> `AWS_PROFILE` を流用（未設定ならエラー停止）していた。その後、両者を専用環境変数
> `{CODEX,CLAUDE_CODE}_BEDROCK_AWS_PROFILE` で切り替える方式に統一し、codex 側は
> config から `profile` を削除して `AWS_PROFILE` 経由に一本化した。あわせて claude 側の上書き変数を
> `CLAUDE_BEDROCK_*` から公式 `CLAUDE_CODE_*` に揃えるため `CLAUDE_CODE_BEDROCK_*` へ改名した。

> **経緯**: codex 側の Bedrock 切り替えは当初 `codex --profile bedrock` を呼ぶ zsh 関数だった。agmsg の
> monitor モードでは app-server が `--profile` を受け取らないため Bedrock 設定が乗らず、TUI の表示だけ
> Bedrock provider になって実際はサブスクで走る（`... is not supported when using Codex with a ChatGPT
> account.`）。いったん `AGMSG_CODEX_SHIM_DISABLE=1` で shim ごと迂回したが、それだと Bedrock セッション中に
> agmsg のリアルタイム受信が切れる。そこで一時 `CODEX_HOME` 方式へ移し、関数を `~/.local/bin/codex-bedrock`
> スクリプトに格上げしたうえで、app-server の取り合いを `codex-appserver-evict` で塞いだ。
>
> リージョンも当初 `us-west-2` だったが、`openai.gpt-5.6-sol` が 404 になるため `us-east-1` へ移し、
> その後 work 側の dotfiles と揃えて `us-east-2` にした。2026-12-22 に既定モデルを `openai.gpt-6.2-sol` へ上げた際、
> `us-east-2` では mantle が 404 を返したため再び `us-east-1` にした（work 側とはここでずれる）。

---

## キーバインド

| キー | 動作 |
| --- | --- |
| `Tab` | 1 回目で一意に決まるところまで補完して候補一覧を表示。2 回目以降は一覧の選択が動き、行のテキストも同時に置き換わる |
| `Enter`（一覧表示中） | 選択中の候補で確定（実行はもう一度 `Enter`） |
| `↑` `↓` `←` `→`（一覧表示中） | 選択を移動 |
| `C-g`（一覧表示中） | 選択を取り消して `Tab` を押す前の行へ戻す |
| `**` + `Tab` | fzf でファイル/ディレクトリを絞り込んで挿入（`fzf --zsh`） |
| `C-]` | `peco-src`: ghq リポジトリを peco で絞り込んで移動 |
| `Home` | 行頭へ |
| `End` | 行末へ |
| `Delete` | カーソル位置の文字を削除 |
| `C-r` | fzf 履歴検索（`fzf --zsh`） |
| `C-t` | fzf でファイル/ディレクトリをコマンドラインへ挿入 |
| `M-c` | fzf でサブディレクトリへ `cd` |

`Tab` は zsh 標準の menu selection（`zstyle ':completion:*' menu select`）に一本化してある。1 回目の `Tab` で
候補の共通接頭辞まで挿入して一覧を出し（`AUTO_LIST` + `unsetopt LIST_AMBIGUOUS`）、2 回目からは `AUTO_MENU` が
一覧の選択を動かす。**一覧のハイライトと行のテキストは常に同じものを指す**ので、見えている候補が
そのまま入る。`bindkey` で `Tab` に何かを割り当てることはしていない。

候補は補完システムのタグごとにグループへ分かれて並ぶ（`group-name ''`）。ヒストリは混ぜていない
（履歴からの検索は `C-r`）。

`**<Tab>` 補完と `C-r` / `C-t` / `M-c` は **fzf**（aqua 管理、`fzf --zsh`）のもので、`Tab` は fzf の
`fzf-completion` を経由して素の補完へ落ちる。

---

## 補完・ヒストリの挙動（抜粋）

| 設定 | 内容 |
| --- | --- |
| 大文字小文字 | 区別せず補完（`m:{a-z}={A-Z}`） |
| メニュー補完 | zsh 標準の menu selection。1 回目の `Tab` で共通接頭辞＋一覧、2 回目以降で選択が巡回 |
| ヒストリ | 100 万件保存、セッション間で共有（`SHARE_HISTORY`）、重複除去 |
| スペル訂正 | 無効（`CORRECT` off） |
| ベル | 鳴らさない（`NO_BEEP`） |

---

## aqua（CLI の管理）

CLI は aqua（`dot_config/aquaproj-aqua/aqua.yaml`）で宣言的に管理する。darwin / linux では実体を
マシンで 1 つの共有ストア `/opt/aquaproj-aqua`（`pkgs` / `bin` / `config`）に置き、版は全ユーザで同じになる。
仕組み・sudo・掃除・戻し方は [shared-store-cheatsheet.md](shared-store-cheatsheet.md)。

| 項目 | 内容 |
| --- | --- |
| install する人 | apply が食い違いを見つけたときの root だけ（`bootstrap/20-shared-aqua.sh`）。ユーザは install しない |
| `AQUA_ROOT_DIR` | ホーム（`~/.local/share/aquaproj-aqua`）のまま。`pkgs` / `bin` は `run_after_20-aqua-verify` が `/opt/aquaproj-aqua/{pkgs,bin}` への symlink にする |
| `AQUA_GLOBAL_CONFIG` / `AQUA_POLICY_CONFIG` | 共有側があれば `/opt/aquaproj-aqua/config/{aqua.yaml,aqua-policy.yaml}`。`AQUA_DISABLE_LAZY_INSTALL=true` も付く |
| 共有側が使えない（sudo を通していない）とき | 従来どおり `~/.config/aquaproj-aqua/` の設定を使い、`run_after_20-aqua-verify` がホームへ `aqua policy allow` と `aqua install -a` を行う（設定が変わったときだけ。`~/.cache/dotfiles/aqua-user.key` に設定のハッシュを置く） |
| 判定の条件 | `/opt/aquaproj-aqua/config/aqua.yaml` と `/opt/dotfiles-shared/keys/20`（揃え終えた印）が在り、かつホームの `pkgs` が symlink（`.chezmoitemplates/aqua-shared-env`。env.sh と provisioning スクリプトが共通で使う） |
| gh の認証 | 共有側の更新は呼び出したユーザの `gh auth token` で検証する。未認証なら apply が `gh auth login` を案内する（待たない） |

sudo を通さなかったマシンでは、ホームの aqua はこれまでどおりユーザ単位で入る。後から sudo が通って共有側が揃うと、
ホームの `pkgs` / `bin` は共有側への symlink に切り替わる（元の実体は `.old.<時刻>` に退避され、動いていなければ消える）。

---

## macOS のパッケージ管理

aqua に無いシステムツール（GNU userland / zsh / tmux / git / ffmpeg など）と GUI アプリ・フォントは、
Mac のアーキテクチャで入れ方を分けている。実体は `.chezmoiscripts/run_onchange_before_10-install-packages.sh.tmpl`。

| | Apple Silicon（arm64） | Intel（amd64） |
| --- | --- | --- |
| パッケージマネージャ | Homebrew（`/opt/homebrew`） | MacPorts（`/opt/local`） |
| システムツール | `FORMULAE`（brew formula） | `PORTS`（port） |
| GNU 版コマンドの PATH | formula ごとの `opt/<pkg>/libexec/gnubin` | `/opt/local/libexec/gnubin` にまとまっている |
| aqua 本体 | brew formula | `~/.local/bin/aqua`（Linux と同じく単一バイナリ） |
| GUI アプリ・フォント | `CASKS`（brew cask） | 配布元から直接（下表） |
| adb / fastboot | cask `android-platform-tools` | port `android-platform-tools` |

Ghostty はどちらのアーキテクチャでも手動で入れる運用で、スクリプトでは扱わない。

Apple Silicon の Homebrew は、複数ユーザで使えるようグループ `brew` で共有する（`/opt/homebrew` に g+w と
setgid を付ける）。仕組み・再ログインが要ること・戻し方は [multi-user-cheatsheet](multi-user-cheatsheet.md#homebrewapple-silicon-の共有)。

MacPorts は初回に GitHub の最新リリースから macOS のバージョンに合う pkg（`MacPorts-<ver>-15-Sequoia.pkg`
など）を選んで入れる。pkg もポートのビルドも Xcode Command Line Tools を前提にしているので、未導入なら
インストーラを起動してスクリプトを止める。完了後に `chezmoi apply` をもう一度実行する。ポートの導入と
MacPorts の pkg のインストールは `sudo` を使う。

### Homebrew と MacPorts で名前が違うもの

| Homebrew | MacPorts |
| --- | --- |
| `gnu-sed` | `gsed` |
| `gnu-tar` | `gnutar` |
| `sqlite` | `sqlite3` |
| `aqua` | （無い。`~/.local/bin` に直接置く） |
| cask `android-platform-tools` | `android-platform-tools` |

MacPorts の GNU userland は `gsed` / `gtar` / `gls` のように g 接頭辞付きで入り、接頭辞なしの別名が
`/opt/local/libexec/gnubin`（man は `gnubin/man`）に並ぶ。`env.sh` はここを PATH / MANPATH の先頭に
置くので、`sed` / `tar` / `ls` は GNU 版になる。

### Intel で配布元から直接入れるもの

MacPorts には cask に当たる仕組みが無いので、フォントはスクリプトが直接ダウンロードして入れる。
版はスクリプト内の `*_VERSION` に固定してあり、直前の `# renovate:` コメントを見て Renovate が更新 PR を
出す（`.github/renovate.json` の `customManagers`）。版が上がるとスクリプトが再実行され、入っている版と
違うものだけ入れ直す。

| 対象 | 入手元 | 入れ先 |
| --- | --- | --- |
| Symbols Nerd Font | `ryanoasis/nerd-fonts` の `NerdFontsSymbolsOnly.zip` | `~/Library/Fonts` |
| PlemolJP | `yuru7/PlemolJP` の `PlemolJP_v<ver>.zip` | `~/Library/Fonts` |

入っている版は `~/.local/state/macos-fonts/<名前>` に書いた版で判定する。

### Rust の共有 toolchain

toolchain は root が `/opt/rustup` に 1 つだけ置く（`bootstrap/25-shared-rust.sh`。版は `RUST_VERSION` で固定、Renovate が上げる）。プロキシ（`cargo` / `rustc` / `rustup` など）は `/opt/cargo/bin`。構成と操作は [shared-store-cheatsheet.md](shared-store-cheatsheet.md#rust-の-toolchainbootstrap25-shared-rustsh)。

- **既定の toolchain の解決**: root が書く `/opt/rustup/settings.toml` の `default_toolchain` から解決する。ユーザ側で `RUSTUP_TOOLCHAIN` を設定する必要は無い（`rustup default` / `rustc --version` は固定の版を指す）。
- **制限**: `RUSTUP_HOME` が読み取り専用なので、プロジェクトの `rust-toolchain.toml` が共有側に無い toolchain（別の版・`nightly`・追加の `targets`/`components`）を求めても、`rustup` はその場で入れられず `could not create temp file ... /opt/rustup/tmp/...: Permission denied` で失敗する。固定の版と同じ `channel` なら動く。
- **回避策**: そのプロジェクトだけ、書ける場所を `RUSTUP_HOME` にする。`.envrc` に `export RUSTUP_HOME="$HOME/.local/share/rustup-project"` と書く（direnv）。この `RUSTUP_HOME` では `rustup` が必要な toolchain を自動で入れる。全ユーザに必要なら `bootstrap/25-shared-rust.sh` の `RUST_VERSION` / `RUST_COMPONENTS`（追加の `targets` は `rustup target add` を足す）を直して共有側に入れる。
- **ホームの掃除**: 共有側が揃うと `run_after_32` が `~/.local/share/rustup` と、`~/.local/share/cargo/bin` のうち `rustup` と同じファイル（ハードリンク）のプロキシだけを消す。`cargo install` したもの（`cargo-foo` など）は残る。動いている rustc / cargo / rust-analyzer があれば、何も消さず次の apply に回す。初めて揃った apply のあとは新しいシェルを開く（`env.sh` が `RUSTUP_HOME` と PATH を変えるのは新しいシェルから）。
- **揃っていない間**（sudo を使えなかったなど）は、共有側と同じ版を各ユーザの `RUSTUP_HOME` に入れる。`~/.cache/dotfiles/rust-user.key` のマーカーは成功したときだけ進める。ホームのものは消さない。

経緯: 以前は `run_onchange_after_32-rust-default.sh.tmpl` が各ユーザのホームに `stable` を入れていた（`aqua.yaml` が変わったときだけ再実行）。共有ストア導入で、版を `RUST_VERSION` に固定して root が 1 つだけ置く形へ移し、毎回実行（`run_after`）のホーム側の掃除に置き換えた。

### Intel でソースからビルドするもの（sheldon）

sheldon は Intel Mac 向けのバイナリを配布しておらず（0.8.0 以降は `aarch64-apple-darwin` のみ）、
aqua registry も `darwin/arm64` しか対象にしないので、`aqua install` では入らない。そこで Intel Mac だけ
`run_onchange_after_33-sheldon-intel-mac.sh.tmpl` が `cargo install --locked sheldon` でビルドし、
`$CARGO_HOME/bin`（PATH で aqua の bin より前）に置く。版は `aqua.yaml` の `rossmacarthur/sheldon@` の
ピンから読むので、Renovate が aqua.yaml を上げると同じ版でビルドし直す。cargo は `32-rust-default`（共有側は `bootstrap/25-shared-rust.sh`）が用意する。共有の Rust が揃っていれば、このスクリプトも `RUSTUP_HOME=/opt/rustup` と `/opt/cargo/bin` を使う。

sheldon が無いと `30-plugins` で compinit / bashcompinit が走らず、シェル起動時に
`40-tools.zsh: command not found: complete` や `kubectl.zsh: command not found: compdef` が出る。
その場合は `command -v sheldon` を確かめ、無ければ `chezmoi apply` を再実行する。

### Apple Silicon の sheldon と Homebrew の openssl

sheldon の `aarch64-apple-darwin` の配布バイナリは、Homebrew の openssl を動的リンクしている
（0.8.6 は `/opt/homebrew/opt/openssl@4/lib/libssl.4.dylib`）。そのため Homebrew の formula 一覧に
`openssl@4` を入れてある。無いとシェル起動時に `dyld: Library not loaded: .../openssl@4/...` が出て
sheldon が起動せず、上と同じ `complete` / `compdef` の command not found が続く。

Renovate が sheldon を上げた後に同じ dyld エラーが出たら、`otool -L "$(command -v sheldon)"` で
リンク先の openssl の版を見て、formula 一覧の `openssl@N` を合わせる。

経緯: 0.8.5 までは `openssl@3` にリンクしており、他の formula の依存でたまたま入っていたので表に出なかった。
0.8.6（2026-12 の Renovate PR #147）で `openssl@4` に変わり、Apple Silicon でシェル起動時に失敗した。

### 注意

- **Intel Mac に Homebrew と MacPorts を同居させない。** Intel 版の Homebrew は `/usr/local` に入り、
  MacPorts はソースからビルドするときに `/usr/local` のライブラリやヘッダを拾ってしまう。
- MacPorts の pkg はインストール時に `~/.zprofile` へ `/opt/local/bin` を足すことがある。PATH は
  `env.sh` が通すので、足されても重複は `typeset -U` で消える。

### 経緯

- 2026-09 の Homebrew 7.0.0 で、Intel Mac（x86_64）が Tier 3 に下がった。Intel 向けの bottle を作る CI が
  止まり、formula が更新されるたびにソースビルドになる（特に ffmpeg が重い）。2027-09 には Intel 対応の
  コード自体が削除される予定で、Homebrew 自身も Intel の利用者には MacPorts を案内している。
- そのため Intel Mac は MacPorts へ移し、Apple Silicon は Homebrew のまま残した。それ以前は両方とも
  Homebrew で、Intel は `/usr/local` を prefix にしていた。
- 移行直後、Intel Mac では sheldon が入らず（上記）compinit が走らなくなっていたため、cargo で
  ビルドするスクリプトを足した。

---

## シェルの役割分担

ログインシェルは **zsh のまま**。一方 Claude Code の Bash ツールは
`CLAUDE_CODE_SHELL=/bin/bash`（`~/.claude/settings.json` の `env`。ソースは
`private_dot_claude/modify_settings.json.tmpl`）により **常に bash** で走る。同じマシンで
2 つのシェルが動くため、設定を「両シェルが見る共通の土台」と「zsh 専用の対話部分」に分けている。

### 全体像

```
                    ~/.config/shell/env.sh        ← POSIX sh。両シェルの唯一の env 源
                       ↑ source          ↑ source
                   ~/.zshenv           ~/.bashrc
                （zsh 固有のみ）          + aliases.sh
                       ↓                 + direnv hook bash / fnm env
   ~/.zshrc → rc.d/*.zsh                ~/.bash_profile
   （対話専用。bash へは持っていかない）   ├ 対話 → exec zsh -l（今までどおり）
                                          └ 非対話 → . ~/.bashrc（Claude の経路）
```

`~/.config/shell/env.sh` の実体は chezmoi テンプレート（`dot_config/shell/env.sh.tmpl`）。
macOS のパッケージの置き場所がアーキテクチャで変わる（Apple Silicon は Homebrew の `/opt/homebrew`、
Intel は MacPorts の `/opt/local`）ためテンプレートにしてある。

### なぜ Claude は bash なのか

Claude が bash の手癖でコマンドを書き、それが zsh で実行されると、エラーにならないまま
挙動だけが変わる事故が起きる。手元で実測した差分は以下（`zsh -f` と `bash --norc`）。

| # | 差分 | bash | zsh |
| --- | --- | --- | --- |
| 1 | マッチ 0 件の glob | パターンが literal で渡る（`ls` がエラー） | `no matches found` でコマンド自体を実行しない |
| 2 | `$VAR` の単語分割 | 分割する（3 引数） | 分割しない（1 引数） |
| 3 | 配列の添字 | 0 始まり | 1 始まり（`${arr[0]}` が空） |
| 4 | `echo "a\tb"` | `\t` のまま | 実タブに解釈 |
| 5 | `echo x \| read v` | `v` は空 | `v=x`（パイプの最終要素が現在のシェルで走る） |

2 と 3 は「エラーにならず、意図と違う対象に対して成功する」型なので特に気づきにくい。
1 は `NULL_GLOB` を[既定から外した](#既定から外さないオプション)ことで「黙って引数が消える」
から「その場で止まる」に変わったが、bash とは依然として違う。

### どこに何を書くか

| 書きたいもの | 置き場所 |
| --- | --- |
| 環境変数 / PATH | `~/.config/shell/env.sh`（ソースは `dot_config/shell/env.sh.tmpl`） |
| 両シェル共通の alias | `~/.config/shell/aliases.sh` |
| 両シェル共通の振る舞いが要るもの | まず `~/.local/bin/` のスクリプト化を検討する |
| 補完 / prompt / キーバインド / ZLE | `~/.config/zsh/rc.d/` |

`~/.local/bin/` のスクリプトにするのは、VS Code / Kiro 拡張の spawn や agmsg の `spawn.sh` の
ようにシェルの rc を経由しない起動経路にも届かせるため（`mo` / `claude-bedrock` /
`codex-bedrock` が該当）。

### env.sh の触ってはいけない不変条件

- **`MANPATH` / `INFOPATH` の末尾の空要素（コロン）を壊さない。** man と GNU info はパス中の
  空要素を「ここに組み込みの既定を挿入する」という意味で扱うため、これが無いと自前のパスで
  既定がまるごと置き換わり、`man ls` のような標準マニュアルが引けなくなる。`env.sh` は
  最後にまとめて末尾コロンを足す（先に `MANPATH=":"` を代入する形は zsh の
  `typeset -U manpath` に潰されるので不可）。
- **`LD_LIBRARY_PATH` / `LIBRARY_PATH` / `PKG_CONFIG_PATH` / `C_INCLUDE_PATH` /
  `CPLUS_INCLUDE_PATH` には逆に空要素を足さない。** 動的リンカ・プリプロセッサ・pkg-config に
  とって空要素は「カレントディレクトリ」を意味し、意図せずカレントのライブラリ/ヘッダを拾う
  経路ができる。`MANPATH` に揃えて対称化したくなっても、この 5 つには足さない。
- **PATH への追加は `_path_add`（move-to-front）を使う。** `~/.zshenv` が先に走らせる
  `path_helper` が `/etc/paths.d` 由来の `/opt/homebrew/bin` を PATH の**後方**へ入れるため、
  「既出なら何もしない」実装だと Homebrew のコマンドが `/usr/bin` より後ろに残り、`git` などが
  macOS 同梱の版に解決されてしまう。`_prepend`（既出なら何もしない）は空要素の意味を持つ
  `MANPATH` / `INFOPATH` 側で使う。

### 禁止事項

- `~/.bashrc`（`dot_bashrc`）に `shopt -s nullglob` を書かない。`IFS` を変えない。
  上の 1 番の事故を bash 側へ持ち込むことになる。
- `~/.config/shell/*.sh` は **POSIX sh** で書く。`[[ ]]` / 配列 / `local` は bash・zsh 拡張で、
  `sh` として source されると構文エラーになる。

---

## 既定から外さないオプション

`00-options.zsh` に置いてよいのは「表示・補完・履歴」だけで、**コマンドの引数や意味を
変えるオプションは置かない**。zsh の既定から外すと、bash の書き方で書かれたコマンドが
黙って違う対象に対して成功する。過去にここで on にしていたが、事故のもとなので外した
（zsh の既定はすべて off）。

| オプション | 実測した影響 |
| --- | --- |
| `NULL_GLOB` | マッチ 0 件で引数ごと消える → `grep p *.md` が stdin でハングする |
| `BRACE_CCL` | `{json}` が `j n o s` の 4 引数に化ける |
| `MARK_DIRS` | glob 結果が `sub` → `sub/`（rsync は末尾の / で意味が変わる） |
| `MAGIC_EQUAL_SUBST` | `--out=~/x` が `--out=/home/you/x` に展開される |
| `NUMERIC_GLOB_SORT` | glob の並びが f1,f10,f2 → f1,f2,f10 に変わる |

あわせて、対話時の安全網を消していた `AUTO_RESUME` / `RM_STAR_SILENT` と、`cd -` の意味を
変える `AUTO_PUSHD` / `PUSHD_IGNORE_DUPS`、`!` を履歴展開する `HIST_EXPAND` も外した。
実際の端末の `TERM` を無条件に上書きしていた `export TERM=xterm-256color`（ghostty 側で
`term = xterm-256color` を設定済みなので二重）と、zsh では効かない bash 変数
`HISTTIMEFORMAT`（書式も誤り）も削除済み。

### `/etc/profile.d` の読み込み（`10-path.zsh`）

`/etc/profile.d/*.sh` は sh 向けのサードパーティスクリプト群。zsh は既定の `NOMATCH` により
マッチ 0 件の glob をエラーにするため、そのまま source すると失敗するものがある
（`debuginfod.sh` が実例）。`10-path.zsh` は `emulate -L sh` を関数内だけに閉じて sh 意味論に
切り替え、その中で source することでこれを避けている。

**`NULL_GLOB` を外すまでは、この非互換は `NULL_GLOB`（マッチ 0 件で引数ごと消える）の副作用で
偶然隠れており、気づかれていなかった。** `NULL_GLOB` を既定から外したことでこの非互換が
露出したため、sh 意味論での実行に切り替えた。

---

## 連携ツール（自動初期化）

インストールされていれば `.zshrc` が自動で初期化する。

| ツール | 役割 |
| --- | --- |
| `starship` | プロンプト |
| `direnv` | ディレクトリ単位の環境変数 |
| `fnm` | Node バージョン管理（`--use-on-cd`、nvim/mason が node を発見できるよう初期化） |
| `tenv` | Terraform/OpenTofu バージョン管理（`TENV_AUTO_INSTALL=false`。無い版は取得しない） |
| gcloud / aws / kubectl | 各 CLI の補完 |
| gh / uv / rg / fd / fnm / aqua / starship / tenv | zsh ネイティブ補完。aqua 更新時に chezmoi が `~/.local/share/zsh/site-functions/_<name>` を生成 |

> 補完の内訳: `gh`/`uv`/`rg`/`fd`/`fnm`/`aqua`/`starship`/`tenv` は fpath へ事前生成、
> `terraform`/`aws` は bash 動的補完（`complete -C`）、`fzf`/`gcloud`/`kubectl` は source 方式。

> CLI ツール自体は **aqua**（`dot_config/aquaproj-aqua/aqua.yaml`）で宣言的に管理。

### SSH エージェント（`25-ssh-agent.zsh`）

対話シェル起動時に SSH エージェントを用意する（`$SSH_CONNECTION` が無いローカルシェルが対象）。
プラグインを clone する `30-plugins`（sheldon）より前に走らせるため、番号は `25`。

| 条件 | 挙動 |
| --- | --- |
| `~/.1password/agent.sock` がある | 1Password の SSH エージェントを使う（`SSH_AUTH_SOCK` をそこへ向ける） |
| 使える agent が既にある（forward された agent 等、`ssh-add -l` が成功） | そのまま利用（上書きしない） |
| どちらも無い（開発サーバ等） | 通常の `ssh-agent` を常駐起動し既定鍵（`~/.ssh/id_ed25519` 等）を `ssh-add`。socket は `${XDG_RUNTIME_DIR:-$HOME}/.ssh-agent.env` に保存して以降のシェルで再利用（多重起動しない） |

> **初回ログインで sheldon のプラグイン clone が `Auth(-16)` で落ちる時**もこれが原因。
> `dot_gitconfig.tmpl` の `insteadOf` が https を SSH へ書き換えるため、agent が無いと
> clone できない。`25-ssh-agent` が `30-plugins` より前に走ることで解決している。

> **gitui の push が `bad credentials` で失敗する時**はこれが原因。gitui は libgit2 経由で
> SSH 鍵を **agent 経由でしか使えず**、鍵ファイルを直読みしない。上記フォールバックで
> agent に鍵が載るので、**新しいシェルを開いて**（または `exec zsh`）から gitui を起動すれば通る。
> 詳細は [git 差分レビュー チートシート](git-diff-cheatsheet.md#push-が-bad-credentials-で失敗する)。
