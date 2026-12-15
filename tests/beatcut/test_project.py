import json
import shutil

import pytest

from beatcut.project import Project, ProjectError


def _song(tmp_path, data=b"x" * 10):
    song = tmp_path / "曲.flac"
    song.write_bytes(data)
    return song


def test_create_copies_song_and_inits_state(tmp_path):
    song = _song(tmp_path)
    p = Project.create(song)
    assert p.root == tmp_path / "曲.beatcut"
    assert (p.root / "曲.flac").read_bytes() == b"x" * 10 and song.exists()
    assert p.state["song"] == "曲.flac" and p.state["last_tab"] == ""
    assert p.state["edit"] == {"remove": [], "mute": [], "search": True, "trim": True, "xfade_ms": 20.0}
    assert p.state["previews"] == [] and p.state["cuts"] == {}


def test_for_input_reopens_same_content(tmp_path):
    song = _song(tmp_path)
    p, tab = Project.for_input(song)
    q, tab2 = Project.for_input(song)
    assert q.root == p.root and tab == tab2 == ""


def test_for_input_refuses_different_content(tmp_path):
    song = _song(tmp_path)
    p, _ = Project.for_input(song)
    before = json.loads((p.root / "project.json").read_text())["song_sha1"]
    song.write_bytes(b"y" * 10)
    with pytest.raises(ProjectError):
        Project.for_input(song)
    assert json.loads((p.root / "project.json").read_text())["song_sha1"] == before


def test_for_input_project_dir_returns_last_tab(tmp_path):
    p = Project.create(_song(tmp_path))
    p.update(lambda s: s.__setitem__("last_tab", "t"))
    q, tab = Project.for_input(p.root)
    assert q.root == p.root and tab == "t"


def test_for_input_cut_file_selects_tab(tmp_path):
    p = Project.create(_song(tmp_path))
    p.cuts_dir.mkdir()
    cut = p.cuts_dir / "x.wav"
    cut.write_bytes(b"w")
    q, tab = Project.for_input(cut)
    assert q.root == p.root and tab == "x"


def test_open_rejects_unknown_format(tmp_path):
    p = Project.create(_song(tmp_path))
    p.update(lambda s: s.__setitem__("format", 2))
    with pytest.raises(ProjectError):
        Project.open(p.root)


def test_project_moves_with_relative_paths(tmp_path):
    p = Project.create(_song(tmp_path))
    dest = tmp_path / "elsewhere" / "曲.beatcut"
    dest.parent.mkdir()
    shutil.move(p.root, dest)
    q = Project.open(dest)
    assert q.song == q.root / "曲.flac"
    assert str(tmp_path) not in (q.root / "project.json").read_text()


def test_update_is_atomic_and_rereads_disk(tmp_path):
    root = Project.create(_song(tmp_path)).root
    a, b = Project.open(root), Project.open(root)
    a.update(lambda s: s.__setitem__("last_tab", "x"))
    b.update(lambda s: s["edit"].__setitem__("search", False))
    s = json.loads((root / "project.json").read_text())
    assert s["last_tab"] == "x" and s["edit"]["search"] is False
    assert not list(root.glob("*.tmp"))


def test_for_input_inside_project_opens_that_project(tmp_path):
    p = Project.create(_song(tmp_path))
    p.update(lambda s: s.__setitem__("last_tab", "t"))
    q, tab = Project.for_input(p.root / "曲.flac")  # プロジェクトの中の曲のコピー
    assert q.root == p.root and tab == ""
    assert not (p.root / "曲.beatcut").exists()


def test_for_input_missing_path_creates_nothing(tmp_path):
    with pytest.raises(ProjectError, match="ありません"):
        Project.for_input(tmp_path / "typo.flac")
    assert list(tmp_path.iterdir()) == []


def test_for_input_refuses_a_plain_folder(tmp_path):
    folder = tmp_path / "素材"
    folder.mkdir()
    with pytest.raises(ProjectError, match="プロジェクト"):
        Project.for_input(folder)
    assert sorted(f.name for f in tmp_path.iterdir()) == ["素材"]


def test_for_input_folder_inside_project_opens_it(tmp_path):
    p = Project.create(_song(tmp_path))
    (p.root / "cuts").mkdir(exist_ok=True)
    q, tab = Project.for_input(p.root / "cuts")
    assert q.root == p.root


def _update_many(root, who, n):
    import time

    p = Project.open(root)
    for i in range(n):
        def fn(s, i=i):
            time.sleep(0.002)  # 読み直しと保存の間を広げ、ほかのプロセスの更新が割り込めるようにする
            s.setdefault("cuts", {})[f"{who}{i}"] = i
        p.update(fn)


def test_update_across_processes_keeps_every_key(tmp_path):
    import multiprocessing

    root = Project.create(_song(tmp_path)).root
    ctx = multiprocessing.get_context("spawn")
    procs = [ctx.Process(target=_update_many, args=(root, who, 30)) for who in ("a", "b")]
    for pr in procs:
        pr.start()
    for pr in procs:
        pr.join(60)
        assert pr.exitcode == 0
    cuts = json.loads((root / "project.json").read_text())["cuts"]
    assert set(cuts) == {f"{w}{i}" for w in "ab" for i in range(30)}


def _unrecorded_cut(p):
    p.cuts_dir.mkdir(exist_ok=True)
    f = p.cuts_dir / "x.wav"
    f.write_bytes(b"")
    return f


def test_resolve_input_unrecorded_cut_rejected(tmp_path):
    import fixture
    from beatcut.project import resolve_input

    p = fixture.make_project(tmp_path / "w", seconds=40.0)
    with pytest.raises(ProjectError, match="記録されていません"):
        resolve_input(_unrecorded_cut(p))


def test_resolve_input_missing_last_tab_falls_back(tmp_path):
    import fixture
    from beatcut.project import resolve_input

    p = fixture.make_project(tmp_path / "w", seconds=40.0)
    p.update(lambda s: s.__setitem__("last_tab", "gone"))
    q, tab, is_version = resolve_input(p.root)
    assert q.root == p.root and tab == "" and is_version is False


def test_resolve_input_last_tab_file_deleted_falls_back(tmp_path):
    import fixture
    from beatcut.project import resolve_input

    p = fixture.make_project(tmp_path / "w", seconds=40.0)

    def record(s):
        s.setdefault("cuts", {})["x"] = {"file": "cuts/x.wav"}  # 記録はあるがファイルは消えた
        s["last_tab"] = "x"
    p.update(record)
    q, tab, is_version = resolve_input(p.root)
    assert q.root == p.root and tab == "" and is_version is False


def _hold_analysis_lock(root, ready, release):
    from beatcut.project import analysis_lock

    with analysis_lock(root):
        ready.set()
        release.wait(10)


def _try_flock(root):
    import fcntl
    import os

    fd = os.open(root / ".analysis.lock", os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        return False
    finally:
        os.close(fd)


def test_analysis_lock_blocks_other_process(tmp_path):
    import multiprocessing

    root = Project.create(_song(tmp_path)).root
    ctx = multiprocessing.get_context("spawn")
    ready, release = ctx.Event(), ctx.Event()
    pr = ctx.Process(target=_hold_analysis_lock, args=(root, ready, release))
    pr.start()
    try:
        assert ready.wait(30)
        assert _try_flock(root) is False
    finally:
        release.set()
        pr.join(30)
    assert pr.exitcode == 0
    assert _try_flock(root) is True


def test_analysis_lock_is_reentrant_in_a_thread(tmp_path):
    from beatcut.project import analysis_lock

    root = Project.create(_song(tmp_path)).root
    with analysis_lock(root):
        with analysis_lock(root):
            assert _try_flock(root) is False
        assert _try_flock(root) is False
    assert _try_flock(root) is True


def test_analysis_lock_does_not_block_project_update(tmp_path):
    import threading

    from beatcut.project import analysis_lock

    p = Project.create(_song(tmp_path))
    done = threading.Event()

    def upd():
        p.update(lambda s: s.__setitem__("k", 1))
        done.set()

    with analysis_lock(p.root):
        t = threading.Thread(target=upd)
        t.start()
        assert done.wait(2)
    t.join()
    assert json.loads((p.root / "project.json").read_text())["k"] == 1


def test_analysis_lock_blocks_other_thread(tmp_path):
    import threading

    from beatcut.project import analysis_lock

    root = Project.create(_song(tmp_path)).root
    entered = threading.Event()

    def other():
        with analysis_lock(root):
            entered.set()

    with analysis_lock(root):
        t = threading.Thread(target=other)
        t.start()
        assert not entered.wait(0.3)
    assert entered.wait(5)
    t.join()
