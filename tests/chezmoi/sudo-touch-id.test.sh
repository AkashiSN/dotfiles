#!/usr/bin/env bash
# sudo の Touch ID を配置する after_43 を、パスを一時ディレクトリへ差し替え、偽の sudo で流す。
set -u
# shellcheck source=../lib.sh
. "$(dirname "$0")/../lib.sh"

out="$(chezmoi_render "$REPO/.chezmoiscripts/run_after_43-sudo-touch-id.sh.tmpl")" || fail "render after_43"
if [ "$(uname -s)" != Darwin ]; then
	assert_eq "" "$out" "after_43: macOS 以外では空"
	exit 0
fi
assert_eq "#!/bin/sh" "$(printf '%s\n' "$out" | head -n 1)" "after_43 shebang"

t="$(mktemp -d)"
trap 'rm -rf "$t"' EXIT
mkdir -p "$t/stubs"
script="$t/after43.sh"
printf '%s\n' "$out" | sed \
	-e "s#^SRC=.*#SRC=$t/src.so#" \
	-e "s#^LIB=.*#LIB=$t/lib/pam_reattach.so#" \
	-e "s#^PAM_SUDO=.*#PAM_SUDO=$t/sudo#" \
	-e "s#^DEST=.*#DEST=$t/sudo_local#" \
	-e "s#/usr/bin/sudo -n#$t/stubs/sudo -n#" \
	-e "s#-o root -g wheel ##" >"$script"
for v in SRC LIB PAM_SUDO DEST; do
	grep -q "^$v=$t/" "$script" || fail "after_43: $v の差し替えに失敗"
done
grep -q -- '-o root' "$script" && fail "after_43: install の差し替えに失敗"
grep -q '/usr/bin/sudo' "$script" && fail "after_43: sudo の差し替えに失敗"

# 偽 sudo: 引数の 1 つ目を記録する。`-n true` は通り、配置後の確認（-n /usr/bin/true）は
# FAKE_VERIFY_FAIL=1 で失敗する。それ以外はそのまま実行する。
cat >"$t/stubs/sudo" <<'FAKE'
#!/bin/sh
echo "sudo $1 $2" | head -n 1 >>"$CALLS"
if [ "$1" = -n ]; then
	[ "$2" = true ] || [ "${FAKE_VERIFY_FAIL:-0}" = 0 ]
	exit
fi
exec "$@"
FAKE
chmod +x "$t/stubs/sudo"
export CALLS="$t/calls"
run43() {
	: >"$CALLS"
	PATH="$t/stubs:/usr/bin:/bin" sh "$script" </dev/null 2>&1
}
reset() {
	rm -rf "${t:?}/lib" "$t/sudo_local"
	echo v1 >"$t/src.so"
	echo "auth include sudo_local" >"$t/sudo"
}

reset
o="$(run43)" || fail "after_43: 配置で失敗" "$o"
assert_eq "v1" "$(cat "$t/lib/pam_reattach.so")" "after_43: モジュールをコピーする"
assert_eq "auth optional $t/lib/pam_reattach.so ignore_ssh;auth sufficient pam_tid.so;" \
	"$(grep -v '^#' "$t/sudo_local" | tr -s ' ' | tr '\n' ';')" "after_43: reattach を tid より前に置く"
assert_eq "" "$(find "$t" -name '*.new')" "after_43: 一時ファイルを残さない"

run43 >/dev/null || fail "after_43: 2 回目で失敗"
assert_eq "" "$(cat "$CALLS")" "after_43: 配置済みなら sudo を呼ばない"

echo v2 >"$t/src.so"
run43 >/dev/null || fail "after_43: 更新で失敗"
assert_eq "v2" "$(cat "$t/lib/pam_reattach.so")" "after_43: モジュールの更新を反映する"

reset
o="$(FAKE_VERIFY_FAIL=1 run43)" || fail "after_43: 確認の失敗で apply を止めた" "$o"
[ ! -e "$t/sudo_local" ] || fail "after_43: 確認に失敗したのに sudo_local が残った"
assert_contains "$o" "パスワードで使える" "after_43: 確認に失敗したら sudo_local を消して案内する"

reset
printf '# x\nauth sufficient pam_other.so\n' >"$t/sudo_local"
o="$(run43)" || fail "after_43: 独自設定で失敗" "$o"
assert_contains "$(cat "$t/sudo_local")" "pam_other.so" "after_43: 独自の sudo_local を上書きしない"
assert_eq "" "$(cat "$CALLS")" "after_43: 独自設定なら sudo を呼ばない"

reset
echo "auth sufficient pam_tid.so" >"$t/sudo_local"
run43 >/dev/null || fail "after_43: pam_tid だけの設定で失敗"
assert_contains "$(cat "$t/sudo_local")" "pam_reattach.so" "after_43: pam_tid だけの sudo_local は置き換える"

reset
rm "$t/src.so"
o="$(run43)" || fail "after_43: モジュール無しで失敗" "$o"
[ ! -e "$t/sudo_local" ] || fail "after_43: モジュールが無いのに sudo_local を置いた"
assert_contains "$o" "pam-reattach が無い" "after_43: モジュールが無ければ見送る"

reset
o="$(DOTFILES_SHARED_SKIP=1 run43)" || fail "after_43: SKIP で失敗" "$o"
assert_eq "" "$(cat "$CALLS")" "after_43: SKIP なら sudo を呼ばない"

reset
echo "auth required pam_opendirectory.so" >"$t/sudo"
run43 >/dev/null || fail "after_43: sudo_local 非対応で失敗"
[ ! -e "$t/sudo_local" ] || fail "after_43: sudo_local を読まない macOS で配置した"
echo "PASS: after_43: sudo_local を読まない macOS では何もしない"
