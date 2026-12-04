#!/usr/bin/env bash
# npm で配られる CLI を共有ストア $SHARED_ROOT/npm-global に置く。root で実行する。
#   23-shared-npm.sh --check   共有側がソースのピンと一致するか（0 一致 / 1 食い違い）。何も書かない。
#   23-shared-npm.sh           $SHARED_ROOT/npm-global/<key> に入れ、current をそこへ向け、古い組を掃除して、キーを書く。
# 環境変数: DOTFILES_SRC / SHARED_ROOT（既定 /opt）/ AQUA_BIN（呼び出しユーザの aqua の絶対パス）。
#
# Node は共有 aqua ストアの nodejs/node（aqua.yaml のピン）を使う。各ユーザは ~/.config/shell/env.sh が
# PATH に入れる $SHARED_ROOT/npm-global/current/bin から使う。
#
# npm の bin は `#!/usr/bin/env node` で、PATH 上の node で動く。プロジェクトで fnm が古い node に
# 切り替えていると要求する版を満たせないので、<key>/bin には共有の node を絶対パスで指定する
# ラッパーを置く。
#
# 版は bootstrap/npm/package.json と package-lock.json で推移的な依存まで固定する（Renovate が上げる）。
# 名前（key）は node のピンと lockfile から決まり、どちらかが変わると新しい key へ npm ci で入れ直して
# current を向け直す。変わらなければ取得しない。
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source-path=SCRIPTDIR source=lib.sh
. "$here/lib.sh"

SHARED_ROOT="${SHARED_ROOT:-/opt}"
DOTFILES_SRC="${DOTFILES_SRC:-$(dirname "$here")}"
ROOT="$SHARED_ROOT/npm-global"
KEYFILE="$SHARED_ROOT/dotfiles-shared/keys/23"
AQUA_STORE="$SHARED_ROOT/aquaproj-aqua"
# 入れるパッケージの一覧（package.json）と lockfile。各パッケージの用途は README.md。
NPM_DIR="$DOTFILES_SRC/bootstrap/npm"

# キーは node のピン（aqua.yaml の nodejs/node@... の行）と lockfile から決める。
src_key() {
	local node_pin
	node_pin="$(grep -E '^[[:space:]]*-[[:space:]]*name:[[:space:]]*nodejs/node@' "$DOTFILES_SRC/dot_config/aquaproj-aqua/aqua.yaml" | head -1 || true)"
	pins_key <(printf '%s\n' "$node_pin") "$NPM_DIR/package-lock.json"
}

if [ "${1:-}" = "--check" ]; then
	[ -f "$KEYFILE" ] && [ "$(cat "$KEYFILE")" = "$(src_key)" ]
	exit
fi

if [ "${BOOTSTRAP_ALLOW_NONROOT:-}" != 1 ] && [ "$(id -u)" -ne 0 ]; then
	echo "root で実行してください" >&2
	exit 1
fi
if [ -z "${AQUA_BIN:-}" ] || [ ! -x "$AQUA_BIN" ]; then
	echo "AQUA_BIN が空か実行できません（呼び出したユーザの aqua の絶対パスを渡す）: '${AQUA_BIN:-}'" >&2
	exit 1
fi
# node は共有 aqua から引く。揃えるのは 20 の役目なので、揃っていなければここでは進めない。
if ! shared_aqua_current >/dev/null 2>&1; then
	echo "共有 aqua ストア ($AQUA_STORE) がこのソースのピンと揃っていないため、このステップは飛ばします（先に bootstrap/20-shared-aqua.sh を通してください）" >&2
	exit 1
fi

umask 022
owner_group="$(shared_owner_group)"
# root のときだけ所有者を揃える（テストは一般ユーザで流す）。
set_owner() {
	[ "$(id -u)" -ne 0 ] || chown "$owner_group" "$@"
}

# 作業ディレクトリに aqua.yaml があると拾われるため、ルートへ移る。
cd /
export AQUA_ROOT_DIR="$AQUA_STORE"
export AQUA_GLOBAL_CONFIG="$AQUA_STORE/config/aqua.yaml"
export AQUA_POLICY_CONFIG="$AQUA_STORE/config/aqua-policy.yaml"
export AQUA_DISABLE_LAZY_INSTALL=true

NODE="$("$AQUA_BIN" which node 2>/dev/null || true)"
NPM="$("$AQUA_BIN" which npm 2>/dev/null || true)"
if [ -z "$NODE" ] || [ ! -x "$NODE" ] || [ -z "$NPM" ] || [ ! -x "$NPM" ]; then
	echo "共有 aqua ストアに node / npm がありません。先に bootstrap/20-shared-aqua.sh を実行し、aqua.yaml に nodejs/node があるか確かめてください" >&2
	exit 1
fi
NODE_DIR="$(dirname "$NODE")"

KEY="$(src_key)"
DEST="$ROOT/$KEY"

log "共有ディレクトリ ${ROOT} を準備 (${owner_group})"
mkdir -p "$ROOT"
set_owner "$ROOT"
chmod 755 "$ROOT"

# <dir>/bin の下の名前を並べる。
bin_names() {
	local f
	for f in "$1"/bin/*; do
		[ -e "$f" ] || [ -L "$f" ] || continue
		basename "$f"
	done
}

# write_wrapper <出力先> <JS の実体>: 共有の node を絶対パスで呼ぶラッパーを書く。
write_wrapper() {
	cat >"$1" <<WRAP || return 1
#!/bin/sh
PATH="$NODE_DIR:\$PATH" exec "$NODE" "$2" "\$@"
WRAP
	chmod 755 "$1"
}

# $DEST を消して非 0 を返す。
abort_set() {
	rm -rf "$DEST"
	return 1
}

# $DEST に入れる。途中で失敗したら $DEST を消して非 0 を返す（current とキーには触れない）。
install_set() {
	local cache name rel n=0 rc=0
	cache="$(mktemp -d)" || return 1
	rm -rf "$DEST"
	mkdir -p "$DEST/prefix" "$DEST/bin" || {
		rm -rf "$cache"
		abort_set
		return 1
	}
	cp "$NPM_DIR/package.json" "$NPM_DIR/package-lock.json" "$DEST/prefix/" || {
		rm -rf "$cache"
		abort_set
		return 1
	}
	# lockfile どおりに入れる（推移的な依存まで lockfile の版と integrity）。
	# --ignore-scripts: どのパッケージも install script を走らせなくてよい（cline のは失敗しても無視される後処理）。
	# --registry: lockfile の resolved は npmjs の URL（bootstrap/npm/.npmrc）。取得元も npmjs に固定する。
	# npm のキャッシュは一時ディレクトリに置き、終わったら消す（root が誰かのキャッシュに書かない）。
	# 呼び出したユーザや root の .npmrc は読まない。user / global の設定は別々の空ファイルにする
	# （npm は同じファイルを両方に指定すると double-loading config で止まる）。
	: >"$cache/npmrc.user" && : >"$cache/npmrc.global" || rc=1
	[ "$rc" -ne 0 ] || npm_config_cache="$cache" npm_config_userconfig="$cache/npmrc.user" npm_config_globalconfig="$cache/npmrc.global" PATH="$NODE_DIR:$PATH" "$NPM" ci --prefix "$DEST/prefix" \
		--ignore-scripts --no-fund --no-audit --no-update-notifier --registry=https://registry.npmjs.org/ || rc=$?
	if [ "$rc" -eq 0 ]; then
		# ラッパーを作るのは package.json の dependencies に書いたパッケージの bin だけ（bins.js）。
		"$NODE" "$NPM_DIR/bins.js" "$DEST/prefix" >"$cache/bins.tsv" || rc=$?
	fi
	if [ "$rc" -ne 0 ]; then
		rm -rf "$cache"
		abort_set || return "$rc"
	fi
	while IFS=$'\t' read -r name rel; do
		[ -n "$name" ] || continue
		# 実体が在ることを確かめてからラッパーを書く。
		if [ ! -f "$DEST/prefix/$rel" ] || ! write_wrapper "$DEST/bin/$name" "$DEST/prefix/$rel"; then
			echo "$name の実体 ($DEST/prefix/$rel) が無いか、ラッパーを書けません" >&2
			rm -rf "$cache"
			abort_set
			return 1
		fi
		n=$((n + 1))
	done <"$cache/bins.tsv"
	rm -rf "$cache"
	if [ "$n" -eq 0 ]; then
		echo "package.json の dependencies に bin を持つパッケージがありません" >&2
		abort_set
		return 1
	fi
	touch "$DEST/.complete" || abort_set
}

if [ -f "$DEST/.complete" ]; then
	log "npm の CLI は配置済み ($KEY)"
else
	log "npm の CLI を入れる ($KEY)"
	if ! install_set; then
		echo "npm の CLI を入れられませんでした。current は変えません" >&2
		exit 1
	fi
fi
set_owner "$DEST"
# 展開したパッケージの権限に関わらず、全ユーザが読めて root だけが書ける状態にする。
chmod -R a+rX,go-w "$DEST"

prev="$(readlink "$ROOT/current" 2>/dev/null || true)"
log "current を $KEY に向ける"
swap_symlink "$KEY" "$ROOT/current"
mkdir -p "$(dirname "$KEYFILE")"
src_key >"$KEYFILE"

# 動いているプロセスの実行ファイルが <name> の組の下にある、またはそのリンクで起動された、
# あるいは引数にその組のパスを含む（node が組の下の JS を読んでいる）ときは 0。
# macOS の ps は PATH 上のリンクで起動したプロセスをそのリンクのパスで出し、実体の組は出さない。
set_busy() {
	local d="$1" name n args
	name="$(basename "$d")"
	running_from_any "$d" && return 0
	running_matching "/npm-global/$name/" && return 0
	for n in $(bin_names "$d"); do
		running_exact "$ROOT/current/bin/$n" && return 0
		running_exact "$d/bin/$n" && return 0
	done
	args="$(ps -axww -o args= 2>/dev/null || true)"
	case "$args" in
	*"/npm-global/$name/"* | *"$d/"*) return 0 ;;
	esac
	return 1
}

# 動いている MCP サーバーなどが読んでいるかもしれないので、1 つ前の組は残す。
# 同じ key で入れ直した（prev が KEY と同じ）ときは、実際の 1 つ前が分からないため、
# KEY 以外で mtime が最も新しい組を 1 つ前として残す。
if [ "$prev" = "$KEY" ]; then
	prev=""
	best=""
	for d in "$ROOT"/*/; do
		d="${d%/}"
		[ -L "$d" ] && continue
		[ "$(basename "$d")" = "$KEY" ] && continue
		if [ -z "$best" ] || [ "$d" -nt "$best" ]; then
			best="$d"
		fi
	done
	[ -z "$best" ] || prev="$(basename "$best")"
fi

log "使わなくなった組を削除"
for d in "$ROOT"/*/; do
	d="${d%/}"
	[ -L "$d" ] && continue
	name="$(basename "$d")"
	[ "$name" = "$KEY" ] && continue
	[ -n "$prev" ] && [ "$name" = "$prev" ] && continue
	if set_busy "$d"; then
		note "使用中のため残します: $d"
		gc_defer
		continue
	fi
	note "削除: $d"
	rm -rf "$d"
done

log "完了: npm の CLI を ${ROOT}/current に置きました"
note "各ユーザは ~/.config/shell/env.sh が PATH に入れる ${ROOT}/current/bin から使います"
