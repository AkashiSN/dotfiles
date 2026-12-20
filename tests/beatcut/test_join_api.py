import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

import fixture
from beatcut.project import Project
from beatcut.registry import Registry
from beatcut.server import App, Hub, make_server

EDIT = {"remove": ["8-12"], "mute": [], "search": True, "trim": True, "xfade_ms": 20.0}


@pytest.fixture(autouse=True)
def state_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("BEATCUT_STATE_DIR", str(tmp_path / "state"))


@pytest.fixture
def app(tmp_path):
    p = fixture.make_project(tmp_path, seconds=60.0)
    p.update(lambda s: s.__setitem__("edit", dict(EDIT)))
    return App(p)


def set_edit(app, **kw):
    app.project.update(lambda s: s.__setitem__("edit", dict(EDIT, **kw)))


def pairs(lst):
    return [(t["from"], t["to"]) for t in lst]


def listen_files(app):
    d = app.project.previews_dir / "listen"
    return sorted(d.glob("*.flac")) if d.is_dir() else []


def newest(lst):
    return max(t["added"] for t in lst)


def test_suggest_adds_auto_entry_once(app):
    first = app.suggest("8-12")
    again = app.suggest("8-12")
    assert len(first) == 1 and first[0]["auto"] is True and first[0]["memo"] == "自動で選んだ組"
    assert first[0]["added"] > 0
    assert again == first
    assert app.project.snapshot()["trials"]["8-12"] == first


def test_listen_appends_trial_and_reuses_cache(app):
    app.suggest("8-12")
    a = app.listen("8-12", 8, 12.125)
    b = app.listen("8-12", 8, 12.125)
    assert a["url"] == b["url"] and a["url"].startswith("listen/") and a["url"].endswith(".flac")
    assert len(listen_files(app)) == 1
    trials = app.project.snapshot()["trials"]["8-12"]
    assert len(trials) == 2 and pairs(trials)[1] == (8, 12.125)
    assert b["trials"] == trials
    assert a["offset"] == pytest.approx(4.0) and b["offset"] == a["offset"]
    assert b["warnings"] == a["warnings"]


def test_listen_audio_matches_saved_version(app):
    app.save_trials("8-12", [{"from": 8, "to": 12.125, "memo": "", "auto": False}])
    r = app.listen("8-12", 8, 12.125)
    v = app.save_version("試し")
    lis, sr = sf.read(str(app.project.previews_dir / r["url"]), dtype="int32")
    ver, sr2 = sf.read(v["path"], dtype="int32")
    assert sr == sr2
    info = app.project.snapshot()["cuts"][Path(v["path"]).stem]
    assert info["label"] == "試し" and info["pairs"] == [{"key": "8-12", "from": 8.0, "to": 12.125}]
    assert info["remove"] == ["8-12.125"] and info["search"] is False
    t_out = info["joins"][0]["t_out"]
    assert r["offset"] == pytest.approx(4.0)
    s0 = int(round((t_out - r["offset"]) * sr))
    assert len(lis) == int(round(8.0 * sr))
    np.testing.assert_array_equal(ver[s0:s0 + len(lis)], lis)
    # 版を作った後も、1 位の組は今の下書きで作ってあるとみなされる
    assert app.join_payload()["joins"] == [{"key": "8-12", "made": True}]


def test_listen_audio_matches_saved_version_with_two_joins(app):
    set_edit(app, remove=["8-12", "20-24"])
    app.suggest("8-12")
    app.suggest("20-24")
    # 2 つ目のつなぎ目で、自動でない組を聴き、1 位へ並べ替えてから版に保存する
    r = app.listen("20-24", 20, 24.125)
    trials = app.project.snapshot()["trials"]["20-24"]
    app.save_trials("20-24", [t for t in trials if not t["auto"]] + [t for t in trials if t["auto"]])
    assert pairs(app.project.snapshot()["trials"]["20-24"])[0] == (20, 24.125)
    v = app.save_version("二つ")
    assert v["pairs"][1] == {"key": "20-24", "from": 20.0, "to": 24.125}
    assert set(v["trials"]) == {"8-12", "20-24"} and pairs(v["trials"]["20-24"])[0] == (20, 24.125)
    lis, sr = sf.read(str(app.project.previews_dir / r["url"]), dtype="int32")
    ver, sr2 = sf.read(v["path"], dtype="int32")
    assert sr == sr2
    info = app.project.snapshot()["cuts"][Path(v["path"]).stem]
    t_out = info["joins"][1]["t_out"]
    s0 = int(round((t_out - r["offset"]) * sr))
    assert len(lis) == int(round(8.0 * sr))
    np.testing.assert_array_equal(ver[s0:s0 + len(lis)], lis)


def test_listen_rejects_pair_too_close_to_neighbor(app):
    set_edit(app, remove=["8-12", "14-18"])
    app.suggest("8-12")
    app.suggest("14-18")  # listen は履歴の空のつなぎ目に自動の組を入れるので、先に入れておく
    before = app.project.snapshot()["trials"]
    with pytest.raises(ValueError, match="つなげません"):
        app.listen("8-12", 8, 13.9)
    assert app.project.snapshot()["trials"] == before
    assert listen_files(app) == []


def test_merged_range_gets_new_key_and_keeps_old_history(app):
    app.suggest("8-12")
    app.listen("8-12", 8, 12.125)
    old = app.project.snapshot()["trials"]["8-12"]
    set_edit(app, remove=["8-16"])
    app.suggest("8-16")
    trials = app.project.snapshot()["trials"]
    assert trials["8-12"] == old
    assert len(trials["8-16"]) == 1 and trials["8-16"][0]["auto"] is True
    assert [j["key"] for j in app.join_payload()["joins"]] == ["8-16"]


def test_save_trials_keeps_entries_added_by_listen(app):
    old = app.suggest("8-12")
    seen = newest(old)
    app.listen("8-12", 8, 12.125)
    got = app.save_trials("8-12", [dict(old[0], memo="メモ")], seen=seen, page="pg", seq=1)
    assert pairs(got) == [pairs(old)[0], (8, 12.125)]
    assert got[0]["memo"] == "メモ"
    assert app.project.snapshot()["trials"]["8-12"] == got
    # 同じ画面の古い番号は書かない
    assert app.save_trials("8-12", [], seen=seen, page="pg", seq=1) is None
    # 画面が受け取った後に × で消した組は消える
    assert pairs(app.save_trials("8-12", got[:1], seen=newest(got), page="pg", seq=2)) == pairs(old)


def test_restore_puts_version_pairs_first(app):
    auto = app.suggest("8-12")
    app.listen("8-12", 8, 12.125)
    trials = app.project.snapshot()["trials"]["8-12"]
    app.save_trials("8-12", [trials[1], trials[0]], seen=newest(trials))
    v = app.save_version("気に入った版")
    stem = Path(v["path"]).stem
    # 別の組を 1 位にし、設定も変えてから版へ戻す
    app.save_trials("8-12", [trials[0], trials[1]], seen=newest(trials))
    set_edit(app, remove=["8-16"], xfade_ms=40.0, trim=False)
    r = app.restore(stem)
    assert r["edit"]["remove"] == ["8-12"]
    assert r["edit"]["xfade_ms"] == 20.0 and r["edit"]["trim"] is True and r["edit"]["search"] is False
    assert pairs(r["trials"]["8-12"]) == [(8, 12.125), pairs(auto)[0]]
    assert app.project.snapshot()["edit"] == r["edit"]
    versions = app.join_payload()["versions"]
    assert [x["key"] for x in versions] == [stem]
    assert versions[0]["label"] == "気に入った版" and versions[0]["duration"] > 0
    assert versions[0]["pairs"] == [{"key": "8-12", "from": 8.0, "to": 12.125}]


def test_payload_without_trials(app):
    f = app.project.root / "project.json"
    d = json.loads(f.read_text(encoding="utf-8"))
    d.pop("trials", None)
    f.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    a = App(Project.open(app.project.root))
    p = a.join_payload()
    assert p["trials"] == {}
    assert p["joins"] == [{"key": "8-12", "made": False}]
    assert p["edit"]["remove"] == ["8-12"] and p["versions"] == [] and p["base"] == a.base
    assert "downbeats" in p and "peaks" in p


def test_save_version_rejects_pairs_that_merge_ranges(app):
    app.save_trials("8-12", [{"from": 8, "to": 14}])
    app.save_trials("14-18", [{"from": 14, "to": 18}])
    set_edit(app, remove=["8-12", "14-18"])
    with pytest.raises(ValueError, match="範囲が 1 つにまとまります"):
        app.save_version("接する組")
    assert app.project.snapshot()["cuts"] == {}
    with pytest.raises(ValueError, match="範囲が 1 つにまとまります"):
        app.listen("8-12", 8, 14)
    assert pairs(app.project.snapshot()["trials"]["14-18"]) == [(14, 18)]


def test_save_version_suggests_joins_without_history(app):
    v = app.save_version("自動")
    trials = app.project.snapshot()["trials"]["8-12"]
    assert len(trials) == 1 and trials[0]["auto"] is True
    info = app.project.snapshot()["cuts"][Path(v["path"]).stem]
    assert info["pairs"] == [{"key": "8-12", "from": trials[0]["from"], "to": trials[0]["to"]}]


def test_listen_suggests_other_joins_without_history(app):
    set_edit(app, remove=["8-12", "18-22"])
    r = app.listen("8-12", 8, 12.125)
    trials = app.project.snapshot()["trials"]
    assert len(trials["18-22"]) == 1 and trials["18-22"][0]["auto"] is True
    assert trials["8-12"][0]["auto"] is True and pairs(trials["8-12"])[1] == (8, 12.125)
    assert r["trials"] == trials["8-12"]


def test_http_routes(app):
    from test_server import get, post, start, stop

    s, b = start(app.project)
    try:
        assert post(s, b + "api/suggest", {"key": "8-12"})["trials"][0]["auto"] is True
        r = post(s, b + "api/listen", {"key": "8-12", "from": 8, "to": 12.125})
        assert len(get(s, b + r["url"], raw=True)) > 0
        assert "つなげません" in post(s, b + "api/listen", {"key": "8-12", "from": 8, "to": 31}, code=400)["error"]
        body = {"key": "8-12", "trials": r["trials"][::-1], "seen": newest(r["trials"]), "_page": "pg", "_seq": 1}
        got = post(s, b + "api/trials?k=8-12", body)["trials"]
        assert pairs(got) == pairs(r["trials"][::-1])
        assert post(s, b + "api/trials?k=8-12", dict(body, trials=[])) == {"stale": True}
        v = post(s, b + "api/version", {"label": "版"})
        assert post(s, b + "api/restore", {"key": Path(v["path"]).stem})["edit"]["remove"] == ["8-12"]
    finally:
        stop(s)


def test_last_tab_url_points_to_join_screen(app):
    app.project.update(lambda s: s.__setitem__("last_tab", "__join__"))
    assert app.last_tab_url().endswith("/join/")
    app.project.update(lambda s: s.__setitem__("last_tab", ""))
    assert app.last_tab_url().endswith("/o/")


def test_join_screen_and_common_js_are_served(tmp_path):
    hub = Hub(Registry())
    srv = make_server(0, hub)
    base = hub.open(fixture.make_project(tmp_path, seconds=60.0), "").removesuffix("o/")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    root = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        with urllib.request.urlopen(root + base + "join/") as r:
            page = r.read().decode()
            assert r.status == 200 and "<title>" in page and "common.js" in page
        with urllib.request.urlopen(root + "/common.js") as r:
            assert r.status == 200 and "javascript" in r.headers["Content-Type"]
            assert "saveQueue" in r.read().decode()
        pid = base.split("/")[2]
        assert hub.app(pid).project.snapshot()["last_tab"] == "__join__"
        with urllib.request.urlopen(root + base + "o/") as r:  # タブを開けばそのキーへ戻る
            r.read()
        assert hub.app(pid).project.snapshot()["last_tab"] == ""
        with urllib.request.urlopen(root + base) as r:
            assert r.url.endswith("/o/")
        hub.app(pid).project.update(lambda s: s.__setitem__("last_tab", "__join__"))
        with urllib.request.urlopen(root + base) as r:
            assert r.url.endswith("/join/")
        with urllib.request.urlopen(root + base + "join") as r:
            assert r.url.endswith("/join/")
    finally:
        srv.shutdown()
        srv.server_close()
