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


def test_save_cut_records_label_and_pairs(tmp_path):
    p = fixture.make_project(tmp_path)
    c = Cutter(p)
    out, joins, keep = c.render(["8-12"])
    wav = tmp_path / "cut.wav"
    c.write(out, wav)
    pairs = [{"key": "8-12", "from": 8, "to": 12}]
    dst, _ = save_cut(p, wav, _settings(["8-12"]), keep, c.head_cut, joins, label="映像用", pairs=pairs)
    info = p.snapshot()["cuts"][dst.stem]
    assert info["label"] == "映像用" and info["pairs"] == pairs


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


def test_join_records_of_an_older_method_are_not_reused(tmp_path, monkeypatch):
    p = fixture.make_project(tmp_path)
    Cutter(p).render(["8-12"])
    f = p.analysis_dir / "joins.json"
    rec = json.loads(f.read_text())
    for v in rec.values():
        v.pop("method")  # 選び方の版を記録する前の記録
    f.write_text(json.dumps(rec))
    c = Cutter(p)
    seen = []
    search = c._search
    monkeypatch.setattr(c, "_search", lambda *a, **k: seen.append(1) or search(*a, **k))
    c.render(["8-12"])
    assert seen == [1]


def test_breath_missed_by_roformer_is_not_left_before_the_join(tmp_path):
    # 消す部分（8 小節目 = 16 秒から）の歌は 15.88 秒から食い込み、その前に息がある。息は曲と Demucs の歌にはあり、
    # BS-RoFormer の歌には無い
    p = fixture.make_project(tmp_path, seconds=40.0)
    sr = fixture.SR
    rd = lambda f: sf.read(str(f), always_2d=True)[0]  # noqa: E731
    y = rd(p.song)
    hv_path, rv_path = (p.root / f"analysis/stems/{m}/vocals.flac" for m in ("htdemucs", "roformer"))
    i0, i1 = int(15.80 * sr), int(15.85 * sr)
    breath, word = np.zeros(len(y)), np.zeros(len(y))
    breath[i0:i1] = 0.05 * np.sin(2 * np.pi * 1000 * np.arange(i1 - i0) / sr)
    w0, w1 = int(15.88 * sr), int(16.5 * sr)
    word[w0:w1] = 0.1 * np.sin(2 * np.pi * 300 * np.arange(w1 - w0) / sr)
    for f, x in ((p.song, y + (breath + word)[:, None]), (hv_path, rd(hv_path) + (breath + word)[:, None]),
                 (rv_path, rd(rv_path) + word[:, None])):
        sf.write(str(f), x, sr, subtype="PCM_24")
    from beatcut import analysis

    # 書き換えた分離音の大きさを解析の成果物一覧に合わせる
    analysis.write_analysis_json(p, json.loads((p.analysis_dir / "analysis.json").read_text()))
    c = Cutter(p)
    out, joins, _ = c.render(["8-12"])
    assert joins[0]["vocal_out"] < -0.2  # 歌は息より前で止める
    s = int(round(c.head_cut * sr))
    got = out[:, i0 - s:i1 - s]
    without = y.T[:, i0:i1]  # 息を足す前の曲
    assert np.sqrt(np.mean((got - without) ** 2)) < 0.1 * np.sqrt(np.mean(breath[i0:i1] ** 2))


def test_fixed_joins_are_recorded_per_range(tmp_path, monkeypatch):
    p = fixture.make_project(tmp_path, seconds=60.0)
    Cutter(p).render(["8-12", "20-24"], search=False)
    rec = json.loads((p.analysis_dir / "joins.json").read_text())
    assert joins_key(["8-12"], False) in rec and joins_key(["20-24"], False) in rec
    c = Cutter(p)
    monkeypatch.setattr(c, "_search", lambda *a, **k: pytest.fail("searched again"))
    c.render(["8-12"], search=False)  # 別の組み合わせでも同じ範囲の記録を使う


def test_fixed_join_audio_does_not_depend_on_other_joins(tmp_path):
    p = fixture.make_project(tmp_path, seconds=60.0)
    a, ja, _ = Cutter(p).render(["8-12"], search=False)
    b, jb, _ = Cutter(p).render(["8-12", "20-24"], search=False)
    i, w = int(round(ja[0]["t_out"] * fixture.SR)), 4 * fixture.SR
    assert np.array_equal(a[:, i - w:i + w], b[:, i - w:i + w])


def test_suggest_returns_pair_within_one_bar(tmp_path):
    p = fixture.make_project(tmp_path, seconds=40.0)
    ia, ib = Cutter(p).suggest(["8-12"], "8-12")
    assert abs(ia - 8) <= 1 and abs(ib - 12) <= 1


def test_recorded_join_is_rechecked_against_the_kept_span(tmp_path):
    p = fixture.make_project(tmp_path, seconds=60.0)
    Cutter(p).render(["8-12"], search=False)
    # 頭を 7.5 小節まで削ると、記録済みの 8-12 の前の W 秒が残す部分からはみ出す
    with pytest.raises(ValueError, match="つなげません"):
        Cutter(p).render(["0-7.5", "8-12"], search=False)


def test_recorded_join_is_rechecked_against_the_tail(tmp_path):
    p = fixture.make_project(tmp_path, seconds=60.0)
    Cutter(p).render(["8-12"], search=False)
    with pytest.raises(ValueError, match="つなげません"):
        Cutter(p).render(["8-12", "12.5-40"], search=False)


def test_adjacent_fixed_joins_too_close_are_rejected(tmp_path):
    p = fixture.make_project(tmp_path, seconds=60.0)
    with pytest.raises(ValueError, match="つなげません"):
        Cutter(p).render(["8-12", "13-17"], search=False)
