#!/usr/bin/env bash
# portfwd-open --socket が「最後に入力があった ssh 端末の PC」のソケットを選ぶこと。
# 偽の /proc・/dev/pts・run dir を作り、PORTFWD_* の上書きで portfwd-open に読ませる。
set -u
# shellcheck source=../lib.sh
. "$(dirname "$0")/../lib.sh"

PO="$REPO/dot_local/bin/executable_portfwd-open"
ME=1000
OTHER=1001
SELF=900

root=""
setup() {
	[ -z "$root" ] || rm -rf "$root"
	root="$(mktemp -d)"
	mkdir -p "$root/proc" "$root/dev/pts" "$root/run"
}
trap '[ -z "$root" ] || rm -rf "$root"' EXIT

# Linux の tty_nr の符号化（pts は major 136〜143）。
tty_nr_of() {
	local n=$1 major minor
	major=$((136 + n / 256))
	minor=$((n % 256))
	echo $(((minor & 0xff) | (major << 8) | ((minor & ~0xff) << 12)))
}

# mkproc <pid> <ppid> <sid> <pts 番号 | -> <comm> <uid> [KEY=VAL...]
mkproc() {
	local pid=$1 ppid=$2 sid=$3 pts=$4 comm=$5 uid=$6 tty=0 d kv
	shift 6
	[ "$pts" = - ] || tty="$(tty_nr_of "$pts")"
	d="$root/proc/$pid"
	mkdir -p "$d"
	printf '%s (%s) S %s %s %s %s -1 0 0 0\n' "$pid" "$comm" "$ppid" "$sid" "$sid" "$tty" >"$d/stat"
	printf '%s\n' "$comm" >"$d/comm"
	printf 'Name:\t%s\nUid:\t%s\t%s\t%s\t%s\n' "$comm" "$uid" "$uid" "$uid" "$uid" >"$d/status"
	: >"$d/environ"
	for kv in "$@"; do
		printf '%s\0' "$kv" >>"$d/environ"
	done
}

# mkpts <N> <atime 秒>
mkpts() {
	local f="$root/dev/pts/$1"
	: >"$f"
	if touch -a -d "@$2" "$f" 2>/dev/null; then
		return 0
	fi
	touch -a -t "$(date -r "$2" +%Y%m%d%H%M.%S)" "$f"
}

# mksock <name>: run dir に Unix ソケットを作る（-S で判定されるため本物が要る）。
# /proc/net/unix にも listen 中として載せる（sshd が張っている生きた逆チャネルの形）。
# mkdeadsock は同じソケットを作るが /proc/net/unix に載せない（残っただけのファイル）。
mksock() {
	mkdeadsock "$1"
	[ -f "$root/proc/net/unix" ] || printf 'Num       RefCount Protocol Flags    Type St Inode Path\n' >"$root/proc/net/unix"
	printf '0000000000000000: 00000002 00000000 00010000 0001 01 4242 %s\n' "$root/run/$1" >>"$root/proc/net/unix"
}
mkdeadsock() {
	mkdir -p "$root/proc/net"
	python3 -c 'import socket,sys; s=socket.socket(socket.AF_UNIX); s.bind(sys.argv[1])' "$root/run/$1"
}

# sshd の親（root）と、herdr サーバ（自分）を置く。
base_procs() {
	mkproc 10 1 10 - sshd-session 0
	mkproc 11 1 11 - sshd-session 0
	mkproc 12 1 12 - sshd-session 0
	mkproc 50 1 50 - herdr "$ME" LC_PORTFWD_CLIENT=A
}

# 呼び出し元: 制御端末が pts/<N> のプロセス（sid は pts のセッションリーダー）
self_on() {
	mkproc "$SELF" "$2" "$3" "$1" bash "$ME" "${@:4}"
}

run() {
	PORTFWD_PROC_ROOT="$root/proc" PORTFWD_DEV_ROOT="$root/dev" PORTFWD_RUN_DIR="$root/run" \
		PORTFWD_SELF_PID="$SELF" PORTFWD_UID="$ME" "$@" bash "$PO" --socket
}

# A(pts/1, atime 100) / B(pts/2, atime 200) の ssh セッションと、herdr のペイン pts/9。
two_clients() {
	setup
	base_procs
	mkproc 101 10 101 1 zsh "$ME" LC_PORTFWD_HOST=h LC_PORTFWD_CLIENT=A
	mkproc 102 11 102 2 zsh "$ME" LC_PORTFWD_HOST=h LC_PORTFWD_CLIENT=B
	mkpts 1 100
	mkpts 2 200
	mkproc 109 50 109 9 zsh "$ME" LC_PORTFWD_CLIENT=A
	mkpts 9 999
	mksock portfwd-A.sock
	mksock portfwd-B.sock
}

test_pick_latest_atime() {
	two_clients
	self_on 9 109 109
	assert_eq "$root/run/portfwd-B.sock" "$(run env)" "pick latest atime"
}

test_herdr_pty_uses_atime() {
	two_clients
	self_on 9 109 109 LC_PORTFWD_CLIENT=A
	assert_eq "$root/run/portfwd-B.sock" "$(run env LC_PORTFWD_CLIENT=A)" "herdr pty uses atime, not inherited env"
}

test_own_ssh_tty_wins() {
	two_clients
	self_on 1 101 101 LC_PORTFWD_CLIENT=A
	assert_eq "$root/run/portfwd-A.sock" "$(run env LC_PORTFWD_CLIENT=A)" "own ssh tty wins over newer atime"
}

test_stale_socket_ignored() {
	setup
	base_procs
	mkproc 101 10 101 1 zsh "$ME" LC_PORTFWD_CLIENT=A
	mkpts 1 100
	mksock portfwd-A.sock
	mksock portfwd-C.sock
	self_on 9 50 50
	assert_eq "$root/run/portfwd-A.sock" "$(run env)" "stale socket without session is ignored"
}

test_missing_socket_skipped() {
	two_clients
	rm -f "$root/run/portfwd-B.sock"
	self_on 9 109 109
	assert_eq "$root/run/portfwd-A.sock" "$(run env)" "candidate without socket is skipped"
}

test_legacy_candidate_competes() {
	two_clients
	rm -f "$root/run/portfwd-B.sock"
	mkproc 103 12 103 3 zsh "$ME" LC_PORTFWD_HOST=h
	mkpts 3 300
	mksock portfwd.sock
	self_on 9 109 109
	assert_eq "$root/run/portfwd.sock" "$(run env)" "unnamed candidate maps to portfwd.sock"
}

test_tie_prefers_own_env() {
	two_clients
	mkpts 1 200
	self_on 9 109 109 LC_PORTFWD_CLIENT=A
	assert_eq "$root/run/portfwd-A.sock" "$(run env LC_PORTFWD_CLIENT=A)" "tie prefers caller env (A)"
	assert_eq "$root/run/portfwd-B.sock" "$(run env LC_PORTFWD_CLIENT=B)" "tie prefers caller env (B)"
}

test_other_uid_ignored() {
	two_clients
	mkproc 104 12 104 4 zsh "$OTHER" LC_PORTFWD_CLIENT=X
	mkpts 4 999
	mksock portfwd-X.sock
	self_on 9 109 109
	assert_eq "$root/run/portfwd-B.sock" "$(run env)" "other uid's session is ignored"
}

test_parent_not_sshd() {
	two_clients
	mkproc 105 50 105 5 zsh "$ME" LC_PORTFWD_CLIENT=Z
	mkpts 5 999
	mksock portfwd-Z.sock
	self_on 9 109 109
	assert_eq "$root/run/portfwd-B.sock" "$(run env)" "session whose parent is not sshd is ignored"
}

test_invalid_client_name() {
	setup
	base_procs
	mkproc 101 10 101 1 zsh "$ME" 'LC_PORTFWD_CLIENT=../x'
	mkpts 1 100
	mksock portfwd.sock
	self_on 9 50 50
	assert_eq "$root/run/portfwd.sock" "$(run env)" "invalid client name is treated as unnamed"
}

test_odd_proc_entries() {
	two_clients
	# comm に ") " を含むプロセス（stat は最後の ")" の後ろから読む必要がある）
	mkproc 106 10 106 6 'a) b' "$ME" LC_PORTFWD_CLIENT=Q
	mkpts 6 50
	mksock portfwd-Q.sock
	# 値に改行を含む環境変数の中に LC_PORTFWD_CLIENT=Q が見える（本物は A）
	mkproc 107 10 107 7 zsh "$ME" 'Y=line1
LC_PORTFWD_CLIENT=Q' LC_PORTFWD_CLIENT=A
	mkpts 7 250
	self_on 9 109 109
	assert_eq "$root/run/portfwd-A.sock" "$(run env)" "odd comm / newline values do not confuse parsing"
}

test_no_proc_fallback() {
	setup
	self_on 9 50 50
	rm -rf "$root/proc"
	mkdir -p "$root/proc"
	assert_eq "$root/run/portfwd.sock" "$(run env)" "no /proc entries falls back to portfwd.sock"
}

test_portfwd_sock_override() {
	two_clients
	self_on 9 109 109
	assert_eq "/x/y.sock" "$(run env PORTFWD_SOCK=/x/y.sock)" "PORTFWD_SOCK overrides"
}

# 残っただけのソケット（listen していない）は選ばない。
test_dead_socket_skipped() {
	two_clients
	grep -v 'portfwd-B.sock$' "$root/proc/net/unix" >"$root/proc/net/unix.new"
	mv "$root/proc/net/unix.new" "$root/proc/net/unix"
	self_on 9 109 109
	assert_eq "$root/run/portfwd-A.sock" "$(run env)" "socket not listening is skipped"
}

# /proc/net/unix が読めない環境では、ソケットのファイルがあれば候補にする。
test_no_net_unix_keeps_sockets() {
	two_clients
	rm -f "$root/proc/net/unix"
	self_on 9 109 109
	assert_eq "$root/run/portfwd-B.sock" "$(run env)" "without /proc/net/unix, existing sockets count"
}

# aws-login は確かめたソケットを覚え、aws login へ PORTFWD_SOCK として渡す。
test_aws_login_remembers_checked_socket() {
	two_clients
	self_on 9 109 109
	mkdir -p "$root/home/.local/bin" "$root/bin"
	cp "$PO" "$root/home/.local/bin/portfwd-open"
	chmod +x "$root/home/.local/bin/portfwd-open"
	printf '#!/bin/sh\necho %s\n' "'{\"service\":\"portfwd\"}'" >"$root/bin/curl"
	chmod +x "$root/bin/curl"
	local fn out
	fn="$(sed -n '/^portfwd_channel_available() {/,/^}/p' "$REPO/dot_local/bin/executable_aws-login")"
	out="$(
		export PORTFWD_PROC_ROOT="$root/proc" PORTFWD_DEV_ROOT="$root/dev" PORTFWD_RUN_DIR="$root/run" \
			PORTFWD_SELF_PID="$SELF" PORTFWD_UID="$ME" HOME="$root/home" LC_PORTFWD_HOST=h PATH="$root/bin:$PATH"
		unset PORTFWD_SOCK
		PORTFWD_HEALTH_TIMEOUT=1
		tty_notice() { :; }
		eval "$fn"
		portfwd_channel_available && printf '%s\n' "$portfwd_sock"
	)"
	assert_eq "$root/run/portfwd-B.sock" "$out" "aws-login remembers the checked socket"
	local calls
	calls="$(grep -c 'PORTFWD_SOCK="$portfwd_sock" aws login' "$REPO/dot_local/bin/executable_aws-login")"
	assert_eq "2" "$calls" "aws login gets the checked socket in both tty branches"
}

# 他ユーザのプロセスの comm（改行入り）で stat の欄がずれても、その値を算術式として評価しない。
test_stat_fields_not_evaluated() {
	two_clients
	local mark="$root/pwned"
	mkdir -p "$root/proc/300"
	# 1 行目だけ読むと、comm の中身が state ppid pgrp sid tty_nr の欄に見える
	# 空白を含まない 1 語のコマンド（PATH 上の pwn）にして、語分割を越えて届く形にする。
	# 配列名は set -u で止まらないよう、設定済みの変数（PATH）にする
	mkdir -p "$root/bin"
	printf '#!/bin/sh\ntouch %s\n' "$mark" >"$root/bin/pwn"
	chmod +x "$root/bin/pwn"
	printf '300 (x) S 1 300 300 PATH[$(pwn)]\n) S 1 300 300 0 -1\n' >"$root/proc/300/stat"
	printf 'Uid:\t%s\n' "$OTHER" >"$root/proc/300/status"
	self_on 9 109 109
	assert_eq "$root/run/portfwd-B.sock" "$(run env PATH="$root/bin:$PATH")" "malformed stat is skipped"
	[ ! -e "$mark" ] || fail "stat field was evaluated as arithmetic"
	echo "PASS: stat field is not evaluated"
}

# aws-login の生存確認も portfwd-open --socket が選んだソケットを見ること。
# ソケットは bind しただけで listen していないので、curl が失敗して理由にパスが出る。
test_aws_login_uses_selected_socket() {
	two_clients
	self_on 9 109 109
	mkdir -p "$root/home/.local/bin"
	cp "$PO" "$root/home/.local/bin/portfwd-open"
	chmod +x "$root/home/.local/bin/portfwd-open"
	local fn out
	fn="$(sed -n '/^portfwd_channel_available() {/,/^}/p' "$REPO/dot_local/bin/executable_aws-login")"
	out="$(
		export PORTFWD_PROC_ROOT="$root/proc" PORTFWD_DEV_ROOT="$root/dev" PORTFWD_RUN_DIR="$root/run" \
			PORTFWD_SELF_PID="$SELF" PORTFWD_UID="$ME" HOME="$root/home" LC_PORTFWD_HOST=h
		unset PORTFWD_SOCK
		PORTFWD_HEALTH_TIMEOUT=1
		tty_notice() { printf '%s\n' "$1"; }
		eval "$fn"
		portfwd_channel_available
	)"
	assert_contains "$out" "$root/run/portfwd-B.sock" "aws-login checks the selected socket"
}

test_dead_socket_skipped
test_no_net_unix_keeps_sockets
test_aws_login_remembers_checked_socket
test_stat_fields_not_evaluated
test_pick_latest_atime
test_herdr_pty_uses_atime
test_own_ssh_tty_wins
test_stale_socket_ignored
test_missing_socket_skipped
test_legacy_candidate_competes
test_tie_prefers_own_env
test_other_uid_ignored
test_parent_not_sshd
test_invalid_client_name
test_odd_proc_entries
test_no_proc_fallback
test_portfwd_sock_override
test_aws_login_uses_selected_socket
