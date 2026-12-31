import json
import shutil
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

import fixture
from beatcut import analysis
from beatcut.project import Project, ProjectError


def _no_recompute(monkeypatch):
    monkeypatch.setattr(analysis, "_separate", lambda *a, **k: pytest.fail("recomputed"))
    monkeypatch.setattr(analysis, "_allin1", lambda *a, **k: pytest.fail("recomputed"))


def test_load_reads_frozen_analysis_without_recompute(tmp_path, monkeypatch):
    p = fixture.make_project(tmp_path)
    _no_recompute(monkeypatch)
    d = analysis.load(p)
    assert d["bpm"] == 120.0 and len(d["beats"]) == 40
    assert d["format"] == analysis.ANALYSIS_FORMAT and "picks" not in d
    assert len(d["hits"]) == 3 and len(d["sections"]) == 2


def test_run_into_with_everything_present_does_nothing(tmp_path, monkeypatch):
    p = fixture.make_project(tmp_path)
    _no_recompute(monkeypatch)
    monkeypatch.setattr(analysis, "_compute_analysis_json", lambda *a, **k: pytest.fail("recomputed"))
    monkeypatch.setattr(analysis, "compute_features", lambda *a, **k: pytest.fail("recomputed"))
    before = (p.analysis_dir / "analysis.json").read_bytes()
    analysis.run_into(p)
    assert (p.analysis_dir / "analysis.json").read_bytes() == before


def test_moved_project_loads_same_analysis(tmp_path, monkeypatch):
    p = fixture.make_project(tmp_path / "a")
    before = analysis.load(p), analysis.load_view(p)
    dest = tmp_path / "b" / "曲.beatcut"
    dest.parent.mkdir()
    shutil.move(p.root, dest)
    _no_recompute(monkeypatch)
    q = Project.open(dest)
    assert (analysis.load(q), analysis.load_view(q)) == before
    files = json.loads((q.analysis_dir / "analysis.json").read_text())["files"]
    assert files and all(not f["path"].startswith("/") for f in files)
    assert str(tmp_path) not in (q.analysis_dir / "analysis.json").read_text()


def test_incomplete_analysis_is_not_used(tmp_path):
    p = fixture.make_project(tmp_path)
    (p.analysis_dir / "analysis.json").unlink()
    with pytest.raises(ProjectError, match="解析がまだありません"):
        analysis.load(p)


def test_missing_artifact_is_reported_not_rebuilt(tmp_path, monkeypatch):
    p = fixture.make_project(tmp_path)
    (p.analysis_dir / "features.npz").unlink()
    monkeypatch.setattr(analysis, "compute_features", lambda *a, **k: pytest.fail("rebuilt"))
    with pytest.raises(ProjectError, match="欠けています"):
        analysis.load(p)
    assert not (p.analysis_dir / "features.npz").exists()


def test_artifact_with_wrong_size_is_reported(tmp_path):
    p = fixture.make_project(tmp_path)
    with open(analysis.stem_path(p, "htdemucs", "drums"), "ab") as f:
        f.write(b"x")
    with pytest.raises(ProjectError, match="欠けています: analysis/stems/htdemucs/drums.flac"):
        analysis.load(p)


def _minimal(p, on_stage=None):
    return dict(bpm=120.0, beats=[0.0, 0.5], beat_positions=[1, 2], attacks=[0.0, 0.5], downbeats=[0.0, 2.0],
                bars=[dict(bar=0, start=0.0, end=2.0, vox=0.0)], sections=[], phrases=[], hits=[], duration=20.0)


def test_run_into_only_builds_missing(tmp_path, monkeypatch):
    p = fixture.make_project(tmp_path)
    (p.analysis_dir / "analysis.json").unlink()
    calls = []
    monkeypatch.setattr(analysis, "_separate", lambda *a, **k: calls.append("sep"))
    monkeypatch.setattr(analysis, "_compute_analysis_json", _minimal)
    analysis.run_into(p)
    assert calls == [] and (p.analysis_dir / "analysis.json").exists()  # 分離音があるので分離しない
    d = analysis.load(p)
    assert d["format"] == analysis.ANALYSIS_FORMAT and d["beats"] == [0.0, 0.5]
    assert not (p.analysis_dir / "work").exists()
    assert not list(p.analysis_dir.rglob("*.tmp"))


def test_run_into_discards_partial_stems_without_analysis_json(tmp_path, monkeypatch):
    p = fixture.make_project(tmp_path)
    (p.analysis_dir / "analysis.json").unlink()
    analysis.stem_path(p, "htdemucs", "bass").unlink()  # 途中で止まった分離
    (p.analysis_dir / "work").mkdir()
    (p.analysis_dir / "work" / "track.wav").write_bytes(b"half")
    seen = []

    def sep(project, model):
        seen.append((model, sorted(x.name for x in (project.stems_dir / model).glob("*.flac"))
                     if (project.stems_dir / model).exists() else []))
        for n in analysis.MODEL_STEMS[model]:
            out = analysis.stem_path(project, model, n)
            out.parent.mkdir(parents=True, exist_ok=True)
            sf.write(str(out), np.zeros((100, 2)), 44100, subtype="PCM_16")

    monkeypatch.setattr(analysis, "_separate", sep)
    monkeypatch.setattr(analysis, "_compute_analysis_json", _minimal)
    analysis.run_into(p)
    assert seen == [("htdemucs", [])]  # 残っていた 3 つと混ぜずに作り直す。roformer はそろっているので使う
    analysis.load(p)


def test_stem_path_layout(tmp_path):
    p = fixture.make_project(tmp_path)
    assert analysis.stem_path(p, "roformer", "vocals") == p.root / "analysis" / "stems" / "roformer" / "vocals.flac"
    d = json.loads((p.analysis_dir / "analysis.json").read_text())
    paths = {f["path"] for f in d["files"]}
    assert {"analysis/features.npz", "analysis/view.json", "analysis/stems/roformer/vocals.flac",
            "analysis/stems/htdemucs/drums.flac"} <= paths


def test_compute_features_shapes_and_dtype(tmp_path):
    p = fixture.make_project(tmp_path)
    f = np.load(p.analysis_dir / "features.npz")
    assert set(f.files) == {"C", "Mz", "vr", "vref", "jump_p9999"}
    assert f["C"].dtype == np.float64 and f["C"].shape[0] == 12 and f["Mz"].shape[0] == 20
    assert float(f["vref"]) > 0 and float(f["jump_p9999"]) > 0


def test_ensure_stems_only_separates_missing_model(tmp_path, monkeypatch):
    p = fixture.make_project(tmp_path)
    calls = []
    monkeypatch.setattr(analysis, "_separate", _fake_separate(calls))
    analysis.ensure_stems(p, "htdemucs")
    analysis.ensure_stems(p, "htdemucs_6s")
    assert calls == ["htdemucs_6s"]


def _fake_allin1(monkeypatch, seen):
    """allin1 の代わりに、渡された分離音の中身を記録する."""
    import hashlib
    import sys
    import types

    def analyze(wav, demix_dir, **k):
        d = {}
        for f in sorted((Path(demix_dir) / "htdemucs" / "track").glob("*.wav")):
            d[f.name] = hashlib.sha1(f.read_bytes()).hexdigest()
        seen.append(d)
        return types.SimpleNamespace(bpm=120, beats=[0.0], downbeats=[0.0], beat_positions=[1], segments=[])

    monkeypatch.setitem(sys.modules, "allin1", types.SimpleNamespace(analyze=analyze))
    monkeypatch.setattr(analysis, "_install_natten_shim", lambda: None)

    def work_wav(project):
        w = project.analysis_dir / "work" / "track.wav"
        w.parent.mkdir(parents=True, exist_ok=True)
        w.write_bytes(b"wav")
        return w

    monkeypatch.setattr(analysis, "_work_wav", work_wav)
    monkeypatch.setattr(analysis, "_compute_analysis_json", lambda p, on_stage=None: (analysis._allin1(p), _minimal(p))[1])


def test_allin1_reads_same_inputs_fresh_and_resumed(tmp_path, monkeypatch):
    p = fixture.make_project(tmp_path)
    sr = 48000  # 曲のサンプルレートが 44.1kHz でなく、分離音を再サンプルして置く場合
    rng = np.random.default_rng(1)
    stems = {n: 0.1 * rng.standard_normal((sr, 2)) for n in analysis.STEMS}

    def sep(project, model):
        track = project.analysis_dir / "work" / "demix" / model / "track"
        track.mkdir(parents=True, exist_ok=True)
        for n in analysis.MODEL_STEMS[model]:
            x = stems.get(n, np.zeros((sr, 2)))
            sf.write(str(track / f"{n}.wav"), x[: 44100], 44100, subtype="FLOAT")  # Demucs 自身の出力
            out = analysis.stem_path(project, model, n)
            out.parent.mkdir(parents=True, exist_ok=True)
            sf.write(str(out), x, sr, format="FLAC", subtype="PCM_24")

    seen = []
    _fake_allin1(monkeypatch, seen)
    monkeypatch.setattr(analysis, "_separate", sep)
    (p.analysis_dir / "analysis.json").unlink()
    shutil.rmtree(p.stems_dir / "htdemucs")
    analysis.run_into(p)  # 分離から
    (p.analysis_dir / "analysis.json").unlink()
    analysis.run_into(p)  # 凍結した分離音から続ける
    assert len(seen) == 2 and len(seen[0]) == 4 and seen[0] == seen[1]


@pytest.mark.parametrize("body", ["{not json", json.dumps([1, 2]), "missing-key"])
def test_corrupt_analysis_json_is_project_error_with_rebuild_hint(tmp_path, body):
    p = fixture.make_project(tmp_path)
    f = p.analysis_dir / "analysis.json"
    if body == "missing-key":
        d = json.loads(f.read_text(encoding="utf-8"))
        del d["beats"]
        body = json.dumps(d)
    f.write_text(body, encoding="utf-8")
    with pytest.raises(ProjectError, match="壊れています") as e:
        analysis.load(p)
    assert "analysis/analysis.json を消してから beatcut analyze" in str(e.value)


def test_missing_artifact_message_tells_how_to_rebuild(tmp_path):
    p = fixture.make_project(tmp_path)
    (p.analysis_dir / "view.json").unlink()
    with pytest.raises(ProjectError, match="beatcut analyze で作り直して"):
        analysis.load(p)


def test_rebuild_discards_join_decisions(tmp_path, monkeypatch):
    p = fixture.make_project(tmp_path)
    (p.analysis_dir / "joins.json").write_text("{}")
    (p.analysis_dir / "analysis.json").unlink()
    monkeypatch.setattr(analysis, "_separate", lambda *a, **k: pytest.fail("separated"))
    monkeypatch.setattr(analysis, "_compute_analysis_json", _minimal)
    analysis.run_into(p)
    assert not (p.analysis_dir / "joins.json").exists()


def _fake_separate(calls):
    def sep(project, model):
        calls.append(model)
        for n in analysis.MODEL_STEMS[model]:
            out = analysis.stem_path(project, model, n)
            out.parent.mkdir(parents=True, exist_ok=True)
            sf.write(str(out), np.zeros((100, 2)), 44100, subtype="PCM_16")
    return sep


def test_ensure_stems_records_new_stems_in_manifest(tmp_path, monkeypatch):
    p = fixture.make_project(tmp_path)
    calls = []
    monkeypatch.setattr(analysis, "_separate", _fake_separate(calls))
    analysis.ensure_stems(p, "htdemucs_6s")
    assert calls == ["htdemucs_6s"]
    paths = {f["path"] for f in json.loads((p.analysis_dir / "analysis.json").read_text())["files"]}
    assert "analysis/stems/htdemucs_6s/piano.flac" in paths and "analysis/stems/htdemucs_6s/guitar.flac" in paths
    analysis.load(p)
    analysis.ensure_stems(p, "htdemucs_6s")  # そろっていれば作り直さない
    assert calls == ["htdemucs_6s"]


def test_lost_recorded_stem_is_reported_not_regenerated(tmp_path, monkeypatch):
    p = fixture.make_project(tmp_path)
    calls = []
    monkeypatch.setattr(analysis, "_separate", _fake_separate(calls))
    analysis.ensure_stems(p, "htdemucs_6s")
    analysis.stem_path(p, "htdemucs_6s", "piano").unlink()
    with pytest.raises(ProjectError, match="欠けています: analysis/stems/htdemucs_6s/piano.flac"):
        analysis.load(p)
    with pytest.raises(ProjectError, match="欠けています: analysis/stems/htdemucs_6s/piano.flac"):
        analysis.ensure_stems(p, "htdemucs_6s")
    assert calls == ["htdemucs_6s"] and analysis.stem_path(p, "htdemucs_6s", "guitar").exists()


def test_ensure_stems_adopts_complete_unrecorded_stems(tmp_path, monkeypatch):
    p = fixture.make_project(tmp_path)
    _fake_separate([])(p, "htdemucs_6s")  # 記録の前に分離してあった分
    before = analysis.stem_path(p, "htdemucs_6s", "piano").read_bytes()
    monkeypatch.setattr(analysis, "_separate", lambda *a, **k: pytest.fail("separated again"))
    analysis.ensure_stems(p, "htdemucs_6s")
    assert analysis.stem_path(p, "htdemucs_6s", "piano").read_bytes() == before
    paths = {f["path"] for f in json.loads((p.analysis_dir / "analysis.json").read_text())["files"]}
    assert "analysis/stems/htdemucs_6s/piano.flac" in paths


def _unfreeze(p):
    (p.analysis_dir / "analysis.json").unlink()


def test_run_into_waits_and_skips_when_other_finished(tmp_path, monkeypatch):
    import threading
    import time

    from beatcut.project import analysis_lock

    p = fixture.make_project(tmp_path)
    saved = (p.analysis_dir / "analysis.json").read_bytes()
    _unfreeze(p)
    bass = analysis.stem_path(p, "htdemucs", "bass")
    bass_bytes = bass.read_bytes()
    bass.unlink()  # 待たずに始めれば分離が要る状態
    monkeypatch.setattr(analysis, "_separate", lambda *a, **k: pytest.fail("separated"))
    monkeypatch.setattr(analysis, "_compute_analysis_json", lambda *a, **k: pytest.fail("recomputed"))
    held = threading.Event()
    release = threading.Event()

    def other():
        with analysis_lock(p.root):
            held.set()
            release.wait(5)
            bass.write_bytes(bass_bytes)
            (p.analysis_dir / "analysis.json").write_bytes(saved)

    t = threading.Thread(target=other)
    t.start()
    held.wait(5)
    done = []
    r = threading.Thread(target=lambda: (analysis.run_into(p), done.append(1)))
    r.start()
    time.sleep(0.3)
    assert not done  # 鍵を待っている
    release.set()
    t.join(5)
    r.join(5)
    assert done


def test_run_into_reports_stages_in_order(tmp_path, monkeypatch):
    p = fixture.make_project(tmp_path)
    _unfreeze(p)

    def fake(project, on_stage=None):
        on_stage("structure")
        on_stage("hits")
        return _minimal(project)

    monkeypatch.setattr(analysis, "_compute_analysis_json", fake)
    seen = []
    analysis.run_into(p, on_stage=seen.append)
    assert seen == list(analysis.STAGES)


def test_stems_ready_never_separates(tmp_path, monkeypatch):
    p = fixture.make_project(tmp_path)
    monkeypatch.setattr(analysis, "_separate", lambda *a, **k: pytest.fail("separated"))
    assert analysis.stems_ready(p, "htdemucs")
    assert not analysis.stems_ready(p, "htdemucs_6s")
    _fake_separate([])(p, "htdemucs_6s")
    assert analysis.stems_ready(p, "htdemucs_6s")  # そろっていれば記録の前でも使える
    analysis.ensure_stems(p, "htdemucs_6s")
    analysis.stem_path(p, "htdemucs_6s", "piano").unlink()
    with pytest.raises(ProjectError, match="欠けています"):
        analysis.stems_ready(p, "htdemucs_6s")


def test_stems_ready_partial_listing_is_project_error(tmp_path):
    p = fixture.make_project(tmp_path)
    _fake_separate([])(p, "htdemucs_6s")  # ファイルは全部ある
    a = p.analysis_dir / "analysis.json"
    d = json.loads(a.read_text())
    piano = analysis.stem_path(p, "htdemucs_6s", "piano")
    d["files"].append(dict(path=piano.relative_to(p.root).as_posix(), size=piano.stat().st_size))
    a.write_text(json.dumps(d))
    with pytest.raises(ProjectError, match="欠けています"):
        analysis.stems_ready(p, "htdemucs_6s")


def test_bar_heads_closes_at_song_end():
    assert analysis.bar_heads([0, 2, 4, 6, 8], 9.2, 0.5) == [0, 2, 4, 6, 8, 9.2]
    assert analysis.bar_heads([0, 2, 4, 6, 8], 8.3, 0.5) == [0, 2, 4, 6, 8]  # 0.5 秒に満たない端は小節にしない


def test_bar_heads_fills_bars_after_beats_stop():
    # 拍が 8 秒で途切れ、曲は 19 秒まで続く: 直前の小節の長さで補い、最後の小節は 1.5 小節までの長さで終わりへ伸ばす
    assert analysis.bar_heads([0, 2, 4, 6, 8], 19.0, 0.5) == [0, 2, 4, 6, 8, 10, 12, 14, 16, 19.0]


def test_section_starting_just_after_bar_head_belongs_to_that_bar(monkeypatch):
    # 120 BPM（1 拍 0.5 秒）、2 秒ごとの小節。4.3 秒は小節の頭から 0.6 拍あと（歌い出しが遅れただけ）なのでその小節、
    # 7.2 秒は次の頭（8 秒）の 1.6 拍前からの食い込みなので次の小節
    monkeypatch.setattr(analysis, "phrase_groups", lambda p, db, sb: ([], [0.0] * (len(db) - 1)))
    a1 = dict(bpm=120.0, downbeats=[0, 2, 4, 6, 8],
              segments=[dict(start=0.0, end=4.3, label="intro"), dict(start=4.3, end=7.2, label="verse"),
                        dict(start=7.2, end=10.0, label="chorus")])
    secs = analysis._structure(None, a1, 10.0)["sections"]
    assert [(s["bar0"], s["bar1"], s["pickup"]) for s in secs] == [(0, 2, 0), (2, 4, 0), (4, 5, 0.8)]
