#!/usr/bin/env python3
"""cd-audio の CUE + WAV を作る・確かめる・焼いた CD と突き合わせる。

使い方:
  cue.py build <出力.cue> <PCM> [<PCM>...] [--split <時刻>]...
  cue.py check <CUE>
  cue.py image <CUE> <フォルダ>
  cue.py compare <CUE> <トラックの PCM> [<トラックの PCM>...]

PCM は 44.1kHz / 16bit / ステレオのリトルエンディアン（ヘッダなし）。
終了コード: 0 = 合格、1 = 不合格
"""
import re
import sys
import wave
from pathlib import Path

RATE = 44100
FRAME = 4  # 16bit x 2ch
SECTOR = 588  # CD の番地の最小単位（1/75 秒）
MIN_TRACK = 4 * 75  # トラックは 4 秒以上（Red Book）
MAX_DISC = (79 * 60 + 57) * 75  # 80 分の CD-R に入る長さ
MAX_OFFSET = 5000  # ドライブの読み書き位置のずれとして許すサンプル数


def die(msg):
    sys.exit(f"cd-audio: {msg}")


def msf(sector):
    return f"{sector // 4500:02d}:{sector // 75 % 60:02d}:{sector % 75:02d}"


def seconds(text):
    """90 / 1:30 / 1:02:03.5 を秒にする。"""
    if not re.fullmatch(r"(\d+:){0,2}\d+(\.\d+)?", text):
        die(f"時刻の書き方が違います: {text}（例 212.9 / 3:32.9）")
    total = 0.0
    for part in text.split(":"):
        total = total * 60 + float(part)
    return total


def build(cue, sources, splits):
    pcm = bytearray()
    marks = []
    for src in sources:
        marks.append(len(pcm) // FRAME // SECTOR)
        pcm += Path(src).read_bytes()
    total = len(pcm) / FRAME / RATE
    for text in splits:
        t = seconds(text)
        if not 0 < t < total:
            die(f"--split {text} が音の長さ（{total:.1f} 秒）の外です")
        marks.append(int(t * 75 + 1e-6))
    # 端数は最後だけ無音で埋める。曲の間には何も足さない
    pcm += bytes(-len(pcm) % (SECTOR * FRAME))
    wav = cue.with_suffix(".wav")
    with wave.open(str(wav), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm)
    lines = [f'FILE "{wav.name}" WAVE']
    for n, s in enumerate(sorted(set(marks)), 1):
        lines += [f"  TRACK {n:02d} AUDIO", f"    INDEX 01 {msf(s)}"]
    cue.write_text("\n".join(lines) + "\n", encoding="utf-8")


def load(cue):
    """CUE を読み、(WAV のパス, [トラックの頭のセクタ], 隙間の指定があるか) を返す。"""
    text = cue.read_text(encoding="utf-8")
    files = re.findall(r'^\s*FILE\s+"([^"]+)"\s+WAVE\s*$', text, re.M)
    if len(files) != 1:
        die(f"{cue}: WAV が 1 本の CUE ではありません")
    starts = [
        (int(m) * 60 + int(s)) * 75 + int(f)
        for m, s, f in re.findall(r"^\s*INDEX\s+01\s+(\d+):(\d+):(\d+)\s*$", text, re.M)
    ]
    gap = re.search(r"^\s*(PREGAP|POSTGAP|INDEX\s+00)\b", text, re.M)
    if not starts or len(starts) != len(re.findall(r"^\s*TRACK\s", text, re.M)):
        die(f"{cue}: トラックを読み取れません")
    return cue.parent / files[0], starts, bool(gap)


def check(cue):
    wav, starts, gap = load(cue)
    ok = True

    def item(cond, msg):
        nonlocal ok
        print(("OK   " if cond else "NG   ") + msg)
        ok = ok and bool(cond)

    if not wav.is_file():
        die(f"{wav} がありません")
    with wave.open(str(wav), "rb") as w:
        fmt = (w.getframerate(), w.getsampwidth() * 8, w.getnchannels())
        frames = w.getnframes()
    item(fmt == (RATE, 16, 2), f"形式 {fmt[0]}Hz / {fmt[1]}bit / {fmt[2]}ch")
    item(frames % SECTOR == 0, "長さが CD の番地の単位（1/75 秒）で割り切れる")
    item(not gap, "トラック間の隙間の指定がない")
    item(starts[0] == 0, "トラック 1 が音の頭から始まる")
    end = frames // SECTOR
    for n, (a, b) in enumerate(zip(starts, starts[1:] + [end]), 1):
        item(b - a >= MIN_TRACK, f"トラック {n}: {msf(a)} から {(b - a) / 75:.2f} 秒（4 秒以上）")
    item(len(starts) <= 99, f"トラック数 {len(starts)}（99 まで）")
    item(end <= MAX_DISC, f"全体 {msf(end)}（80 分の CD-R に入る）")
    print("結果: " + ("隙間なしで焼ける" if ok else "このままでは焼けない"))
    return ok


def image(cue, out):
    """drutil burn に渡す disc.bin（ヘッダなしの音）と disc.cue を <フォルダ> に書く。"""
    wav, starts, _ = load(cue)
    with wave.open(str(wav), "rb") as w:
        (out / "disc.bin").write_bytes(w.readframes(w.getnframes()))
    lines = ['FILE "disc.bin" BINARY']
    for n, s in enumerate(starts, 1):
        lines += [f"  TRACK {n:02d} AUDIO", f"    INDEX 01 {msf(s)}"]
    (out / "disc.cue").write_text("\n".join(lines) + "\n", encoding="utf-8")


def compare(cue, tracks):
    """読み取った音を WAV と 1 サンプルずつ比べる。

    CD ドライブは音の読み書きの位置が機種ごとに一定数ずれるので、最初にずれを求めてから比べる。
    """
    wav, starts, _ = load(cue)
    with wave.open(str(wav), "rb") as w:
        want = w.readframes(w.getnframes())
    got = [Path(t).read_bytes() for t in tracks]
    bounds = starts + [len(want) // FRAME // SECTOR]
    lengths = [b - a for a, b in zip(bounds, bounds[1:])]
    actual = [len(g) // FRAME // SECTOR for g in got]
    ok = actual == lengths
    print(f"{'一致  ' if ok else '不一致'} トラックの数と長さ（隙間なし） {actual}" + ("" if ok else f" / 期待 {lengths}"))
    disc = b"".join(got)

    # 無音や同じ音の続く所では位置が決まらないので、値の種類が最も多い 0.1 秒を目印にする
    size = RATE // 10 * FRAME
    margin = MAX_OFFSET * FRAME
    spots = range(margin, len(want) - margin - size, max(size, len(want) // 200 // FRAME * FRAME))
    at = max(spots, key=lambda p: len(set(want[p:p + size])), default=None)
    if at is None or len(set(want[at:at + size])) < 16:
        print("不一致 目印にできる音がありません")
        return False
    lo = at - margin
    pos = disc.find(want[at:at + size], lo, at + size + margin)
    while pos >= 0 and pos % FRAME:
        pos = disc.find(want[at:at + size], pos + 1, at + size + margin)
    if pos < 0:
        print("不一致 音の中身")
        return False
    off = pos - at
    a, b = (disc[off:], want) if off >= 0 else (disc, want[-off:])
    n = min(len(a), len(b))
    same = a[:n] == b[:n]
    print(f"{'一致  ' if same else '不一致'} 音の中身（位置のずれ {off // FRAME} サンプル = {off / FRAME / RATE * 1000:.2f} ミリ秒）")
    return ok and same


def main(argv):
    if len(argv) >= 3 and argv[0] == "build":
        sources, splits, rest = [], [], argv[2:]
        while rest:
            a = rest.pop(0)
            if a == "--split" and rest:
                splits.append(rest.pop(0))
            else:
                sources.append(a)
        build(Path(argv[1]), sources, splits)
        return True
    if len(argv) == 2 and argv[0] == "check":
        return check(Path(argv[1]))
    if len(argv) == 3 and argv[0] == "image":
        image(Path(argv[1]), Path(argv[2]))
        return True
    if len(argv) >= 3 and argv[0] == "compare":
        return compare(Path(argv[1]), argv[2:])
    sys.exit(__doc__)


if __name__ == "__main__":
    sys.exit(0 if main(sys.argv[1:]) else 1)
