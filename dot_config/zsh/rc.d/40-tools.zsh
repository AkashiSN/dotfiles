# 40-tools.zsh — compinit 後に必要なツール連携・補完。
# aqua 管理ツールのネイティブ補完は run_onchange スクリプトが site-functions へ生成し、
# compinit が自動ロードする。ここには fpath 化できないものだけを置く。

# fzf (aqua 管理): キーバインド(C-r/C-t/M-c) + ** 補完。--zsh をキャッシュして source。
if command -v fzf &> /dev/null ;then
  _load_completion fzf 'fzf --zsh' "$(command -v fzf)"
fi

# google cloud sdk（補完スクリプト同梱・source 専用）
if [ -f /usr/share/google-cloud-sdk/completion.zsh.inc ]; then
  source /usr/share/google-cloud-sdk/completion.zsh.inc
fi

if [ -f /opt/google-cloud-sdk/completion.zsh.inc ]; then
  export PATH=/opt/google-cloud-sdk/bin:$PATH
  source /opt/google-cloud-sdk/completion.zsh.inc
fi

# aws cli（bash 動的補完）
if command -v aws_completer &> /dev/null ;then
  complete -C "$(command -v aws_completer)" aws
fi

# tenv（補完は site-functions に事前生成。ここでは env のみ）
# terraform 本体は自動で取得しない。共有ストア（/opt/tenv）と各自の ~/.tenv にある
# バージョンだけを使う。方針は docs/terraform-cheatsheet.md の「provider の取得元」。
if command -v tenv &> /dev/null ;then
  export TENV_AUTO_INSTALL=false
  export TENV_VALIDATION=sha
fi

# terraform（bash 動的補完）。alias tf は ~/.config/shell/aliases.sh（bash と共通）。
if command -v terraform &> /dev/null ;then
  complete -o nospace -C "$(command -v terraform)" terraform
fi

# kubectl（非 aqua: ランタイム生成をキャッシュ）。alias k は aliases.sh。
if command -v kubectl > /dev/null 2>&1;then
  _load_completion kubectl 'kubectl completion zsh' "$(command -v kubectl)"
fi

# kiro（統合ターミナル内のみ）: シェル統合を有効化。コマンド境界/cwd 追跡/終了コード
# 装飾のため precmd/preexec に hook を挿す。starship(30-plugins) 初期化後に走る必要が
# あるためこのモジュール(40)に置く。
if [[ "$TERM_PROGRAM" == "kiro" ]] && command -v kiro &> /dev/null; then
  . "$(kiro --locate-shell-integration-path zsh)"
fi
