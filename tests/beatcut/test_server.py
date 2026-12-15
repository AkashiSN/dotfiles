import json
import re
import threading
import urllib.error
import urllib.request
from urllib.parse import quote

import pytest

import fixture
from beatcut.markers import load_state
from beatcut.project import Project
from beatcut.server import make_server

CUT = dict(remove=["8-12"], mute=[], search=True, trim=True, xfade_ms=20.0)


def start(project, resolve=None):
    s = make_server(project, 0, resolve=resolve)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s


def stop(s):
    s.shutdown()
    s.server_close()


def _url(s, path):
    return f"http://127.0.0.1:{s.server_address[1]}{path}"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def get(s, path, raw=False):
    with urllib.request.urlopen(_url(s, path)) as r:
        b = r.read()
    return b if raw else b.decode()


def get_json(s, path):
    return json.loads(get(s, path))


def post(s, path, body, code=200):
    req = urllib.request.Request(_url(s, path), data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req) as r:
            assert r.status == code
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        assert e.code == code, e.read()
        return json.loads(e.read())


def location(s, path):
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        opener.open(_url(s, path))
    except urllib.error.HTTPError as e:
        assert e.code in (301, 302)
        return e.headers["Location"]
    pytest.fail("no redirect")


def page_data(html):
    return json.loads(re.search(r"const D=(.*?);\n", html).group(1))


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    return fixture.make_project(tmp_path_factory.mktemp("base"), seconds=40.0)


@pytest.fixture
def proj(base, tmp_path):
    import shutil

    root = tmp_path / base.root.name
    shutil.copytree(base.root, root)
    return Project.open(root)


@pytest.fixture
def srv(proj):
    s = start(proj, resolve=fixture.FakeResolve([proj.song]))
    yield s
    stop(s)


def _cut_and_save(s):
    r = post(s, "/api/cut", CUT)
    return post(s, "/api/save", {"id": r["id"]})


def test_root_redirects_to_last_tab(srv):
    assert location(srv, "/") == "/o/"
    saved = _cut_and_save(srv)
    assert saved["tab"].startswith("/v/")
    get(srv, saved["tab"])
    assert location(srv, "/") == saved["tab"]
    get(srv, "/o/")
    assert location(srv, "/") == "/o/"


def test_tab_page_payload(srv, proj):
    d = page_data(get(srv, "/o/"))
    assert d["key"] == "" and d["src"] == "audio" and d["peaks"] and "spec" in d
    assert d["edit"]["remove"] == [] and d["previews"] == []
    assert d["markers"]["interval"] == "bar"
    assert [t["key"] for t in d["project"]["tabs"]] == [""]
    tab = d["project"]["tabs"][0]
    assert tab["markers"] > 0 and tab["applied"] is False and tab["duration"] == pytest.approx(40.0)
    assert get(srv, "/o/audio", raw=True)[:4] == b"fLaC"


def test_edit_and_previews_survive_restart(tmp_path):
    p = fixture.make_project(tmp_path, seconds=40.0)
    s = start(p)
    post(s, "/api/edit", dict(CUT, search=False))
    r = post(s, "/api/cut", CUT)
    assert r["url"] == f"/preview/{r['id']}.flac" and r["duration"] < 40
    assert post(s, "/api/cut", CUT) == {"same": r["id"]}
    stop(s)
    s2 = start(Project.open(p.root))
    page = get(s2, "/o/")
    assert '"8-12"' in page
    d = page_data(page)
    assert d["edit"]["search"] is False
    assert [c["id"] for c in d["previews"]] == [r["id"]] and d["previews"][0]["duration"] == r["duration"]
    assert r["id"] in json.dumps(get_json(s2, "/api/project"))
    flac = (p.root / "previews" / f"{r['id']}.flac")
    before = flac.stat().st_mtime_ns
    assert get(s2, f"/preview/{r['id']}.flac", raw=True)[:4] == b"fLaC"
    assert flac.stat().st_mtime_ns == before
    stop(s2)


def test_tab_marker_count_is_frames_at_view_fps(srv, proj):
    """2.0 秒の小節の頭と 36ms 前の手で選んだ点は、23.976fps では同じフレーム、30fps では別のフレーム."""
    from beatcut import analysis
    from beatcut.markers import MarkerState, merged

    st = {"interval": "bar", "align": "attack", "lead": 1.0, "excluded": [], "picks": [1.964]}
    post(srv, "/o/api/markers", st)
    n = len(merged(analysis.load(proj), MarkerState.from_dict(st)))
    tab = lambda: get_json(srv, "/api/project")["tabs"][0]["markers"]  # noqa: E731
    # 0 秒の小節の頭は前倒しで負のフレームになり打たない。23.976fps では 1.964 と 2.0 が同じフレーム
    assert tab() == n - 2  # 表示の状態が無ければ 23.976fps
    post(srv, "/o/api/view", {"fps": "30"})
    assert tab() == n - 1
    post(srv, "/o/api/view", {"fps": "23.976"})
    assert tab() == n - 2
    r = post(srv, "/o/api/export", {"state": st, "fps": "23.976", "start": "01:00:00:00", "offset": 0.0})
    rows = (proj.root / r["csv"]).read_text(encoding="utf-8").splitlines()[1:]
    assert len(rows) == n - 2


def test_markers_get_reads_disk_latest(srv):
    post(srv, "/o/api/markers", {"interval": "bar", "align": "attack", "lead": 1.0, "excluded": [], "picks": [1.0]})
    post(srv, "/o/api/markers", {"interval": "bar", "align": "attack", "lead": 1.0, "excluded": [], "picks": [2.0]})
    assert get_json(srv, "/o/api/markers")["picks"] == [2.0]


def _tab(s, key):
    return next(t for t in get_json(s, "/api/project")["tabs"] if t["key"] == key)


def test_unapplied_after_change(srv):
    st = {"interval": "bar", "align": "attack", "lead": 1.0, "excluded": [], "picks": [1.3]}
    r = post(srv, "/o/api/resolve", {"state": st})
    assert r["failed"] == 0 and r["markers"] > 0
    assert _tab(srv, "")["applied"] is True
    post(srv, "/o/api/markers", dict(st, picks=[1.3, 5.3]))
    assert _tab(srv, "")["applied"] is False


def test_resolve_uses_state_in_request(proj):
    fake = fixture.FakeResolve([proj.song])
    s = start(proj, resolve=fake)
    try:
        st = {"interval": "none", "align": "attack", "lead": 0.0, "excluded": [], "picks": [2.5]}
        r = post(s, "/o/api/resolve", {"state": st})
        assert r["markers"] == 1
        assert list(fake.clip(proj.song).markers) == [60]  # 2.5 秒 × 24fps
        assert load_state(proj, "").picks == [2.5]
    finally:
        stop(s)


def test_client_cannot_set_applied(srv, proj):
    r = post(srv, "/o/api/markers",
             {"interval": "bar", "align": "attack", "lead": 1.0, "excluded": [], "picks": [], "applied": "forged"})
    assert r["applied"] is None and r["state_hash"]
    assert load_state(proj, "").applied is None
    assert _tab(srv, "")["applied"] is False


def test_export_uses_state_in_request(srv, proj):
    st = {"interval": "none", "align": "attack", "lead": 0.0, "excluded": [], "picks": [1.0, 2.0]}
    r = post(srv, "/o/api/export", {"state": st, "fps": "23.976", "start": "01:00:00:00", "offset": 0.0})
    edl = proj.root / r["edl"]
    assert edl.is_file() and "2本" in edl.name and (proj.root / r["csv"]).is_file()
    assert load_state(proj, "").picks == [1.0, 2.0]


def test_view_state_survives_restart(tmp_path):
    p = fixture.make_project(tmp_path, seconds=20.0)
    s = start(p)
    view = {"span": 8, "vt0": 3.5, "t": 4.25, "fps": "29.97", "start": "01:00:00:00", "offset": 0.0, "lat": 0,
            "gap": 12}
    post(s, "/o/api/view", view)
    stop(s)
    s2 = start(Project.open(p.root))
    d = page_data(get(s2, "/o/"))
    assert {k: d["view"][k] for k in ("span", "vt0", "t")} == {"span": 8, "vt0": 3.5, "t": 4.25}
    stop(s2)


def test_save_opens_cut_tab(srv, proj):
    saved = _cut_and_save(srv)
    stem = next(iter(proj.state["cuts"]))
    assert saved["tab"] == f"/v/{quote(stem)}/" and saved["written"] is True
    d = page_data(get(srv, saved["tab"]))
    assert d["key"] == stem and d["cut_from"]["orig"]["removed"]
    assert "edit" not in d
    assert [t["key"] for t in d["project"]["tabs"]] == ["", stem]
    assert get(srv, saved["tab"] + "audio", raw=True)[:4] == b"RIFF"
    assert post(srv, "/api/save", {"id": "1"})["written"] is False


def test_open_project_whose_last_tab_is_cut(srv, proj):
    saved = _cut_and_save(srv)
    get(srv, saved["tab"])
    s2 = start(Project.open(proj.root))
    try:
        assert location(s2, "/") == saved["tab"]
        assert page_data(get(s2, saved["tab"]))["cut_from"]
    finally:
        stop(s2)


def test_rejects_foreign_origin_and_unknown_tab(srv):
    req = urllib.request.Request(_url(srv, "/api/edit"), data=b"{}", method="POST",
                                 headers={"Content-Type": "application/json", "Origin": "http://evil.example"})
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(req)
    assert e.value.code == 403
    with pytest.raises(urllib.error.HTTPError) as e:
        get(srv, "/v/nope/")
    assert e.value.code == 404


def test_concurrent_writes_are_not_lost(proj, monkeypatch):
    slow = Project.save

    def save(self):  # 読み直しと保存の間を広げ、ほかのスレッドの読み直しが割り込めるようにする
        import time
        time.sleep(0.01)
        slow(self)

    monkeypatch.setattr(Project, "save", save)
    s = start(proj)
    errors = []

    def run(fn):
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    views = [{"span": i, "vt0": 0.0, "t": 0.0} for i in range(20)]
    edits = [dict(CUT, xfade_ms=float(i)) for i in range(20)]
    done = threading.Event()

    def until_done(fn):
        return lambda: [fn() for _ in iter(lambda: done.is_set(), True)]

    writers = [threading.Thread(target=run, args=(f,)) for f in (
        lambda: [post(s, "/o/api/view", v) for v in views],
        lambda: [post(s, "/api/edit", e) for e in edits])]
    readers = [threading.Thread(target=run, args=(until_done(f),)) for f in (
        lambda: get_json(s, "/api/project"), lambda: get(s, "/o/"), lambda: location(s, "/"),
        lambda: get_json(s, "/api/project"))]
    try:
        for t in readers + writers:
            t.start()
        for t in writers:
            t.join()
        done.set()
        for t in readers:
            t.join()
    finally:
        done.set()
        stop(s)
    assert not errors
    disk = Project.open(proj.root).state
    assert disk["view"][""] == views[-1] and disk["edit"]["xfade_ms"] == 19.0 and disk["last_tab"] == ""


def test_first_get_of_cut_tab_keeps_concurrent_marker_post(srv, proj, monkeypatch):
    import time

    from beatcut import markers

    saved = _cut_and_save(srv)
    stem = next(iter(Project.open(proj.root).state["cuts"]))
    tm = markers.time_map

    def slow_time_map(*a):  # 初めて開いたタブの状態を写すのを遅らせ、その間にマーカーの保存を送る
        time.sleep(0.3)
        return tm(*a)

    monkeypatch.setattr(markers, "time_map", slow_time_map)
    g = threading.Thread(target=get, args=(srv, saved["tab"]))
    g.start()
    time.sleep(0.1)
    post(srv, saved["tab"] + "api/markers",
         {"interval": "bar", "align": "attack", "lead": 1.0, "excluded": [], "picks": [3.0]})
    g.join()
    assert load_state(proj, stem).picks == [3.0]


def test_deleted_version_file_keeps_ui_working(proj):
    s = start(proj)
    saved = _cut_and_save(s)
    stem = next(iter(Project.open(proj.root).state["cuts"]))
    get(s, saved["tab"])  # 最後に見ていたのがこの版
    stop(s)
    (proj.root / Project.open(proj.root).state["cuts"][stem]["file"]).unlink()
    s2 = start(Project.open(proj.root))
    try:
        assert location(s2, "/") == "/o/"
        d = page_data(get(s2, "/o/"))
        tab = next(t for t in d["project"]["tabs"] if t["key"] == stem)
        assert tab["missing"] is True and "ありません" in tab["error"]
        tabs = get_json(s2, "/api/project")["tabs"]
        assert tabs[0]["key"] == "" and "missing" not in tabs[0]
        assert next(t for t in tabs if t["key"] == stem)["missing"] is True
        for path in (saved["tab"], saved["tab"] + "audio"):  # 版そのものは開けないが、接続を切らずに 500 を返す
            with pytest.raises(urllib.error.HTTPError) as e:
                get(s2, path)
            assert e.value.code == 500
    finally:
        stop(s2)


def test_version_deleted_while_serving(srv, proj):
    saved = _cut_and_save(srv)
    get(srv, saved["tab"])  # 解析を読み込んだあとで消す
    stem = next(iter(Project.open(proj.root).state["cuts"]))
    (proj.root / Project.open(proj.root).state["cuts"][stem]["file"]).unlink()
    assert location(srv, "/") == "/o/"
    assert next(t for t in get_json(srv, "/api/project")["tabs"] if t["key"] == stem)["missing"] is True
    with pytest.raises(urllib.error.HTTPError) as e:
        get(srv, saved["tab"])
    assert e.value.code == 500


def test_version_markers_are_copied_on_first_open_not_on_summary(srv, proj):
    from beatcut.cutter import time_map
    from beatcut.markers import state_path

    saved = _cut_and_save(srv)
    stem = next(iter(Project.open(proj.root).state["cuts"]))
    get_json(srv, "/api/project")
    get(srv, "/o/")  # 元の曲のタブの見出しにも版の本数が出る
    assert not state_path(proj, stem).exists()
    post(srv, "/o/api/markers", {"interval": "bar", "align": "attack", "lead": 1.0, "excluded": [], "picks": [3.0]})
    assert not state_path(proj, stem).exists()
    get(srv, saved["tab"])
    m = time_map(Project.open(proj.root), stem)[4]
    assert m(3.0) is not None and load_state(proj, stem).picks == [m(3.0)]


def _range(s, value):
    req = urllib.request.Request(_url(s, "/o/audio"), headers={"Range": value})
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, r.headers.get("Content-Range"), r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("Content-Range"), e.read()


def test_range_requests(srv, proj):
    size = proj.song.stat().st_size
    whole = proj.song.read_bytes()
    assert _range(srv, "bytes=0-3") == (206, f"bytes 0-3/{size}", whole[:4])
    assert _range(srv, "bytes=10-") == (206, f"bytes 10-{size - 1}/{size}", whole[10:])
    assert _range(srv, "bytes=-4") == (206, f"bytes {size - 4}-{size - 1}/{size}", whole[-4:])
    assert _range(srv, f"bytes=5-{size * 10}") == (206, f"bytes 5-{size - 1}/{size}", whole[5:])  # 終わりを詰める
    for bad in ("bytes=abc", "bytes=-", "bytes=-0", "items=0-1", "bytes=0-1,4-5", f"bytes={size}-", "bytes=9-3"):
        assert _range(srv, bad) == (416, f"bytes */{size}", b""), bad


MK = {"interval": "bar", "align": "attack", "lead": 1.0, "excluded": []}


def test_older_autosave_arriving_late_is_ignored(srv, proj):
    # 同じ画面の新しい保存（番号 2）の後に、古い保存（番号 1）が届いても書かない
    post(srv, "/api/edit", dict(CUT, remove=["4-8"], _page="a", _seq=2))
    assert post(srv, "/api/edit", dict(CUT, remove=["1-2"], _page="a", _seq=1))["stale"] is True
    post(srv, "/o/api/markers", dict(MK, picks=[2.0], _page="a", _seq=4))
    assert post(srv, "/o/api/markers", dict(MK, picks=[1.0], _page="a", _seq=3)) == {"stale": True}
    post(srv, "/o/api/view", {"span": 8, "_page": "a", "_seq": 6})
    post(srv, "/o/api/view", {"span": 4, "_page": "a", "_seq": 5})
    s = Project.open(proj.root).state
    assert s["edit"]["remove"] == ["4-8"] and s["view"][""] == {"span": 8}  # 順番の印は保存しない
    assert load_state(proj, "").picks == [2.0]


def test_autosave_from_another_page_still_applies(srv, proj):
    post(srv, "/api/edit", dict(CUT, remove=["4-8"], _page="a", _seq=9))
    post(srv, "/api/edit", dict(CUT, remove=["1-2"], _page="b", _seq=1))  # 開き直した画面は番号が 1 から
    post(srv, "/o/api/markers", dict(MK, picks=[2.0], _page="a", _seq=9))
    post(srv, "/o/api/markers", dict(MK, picks=[1.0], _page="b", _seq=1))
    assert Project.open(proj.root).state["edit"]["remove"] == ["1-2"]
    assert load_state(proj, "").picks == [1.0]
    # 前の画面の古い保存が後から届いても、前の画面の中で古ければ書かない
    post(srv, "/api/edit", dict(CUT, remove=["6-7"], _page="a", _seq=8))
    assert Project.open(proj.root).state["edit"]["remove"] == ["1-2"]


def test_deleted_preview_audio_is_restored_by_making_it_again(srv, proj):
    r = post(srv, "/api/cut", CUT)
    f = proj.previews_dir / f"{r['id']}.flac"
    data = f.read_bytes()
    f.unlink()
    with pytest.raises(urllib.error.HTTPError) as e:
        get(srv, r["url"], raw=True)
    assert e.value.code == 404 and "previews/" in e.value.read().decode()
    assert "previews/" in post(srv, "/api/save", {"id": r["id"]}, code=400)["error"]
    assert post(srv, "/api/cut", CUT) == {"same": r["id"]}
    assert f.read_bytes() == data and get(srv, r["url"], raw=True) == data
    assert post(srv, "/api/save", {"id": r["id"]})["written"] is True
