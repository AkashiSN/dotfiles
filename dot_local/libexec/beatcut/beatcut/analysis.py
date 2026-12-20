"""曲の分析: 分離・拍と小節・音ハメの候補・立ち上がり・フレーズ・波形・スペクトル・つなぎ目の特徴量.

一度計算した結果はプロジェクトの analysis/ に置き（凍結）、そろっていれば計算し直さない。
"""

from __future__ import annotations

import json
import os
import sys
import types
from pathlib import Path
from typing import Callable

from .project import Project, ProjectError, analysis_lock, project_lock, write_json_atomic

ANALYSIS_FORMAT = 1
# 解析の段階。run_into が実行する順（画面の進み具合に使う）
STAGES = ("stems", "vocals", "features", "view", "structure", "hits")
# 解析を読めないときの直し方。消すと analyze が途中から作り直す（そろった分離音は残すが、解析と特徴量は計算し直す）
REBUILD = ("analysis/analysis.json を消してから beatcut analyze で作り直してください"
           "（作り直すと拍やつなぎ目が前と変わり、同じ設定で切っても音が変わることがあります）")
# analysis.json に要るキー（画面・切る・マーカーが読む）
ANALYSIS_KEYS = ("bpm", "beats", "beat_positions", "attacks", "downbeats", "bars", "sections", "phrases", "hits",
                 "duration")


def missing_part(rel: str) -> ProjectError:
    return ProjectError(f"解析の一部が欠けています: {rel}。{REBUILD}")
# 解析モデルの重みの置き場所（プロジェクトには入れない）
MODELS = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "beatcut" / "models"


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
MODEL_STEMS = {"htdemucs": STEMS, "htdemucs_6s": STEMS + STEMS6, "roformer": ("vocals",)}
ROFORMER = "model_bs_roformer_ep_317_sdr_12.9755.ckpt"
FEATURE_HOP = 512  # features.npz の C / Mz の 1 列の長さ（22050Hz のサンプル数）


# --------------------------------------------------------------------------------------
# プロジェクトの analysis/ の置き場所
#   analysis.json  拍・小節・セクション・音ハメの候補など。files に下の成果物の相対パスと大きさを持ち、最後に書く
#   view.json      画面の波形とスペクトログラム
#   features.npz   つなぎ目を探す特徴量（Cutter が使う）
#   stems/<モデル>/<名前>.flac  分離音（元の曲のサンプルレート）
#   work/          計算中だけ使う作業場所（終わったら消す）
# --------------------------------------------------------------------------------------
def stem_path(project: Project, model: str, name: str) -> Path:
    return project.stems_dir / model / f"{name}.flac"


def _work(project: Project) -> Path:
    return project.analysis_dir / "work"


def _stems_complete(project: Project, model: str) -> bool:
    return all(stem_path(project, model, n).exists() for n in MODEL_STEMS[model])


def _work_wav(project: Project) -> Path:
    """allin1 / demucs は名前で成果物を探すので、ASCII 名の wav にして渡す."""
    w = _work(project) / "track.wav"
    if not w.exists():
        import subprocess

        w.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(project.song), "-ar", "44100", str(w)], check=True)
    return w


def _device():
    import torch

    return "mps" if torch.backends.mps.is_available() else ("cuda" if torch.cuda.is_available() else "cpu")


def _tmp_beside(path: Path, suffix: str) -> Path:
    import tempfile

    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=suffix)
    os.close(fd)
    return Path(tmp)


def _to_flac(src: Path, dst: Path, sr: int) -> None:
    """分離した wav を、元の曲のサンプルレートの FLAC にして置く.

    サンプルレートが同じで 16bit ならサンプルをそのまま入れ、再サンプルするときは 24bit で書く。
    """
    import soundfile as sf

    info = sf.info(str(src))
    tmp = _tmp_beside(dst, ".tmp")
    try:
        if info.samplerate == sr and info.subtype == "PCM_16":
            x, _ = sf.read(str(src), dtype="int16", always_2d=True)
            sf.write(str(tmp), x, sr, format="FLAC", subtype="PCM_16")
        else:
            import librosa

            x, ssr = sf.read(str(src), always_2d=True)
            if ssr != sr:
                x = librosa.resample(x.T, orig_sr=ssr, target_sr=sr).T
            sf.write(str(tmp), x, sr, format="FLAC", subtype="PCM_24")
        os.replace(tmp, dst)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _separate(project: Project, model: str) -> None:
    """分離して stems/<model>/ に置く。残っていた途中の物は消してから作る."""
    import shutil
    import subprocess

    import soundfile as sf

    shutil.rmtree(project.stems_dir / model, ignore_errors=True)
    wav = _work_wav(project)
    sr = sf.info(str(project.song)).samplerate
    if model == "roformer":
        # BS-RoFormer は Demucs より歌が太く、楽器の混ざりが少ない。audio-separator は allin1 / Demucs と依存が
        # ぶつかりうるので、uv で別の環境を作って動かす
        print("BS-RoFormer で歌を分離しています…", file=sys.stderr)
        d = _work(project) / "roformer"
        shutil.rmtree(d, ignore_errors=True)
        d.mkdir(parents=True)
        subprocess.run(["uv", "run", "-q", "--python", "3.11", "--with", "audio-separator[cpu]>=0.30", "audio-separator",
                        str(wav), "--model_filename", ROFORMER, "--model_file_dir", str(MODELS),
                        "--output_dir", str(d), "--output_format", "WAV", "--single_stem", "Vocals"], check=True)
        _to_flac(next(d.glob("*Vocals*.wav")), stem_path(project, model, "vocals"), sr)
        return
    print(f"Demucs（{model}）で音源を分離しています…", file=sys.stderr)
    subprocess.run([sys.executable, "-m", "demucs", "-n", model, "-d", _device(), "-o", str(_work(project) / "demix"),
                    str(wav)], check=True)
    for n in MODEL_STEMS[model]:
        _to_flac(_work(project) / "demix" / model / "track" / f"{n}.wav", stem_path(project, model, n), sr)


def _model_rels(project: Project, model: str) -> tuple[list[Path], list[str]]:
    paths = [stem_path(project, model, n) for n in MODEL_STEMS[model]]
    return paths, [p.relative_to(project.root).as_posix() for p in paths]


def _separate_clean(project: Project, model: str) -> None:
    import shutil

    try:
        _separate(project, model)
    finally:
        shutil.rmtree(_work(project), ignore_errors=True)


def stems_ready(project: Project, model: str) -> bool:
    """model の分離音が使える状態かを返す。分離はしない.

    凍結済みなら analysis.json の files に全部載っていれば True、一部だけ載っているときは ensure_stems と同じ
    ProjectError。載っていなければ（まだ記録していない）ファイルがそろっているかを返す。
    """
    if not (project.analysis_dir / "analysis.json").exists():
        return _stems_complete(project, model)
    listed = {e["path"] for e in load(project)["files"]}
    _, rels = _model_rels(project, model)
    if all(r in listed for r in rels):
        return True
    if any(r in listed for r in rels):
        raise missing_part(next(r for r in rels if r not in listed))
    return _stems_complete(project, model)


def ensure_stems(project: Project, model: str) -> None:
    """model の分離音を用意する（htdemucs_6s は使うときに作る）.

    解析の後に作った分離音も analysis.json の files に足し、ほかの成果物と同じく凍結する。files に載っている分離音が
    欠けている・大きさが違うときは作り直さず ProjectError（Demucs は毎回結果が違うので、黙って作り直すと前に作った版と
    音が変わる）。files に無く、そろってもいない（まだ作っていない・途中で止まった）ときだけ分離する。
    分離するときはプロジェクトの解析の鍵を取り、取れたらそろったかを確かめ直す（待つ間にほかが作ったかもしれない）。
    """
    if not (project.analysis_dir / "analysis.json").exists():  # 解析の途中（run_into）から呼ばれたとき
        if not _stems_complete(project, model):
            with analysis_lock(project.root):
                if not _stems_complete(project, model):
                    _separate_clean(project, model)
        return
    paths, rels = _model_rels(project, model)
    if stems_ready(project, model):
        listed = {e["path"] for e in load(project)["files"]}
        if all(r in listed for r in rels):
            return
        _add_files(project, paths)  # そろっているが記録の前に作った分
        return
    with analysis_lock(project.root):
        if stems_ready(project, model):  # 待つ間にほかが作った
            listed = {e["path"] for e in load(project)["files"]}
            if not all(r in listed for r in rels):
                _add_files(project, paths)
            return
        _separate_clean(project, model)
        _add_files(project, paths)


def _add_files(project: Project, paths: list[Path]) -> None:
    """analysis.json の files に成果物を足す（ほかのプロセスの更新を取りこぼさないよう、ロックの中で読み直して書く）."""
    f = project.analysis_dir / "analysis.json"
    with project_lock(project.root):
        d = json.loads(f.read_text(encoding="utf-8"))
        have = {e["path"] for e in d["files"]}
        for p in paths:
            rel = p.relative_to(project.root).as_posix()
            if rel not in have:
                d["files"].append(dict(path=rel, size=p.stat().st_size))
        write_json_atomic(f, d)


def _allin1_inputs(project: Project) -> Path:
    """allin1 に渡す分離音（work/demix/htdemucs/track/*.wav）を、凍結した stems/htdemucs の FLAC から作る.

    分離したばかりでも、途中から続けるときでも、allin1 は同じ作り方の入力を読む。
    """
    import shutil

    import soundfile as sf

    demix = _work(project) / "demix"
    track = demix / "htdemucs" / "track"
    shutil.rmtree(track, ignore_errors=True)
    track.mkdir(parents=True)
    for n in STEMS:
        x, sr = sf.read(str(stem_path(project, "htdemucs", n)), always_2d=True)
        if sr != 44100:
            import librosa

            x = librosa.resample(x.T, orig_sr=sr, target_sr=44100).T
        sf.write(str(track / f"{n}.wav"), x, 44100, subtype="PCM_16")
    return demix


def _allin1(project: Project) -> dict:
    """allin1 で拍・小節の頭・セクションを推定する。Demucs の分離音は stems/htdemucs のものを渡す."""
    _install_natten_shim()
    import allin1

    wav = _work_wav(project)
    demix = _allin1_inputs(project)
    print("allin1 で構成を解析しています…", file=sys.stderr)
    # 解析モデルは MPS の一部演算に未対応なので CPU で動かす（1 曲 1 分ほど）
    r = allin1.analyze(str(wav), device="cpu", demix_dir=str(demix), spec_dir=str(_work(project) / "spec"),
                       keep_byproducts=True, multiprocess=False)
    return dict(bpm=float(r.bpm), beats=[float(t) for t in r.beats], downbeats=[float(t) for t in r.downbeats],
                beat_positions=[int(b) for b in r.beat_positions],
                segments=[dict(start=float(s.start), end=float(s.end), label=s.label) for s in r.segments])


def _load(path: Path, sr: int, mono=True):
    import librosa

    y, _ = librosa.load(str(path), sr=sr, mono=mono)
    return y


def phrase_groups(project: Project, downbeats, section_bars, n_bars_per_phrase=4):
    """小節ごとの和音の動き（歌と伴奏）で、似ているフレーズに同じ文字を付ける."""
    import librosa
    import numpy as np
    from scipy.cluster.hierarchy import fcluster, linkage

    sr, hop = 22050, 512
    v = _load(stem_path(project, "htdemucs", "vocals"), sr)
    acc = _load(stem_path(project, "htdemucs", "other"), sr) + _load(stem_path(project, "htdemucs", "bass"), sr)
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


def _compute_analysis_json(project: Project, on_stage: Callable[[str], None] | None = None) -> dict:
    """analysis.json の中身（format と files を除く）を計算する."""
    import soundfile as sf

    if on_stage:
        on_stage("structure")
    a1 = _allin1(project)
    dur = sf.info(str(project.song)).duration
    d = _structure(project, a1, dur)
    if on_stage:
        on_stage("hits")
    return dict(bpm=a1["bpm"], beats=a1["beats"], beat_positions=a1["beat_positions"],
                attacks=_attacks(project, a1["beats"]), **d, hits=_hits(project, a1), duration=dur)


def bar_heads(downbeats, dur: float, beat: float) -> list[float]:
    """allin1 の小節の頭を、曲の終わり（dur）で閉じた並びにする.

    allin1 は曲の終わりの数小節で拍を見失うことがあり、そのままだと最後の小節が終わりの部分ごと 1 つの長い
    小節になって、セクションの境（サビと終わり）で切れない。最後の小節の頭から曲の終わりまでが 1.5 小節より
    長ければ、直前の小節の長さ（最後の 8 小節の中央値）で小節の頭を補う。最後の小節は 0.5〜1.5 小節の長さで
    曲の終わりまで伸ばす（0.5 秒に満たない端は小節にしない）。
    """
    import numpy as np

    db = [float(t) for t in downbeats]
    gaps = np.diff(db[-9:])
    bar = float(np.median(gaps)) if len(gaps) else 4 * beat
    while dur - db[-1] > 1.5 * bar:
        db.append(db[-1] + bar)
    if db[-1] < dur - 0.5:
        db.append(dur)
    return db


def _structure(project: Project, a1: dict, dur: float) -> dict:
    """allin1 の小節の頭とセクションから、小節（downbeats / bars）・セクション・フレーズを作る."""
    import numpy as np

    beat = 60.0 / a1["bpm"]
    db = bar_heads(a1["downbeats"], dur, beat)

    def bar_of(t):
        """t の属する小節の頭（セクションの境を小節の頭へ寄せる）.

        小節の頭から 1 拍以内に始まるなら、その小節（歌い出しが拍より遅れただけ）。それより後なら、次の小節の頭の前から
        食い込んでいる（アウフタクト）とみなして次の小節に属する.
        """
        return int(np.searchsorted(db, t - beat))

    sections = []
    for i, s in enumerate(a1["segments"]):
        b0, b1 = bar_of(s["start"]), min(bar_of(s["end"]), len(db) - 1)
        sections.append(dict(index=i, label=s["label"], start=s["start"], end=s["end"], bar0=b0, bar1=b1,
                             pickup=round(max(db[b0] - s["start"], 0), 3) if b0 < len(db) else 0))
    sec_bars = [(s["bar0"], s["bar1"]) for s in sections if s["bar1"] > s["bar0"]]
    phrases, vox = phrase_groups(project, db, sec_bars)
    bars = [dict(bar=i, start=db[i], end=db[i + 1], vox=round(vox[i], 3)) for i in range(len(db) - 1)]
    return dict(downbeats=db, bars=bars, sections=sections, phrases=phrases)


HIT_KINDS = ("間のあと", "盛り上がり", "強打", "キメ", "歌い出し")


def _hits(project: Project, a1):
    """音ハメの候補: 映像の切り替えを合わせると気持ちよい「目立つ音」を、種類と点数を付けて返す.

    拍とは別に、どれかのパート（分離したドラム・ベース・その他・歌）が立ち上がった瞬間をすべて候補にし、
    次の手がかりを 0〜1（曲の中での順位）にして点数にする。
      - 間のあと: 直前 100ms の音量の谷から直後 60ms の山までの差。一瞬静かになってから鳴る音（キメの
        「ちゃ・ちゃ・ちゃん」やブレイク明け）。ユーザーが選んだ切り替え位置ともっともよく合った手がかり
      - 盛り上がり: 直後 1 拍（または 1 小節）の音量が直前より大きい。大きいまま続く所
      - 強打: ドラムの立ち上がりが、前後 2 小節のドラムの立ち上がりの中央値よりどれだけ強いか
      - キメ: ドラム・ベース・その他が同時に強く立ち上がる
      - 歌い出し: 歌が無音から立ち上がる
    時刻は立ち上がりの強さのピーク（音が大きくなり始めて最初に大きく聞こえる所）。
    """
    import librosa
    import numpy as np

    sr, hop = 22050, 128  # 5.8ms
    print("音ハメの候補を探しています…", file=sys.stderr)
    st = {k: _load(stem_path(project, "htdemucs", k), sr) for k in STEMS}
    mix = _load(project.song, sr)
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
    return hits


def _attacks(project: Project, beats):
    """拍ごとに、実際に音が大きくなり始める瞬間（音の立ち上がり）の時刻を返す.

    拍の検出値は音のピークと立ち上がりの間に来る。映像の切り替えは立ち上がりに合わせると気持ちよく感じる
    ので、拍の前後 60ms にある立ち上がりへ寄せる（見つからなければ拍のまま）。立ち上がりは分離したドラム
    から探す（歌や伴奏に引っ張られず、キックやスネアの位置を拾える。全部の音からより多くの拍で見つかる）。
    """
    import librosa
    import numpy as np

    y = _load(stem_path(project, "htdemucs", "drums"), 22050)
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


def _spectrogram(song: Path):
    """音ハメを選ぶ拡大波形の上に出すスペクトログラム（メル尺度、10ms ごと）.

    低い音ほど行を細かく取るメル尺度で 96 行。音量は曲のいちばん大きい所から -80dB までを 0〜255 にし、
    低い行から順に 1 列ずつ並べたバイト列を base64 にして返す（画面が色を付けて描く）。
    """
    import base64

    import librosa
    import numpy as np

    sr, hop, n_mels = 22050, 220, 96
    y = _load(song, sr)
    m = librosa.feature.melspectrogram(y=y, sr=sr, n_fft=2048, hop_length=hop, n_mels=n_mels, fmin=30, fmax=sr / 2)
    db = librosa.power_to_db(m, ref=np.max, top_db=80.0)
    q = np.clip((db + 80.0) / 80.0 * 255, 0, 255).astype(np.uint8)
    return dict(bins=n_mels, hop=hop / sr, frames=int(q.shape[1]), fmin=30, fmax=sr / 2,
                data=base64.b64encode(q.T.tobytes()).decode())


def view_of(path: Path) -> dict:
    """画面の波形（全体と 5ms ごと）とスペクトログラム."""
    import soundfile as sf

    dur = sf.info(str(path)).duration
    return dict(peaks=_peaks(path), peaks_fine=_peaks(path, int(dur * 200)), spec=_spectrogram(path))


def _view(project: Project) -> dict:
    return view_of(project.song)


# --------------------------------------------------------------------------------------
# つなぎ目を探す特徴量（features.npz）
# --------------------------------------------------------------------------------------
def align_stem(x, ssr: int, sr: int, channels: int, n: int):
    """分離音 x（ch, サンプル）を曲のサンプルレート・チャンネル数・長さにそろえる."""
    import librosa
    import numpy as np

    if ssr != sr:
        x = librosa.resample(x, orig_sr=ssr, target_sr=sr)
    if x.shape[0] != channels:
        x = np.repeat(x.mean(0, keepdims=True), channels, 0)
    return np.pad(x, ((0, 0), (0, max(0, n - x.shape[1]))))[:, :n]


def features_of(y, sr: int, voc) -> dict:
    """曲 y と歌 voc（どちらも（ch, サンプル）の float64）から、つなぎ目を探す特徴量を計算する."""
    import librosa
    import numpy as np

    # 和音と音色の特徴（つなぐ 2 点の前後が似ているかを測る）
    mono = librosa.resample(y.mean(0), orig_sr=sr, target_sr=22050)
    C = librosa.feature.chroma_cqt(y=mono, sr=22050, hop_length=FEATURE_HOP)
    M = librosa.feature.mfcc(y=mono, sr=22050, hop_length=FEATURE_HOP, n_mfcc=20)
    Mz = (M - M.mean(1, keepdims=True)) / (M.std(1, keepdims=True) + 1e-9)
    # 歌の音量の包絡（声の途切れ目・言葉の切れ目を探す）
    vr = librosa.feature.rms(y=librosa.resample(voc.mean(0), orig_sr=sr, target_sr=22050),
                             frame_length=1024, hop_length=128)[0]
    vref = np.percentile(vr, 95) + 1e-9
    # 曲の中で普通に出てくる、隣り合うサンプルの差の大きさ（打撃音の立ち上がりなど）
    jump_p9999 = float(np.percentile(np.abs(np.diff(y.mean(0))), 99.99))
    return dict(C=C, Mz=Mz, vr=vr, vref=vref, jump_p9999=jump_p9999)


def compute_features(project: Project) -> None:
    """プロジェクトの曲と roformer の歌から特徴量を計算し、analysis/features.npz に float64 のまま書く."""
    import numpy as np
    import soundfile as sf

    y, sr = sf.read(str(project.song), always_2d=True)
    y = y.T.astype(np.float64)
    x, ssr = sf.read(str(stem_path(project, "roformer", "vocals")), always_2d=True)
    voc = align_stem(x.T, ssr, sr, y.shape[0], y.shape[1])
    f = {k: np.asarray(v, dtype=np.float64) for k, v in features_of(y, sr, voc).items()}
    out = project.analysis_dir / "features.npz"
    tmp = _tmp_beside(out, ".tmp")
    try:
        with open(tmp, "wb") as fh:
            np.savez(fh, **f)
        os.replace(tmp, out)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


# --------------------------------------------------------------------------------------
# 凍結した解析の作成と読み込み
# --------------------------------------------------------------------------------------
def _artifacts(project: Project) -> list[Path]:
    """analysis.json が前提にする成果物."""
    a = project.analysis_dir
    return ([stem_path(project, "htdemucs", n) for n in STEMS] + [stem_path(project, "roformer", "vocals")]
            + [a / "features.npz", a / "view.json"])


def write_analysis_json(project: Project, data: dict) -> None:
    """data に format と files（成果物の相対パスと大きさ）を付けて analysis/analysis.json に書く."""
    d = {k: v for k, v in data.items() if k not in ("picks", "format", "files")}
    files = [dict(path=f.relative_to(project.root).as_posix(), size=f.stat().st_size) for f in _artifacts(project)]
    write_json_atomic(project.analysis_dir / "analysis.json", dict(format=ANALYSIS_FORMAT, **d, files=files))


def fingerprint(project: Project) -> str:
    """つなぎ目の決定（joins.json）が前提にする解析の指紋: analysis.json の中身（files を除く）と features.npz.

    files は後から分離音を足すと変わるので入れない。解析を作り直せば拍や特徴量が変わり、指紋も変わる。
    """
    import hashlib

    d = json.loads((project.analysis_dir / "analysis.json").read_text(encoding="utf-8"))
    d.pop("files", None)
    h = hashlib.sha1(json.dumps(d, sort_keys=True, ensure_ascii=False).encode())
    with open(project.analysis_dir / "features.npz", "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _discard_partial(project: Project) -> None:
    """analysis.json が無いときに、途中で止まった成果物と、前の解析で選んだつなぎ目を消す（そろった分離音だけ残す）."""
    import shutil

    a = project.analysis_dir
    shutil.rmtree(_work(project), ignore_errors=True)
    if not a.exists():
        return
    (a / "joins.json").unlink(missing_ok=True)
    for t in a.rglob("*.tmp"):
        t.unlink()
    for f in ("features.npz", "view.json"):
        (a / f).unlink(missing_ok=True)
    if project.stems_dir.exists():
        for d in project.stems_dir.iterdir():
            if d.name not in MODEL_STEMS or not _stems_complete(project, d.name):
                shutil.rmtree(d) if d.is_dir() else d.unlink()


def run_into(project: Project, on_stage: Callable[[str], None] | None = None) -> None:
    """解析してプロジェクトの analysis/ に置く。そろっている物は作り直さない.

    analysis.json があれば何もしない（成果物が欠けていれば ProjectError）。無ければ解析の鍵を取り、取れたら
    analysis.json の有無を確かめ直す（待つ間にほかが終えたら読むだけ）。続いて途中の物を消し、足りない分離音・
    特徴量・画面用のデータを作ってから、最後に analysis.json を書く。段階に入るたびに on_stage(STAGES のキー)。
    """
    import shutil

    def stage(key: str) -> None:
        if on_stage:
            on_stage(key)

    if (project.analysis_dir / "analysis.json").exists():
        load(project)
        return
    with analysis_lock(project.root):
        if (project.analysis_dir / "analysis.json").exists():
            load(project)
            return
        _discard_partial(project)
        try:
            for key, model in (("stems", "htdemucs"), ("vocals", "roformer")):
                stage(key)
                if not _stems_complete(project, model):
                    _separate(project, model)
            stage("features")
            if not (project.analysis_dir / "features.npz").exists():
                compute_features(project)
            stage("view")
            if not (project.analysis_dir / "view.json").exists():
                write_json_atomic(project.analysis_dir / "view.json", _view(project))
            write_analysis_json(project, _compute_analysis_json(project, on_stage))
        finally:
            shutil.rmtree(_work(project), ignore_errors=True)


def load(project: Project) -> dict:
    """凍結した解析を読む。無いか欠けている・壊れていれば ProjectError（作り直さない）."""
    f = project.analysis_dir / "analysis.json"
    if not f.exists():
        raise ProjectError("解析がまだありません")
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
    except (ValueError, UnicodeDecodeError) as e:
        raise ProjectError(f"解析（analysis/analysis.json）が壊れています（{e}）。{REBUILD}") from None
    if not isinstance(d, dict):
        raise ProjectError(f"解析（analysis/analysis.json）が壊れています。{REBUILD}")
    if d.get("format") != ANALYSIS_FORMAT:
        raise ProjectError(f"対応していない解析の形式です（format={d.get('format')}）")
    lack = [k for k in ANALYSIS_KEYS if k not in d]
    files = d.get("files", [])
    if lack or not isinstance(files, list) or not all(isinstance(e, dict) and "path" in e and "size" in e for e in files):
        raise ProjectError(f"解析（analysis/analysis.json）が壊れています（足りない項目: {', '.join(lack) or 'files'}）。"
                           f"{REBUILD}")
    for e in files:
        p = project.root / e["path"]
        if not p.is_file() or p.stat().st_size != e["size"]:
            raise missing_part(e["path"])
    d.pop("picks", None)
    return d


def load_view(project: Project) -> dict:
    f = project.analysis_dir / "view.json"
    if not f.exists():
        raise missing_part("analysis/view.json")
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise ProjectError(f"解析の一部（analysis/view.json）が壊れています。{REBUILD}") from None
