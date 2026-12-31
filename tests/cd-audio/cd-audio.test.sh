#!/usr/bin/env bash
# cd-audio を、偽の cdrecord / drutil / mount で流す（実機には触らない）。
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

cat >"$t/stubs/drutil" <<'STUB'
#!/bin/bash
case "$1" in
status) printf '           Type: %s\n    Writability: %s\n' "$DISC" "${WRITABLE-appendable, blank, overwritable}" ;;
eject) echo EJECT; [ ! -f "$T/written" ] || touch "$T/reinserted" ;;
esac
STUB
cat >"$t/stubs/cdrecord" <<'STUB'
#!/bin/bash
if [ "$1" = -scanbus ]; then printf "scsibus2:\n\t2,0,0\t200) 'X' 'Y' '1' Removable CD-ROM\n"; exit; fi
echo "$*" >>"$T/cdrecord.log"
case " $* " in *" -dummy "*) ;; *) touch "$T/written" ;; esac
STUB
# 入れ直すまで音楽 CD として見えないドライブ
cat >"$t/stubs/mount" <<'STUB'
#!/bin/bash
[ ! -f "$T/reinserted" ] || echo "/dev/disk5 on $T/Volumes/Audio CD (cddafs, local, read-only)"
STUB
printf '#!/bin/bash\nexit 0\n' >"$t/stubs/sleep"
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
	rm -rf "$t/Volumes" "$t/written" "$t/reinserted"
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
assert_eq "" "$(cat "$t/cdrecord.log" 2>/dev/null)" "burn: 断ったときは何も書かない"

disc 30 0
out="$(DISC=CD-R cd_audio burn "$cue")" || fail "burn" "$out"
assert_eq "dev=2,0,0 speed=8 gracetime=2 driveropts=burnfree -dao -dummy cuefile=一曲目_CD.cue
dev=2,0,0 speed=8 gracetime=2 driveropts=burnfree -dao cuefile=一曲目_CD.cue" "$(cat "$t/cdrecord.log")" "burn: テスト書き込み → 本番（SAO・BURN-Free）"
assert_contains "$out" "入れ直してください" "burn: 見えないときは入れ直しを頼む"
assert_contains "$out" "位置のずれ 30 サンプル" "burn: ドライブの位置のずれを許して一致"
assert_contains "$out" "完了" "burn: 最後まで進む"

touch "$t/reinserted"
out="$(cd_audio verify "$cue")" || fail "verify" "$out"
disc 0 2 && touch "$t/reinserted"
out="$(cd_audio verify "$cue")" && fail "verify: 隙間のある CD が通った"
assert_contains "$out" "不一致 トラックの数と長さ" "verify: 隙間を見つける"
disc 0 0 break && touch "$t/reinserted"
out="$(cd_audio verify "$cue")" && fail "verify: 壊れた CD が通った"
assert_contains "$out" "不一致 音の中身" "verify: 1 ビットの違いを見つける"
rm -f "$t/reinserted"
out="$(cd_audio verify "$cue")" && fail "verify: CD が無いのに通った"
assert_contains "$out" "音楽 CD が見つかりません" "verify: CD が無いと止まる"
