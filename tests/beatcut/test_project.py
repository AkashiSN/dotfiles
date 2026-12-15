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
