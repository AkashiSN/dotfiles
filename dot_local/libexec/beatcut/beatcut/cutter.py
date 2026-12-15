"""削除範囲を指定して曲をつなぐ（Cutter）と、書き出す名前・切った版の移し替え."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from .analysis import (STEMS, STEMS6, _cache_dir, _device, _load_picks, _picks_path, _wav, analysis_data,
                       roformer_vocals, run_allin1)
from .project import file_sha1


# --------------------------------------------------------------------------------------
# cut
# --------------------------------------------------------------------------------------
def _parse_ranges(specs):
    out = []
    for s in specs:
        a, b = s.split("-")
        a, b = float(a), float(b)
        if not a < b:
            raise ValueError(f"範囲の始まりが終わりより後ろです: {s}")
        out.append((a, b))
    out.sort()
    for (a0, b0), (a1, b1) in zip(out, out[1:]):
        if a1 < b0:
            raise ValueError(f"範囲が重なっています: {a0:g}-{b0:g} と {a1:g}-{b1:g}")
    # 接している範囲（8-12 と 12-16）は 1 つの範囲にする
    merged = []
    for a, b in out:
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], b)
        else:
            merged.append((a, b))
    return merged


def _mmss(t):
    return f"{int(t // 60)}:{t % 60:04.1f}"


class Cutter:
    """曲・歌の分離結果・特徴量を読み込んでおき、削除範囲を変えながら何度でもつなぎ直す."""

    def __init__(self, song: Path):
        import librosa
        import numpy as np
        import soundfile as sf

        self.song = song
        self.cache, a1 = run_allin1(song)
        y, sr = sf.read(str(song), always_2d=True)
        self.y = y.T.astype(np.float64)  # (ch, n)
        self.sr = sr
        self.voc = self.read_stem(roformer_vocals(song, self.cache))
        db = list(a1["downbeats"])
        self.dur = self.y.shape[1] / sr
        if db[-1] < self.dur - 0.5:
            db.append(self.dur)
        self.db = db
        self.beat = 60.0 / a1["bpm"]
        self._parts = {}

        # 和音と音色の特徴（つなぐ 2 点の前後が似ているかを測る）
        self.hop = 512
        mono = librosa.resample(self.y.mean(0), orig_sr=sr, target_sr=22050)
        self.C = librosa.feature.chroma_cqt(y=mono, sr=22050, hop_length=self.hop)
        M = librosa.feature.mfcc(y=mono, sr=22050, hop_length=self.hop, n_mfcc=20)
        self.Mz = (M - M.mean(1, keepdims=True)) / (M.std(1, keepdims=True) + 1e-9)
        # 歌の音量の包絡（声の途切れ目・言葉の切れ目を探す）
        self.vr = librosa.feature.rms(y=librosa.resample(self.voc.mean(0), orig_sr=sr, target_sr=22050),
                                      frame_length=1024, hop_length=128)[0]
        self.vref = np.percentile(self.vr, 95) + 1e-9
        # 曲の中で普通に出てくる、隣り合うサンプルの差の大きさ（打撃音の立ち上がりなど）
        self.jump_p9999 = float(np.percentile(np.abs(np.diff(self.y.mean(0))), 99.99))

    def read_stem(self, path):
        import librosa
        import numpy as np
        import soundfile as sf

        x, ssr = sf.read(str(path), always_2d=True)
        x = x.T
        if ssr != self.sr:
            x = librosa.resample(x, orig_sr=ssr, target_sr=self.sr)
        if x.shape[0] != self.y.shape[0]:
            x = np.repeat(x.mean(0, keepdims=True), self.y.shape[0], 0)
        return np.pad(x, ((0, 0), (0, max(0, self.y.shape[1] - x.shape[1]))))[:, : self.y.shape[1]]

    def pos(self, b):
        """小節番号（40.5 = 40 小節の真ん中 = 3 拍目の頭）を秒にする."""
        import numpy as np

        db = self.db
        i = int(np.floor(b))
        if i >= len(db) - 1:
            return db[-1]
        return db[i] + (b - i) * (db[i + 1] - db[i])

    def vox_at(self, t, w=0.06):
        import librosa

        f0, f1 = librosa.time_to_frames([max(t - w, 0), t + w], sr=22050, hop_length=128)
        f0 = min(int(f0), len(self.vr) - 1)
        return float(self.vr[f0:max(int(f1), f0 + 1)].max() / self.vref)

    def parts(self, model, names):
        if model not in self._parts:
            dm = self.cache / "demix" / model / "track"
            if not all((dm / f"{n}.wav").exists() for n in names):
                import subprocess

                print(f"Demucs（{model}）で音源を分離しています…", file=sys.stderr)
                subprocess.run([sys.executable, "-m", "demucs", "-n", model, "-d", _device(), "-o",
                                str(self.cache / "demix"), str(_wav(self.song, self.cache))], check=True)
            self._parts[model] = {n: self.read_stem(dm / f"{n}.wav") for n in names}
        return self._parts[model]

    def render(self, remove, mute=(), search=True, xfade_ms=20.0, trim_silence=True):
        """削除範囲（"8-24" の並び）と楽器を消す指定（"guitar:40-40.5"）から、つないだ音とつなぎ目の情報を返す."""
        import librosa
        import numpy as np

        y, voc, sr, db, beat, pos, vox_at = self.y, self.voc, self.sr, self.db, self.beat, self.pos, self.vox_at
        dur = self.dur

        # 指定した小節で楽器を 1 つ消す（例: ギターソロの頭だけ残して歌の語尾を伸ばすときにギターを抜く）。
        # 元の音からその楽器を引くと分離の誤差が残るので、その区間はほかの楽器の分離結果を足し合わせて作る
        for spec in mute or []:
            name, rng = spec.split(":")
            b0, b1 = (float(x) for x in rng.split("-"))
            if name in STEMS:
                parts = self.parts("htdemucs", STEMS)
            elif name in STEMS6:
                parts = self.parts("htdemucs_6s", ("vocals", "drums", "bass", "other") + STEMS6)
            else:
                raise ValueError(f"消せる楽器は {', '.join(STEMS + STEMS6)} のどれか: {name}")
            t0, t1 = pos(b0), pos(b1)
            # ほかのパートにもその楽器の音がにじんでいるので、その楽器が強い時間・周波数の成分を抑える
            w0, w1 = max(int((t0 - 0.3) * sr), 0), min(int((t1 + 0.3) * sr), y.shape[1])
            Gm = np.abs(librosa.stft(parts[name][:, w0:w1], n_fft=2048, hop_length=512)) ** 2

            def suppress(x):
                X = librosa.stft(x[:, w0:w1], n_fft=2048, hop_length=512)
                P = np.abs(X) ** 2
                out = x.copy()
                out[:, w0:w1] = librosa.istft(X * (P / (P + 2.0 * Gm + 1e-12)), hop_length=512, length=w1 - w0)
                return out

            # 歌のパートは抑えない（歌と楽器は同じ音域で重なるので、抑えると歌が痩せる。分離した歌には、
            # 歌っていない所で楽器がほとんど混ざっていないので、そのまま使ってよい）
            cleaned = {n: (x if n == "vocals" else suppress(x)) for n, x in parts.items() if n != name}
            rest = sum(cleaned.values())
            if name != "vocals":
                # 歌はつなぎ目と同じ BS-RoFormer の分離結果を使う
                rest = rest - cleaned["vocals"] + voc
                rest_voc = voc
            else:
                rest_voc = np.zeros_like(voc)
            g = np.zeros(y.shape[1])
            fade = int(0.03 * sr)
            i0, i1 = int(round(t0 * sr)), int(round(t1 * sr))
            g[i0:i1] = 1
            g[max(i0 - fade, 0):i0] = np.linspace(0, 1, i0 - max(i0 - fade, 0), endpoint=False)
            g[i1:i1 + fade] = np.linspace(1, 0, len(g[i1:i1 + fade]), endpoint=False)
            y = y * (1 - g) + rest * g
            voc = voc * (1 - g) + rest_voc * g

        # 伴奏 = 元の音 − 歌。分離の誤差も伴奏側に入るので、歌 + 伴奏 は元の音と完全に一致する
        inst = y - voc

        C, Mz, hop = self.C, self.Mz, self.hop

        def ctx(t, sign):
            """t の直前（sign=-1）または直後（+1）の 2 拍の特徴."""
            a, b = (t - 2 * beat, t) if sign < 0 else (t, t + 2 * beat)
            f0, f1 = librosa.time_to_frames([max(a, 0), max(b, 0.05)], sr=22050, hop_length=hop)
            f1 = max(f1, f0 + 1)
            c = C[:, f0:f1].mean(1)
            return np.r_[c / (np.linalg.norm(c) + 1e-9), 0.3 * Mz[:, f0:f1].mean(1) / 20]

        def sim(u, v):
            return float(u @ v / (np.linalg.norm(u) * np.linalg.norm(v) + 1e-9))

        # 後ろ側の歌を入れる位置の候補: つなぎ目の 2.5 拍前〜2.5 拍後。前は 2 拍前から歌い出すアウフタクト、
        # 後ろは消す部分の語尾が小節の頭を越えて伸びている分を待てる範囲
        vcands = np.arange(-2.5 * beat, 2.5 * beat + 1e-9, beat / 8)

        def best_vocal(ta, tb):
            """前側の歌を止める位置 ra と、後ろ側の歌を入れる位置 rb を選ぶ.

            どちらも声が途切れている瞬間を選ぶ。両側で同時に途切れる瞬間が無いとき（前側は次のフレーズの
            食い込みが始まり、後ろ側は消す部分の語尾がまだ鳴っている）は ra < rb にし、間は伴奏だけにする。
            """
            vB = np.array([vox_at(tb + r) for r in vcands])
            # 前側の歌は小節の頭までに止める。頭の後の歌（頭で歌い出す言葉や、頭を越えて伸びる音）は消す部分の
            # 歌として聞こえる。止める位置は声の谷（言葉と言葉の切れ目）を 1/32 拍刻みで探す
            racs = np.arange(-2.5 * beat, 0.03 + 1e-9, beat / 32)
            vAs = [vox_at(ta + r, w=0.025) for r in racs]
            best = None
            for ra, va in zip(racs, vAs):
                for k in range(len(vcands)):
                    rb = vcands[k]
                    if rb < ra:
                        continue
                    c = max(va, vB[k]) + 0.02 * (abs(ra) + abs(rb)) / beat + 0.03 * (rb - ra) / beat
                    if best is None or c < best[0]:
                        best = (c, float(ra), float(rb))
            return best

        # つなぎ目の前後 W 秒は分離音源から合成する（歌の切り替えは最大 2.5 拍前後、そこにフェードが収まる長さ）
        W = max(3.5 * beat, 1.5)
        last = len(db) - 1  # 最後の小節の終わり（曲の終わり）
        ranges = _parse_ranges(remove)
        # 曲の頭から・曲の終わりまでの削除は、つながずにそこから始める / そこで終える
        if ranges and ranges[0][0] <= 0 and ranges[0][1] >= last:
            raise ValueError("残る部分がありません")
        start, end = 0.0, dur
        if ranges and ranges[0][0] <= 0:
            start = pos(ranges.pop(0)[1])
        if ranges and ranges[-1][1] >= last:
            end = pos(ranges.pop()[0])
        if not start < end:
            raise ValueError("残る部分がありません")

        def fail(a, b):
            return ValueError(f"範囲 {a:g}-{b:g} はつなげません: 小節は 0〜{last} で、つなぎ目の前後には残す部分が "
                              f"{W:.1f} 秒ずつ（2 つのつなぎ目の間は {2 * W:.1f} 秒）要ります。範囲を広げて"
                              "曲の頭・終わりや隣の範囲とまとめるか、間を空けてください")

        # 範囲ごとの候補（前後 1 小節ずらした組）。前後の合成区間が曲の残す部分に収まるものだけ
        cands = []
        for a, b in ranges:
            cs = []
            for da in (-1, 0, 1) if search else (0,):
                for dbb in (-1, 0, 1) if search else (0,):
                    ia, ib = a + da, b + dbb
                    if not (0 < ia < ib < last):
                        continue
                    ta, tb = pos(ia), pos(ib)
                    if ta - W < start or tb + W > end:
                        continue
                    # 「つなぎ目の前 = 本来 tb の前に来る音」「つなぎ目の後 = 本来 ta の後に来る音」が似ているほど自然
                    sc = sim(ctx(ta, -1), ctx(tb, -1)) + sim(ctx(ta, +1), ctx(tb, +1))
                    vc = best_vocal(ta, tb)
                    # 指定どおりの位置を優先し、歌が鳴ったまま切り替わる組は避ける
                    total = sc - 0.3 * (abs(da) + abs(dbb)) - 0.5 * vc[0]
                    cs.append((total, sc, ia, ib, vc, ta, tb))
            if not cs:
                raise fail(a, b)
            cands.append(cs)

        # 隣り合うつなぎ目の合成区間が重ならない（間が 2W 以上ある）組み合わせのうち、合計がいちばん良いものを選ぶ。
        # 前の範囲の候補を先に決めると、次の範囲で詰まることがあるので、全体で選ぶ（範囲ごとに候補は 9 個まで）
        dp = [[(c[0], None) for c in cands[0]]] if cands else []
        for i in range(1, len(cands)):
            row = []
            for c in cands[i]:
                prevs = [(dp[i - 1][k][0], k) for k, p in enumerate(cands[i - 1])
                         if dp[i - 1][k][0] is not None and c[5] - W >= p[6] + W]
                row.append((max(prevs)[0] + c[0], max(prevs)[1]) if prevs else (None, None))
            if all(v is None for v, _ in row):
                raise fail(*ranges[i])
            dp.append(row)
        chosen = []
        if dp:
            k = max((v, k) for k, (v, _) in enumerate(dp[-1]) if v is not None)[1]
            for i in range(len(cands) - 1, -1, -1):
                chosen.append(cands[i][k])
                k = dp[i][k][1]
            chosen.reverse()
        joins = []
        for _, sc, ia, ib, (vcost, ra, rb), ta, tb in chosen:
            joins.append(dict(bar_from=ia, bar_to=ib, t_from=ta, t_to=tb, score=round(sc, 3), vocal_out=round(ra, 3),
                              vocal_in=round(rb, 3), vocal_level=round(vcost, 3)))

        # 出力を組み立てる: 元の音を区間ごとにつなぎ、つなぎ目の前後 W 秒だけ分離音源から合成する
        keep = []
        cur = start
        for j in joins:
            keep.append((cur, j["t_from"]))
            cur = j["t_to"]
        keep.append((cur, end))

        def S(t):
            return int(round(t * sr))

        xf_inst = int(xfade_ms / 1000 * sr)
        xf_voc = int(0.04 * sr)
        xf_mix = int(0.08 * sr)

        def limit(x, ceil=0.98):
            """つなぎ目で歌と伴奏が別の場所から重なると音圧が元より上がるので、そこだけ抑える."""
            from scipy.ndimage import maximum_filter1d, uniform_filter1d

            env = maximum_filter1d(np.abs(x).max(0), size=int(0.012 * sr))
            env = uniform_filter1d(maximum_filter1d(env, size=int(0.03 * sr)), size=int(0.03 * sr))
            return x * np.minimum(1.0, ceil / np.maximum(env, 1e-9))

        def ramp(n):
            x = np.linspace(0, 1, n, endpoint=False)
            return np.sin(0.5 * np.pi * x) ** 2  # sum-to-one fade for correlated (same-song) audio

        out = y[:, S(keep[0][0]): S(keep[0][1])].copy()
        for j, (k0, k1) in zip(joins, keep[1:]):
            ta, tb = j["t_from"], j["t_to"]
            # 合成区間: 出力上で ta-W .. ta+W。前半は A 側（ta の前）、後半は B 側（tb の後）
            nA = S(W)
            pre_orig = out[:, -nA:]  # 置き換える前の元の音（A 側）
            out = out[:, :-nA]

            def seg(arr, t0, t1):
                return arr[:, S(t0): S(t1)]

            def pair(arr):
                A = seg(arr, ta - W, ta + W)
                B = seg(arr, tb - W, tb + W)
                n = min(A.shape[1], B.shape[1])
                return A[:, :n], B[:, :n], n

            def switch(arr, r, xf):
                """arr を出力上 ta+r で A→B に切り替えた 2W 秒の信号."""
                A, B, n = pair(arr)
                c = nA + int(round(r * sr))
                g = np.zeros(n)
                g[c:] = 1
                s0 = max(c - xf, 0)
                g[s0:c] = ramp(c - s0)
                return A * (1 - g) + B * g

            def switch_gap(arr, ra, rb, xf):
                """前側を ta+ra で止め、後ろ側を ta+rb から入れる（ra < rb の間は無音）."""
                A, B, n = pair(arr)
                ca, cb = nA + int(round(ra * sr)), nA + int(round(rb * sr))
                gA = np.ones(n)
                gA[ca + xf:] = 0
                gA[ca:ca + xf] = 1 - ramp(len(gA[ca:ca + xf]))
                gB = np.zeros(n)
                gB[cb:] = 1
                s0 = max(cb - xf, 0)
                gB[s0:cb] = ramp(cb - s0)
                return A * gA + B * gB

            inst_r = -xfade_ms / 1000 * 0.5 - 0.005  # 小節の頭の打撃音の手前で終える
            mixw = switch(inst, inst_r + xfade_ms / 2000, xf_inst) + switch_gap(voc, j["vocal_out"] - xf_voc / sr,
                                                                                j["vocal_in"] + xf_voc / sr / 2, xf_voc)
            postB = seg(y, tb + W, k1)
            # 元の音 → 合成 → 元の音 の切り替えは、両者がほぼ同じ音なので短いフェードで聞こえない
            g = np.ones(mixw.shape[1])
            g[:xf_mix] = ramp(xf_mix)
            g[-xf_mix:] = 1 - ramp(xf_mix)
            head = pre_orig[:, :xf_mix] * (1 - g[:xf_mix])
            tailB = seg(y, tb + W - xf_mix / sr, tb + W)
            tail = tailB[:, : xf_mix] * (1 - g[-xf_mix:])[: tailB.shape[1]]
            mixw = limit(mixw) * g
            mixw[:, :xf_mix] += head
            mixw[:, -tail.shape[1]:] += tail
            out = np.concatenate([out, mixw, postB], axis=1)

        # 曲の途中から始める・途中で終えるときは、切れ目にプチッと音が出ないよう短いフェードをかける
        if start > 0:
            n = min(int(0.01 * sr), out.shape[1])
            out[:, :n] *= np.linspace(0, 1, n, endpoint=False)
        if end < dur:
            n = min(int(0.05 * sr), out.shape[1])
            out[:, out.shape[1] - n:] *= np.linspace(1, 0, n)

        peak = np.abs(out).max()
        if peak > 1.0:
            out *= 1.0 / peak

        # 前後の無音を削る: -60dBFS を超える最初と最後の音の手前・後ろで切り、短いフェードで切れ目を消す
        head_cut = tail_cut = 0.0
        if trim_silence:
            env = np.abs(out).max(0)
            loud = np.flatnonzero(env > 10 ** (-60 / 20))
            if len(loud):
                i0 = max(int(loud[0]) - int(0.005 * sr), 0)
                i1 = min(int(loud[-1]) + int(0.05 * sr), out.shape[1])
                head_cut, tail_cut = i0 / sr, (out.shape[1] - i1) / sr
                out = out[:, i0:i1].copy()
                fi, fo = min(int(0.005 * sr), out.shape[1]), min(int(0.05 * sr), out.shape[1])
                out[:, :fi] *= np.linspace(0, 1, fi)
                out[:, out.shape[1] - fo:] *= np.linspace(1, 0, fo)
        self.trimmed = (round(head_cut, 3), round(tail_cut, 3))
        self.head_cut = head_cut  # 丸めない値（切った版と元の曲の時刻の対応に使う）

        # つなぎ目の前後 0.5 秒で、隣り合うサンプルの差がいちばん大きい所を、元の曲の同じ音の所と比べる。
        # 元の曲より大きく、しかも曲の中で普通に出てくる差（打撃音の立ち上がりなど）も超えていれば、
        # つなぎ目で生まれた段差（プチッという音）
        mo, my = out.mean(0), self.y.mean(0)
        t_out = 0.0

        def cut_mid_note(t):
            """歌を切り替える所が、声の途切れ目でも言葉の切れ目（前後 0.15 秒の声の半分以下の谷）でもない."""
            lv = vox_at(t, w=0.02)
            around = max(vox_at(t + dt, w=0.02) for dt in np.linspace(-0.15, 0.15, 13))
            return lv > 0.15 and lv > 0.5 * around

        for j, (k0, k1) in zip(joins, keep):
            t_out += k1 - k0
            j["t_out"] = round(t_out - head_cut, 3)
            i, w = int(round(j["t_out"] * sr)), int(0.5 * sr)
            d = np.abs(np.diff(mo[max(i - w, 0): i + w]))
            k = int(np.argmax(d))
            rel = (k - min(w, i)) / sr
            src = (j["t_to"] if rel >= 0 else j["t_from"]) + rel
            si = int(round(src * sr))
            ref = np.abs(np.diff(my[max(si - 200, 0): si + 200])).max()
            j["click"] = bool(d[k] > ref * 1.2 + 0.02 and d[k] > self.jump_p9999)
            j["mid_note"] = bool(cut_mid_note(j["t_from"] + j["vocal_out"]) or cut_mid_note(j["t_to"] + j["vocal_in"]))
            j["warnings"] = (["歌を音の途中で切り替えている"] if j["mid_note"] else []) + (
                ["つなぎ目に音の段差がある"] if j["click"] else [])
        return out, joins, keep

    def write(self, out, dst: Path):
        import soundfile as sf

        sf.write(str(dst), out.T, self.sr, subtype="PCM_24" if dst.suffix.lower() in (".wav", ".flac") else None)


def default_name(stem, remove, mute=(), search=True, trim=True, xfade_ms=20.0):
    """書き出すファイル名の既定（書き出すときに place_by_hash が中身のハッシュを付ける）。作ったときの設定を全部入れ、
    名前から同じ物を作り直せるようにする.

    曲名_削除8-24_40-56[_guitar40-40.5抜き][_探索なし][_無音残し][_xfade40ms]。範囲が無ければ 曲名_無音削除。
    既定どおりの設定（探索あり・無音を削る・xfade 20ms）は名前に入れない。
    """
    name = f"{stem}_削除" + "_".join(remove) if remove else f"{stem}_無音削除"
    for m in mute or []:
        name += "_" + m.replace(":", "") + "抜き"
    if not search:
        name += "_探索なし"
    if not trim:
        name += "_無音残し"
    if float(xfade_ms) != 20.0:
        name += f"_xfade{float(xfade_ms):g}ms"
    return name


def place_by_hash(src: Path, d: Path, stem: str):
    """src を d/<stem>_<中身のハッシュ 8 桁><拡張子> に置く。中身が同じファイルが既にあれば書かない.

    名前が中身で決まるので、同じ設定で作り直しても同じ音なら上書きも重複もせず、違う音なら別の名前になる。
    （dst, 書いたか）を返す。
    """
    import shutil

    h = file_sha1(src)
    d.mkdir(parents=True, exist_ok=True)
    for n in (8, 16, 40):  # 先頭 8 桁が別の中身と重なったときだけ長くする
        dst = d / f"{stem}_{h[:n]}{src.suffix}"
        if not dst.exists():
            shutil.copyfile(src, dst)
            return dst, True
        if file_sha1(dst) == h:
            return dst, False
    raise ValueError(f"{dst} が別の中身で既にあります")

# --------------------------------------------------------------------------------------
# 切った版（cut や画面の「保存」で書き出したファイル）の拍・音ハメ
# --------------------------------------------------------------------------------------
# 切った版は解析し直さず、元の曲の解析（拍・小節の頭・音ハメの候補・セクション）を切った版の時刻へ移す。
# 元の曲で検出した拍がそのまま使え、つなぎ目の前後で検出がずれることもない。
CUTMAP_VERSION = 1
AUDIO_EXTS = (".flac", ".wav", ".mp3", ".m4a", ".aac", ".aiff", ".aif", ".ogg")
_NUM = r"\d+(?:\.\d+)?"
_RANGE = rf"{_NUM}-{_NUM}"
# default_name が付ける名前: 曲名_削除8-24_40-56[_guitar40-40.5抜き][_探索なし][_無音残し][_xfade40ms][_<ハッシュ>]
_CUT_NAME = re.compile(rf"^(?P<base>.+)_(?:削除(?P<rm>{_RANGE}(?:_{_RANGE})*)|無音削除)"
                       rf"(?P<opts>(?:_(?:[a-z]+{_RANGE}抜き|探索なし|無音残し|xfade{_NUM}ms))*)"
                       r"(?:_(?P<hash>[0-9a-f]{8,40}))?$")  # 書き出すときに付ける中身のハッシュ（無い名前も読む）


def _save_cut_map(dst: Path, song: Path, keep, head_cut, settings):
    """切った版が元の曲のどこを使っているかを、切った版のキャッシュに残す.

    keep は元の曲で残した区間（秒）の並びで、切った版ではこの順に続き、頭の無音 head_cut 秒が削られている。
    """
    info = dict(version=CUTMAP_VERSION, song=str(song), keep=[[float(a), float(b)] for a, b in keep],
                head_cut=float(head_cut), **settings)
    (_cache_dir(dst) / "cut.json").write_text(json.dumps(info, ensure_ascii=False))
    return info


def _parse_cut_name(stem):
    """default_name が付けた名前から（元の曲名, 設定）を読む。その形の名前でなければ None."""
    m = _CUT_NAME.match(stem)
    if not m:
        return None
    s = dict(remove=m["rm"].split("_") if m["rm"] else [], mute=[], search=True, trim=True, xfade_ms=20.0)
    for tok in filter(None, m["opts"].split("_")):
        if tok == "探索なし":
            s["search"] = False
        elif tok == "無音残し":
            s["trim"] = False
        elif tok.startswith("xfade"):
            s["xfade_ms"] = float(tok[5:-2])
        else:
            mm = re.fullmatch(rf"([a-z]+)({_RANGE})抜き", tok)
            s["mute"].append(f"{mm[1]}:{mm[2]}")
    named = stem[: m.start("hash") - 1] if m["hash"] else stem
    return (m["base"], s) if default_name(m["base"], **s) == named else None


def _find_original(cut: Path, base: str):
    """切った版の元の曲: 同じフォルダか、切った版が analysis/ の中ならその上のフォルダにある、名前が base の音声."""
    dirs = [cut.parent] + ([cut.parent.parent] if cut.parent.name == "analysis" else [])
    for d in dirs:
        for ext in AUDIO_EXTS:
            p = d / f"{base}{ext}"
            if p.exists() and p.resolve() != cut:
                return p.resolve()
    return None


def _cut_map(cut: Path):
    """cut が切った版なら、元の曲のどこを使っているか（_save_cut_map の形）。切った版でなければ None.

    書き出したときにキャッシュへ残した対応を使う。無ければ（別の Mac へ持ってきた、キャッシュを消した等）
    名前の設定で元の曲から作り直し、中身が同じことを確かめてから対応を残す。
    """
    p = _cache_dir(cut) / "cut.json"
    if p.exists():
        info = json.loads(p.read_text())
        if info.get("version") == CUTMAP_VERSION and Path(info["song"]).exists():
            return info
    parsed = _parse_cut_name(cut.stem)
    if not parsed:
        return None
    base, s = parsed
    song = _find_original(cut, base)
    if song is None:
        print(f"{cut.name} は {base} を切った版の名前ですが、元の曲が見つからないので、このファイルだけで解析します",
              file=sys.stderr)
        return None
    import numpy as np
    import soundfile as sf

    print(f"{cut.name} を {song.name} から作り直し、元の曲のどこを使っているか調べています…", file=sys.stderr)
    c = Cutter(song)
    try:
        out, _, keep = c.render(s["remove"], s["mute"], s["search"], s["xfade_ms"], s["trim"])
    except ValueError as e:
        print(f"{cut.name} を名前の設定で作り直せないので、このファイルだけで解析します（{e}）", file=sys.stderr)
        return None
    x, sr = sf.read(str(cut), always_2d=True)
    if sr != c.sr or x.shape != out.T.shape or np.abs(x - out.T).max() > 1e-3:
        print(f"{cut.name} は、名前の設定で {song.name} から作り直した音と中身が違うので、このファイルだけで解析します",
              file=sys.stderr)
        return None
    return _save_cut_map(cut, song, keep, c.head_cut, s)


def _cut_data(cut: Path, info):
    """元の曲の解析を、切った版の時刻へ移す（analysis_data と同じ形）.

    小節番号は切った版の頭から数え直す。つなぎ目は cut_from.joins（切った版の秒）。音ハメの点は、切った版で
    まだ選んでいなければ、元の曲で選んだ点のうち残した所を移して最初の案にする（保存はしない）。
    """
    import numpy as np
    import soundfile as sf

    song = Path(info["song"])
    src = analysis_data(song)
    dur = sf.info(str(cut)).duration
    segs, o = [], -info["head_cut"]
    for a, b in info["keep"]:
        segs.append((a, b, o))
        o += b - a

    def seg_of(t):
        """元の曲の t を含む残した区間（頭, 切った版でのその頭の時刻）。削った所か、切った版の外なら None."""
        for a, b, o in segs:
            if a - 1e-6 <= t < b - 1e-6:
                return (a, o) if -1e-6 <= o + t - a < dur else None
        return None

    def m(t):
        s = seg_of(t)
        return None if s is None else round(max(s[1] + t - s[0], 0.0), 4)

    beats, bpos, att = [], [], []
    for t, p, at in zip(src["beats"], src["beat_positions"], src["attacks"]):
        s = seg_of(t)
        if s:
            beats.append(round(s[1] + t - s[0], 4))
            bpos.append(p)
            # 立ち上がりが残した区間の頭より前なら（つなぎ目の直後の拍）、そこは前の区間の音なので頭に寄せる
            att.append(round(max(s[1] + max(at, s[0]) - s[0], 0.0), 4))
    hits = [dict(h, t=u) for h in src["hits"] if (u := m(h["t"])) is not None]
    db, dbi = [], []  # 切った版の小節の頭と、元の曲の小節番号
    for i, t in enumerate(src["downbeats"]):
        u = m(t)
        if u is not None and (not db or u > db[-1] + 0.05):
            db.append(u)
            dbi.append(i)
    if not db or db[-1] < dur - 0.5:
        db.append(dur)
        dbi.append(None)
    nb = len(db) - 1
    ob = src["bars"]
    bars = [dict(bar=j, start=db[j], end=db[j + 1],
                 vox=ob[dbi[j]]["vox"] if dbi[j] is not None and dbi[j] < len(ob) else 0.0) for j in range(nb)]
    newbar = {i: j for j, i in enumerate(dbi[:nb]) if i is not None}
    dba = np.asarray(db)

    sections = []
    sdb, last = src["downbeats"], len(src["sections"]) - 1
    for s in src["sections"]:
        if s["bar1"] > s["bar0"]:  # 画面と同じく小節の頭で区切る
            s0 = 0.0 if s["index"] == 0 else sdb[s["bar0"]]
            s1 = max(sdb[s["bar1"]], s["end"]) if s["index"] == last else sdb[s["bar1"]]
        else:
            s0, s1 = s["start"], s["end"]
        for a, b, o in segs:
            u0, u1 = max(o + max(s0, a) - a, 0.0), min(o + min(s1, b) - a, dur)
            if u1 - u0 < 0.3:
                continue
            sections.append(dict(index=len(sections), label=s["label"], start=round(u0, 3), end=round(u1, 3),
                                 bar0=int(np.argmin(np.abs(dba - u0))), bar1=int(np.argmin(np.abs(dba - u1))),
                                 pickup=0))
    phrases = []
    for p in src["phrases"]:
        run = []
        for j in (newbar[i] for i in range(p["bar0"], p["bar1"]) if i in newbar):
            if run and j != run[-1] + 1:
                phrases.append(dict(bar0=run[0], bar1=run[-1] + 1, group=p["group"]))
                run = []
            run.append(j)
        if run:
            phrases.append(dict(bar0=run[0], bar1=run[-1] + 1, group=p["group"]))

    own = _picks_path(cut).exists()
    picks = _load_picks(cut) if own else sorted({u for u in map(m, src["picks"]) if u is not None})
    cut_from = dict(song=song.name, remove=info.get("remove", []), mute=info.get("mute", []),
                    joins=[round(o, 3) for _, _, o in segs[1:] if 0 < o < dur], picks_from_song=bool(not own and picks))
    return dict(song=str(cut), duration=dur, bpm=src["bpm"], beats=beats, beat_positions=bpos, attacks=att, hits=hits,
                picks=picks, downbeats=db, bars=bars, sections=sections, phrases=phrases, cache=str(_cache_dir(cut)),
                cut_from=cut_from)


def song_data(song: Path):
    """曲の解析。切った版なら元の曲の解析を移したもの（cut_from が付く）、そうでなければ analysis_data."""
    info = _cut_map(song)
    return _cut_data(song, info) if info else analysis_data(song)

