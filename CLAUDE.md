# CLAUDE.md

このリポジトリは [chezmoi](https://www.chezmoi.io/) で管理される dotfiles。

## リポジトリの約束

- ソースファイル名は chezmoi 命名規則に従う: `dot_` → `.`、`private_` → 権限制限、
  `.tmpl` → テンプレート展開。**ホームの `~/.zshrc` ではなくソースの `dot_zshrc` を編集する。**
- ホームへ展開したくないファイルは `.chezmoiignore` に追加する（`README.md` / `CLAUDE.md` / `docs` は展開対象外）。
- CLI ツールは [aqua](https://aquaproj.github.io/)（`dot_config/aquaproj-aqua/aqua.yaml`）で宣言的に管理。
  パッケージを追加するときは末尾に並べず、**用途に合った既存グループ**（言語ランタイム /
  git / shell / editor / secrets / cloud / network / local registry など、
  `# --- ... ---` のコメント区切り）に挿入する。合うグループが無ければ新しいグループ区切りを
  作る。バージョンは `aqua g <pkg>` で確認したものをピンする。

## コメントとドキュメントの棲み分け（重要）

コードのコメントと `docs/` のドキュメントは役割を分ける。

- **コード内コメント**は、**いま書かれているコードを現在形で説明する**。その設定・処理が
  「何をするか / なぜそうしているか（現在の理由）」に限る。**過去の経緯は書かない**：
  「以前は〜だった」「〜へ移行した」「かつて〜していた」「過去に〜で失敗した」「廃止した
  旧方式」などは、コメントから除く。将来のための注意（「〜が再発したら〜する」等）は
  現在の判断として簡潔に残してよい。
- **過去の経緯・変更履歴・移行の記録**は、**`docs/` の該当チートシートに残す**（失わない）。
  設計変更の背景をコードから消すときは、対応する docs に経緯が書かれているか確認し、
  無ければ docs 側に移す。

判定の目安: 日本語の「〜だった窓」「〜していたウィンドウ」のように*現在の対象*を指す表現、
「レガシーキー入力へ戻す」のような*現在の動作説明*は経緯ではない（そのまま残す）。

## チートシートを最新に保つ（重要）

`docs/` 配下に各ツールのチートシートがある。**対応する設定を変更したら、同じ作業の中で
チートシートも必ず更新すること**（キーバインドの追加・変更・削除、起動方法やコマンドの
変更、挙動が変わる設定など）。設定とドキュメントを乖離させない。

| 設定ファイル | 更新するチートシート |
| --- | --- |
| `dot_config/nvim/**` | `docs/nvim-cheatsheet.md` |
| `dot_tmux.conf` | `docs/tmux-cheatsheet.md` |
| `dot_config/herdr/config.toml` / `dot_config/yazi/*` / `dot_local/bin/executable_herdr-edit` / `executable_herdr-here` / `executable_herdr-code`（VS Code で開く。portfwd 側は下の行） / `.chezmoiscripts/run_after_40-ai-assistants.sh.tmpl`（ペインで動かすエージェント CLI の導入） | `docs/herdr-cheatsheet.md` |
| `dot_local/bin/executable_herdr-mo` / `executable_mo` / `executable_mo-port`（markdown プレビュー） | `docs/markdown-preview-cheatsheet.md` |
| `dot_config/ghostty/config` | `docs/ghostty-cheatsheet.md` |
| `dot_local/bin/executable_herdr-difit` / `executable_difit` / `executable_difit-port` / `dot_config/gitui/theme.ron` / `dot_config/herdr/config.toml`（`<prefix> d` / `shift+d`） / `bootstrap/23-shared-npm.sh` / `bootstrap/npm/**`（difit） / `.chezmoiscripts/run_after_30-node-default.sh.tmpl` | `docs/git-diff-cheatsheet.md`（difit / gitui。起動キーの使い分けは `docs/herdr-cheatsheet.md` も） |
| `dot_zshrc` / `dot_zshenv.tmpl` / `dot_config/zsh/rc.d/**` / `dot_config/shell/**` / `dot_bashrc` / `dot_bash_profile` | `docs/zsh-cheatsheet.md` |
| `.chezmoiscripts/run_onchange_before_10-install-packages.sh.tmpl`（macOS の Homebrew / MacPorts） / `run_onchange_after_33-sheldon-intel-mac.sh.tmpl` | `docs/zsh-cheatsheet.md`（macOS のパッケージ管理） |
| `.chezmoiscripts/run_after_43-sudo-touch-id.sh.tmpl` / `run_onchange_before_10-install-packages.sh.tmpl`（pam-reattach） | `docs/sudo-touch-id-cheatsheet.md` |
| `dot_local/bin/executable_git-aicommit` / `executable_gh-pr-aicreate`（git/gh の AI alias 含む） / `private_dot_claude/hooks/executable_pr-refresh-check.sh`（PR 更新確認フック） / `executable_block-session-url.sh`（セッション URL 混入ブロック） / `.chezmoiscripts/run_after_42-claude-managed-settings.sh.tmpl` / `private_dot_claude/modify_settings.json.tmpl`（attribution・hooks） | `docs/ai-git-cheatsheet.md` |
| `dot_local/bin/executable_codex-bedrock` / `executable_codex-wrapper` / `executable_codex-spawn` / `executable_codex-appserver-evict` / `dot_local/libexec/codex-dispatch/executable_codex`（PATH ラッパー） / `dot_codex/private_bedrock.config.toml`（codex の Bedrock 起動） / `executable_claude-bedrock` / `executable_claude-wrapper`（Claude Code の Bedrock 起動） | `docs/zsh-cheatsheet.md` |
| `dot_local/bin/executable_aws-switch` / `executable_aws-login` / `executable_aws-logout` / `executable_aws-auth-ensure` / `dot_aws/create_config.tmpl` | `docs/aws-cheatsheet.md` |
| `dot_local/bin/executable_aws-auth-handoff` / `executable_herdr-api` / `dot_config/herdr/plugins/**`（認証切れを herdr の popup へ委譲する一式） | `docs/aws-cheatsheet.md` / `docs/herdr-cheatsheet.md` |
| `dot_local/bin/executable_portfwd` / `executable_portfwd-open` / `private_dot_ssh/private_config.tmpl`（portfwd 関連） / `.chezmoiscripts/run_onchange_after_55-portfwd-launchd.sh.tmpl` / `run_after_56-portfwd-schtask.ps1.tmpl` / `Library/LaunchAgents/local.dotfiles.portfwd.plist.tmpl` | `docs/portfwd-cheatsheet.md` |
| `dot_local/bin/executable_dji_workflow.py` | `docs/dji-cheatsheet.md` |
| `dot_local/bin/executable_pdf-booklet.py` / `private_dot_claude/skills/canva-booklet/SKILL.md` | `docs/pdf-booklet-cheatsheet.md` |
| `dot_local/bin/executable_sd-archive` / `executable_organize-media` / `dot_local/libexec/sd-archive/block-automount.swift` / `.chezmoiscripts/run_onchange_after_51-sd-archive-build.sh.tmpl` / `run_onchange_before_10-install-packages.sh.tmpl`（ddrescue / exiftool） | `docs/sd-archive-cheatsheet.md` |
| `dot_local/bin/executable_dvd-video` / `dot_local/libexec/dvd-video/executable_check-iso.py` / `executable_pulldown.py` / `run_onchange_before_10-install-packages.sh.tmpl`（dvdauthor / cdrtools） | `docs/dvd-cheatsheet.md` |
| `dot_local/bin/executable_bd-video` / `dot_local/libexec/bd-video/{executable_check-iso,udf,bdmv,stream,rules}.py` / `.chezmoiscripts/run_onchange_after_53-tsmuxer.sh.tmpl`（tsMuxeR） | `docs/bd-cheatsheet.md` |
| `dot_local/bin/executable_cd-audio` / `dot_local/libexec/cd-audio/executable_cue.py` | `docs/cd-audio-cheatsheet.md` |
| `dot_local/bin/executable_immich-export` | `docs/immich-export-cheatsheet.md` |
| `dot_local/bin/executable_immich-api` / `dot_local/libexec/immich-api/**` / `private_dot_claude/skills/immich/SKILL.md` / `create_dot_env.tmpl`（`IMMICH_*`） | `docs/immich-api-cheatsheet.md`（Skill は `docs/claude-code-cheatsheet.md` の「配っているスキル」も） |
| `dot_local/bin/executable_beatcut` / `dot_local/libexec/beatcut/**`（パッケージと画面。`app/main.swift` はメニューバーのアプリ、`app/icon.swift` はそのアイコン） / `.chezmoiscripts/run_onchange_after_52-beatcut-app.sh.tmpl`（アプリのビルド） / `private_dot_claude/skills/beatcut/SKILL.md` | `docs/beatcut-cheatsheet.md` |
| `dot_terraformrc.tmpl` / `dot_local/bin/executable_tf-cache-prune` / `.chezmoiscripts/run_onchange_after_36-terraform-plugin-cache.sh.tmpl` / `.chezmoiscripts/run_after_21-tenv-verify.sh.tmpl` / `.chezmoitemplates/tenv-link.sh` / `bootstrap/21-shared-tenv.sh` / `bootstrap/tenv-versions.txt` / `dot_config/aquaproj-aqua/aqua.yaml`（tflint） | `docs/terraform-cheatsheet.md` |
| `dot_config/uv/dot_python-version` / `dot_local/bin/executable_uv-cache-prune` / `.chezmoiscripts/run_after_35-uv-tools.sh.tmpl` / `.chezmoitemplates/uv-cleanup.sh` / `bootstrap/26-shared-uv.sh` / `bootstrap/uv/**` | `docs/uv-cheatsheet.md`（共有側の構成は `docs/shared-store-cheatsheet.md` も） |
| `.chezmoiscripts/run_after_32-rust-default.sh.tmpl` / `run_onchange_after_33-sheldon-intel-mac.sh.tmpl`（cargo） / `.chezmoitemplates/rust-cleanup.sh` / `bootstrap/25-shared-rust.sh` / `dot_config/shell/env.sh.tmpl`（Rust の `RUSTUP_HOME` / PATH） | `docs/zsh-cheatsheet.md`（Rust の共有 toolchain。共有側の構成は `docs/shared-store-cheatsheet.md` も） |
| `dot_config/aquaproj-aqua/aqua.yaml`（shellcheck / shfmt） | `docs/shell-lint-cheatsheet.md` |
| `.chezmoiscripts/run_after_40-ai-assistants.sh.tmpl`（agmsg 関連） / `bootstrap/22-shared-agmsg.sh` / `run_after_46-agmsg-spawn-options.sh.tmpl` / `dot_local/bin/executable_codex-monitor.sh` / `private_dot_claude/skills/codex-review/SKILL.md` | `docs/agmsg-cheatsheet.md` |
| `private_dot_claude/modify_settings.json.tmpl`（enabledPlugins / extraKnownMarketplaces / statusLine・compact 系 hook・worktree hook） / `private_dot_claude/hooks/executable_statusline.sh` / `executable_compact-recovery.sh` / `executable_userpromptsubmit-compact-*.sh` / `executable_worktree-enter-reminder.sh` / `private_dot_claude/modify_CLAUDE.md`（worktree の指示） / `private_dot_claude/skills/{compact-prep,git-commit,gh-pr-create,canva-booklet,beatcut}/SKILL.md` | `docs/claude-code-cheatsheet.md`（plugin / compact 対策 / worktree / スキル） |
| `.chezmoiscripts/run_after_40-ai-assistants.sh.tmpl` / `private_dot_claude/modify_settings.json.tmpl` / `modify_CLAUDE.md`（CodeGraph / graphify 関連） | `docs/knowledge-graph-cheatsheet.md` |
| `.chezmoi.toml.tmpl`（`chezmoi init` のプロンプトと `[data]`） / `dot_gitconfig.tmpl`（git identity / 共有 Homebrew の `[safe]`） / `.chezmoiscripts/run_before_05-homebrew-shared.sh.tmpl` / `.chezmoitemplates/homebrew-shared.sh`（Homebrew のグループ共有） | `docs/multi-user-cheatsheet.md` |
| `.chezmoiscripts/run_onchange_after_41-agent-browser.sh.tmpl` / `dot_config/aquaproj-aqua/aqua.yaml`（agent-browser 関連） | `docs/agent-browser-cheatsheet.md` |
| `.chezmoiscripts/run_after_15-shared-store.sh.tmpl` / `run_after_20-aqua-verify.sh.tmpl` / `run_after_40-ai-assistants.sh.tmpl`（AI CLI の登録） / `.chezmoitemplates/shared-store-trigger.sh` / `.chezmoitemplates/aqua-shared-env` / `.chezmoitemplates/node-cleanup.sh` / `.chezmoitemplates/tenv-link.sh` / `run_after_21-tenv-verify.sh.tmpl` / `run_after_30-node-default.sh.tmpl` / `bootstrap/**`（`31-codex-policy.sh` / `codex/managed_config.toml` を含む）（共有ストア `/opt` の起動役・ステップ・guard・共有 aqua） / `tests/docker/**`（2 ユーザの通し検証） | `docs/shared-store-cheatsheet.md` |
| `.github/renovate.json` / `.github/workflows/update-aqua-checksum.yaml` / `check-uv-lock.yaml` / `bootstrap/uv/check_lock.py` | `docs/renovate-cheatsheet.md` |

新しいツールのキーバインド設定を追加したときは、`docs/` に新しいチートシートを作り、
`docs/README.md` の一覧にも追記する。

## work 用 dotfiles と共有しているスクリプト

`dot_local/bin` のスクリプトと `private_dot_claude/hooks` の一部は、work 用 dotfiles
（`cloudsa-dotfiles`）と同じものを共有している。**片方を直したらもう一方へ運ぶ**。運び方と、
揃えると決めた規約（整形は `shfmt` 既定、OS 依存の書き方はこちらの携帯実装、Bedrock 用
プロファイルは `~/.env` 解決）は `docs/work-sync.md` にある。このリポジトリは公開なので、
取り込むときに work 側の組織名・ホスト名・サーバのパス・アカウント名を持ち込まないこと。

チェック観点:
- キーマップ（キー・モード・動作）が表と一致しているか
- 起動コマンド / エイリアス / 関数の追加・改名・削除を反映したか
- 特徴的な挙動（自動化・トグル・連携）の説明が実装と合っているか
