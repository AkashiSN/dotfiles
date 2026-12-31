"""削除範囲を指定して曲をつなぐ（Cutter）と、書き出した曲の保存・元の曲の解析の移し替え.

Cutter はプロジェクトの中のファイル（曲・凍結した解析・分離音・特徴量・つなぎ目の決定）だけを読むので、
プロジェクトを別の場所・別の Mac へ運んでも、同じ設定なら同じ音を作る。
"""

from __future__ import annotations

import json
from pathlib import Path

from .analysis import FEATURE_HOP, STEMS, STEMS6, ensure_stems, fingerprint, load, load_view, missing_part, stem_path
from .project import Project, ProjectError, file_sha1, project_lock, write_json_atomic


# --------------------------------------------------------------------------------------
# 24bit の書き出し
# --------------------------------------------------------------------------------------
# 書き出す音（previews/ の FLAC と cuts/ の WAV）は、ここで一度だけ 24bit の整数に丸めてから書く。libsndfile に
# 浮動小数のまま渡すと FLAC と WAV で丸め方が違い、同じ音でも経路によってバイト列（と名前のハッシュ）が変わる。
PCM24_SCALE = 2 ** 23


def to_pcm24(out):
    """(ch, n) の浮動小数を (n, ch) の int32（24bit の値。-2^23〜2^23-1、偶数への丸め）にする."""
    import numpy as np

    q = np.rint(np.asarray(out, dtype=np.float64) * PCM24_SCALE)
    return np.clip(q, -PCM24_SCALE, PCM24_SCALE - 1).astype(np.int32).T


def _write_int24(q, dst: Path, sr: int) -> None:
    """24bit の値の int32 を、そのまま 24bit の WAV / FLAC に書く（上位 24bit に詰めて渡すので丸めが入らない）."""
    import soundfile as sf

    sf.write(str(dst), q << 8, sr, subtype="PCM_24", format="FLAC" if dst.suffix.lower() == ".flac" else "WAV")


def write_pcm24(out, dst: Path, sr: int) -> None:
    _write_int24(to_pcm24(out), Path(dst), sr)


def flac_to_wav(src: Path, dst: Path) -> None:
    """24bit の FLAC を、整数のまま同じ値の 24bit WAV にする."""
    import soundfile as sf

    x, sr = sf.read(str(src), dtype="int32", always_2d=True)
    _write_int24(x >> 8, Path(dst), sr)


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


def _num(x: float) -> str:
    s = f"{x:g}"
    return s if float(s) == x else repr(x)


def normalize_remove(remove) -> list[str]:
    """削除範囲を並べ直して接する範囲をまとめた文字列の列にする（8-12 と 12-16 は 8-16）。書き方が違っても同じ音は同じ列になる."""
    return [f"{_num(a)}-{_num(b)}" for a, b in _parse_ranges(remove)]


def _mmss(t):
    return f"{int(t // 60)}:{t % 60:04.1f}"


# つなぎ目の選び方の版。選び方を変えたら上げる（記録 joins.json のうち、版の違うものは使わずに選び直す）
JOIN_METHOD = 2


def joins_key(remove, search) -> str:
    """つなぎ目の決定（analysis/joins.json）のキー: 正規化した削除範囲と、前後 1 小節を探すか.

    記録には、選んだときの解析の指紋（analysis.fingerprint）も付け、今の解析と違う記録は使わない。
    """
    return json.dumps(dict(remove=[[a, b] for a, b in _parse_ranges(remove)], search=bool(search)),
                      sort_keys=True, separators=(",", ":"))


def _joins_path(project: Project) -> Path:
    return project.analysis_dir / "joins.json"


class Cutter:
    """プロジェクトの曲・分離音・特徴量を読み込んでおき、削除範囲を変えながら何度でもつなぎ直す."""

    def __init__(self, project: Project):
        import librosa
        import numpy as np
        import soundfile as sf

        self.project = project
        self.song = project.song
        a1 = load(project)
        y, sr = sf.read(str(self.song), always_2d=True)
        self.y = y.T.astype(np.float64)  # (ch, n)
        self.sr = sr
        self.voc = self.read_stem(stem_path(project, "roformer", "vocals"))
        db = list(a1["downbeats"])
        self.dur = self.y.shape[1] / sr
        if db[-1] < self.dur - 0.5:
            db.append(self.dur)
        self.db = db
        self.beat = 60.0 / a1["bpm"]
        # つなぎ目の前後 W 秒は分離音源から合成する（歌の切り替えは最大 2.5 拍前後、そこにフェードが収まる長さ）
        self.W = max(3.5 * self.beat, 1.5)
        self._parts = {}

        # つなぎ目を探す特徴量（和音・音色・歌の音量の包絡・サンプルの差の大きさ）は凍結した features.npz から読む
        f = project.analysis_dir / "features.npz"
        if not f.is_file():
            raise missing_part("analysis/features.npz")
        with np.load(f) as z:
            self.C, self.Mz, self.vr = z["C"], z["Mz"], z["vr"]
            self.vref, self.jump_p9999 = float(z["vref"]), float(z["jump_p9999"])
        # 声の途切れ目は BS-RoFormer の歌と Demucs の歌の大きいほうで見る。BS-RoFormer の分離は小さな音を無音にする
        # ので、歌い出しの前の息や子音は Demucs の歌にだけ出る
        self.hvoc = self.read_stem(stem_path(project, "htdemucs", "vocals"))
        vh = librosa.feature.rms(y=librosa.resample(self.hvoc.mean(0), orig_sr=sr, target_sr=22050),
                                 frame_length=1024, hop_length=128)[0]
        self.vr = np.maximum(self.vr, np.pad(vh, (0, max(0, len(self.vr) - len(vh))))[: len(self.vr)])
        self.fingerprint = fingerprint(project)  # 読み込んだ解析の指紋（つなぎ目の記録と照らす）

    def read_stem(self, path):
        """分離音を（ch, サンプル）で読む。曲と同じサンプルレートで凍結してあるので再サンプルしない."""
        import numpy as np
        import soundfile as sf

        if not Path(path).is_file():
            raise ProjectError(f"分離音がありません: {Path(path).relative_to(self.project.root).as_posix()}")
        x, ssr = sf.read(str(path), always_2d=True)
        if ssr != self.sr:
            raise ProjectError(f"分離音のサンプルレートが曲と違います（{ssr} Hz / 曲 {self.sr} Hz）: "
                               f"{Path(path).relative_to(self.project.root).as_posix()}")
        x = x.T.astype(np.float64)
        ch, n = self.y.shape
        if x.shape[0] != ch:
            x = np.repeat(x.mean(0, keepdims=True), ch, 0)
        return np.pad(x, ((0, 0), (0, max(0, n - x.shape[1]))))[:, :n]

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
            ensure_stems(self.project, model)
            self._parts[model] = {n: self.read_stem(stem_path(self.project, model, n)) for n in names}
        return self._parts[model]

    def render(self, remove, mute=(), search=True, xfade_ms=20.0, trim_silence=True):
        """削除範囲（"8-24" の並び）と楽器を消す指定（"guitar:40-40.5"）から、つないだ音とつなぎ目の情報を返す."""
        import librosa
        import numpy as np

        y, voc, sr, db, pos, dur = self.y, self.voc, self.sr, self.db, self.pos, self.dur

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
        # 歌を止めている間の伴奏 = 元の音 − Demucs の歌（BS-RoFormer が拾わない息や子音も除く）
        acc = y - self.hvoc

        ranges, start, end = self._span(remove)

        # つなぎ目の決定は、同じ削除範囲・探索の指定なら記録したものを使う（探索の計算は環境で僅かにずれうる）。
        # 探索しないとき（search=False）は範囲ごとに記録し、ほかの範囲の有無で決定が変わらないようにする
        jp = _joins_path(self.project)
        keys = ([joins_key([f"{_num(a)}-{_num(b)}"], False) for a, b in ranges] if not search
                else [joins_key(remove, search)])
        size = len(ranges) if search else 1

        def recorded():
            rec = json.loads(jp.read_text(encoding="utf-8")) if jp.is_file() else {}
            # ほかの解析や、前の選び方の記録は捨てる
            rec = {k: v for k, v in rec.items() if v.get("analysis") == self.fingerprint and v.get("method") == JOIN_METHOD}
            got = []
            for k in keys:
                c = rec.get(k, {}).get("chosen")
                got.append(c if c is not None and len(c) == size else None)
            return rec, got

        got = recorded()[1]
        # 記録の無い鍵の分だけ探索する（探索は重いので、鍵の外で計算する）
        found = {i: self._search(ranges if search else [ranges[i]], search, start, end)
                 for i, c in enumerate(got) if c is None}
        if found:
            with project_lock(self.project.root):  # ほかのキーの記録を取りこぼさないよう、読み直してから書く
                rec, got = recorded()
                for i, f in found.items():
                    if got[i] is None:
                        got[i] = f
                        rec[keys[i]] = dict(analysis=self.fingerprint, method=JOIN_METHOD, chosen=f)
                write_json_atomic(jp, rec)
        chosen = got[0] if search else [g[0] for g in got]
        if not search:
            self._check_gaps(ranges, chosen, start, end)

        joins = []
        for c in chosen:
            joins.append(dict(bar_from=c["ia"], bar_to=c["ib"], t_from=c["ta"], t_to=c["tb"], score=round(c["score"], 3),
                              vocal_out=round(c["ra"], 3), vocal_in=round(c["rb"], 3),
                              vocal_level=round(c["vcost"], 3)))
        return self._assemble(y, voc, inst, acc, joins, start, end, xfade_ms, trim_silence)

    def _span(self, remove):
        """削除範囲から、つなぐ範囲（曲の頭・終わりの削除を除く）と、残す部分の始まり・終わり（秒）を決める."""
        last = len(self.db) - 1  # 最後の小節の終わり（曲の終わり）
        ranges = _parse_ranges(remove)
        # 曲の頭から・曲の終わりまでの削除は、つながずにそこから始める / そこで終える
        if ranges and ranges[0][0] <= 0 and ranges[0][1] >= last:
            raise ValueError("残る部分がありません")
        start, end = 0.0, self.dur
        if ranges and ranges[0][0] <= 0:
            start = self.pos(ranges.pop(0)[1])
        if ranges and ranges[-1][1] >= last:
            end = self.pos(ranges.pop()[0])
        if not start < end:
            raise ValueError("残る部分がありません")
        return ranges, start, end

    def _check_gaps(self, ranges, chosen, start, end):
        """記録から読んだつなぎ目が、今の残す部分に収まり、隣り合う合成区間が重ならない（間が 2W 以上ある）ことを確かめる."""
        W = self.W
        for i, c in enumerate(chosen):
            if (i == 0 and c["ta"] - W < start) or (i == len(chosen) - 1 and c["tb"] + W > end) \
                    or (i > 0 and c["ta"] - W < chosen[i - 1]["tb"] + W):
                a, b = ranges[i]
                raise ValueError(f"範囲 {a:g}-{b:g} はつなげません: 小節は 0〜{len(self.db) - 1} で、つなぎ目の前後には残す部分が "
                                 f"{W:.1f} 秒ずつ（2 つのつなぎ目の間は {2 * W:.1f} 秒）要ります。範囲を広げて"
                                 "曲の頭・終わりや隣の範囲とまとめるか、間を空けてください")

    def suggest(self, remove, rng):
        """remove 全体の頭・終わりの削り方の下で、範囲 rng を前後 1 小節から探した (ia, ib)（小節）を返す。記録はしない."""
        _, start, end = self._span(remove)
        found = self._search(_parse_ranges([rng]), True, start, end)[0]
        return found["ia"], found["ib"]

    def _search(self, ranges, search, start, end):
        """削除範囲ごとのつなぎ目（前後 1 小節ずらした組から、和音・音色と歌の途切れ目でいちばん良いもの）を選ぶ.

        ranges は曲の頭・終わりの削除を除いた範囲、start / end は残す部分の始まりと終わり（秒）。
        範囲ごとに ia, ib（小節）・ta, tb（秒）・ra, rb（歌を止める / 入れる位置の ta からの秒）・score・vcost を返す。
        """
        import librosa
        import numpy as np

        db, beat, pos, vox_at, W = self.db, self.beat, self.pos, self.vox_at, self.W
        C, Mz, hop = self.C, self.Mz, FEATURE_HOP
        last = len(db) - 1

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
                    # 両側で切った所の声はどちらも聞こえるので足す（大きいほうだけだと、もう片側がそれより小さい
                    # 範囲で、つなぎ目に近づける加点に負けて、消す言葉の立ち上がりまで寄ってしまう）
                    c = va + vB[k] + 0.02 * (abs(ra) + abs(rb)) / beat + 0.03 * (rb - ra) / beat
                    if best is None or c < best[0]:
                        best = (c, float(ra), float(rb))
            return best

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
        return [dict(ia=float(ia), ib=float(ib), ra=float(ra), rb=float(rb), ta=float(ta), tb=float(tb), score=float(sc),
                     vcost=float(vcost)) for _, sc, ia, ib, (vcost, ra, rb), ta, tb in chosen]

    def _assemble(self, y, voc, inst, acc, joins, start, end, xfade_ms, trim_silence):
        """つなぎ目の決定から、つないだ音とつなぎ目の情報（警告を含む）・残した区間を作る."""
        import numpy as np

        sr, dur, vox_at, W = self.sr, self.dur, self.vox_at, self.W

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
            ra, rb = j["vocal_out"], j["vocal_in"]
            # 前側の歌を止めてから、伴奏が後ろ側へ切り替わる（後ろ側の歌が頭より後に入るときはその歌が入る）までの
            # 伴奏は、元の音 − Demucs の歌にする。元の音 − BS-RoFormer の歌には、BS-RoFormer が拾わない息や子音（消す
            # 部分の歌い出しの前の息など）が残る。切り替えは歌のフェードと同じ長さで、前側は歌のフェードと同じ所なので、
            # 元の音から Demucs の歌を除く量が滑らかに変わる
            inst_w = switch(inst, inst_r + xfade_ms / 2000, xf_inst)
            acc_w = switch(acc, inst_r + xfade_ms / 2000, xf_inst)
            idx = np.arange(inst_w.shape[1])
            up = np.clip((idx - (nA + (ra - xf_voc / sr) * sr)) / xf_voc, 0, 1)
            end = max(rb + xf_voc / sr / 2, inst_r + xfade_ms / 2000 + xf_voc / sr)
            down = np.clip((nA + end * sr - idx) / xf_voc, 0, 1)
            m = np.sin(0.5 * np.pi * np.minimum(up, down)) ** 2
            mixw = inst_w * (1 - m) + acc_w * m + switch_gap(voc, ra - xf_voc / sr, rb + xf_voc / sr / 2, xf_voc)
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
        self.head_cut = head_cut  # 丸めない値（書き出した曲と元の曲の時刻の対応に使う）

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
        """WAV / FLAC は write_pcm24 で書く（どちらも同じ 24bit の値になる）。ほかの形式は soundfile の既定で."""
        import soundfile as sf

        dst = Path(dst)
        if dst.suffix.lower() in (".wav", ".flac"):
            write_pcm24(out, dst, self.sr)
        else:
            sf.write(str(dst), out.T, self.sr)


def default_name(stem, remove, mute=(), search=True, trim=True, xfade_ms=20.0):
    """書き出すファイル名の既定（書き出すときに place_by_hash が中身のハッシュを付ける）。作ったときの設定を全部入れ、
    名前から同じ物を作り直せるようにする.

    曲名_削除8-24_40-56[_guitar40-40.5抜き][_探索なし][_無音残し][_xfade40ms]。範囲が無ければ 曲名_無音削除。
    既定どおりの設定（探索あり・無音を削る・xfade 20ms）は名前に入れない。
    """
    name = f"{stem}_削除" + "_".join(normalize_remove(remove)) if remove else f"{stem}_無音削除"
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
# 書き出した曲（cuts/ に保存したファイル）と、その拍・音ハメ
# --------------------------------------------------------------------------------------
# 書き出した曲は解析し直さず、元の曲の解析（拍・小節の頭・音ハメの候補・セクション）を書き出した曲の時刻へ移す。
# 元の曲のどこを使っているかは、保存したときに project.json の cuts に残す。
def save_cut(project: Project, wav: Path, settings: dict, keep, head_cut: float, joins: list, *,
             label: str | None = None, pairs: list[dict] | None = None) -> tuple[Path, bool]:
    """つないだ音 wav を cuts/<設定の名前>_<中身のハッシュ>.wav に置き、元の曲との対応を project.json に残す.

    keep は元の曲で残した区間（秒）の並びで、書き出した曲ではこの順に続き、頭の無音 head_cut 秒が削られている。
    label は書き出した曲の名前、pairs はつなぎ目の鍵ごとに選んだ組（[{"key","from","to"}]）で、None なら記録に足さない。
    同じ中身のファイルが既にあれば書かない。（置いたパス, 書いたか）を返す。
    """
    stem = default_name(project.song.stem, settings["remove"], settings.get("mute") or [], settings.get("search", True),
                        settings.get("trim", True), settings.get("xfade_ms", 20.0))
    dst, written = place_by_hash(Path(wav), project.cuts_dir, stem)
    info = dict(file=dst.relative_to(project.root).as_posix(), sha1=file_sha1(dst),
                remove=list(settings["remove"]), mute=list(settings.get("mute") or []),
                search=bool(settings.get("search", True)), trim=bool(settings.get("trim", True)),
                xfade_ms=float(settings.get("xfade_ms", 20.0)),
                keep=[[float(a), float(b)] for a, b in keep], head_cut=float(head_cut),
                joins=[{k: float(j[k]) for k in ("t_out", "bar_from", "bar_to", "t_from", "t_to")} for j in joins])
    if label is not None:
        info["label"] = label
    if pairs is not None:
        info["pairs"] = pairs
    project.update(lambda s: s.setdefault("cuts", {}).__setitem__(dst.stem, info))
    return dst, written


def _bar_at(downbeats, t):
    """元の曲の t 秒を小節番号にする（pos の逆。40.5 = 40 小節の真ん中）."""
    import numpy as np

    db = downbeats
    if t >= db[-1]:
        b = len(db) - 1
    else:
        i = min(max(int(np.searchsorted(db, t, side="right")) - 1, 0), len(db) - 2)
        b = round(i + (t - db[i]) / (db[i + 1] - db[i]), 3)
    return int(b) if float(b).is_integer() else b


def time_map(project: Project, key: str):
    """書き出した曲 cuts/<key> について（保存情報, 残した区間, 書き出した曲の長さ, 区間の検索, 時刻の写し）を返す.

    残した区間は (元の曲での頭, 終わり, 書き出した曲でのその頭の時刻)。seg_of(t) は元の曲の t を含む区間の
    (頭, 書き出した曲でのその頭の時刻) で、削った所か書き出した曲の外なら None。m(t) は t を書き出した曲の秒へ写す（同じ条件で None）。
    """
    import soundfile as sf

    try:
        info = project.state["cuts"][key]
    except KeyError:
        raise ProjectError(f"{key} はこのプロジェクトに書き出した曲ではありません") from None
    f = project.root / info["file"]
    if not f.is_file():
        raise ProjectError(f"書き出した曲 {key} のファイルがありません: {info['file']}")
    dur = sf.info(str(f)).duration
    segs, o = [], -info["head_cut"]
    for a, b in info["keep"]:
        segs.append((a, b, o))
        o += b - a

    def seg_of(t):
        for a, b, o in segs:
            if a - 1e-6 <= t < b - 1e-6:
                return (a, o) if -1e-6 <= o + t - a < dur else None
        return None

    def m(t):
        s = seg_of(t)
        return None if s is None else round(max(s[1] + t - s[0], 0.0), 4)

    return info, segs, dur, seg_of, m


def cut_data(project: Project, key: str) -> dict:
    """元の曲の解析を、書き出した曲 cuts/<key> の時刻へ移す（曲の解析と同じ形に cut_from を足したもの）.

    小節番号は書き出した曲の頭から数え直す。cut_from には、つなぎ目（書き出した曲の秒）と、元の曲の全体マップ用の
    orig（長さ・セクション・波形・削った所）と、つなぎ目ごとのラベル用の cut_joins を入れる。
    """
    import numpy as np

    info, segs, dur, seg_of, m = time_map(project, key)
    cut = project.root / info["file"]
    src = load(project)

    beats, bpos, att = [], [], []
    for t, p, at in zip(src["beats"], src["beat_positions"], src["attacks"]):
        s = seg_of(t)
        if s:
            beats.append(round(s[1] + t - s[0], 4))
            bpos.append(p)
            # 立ち上がりが残した区間の頭より前なら（つなぎ目の直後の拍）、そこは前の区間の音なので頭に寄せる
            att.append(round(max(s[1] + max(at, s[0]) - s[0], 0.0), 4))
    hits = [dict(h, t=u) for h in src["hits"] if (u := m(h["t"])) is not None]
    db, dbi = [], []  # 書き出した曲の小節の頭と、元の曲の小節番号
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

    # 元の曲で削った所（残した区間の外）: [元の秒の始まり, 終わり, 小節の始まり, 終わり]
    odur = src["duration"]
    removed, prev = [], 0.0
    for a, b in info["keep"] + [[odur, odur]]:
        if a - prev > 1e-6:
            removed.append([round(prev, 3), round(a, 3), _bar_at(sdb, prev), _bar_at(sdb, a)])
        prev = b
    orig = dict(duration=odur, sections=src["sections"], peaks=load_view(project)["peaks"], removed=removed)
    cut_joins = [{k: j[k] for k in ("t_out", "bar_from", "bar_to", "t_from", "t_to")} for j in info["joins"]]
    cut_from = dict(song=project.song.name, remove=info.get("remove", []), mute=info.get("mute", []),
                    joins=[round(o, 3) for _, _, o in segs[1:] if 0 < o < dur], orig=orig, cut_joins=cut_joins)
    return dict(song=str(cut), duration=dur, bpm=src["bpm"], beats=beats, beat_positions=bpos, attacks=att, hits=hits,
                downbeats=db, bars=bars, sections=sections, phrases=phrases, cut_from=cut_from)
