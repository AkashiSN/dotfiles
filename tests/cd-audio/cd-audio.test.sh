#!/usr/bin/env bash
# cd-audio を、偽の drutil / mount で流す（実機には触らない）。
set -u
# shellcheck source=../lib.sh
. "$(dirname "$0")/../lib.sh"

command -v ffmpeg >/dev/null 2>&1 || {
	echo "SKIP: ffmpeg が無い"
	exit 0
}

t="$(mktemp -d)"
trap 'rm -rf "$t"' EXIT
export T="$t"
mkdir -p "$t/bin" "$t/libexec/cd-audio" "$t/stubs" "$t/src"
cp "$REPO/dot_local/libexec/cd-audio/executable_cue.py" "$t/libexec/cd-audio/cue.py"
sed "s#^export PATH=.*#export PATH=\"$t/stubs:\$PATH\"#" "$REPO/dot_local/bin/executable_cd-audio" >"$t/bin/cd-audio"
grep -q "^export PATH=\"$t/stubs" "$t/bin/cd-audio" || fail "PATH の差し替えに失敗"
cd_audio() { bash "$t/bin/cd-audio" "$@" 2>&1; }

# burn は引数と、渡された CUE の隣の disc.bin を残す。-test のあとは 1 回だけ「ディスクなし」を返す（入れ直しの間）
cat >"$t/stubs/drutil" <<'STUB'
#!/bin/bash
case "$1" in
status)
	if [ -f "$T/ejected" ]; then rm "$T/ejected"; echo '           Type: No Media Inserted'; exit; fi
	printf '           Type: %s\n    Writability: %s\n' "$DISC" "${WRITABLE-appendable, blank, overwritable}" ;;
eject) echo EJECT; [ ! -f "$T/written" ] || touch "$T/mounted" ;;
burn)
	cue="${*: -1}"
	echo "${*:1:$#-1} $(basename "$cue")" >>"$T/burn.log"
	cp "$cue" "$T/burned.cue"; cp "$(dirname "$cue")/disc.bin" "$T/burned.bin"
	[ -z "${BURN_FAIL:-}" ] || { echo "Burn failed"; exit "$BURN_FAIL"; }
	case " $* " in
	*" -test "*) touch "$T/ejected" ;;
	*) touch "$T/written"; [ -z "${MOUNTS:-}" ] || touch "$T/mounted" ;;
	esac
	echo "Burn completed." ;;
esac
STUB
# $T/mounted ができるまで音楽 CD として見えないドライブ。$T/good があれば、2 回目からその音に差し替える（読み間違い）
cat >"$t/stubs/mount" <<'STUB'
#!/bin/bash
[ -f "$T/mounted" ] || exit 0
if [ -d "$T/good" ]; then
	if [ -f "$T/read_once" ]; then cp "$T/good/"*.aiff "$T/Volumes/Audio CD/"; else touch "$T/read_once"; fi
fi
echo "/dev/disk5 on $T/Volumes/Audio CD (cddafs, local, read-only)"
STUB
printf '#!/bin/bash\nexit 0\n' >"$t/stubs/sleep"
# 本物の書き込みソフトが呼ばれたら失敗にする
# shellcheck disable=SC2016
printf '#!/bin/bash\ntouch "$T/real_burner"\nexit 99\n' | tee "$t/stubs/cdrecord" >"$t/stubs/hdiutil"
chmod +x "$t"/stubs/*
# マウント先は /Volumes で始まる前提なので、テストの場所に読み替える
sed -i.bak "s#\\\\/Volumes#${t//\//\\\\/}\\\\/Volumes#" "$t/bin/cd-audio"

ff() { ffmpeg -nostdin -v error -y "$@" || fail "ffmpeg $*"; }
ff -f lavfi -i "anoisesrc=d=6:r=48000:a=0.3:seed=1" -ac 2 -c:a pcm_s24le "$t/src/一曲目.wav"
ff -f lavfi -i "anoisesrc=d=5:r=44100:a=0.3:seed=2" -ac 2 -c:a pcm_s16le "$t/src/b.wav"

# ---------- make / check ----------
out="$(cd_audio make "$t/src/一曲目.wav" "$t/src/b.wav")" || fail "make" "$out"
cue="$t/src/一曲目_CD.cue"
assert_contains "$out" "結果: 隙間なしで焼ける" "make: check を通る"
assert_eq "00:00:00 00:06:00" "$(awk '/INDEX 01/{print $3}' "$cue" | xargs)" "make: 入力ごとに 1 トラック"
assert_eq "1940400" "$(ffmpeg -v error -i "$t/src/一曲目_CD.wav" -f s16le - | wc -c | tr -d ' ')" "make: 曲の間に何も足さない（11 秒ちょうど）"
assert_eq "$(ffmpeg -v error -i "$t/src/b.wav" -f s16le - | shasum)" \
	"$(ffmpeg -v error -i "$t/src/一曲目_CD.wav" -f s16le - | tail -c 882000 | shasum)" "make: 44.1kHz / 16bit の音は変えない"

out="$(cd_audio make "$t/src/一曲目.wav" -o "$t/src/s.cue" --split 1)" && fail "make: 短いトラックが通った"
assert_contains "$out" "NG   トラック 1" "make: 4 秒より短いトラックは止める"
out="$(cd_audio make "$t/src/一曲目.wav" "$t/src/b.wav" -o "$t/src/s.cue" --split 0:01:00)" && fail "make: 範囲外の --split が通った"
assert_contains "$out" "外です" "make: 音より後ろの --split は止める"
out="$(cd_audio make "$t/src/b.wav" -o "$t/src/b.cue")" && fail "make: 入力の上書きが通った"
assert_contains "$out" "上書き" "make: 入力の WAV を上書きしない"

sed 's/  TRACK 02 AUDIO/&\n    PREGAP 00:02:00/' "$cue" >"$t/src/gap.cue"
out="$(cd_audio check "$t/src/gap.cue")" && fail "check: 隙間のある CUE が通った"
assert_contains "$out" "NG   トラック間の隙間" "check: 隙間の指定を見つける"

# ---------- burn / verify ----------
# disc <ずれ(サンプル)> <トラック間の無音(秒)> [壊す] : 焼いた CD の見え方を作る
disc() {
	rm -rf "$t/Volumes" "$t/written" "$t/mounted" "$t/ejected" "$t/good" "$t/read_once" "$t/burn.log"
	mkdir -p "$t/Volumes/Audio CD"
	python3 -I - "$t/src/一曲目_CD.wav" "$t" "$@" <<'PY' || fail "disc"
import sys, wave
src, t, off, gap = sys.argv[1], sys.argv[2], int(sys.argv[3]), int(sys.argv[4])
d = bytearray(wave.open(src).readframes(10**9))
if len(sys.argv) > 5:
    d[1000000] ^= 1
d = (bytes(off * 4) + d)[:len(d)]
cut = 6 * 176400
for n, x in ((1, d[:cut] + bytes(gap * 176400)), (2, d[cut:])):
    open(f"{t}/{n}.pcm", "wb").write(x)
PY
	for n in 1 2; do ff -f s16le -ar 44100 -ac 2 -i "$t/$n.pcm" "$t/Volumes/Audio CD/$n Audio Track.aiff"; done
}

disc 0 0
out="$(DISC=DVD-R cd_audio burn "$cue")" && fail "burn: DVD-R に焼こうとした"
assert_contains "$out" "空の CD-R が入っていません" "burn: DVD-R は断る"
out="$(DISC=CD-R WRITABLE='' cd_audio burn "$cue")" && fail "burn: 書き込み済みに焼こうとした"
assert_eq "" "$(cat "$t/burn.log" 2>/dev/null)" "burn: 断ったときは何も書かない"

disc 30 0
out="$(DISC=CD-R MOUNTS=1 cd_audio burn "$cue" --no-test)" || fail "burn" "$out"
assert_eq "burn -notest -noverify -mount -speed 4 disc.cue" "$(cat "$t/burn.log")" "burn: テストなしで 1 回だけ、取り出さずに焼く"
assert_eq "$(ffmpeg -v error -i "$t/src/一曲目_CD.wav" -f s16le - | shasum)" "$(shasum <"$t/burned.bin")" "burn: 渡す音は WAV の中身と同じ"
assert_eq 'FILE "disc.bin" BINARY
  TRACK 01 AUDIO
    INDEX 01 00:00:00
  TRACK 02 AUDIO
    INDEX 01 00:06:00' "$(cat "$t/burned.cue")" "burn: 区切りは元の CUE と同じ番地"
assert_contains "$out" "位置のずれ 30 サンプル" "burn: ドライブの位置のずれを許して一致"
assert_contains "$out" "完了" "burn: 最後まで進む"

disc 0 0
out="$(DISC=CD-R cd_audio burn "$cue" --test --speed 16)" || fail "burn --test" "$out"
assert_eq "burn -test -noverify -eject -speed 16 disc.cue
burn -notest -noverify -mount -speed 16 disc.cue" "$(cat "$t/burn.log")" "burn --test: テスト書き込み（取り出す）→ 本番"
assert_contains "$out" "テスト書き込みは通りました" "burn --test: 入れ直しを頼む"
assert_contains "$out" "突き合わせるので、同じディスクを入れ直してください" "burn: 焼いた CD が見えないときは入れ直しを頼む"

disc 0 0
out="$(DISC=CD-R BURN_FAIL=0 cd_audio burn "$cue" --test)" && fail "burn --test: 失敗したのに本番へ進んだ"
assert_contains "$out" "テスト書き込みに失敗" "burn --test: 終了コードが 0 でも、完了の表示が無ければ止める"
assert_eq "1" "$(wc -l <"$t/burn.log" | tr -d ' ')" "burn --test: 失敗したら本番を焼かない"
disc 0 0
out="$(DISC=CD-R BURN_FAIL=1 cd_audio burn "$cue")" && fail "burn: 書き込みの失敗を見逃した"
assert_contains "$out" "書き込みに失敗しました" "burn: 書き込みの失敗で止まる"

disc 0 0 && mkdir -p "$t/good" && cp "$t/Volumes/Audio CD/"*.aiff "$t/good/" && mv "$t/good" "$t/keep"
disc 0 0 break && mv "$t/keep" "$t/good"
out="$(DISC=CD-R MOUNTS=1 cd_audio burn "$cue")" || fail "burn: 読み直しで一致したのに失敗にした" "$out"
assert_contains "$out" "もう一度読みます" "burn: 一致しないときは 1 回だけ読み直す"
disc 0 0 break
out="$(DISC=CD-R MOUNTS=1 cd_audio burn "$cue")" && fail "burn: 読み直しても違う CD が通った"
assert_contains "$out" "CD の中身が WAV と一致しません" "burn: 読み直しても違えば失敗にする"

disc 0 0
touch "$t/mounted"
out="$(cd_audio verify "$cue")" || fail "verify" "$out"
disc 0 2 && touch "$t/mounted"
out="$(cd_audio verify "$cue")" && fail "verify: 隙間のある CD が通った"
assert_contains "$out" "不一致 トラックの数と長さ" "verify: 隙間を見つける"
disc 0 0 break && touch "$t/mounted"
out="$(cd_audio verify "$cue")" && fail "verify: 壊れた CD が通った"
assert_contains "$out" "不一致 音の中身" "verify: 1 ビットの違いを見つける"
rm -f "$t/mounted"
out="$(cd_audio verify "$cue")" && fail "verify: CD が無いのに通った"
assert_contains "$out" "音楽 CD が見つかりません" "verify: CD が無いと止まる"
[ ! -e "$t/real_burner" ] || fail "drutil 以外の書き込みソフトを呼んだ"
