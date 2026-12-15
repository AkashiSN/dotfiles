import importlib.machinery
import importlib.util
import json
import os
import re
import select
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

import fixture

ENTRY = Path(__file__).resolve().parents[2] / "dot_local" / "bin" / "executable_beatcut"


def _entry():
    loader = importlib.machinery.SourceFileLoader("beatcut_entry", str(ENTRY))
    spec = importlib.util.spec_from_loader("beatcut_entry", loader)
    m = importlib.util.module_from_spec(spec)
    loader.exec_module(m)
    return m


@pytest.fixture
def m():
    return _entry()


@pytest.fixture(autouse=True)
def no_real_default_port(monkeypatch):
    """既定のポート 8765 は見に行かない（手元で動いているサーバーにテストが左右されない）."""
    from beatcut import client

    real = client.probe
    monkeypatch.setattr(client, "probe", lambda port, *a, **k: ("none", None) if port == 8765 else real(port, *a, **k))


@pytest.fixture
def proj(tmp_path):
    return fixture.make_project(tmp_path / "w", seconds=40.0)


@pytest.fixture
def song(proj):
    """元の曲（プロジェクトの隣に置いた、コピー元のファイル）."""
    return proj.root.parent / proj.state["song"]


def _cuts(p):
    return sorted(f.name for f in p.cuts_dir.glob("*.wav")) if p.cuts_dir.exists() else []


def test_cut_twice_writes_once(m, proj, song, capsys):
    m.main(["cut", str(song), "--remove", "8-12"])
    assert "同じ中身のファイルがあるので書き出さなかった" not in capsys.readouterr().out
    m.main(["cut", str(song), "--remove", "8-12"])
    assert "同じ中身のファイルがあるので書き出さなかった" in capsys.readouterr().out
    assert len(_cuts(proj)) == 1
    assert len(proj.snapshot()["cuts"]) == 1
    assert proj.snapshot()["edit"]["remove"] == []  # CLI の cut は画面の編集の入力を変えない


def test_cut_name_does_not_depend_on_range_spelling(m, proj, song):
    m.main(["cut", str(song), "--remove", "8-16"])
    m.main(["cut", str(song), "--remove", "12-16", "--remove", "8-12"])
    assert len(_cuts(proj)) == 1


def test_default_name_normalizes_ranges():
    from beatcut.cutter import default_name

    assert default_name("曲", ["12-16", "8-12"]) == default_name("曲", ["8-16"]) == "曲_削除8-16"
    assert default_name("曲", ["40.50-48.0"]) == "曲_削除40.5-48"


def test_cut_of_a_saved_version_is_refused(m, proj, song):
    m.main(["cut", str(song), "--remove", "8-12"])
    ver = proj.cuts_dir / _cuts(proj)[0]
    with pytest.raises(SystemExit) as e:
        m.main(["cut", str(ver), "--remove", "4-6"])
    assert "元の曲" in str(e.value)
    assert len(_cuts(proj)) == 1


def test_cut_of_project_dir_cuts_the_original(m, proj):
    m.main(["cut", str(proj.root), "--remove", "8-12"])
    assert len(_cuts(proj)) == 1


def test_cut_output_is_saved_and_copied(m, proj, song, tmp_path):
    out = tmp_path / "x.wav"
    m.main(["cut", str(song), "--remove", "8-12", "-o", str(out)])
    saved = proj.cuts_dir / _cuts(proj)[0]
    assert out.is_file() and out.read_bytes() == saved.read_bytes()
    assert saved.stem in proj.snapshot()["cuts"]


def test_cut_output_dir(m, proj, song, tmp_path):
    d = tmp_path / "out"
    d.mkdir()
    m.main(["cut", str(song), "--remove", "8-12", "-o", str(d)])
    assert (d / _cuts(proj)[0]).is_file()


def test_cut_report(m, proj, song, tmp_path):
    rep = tmp_path / "r.json"
    m.main(["cut", str(song), "--remove", "8-12", "--report", str(rep)])
    assert set(json.loads(rep.read_text())) == {"joins", "kept"}


def test_beats_exports_to_markers(m, proj, song):
    m.main(["cut", str(song), "--remove", "8-12"])
    stem = Path(_cuts(proj)[0]).stem
    m.main(["beats", str(proj.root), "--tab", stem])
    names = sorted(f.name for f in proj.markers_dir.iterdir())
    assert any(n.startswith(f"{stem}_切り替え点_") and n.endswith(".edl") for n in names)
    assert any(n.startswith(f"{stem}_切り替え点_") and n.endswith(".csv") for n in names)


def test_beats_with_nothing_still_replaces_previous_export(m, proj, song):
    from beatcut.markers import MarkerState, save_state

    m.main(["beats", str(song)])
    first = [f for f in proj.markers_dir.iterdir() if f.suffix == ".edl"]
    assert len(first) == 1 and "切り替え点_0本" not in first[0].name
    save_state(proj, "", MarkerState(interval="none"))
    m.main(["beats", str(song)])
    now = [f for f in proj.markers_dir.iterdir() if f.suffix in (".edl", ".csv")]
    assert sorted(f.suffix for f in now) == [".csv", ".edl"]
    assert all("切り替え点_0本" in f.name for f in now)


def test_beats_unknown_tab(m, proj, song):
    with pytest.raises(SystemExit):
        m.main(["beats", str(song), "--tab", "nope"])


def test_beats_resolve(m, proj, song, monkeypatch, capsys):
    seen = {}

    def fake(p, key, file, data, st, resolve=None):
        seen.update(key=key, file=file)
        return dict(timeline="T", clips=1, markers=3, removed=0, fps=24, failed=0)

    monkeypatch.setattr(m, "apply_resolve", fake)
    m.main(["beats", str(song), "--resolve"])
    assert seen["key"] == "" and seen["file"] == proj.song
    assert "Resolve" in capsys.readouterr().out


def test_open_runs_analysis_and_serves(m, tmp_path, monkeypatch):
    song = tmp_path / "新曲.flac"
    shutil.copyfile(fixture.make_project(tmp_path / "w", seconds=20.0).root.parent / "曲.flac", song)
    calls = {}
    monkeypatch.setattr(m, "run_into", lambda p: calls.setdefault("run", p))
    monkeypatch.setattr(m, "serve", lambda port, project, tab, open_browser: calls.update(
        serve=(project, tab, port, open_browser)))
    m.main([str(song), "--no-open", "-p", "0"])
    p, tab, port, ob = calls["serve"]
    assert calls["run"] is p and tab == "" and port == 0 and ob is False
    assert (tmp_path / "新曲.beatcut" / "project.json").is_file()


def test_open_saved_version_selects_its_tab(m, proj, song, monkeypatch):
    m.main(["cut", str(song), "--remove", "8-12"])
    ver = proj.cuts_dir / _cuts(proj)[0]
    calls = {}
    monkeypatch.setattr(m.client, "probe", lambda port: ("none", None))
    monkeypatch.setattr(m, "serve", lambda port, project, tab, open_browser: calls.update(tab=tab))
    m.main([str(ver), "--no-open"])
    assert calls["tab"] == ver.stem


def test_analyze_prints_sections(m, proj, song, capsys):
    m.main(["analyze", str(song)])
    out = capsys.readouterr().out
    assert "verse" in out and "chorus" in out and "phrases:" in out


def test_removed_options_are_rejected(m, proj, song):
    for opt in (["--every", "bar"], ["--align", "beat"], ["--lead", "1"], ["--color", "Mint"]):
        with pytest.raises(SystemExit):
            m.main(["beats", str(song), *opt])


def _unrecorded(proj):
    proj.cuts_dir.mkdir(exist_ok=True)
    f = proj.cuts_dir / "x.wav"
    f.write_bytes(b"")
    return f


@pytest.mark.parametrize("cmd", [["analyze"], ["open", "--no-open"], ["beats"], ["cut", "--remove", "4-8"]])
def test_unrecorded_version_is_refused(m, proj, monkeypatch, cmd):
    monkeypatch.setattr(m.client, "probe", lambda port: ("none", None))
    monkeypatch.setattr(m, "serve", lambda *a, **k: pytest.fail("served"))
    f = _unrecorded(proj)
    with pytest.raises(SystemExit) as e:
        m.main([cmd[0], str(f), *cmd[1:]])
    assert "記録されていません" in str(e.value)


def test_stale_last_tab_opens_original(m, proj, monkeypatch):
    proj.update(lambda s: s.__setitem__("last_tab", "gone"))
    calls = {}
    monkeypatch.setattr(m.client, "probe", lambda port: ("none", None))
    monkeypatch.setattr(m, "serve", lambda port, project, tab, open_browser: calls.update(tab=tab))
    m.main([str(proj.root), "--no-open"])
    assert calls["tab"] == ""
    m.main(["analyze", str(proj.root)])


def test_cut_output_pointing_at_the_saved_file(m, proj, song, capsys):
    m.main(["cut", str(song), "--remove", "8-12"])
    with pytest.raises(SystemExit) as e:
        m.main(["cut", str(song), "--remove", "8-12", "-o", str(proj.cuts_dir)])
    assert "保存したファイルそのもの" in str(e.value.code)


def test_cut_output_unwritable(m, proj, song, tmp_path):
    f = tmp_path / "file"
    f.write_text("x")
    with pytest.raises(SystemExit) as e:
        m.main(["cut", str(song), "--remove", "8-12", "-o", str(f / "sub" / "x.wav")])
    msg = str(e.value.code)
    assert "へ書けませんでした" in msg and "保存は済んでいます" in msg
    assert _cuts(proj)


def _csv_rows(proj):
    csv = next(proj.markers_dir.glob("*.csv"))
    return csv.name, csv.read_text(encoding="utf-8").splitlines()[1:]


def test_beats_defaults_to_view_state_of_the_tab(m, proj, song):
    from beatcut.markers import _parse_tc, _tc

    fps = 30000 / 1001
    proj.update(lambda s: s.setdefault("view", {}).__setitem__(
        "", {"fps": "29.97", "start": "01:00:30:00", "offset": 0.5}))
    m.main(["beats", str(song)])
    name, rows = _csv_rows(proj)
    assert name.endswith("_29.97fps.csv")
    fr, _, tc = rows[0].split(",")
    assert tc == _tc(_parse_tc("01:00:30:00", fps) - round(0.5 * fps) + int(fr), fps)
    m.main(["beats", str(song), "--fps", "25", "--start", "01:00:00:00", "--offset", "0"])  # 指定すればそちら
    name, rows = _csv_rows(proj)
    fr, _, tc = rows[0].split(",")
    assert name.endswith("_25fps.csv") and tc == _tc(_parse_tc("01:00:00:00", 25) + int(fr), 25)


def test_beats_without_view_state_uses_fixed_defaults(m, proj, song):
    m.main(["beats", str(song)])
    name, _ = _csv_rows(proj)
    assert name.endswith("_23.976fps.csv")


def test_analyze_progress_prints_json_lines(m, proj, song, capfd):
    m.main(["analyze", str(song), "--progress"])
    out = capfd.readouterr().out
    assert all(isinstance(json.loads(line), dict) for line in out.splitlines())  # 一覧は出さない


def test_analyze_progress_emits_stages(m, proj, song, capfd, monkeypatch):
    from beatcut import analysis

    (proj.analysis_dir / "analysis.json").unlink()
    d = dict(bpm=120.0, beats=[0.0], beat_positions=[1], attacks=[0.0], downbeats=[0.0, 2.0],
             bars=[dict(bar=0, start=0.0, end=2.0, vox=0.0)], sections=[], phrases=[], hits=[], duration=20.0)

    def fake(p, on_stage=None):
        on_stage("structure")
        on_stage("hits")
        return d

    monkeypatch.setattr(analysis, "_compute_analysis_json", fake)
    m.main(["analyze", str(song), "--progress"])
    keys = [json.loads(line)["stage"] for line in capfd.readouterr().out.splitlines()]
    assert keys == list(analysis.STAGES)


def test_analyze_progress_stdout_is_json_only_despite_noisy_children(proj, song, tmp_path):
    import subprocess
    import sys

    (proj.analysis_dir / "analysis.json").unlink()
    driver = tmp_path / "driver.py"
    driver.write_text(f"""
import importlib.machinery, importlib.util, subprocess, sys
sys.path.insert(0, {str(ENTRY.parent.parent / "libexec" / "beatcut")!r})
from beatcut import analysis
def sep(project, model):
    print("noise from python")
    subprocess.run([sys.executable, "-c", "print('noise from child')"], check=True)
    import numpy as np, soundfile as sf
    for n in analysis.MODEL_STEMS[model]:
        out = analysis.stem_path(project, model, n)
        out.parent.mkdir(parents=True, exist_ok=True)
        sf.write(str(out), np.zeros((100, 2)), 44100, subtype="PCM_16")
analysis._separate = sep
analysis._compute_analysis_json = lambda p, on_stage=None: (on_stage("structure"), on_stage("hits"), {{
    "bpm": 120.0, "beats": [0.0], "beat_positions": [1], "attacks": [0.0], "downbeats": [0.0, 2.0],
    "bars": [dict(bar=0, start=0.0, end=2.0, vox=0.0)], "sections": [], "phrases": [], "hits": [], "duration": 20.0}})[2]
loader = importlib.machinery.SourceFileLoader("e", {str(ENTRY)!r})
spec = importlib.util.spec_from_loader("e", loader)
m = importlib.util.module_from_spec(spec)
loader.exec_module(m)
m.main(["analyze", {str(song)!r}, "--progress"])
""")
    from beatcut import analysis
    analysis.stem_path(proj, "htdemucs", "bass").unlink()  # 分離が走る状態
    r = subprocess.run([sys.executable, str(driver)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    lines = r.stdout.splitlines()
    assert lines and all("stage" in json.loads(line) for line in lines)
    assert "noise from child" in r.stderr and "noise from python" in r.stderr


def test_analyze_stems_requires_frozen_analysis(m, proj, song):
    (proj.analysis_dir / "analysis.json").unlink()
    with pytest.raises(SystemExit) as e:
        m.main(["analyze", str(song), "--stems", "htdemucs_6s", "--progress"])
    assert "解析" in str(e.value)


def test_analyze_stems_makes_extra_stems(m, proj, song, capfd, monkeypatch):
    import numpy as np
    import soundfile as sf
    from beatcut import analysis

    def sep(p, model):
        for n in analysis.MODEL_STEMS[model]:
            out = analysis.stem_path(p, model, n)
            out.parent.mkdir(parents=True, exist_ok=True)
            sf.write(str(out), np.zeros((100, 2)), 44100, subtype="PCM_16")

    monkeypatch.setattr(analysis, "_separate", sep)
    m.main(["analyze", str(song), "--stems", "htdemucs_6s", "--progress"])
    lines = [json.loads(line) for line in capfd.readouterr().out.splitlines()]
    assert lines == [{"stage": "stems"}]
    assert analysis.stems_ready(proj, "htdemucs_6s")


# サーバーの起動と、動いているサーバーへの引き渡し ---------------------------------------

FAKE = str(Path(__file__).resolve().parent / "fake_worker.py")


def _until(pred, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(0.02)
    return pred()


def _gone(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


@pytest.fixture
def state(tmp_path, monkeypatch):
    d = tmp_path / "state"
    monkeypatch.setenv("BEATCUT_STATE_DIR", str(d))
    return d


@pytest.fixture
def running(state):
    from beatcut.registry import Registry
    from beatcut.server import Hub, make_server

    srv = make_server(0, Hub(Registry()))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    srv.shutdown()
    srv.server_close()


def test_open_hands_off_to_running_server(m, song, proj, running, monkeypatch, capsys):
    monkeypatch.setattr(m, "serve", lambda *a, **k: pytest.fail("新しいサーバーを起こした"))
    monkeypatch.setattr(m, "run_into", lambda *a, **k: pytest.fail("手元で解析した"))
    port = running.server_address[1]
    m.main(["open", str(song), "-p", str(port), "--no-open"])
    url = capsys.readouterr().out.strip()
    match = re.fullmatch(rf"http://127\.0\.0\.1:{port}/p/([^/]+)/o/", url)
    assert match, url
    assert running.hub.app(match.group(1)).project.root == proj.root.resolve()
    assert running.hub.last == match.group(1)


def test_open_refuses_a_port_used_by_something_else(m, song, state, monkeypatch):
    import http.server

    monkeypatch.setattr(m, "serve", lambda *a, **k: pytest.fail("新しいサーバーを起こした"))
    other = http.server.ThreadingHTTPServer(("127.0.0.1", 0), http.server.BaseHTTPRequestHandler)
    threading.Thread(target=other.serve_forever, daemon=True).start()
    try:
        with pytest.raises(SystemExit) as e:
            m.main(["open", str(song), "-p", str(other.server_address[1]), "--no-open"])
    finally:
        other.shutdown()
        other.server_close()
    assert "beatcut ではない" in str(e.value.code)


def _spawn_serve(state, *args):
    env = dict(os.environ, BEATCUT_STATE_DIR=str(state))
    return subprocess.Popen([sys.executable, str(ENTRY), "serve", *args], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, text=True)


def _listening_port(proc):
    for line in proc.stderr:
        if found := re.search(r"http://127\.0\.0\.1:(\d+)/", line):
            return int(found.group(1))
    pytest.fail("待ち受けの行が出ませんでした")


def test_serve_app_mode_exits_on_stdin_eof(state):
    from beatcut.client import probe

    proc = _spawn_serve(state, "--app", "-p", "0")
    try:
        port = _listening_port(proc)
        kind, st = probe(port)
        assert kind == "beatcut"
        # 待ち受けたら、/api/status と同じ名乗りを標準出力の最初の行で知らせる
        assert select.select([proc.stdout], [], [], 5)[0], "ready の行が出ませんでした"
        assert json.loads(proc.stdout.readline()) == {"op": "ready", "instance": st["instance"]}
        proc.stdin.close()
        assert proc.wait(timeout=5) == 0
        assert proc.stdout.read() == ""  # 標準出力はアプリとのやり取りだけ
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def test_serve_sigterm_stops_workers(state, tmp_path):
    from beatcut.jobs import JobQueue
    from beatcut.registry import Registry
    from beatcut.server import Hub, make_server, serve_until_stopped

    pidfile = tmp_path / "pid"
    workers = tmp_path / "workers"
    q = JobQueue(command=lambda kind, root, model: [sys.executable, FAKE, "hang", str(pidfile)],
                 workers_dir=workers)
    srv = make_server(0, Hub(Registry(), jobs=q))
    job = q.submit("analyze", tmp_path / "a.beatcut")

    def kill_when_running():
        if _until(pidfile.exists):
            os.kill(os.getpid(), signal.SIGTERM)

    threading.Thread(target=kill_when_running, daemon=True).start()
    serve_until_stopped(srv, threading.Event())
    assert pidfile.exists()
    grandchild = int(pidfile.read_text())
    assert _until(lambda: _gone(grandchild))
    assert job.status == "failed"
    assert list(workers.iterdir()) == []
    with pytest.raises(OSError):
        socket.create_connection(srv.server_address, timeout=1).close()


def test_open_refuses_a_silent_port(m, song, monkeypatch):
    monkeypatch.setattr(m, "serve", lambda *a, **k: pytest.fail("新しいサーバーを起こした"))
    monkeypatch.setattr(m.client, "probe", lambda port: ("busy", None))
    with pytest.raises(SystemExit) as e:
        m.main(["open", str(song), "-p", "8790", "--no-open"])
    assert "応答しません" in str(e.value.code)


def test_serve_app_mode_exits_cleanly_on_sigterm(state):
    # 標準入力を開いたまま（アプリが動いている）で SIGTERM を受けても、終了コード 0 で終わる
    proc = _spawn_serve(state, "--app", "-p", "0")
    try:
        _listening_port(proc)
        assert select.select([proc.stdout], [], [], 5)[0], "ready の行が出ませんでした"
        assert json.loads(proc.stdout.readline())["op"] == "ready"
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=10) == 0
        assert "Fatal Python error" not in proc.stderr.read()
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def test_serve_returns_on_sigterm(state, monkeypatch):
    from beatcut import server

    made = []
    real = server.make_server

    def make(*a, **k):
        srv = real(*a, **k)
        made.append(srv)
        return srv

    monkeypatch.setattr(server, "make_server", make)

    def kill_when_listening():
        if _until(lambda: made):
            os.kill(os.getpid(), signal.SIGTERM)

    threading.Thread(target=kill_when_listening, daemon=True).start()
    server.serve(0, open_browser=False)
    with pytest.raises(OSError):
        socket.create_connection(made[0].server_address, timeout=1).close()
    assert [f for f in (state / "workers").iterdir()] == []


def _serve_in_use(*a, **k):
    import errno

    raise OSError(errno.EADDRINUSE, "Address already in use")


def test_open_hands_off_when_a_server_took_the_port_meanwhile(m, song, proj, monkeypatch):
    # 調べたときは空いていたが、解析している間に beatcut のサーバーがそのポートで動き出した
    answers = iter([("none", None), ("beatcut", {})])
    monkeypatch.setattr(m.client, "probe", lambda port: next(answers))
    monkeypatch.setattr(m, "run_into", lambda p: None)
    monkeypatch.setattr(m, "serve", _serve_in_use)
    handed = []
    monkeypatch.setattr(m, "_hand_off", lambda args: handed.append(args.port))
    m.main(["open", str(song), "-p", "8790", "--no-open"])
    assert handed == [8790]


def test_open_reports_a_port_taken_by_something_else_meanwhile(m, song, proj, monkeypatch):
    answers = iter([("none", None), ("other", None)])
    monkeypatch.setattr(m.client, "probe", lambda port: next(answers))
    monkeypatch.setattr(m, "run_into", lambda p: None)
    monkeypatch.setattr(m, "serve", _serve_in_use)
    monkeypatch.setattr(m, "_hand_off", lambda args: pytest.fail("引き渡した"))
    with pytest.raises(SystemExit) as e:
        m.main(["open", str(song), "-p", "8790", "--no-open"])
    assert "待ち受けられませんでした" in str(e.value.code)


def test_serve_reports_unusable_state_dir(m, state, capsys):
    # 状態のディレクトリに作業の記録を置けないときは、ポートのせいにせず、状態のディレクトリの問題として出す
    state.write_text("ディレクトリではない")
    with pytest.raises(SystemExit) as e:
        m.main(["serve", "-p", "0", "--no-open"])
    msg = str(e.value.code)
    assert "待ち受けられませんでした" not in msg
    assert "状態のディレクトリ" in msg and str(state) in msg
