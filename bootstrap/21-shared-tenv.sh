#!/usr/bin/env bash
# Terraform の版を共有 tenv ストア $SHARED_ROOT/tenv に置く。root で実行する。
#   21-shared-tenv.sh --check   共有側が tenv-versions.txt と一致するか（0 一致 / 1 食い違い）。何も書かない。
#   21-shared-tenv.sh           版を入れ、一覧に無い版を掃除して、キーを書く。
# 環境変数: DOTFILES_SRC / SHARED_ROOT（既定 /opt）。
#
# terraform の実体は tenv の置き方（Terraform/<版>/terraform）で置く（aqua が配るのは tenv 本体だけ）。
# 各ユーザは TENV_AUTO_INSTALL=false で自分では取得しないので、ここに置いた版だけが使える。
#
# 取得は tenv ではなくここで行う。zip を tenv-versions.txt の SHA256 と照合してから展開し、
# 合わなければ入れない。上流の SHA256SUMS や署名とは照合しない（署名の鍵が漏れれば偽物にも
# 付けられるため、リポジトリに書いた値だけを信じる）。導入済みの版は取得しない。
#
# 配置: $SHARED_ROOT/tenv/Terraform/<版>/terraform。各ユーザは run_after_21-tenv-verify が、自分の
# TENV_ROOT（~/.tenv）の版のディレクトリに共有の terraform への symlink を張る。tenv が実行のたびに
# 書く last-use.txt はユーザ側に残る（共有側は読み取り専用）。provider のキャッシュはユーザごとのまま。
#
# 版と SHA256 は同じディレクトリの tenv-versions.txt（1 行に「<版> <os>_<arch> <sha256>」）で固定する。
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source-path=SCRIPTDIR source=lib.sh
. "$here/lib.sh"

SHARED_ROOT="${SHARED_ROOT:-/opt}"
DOTFILES_SRC="${DOTFILES_SRC:-$(dirname "$here")}"
VERSIONS_FILE="$DOTFILES_SRC/bootstrap/tenv-versions.txt"
TENV_STORE="$SHARED_ROOT/tenv"
KEYFILE="$SHARED_ROOT/dotfiles-shared/keys/21"

# tenv-versions.txt の版（コメントと空行を除き、最初の列を重複なく）を 1 行ずつ出す。
versions() {
	sed 's/#.*//' "$VERSIONS_FILE" | awk 'NF && !seen[$1]++ { print $1 }'
}

# このマシンの <os>_<arch>（releases.hashicorp.com の zip の名前に使う形）。
platform() {
	local os arch
	case "$(uname -s)" in
	Darwin) os=darwin ;;
	Linux) os=linux ;;
	*) return 1 ;;
	esac
	case "$(uname -m)" in
	x86_64 | amd64) arch=amd64 ;;
	arm64 | aarch64) arch=arm64 ;;
	*) return 1 ;;
	esac
	printf '%s_%s\n' "$os" "$arch"
}

# version_sha256 <版> <os>_<arch>: tenv-versions.txt に書いた zip の SHA256。無ければ空。
version_sha256() {
	sed 's/#.*//' "$VERSIONS_FILE" | awk -v v="$1" -v p="$2" '$1 == v && $2 == p { print $3; exit }'
}

file_sha256() {
	if command -v shasum >/dev/null 2>&1; then
		shasum -a 256 "$1" | awk '{ print $1 }'
	else
		sha256sum "$1" | awk '{ print $1 }'
	fi
}

# 版の一覧だけから作る。SHA256 は導入するときにしか使わない（導入済みの版は取得し直さない）ので、
# 値を書き足しても共有側の作り直しは要らない。
src_key() {
	pins_key <(printf 'tenv-1\n%s\n' "$(versions | tr '\n' ' ')")
}

if [ "${1:-}" = "--check" ]; then
	[ -f "$VERSIONS_FILE" ] || exit 1
	[ -f "$KEYFILE" ] && [ "$(cat "$KEYFILE")" = "$(src_key)" ]
	exit
fi

if [ "${BOOTSTRAP_ALLOW_NONROOT:-}" != 1 ] && [ "$(id -u)" -ne 0 ]; then
	echo "root で実行してください" >&2
	exit 1
fi
if [ ! -f "$VERSIONS_FILE" ]; then
	echo "$VERSIONS_FILE がありません" >&2
	exit 1
fi
if ! PLATFORM="$(platform)"; then
	echo "未対応のプラットフォーム: $(uname -s) $(uname -m)" >&2
	exit 1
fi
# 入れる前に、全部の版の行がそろっているか確かめる（途中まで入れてから止まらない）。
bad="$(sed 's/#.*//' "$VERSIONS_FILE" | awk 'NF && (NF != 3 || $3 !~ /^[0-9a-f]+$/ || length($3) != 64)')"
if [ -n "$bad" ]; then
	echo "tenv-versions.txt の行は「<版> <os>_<arch> <sha256>」で書いてください: $bad" >&2
	exit 1
fi
while IFS= read -r v; do
	if [ -z "$(version_sha256 "$v" "$PLATFORM")" ]; then
		echo "tenv-versions.txt に Terraform $v の $PLATFORM の SHA256 がありません" >&2
		exit 1
	fi
done < <(versions)

umask 022
owner_group="$(shared_owner_group)"
# root のときだけ所有者を揃える（テストは一般ユーザで流す）。
set_owner() {
	[ "$(id -u)" -ne 0 ] || chown "$@"
}

log "共有ディレクトリ ${TENV_STORE} を準備 (${owner_group})"
mkdir -p "$TENV_STORE/Terraform"
set_owner "$owner_group" "$TENV_STORE" "$TENV_STORE/Terraform"
chmod 755 "$TENV_STORE" "$TENV_STORE/Terraform"

tmp="$(mktemp -d "$TENV_STORE/.tmp.XXXXXX")"
trap 'rm -rf "$tmp"' EXIT

# install_version <版> <sha256>
# zip を取得して SHA256 を照合し、Terraform/<版>/ に展開する。展開は一時ディレクトリで行い、
# 終わってから置き場所へ移す（途中で止まっても半端な版を残さない）。
install_version() {
	local v="$1" sha256="$2"
	local archive="terraform_${v}_${PLATFORM}.zip"
	local url="https://releases.hashicorp.com/terraform/${v}/${archive}"
	local work="$tmp/$v"
	mkdir -p "$work/unpacked"
	curl -fsSL --retry 3 -o "$work/$archive" "$url" || {
		echo "Terraform $v の zip を取得できません: $url" >&2
		return 1
	}
	if [ "$(file_sha256 "$work/$archive")" != "$sha256" ]; then
		echo "Terraform $v の zip が tenv-versions.txt の SHA256 と合いません: $url" >&2
		return 1
	fi
	unzip -q -d "$work/unpacked" "$work/$archive" || return 1
	[ -x "$work/unpacked/terraform" ] || {
		echo "Terraform $v の zip に terraform がありません" >&2
		return 1
	}
	mv "$work/unpacked" "$TENV_STORE/Terraform/$v"
}

log "宣言された版を入れる"
want=" "
while IFS= read -r v; do
	want="$want$v "
	if [ -x "$TENV_STORE/Terraform/$v/terraform" ]; then
		note "Terraform $v は導入済み"
		continue
	fi
	note "Terraform $v を取得 ($PLATFORM)"
	# 実行ファイルの無い半端な dir（以前の失敗の残り）は入れ直す。
	rm -rf "${TENV_STORE:?}/Terraform/$v"
	if ! install_version "$v" "$(version_sha256 "$v" "$PLATFORM")"; then
		echo "Terraform $v を入れられませんでした。ほかの版とキーは変えません" >&2
		exit 1
	fi
done < <(versions)

set_owner -R "$owner_group" "$TENV_STORE"
chmod -R a+rX,go-w "$TENV_STORE"
mkdir -p "$(dirname "$KEYFILE")"
src_key >"$KEYFILE"

# 版 <v> の terraform が動いているか。macOS の ps は symlink 経由で起動したパス（ホームの ~/.tenv）を
# そのまま出すので、パスの部分文字列でも照合する。
version_busy() {
	local v="$1"
	running_from_any "$TENV_STORE/Terraform/$v" && return 0
	running_matching "/Terraform/$v/" && return 0
	running_args_matching "/Terraform/$v/" && return 0
	return 1
}

log "一覧に無い版を削除"
for d in "$TENV_STORE"/Terraform/*/; do
	d="${d%/}"
	[ -d "$d" ] || continue
	v="$(basename "$d")"
	case "$want" in *" $v "*) continue ;; esac
	if version_busy "$v"; then
		note "使用中のため残します: $d"
		gc_defer
		continue
	fi
	note "削除: $d"
	rm -rf "$d"
done

log "完了: Terraform の版を ${TENV_STORE} に置きました"
note "各ユーザは chezmoi apply のときに ~/.tenv へ symlink を張ります"
