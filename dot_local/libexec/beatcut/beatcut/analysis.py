"""曲の分析: 分離・拍と小節・音ハメの候補・立ち上がり・フレーズ・波形・スペクトル."""

from __future__ import annotations

import hashlib
import json
import os
import sys
import types
from pathlib import Path

CACHE = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "beatcut"


# --------------------------------------------------------------------------------------
# allin1 は NATTEN 0.15 の関数 API を使うが、NATTEN は macOS でビルドできず新しい版には
# その API が無い。同じ計算（近傍アテンション）を PyTorch だけで書いたものを差し込む。
# --------------------------------------------------------------------------------------
def _install_natten_shim():
    import torch

    def idx(n, k, dev):
        start = (torch.arange(n, device=dev) - k // 2).clamp(0, n - k)
        return start[:, None] + torch.arange(k, device=dev)

    def groups(length, d, dev):
        return [torch.arange(g, length, d, device=dev) for g in range(d)]

    def qk1(q, k, rpb, K, dil):
        B, h, L, D = q.shape
        out = q.new_empty(B, h, L, K)
        for pos in groups(L, dil, q.device):
            n = len(pos)
            ix = idx(n, K, q.device)
            a = (q[:, :, pos].unsqueeze(3) * k[:, :, pos][:, :, ix]).sum(-1)
            rel = ix - torch.arange(n, device=q.device)[:, None] + K - 1
            out[:, :, pos] = a + rpb[:, rel].unsqueeze(0)
        return out

    def av1(attn, v, K, dil):
        B, h, L, D = v.shape
        out = v.new_empty(B, h, L, D)
        for pos in groups(L, dil, v.device):
            ix = idx(len(pos), K, v.device)
            out[:, :, pos] = (attn[:, :, pos].unsqueeze(-1) * v[:, :, pos][:, :, ix]).sum(3)
        return out

    def qk2(q, k, rpb, K, dil):
        B, h, H, W, D = q.shape
        out = q.new_empty(B, h, H, W, K * K)
        for pr in groups(H, dil, q.device):
            for pc in groups(W, dil, q.device):
                n, m = len(pr), len(pc)
                ir, ic = idx(n, K, q.device), idx(m, K, q.device)
                qg = q[:, :, pr][:, :, :, pc]
                kk = k[:, :, pr][:, :, :, pc][:, :, ir][:, :, :, :, ic].permute(0, 1, 2, 4, 3, 5, 6)
                a = (qg[:, :, :, :, None, None] * kk).sum(-1)
                rr = ir - torch.arange(n, device=q.device)[:, None] + K - 1
                rc = ic - torch.arange(m, device=q.device)[:, None] + K - 1
                a = a + rpb[:, rr[:, None, :, None], rc[None, :, None, :]].unsqueeze(0)
                sub = out[:, :, pr]
                sub[:, :, :, pc] = a.reshape(B, h, n, m, K * K)
                out[:, :, pr] = sub
        return out

    def av2(attn, v, K, dil):
        B, h, H, W, D = v.shape
        out = v.new_empty(B, h, H, W, D)
        for pr in groups(H, dil, v.device):
            for pc in groups(W, dil, v.device):
                n, m = len(pr), len(pc)
                ir, ic = idx(n, K, v.device), idx(m, K, v.device)
                vv = v[:, :, pr][:, :, :, pc][:, :, ir][:, :, :, :, ic].permute(0, 1, 2, 4, 3, 5, 6)
                ag = attn[:, :, pr][:, :, :, pc].reshape(B, h, n, m, K, K)
                sub = out[:, :, pr]
                sub[:, :, :, pc] = (ag.unsqueeze(-1) * vv).sum((4, 5))
                out[:, :, pr] = sub
        return out

    mod = types.ModuleType("natten")
    fn = types.ModuleType("natten.functional")
    fn.natten1dqkrpb, fn.natten1dav, fn.natten2dqkrpb, fn.natten2dav = qk1, av1, qk2, av2
    mod.functional = fn
    sys.modules["natten"] = mod
    sys.modules["natten.functional"] = fn


STEMS = ("vocals", "drums", "bass", "other")
STEMS6 = ("guitar", "piano")  # htdemucs_6s でだけ分けられる楽器（--mute で使うときに分離する）


def _cache_dir(song: Path) -> Path:
    h = hashlib.sha1()
    with open(song, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    d = CACHE / h.hexdigest()[:16]
    d.mkdir(parents=True, exist_ok=True)
    return d


def _wav(song: Path, cache: Path) -> Path:
    """allin1 / demucs は名前で成果物を探すので、ASCII 名の wav にして渡す."""
    w = cache / "track.wav"
    if not w.exists():
        import subprocess

        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(song), "-ar", "44100", str(w)], check=True)
    return w


def _device():
    import torch

    return "mps" if torch.backends.mps.is_available() else ("cuda" if torch.cuda.is_available() else "cpu")


ROFORMER = "model_bs_roformer_ep_317_sdr_12.9755.ckpt"


def roformer_vocals(song: Path, cache: Path) -> Path:
    """BS-RoFormer で歌だけを分離する（Demucs より歌が太く、楽器の混ざりが少ない）.

    audio-separator は allin1 / Demucs と依存がぶつかりうるので、uv で別の環境を作って動かす。
    """
    out = cache / "roformer" / "vocals.wav"
    if out.exists():
        return out
    import glob
    import subprocess

    print("BS-RoFormer で歌を分離しています…", file=sys.stderr)
    d = cache / "roformer"
    d.mkdir(exist_ok=True)
    subprocess.run(["uv", "run", "-q", "--python", "3.11", "--with", "audio-separator[cpu]>=0.30", "audio-separator",
                    str(_wav(song, cache)), "--model_filename", ROFORMER, "--model_file_dir", str(CACHE / "models"),
                    "--output_dir", str(d), "--output_format", "WAV", "--single_stem", "Vocals"], check=True)
    Path(glob.glob(str(d / "*Vocals*.wav"))[0]).rename(out)
    return out


def run_allin1(song: Path):
    cache = _cache_dir(song)
    out = cache / "allin1.json"
    if out.exists():
        return cache, json.loads(out.read_text())
    _install_natten_shim()
    import subprocess

    import allin1

    wav = _wav(song, cache)
    stem_dir = cache / "demix" / "htdemucs" / "track"
    if not all((stem_dir / f"{s}.wav").exists() for s in STEMS):
        print("Demucs で音源を分離しています…", file=sys.stderr)
        subprocess.run([sys.executable, "-m", "demucs", "-n", "htdemucs", "-d", _device(), "-o", str(cache / "demix"),
                        str(wav)], check=True)
    print("allin1 で構成を解析しています…", file=sys.stderr)
    # 解析モデルは MPS の一部演算に未対応なので CPU で動かす（1 曲 1 分ほど）
    r = allin1.analyze(str(wav), device="cpu", demix_dir=str(cache / "demix"), spec_dir=str(cache / "spec"),
                       keep_byproducts=True, multiprocess=False)
    data = dict(bpm=r.bpm, beats=r.beats, downbeats=r.downbeats, beat_positions=r.beat_positions,
                segments=[dict(start=s.start, end=s.end, label=s.label) for s in r.segments])
    out.write_text(json.dumps(data))
    return cache, data


def _load(path: Path, sr: int, mono=True):
    import librosa

    y, _ = librosa.load(str(path), sr=sr, mono=mono)
    return y


def phrase_groups(cache: Path, downbeats, section_bars, n_bars_per_phrase=4):
    """小節ごとの和音の動き（歌と伴奏）で、似ているフレーズに同じ文字を付ける."""
    import librosa
    import numpy as np
    from scipy.cluster.hierarchy import fcluster, linkage

    sr, hop = 22050, 512
    stem_dir = cache / "demix" / "htdemucs" / "track"
    v = _load(stem_dir / "vocals.wav", sr)
    acc = _load(stem_dir / "other.wav", sr) + _load(stem_dir / "bass.wav", sr)
    fr = librosa.time_to_frames(np.asarray(downbeats), sr=sr, hop_length=hop)
    sub = np.sort(np.r_[fr, (fr[:-1] + fr[1:]) // 2, (3 * fr[:-1] + fr[1:]) // 4, (fr[:-1] + 3 * fr[1:]) // 4])
    nb = len(fr) - 1

    def feat(y):
        X = librosa.util.sync(librosa.feature.chroma_cqt(y=y, sr=sr, hop_length=hop), sub, aggregate=np.mean)
        return np.stack([X[:, 1 + 4 * i: 5 + 4 * i].T.ravel() for i in range(nb)])

    vr = librosa.feature.rms(y=v, hop_length=hop)[0]
    vox = np.array([vr[fr[i]:fr[i + 1]].mean() for i in range(nb)])
    vox = vox / (vox.max() + 1e-9)
    F = np.hstack([feat(v) * (vox[:, None] > 0.15), 0.7 * feat(acc)])
    F = F - F.mean(1, keepdims=True)
    F /= np.linalg.norm(F, axis=1, keepdims=True) + 1e-9
    # セクションの頭から 4 小節ずつ区切る（イントロが 6 小節のような曲でもフレーズの頭がずれない）
    spans = []
    for b0, b1 in section_bars:
        for s in range(b0, b1, n_bars_per_phrase):
            spans.append((s, min(s + n_bars_per_phrase, b1)))
    starts = [a for a, _ in spans]
    blocks = [F[a:b].ravel() for a, b in spans]
    L = max(len(b) for b in blocks)
    B = np.stack([np.pad(b, (0, L - len(b))) for b in blocks])
    lab = fcluster(linkage(B, "average", metric="cosine"), t=0.45, criterion="distance") if len(B) > 1 else [1]
    names: dict[int, str] = {}
    phrases = []
    for (a, b), l in zip(spans, lab):
        names.setdefault(int(l), "abcdefghijklmnopqrstuvwxyz"[len(names) % 26])
        phrases.append(dict(bar0=a, bar1=b, group=names[int(l)]))
    return phrases, vox.tolist()


def analysis_data(song: Path):
    import numpy as np
    import soundfile as sf

    cache, a1 = run_allin1(song)
    db = list(a1["downbeats"])
    dur = sf.info(str(song)).duration
    if db[-1] < dur - 0.5:
        db.append(dur)
    beat = 60.0 / a1["bpm"]

    def bar_of(t):
        """t 以降で最初の小節の頭。歌の食い込み（アウフタクト）で拍の途中から始まるセクションは次の小節に属する."""
        return int(np.searchsorted(db, t - 0.25 * beat))

    sections = []
    for i, s in enumerate(a1["segments"]):
        b0, b1 = bar_of(s["start"]), min(bar_of(s["end"]), len(db) - 1)
        sections.append(dict(index=i, label=s["label"], start=s["start"], end=s["end"], bar0=b0, bar1=b1,
                             pickup=round(max(db[b0] - s["start"], 0), 3) if b0 < len(db) else 0))
    sec_bars = [(s["bar0"], s["bar1"]) for s in sections if s["bar1"] > s["bar0"]]
    phrases, vox = phrase_groups(cache, db, sec_bars)
    bars = [dict(bar=i, start=db[i], end=db[i + 1], vox=round(vox[i], 3)) for i in range(len(db) - 1)]
    return dict(song=str(song), duration=dur, bpm=a1["bpm"], beats=a1["beats"], beat_positions=a1["beat_positions"],
                attacks=_attacks(song, a1["beats"], cache), hits=_hits(song, a1, cache), picks=_load_picks(song), downbeats=db, bars=bars,
                sections=sections, phrases=phrases, cache=str(cache))


HITS_VERSION = 5
HIT_KINDS = ("間のあと", "盛り上がり", "強打", "キメ", "歌い出し")


def _hits(song: Path, a1, cache: Path):
    """音ハメの候補: 映像の切り替えを合わせると気持ちよい「目立つ音」を、種類と点数を付けて返す.

    拍の格子とは別に、どれかのパート（分離したドラム・ベース・その他・歌）が立ち上がった瞬間をすべて候補にし、
    次の手がかりを 0〜1（曲の中での順位）にして点数にする。
      - 間のあと: 直前 100ms の音量の谷から直後 60ms の山までの差。一瞬静かになってから鳴る音（キメの
        「ちゃ・ちゃ・ちゃん」やブレイク明け）。ユーザーが選んだ切り替え位置ともっともよく合った手がかり
      - 盛り上がり: 直後 1 拍（または 1 小節）の音量が直前より大きい。大きいまま続く所
      - 強打: ドラムの立ち上がりが、前後 2 小節のドラムの立ち上がりの中央値よりどれだけ強いか
      - キメ: ドラム・ベース・その他が同時に強く立ち上がる
      - 歌い出し: 歌が無音から立ち上がる
    時刻は立ち上がりの強さのピーク（音が大きくなり始めて最初に大きく聞こえる所）。結果は曲ごとにキャッシュする。
    """
    out = cache / "hits.json"
    if out.exists():
        d = json.loads(out.read_text())
        if d.get("version") == HITS_VERSION:
            return d["hits"]
    import librosa
    import numpy as np

    sr, hop = 22050, 128  # 5.8ms
    stem_dir = cache / "demix" / "htdemucs" / "track"
    if not all((stem_dir / f"{s}.wav").exists() for s in STEMS):
        return []
    print("音ハメの候補を探しています…", file=sys.stderr)
    st = {k: _load(stem_dir / f"{k}.wav", sr) for k in STEMS}
    mix = _load(_wav(song, cache), sr)
    n = min(len(mix), *(len(v) for v in st.values()))
    mix = mix[:n]
    st = {k: v[:n] for k, v in st.items()}
    beats = np.asarray(a1["beats"])
    bpos = np.asarray(a1["beat_positions"])
    beat = 60.0 / a1["bpm"]
    fs = sr / hop

    env, ons = {}, {}
    for k, y in st.items():
        e = librosa.onset.onset_strength(y=y, sr=sr, hop_length=hop)
        e = e / (np.percentile(e, 99) + 1e-9)
        env[k] = e
        ons[k] = librosa.onset.onset_detect(onset_envelope=e, sr=sr, hop_length=hop, units="frames", delta=0.05)

    def db(x):
        return 20 * np.log10(np.maximum(x, 1e-5))

    L = db(librosa.feature.rms(y=mix, frame_length=1024, hop_length=hop)[0])
    Lf = db(librosa.feature.rms(y=mix, frame_length=512, hop_length=hop // 2)[0])  # 間を見る細かい音量（2.9ms）
    vr = db(librosa.feature.rms(y=st["vocals"], frame_length=1024, hop_length=hop)[0])
    quiet_v, loud_v = np.percentile(vr, 40), np.percentile(vr, 60)

    def mean_db(t0, t1, x=L):
        a = int(np.clip(round(t0 * fs), 0, len(x) - 1))
        b = int(np.clip(round(t1 * fs), 0, len(x) - 1))
        return float(db(np.mean(10 ** (x[a:max(b, a + 1)] / 20))))

    # 30ms 以内の立ち上がりは 1 つにまとめる
    allp = sorted({int(p) for k in ons for p in ons[k]})
    heads = []
    for p in allp:
        if not heads or p - heads[-1] > int(0.03 * fs):
            heads.append(p)
    dpk_t = ons["drums"] / fs
    dpk_v = env["drums"][ons["drums"]]
    w = int(0.035 * fs)
    rows = []
    for p in heads:
        t = p / fs
        sl = slice(max(p - w, 0), p + w + 1)
        s = {k: float(env[k][sl].max()) for k in env}
        near = dpk_v[np.abs(dpk_t - t) < 8 * beat]
        q = 2 * p
        pre = Lf[max(q - int(0.1 * fs * 2), 0):max(q - 1, 1)].min()
        post = Lf[q:q + int(0.06 * fs * 2)].max() if q < len(Lf) else pre
        i = int(np.searchsorted(beats, t) - 1)
        frac = (t - beats[i]) / (beats[i + 1] - beats[i]) if 0 <= i < len(beats) - 1 else 0.0
        if frac > 0.88:
            i, frac = i + 1, frac - 1
        rows.append(dict(
            t=t, contrast=float(post - pre), peak=float(post),
            jump=max(mean_db(t, t + beat) - mean_db(t - beat, t), mean_db(t, t + 4 * beat) - mean_db(t - 4 * beat, t)),
            acc=s["drums"] / (np.median(near) + 1e-9) if len(near) else 0.0,
            unison=sum(1 for k in ("drums", "bass", "other") if s[k] > 0.35) * min(s["bass"], s["other"], 1.0),
            vstart=bool(mean_db(t - 0.4, t - 0.03, vr) < quiet_v and mean_db(t, t + 0.3, vr) > loud_v),
            vocal=s["vocals"],
            downbeat=bool(0 <= i < len(bpos) and bpos[i] == 1 and abs(frac) < 0.12)))
    if not rows:
        return []

    def rank(key):
        v = np.array([r[key] for r in rows], dtype=float)
        return np.argsort(np.argsort(v)) / max(len(v) - 1, 1)

    rc, rp, rj, ra, ru, rv = (rank(k) for k in ("contrast", "peak", "jump", "acc", "unison", "vocal"))
    hits = []
    for k, r in enumerate(rows):
        kinds = {
            "間のあと": rc[k] * (0.5 + 0.5 * rp[k]),
            "盛り上がり": rj[k] if r["jump"] > 1.5 else 0.0,
            "強打": ra[k],
            "キメ": ru[k] if r["unison"] > 0.35 else 0.0,
            "歌い出し": rv[k] if r["vstart"] else 0.0,
        }
        score = (0.45 * rc[k] + 0.25 * rp[k] + 0.15 * ra[k] + 0.1 * ru[k] + 0.1 * r["vstart"] + 0.1 * r["downbeat"]
                 + 0.1 * (r["jump"] > 2))
        kind = max(kinds, key=kinds.get)
        hits.append(dict(t=round(r["t"], 4), kind=kind, score=round(float(score), 3),
                         kinds={a: round(float(b), 2) for a, b in kinds.items() if b >= 0.6},
                         gap=round(r["contrast"], 1), jump=round(r["jump"], 1), acc=round(float(r["acc"]), 2)))
    # 候補はすべて残す。1 フレームより近い候補は、画面が選んでいる fps に合わせてまとめる（mergeHits）。
    # どれを使うかは人が画面で選び、点数は丸の大きさにだけ使う
    out.write_text(json.dumps(dict(version=HITS_VERSION, hits=hits), ensure_ascii=False))
    return hits


def _picks_path(song: Path) -> Path:
    """画面で選んだ音ハメの点の置き場所（曲のフォルダの analysis/）."""
    return _default_dir(song) / f"{song.stem}.音ハメ.json"


def _load_picks(song: Path):
    """画面で選んだ音ハメの点（曲の秒、昇順）。まだ選んでいなければ空."""
    p = _picks_path(song)
    if not p.exists():
        return []
    try:
        return sorted(float(t) for t in json.loads(p.read_text()).get("picks", []))
    except (ValueError, TypeError, AttributeError):
        return []


def _save_picks(song: Path, picks):
    ts = sorted({round(float(t), 4) for t in picks if 0 <= float(t)})
    p = _picks_path(song)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(dict(version=1, picks=ts), ensure_ascii=False))
    return ts


def _attacks(song: Path, beats, cache: Path):
    """拍ごとに、実際に音が大きくなり始める瞬間（音の立ち上がり）の時刻を返す.

    拍の検出値は音のピークと立ち上がりの間に来る。映像の切り替えは立ち上がりに合わせると気持ちよく感じる
    ので、拍の前後 60ms にある立ち上がりへ寄せる（見つからなければ拍のまま）。立ち上がりは分離したドラム
    から探す（歌や伴奏に引っ張られず、キックやスネアの位置を拾える。全部の音からより多くの拍で見つかる）。
    """
    import librosa
    import numpy as np

    drums = cache / "demix" / "htdemucs" / "track" / "drums.wav"
    y = _load(drums if drums.exists() else song, 22050)
    hop = 64  # 約 3ms
    env = librosa.onset.onset_strength(y=y, sr=22050, hop_length=hop)
    peaks = librosa.onset.onset_detect(onset_envelope=env, sr=22050, hop_length=hop, units="frames")
    starts = librosa.frames_to_time(librosa.onset.onset_backtrack(peaks, env), sr=22050, hop_length=hop)
    out = []
    for t in beats:
        if len(starts):
            i = int(np.argmin(np.abs(starts - t)))
            out.append(round(float(starts[i]), 4) if abs(starts[i] - t) <= 0.06 else round(float(t), 4))
        else:
            out.append(round(float(t), 4))
    return out


def _peaks_of(x, n=1600):
    import numpy as np

    seg = np.array_split(np.abs(x), n)
    p = np.array([s.max() if len(s) else 0 for s in seg])
    return (p / (p.max() + 1e-9)).round(3).tolist()


def _peaks(song: Path, n=8000):
    return _peaks_of(_load(song, 8000), n)


SPEC_VERSION = 1


def _spectrogram(song: Path, cache: Path):
    """音ハメを選ぶ拡大波形の上に出すスペクトログラム（メル尺度、10ms ごと）.

    低い音ほど行を細かく取るメル尺度で 96 行。音量は曲のいちばん大きい所から -80dB までを 0〜255 にし、
    低い行から順に 1 列ずつ並べたバイト列を base64 にして返す（画面が色を付けて描く）。曲ごとにキャッシュする。
    """
    import base64

    out = cache / "spectrogram.json"
    if out.exists():
        d = json.loads(out.read_text())
        if d.get("version") == SPEC_VERSION:
            return d
    import librosa
    import numpy as np

    sr, hop, n_mels = 22050, 220, 96
    y = _load(_wav(song, cache), sr)
    m = librosa.feature.melspectrogram(y=y, sr=sr, n_fft=2048, hop_length=hop, n_mels=n_mels, fmin=30, fmax=sr / 2)
    db = librosa.power_to_db(m, ref=np.max, top_db=80.0)
    q = np.clip((db + 80.0) / 80.0 * 255, 0, 255).astype(np.uint8)
    d = dict(version=SPEC_VERSION, bins=n_mels, hop=hop / sr, frames=int(q.shape[1]), fmin=30, fmax=sr / 2,
             data=base64.b64encode(q.T.tobytes()).decode())
    out.write_text(json.dumps(d))
    return d

def _default_dir(song: Path) -> Path:
    """解析結果と書き出しの既定の置き場所: 曲と同じフォルダの analysis/（曲が analysis/ の中なら、そのフォルダ）."""
    return song.parent if song.parent.name == "analysis" else song.parent / "analysis"


