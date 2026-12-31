# dotfiles チートシート

各ツールのキーバインド・コマンド・設定挙動のリファレンス。

| ツール | チートシート | 主な設定ファイル |
| --- | --- | --- |
| Neovim | [nvim-cheatsheet.md](nvim-cheatsheet.md) | `dot_config/nvim/` |
| tmux | [tmux-cheatsheet.md](tmux-cheatsheet.md) | `dot_tmux.conf` |
| herdr（AI エージェント多重化） | [herdr-cheatsheet.md](herdr-cheatsheet.md) | `dot_config/herdr/config.toml` |
| git 差分レビュー（difit / gitui） | [git-diff-cheatsheet.md](git-diff-cheatsheet.md) | `dot_local/bin/herdr-difit` / `difit` / `difit-port` / `dot_config/gitui/theme.ron` / `dot_config/herdr/config.toml` / `.chezmoiscripts/run_onchange_after_30-node-default.sh.tmpl` |
| Markdown プレビュー（glow / mo） | [markdown-preview-cheatsheet.md](markdown-preview-cheatsheet.md) | `dot_config/herdr/config.toml` / `dot_local/bin/herdr-mo` / `mo` / `mo-port` / `dot_config/aquaproj-aqua/aqua.yaml` |
| sudo の Touch ID（macOS） | [sudo-touch-id-cheatsheet.md](sudo-touch-id-cheatsheet.md) | `.chezmoiscripts/run_after_43-sudo-touch-id.sh.tmpl` |
| Ghostty | [ghostty-cheatsheet.md](ghostty-cheatsheet.md) | `dot_config/ghostty/config` |
| zsh / bash | [zsh-cheatsheet.md](zsh-cheatsheet.md) | `dot_zshrc` / `dot_zshenv.tmpl` / `dot_config/shell/` / `dot_bashrc` |
| AI Git / PR | [ai-git-cheatsheet.md](ai-git-cheatsheet.md) | `dot_local/bin/git-aicommit` / `gh-pr-aicreate` / `private_dot_claude/hooks/pr-refresh-check.sh` |
| Terraform（provider キャッシュ / tflint） | [terraform-cheatsheet.md](terraform-cheatsheet.md) | `dot_terraformrc.tmpl` / `dot_local/bin/tf-cache-prune` / `dot_config/aquaproj-aqua/aqua.yaml` |
| uv（既定の Python / ツール / キャッシュ） | [uv-cheatsheet.md](uv-cheatsheet.md) | `dot_config/uv/dot_python-version` / `bootstrap/26-shared-uv.sh` / `.chezmoiscripts/run_after_35-uv-tools.sh.tmpl` / `dot_local/bin/uv-cache-prune` |
| シェルスクリプト lint / format | [shell-lint-cheatsheet.md](shell-lint-cheatsheet.md) | `dot_config/aquaproj-aqua/aqua.yaml`（shellcheck / shfmt） |
| AWS プロファイル切替 | [aws-cheatsheet.md](aws-cheatsheet.md) | `dot_local/bin/aws-switch` / `aws-login` / `aws-logout` / `dot_aws/create_config.tmpl` |
| portfwd（SSH ブラウザ自動FW） | [portfwd-cheatsheet.md](portfwd-cheatsheet.md) | `dot_local/bin/portfwd` / `portfwd-open` / `private_dot_ssh/private_config.tmpl` |
| dji_workflow（DJI 取り込み → Immich） | [dji-cheatsheet.md](dji-cheatsheet.md) | `dot_local/bin/dji_workflow.py` |
| pdf-booklet（小判型の冊子の入稿用 PDF） | [pdf-booklet-cheatsheet.md](pdf-booklet-cheatsheet.md) | `dot_local/bin/pdf-booklet.py` / `private_dot_claude/skills/canva-booklet/SKILL.md` |
| sd-archive（SD カードのイメージ化 → 撮影日別整理） | [sd-archive-cheatsheet.md](sd-archive-cheatsheet.md) | `dot_local/bin/sd-archive` / `organize-media` / `dot_local/libexec/sd-archive/block-automount.swift` |
| dvd-video（動画 → DVD-Video の ISO → DVD-R） | [dvd-cheatsheet.md](dvd-cheatsheet.md) | `dot_local/bin/dvd-video` / `dot_local/libexec/dvd-video/{check-iso,pulldown}.py` / `.chezmoiscripts/run_onchange_before_10-install-packages.sh.tmpl`（dvdauthor / cdrtools） |
| bd-video（動画 → BD ビデオの ISO → BD-R） | [bd-cheatsheet.md](bd-cheatsheet.md) | `dot_local/bin/bd-video` / `dot_local/libexec/bd-video/` / `.chezmoiscripts/run_onchange_after_53-tsmuxer.sh.tmpl` |
| cd-audio（音源・動画の音 → 隙間なしの音楽 CD） | [cd-audio-cheatsheet.md](cd-audio-cheatsheet.md) | `dot_local/bin/cd-audio` / `dot_local/libexec/cd-audio/cue.py` |
| immich-export（Immich → 外付けディスク） | [immich-export-cheatsheet.md](immich-export-cheatsheet.md) | `dot_local/bin/immich-export` |
| immich-api（Immich を API で操作。Claude 用 Skill 付き） | [immich-api-cheatsheet.md](immich-api-cheatsheet.md) | `dot_local/bin/immich-api` / `dot_local/libexec/immich-api/` / `private_dot_claude/skills/immich/SKILL.md` |
| beatcut（曲のプロジェクト: 構成解析 → セクションを削除してつなぐ / 拍と音ハメのマーカーを Resolve へ） | [beatcut-cheatsheet.md](beatcut-cheatsheet.md) | `dot_local/bin/beatcut` / `dot_local/libexec/beatcut/**` / `private_dot_claude/skills/beatcut/SKILL.md` |
| agmsg（エージェント間メッセージ） | [agmsg-cheatsheet.md](agmsg-cheatsheet.md) | `.chezmoiscripts/run_after_40-ai-assistants.sh.tmpl`（herdr ペインでの codex↔claude 相互レビュー） / `dot_local/bin/executable_codex-monitor.sh` |
| コード知識グラフ（CodeGraph / graphify） | [knowledge-graph-cheatsheet.md](knowledge-graph-cheatsheet.md) | `.chezmoiscripts/run_after_40-ai-assistants.sh.tmpl` / `private_dot_claude/modify_settings.json.tmpl` / `modify_CLAUDE.md` |
| Claude Code の設定（plugin / compact 対策 / statusLine / worktree / スキル） | [claude-code-cheatsheet.md](claude-code-cheatsheet.md) | `private_dot_claude/modify_settings.json.tmpl` / `private_dot_claude/hooks/statusline.sh` / `compact-recovery.sh` / `userpromptsubmit-compact-*.sh` / `worktree-enter-reminder.sh` / `private_dot_claude/skills/{compact-prep,git-commit,gh-pr-create}/SKILL.md` |
| agent-browser（ブラウザ自動化 CLI） | [agent-browser-cheatsheet.md](agent-browser-cheatsheet.md) | `dot_config/aquaproj-aqua/aqua.yaml` / `.chezmoiscripts/run_onchange_after_41-agent-browser.sh.tmpl` |
| Renovate（依存の更新 PR） | [renovate-cheatsheet.md](renovate-cheatsheet.md) | `.github/renovate.json` / `.github/workflows/update-aqua-checksum.yaml` / `check-uv-lock.yaml` |
| マルチユーザ（2 人目のユーザの始め方 / git identity） | [multi-user-cheatsheet.md](multi-user-cheatsheet.md) | `.chezmoi.toml.tmpl` / `dot_gitconfig.tmpl` |
| 共有ストア（`/opt` の共有ツール / 起動役 / guard） | [shared-store-cheatsheet.md](shared-store-cheatsheet.md) | `.chezmoiscripts/run_after_15-shared-store.sh.tmpl` / `run_after_20-aqua-verify.sh.tmpl` / `.chezmoitemplates/shared-store-trigger.sh` / `run_after_40-ai-assistants.sh.tmpl`（AI CLI） / `bootstrap/`（`25-shared-rust.sh` / `31-codex-policy.sh` を含む） |
| work 用 dotfiles との同期 | [work-sync.md](work-sync.md) | （運用手順。`cloudsa-dotfiles` との共有スクリプト全般） |

> これらは chezmoi のソースリポジトリ内のドキュメントで、ホームへは展開されない
> （`.chezmoiignore` で `docs` を除外）。設定を変更したらチートシートも更新すること（[CLAUDE.md](../CLAUDE.md) 参照）。
