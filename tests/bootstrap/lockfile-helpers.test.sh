#!/usr/bin/env bash
# bootstrap/npm/bins.js と bootstrap/uv/lib.py の単体テストと、lib.sh の npm_pin_specs / uv_pin_specs。
# node / python3 が無い環境（apply 前のコンテナなど）では、その単体テストだけを飛ばす。
set -eu
# shellcheck source-path=SCRIPTDIR source=../lib.sh
. "$(dirname "$0")/../lib.sh"
# shellcheck source-path=SCRIPTDIR source=../../bootstrap/lib.sh
. "$REPO/bootstrap/lib.sh"

if command -v node >/dev/null 2>&1 && node --version >/dev/null 2>&1; then
	out="$(node --test "$REPO/bootstrap/npm/" 2>&1)" || fail "bins.test.js が失敗" "$out"
	echo "PASS: bootstrap/npm/bins.test.js"
else
	echo "SKIP: node が無いので bootstrap/npm/bins.test.js を飛ばす"
fi
if command -v python3 >/dev/null 2>&1; then
	out="$(python3 -I -m unittest discover -s "$REPO/bootstrap/uv" 2>&1)" || fail "test_lib.py が失敗" "$out"
	echo "PASS: bootstrap/uv/test_lib.py"
else
	echo "SKIP: python3 が無いので bootstrap/uv/test_lib.py を飛ばす"
fi

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
printf '{\n  "name": "x",\n  "dependencies": {\n    "@scope/a": "1.2.3",\n    "b": "4.5.6"\n  },\n  "devDependencies": {\n    "c": "7.8.9"\n  }\n}\n' >"$tmp/package.json"
assert_eq "@scope/a@1.2.3 b@4.5.6" "$(npm_pin_specs "$tmp/package.json" | tr '\n' ' ' | sed 's/ $//')" "npm_pin_specs: dependencies だけを <pkg>@<版> で出す"

mkdir -p "$tmp/uv/a" "$tmp/uv/b" "$tmp/uv/c"
printf '# 説明\n\npkg-a[x,y]==1.0  # 末尾のコメント\nignored==2\n' >"$tmp/uv/a/requirements.in"
printf 'pkg-b==3.0\n' >"$tmp/uv/b/requirements.in"
assert_eq "pkg-a[x,y]==1.0 pkg-b==3.0" "$(uv_pin_specs "$tmp/uv" | tr '\n' ' ' | sed 's/ $//')" "uv_pin_specs: 各 requirements.in の最初のパッケージ行（requirements.in の無いディレクトリは飛ばす）"

echo "ALL PASS"
