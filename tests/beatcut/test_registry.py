import time

from beatcut import registry
from beatcut.registry import Registry


def _state(tmp_path, monkeypatch):
    monkeypatch.setenv("BEATCUT_STATE_DIR", str(tmp_path / "state"))


def test_record_resolve_and_recent(tmp_path, monkeypatch):
    _state(tmp_path, monkeypatch)
    a = tmp_path / "私の 曲.beatcut"; a.mkdir()
    b = tmp_path / "b.beatcut"; b.mkdir()
    r = Registry()
    ia, ib = r.record(a), r.record(b)
    assert Registry().resolve(ia) == a.resolve()
    assert [e["id"] for e in r.recent()] == [ib, ia]
    r.record(a)
    assert [e["id"] for e in r.recent()] == [ia, ib]
    r.hide(ia)
    assert [e["id"] for e in r.recent()] == [ib] and r.resolve(ia) == a.resolve()
    r.record(a)
    assert [e["id"] for e in r.recent()] == [ia, ib]


def test_missing_root_is_listed_but_marked(tmp_path, monkeypatch):
    _state(tmp_path, monkeypatch)
    a = tmp_path / "a.beatcut"; a.mkdir()
    r = Registry()
    pid = r.record(a)
    assert r.recent()[0]["exists"] is True
    a.rmdir()
    e = r.recent()[0]
    assert e["id"] == pid and e["exists"] is False and e["name"] == "a.beatcut"
    assert r.resolve("nope") is None


def test_id_collision_lengthens(tmp_path, monkeypatch):
    _state(tmp_path, monkeypatch)
    monkeypatch.setattr(registry, "_digest", lambda root: "ab" * 20)
    a = tmp_path / "a"; a.mkdir()
    b = tmp_path / "b"; b.mkdir()
    r = Registry()
    ia, ib = r.record(a), r.record(b)
    assert len(ia) == 10 and len(ib) == 11 and ib.startswith(ia)
    assert r.record(b) == ib and r.record(a) == ia


def test_recent_limit_20(tmp_path, monkeypatch):
    _state(tmp_path, monkeypatch)
    r = Registry()
    for i in range(25):
        d = tmp_path / f"p{i}"; d.mkdir()
        r.record(d)
    assert len(r.recent()) == 20
    assert len(r.recent(limit=5)) == 5
