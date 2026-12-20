import json

import numpy as np
import pytest
import soundfile as sf

import fixture
from beatcut.cutter import Cutter, cut_data, joins_key, save_cut
from beatcut.project import Project, ProjectError, file_sha1


def _settings(remove, search=True):
    return dict(remove=remove, mute=[], search=search, trim=True, xfade_ms=20.0)


def _save(p, tmp_path, remove, name="cut.wav"):
    c = Cutter(p)
    out, joins, keep = c.render(remove)
    wav = tmp_path / name
    c.write(out, wav)
    return save_cut(p, wav, _settings(remove), keep, c.head_cut, joins)


def test_render_is_reproducible_from_project_files(tmp_path):
    p = fixture.make_project(tmp_path)
    a, _, _ = Cutter(p).render(["8-12"])
    b, _, _ = Cutter(p).render(["8-12"])
    assert np.array_equal(a, b)


def test_join_decisions_are_recorded_and_reused(tmp_path, monkeypatch):
    p = fixture.make_project(tmp_path)
    Cutter(p).render(["8-12"])
    rec = json.loads((p.analysis_dir / "joins.json").read_text())
    assert joins_key(["8-12"], True) in rec
    c = Cutter(p)
    monkeypatch.setattr(c, "_search", lambda *a, **k: pytest.fail("searched again"))
    c.render(["8-12"])


def test_recorded_join_reproduces_the_same_audio(tmp_path, monkeypatch):
    p = fixture.make_project(tmp_path, seconds=40.0)
    a, ja, _ = Cutter(p).render(["8-12"])
    rec = json.loads((p.analysis_dir / "joins.json").read_text())[joins_key(["8-12"], True)]
    assert [(c["ia"], c["ib"]) for c in rec["chosen"]] == [(j["bar_from"], j["bar_to"]) for j in ja]
    c = Cutter(p)
    monkeypatch.setattr(c, "_search", lambda *a, **k: pytest.fail("searched again"))
    b, jb, _ = c.render(["8-12"])
    assert np.array_equal(a, b) and ja == jb


def test_joins_key_normalizes_ranges():
    assert joins_key(["8-12", "12-16"], True) == joins_key(["8-16"], True)
    assert joins_key(["8-12"], True) != joins_key(["8-12"], False)


def test_cutter_rejects_stem_with_other_sample_rate(tmp_path):
    p = fixture.make_project(tmp_path)
    from beatcut import analysis

    f = analysis.stem_path(p, "roformer", "vocals")
    x, sr = sf.read(str(f), always_2d=True)
    sf.write(str(f), x[::2], sr // 2, subtype="PCM_16")
    with pytest.raises(ProjectError):
        Cutter(p)


def test_save_cut_records_metadata_and_dedupes(tmp_path):
    p = fixture.make_project(tmp_path, seconds=40.0)
    dst, written = _save(p, tmp_path, ["8-12"])
    assert written is True and dst.parent == p.cuts_dir and dst.stem.startswith("曲_削除8-12_")
    dst2, written2 = _save(p, tmp_path, ["8-12"], name="again.wav")
    assert written2 is False and dst2 == dst
    info = Project.open(p.root).state["cuts"][dst.stem]
    assert info["keep"] and isinstance(info["head_cut"], float)
    assert info["sha1"] == file_sha1(dst)
    assert info["remove"] == ["8-12"] and len(info["joins"]) == 1


def test_cut_data_maps_beats_and_reports_removed(tmp_path):
    p = fixture.make_project(tmp_path, seconds=40.0)
    dst, _ = _save(p, tmp_path, ["8-12"])
    d = cut_data(p, dst.stem)
    assert d["cut_from"]["orig"]["removed"][0][2:] == [8, 12]
    assert all(0 <= t <= d["duration"] for t in d["beats"])
    o = d["cut_from"]["orig"]
    assert o["duration"] == 40.0 and o["peaks"] == [0.5] * 100 and o["sections"]
    j = d["cut_from"]["cut_joins"][0]
    assert (j["bar_from"], j["bar_to"]) == (8, 12) and set(j) == {"t_out", "bar_from", "bar_to", "t_from", "t_to"}
    assert d["cut_from"]["joins"] and "picks" not in d and "picks_from_song" not in d["cut_from"]
    assert d["cut_from"]["song"] == "曲.flac" and d["cut_from"]["remove"] == ["8-12"]


def test_cut_data_survives_moving_the_project(tmp_path):
    p = fixture.make_project(tmp_path / "a", seconds=40.0)
    dst, _ = _save(p, tmp_path, ["8-12"])
    moved = tmp_path / "b" / p.root.name
    moved.parent.mkdir()
    p.root.rename(moved)
    q, key = Project.for_input(moved / "cuts" / dst.name)
    assert key == dst.stem
    assert cut_data(q, key)["cut_from"]["orig"]["removed"][0][2:] == [8, 12]


def test_join_decisions_are_not_reused_after_reanalysis(tmp_path, monkeypatch):
    from beatcut import analysis

    p = fixture.make_project(tmp_path)
    Cutter(p).render(["8-12"])
    d = analysis.load(p)
    d["beats"] = [t + 0.01 for t in d["beats"]]  # 作り直した解析（拍が前と変わった）
    analysis.write_analysis_json(p, d)
    c = Cutter(p)
    seen = []
    search = c._search
    monkeypatch.setattr(c, "_search", lambda *a, **k: seen.append(1) or search(*a, **k))
    c.render(["8-12"])
    assert seen == [1]  # 前の解析で選んだつなぎ目は使わず、探し直す
    c2 = Cutter(p)
    monkeypatch.setattr(c2, "_search", lambda *a, **k: pytest.fail("searched again"))
    c2.render(["8-12"])  # 探し直した結果は今の解析のものとして使い回す


def test_join_decisions_survive_adding_stems_to_the_manifest(tmp_path, monkeypatch):
    p =fixture.make_project(tmp_path)
    Cutter(p).render(["8-12"])
    f = p.analysis_dir / "analysis.json"
    d = json.loads(f.read_text())
    d["files"].append(dict(path="analysis/view.json", size=(p.analysis_dir / "view.json").stat().st_size))
    f.write_text(json.dumps(d))
    c = Cutter(p)
    monkeypatch.setattr(c, "_search", lambda *a, **k: pytest.fail("searched again"))
    c.render(["8-12"])
