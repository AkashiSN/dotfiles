import json
import re
import shutil
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import quote, unquote

import pytest

import fixture
from beatcut.jobs import JobQueue
from beatcut.markers import load_state
from beatcut.picker import Picker
from beatcut.project import Project
from beatcut.registry import Registry
from beatcut import server
from beatcut.server import PAGE, Hub, make_server

CUT = dict(remove=["8-12"], mute=[], search=True, trim=True, xfade_ms=20.0)


@pytest.fixture(autouse=True)
def state_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("BEATCUT_STATE_DIR", str(tmp_path / "state"))


def start(project, resolve=None):
    """Hub にプロジェクトを登録してサーバーを立てる。（サーバー, プロジェクトの下のパス /p/<id>/）を返す."""
    hub = Hub(Registry(), resolve=resolve)
    s = make_server(0, hub)
    b = hub.open(project, "").removesuffix("o/")
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s, b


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
    s, b = start(proj, resolve=fixture.FakeResolve([proj.song]))
    yield s, b
    stop(s)


def _cut_and_save(s, b):
    r = post(s, b + "api/cut", CUT)
    return post(s, b + "api/save", {"id": r["id"]})


def test_project_root_redirects_to_last_tab(srv):
    s, b = srv
    assert location(s, b) == b + "o/"
    saved = _cut_and_save(s, b)
    assert saved["tab"].startswith(b + "v/")
    get(s, saved["tab"])
    assert location(s, b) == saved["tab"]
    get(s, b + "o/")
    assert location(s, b) == b + "o/"


def test_tab_page_payload(srv, proj):
    s, b = srv
    d = page_data(get(s, b + "o/"))
    assert d["key"] == "" and d["src"] == "audio" and d["peaks"] and "spec" in d and d["base"] == b
    assert "edit" not in d and "previews" not in d and "edit" not in d["project"]
    assert d["markers"]["interval"] == "bar"
    assert [t["key"] for t in d["project"]["tabs"]] == [""]
    tab = d["project"]["tabs"][0]
    assert tab["markers"] > 0 and tab["applied"] is False and tab["duration"] == pytest.approx(40.0)
    assert get(s, b + "o/audio", raw=True)[:4] == b"fLaC"


def test_edit_and_previews_survive_restart(tmp_path):
    p = fixture.make_project(tmp_path, seconds=40.0)
    s, b = start(p)
    post(s, b + "api/edit", dict(CUT, search=False))
    r = post(s, b + "api/cut", CUT)
    assert r["url"] == f"{b}preview/{r['id']}.flac" and r["duration"] < 40
    assert post(s, b + "api/cut", CUT) == {"same": r["id"]}
    stop(s)
    s2, b2 = start(Project.open(p.root))
    assert b2 == b
    d = get_json(s2, b + "api/project")
    assert d["edit"]["remove"] == ["8-12"] and d["edit"]["search"] is False
    assert [c["id"] for c in d["previews"]] == [r["id"]] and d["previews"][0]["duration"] == r["duration"]
    assert r["id"] in json.dumps(get_json(s2, b + "api/project"))
    flac = (p.root / "previews" / f"{r['id']}.flac")
    before = flac.stat().st_mtime_ns
    assert get(s2, f"{b}preview/{r['id']}.flac", raw=True)[:4] == b"fLaC"
    assert flac.stat().st_mtime_ns == before
    stop(s2)


def test_tab_marker_count_is_frames_at_view_fps(srv, proj):
    """2.0 秒の小節の頭と 36ms 前の手で選んだ点は、23.976fps では同じフレーム、30fps では別のフレーム."""
    from beatcut import analysis
    from beatcut.markers import MarkerState, merged

    s, b = srv
    st = {"interval": "bar", "align": "attack", "lead": 1.0, "excluded": [], "picks": [1.964]}
    post(s, b + "o/api/markers", st)
    n = len(merged(analysis.load(proj), MarkerState.from_dict(st)))
    tab = lambda: get_json(s, b + "api/project")["tabs"][0]["markers"]  # noqa: E731
    # 0 秒の小節の頭は前倒しで負のフレームになり打たない。23.976fps では 1.964 と 2.0 が同じフレーム
    assert tab() == n - 2  # 表示の状態が無ければ 23.976fps
    post(s, b + "o/api/view", {"fps": "30"})
    assert tab() == n - 1
    post(s, b + "o/api/view", {"fps": "23.976"})
    assert tab() == n - 2
    r = post(s, b + "o/api/export", {"state": st, "fps": "23.976", "start": "01:00:00:00", "offset": 0.0})
    rows = (proj.root / r["csv"]).read_text(encoding="utf-8").splitlines()[1:]
    assert len(rows) == n - 2


def test_markers_get_reads_disk_latest(srv):
    s, b = srv
    post(s, b + "o/api/markers", {"interval": "bar", "align": "attack", "lead": 1.0, "excluded": [], "picks": [1.0]})
    post(s, b + "o/api/markers", {"interval": "bar", "align": "attack", "lead": 1.0, "excluded": [], "picks": [2.0]})
    assert get_json(s, b + "o/api/markers")["picks"] == [2.0]


def _tab(s, b, key):
    return next(t for t in get_json(s, b + "api/project")["tabs"] if t["key"] == key)


def test_unapplied_after_change(srv):
    s, b = srv
    st = {"interval": "bar", "align": "attack", "lead": 1.0, "excluded": [], "picks": [1.3]}
    r = post(s, b + "o/api/resolve", {"state": st})
    assert r["failed"] == 0 and r["markers"] > 0
    assert _tab(s, b, "")["applied"] is True
    post(s, b + "o/api/markers", dict(st, picks=[1.3, 5.3]))
    assert _tab(s, b, "")["applied"] is False


def test_resolve_uses_state_in_request(proj):
    fake = fixture.FakeResolve([proj.song])
    s, b = start(proj, resolve=fake)
    try:
        st = {"interval": "none", "align": "attack", "lead": 0.0, "excluded": [], "picks": [2.5]}
        r = post(s, b + "o/api/resolve", {"state": st})
        assert r["markers"] == 1
        assert list(fake.clip(proj.song).markers) == [60]  # 2.5 秒 × 24fps
        assert load_state(proj, "").picks == [2.5]
    finally:
        stop(s)


def test_client_cannot_set_applied(srv, proj):
    s, b = srv
    r = post(s, b + "o/api/markers",
             {"interval": "bar", "align": "attack", "lead": 1.0, "excluded": [], "picks": [], "applied": "forged"})
    assert r["applied"] is None and r["state_hash"]
    assert load_state(proj, "").applied is None
    assert _tab(s, b, "")["applied"] is False


def test_export_uses_state_in_request(srv, proj):
    s, b = srv
    st = {"interval": "none", "align": "attack", "lead": 0.0, "excluded": [], "picks": [1.0, 2.0]}
    r = post(s, b + "o/api/export", {"state": st, "fps": "23.976", "start": "01:00:00:00", "offset": 0.0})
    edl = proj.root / r["edl"]
    assert edl.is_file() and "2本" in edl.name and (proj.root / r["csv"]).is_file()
    assert load_state(proj, "").picks == [1.0, 2.0]


def test_view_state_survives_restart(tmp_path):
    p = fixture.make_project(tmp_path, seconds=20.0)
    s, b = start(p)
    view = {"span": 8, "vt0": 3.5, "t": 4.25, "fps": "29.97", "start": "01:00:00:00", "offset": 0.0, "lat": 0,
            "gap": 12}
    post(s, b + "o/api/view", view)
    stop(s)
    s2, b2 = start(Project.open(p.root))
    d = page_data(get(s2, b2 + "o/"))
    assert {k: d["view"][k] for k in ("span", "vt0", "t")} == {"span": 8, "vt0": 3.5, "t": 4.25}
    stop(s2)


def test_save_opens_cut_tab(srv, proj):
    s, b = srv
    saved = _cut_and_save(s, b)
    stem = next(iter(proj.state["cuts"]))
    assert saved["tab"] == f"{b}v/{quote(stem)}/" and saved["written"] is True
    d = page_data(get(s, saved["tab"]))
    assert d["key"] == stem and d["cut_from"]["orig"]["removed"]
    assert "edit" not in d
    assert [t["key"] for t in d["project"]["tabs"]] == ["", stem]
    assert get(s, saved["tab"] + "audio", raw=True)[:4] == b"RIFF"
    assert post(s, b + "api/save", {"id": "1"})["written"] is False


def test_open_project_whose_last_tab_is_cut(srv, proj):
    s, b = srv
    saved = _cut_and_save(s, b)
    get(s, saved["tab"])
    s2, b2 = start(Project.open(proj.root))
    try:
        assert location(s2, b2) == saved["tab"]
        assert page_data(get(s2, saved["tab"]))["cut_from"]
    finally:
        stop(s2)


def test_rejects_foreign_origin_and_unknown_tab(srv):
    s, b = srv
    req = urllib.request.Request(_url(s, b + "api/edit"), data=b"{}", method="POST",
                                 headers={"Content-Type": "application/json", "Origin": "http://evil.example"})
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(req)
    assert e.value.code == 403
    with pytest.raises(urllib.error.HTTPError) as e:
        get(s, b + "v/nope/")
    assert e.value.code == 404


def test_project_paths_check_host(srv):
    s, b = srv
    req = urllib.request.Request(_url(s, b + "o/"), headers={"Host": "evil.example"})
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(req)
    assert e.value.code == 403


def test_concurrent_writes_are_not_lost(proj, monkeypatch):
    slow = Project.save

    def save(self):  # 読み直しと保存の間を広げ、ほかのスレッドの読み直しが割り込めるようにする
        import time
        time.sleep(0.01)
        slow(self)

    monkeypatch.setattr(Project, "save", save)
    s, b = start(proj)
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
        lambda: [post(s, b + "o/api/view", v) for v in views],
        lambda: [post(s, b + "api/edit", e) for e in edits])]
    readers = [threading.Thread(target=run, args=(until_done(f),)) for f in (
        lambda: get_json(s, b + "api/project"), lambda: get(s, b + "o/"), lambda: location(s, b),
        lambda: get_json(s, b + "api/project"))]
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

    s, b = srv
    saved = _cut_and_save(s, b)
    stem = next(iter(Project.open(proj.root).state["cuts"]))
    tm = markers.time_map

    def slow_time_map(*a):  # 初めて開いたタブの状態を写すのを遅らせ、その間にマーカーの保存を送る
        time.sleep(0.3)
        return tm(*a)

    monkeypatch.setattr(markers, "time_map", slow_time_map)
    g = threading.Thread(target=get, args=(s, saved["tab"]))
    g.start()
    time.sleep(0.1)
    post(s, saved["tab"] + "api/markers",
         {"interval": "bar", "align": "attack", "lead": 1.0, "excluded": [], "picks": [3.0]})
    g.join()
    assert load_state(proj, stem).picks == [3.0]


def test_deleted_version_file_keeps_ui_working(proj):
    s, b = start(proj)
    saved = _cut_and_save(s, b)
    stem = next(iter(Project.open(proj.root).state["cuts"]))
    get(s, saved["tab"])  # 最後に見ていたのがこの版
    stop(s)
    (proj.root / Project.open(proj.root).state["cuts"][stem]["file"]).unlink()
    s2, b2 = start(Project.open(proj.root))
    try:
        assert location(s2, b2) == b2 + "o/"
        d = page_data(get(s2, b2 + "o/"))
        tab = next(t for t in d["project"]["tabs"] if t["key"] == stem)
        assert tab["missing"] is True and "ありません" in tab["error"]
        tabs = get_json(s2, b2 + "api/project")["tabs"]
        assert tabs[0]["key"] == "" and "missing" not in tabs[0]
        assert next(t for t in tabs if t["key"] == stem)["missing"] is True
        for path in (saved["tab"], saved["tab"] + "audio"):  # 版そのものは開けないが、接続を切らずに 500 を返す
            with pytest.raises(urllib.error.HTTPError) as e:
                get(s2, path)
            assert e.value.code == 500
    finally:
        stop(s2)


def test_version_deleted_while_serving(srv, proj):
    s, b = srv
    saved = _cut_and_save(s, b)
    get(s, saved["tab"])  # 解析を読み込んだあとで消す
    stem = next(iter(Project.open(proj.root).state["cuts"]))
    (proj.root / Project.open(proj.root).state["cuts"][stem]["file"]).unlink()
    assert location(s, b) == b + "o/"
    assert next(t for t in get_json(s, b + "api/project")["tabs"] if t["key"] == stem)["missing"] is True
    with pytest.raises(urllib.error.HTTPError) as e:
        get(s, saved["tab"])
    assert e.value.code == 500


def test_version_markers_are_copied_on_first_open_not_on_summary(srv, proj):
    from beatcut.cutter import time_map
    from beatcut.markers import state_path

    s, b = srv
    saved = _cut_and_save(s, b)
    stem = next(iter(Project.open(proj.root).state["cuts"]))
    get_json(s, b + "api/project")
    get(s, b + "o/")  # 元の曲のタブの見出しにも版の本数が出る
    assert not state_path(proj, stem).exists()
    post(s, b + "o/api/markers", {"interval": "bar", "align": "attack", "lead": 1.0, "excluded": [], "picks": [3.0]})
    assert not state_path(proj, stem).exists()
    get(s, saved["tab"])
    m = time_map(Project.open(proj.root), stem)[4]
    assert m(3.0) is not None and load_state(proj, stem).picks == [m(3.0)]


def _range(s, b, value):
    req = urllib.request.Request(_url(s, b + "o/audio"), headers={"Range": value})
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, r.headers.get("Content-Range"), r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("Content-Range"), e.read()


def test_range_requests(srv, proj):
    s, b = srv
    size = proj.song.stat().st_size
    whole = proj.song.read_bytes()
    assert _range(s, b, "bytes=0-3") == (206, f"bytes 0-3/{size}", whole[:4])
    assert _range(s, b, "bytes=10-") == (206, f"bytes 10-{size - 1}/{size}", whole[10:])
    assert _range(s, b, "bytes=-4") == (206, f"bytes {size - 4}-{size - 1}/{size}", whole[-4:])
    assert _range(s, b, f"bytes=5-{size * 10}") == (206, f"bytes 5-{size - 1}/{size}", whole[5:])  # 終わりを詰める
    for bad in ("bytes=abc", "bytes=-", "bytes=-0", "items=0-1", "bytes=0-1,4-5", f"bytes={size}-", "bytes=9-3"):
        assert _range(s, b, bad) == (416, f"bytes */{size}", b""), bad


MK = {"interval": "bar", "align": "attack", "lead": 1.0, "excluded": []}


def test_older_autosave_arriving_late_is_ignored(srv, proj):
    s, b = srv
    # 同じ画面の新しい保存（番号 2）の後に、古い保存（番号 1）が届いても書かない
    post(s, b + "api/edit", dict(CUT, remove=["4-8"], _page="a", _seq=2))
    assert post(s, b + "api/edit", dict(CUT, remove=["1-2"], _page="a", _seq=1))["stale"] is True
    post(s, b + "o/api/markers", dict(MK, picks=[2.0], _page="a", _seq=4))
    assert post(s, b + "o/api/markers", dict(MK, picks=[1.0], _page="a", _seq=3)) == {"stale": True}
    post(s, b + "o/api/view", {"span": 8, "_page": "a", "_seq": 6})
    post(s, b + "o/api/view", {"span": 4, "_page": "a", "_seq": 5})
    st = Project.open(proj.root).state
    assert st["edit"]["remove"] == ["4-8"] and st["view"][""] == {"span": 8}  # 順番の印は保存しない
    assert load_state(proj, "").picks == [2.0]


def test_autosave_from_another_page_still_applies(srv, proj):
    s, b = srv
    post(s, b + "api/edit", dict(CUT, remove=["4-8"], _page="a", _seq=9))
    post(s, b + "api/edit", dict(CUT, remove=["1-2"], _page="b", _seq=1))  # 開き直した画面は番号が 1 から
    post(s, b + "o/api/markers", dict(MK, picks=[2.0], _page="a", _seq=9))
    post(s, b + "o/api/markers", dict(MK, picks=[1.0], _page="b", _seq=1))
    assert Project.open(proj.root).state["edit"]["remove"] == ["1-2"]
    assert load_state(proj, "").picks == [1.0]
    # 前の画面の古い保存が後から届いても、前の画面の中で古ければ書かない
    post(s, b + "api/edit", dict(CUT, remove=["6-7"], _page="a", _seq=8))
    assert Project.open(proj.root).state["edit"]["remove"] == ["1-2"]


def test_deleted_preview_audio_is_restored_by_making_it_again(srv, proj):
    s, b = srv
    r = post(s, b + "api/cut", CUT)
    f = proj.previews_dir / f"{r['id']}.flac"
    data = f.read_bytes()
    f.unlink()
    with pytest.raises(urllib.error.HTTPError) as e:
        get(s, r["url"], raw=True)
    assert e.value.code == 404 and "previews/" in e.value.read().decode()
    assert "previews/" in post(s, b + "api/save", {"id": r["id"]}, code=400)["error"]
    assert post(s, b + "api/cut", CUT) == {"same": r["id"]}
    assert f.read_bytes() == data and get(s, r["url"], raw=True) == data
    assert post(s, b + "api/save", {"id": r["id"]})["written"] is True


# 複数のプロジェクト ----------------------------------------------------------------------

def test_two_projects_autosave_do_not_mix(base, tmp_path):
    import shutil

    roots = []
    for name in ("a", "b"):
        root = tmp_path / name / base.root.name
        shutil.copytree(base.root, root)
        roots.append(root)
    s, b1 = start(Project.open(roots[0]))
    try:
        b2 = s.hub.open(Project.open(roots[1]), "").removesuffix("o/")
        assert b1 != b2 and b1.startswith("/p/") and b2.startswith("/p/")
        post(s, b1 + "api/edit", dict(CUT, remove=["1-2"], _page="x", _seq=5))
        post(s, b2 + "api/edit", dict(CUT, remove=["3-4"], _page="x", _seq=1))  # 別のプロジェクトの番号とは比べない
        post(s, b1 + "o/api/markers", dict(MK, picks=[1.0]))
        post(s, b2 + "o/api/markers", dict(MK, picks=[2.0]))
        assert Project.open(roots[0]).state["edit"]["remove"] == ["1-2"]
        assert Project.open(roots[1]).state["edit"]["remove"] == ["3-4"]
        assert load_state(Project.open(roots[0]), "").picks == [1.0]
        assert load_state(Project.open(roots[1]), "").picks == [2.0]
        assert get_json(s, b1 + "api/project")["edit"]["remove"] == ["1-2"]
        assert get_json(s, b2 + "api/project")["edit"]["remove"] == ["3-4"]
        assert s.hub.last == b2.split("/")[2]  # 最後に開いたプロジェクト
    finally:
        stop(s)


def test_reopen_keeps_same_app(proj):
    hub = Hub(Registry())
    url = hub.open(proj, "")
    pid = url.split("/")[2]
    app = hub.app(pid)
    assert hub.app(pid) is app
    assert hub.open(Project.open(proj.root), "") == url
    assert hub.app(pid) is app
    assert Hub(Registry()).app(pid).project.root == proj.root  # 登録簿から解く


def test_all_urls_are_prefixed(srv, proj):
    s, b = srv
    r = post(s, b + "api/cut", CUT)
    assert r["url"].startswith(b)
    saved = post(s, b + "api/save", {"id": r["id"]})
    assert saved["tab"].startswith(b)
    summary = get_json(s, b + "api/project")
    assert all(t["url"].startswith(b) for t in summary["tabs"]) and len(summary["tabs"]) == 2
    assert all(c["url"].startswith(b) for c in summary["previews"])
    assert location(s, b).startswith(b)
    page = PAGE.read_text(encoding="utf-8")
    for absolute in ("'/api/", "'/preview/", "'/o/"):
        assert absolute not in page


def test_unknown_id_404(srv):
    s, _ = srv
    for path in ("/p/nope/", "/p/nope/o/", "/p/nope/api/project", "/nope"):
        with pytest.raises(urllib.error.HTTPError) as e:
            get(s, path)
        assert e.value.code == 404
    for path in ("/p/nope/api/edit", "/api/edit"):
        req = urllib.request.Request(_url(s, path), data=json.dumps(CUT).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req)
        assert e.value.code == 404


# 開始画面と、開く・解析の API ------------------------------------------------------------
FAKE = str(Path(__file__).resolve().parent / "fake_worker.py")


class CountingQueue(JobQueue):
    """入れた作業を数える待ち行列。作業プロセスは偽物（mode["cmd"] で振る舞いを選ぶ）."""

    def __init__(self, tmp_path, mode="fail"):
        self.mode = {"cmd": mode}
        self.submits = []
        self.gate = tmp_path / "gate"
        super().__init__(command=self._command, workers_dir=tmp_path / "workers")

    def _command(self, kind, root, model):
        if self.mode["cmd"] == "gate":
            return [sys.executable, FAKE, "gate", str(self.gate), "structure"]
        if self.mode["cmd"] == "sixstems":
            return [sys.executable, FAKE, "sixstems", str(root)]
        return [sys.executable, FAKE, "fail"]

    def submit(self, kind, root, model=None):
        self.submits.append((kind, root))
        return super().submit(kind, root, model)


class Recorder:
    """呼ばれたら記録するだけの偽物（ピッカーと待ち行列）."""

    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        return lambda *a, **k: self.calls.append(name)

    def __call__(self, *a, **k):
        self.calls.append("call")


def _until(pred, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(0.02)
    return pred()


@pytest.fixture
def queue(tmp_path):
    q = CountingQueue(tmp_path)
    yield q
    q.stop(timeout=1.0)


def start_with(project, jobs):
    """待ち行列つきのサーバー。（サーバー, プロジェクトの id）を返す."""
    hub = Hub(Registry(), jobs=jobs)
    s = make_server(0, hub, jobs=jobs)
    pid = hub.open(project, "").split("/")[2]
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s, pid


def get_code(s, path):
    try:
        with urllib.request.urlopen(_url(s, path)) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def status_data(html):
    return json.loads(re.search(r"const D=(.*?);\n", html).group(1))


def test_open_by_id_with_tab(proj, queue):
    s, pid = start_with(proj, queue)
    try:
        b = f"/p/{pid}/"
        saved = _cut_and_save(s, b)
        stem = unquote(saved["tab"].removeprefix(b + "v/").strip("/"))
        r = post(s, "/api/open", {"id": pid, "tab": stem})
        assert r["id"] == pid and r["url"] == saved["tab"]
        assert r["analysis"] == {"status": "ready", "stage": None, "error": None}
        get(s, saved["tab"])  # 最後に見たタブになる
        assert post(s, "/api/open", {"id": pid})["url"] == saved["tab"]
        assert post(s, "/api/open", {"id": pid, "tab": "nope"})["url"] == b + "o/"
        assert post(s, "/api/open", {"id": "nope"}, code=404)["error"]
        assert queue.submits == []
    finally:
        stop(s)


def test_open_moved_project_404_server_alive(base, tmp_path, queue):
    import shutil

    roots = [tmp_path / n / base.root.name for n in ("a", "b")]
    for r in roots:
        shutil.copytree(base.root, r)
    s, pid_a = start_with(Project.open(roots[0]), queue)  # App を作り済みのもの
    try:
        pid_b = Registry().record(roots[1])  # まだ App の無いもの
        shutil.move(str(roots[0]), str(tmp_path / "moved_a"))
        shutil.rmtree(roots[1])
        for pid in (pid_a, pid_b):
            for path in (f"/p/{pid}/", f"/p/{pid}/o/", f"/p/{pid}/api/project"):
                code, body = get_code(s, path)
                assert code == 404 and "見つかりません" in body, (path, code, body)
            assert "見つかりません" in post(s, "/api/open", {"id": pid}, code=404)["error"]
            assert "見つかりません" in post(s, "/api/analyze", {"id": pid}, code=404)["error"]
            assert "見つかりません" in post(s, f"/p/{pid}/api/edit", CUT, code=404)["error"]
        assert get_code(s, "/")[0] == 200
        assert get_json(s, "/api/status")["service"] == "beatcut"
        assert queue.submits == []
    finally:
        stop(s)


def test_recent_marks_missing(base, tmp_path, queue):
    import shutil

    roots = [tmp_path / n / base.root.name for n in ("a", "b")]
    for r in roots:
        shutil.copytree(base.root, r)
    s, pid_a = start_with(Project.open(roots[0]), queue)
    try:
        pid_b = s.hub.open(Project.open(roots[1]), "").split("/")[2]
        shutil.rmtree(roots[0])
        recent = get_json(s, "/api/recent")["projects"]
        assert [(p["id"], p["exists"]) for p in recent] == [(pid_b, True), (pid_a, False)]
        assert post(s, "/api/recent/hide", {"id": pid_a}) == {"ok": True}
        assert [p["id"] for p in get_json(s, "/api/recent")["projects"]] == [pid_b]
    finally:
        stop(s)


def test_get_never_enqueues(proj, queue):
    (proj.analysis_dir / "analysis.json").unlink()
    s, pid = start_with(proj, queue)
    try:
        b = f"/p/{pid}/"
        assert location(s, b) == b + "o/"
        code, html = get_code(s, b + "o/")
        assert code == 200 and status_data(html)["analysis"]["status"] == "missing"
        for path in ("/", "/api/status", "/api/recent"):
            get(s, path)
        assert queue.state(proj.root.resolve()) is None and queue.submits == []
        r = post(s, "/api/open", {"id": pid})  # 開くと入れる
        assert r["analysis"]["status"] in ("queued", "running", "failed")
        assert queue.submits == [("analyze", proj.root.resolve())]
    finally:
        stop(s)


def test_analyze_retry_only_when_failed_or_missing(proj, queue):
    s, pid = start_with(proj, queue)
    try:
        assert post(s, "/api/analyze", {"id": pid})["analysis"]["status"] == "ready"
        assert queue.submits == []
        (proj.analysis_dir / "analysis.json").unlink()
        assert post(s, "/api/analyze", {"id": pid})["analysis"]["status"] in ("queued", "running", "failed")
        assert len(queue.submits) == 1
        assert _until(lambda: s.hub.analysis_state(pid)["status"] == "failed")
        st = s.hub.analysis_state(pid)
        assert "行 29" in st["error"]
        html = get(s, f"/p/{pid}/o/")
        assert status_data(html)["analysis"]["status"] == "failed"
        jobs = get_json(s, "/api/status")["jobs"]
        assert [(j["id"], j["kind"], j["status"]) for j in jobs] == [(pid, "analyze", "failed")]
        queue.mode["cmd"] = "gate"
        post(s, "/api/analyze", {"id": pid})
        assert len(queue.submits) == 2
        assert _until(lambda: s.hub.analysis_state(pid) == {"status": "running", "stage": "structure", "error": None})
        assert post(s, "/api/analyze", {"id": pid})["analysis"]["status"] == "running"
        assert post(s, "/api/open", {"id": pid})["analysis"]["status"] == "running"
        assert len(queue.submits) == 2
        queue.gate.touch()
        assert _until(lambda: s.hub.analysis_state(pid)["status"] == "missing")  # 偽物は解析を書かない
    finally:
        stop(s)


def test_frozen_error_shows_message_no_retry(proj, queue):
    rel = json.loads((proj.analysis_dir / "analysis.json").read_text(encoding="utf-8"))["files"][0]["path"]
    (proj.root / rel).unlink()
    s, pid = start_with(proj, queue)
    try:
        st = s.hub.analysis_state(pid)
        assert st["status"] == "frozen_error" and rel in st["error"] and "analysis.json を消して" in st["error"]
        code, html = get_code(s, f"/p/{pid}/o/")
        assert code == 200 and status_data(html)["analysis"] == st
        assert post(s, "/api/analyze", {"id": pid}, code=400)["error"] == st["error"]
        assert post(s, "/api/open", {"id": pid})["analysis"] == st
        assert queue.submits == []
    finally:
        stop(s)


def test_status_identity(proj, queue):
    s, _ = start_with(proj, queue)
    try:
        st = get_json(s, "/api/status")
        assert st["service"] == "beatcut" and st["api"] == 1 and st["picking"] is False
        assert re.fullmatch(r"[0-9a-f]{32}", st["instance"])
        assert get_json(s, "/api/status")["instance"] == st["instance"]
        assert st["jobs"] == []
    finally:
        stop(s)


def test_rejects_foreign_requests(proj):
    jobs, picker = Recorder(), Recorder()
    hub = Hub(Registry(), jobs=jobs)
    s = make_server(0, hub, jobs=jobs, picker=picker)
    pid = hub.open(proj, "").split("/")[2]
    threading.Thread(target=s.serve_forever, daemon=True).start()
    port = s.server_address[1]
    ok_origin = f"http://127.0.0.1:{port}"
    body = json.dumps({"id": pid, "kind": "song"}).encode()
    try:
        cases = [
            ("GET", "/", {"Host": "evil.example"}),
            ("GET", "/api/status", {"Host": "evil.example"}),
            ("GET", f"/p/{pid}/o/", {"Host": f"evil.example:{port}"}),
        ]
        for path in ("/api/pick", "/api/open", "/api/analyze", "/api/recent/hide", f"/p/{pid}/v/x/api/markers",
                     f"/p/{pid}/o/api/markers"):
            cases += [
                ("POST", path, {"Content-Type": "application/json", "Host": "evil.example"}),
                ("POST", path, {"Content-Type": "application/json", "Origin": "null"}),
                ("POST", path, {"Content-Type": "application/json", "Origin": "http://evil.example"}),
                ("POST", path, {"Content-Type": "text/plain", "Origin": ok_origin}),
            ]
        for method, path, headers in cases:
            req = urllib.request.Request(_url(s, path), data=body if method == "POST" else None, method=method,
                                         headers=headers)
            with pytest.raises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(req)
            assert e.value.code == 403, (method, path, headers)
        req = urllib.request.Request(_url(s, "/api/open"), method="OPTIONS", headers={"Origin": "http://evil.example"})
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req)
        assert e.value.code in (403, 405, 501)
        assert jobs.calls == [] and picker.calls == []
        assert Registry().recent()[0]["id"] == pid  # 一覧から外れていない
    finally:
        stop(s)


def _embedded_data(page):
    m = re.search(r"const D=(.*?);\n", page)
    assert m, page[:200]
    return m.group(1)


def test_embedded_data_has_no_raw_lt(proj, tmp_path):
    # フォルダの名前に <!--<script> があっても、埋め込んだデータの中に < をそのまま出さない
    odd = "a<!--<script>"
    ready = Project.open(Path(shutil.copytree(proj.root, tmp_path / f"{odd}.beatcut")))
    song = tmp_path / "x" / f"{odd}.flac"
    song.parent.mkdir()
    shutil.copyfile(proj.song, song)
    bare = Project.create(song)  # 解析の無いプロジェクト（解析の状態の画面）
    for p in (ready, bare):
        s, pid = start_with(p, None)
        try:
            code, page = get_code(s, f"/p/{pid}/o/")
            assert code == 200
            data = _embedded_data(page)
            assert "<" not in data
            assert odd in json.dumps(json.loads(data), ensure_ascii=False)  # 読み戻すと元の名前
        finally:
            stop(s)


def test_start_page_escapes(srv):
    s, _ = srv
    code, html = get_code(s, "/")
    assert code == 200 and "/api/recent" in html and "textContent" in html
    assert "innerHTML" not in html and "insertAdjacentHTML" not in html and "document.write" not in html
    assert "プロジェクト一覧へ" in PAGE.read_text(encoding="utf-8")


def test_favicon_is_served_and_linked(srv, tmp_path):
    s, _ = srv
    with urllib.request.urlopen(_url(s, "/favicon.svg")) as r:
        assert r.status == 200 and r.headers["Content-Type"] == "image/svg+xml"
        assert r.read().startswith(b"<svg")
    link = '<link rel="icon" href="/favicon.svg" type="image/svg+xml">'
    assert link in get(s, "/")  # 開始画面
    assert link in PAGE.read_text(encoding="utf-8")  # プロジェクトの画面
    assert link in server.STATUS_PAGE and link in server._gone_page("x")  # 解析の状態・見つからない画面


class FakePicker(Picker):
    """決めた結果を返す偽のピッカー。gate があれば開くまで待つ."""

    def __init__(self, result=None, available=True, gate=None):
        super().__init__()
        self.result, self.available, self.gate = result, available, gate
        self.kinds = []

    def _pick(self, kind):
        self.kinds.append(kind)
        if self.gate is not None:
            self.gate.wait(10)
        return self.result


def start_with_picker(picker):
    hub = Hub(Registry())
    s = make_server(0, hub, picker=picker)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s


def test_pick_endpoint_opens_and_cancels(proj):
    picker = FakePicker(proj.root)
    s = start_with_picker(picker)
    try:
        st = get_json(s, "/api/status")
        assert st["picker"] is True and st["picking"] is False
        r = post(s, "/api/pick", {"kind": "project"})
        assert r["url"].startswith("/p/") and r["analysis"]["status"] == "ready"
        picker.result = None
        assert post(s, "/api/pick", {"kind": "song"}) == {"cancelled": True}
        assert picker.kinds == ["project", "song"]
        assert post(s, "/api/pick", {"kind": "other"}, code=400)["error"]
        assert post(s, "/api/pick", {}, code=400)["error"]
        picker.result = proj.root / "nope"
        assert post(s, "/api/pick", {"kind": "project"}, code=400)["error"]
    finally:
        stop(s)


def test_pick_project_whose_last_version_file_is_gone_opens_the_song(proj):
    def record(s):
        s.setdefault("cuts", {})["x"] = {"file": "cuts/x.wav"}  # 記録はあるがファイルは消えた
        s["last_tab"] = "x"
    proj.update(record)
    s = start_with_picker(FakePicker(proj.root))
    try:
        assert post(s, "/api/pick", {"kind": "project"})["url"].endswith("/o/")
    finally:
        stop(s)


def test_pick_refuses_the_wrong_kind_of_path(proj, tmp_path):
    folder = tmp_path / "素材"
    folder.mkdir()
    song = tmp_path / proj.state["song"]
    shutil.copyfile(proj.song, song)  # 曲はプロジェクトの隣に置く（中身が同じなのでそのプロジェクトを開く）
    picker = FakePicker(folder)
    s = start_with_picker(picker)
    try:
        before = sorted(tmp_path.iterdir())
        assert "プロジェクト" in post(s, "/api/pick", {"kind": "project"}, code=400)["error"]
        assert "曲" in post(s, "/api/pick", {"kind": "song"}, code=400)["error"]
        picker.result = song
        assert "プロジェクト" in post(s, "/api/pick", {"kind": "project"}, code=400)["error"]
        assert sorted(tmp_path.iterdir()) == before  # 何も作らない
        picker.result = proj.root
        assert "曲" in post(s, "/api/pick", {"kind": "song"}, code=400)["error"]
        picker.result = proj.root / "cuts"
        (proj.root / "cuts").mkdir(exist_ok=True)
        assert post(s, "/api/pick", {"kind": "project"})["url"].startswith("/p/")
        picker.result = song
        assert post(s, "/api/pick", {"kind": "song"})["url"].startswith("/p/")
    finally:
        stop(s)


def test_pick_busy_409(proj):
    gate = threading.Event()
    picker = FakePicker(None, gate=gate)
    s = start_with_picker(picker)
    try:
        t = threading.Thread(target=lambda: post(s, "/api/pick", {"kind": "song"}), daemon=True)
        t.start()
        assert _until(lambda: get_json(s, "/api/status")["picking"] is True)
        assert post(s, "/api/pick", {"kind": "song"}, code=409)["error"] == "選択中です"
    finally:
        gate.set()
        stop(s)


def test_pick_unavailable_400(proj):
    for picker in (None, FakePicker(available=False)):
        s = start_with_picker(picker)
        try:
            st = get_json(s, "/api/status")
            assert st["picker"] is False and st["picking"] is False
            assert "ダイアログを出せません" in post(s, "/api/pick", {"kind": "song"}, code=400)["error"]
        finally:
            stop(s)


# プレビューの追加の分離 ------------------------------------------------------------------
GUITAR = dict(CUT, mute=["guitar:8-10"])


def test_cut_with_guitar_mute_waits_for_stems_job(proj, tmp_path):
    q = CountingQueue(tmp_path, "sixstems")
    s, pid = start_with(proj, q)
    try:
        r = post(s, f"/p/{pid}/api/cut", GUITAR)
        assert "id" in r
        assert [k for k, _ in q.submits] == ["stems"]
        assert q.state(proj.root.resolve())["kind"] == "stems"
        assert q.state(proj.root.resolve())["status"] == "done"
        assert post(s, f"/p/{pid}/api/cut", GUITAR) == {"same": r["id"]}
        assert [k for k, _ in q.submits] == ["stems"]  # 分離音がそろったので入れ直さない
    finally:
        stop(s)
        q.stop(timeout=1.0)


def test_cut_stems_job_failure_reports(proj, queue):
    s, pid = start_with(proj, queue)
    try:
        r = post(s, f"/p/{pid}/api/cut", GUITAR, code=400)
        assert r["error"] == "分離に失敗しました: 行 29"
    finally:
        stop(s)


def test_cut_needing_stems_without_queue_reports(proj):
    s, b = start(proj)
    try:
        r = post(s, b + "api/cut", GUITAR, code=400)
        assert "このサーバーでは分離できません" in r["error"]
    finally:
        stop(s)


def test_cut_with_htdemucs_mute_does_not_enqueue(proj, queue):
    s, pid = start_with(proj, queue)
    try:
        post(s, f"/p/{pid}/api/cut", dict(CUT, mute=["drums:8-10"]))
        assert queue.submits == []
    finally:
        stop(s)


def test_server_does_not_import_torch(srv):
    s, b = srv
    post(s, b + "api/cut", CUT)
    assert "torch" not in sys.modules
