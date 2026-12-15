"""テスト用のプロジェクト: 合成音の曲に、解析と分離音を直接置いたもの（重い解析は回さない）."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import soundfile as sf

from beatcut import analysis
from beatcut.project import Project, write_json_atomic

SR = 44100


def _parts(seconds: float, bpm: float):
    n = int(seconds * SR)
    t = np.arange(n) / SR
    beat = 60.0 / bpm
    drums = np.zeros(n)
    k = int(0.03 * SR)
    for b in np.arange(0, seconds, beat):
        i = int(b * SR)
        m = min(k, n - i)
        drums[i:i + m] += 0.5 * np.exp(-np.arange(m) / (0.005 * SR)) * np.sin(2 * np.pi * 60 * np.arange(m) / SR)
    bass = 0.15 * np.sin(2 * np.pi * 55 * t)
    other = 0.1 * np.sin(2 * np.pi * 440 * t) * (1 + np.sin(2 * np.pi * t / (4 * beat))) / 2
    vocals = 0.001 * np.random.default_rng(0).standard_normal(n)
    return dict(vocals=vocals, drums=drums, bass=bass, other=other)


def make_project(tmp: Path, seconds=20.0, bpm=120.0) -> Project:
    tmp = Path(tmp)
    tmp.mkdir(parents=True, exist_ok=True)
    parts = _parts(seconds, bpm)
    mix = sum(parts.values())
    stereo = lambda x: np.stack([x, x], 1)  # noqa: E731
    song = tmp / "曲.flac"
    sf.write(str(song), stereo(mix), SR, subtype="PCM_16")
    p = Project.create(song)
    for name, x in parts.items():
        out = analysis.stem_path(p, "htdemucs", name)
        out.parent.mkdir(parents=True, exist_ok=True)
        sf.write(str(out), stereo(x), SR, subtype="PCM_16")
    out = analysis.stem_path(p, "roformer", "vocals")
    out.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(out), stereo(parts["vocals"]), SR, subtype="PCM_16")
    analysis.compute_features(p)

    write_json_atomic(p.analysis_dir / "view.json", dict(
        peaks=[0.5] * 100, peaks_fine=[0.5] * int(seconds * 200),
        spec=dict(bins=96, hop=0.01, frames=0, fmin=30, fmax=11025, data="")))

    beat = 60.0 / bpm
    beats = [round(i * beat, 4) for i in range(int(seconds / beat))]
    downbeats = beats[::4]
    if downbeats[-1] < seconds - 0.5:
        downbeats = downbeats + [seconds]
    bars = [dict(bar=i, start=downbeats[i], end=downbeats[i + 1], vox=0.0) for i in range(len(downbeats) - 1)]
    half = len(bars) // 2
    d = dict(
        bpm=bpm, beats=beats, beat_positions=[i % 4 + 1 for i in range(len(beats))], attacks=list(beats),
        downbeats=downbeats, bars=bars,
        sections=[dict(index=0, label="verse", start=0.0, end=downbeats[half], bar0=0, bar1=half, pickup=0),
                  dict(index=1, label="chorus", start=downbeats[half], end=seconds, bar0=half, bar1=len(bars),
                       pickup=0)],
        phrases=[dict(bar0=0, bar1=half, group="a"), dict(bar0=half, bar1=len(bars), group="b")],
        hits=[dict(t=beats[i], kind="強打", score=0.5, kinds={}, gap=0.0, jump=0.0, acc=1.0) for i in (4, 12, 20)],
        duration=seconds)
    analysis.write_analysis_json(p, d)
    return p
