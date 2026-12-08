#!/usr/bin/env bash
# bootstrap/21-shared-tenv.sh / 22-shared-agmsg.sh と、ユーザ側（run_after_21 / run_after_40）のテスト。
# /opt は触らず SHARED_ROOT / HOME を一時ディレクトリへ向ける。curl / git / ps は偽物に差し替える。
set -eu
# shellcheck source-path=SCRIPTDIR source=../lib.sh
. "$(dirname "$0")/../lib.sh"

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

export SHARED_ROOT="$tmp/opt" BOOTSTRAP_ALLOW_NONROOT=1
export DOTFILES_SRC="$tmp/src"
unset GITHUB_TOKEN DOTFILES_SHARED_FORCE DOTFILES_STATE_COMMIT FAKE_CURL_FAIL FAKE_GIT_COMMIT
mkdir -p "$tmp/src/bootstrap"
cp "$REPO/bootstrap/lib.sh" "$tmp/src/bootstrap/"
fake_shared_aqua_step "$tmp/src/bootstrap"
export FAKE_LOG="$tmp/log"
: >"$FAKE_LOG"
keys="$SHARED_ROOT/dotfiles-shared/keys"

# ================= 21-shared-tenv =================
TSTEP="$tmp/src/bootstrap/21-shared-tenv.sh"
VFILE="$tmp/src/bootstrap/tenv-versions.txt"
cp "$REPO/bootstrap/21-shared-tenv.sh" "$TSTEP" 2>/dev/null || fail "bootstrap/21-shared-tenv.sh が無い"
[ -f "$REPO/bootstrap/tenv-versions.txt" ] || fail "bootstrap/tenv-versions.txt が無い"
TROOT="$SHARED_ROOT/tenv"

# リポジトリの tenv-versions.txt は、どの版も 4 つのプラットフォームの行がそろっている
while IFS= read -r v; do
	for plat in darwin_arm64 darwin_amd64 linux_amd64 linux_arm64; do
		sed 's/#.*//' "$REPO/bootstrap/tenv-versions.txt" | awk -v v="$v" -v p="$plat" '$1 == v && $2 == p && $3 ~ /^[0-9a-f]+$/ && length($3) == 64 { ok = 1 } END { exit !ok }' ||
			fail "tenv-versions.txt に $v の $plat の SHA256 が無い"
	done
done < <(sed 's/#.*//' "$REPO/bootstrap/tenv-versions.txt" | awk 'NF { print $1 }' | sort -u)
echo "PASS: tenv-versions.txt: どの版も 4 つのプラットフォームの SHA256 がある"

case "$(uname -s)" in Darwin) tos=darwin ;; *) tos=linux ;; esac
case "$(uname -m)" in x86_64 | amd64) tarch=amd64 ;; *) tarch=arm64 ;; esac
TPLAT="${tos}_${tarch}"
[ "$TPLAT" = linux_amd64 ] && OTHER=darwin_arm64 || OTHER=linux_amd64

# 偽の zip（中身は版を出す terraform）。nobin は terraform を含まない zip。
zips="$tmp/zips"
mkdir -p "$zips"
mkzip() { # mkzip <版> [nobin]
	python3 - "$zips/terraform_$1_${TPLAT}.zip" "$1" "${2:-}" <<'PY'
import sys, zipfile
path, ver, nobin = sys.argv[1:4]
with zipfile.ZipFile(path, "w") as z:
    z.writestr("LICENSE.txt", "x\n")
    if not nobin:
        info = zipfile.ZipInfo("terraform")
        info.external_attr = 0o755 << 16
        z.writestr(info, "#!/bin/sh\necho Terraform v%s\n" % ver)
PY
}
zsha() { if command -v shasum >/dev/null 2>&1; then shasum -a 256 "$1"; else sha256sum "$1"; fi | awk '{ print $1 }'; }
for v in 1.0.0 2.0.0 3.0.0; do mkzip "$v"; done
mkzip 4.0.0 nobin
sha() { zsha "$zips/terraform_$1_${TPLAT}.zip"; }
other_sha=0000000000000000000000000000000000000000000000000000000000000000
line() { printf '%s %s %s\n%s %s %s\n' "$1" "$TPLAT" "${2:-$(sha "$1")}" "$1" "$OTHER" "$other_sha"; }

fakebin="$tmp/fakecurl"
mkdir -p "$fakebin"
cat >"$fakebin/curl" <<'FAKE'
#!/usr/bin/env bash
out="" url=""
while [ $# -gt 0 ]; do
	case "$1" in
	-o) out="$2"; shift ;;
	-*) ;;
	*) url="$1" ;;
	esac
	shift
done
echo "curl $url" >>"$FAKE_LOG"
[ -n "${FAKE_CURL_FAIL:-}" ] && exit 22
cp "$FAKE_ZIPS/$(basename "$url")" "$out" 2>/dev/null || exit 22
FAKE
chmod +x "$fakebin/curl"
export FAKE_ZIPS="$zips"
trun() { PATH="$fakebin:$PATH" bash "$TSTEP" 2>&1; }

rc=0
bash "$TSTEP" --check || rc=$?
assert_eq "1" "$rc" "tenv --check: キーが無ければ 1"

# 行の書式が違えば、何も作らずに止まる
printf '1.0.0\n' >"$VFILE"
rc=0
out="$(trun)" || rc=$?
[ "$rc" -ne 0 ] || fail "tenv: SHA256 の無い行で成功した"
assert_contains "$out" "<版> <os>_<arch> <sha256>" "tenv: 書式の違う行を示して止まる"
[ ! -e "$TROOT" ] && [ ! -e "$keys/21" ] || fail "tenv: 書式が違うのに何かを作った"
# このプラットフォームの行が無い版があれば、何も作らずに止まる
{
	line 1.0.0
	printf '2.0.0 %s %s\n' "$OTHER" "$other_sha"
} >"$VFILE"
rc=0
out="$(trun)" || rc=$?
[ "$rc" -ne 0 ] || fail "tenv: このプラットフォームの SHA256 が無いのに成功した"
assert_contains "$out" "2.0.0 の $TPLAT" "tenv: SHA256 の無い版とプラットフォームを名指しする"
[ ! -e "$TROOT/Terraform/1.0.0" ] || fail "tenv: 行がそろう前に版を入れた"

{
	echo '# comment'
	line 1.0.0
	line 2.0.0 | sed 's/$/ # trailing/'
	echo
} >"$VFILE"
: >"$FAKE_LOG"
out="$(trun)" || fail "tenv の通常の実行が失敗" "$out"
[ "$("$TROOT/Terraform/1.0.0/terraform")" = "Terraform v1.0.0" ] && [ -x "$TROOT/Terraform/2.0.0/terraform" ] || fail "tenv: 版が入っていない"
l="$(cat "$FAKE_LOG")"
assert_contains "$l" "curl https://releases.hashicorp.com/terraform/1.0.0/terraform_1.0.0_${TPLAT}.zip" "tenv: このプラットフォームの zip を releases.hashicorp.com から取る"
assert_not_contains "$l" "comment" "tenv: コメントを版として扱わない"
[ -z "$(find "$TROOT" -maxdepth 1 -name '.tmp.*')" ] || fail "tenv: 一時ディレクトリが残った"
k21="$(cat "$keys/21")"
rc=0
bash "$TSTEP" --check || rc=$?
assert_eq "0" "$rc" "tenv --check: 実行後は 0"
: >"$FAKE_LOG"
out="$(trun)" || fail "tenv: 再実行が失敗" "$out"
assert_eq "" "$(cat "$FAKE_LOG")" "tenv: 導入済みの版は取得しない"
{
	line 1.0.0
	line 2.0.0 "$(sha 3.0.0)"
} >"$VFILE"
bash "$TSTEP" --check || fail "tenv --check: SHA256 だけの変更で 1 になった（導入済みの版は取り直さないので、キーは版の一覧から作る）"
line 1.0.0 >"$VFILE"
rc=0
bash "$TSTEP" --check || rc=$?
assert_eq "1" "$rc" "tenv --check: 版の一覧を変えれば 1"
{
	line 1.0.0
	line 2.0.0
} >"$VFILE"
bash "$TSTEP" --check || fail "tenv: 同じ一覧に戻したのに 1"

# 失敗: 前の版とキーは壊れない。新しい版の中途半端な dir は残らない
tfail() { # tfail <説明> <期待する出力> [env...]
	local what="$1" want="$2" rc=0 out
	shift 2
	out="$(env "$@" PATH="$fakebin:$PATH" bash "$TSTEP" 2>&1)" || rc=$?
	[ "$rc" -ne 0 ] || fail "tenv $what: 成功した"
	assert_contains "$out" "$want" "tenv $what: 理由を出して非 0"
	assert_eq "$k21" "$(cat "$keys/21")" "tenv $what: キーは変わらない"
	[ ! -e "$TROOT/Terraform/3.0.0" ] && [ ! -e "$TROOT/Terraform/4.0.0" ] || fail "tenv $what: 中途半端な版が残った"
	[ -x "$TROOT/Terraform/2.0.0/terraform" ] && [ -x "$TROOT/Terraform/1.0.0/terraform" ] || fail "tenv $what: 前の版を消した"
	[ -z "$(find "$TROOT" -maxdepth 1 -name '.tmp.*')" ] || fail "tenv $what: 一時ディレクトリが残った"
}
{
	line 1.0.0
	line 3.0.0 "$(sha 1.0.0)"
} >"$VFILE"
tfail "SHA256 の不一致" "SHA256 と合いません"
{
	line 1.0.0
	line 4.0.0
} >"$VFILE"
tfail "terraform の無い zip" "zip に terraform がありません"
{
	line 1.0.0
	line 3.0.0
} >"$VFILE"
tfail "取得の失敗" "取得できません" FAKE_CURL_FAIL=1
echo "PASS: tenv: 失敗しても前の版とキーは変わらず、非 0"

# 成功: 一覧に無い 2.0.0 を消す
out="$(trun)" || fail "tenv: 3.0.0 の実行が失敗" "$out"
[ -x "$TROOT/Terraform/3.0.0/terraform" ] && [ ! -e "$TROOT/Terraform/2.0.0" ] || fail "tenv: 一覧に無い版を消していない"
assert_no_group_other_write "tenv" "$TROOT" "$TROOT/Terraform" "$TROOT/Terraform/3.0.0" "$TROOT/Terraform/3.0.0/terraform"
echo "PASS: tenv: 一覧に無い版を消す"

# 動いている版は消さない（macOS 形式の ps のときだけ）
if [ ! -d /proc/self ]; then
	mkdir -p "$tmp/psbin"
	cat >"$tmp/psbin/ps" <<FAKE
#!/usr/bin/env bash
printf '%s\n' "$TROOT/Terraform/1.0.0/terraform"
FAKE
	chmod +x "$tmp/psbin/ps"
	line 3.0.0 >"$VFILE"
	PATH="$tmp/psbin:$fakebin:$PATH" bash "$TSTEP" >/dev/null 2>&1 || fail "busy: 実行が失敗"
	[ -d "$TROOT/Terraform/1.0.0" ] || fail "動いている版を消した"
	printf '#!/usr/bin/env bash\nexit 0\n' >"$tmp/psbin/ps"
	PATH="$tmp/psbin:$fakebin:$PATH" bash "$TSTEP" >/dev/null 2>&1 || fail "idle: 実行が失敗"
	[ ! -e "$TROOT/Terraform/1.0.0" ] || fail "止まった版が残った"
	echo "PASS: tenv: 動いている版は消さず、止まれば消す"
fi

# ================= 22-shared-agmsg =================
ASTEP="$tmp/src/bootstrap/22-shared-agmsg.sh"
cp "$REPO/bootstrap/22-shared-agmsg.sh" "$ASTEP" 2>/dev/null || fail "bootstrap/22-shared-agmsg.sh が無い"
ROOT="$SHARED_ROOT/agmsg"
ver="$(sed -n 's/^AGMSG_VERSION="\(.*\)"$/\1/p' "$ASTEP")"
commit="$(sed -n 's/^AGMSG_COMMIT="\(.*\)"$/\1/p' "$ASTEP")"
printf '%s' "$commit" | grep -Eq '^[0-9a-f]{40}$' || fail "AGMSG_COMMIT が 40 桁の 16 進でない: $commit"
[ "$(grep -n '^AGMSG_VERSION=' "$ASTEP" | cut -d: -f1)" -eq "$(($(grep -n '^AGMSG_COMMIT=' "$ASTEP" | cut -d: -f1) - 1))" ] || fail "AGMSG_COMMIT が AGMSG_VERSION の直後の行でない"

# 偽の git: clone は src を作り、rev-parse は FAKE_GIT_COMMIT（既定は宣言どおり）を返す。
gitbin="$tmp/fakegit"
mkdir -p "$gitbin"
cat >"$gitbin/git" <<'FAKE'
#!/usr/bin/env bash
echo "git $* | cwd=$PWD GIT_CONFIG_GLOBAL=${GIT_CONFIG_GLOBAL:-} NOSYSTEM=${GIT_CONFIG_NOSYSTEM:-} PROMPT=${GIT_TERMINAL_PROMPT:-}" >>"$FAKE_LOG"
args=("$@")
for a in "${args[@]}"; do
	case "$a" in
	clone)
		dest="${args[$((${#args[@]} - 1))]}"
		mkdir -p "$dest/.git"
		printf '#!/bin/sh\necho install\n' >"$dest/install.sh"
		chmod 777 "$dest/install.sh"
		printf '%s\n' "$FAKE_GIT_VERSION" >"$dest/VERSION"
		exit 0
		;;
	rev-parse)
		echo "${FAKE_GIT_COMMIT:-$FAKE_GIT_WANT}"
		exit 0
		;;
	esac
done
exit 2
FAKE
chmod +x "$gitbin/git"
export FAKE_GIT_WANT="$commit" FAKE_GIT_VERSION="$ver"
arun() { PATH="$gitbin:$PATH" bash "$ASTEP" 2>&1; }

rc=0
bash "$ASTEP" --check || rc=$?
assert_eq "1" "$rc" "agmsg --check: キーが無ければ 1"

# commit が違えば置かない
rc=0
out="$(FAKE_GIT_COMMIT=0000000000000000000000000000000000000000 arun)" || rc=$?
[ "$rc" -ne 0 ] || fail "agmsg: commit が違うのに成功した"
assert_contains "$out" "commit" "agmsg: commit の食い違いを伝える"
[ ! -e "$ROOT/current" ] && [ ! -e "$ROOT/$ver" ] && [ ! -e "$keys/22" ] || fail "agmsg: commit が違うのに current / 版 / キーを置いた"
[ -z "$(ls -A "$ROOT" 2>/dev/null)" ] || fail "agmsg: 作業ディレクトリが残った: $(ls -A "$ROOT")"
echo "PASS: agmsg: 取得した commit が宣言と違えば置かず、非 0"

out="$(arun)" || fail "agmsg の通常の実行が失敗" "$out"
[ -x "$ROOT/$ver/install.sh" ] && [ -f "$ROOT/$ver/VERSION" ] || fail "agmsg: 版が置かれていない"
[ ! -e "$ROOT/$ver/.git" ] || fail "agmsg: .git を残した"
assert_eq "$ver" "$(readlink "$ROOT/current")" "agmsg: current が版を指す"
assert_eq "$commit" "$(cat "$ROOT/$ver/.agmsg-commit")" "agmsg: 取得した commit を記録する"
# 偽の git は install.sh を 777 で作る。置いた後はグループ・他人の書込が外れている。
perm="$(ls -ld "$ROOT/$ver/install.sh")"
[ "${perm:5:1}" = "-" ] && [ "${perm:8:1}" = "-" ] || fail "agmsg: グループ・他人に書込権限が残った" "$perm"
echo "PASS: agmsg: グループ・他人の書込権限を外す"
assert_contains "$(cat "$FAKE_LOG")" "clone -q --depth 1 --branch v$ver" "agmsg: tag を浅く clone する"
assert_contains "$(cat "$FAKE_LOG")" "| cwd=/ " "agmsg: ルートへ移ってから流す"
assert_contains "$(cat "$FAKE_LOG")" "GIT_CONFIG_GLOBAL=/dev/null NOSYSTEM=1 PROMPT=0" "agmsg: git はユーザの gitconfig を読まない"
bash "$ASTEP" --check || fail "agmsg --check: 実行後は 0"
: >"$FAKE_LOG"
arun >/dev/null || fail "agmsg: 再実行が失敗"
assert_not_contains "$(cat "$FAKE_LOG")" "clone" "agmsg: 配置済みなら取り直さない"

# 止められた実行の作業ディレクトリは、次の実行で片付ける
mkdir -p "$ROOT/.tmp.ORPHAN"
arun >/dev/null || fail "agmsg: 孤児の作業ディレクトリがある状態の再実行が失敗"
[ ! -e "$ROOT/.tmp.ORPHAN" ] || fail "agmsg: 孤児の作業ディレクトリを片付けていない"
echo "PASS: agmsg: 残った作業ディレクトリを片付ける"

# 版を上げる: 1 つ前を残し、それ以前を消す。動いている版は消さない
cp "$ASTEP" "$tmp/astep.orig"
bump() { # 版 commit
	sed -i.bak -e "s|^AGMSG_VERSION=.*|AGMSG_VERSION=\"$1\"|" -e "s|^AGMSG_COMMIT=.*|AGMSG_COMMIT=\"$2\"|" "$ASTEP" && rm "$ASTEP.bak"
}
c2=2222222222222222222222222222222222222222
c3=3333333333333333333333333333333333333333
c4=4444444444444444444444444444444444444444
bump 9.0.0 "$c2"
FAKE_GIT_WANT="$c2" FAKE_GIT_VERSION=9.0.0 arun >/dev/null || fail "agmsg: 9.0.0 の実行が失敗"
assert_eq "9.0.0" "$(readlink "$ROOT/current")" "agmsg: 版を上げると current が付け替わる"
[ -d "$ROOT/$ver" ] || fail "agmsg: 1 つ前の版を消した"
bump 9.1.0 "$c3"
FAKE_GIT_WANT="$c3" FAKE_GIT_VERSION=9.1.0 arun >/dev/null || fail "agmsg: 9.1.0 の実行が失敗"
[ ! -e "$ROOT/$ver" ] && [ -d "$ROOT/9.0.0" ] && [ -d "$ROOT/9.1.0" ] || fail "agmsg: 1 つ前を残し、それ以前を消すのに違う"
echo "PASS: agmsg: 1 つ前の版を残し、それ以前を消す"
# 取得に失敗したら current は動かない
bump 9.2.0 "$c4"
rc=0
out="$(FAKE_GIT_WANT="$c4" FAKE_GIT_COMMIT="$c2" FAKE_GIT_VERSION=9.2.0 arun)" || rc=$?
[ "$rc" -ne 0 ] || fail "agmsg: 版を上げる途中の commit 不一致で成功した"
assert_eq "9.1.0" "$(readlink "$ROOT/current")" "agmsg: commit 不一致では current が動かない"
[ ! -e "$ROOT/9.2.0" ] || fail "agmsg: 不一致の版を置いた"
if [ ! -d /proc/self ]; then
	mkdir -p "$tmp/psbin2"
	printf '#!/usr/bin/env bash\nprintf "%%s\\n" "bash %s/9.0.0/scripts/watch.sh"\n' "$ROOT" >"$tmp/psbin2/ps"
	chmod +x "$tmp/psbin2/ps"
	bump 9.3.0 "$c4"
	PATH="$tmp/psbin2:$gitbin:$PATH" FAKE_GIT_WANT="$c4" FAKE_GIT_VERSION=9.3.0 bash "$ASTEP" >/dev/null 2>&1 || fail "agmsg busy: 実行が失敗"
	[ -d "$ROOT/9.0.0" ] || fail "agmsg: 動いている版を消した"
	[ -d "$ROOT/9.1.0" ] || fail "agmsg: 1 つ前の版を消した（動いている版があるとき）"
	echo "PASS: agmsg: 動いている版は消さない"
fi
cp "$tmp/astep.orig" "$ASTEP"

# ================= ユーザ側: tenv =================
cfg="$tmp/chezmoi.toml"
chezmoi_config "$cfg"
# shellcheck source-path=SCRIPTDIR source=../../.chezmoitemplates/tenv-link.sh
. "$REPO/.chezmoitemplates/tenv-link.sh"
# shellcheck source-path=SCRIPTDIR source=../../bootstrap/lib.sh
. "$REPO/bootstrap/lib.sh"
note() { :; }
SH="$tmp/shared-tenv/Terraform"
UH="$tmp/home-tenv/Terraform"
mkshared() {
	rm -rf "$tmp/shared-tenv" "$tmp/home-tenv"
	for v in 1.0.0 2.0.0; do
		mkdir -p "$SH/$v"
		printf '#!/bin/sh\n' >"$SH/$v/terraform"
		chmod +x "$SH/$v/terraform"
	done
	mkdir -p "$SH/3.0.0" # 実行ファイル無し: 共有側が壊れている
}
mkshared
# 実ファイルが 1.0.0 にあり（共有が覆う）、0.9.0 は共有に無い
mkdir -p "$UH/1.0.0" "$UH/0.9.0"
printf 'own' >"$UH/1.0.0/terraform"
printf 'own' >"$UH/0.9.0/terraform"
printf 'x' >"$UH/1.0.0/last-use.txt"
tenv_link_shared "$SH" "$UH"
[ -L "$UH/1.0.0/terraform" ] && [ "$(readlink "$UH/1.0.0/terraform")" = "$SH/1.0.0/terraform" ] || fail "tenv user: 共有が覆う実ファイルを symlink に替えていない"
[ -L "$UH/2.0.0/terraform" ] || fail "tenv user: 無い版を symlink していない"
[ -f "$UH/0.9.0/terraform" ] && [ ! -L "$UH/0.9.0/terraform" ] || fail "tenv user: 共有が覆わない版を触った"
[ ! -e "$UH/3.0.0" ] || fail "tenv user: 実行ファイルの無い共有の版を link した"
[ -f "$UH/1.0.0/last-use.txt" ] || fail "tenv user: ユーザの last-use.txt を消した"
echo "PASS: tenv user: 共有が覆う版だけ symlink にし、他は触らない"
# 動いているなら実ファイルを残す
mkshared
mkdir -p "$UH/1.0.0"
printf 'own' >"$UH/1.0.0/terraform"
running_exact() { return 1; }
running_matching() {
	case "$1" in */Terraform/1.0.0/*) return 0 ;; esac
	return 1
}
running_args_matching() { return 1; }
tenv_link_shared "$SH" "$UH"
[ -f "$UH/1.0.0/terraform" ] && [ ! -L "$UH/1.0.0/terraform" ] || fail "tenv user: 動いている実ファイルを消した"
[ -L "$UH/2.0.0/terraform" ] || fail "tenv user: 動いている版があっても他の版は link する"
running_matching() { return 1; }
tenv_link_shared "$SH" "$UH"
[ -L "$UH/1.0.0/terraform" ] || fail "tenv user: 止まった次回に symlink へ替わらない"
echo "PASS: tenv user: 動いている実ファイルは残し、次回に替える"
# 共有から消えた版の dangling symlink を外す
rm -rf "$SH/2.0.0"
tenv_link_shared "$SH" "$UH"
[ ! -e "$UH/2.0.0/terraform" ] && [ ! -L "$UH/2.0.0/terraform" ] || fail "tenv user: dangling symlink が残った"
[ -L "$UH/1.0.0/terraform" ] || fail "tenv user: 生きている symlink を外した"
echo "PASS: tenv user: 共有から消えた版の dangling symlink を外す"

# テンプレート: 共有が揃っていないときは何もしない
script="$tmp/run21.sh"
chezmoi --source "$REPO" --config "$cfg" execute-template <"$REPO/.chezmoiscripts/run_after_21-tenv-verify.sh.tmpl" |
	sed -e "s#^SHARED_TENV=.*#SHARED_TENV=$tmp/s21/tenv#" -e "s#^SHARED_TENV_KEY=.*#SHARED_TENV_KEY=$tmp/s21/keys/21#" >"$script"
grep -q "^SHARED_TENV=$tmp/s21" "$script" || fail "run_after_21: 共有側のパスの差し替えに失敗"
bash -n "$script" || fail "run_after_21: 構文エラー"
h21="$tmp/h21"
mkdir -p "$h21/.tenv/Terraform/1.0.0" "$tmp/s21/tenv/Terraform/1.0.0" "$tmp/s21/keys"
printf 'own' >"$h21/.tenv/Terraform/1.0.0/terraform"
printf '#!/bin/sh\n' >"$tmp/s21/tenv/Terraform/1.0.0/terraform"
chmod +x "$tmp/s21/tenv/Terraform/1.0.0/terraform"
runu() { HOME="$h21" TENV_ROOT="" XDG_CACHE_HOME="" PATH="$tmp/psbin3:/usr/bin:/bin" bash "$script" 2>&1; }
mkdir -p "$tmp/psbin3"
printf '#!/usr/bin/env bash\nexit 0\n' >"$tmp/psbin3/ps"
chmod +x "$tmp/psbin3/ps"
runu >/dev/null || fail "run_after_21 (キー無し) が失敗"
[ ! -L "$h21/.tenv/Terraform/1.0.0/terraform" ] || fail "run_after_21: キーが無いのに共有へ向けた"
echo k >"$tmp/s21/keys/21"
runu >/dev/null || fail "run_after_21 が失敗"
[ -L "$h21/.tenv/Terraform/1.0.0/terraform" ] || fail "run_after_21: 揃っているのに共有へ向けない"
echo "PASS: run_after_21: 共有が揃っているときだけ共有へ向ける"

# ================= ユーザ側: run_after_40 の agmsg =================
script40="$tmp/run40.sh"
chezmoi --source "$REPO" --config "$cfg" execute-template <"$REPO/.chezmoiscripts/run_after_40-ai-assistants.sh.tmpl" |
	sed -e "s#^SHARED_AGMSG=.*#SHARED_AGMSG=$tmp/s40/agmsg#" -e "s#^SHARED_AGMSG_KEY=.*#SHARED_AGMSG_KEY=$tmp/s40/keys/22#" >"$script40"
grep -q "^SHARED_AGMSG=$tmp/s40" "$script40" || fail "run_after_40: 共有側のパスの差し替えに失敗"
bash -n "$script40" || fail "run_after_40: 構文エラー"
stubs="$tmp/stubs40"
mkdir -p "$stubs" "$tmp/h40"
export CALLS="$tmp/calls40"
for c in codegraph uv graphify kiro-cli curl npm fnm claude codex aqua; do
	cat >"$stubs/$c" <<'FAKE'
#!/usr/bin/env bash
echo "$(basename "$0") $*" >>"$CALLS"
case " ${FAKE_FAIL:-} " in *" $(basename "$0"):${1:-} "*) exit 1 ;; esac
[ "$(basename "$0")" = aqua ] && exit 1
exit 0
FAKE
	chmod +x "$stubs/$c"
done
run40() {
	: >"$CALLS"
	HOME="$tmp/h40" XDG_DATA_HOME="" XDG_CONFIG_HOME="" XDG_CACHE_HOME="" PATH="$stubs:/usr/bin:/bin" bash "$script40" 2>&1
}
# 共有側なし: setup.sh をユーザ単位で取る
run40 >/dev/null || fail "run_after_40 (共有なし) が失敗"
assert_contains "$(cat "$CALLS")" "setup.sh" "agmsg: 共有側が無ければユーザ単位で setup.sh"
# 共有側あり: current/install.sh を流し、setup.sh は取らない
mkdir -p "$tmp/s40/agmsg/9.9.9" "$tmp/s40/keys"
cat >"$tmp/s40/agmsg/9.9.9/install.sh" <<'FAKE'
#!/usr/bin/env bash
echo "shared-install $*" >>"$CALLS"
[ -z "${FAKE_INSTALL_FAIL:-}" ]
FAKE
chmod +x "$tmp/s40/agmsg/9.9.9/install.sh"
echo 9.9.9 >"$tmp/s40/agmsg/9.9.9/VERSION"
echo cafe >"$tmp/s40/agmsg/9.9.9/.agmsg-commit"
ln -s 9.9.9 "$tmp/s40/agmsg/current"
run40 >/dev/null || fail "run_after_40 (キー無し) が失敗"
assert_not_contains "$(cat "$CALLS")" "shared-install" "agmsg: キーが無ければ共有側を使わない"
echo k >"$tmp/s40/keys/22"
rm -rf "$tmp/h40/.cache"
run40 >/dev/null || fail "run_after_40 (共有あり) が失敗"
c="$(cat "$CALLS")"
assert_contains "$c" "shared-install --cmd agmsg" "agmsg: 共有側の install.sh を流す"
assert_not_contains "$c" "setup.sh" "agmsg: 共有側があれば setup.sh を取らない"
run40 >/dev/null
assert_not_contains "$(cat "$CALLS")" "shared-install" "agmsg: 2 回目は流さない（マーカー）"
# 版が変わったら流し直す。既に導入済みなら --update
mkdir -p "$tmp/h40/.agents/skills/agmsg"
echo 9.9.10 >"$tmp/s40/agmsg/9.9.9/VERSION"
run40 >/dev/null
assert_contains "$(cat "$CALLS")" "shared-install --cmd agmsg --update" "agmsg: 版が変わると --update で流し直す"
# 失敗したらマーカーを進めない
echo 9.9.11 >"$tmp/s40/agmsg/9.9.9/VERSION"
FAKE_INSTALL_FAIL=1 run40 >/dev/null || fail "run_after_40: install.sh が失敗しても apply は止めない"
FAKE_INSTALL_FAIL=1 run40 >/dev/null
assert_contains "$(cat "$CALLS")" "shared-install" "agmsg: 失敗したら次の apply でやり直す"
run40 >/dev/null
run40 >/dev/null
assert_not_contains "$(cat "$CALLS")" "shared-install" "agmsg: 成功したらマーカーが進む"
echo "PASS: agmsg ユーザ側"

echo "ALL PASS"
