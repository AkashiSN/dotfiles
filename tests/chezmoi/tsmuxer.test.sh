#!/usr/bin/env bash
# tsMuxeR を入れる after_53 を、一時 HOME と偽の curl で流す。
set -u
# shellcheck source=../lib.sh
. "$(dirname "$0")/../lib.sh"

tmpl="$REPO/.chezmoiscripts/run_onchange_after_53-tsmuxer.sh.tmpl"
sha=bf90b608321f491b955fd9432000a8370c048e9c306e3a5833dfd75e5fa530e1

t="$(mktemp -d)"
trap 'rm -rf "$t"' EXIT

chezmoi_config "$t/chezmoi.toml" || fail "after_53: config"
render_as() {
	chezmoi --source "$REPO" --config "$t/chezmoi.toml" \
		--override-data "{\"chezmoi\":{\"os\":\"$1\",\"arch\":\"$2\"}}" execute-template <"$tmpl"
}

for p in "linux arm64" "linux amd64" "darwin amd64" "windows amd64"; do
	o="$(render_as "${p% *}" "${p#* }")" || fail "after_53: render $p"
	assert_eq "" "$o" "after_53: $p では空"
done

out="$(render_as darwin arm64)" || fail "after_53: render darwin arm64"
assert_eq "#!/bin/sh" "$(printf '%s\n' "$out" | head -n 1)" "after_53 shebang"
assert_contains "$out" "$sha" "after_53: zip のハッシュを固定する"
assert_contains "$out" "/releases/download/2.7.0/tsMuxer-2.7.0-mac.zip" "after_53: 版を固定する"

# 以降はスクリプトを実際に流す（shasum -a 256 と unzip は macOS のものを使う）。
[ "$(uname -s)" = Darwin ] || exit 0

script="$t/after53.sh"
printf '%s\n' "$out" >"$script"

# 偽 curl: -o の先へ FAKE_ZIP をコピーする。
mkdir -p "$t/stubs" "$t/zip"
cat >"$t/stubs/curl" <<'FAKE'
#!/bin/sh
while [ $# -gt 0 ]; do
	[ "$1" = -o ] && { cp "$FAKE_ZIP" "$2"; exit; }
	shift
done
exit 2
FAKE
chmod +x "$t/stubs/curl"
printf 'new\n' >"$t/zip/tsMuxeR"
(cd "$t/zip" && zip -q ../fake.zip tsMuxeR) || fail "after_53: 偽の zip を作れない"
export FAKE_ZIP="$t/fake.zip"
dir="$t/home/.local/libexec/bd-video"
run53() {
	HOME="$t/home" PATH="$t/stubs:/usr/bin:/bin" sh "$1" </dev/null 2>&1
}

mkdir -p "$dir"
printf 'old\n' >"$dir/tsMuxeR"
rc=0
o="$(run53 "$script")" || rc=$?
[ "$rc" -ne 0 ] || fail "after_53: ハッシュが違うのに成功した" "$o"
assert_contains "$o" "ハッシュが一致しない" "after_53: ハッシュが違えば理由を出して失敗する"
assert_eq "old" "$(cat "$dir/tsMuxeR")" "after_53: 失敗したら既にある tsMuxeR を変えない"
assert_eq "tsMuxeR" "$(ls -A "$dir")" "after_53: 失敗しても一時ファイルを残さない"

rm "$dir/tsMuxeR"
run53 "$script" >/dev/null && fail "after_53: ハッシュが違うのに成功した（未導入）"
assert_eq "" "$(ls -A "$dir")" "after_53: ハッシュが違えば何も置かない"

# ハッシュだけ偽の zip のものへ差し替えて、置くところまで通す。
fakesha="$(shasum -a 256 "$FAKE_ZIP" | cut -d' ' -f1)"
sed "s/$sha/$fakesha/" "$script" >"$t/after53-ok.sh"
grep -q "$fakesha" "$t/after53-ok.sh" || fail "after_53: ハッシュの差し替えに失敗"
printf 'old\n' >"$dir/tsMuxeR"
o="$(run53 "$t/after53-ok.sh")" || fail "after_53: 導入で失敗" "$o"
assert_eq "new" "$(cat "$dir/tsMuxeR")" "after_53: 既にある tsMuxeR を差し替える"
[ -x "$dir/tsMuxeR" ] || fail "after_53: 実行権限が無い"
assert_eq "tsMuxeR" "$(ls -A "$dir")" "after_53: 一時ファイルを残さない"

# 置き先が普通のファイルでなければ、触らずに断る（フォルダへの mv は、中へ移して成功してしまう）
for kind in folder link folder-link dangling; do
	rm -rf "$dir/tsMuxeR" "$t/elsewhere"
	mkdir "$t/elsewhere"
	printf 'old\n' >"$t/elsewhere/file"
	case $kind in
	folder) mkdir "$dir/tsMuxeR" ;;
	link) ln -s "$t/elsewhere/file" "$dir/tsMuxeR" ;;
	folder-link) ln -s "$t/elsewhere" "$dir/tsMuxeR" ;;
	dangling) ln -s "$t/elsewhere/nothing" "$dir/tsMuxeR" ;;
	esac
	before="$(ls -ld "$dir/tsMuxeR")"
	rc=0
	o="$(run53 "$t/after53-ok.sh")" || rc=$?
	[ "$rc" -ne 0 ] || fail "after_53: 置き先が $kind なのに成功した" "$o"
	assert_contains "$o" "普通のファイルではない" "after_53: 置き先が $kind なら理由を出す"
	assert_eq "" "$(printf '%s\n' "$o" | grep '入れました' || true)" "after_53: $kind で成功と言わない"
	assert_eq "$before" "$(ls -ld "$dir/tsMuxeR")" "after_53: $kind を変えない"
	assert_eq "file" "$(ls -A "$t/elsewhere")" "after_53: $kind の先に何も置かない"
	assert_eq "old" "$(cat "$t/elsewhere/file")" "after_53: $kind の先を変えない"
	assert_eq "tsMuxeR" "$(ls -A "$dir")" "after_53: $kind で一時ファイルを残さない"
done
