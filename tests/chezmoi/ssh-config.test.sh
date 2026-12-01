#!/usr/bin/env bash
# personal=false で個人のホスト・鍵を出さず、既定（true）では出すこと。
set -u
# shellcheck source=../lib.sh
. "$(dirname "$0")/../lib.sh"

tmpl="$REPO/private_dot_ssh/private_config.tmpl"

out="$(chezmoi_render "$tmpl" personal=false)" || fail "render personal=false"
assert_not_contains "$out" "AkashiSN" "no AkashiSN when personal=false"
assert_not_contains "$out" "Host gw-suita" "no gw-suita when personal=false"
assert_not_contains "$out" "Host truenas" "no truenas when personal=false"
assert_not_contains "$out" "1password_AkashiSN" "no personal key when personal=false"
assert_contains "$out" "Host *" "Host * remains"
assert_contains "$out" "Host gitlab.com" "gitlab.com remains"
assert_contains "$out" "Host github.com" "github.com remains"

out_default="$(chezmoi_render "$tmpl")" || fail "render default"
assert_contains "$out_default" "Host gw-suita" "default keeps gw-suita"
assert_contains "$out_default" "Host truenas" "default keeps truenas"
assert_contains "$out_default" "Host github.com github.com-AkashiSN" "default keeps github.com"
assert_contains "$out_default" "IdentityFile    ~/.ssh/1password_AkashiSN.pub" "default keeps key"

# 管理対象の一覧
managed_false="$(chezmoi_managed personal=false)" || fail "managed personal=false"
managed_true="$(chezmoi_managed)" || fail "managed default"
for f in .ssh/1password_AkashiSN.pub .ssh/1password_su-nishi.pub .ssh/allowed_signers .ssh/authorized_keys .ssh/gpg.pub; do
	assert_not_contains "$managed_false" "$f" "$f not managed when personal=false"
	assert_contains "$managed_true" "$f" "$f managed by default"
done
assert_contains "$managed_false" ".ssh/config" ".ssh/config managed when personal=false"

# chezmoi.toml に personal が無い（init 前）場合も既定（true）と同じに出す
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
: >"$tmp/chezmoi.toml"
out_nodata="$(chezmoi --source "$REPO" --config "$tmp/chezmoi.toml" execute-template <"$tmpl")" || fail "render no data"
assert_contains "$out_nodata" "Host gw-suita" "fallback without data"

# portfwd: クライアント名を SetEnv と RemoteForward のソケット名に入れる（docs/portfwd-cheatsheet.md）
render_with_client() {
	printf '[data]\npersonal = true\nportfwd_client = "%s"\n' "$1" >"$tmp/client.toml"
	chezmoi --source "$REPO" --config "$tmp/client.toml" execute-template <"$tmpl"
}
out_client="$(render_with_client pc-a)" || fail "render portfwd_client=pc-a"
assert_contains "$out_client" "SetEnv          LC_PORTFWD_HOST=develop-server LC_PORTFWD_CLIENT=pc-a" "SetEnv carries client name on one line"
assert_contains "$out_client" "RemoteForward   /run/user/1000/portfwd-pc-a.sock 127.0.0.1:55999" "RemoteForward uses per-client socket"
setenv_lines="$(printf '%s\n' "$out_client" | sed -n '/^Host develop-server$/,/^Host /p' | grep -c '^ *SetEnv ')"
assert_eq "1" "$setenv_lines" "develop-server has a single SetEnv line"
out_bad="$(render_with_client 'bad/name')" || fail "render portfwd_client=bad/name"
assert_not_contains "$out_bad" "LC_PORTFWD_CLIENT" "invalid client name is not emitted"
assert_contains "$out_bad" "RemoteForward   /run/user/1000/portfwd.sock 127.0.0.1:55999" "invalid client name keeps legacy socket"
out_host="$(chezmoi --source "$REPO" --config "$tmp/chezmoi.toml" execute-template <"$tmpl")" || fail "render hostname default"
assert_contains "$out_host" "LC_PORTFWD_CLIENT=" "client name defaults to hostname"
# chezmoi init で config を作り直しても、手で書いた portfwd_client を引き継ぐ
printf '[data]\npersonal = true\nportfwd_client = "pc-a"\n' >"$tmp/keep.toml"
kept="$(chezmoi --config "$tmp/keep.toml" execute-template --init <"$REPO/.chezmoi.toml.tmpl")" || fail "render chezmoi.toml with portfwd_client"
assert_contains "$kept" 'portfwd_client = "pc-a"' "chezmoi init keeps portfwd_client"
