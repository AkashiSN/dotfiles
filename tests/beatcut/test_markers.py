import shutil

import numpy as np
import pytest
import soundfile as sf

import fixture
from beatcut.cutter import cut_data, save_cut
from beatcut.markers import (MarkerState, apply_resolve, base_markers, export, load_state, merged, resolve_tag,
                             save_state, state_hash, state_path, to_frames)
from beatcut.project import Project, file_sha1

D = {"beats": [0, .5, 1, 1.5, 2, 2.5, 3, 3.5], "beat_positions": [1, 2, 3, 4] * 2,
     "attacks": [0, .51, 1, 1.5, 2.02, 2.5, 3, 3.5]}


def test_base_markers_bar_uses_attack():
    assert [m["t"] for m in base_markers(D, "bar", "attack")] == [0, 2.02]


def test_base_markers_beat_align_and_intervals():
    assert [m["t"] for m in base_markers(D, "beat", "beat")] == D["beats"]
    assert [m["t"] for m in base_markers(D, "2bar", "beat")] == [0]
    assert base_markers(D, "none", "attack") == []


def test_none_interval_is_picks_only():
    assert [m["t"] for m in merged(D, MarkerState(interval="none", picks=[1.2]))] == [1.2]


def test_excluded_by_beat_key_survives_align_change():
    st = MarkerState(excluded=[2.0])
    assert [m["t"] for m in merged(D, st)] == [0]
    st.align = "beat"
    assert [m["t"] for m in merged(D, st)] == [0]


def test_pick_within_one_frame_merges():
    m = merged(D, MarkerState(picks=[2.03]))
    assert [(x["t"], x["kind"]) for x in m] == [(0, "beat"), (2.03, "both")]


def test_pick_far_from_beat_marker_stays_separate_and_sorted():
    m = merged(D, MarkerState(picks=[1.2]))
    assert [(x["t"], x["kind"]) for x in m] == [(0, "beat"), (1.2, "pick"), (2.02, "beat")]


def test_to_frames_floors_leads_and_drops_negative():
    assert to_frames([0, 1.0, 1.0, 2.0], 1.0, 24.0) == [23, 47]


def test_state_hash_changes_with_markers():
    a = state_hash(D, MarkerState())
    assert a == state_hash(D, MarkerState(applied="x"))
    assert a != state_hash(D, MarkerState(picks=[1.2]))
    assert a != state_hash(D, MarkerState(lead=2.0))
    assert a != state_hash(D, MarkerState(excluded=[2.0]))


def test_state_roundtrip_and_original_default(tmp_path):
    p = fixture.make_project(tmp_path)
    st = load_state(p, "")
    assert st == MarkerState()
    st.picks = [1.0]
    st.applied = "h"
    save_state(p, "", st)
    assert state_path(p, "").name == "_original.json"
    assert load_state(p, "") == st


def _cut(p, tmp_path):
    """8-12 秒を削った 16 秒の版（残した区間は 0-8 と 12-20）."""
    wav = tmp_path / "cut.wav"
    sf.write(str(wav), np.zeros((16 * 44100, 2)), 44100)
    dst, _ = save_cut(p, wav, dict(remove=["8-12"], mute=[], search=True, trim=True, xfade_ms=20.0),
                      [(0.0, 8.0), (12.0, 20.0)], 0.0, [])
    return dst.stem


def test_cut_tab_copies_original_once(tmp_path):
    p = fixture.make_project(tmp_path)
    key = _cut(p, tmp_path)
    save_state(p, "", MarkerState(interval="beat", lead=2.0, picks=[3.01, 9.0, 13.0], excluded=[1.0, 10.0]))
    st = load_state(p, key)
    cd = cut_data(p, key)
    assert st.interval == "beat" and st.lead == 2.0 and st.applied is None
    assert st.picks == [3.01, 9.0]  # 8-12 を削った分だけ前へ
    assert len(st.excluded) == 1 and st.excluded[0] in cd["beats"]  # 10.0 は削った所なので捨てる
    # 元を変えても、保存した切った版の状態は変わらない
    save_state(p, "", MarkerState(interval="none"))
    assert load_state(p, key) == st
    assert state_path(p, key).exists()


def test_export_replaces_previous_files(tmp_path):
    p = fixture.make_project(tmp_path)
    st = MarkerState(picks=[1.2])
    export(p, "", D, st, 24.0, "01:00:00:00", 0.0)
    st.picks = [1.2, 3.1]
    edl, csv = export(p, "", D, st, 24.0, "01:00:00:00", 0.0)
    files = sorted(f.name for f in p.markers_dir.iterdir() if f.suffix in (".edl", ".csv"))
    assert files == sorted([edl.name, csv.name]) and len(files) == 2
    assert "切り替え点_3本_前倒し1f_24fps" in edl.name
    assert edl.read_text(encoding="utf-8").startswith("TITLE:")


def test_export_empty_set(tmp_path):
    p = fixture.make_project(tmp_path)
    export(p, "", D, MarkerState(picks=[1.2]), 24.0, "01:00:00:00", 0.0)
    edl, csv = export(p, "", D, MarkerState(interval="none"), 24.0, "01:00:00:00", 0.0)
    assert "0本" in edl.name and len(list(p.markers_dir.glob("*.edl"))) == 1
    assert csv.read_text(encoding="utf-8").count("\n") == 1


def _clips(tmp_path, p):
    same = tmp_path / "外" / "曲.flac"
    same.parent.mkdir()
    shutil.copyfile(p.song, same)
    other = tmp_path / "別" / "曲.flac"
    other.parent.mkdir()
    other.write_bytes(b"different")
    return same, other


def test_resolve_matches_by_content_not_path(tmp_path):
    p = fixture.make_project(tmp_path)
    same, other = _clips(tmp_path, p)
    fake = fixture.FakeResolve(clips=[same, other])
    st = MarkerState(picks=[1.2])
    r = apply_resolve(p, "", p.song, D, st, resolve=fake)
    assert fake.clip(same).markers and not fake.clip(other).markers
    assert all(m["customData"] == resolve_tag(file_sha1(p.song)) for m in fake.clip(same).markers.values())
    colors = {f: m["color"] for f, m in fake.clip(same).markers.items()}
    assert colors == {to_frames([1.2], 1.0, 24.0)[0]: "Sand", to_frames([2.02], 1.0, 24.0)[0]: "Mint"}
    assert r["failed"] == 0 and r["clips"] == 1 and r["markers"] == 2
    assert load_state(p, "").applied == state_hash(D, st)


def test_resolve_empty_set_clears_and_applies(tmp_path):
    p = fixture.make_project(tmp_path)
    fake = fixture.FakeResolve(clips=[p.song])
    apply_resolve(p, "", p.song, D, MarkerState(picks=[1.2]), resolve=fake)
    tag = resolve_tag(file_sha1(p.song))
    fake.markers[5] = dict(customData=tag)
    fake.markers[6] = dict(customData="other")
    fake.clip(p.song).markers[900] = dict(customData="other")
    st = MarkerState(interval="none")
    r = apply_resolve(p, "", p.song, D, st, resolve=fake)
    assert r["failed"] == 0 and r["markers"] == 0
    assert list(fake.markers) == [6] and list(fake.clip(p.song).markers) == [900]
    assert load_state(p, "").applied == state_hash(D, st)


def test_resolve_partial_failure_keeps_unapplied(tmp_path):
    p = fixture.make_project(tmp_path)
    fake = fixture.FakeResolve(clips=[p.song], fail_add_at={3})
    st = MarkerState(interval="none", picks=[4 / 24, 1.2])
    r = apply_resolve(p, "", p.song, D, st, resolve=fake)
    assert r["failed"] == 1 and load_state(p, "").applied is None


def test_resolve_same_frame_markers_become_one(tmp_path):
    p = fixture.make_project(tmp_path)
    fake = fixture.FakeResolve(clips=[p.song])
    st = MarkerState(interval="none", picks=[0.043 + 1 / 24, 0.080 + 1 / 24])
    assert len(to_frames([m["t"] for m in merged(D, st)], 1.0, 24.0)) == 1
    r = apply_resolve(p, "", p.song, D, st, resolve=fake)
    assert r["failed"] == 0 and r["markers"] == 1 and len(fake.clip(p.song).markers) == 1
    assert load_state(p, "").applied == state_hash(D, st)


def test_resolve_keeps_saved_state_and_sets_only_applied(tmp_path):
    p = fixture.make_project(tmp_path)
    save_state(p, "", MarkerState(interval="2bar", picks=[1.2], excluded=[2.0]))
    other = MarkerState(interval="none", picks=[3.0])
    apply_resolve(p, "", p.song, D, other, resolve=fixture.FakeResolve(clips=[p.song]))
    got = load_state(p, "")
    assert (got.interval, got.picks, got.excluded) == ("2bar", [1.2], [2.0])
    assert got.applied == state_hash(D, other)


def test_resolve_failure_or_exception_clears_applied(tmp_path):
    p = fixture.make_project(tmp_path)
    save_state(p, "", MarkerState(interval="none", picks=[4 / 24], applied="H1"))
    st = MarkerState(interval="none", picks=[4 / 24])
    apply_resolve(p, "", p.song, D, st, resolve=fixture.FakeResolve(clips=[p.song], fail_add_at={3}))
    assert load_state(p, "").applied is None
    save_state(p, "", MarkerState(interval="none", picks=[4 / 24], applied="H1"))
    fake = fixture.FakeResolve(clips=[p.song])

    def boom(*a, **k):
        raise RuntimeError("resolve died")

    fake.clip(p.song).AddMarker = boom
    with pytest.raises(RuntimeError):
        apply_resolve(p, "", p.song, D, st, resolve=fake)
    assert load_state(p, "").applied is None


def test_resolve_hashes_only_files_of_the_same_size(tmp_path, monkeypatch):
    from pathlib import Path

    from beatcut import markers

    p = fixture.make_project(tmp_path)
    same, other = _clips(tmp_path, p)  # other は大きさが違う（動画の .mov のような物）
    twin = tmp_path / "同じ大きさ" / "曲.flac"
    twin.parent.mkdir()
    twin.write_bytes(b"\0" * p.song.stat().st_size)
    gone = tmp_path / "消した" / "曲.flac"
    calls = []
    real = markers.file_sha1
    monkeypatch.setattr(markers, "file_sha1", lambda f: calls.append(Path(f).resolve()) or real(f))
    fake = fixture.FakeResolve(clips=[same, other, twin, gone, p.song, same])
    r = apply_resolve(p, "", p.song, D, MarkerState(picks=[1.2]), resolve=fake)
    assert r["clips"] == 3  # same ×2 と p.song
    assert sorted(calls) == sorted(x.resolve() for x in (p.song, same, twin))
    assert not fake.clip(other).markers and not fake.clip(twin).markers


def _slow_writes():
    """状態の読み直しと書き込みの間を広げ、ほかのプロセスの更新が割り込めるようにする."""
    import time

    from beatcut import markers

    write = markers.write_json_atomic

    def slow(path, obj):
        time.sleep(0.003)
        write(path, obj)

    markers.write_json_atomic = slow


def _autosave_picks(root, n):
    """画面の自動保存（applied はディスクの値を残す）を n 回."""
    from beatcut.server import App

    _slow_writes()
    app = App(Project.open(root))
    for i in range(n):
        app.save_markers("", MarkerState(interval="none", picks=[float(i)]))


def _apply_resolve_many(root, n):
    """CLI の beats --resolve（applied を外してから打ち、最後に applied を付ける）を n 回."""
    from beatcut import analysis

    _slow_writes()
    p = Project.open(root)
    data = analysis.load(p)
    for _ in range(n):
        apply_resolve(p, "", p.song, data, MarkerState(interval="none", picks=[100.0]),
                      resolve=fixture.FakeResolve(clips=[p.song]))


def test_marker_saves_and_resolve_across_processes_keep_every_field(tmp_path):
    import multiprocessing

    from beatcut import analysis

    p = fixture.make_project(tmp_path)
    ctx = multiprocessing.get_context("spawn")
    procs = [ctx.Process(target=_autosave_picks, args=(p.root, 30)),
             ctx.Process(target=_apply_resolve_many, args=(p.root, 30))]
    for pr in procs:
        pr.start()
    for pr in procs:
        pr.join(120)
        assert pr.exitcode == 0
    got = load_state(p, "")
    assert got.picks == [29.0]  # 打つ側が古い状態で上書きしていない
    # 画面の保存がディスクの applied を古い値へ戻していない
    assert got.applied == state_hash(analysis.load(p), MarkerState(interval="none", picks=[100.0]))
