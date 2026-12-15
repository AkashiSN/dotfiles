import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from beatcut import jobs
from beatcut.jobs import JobQueue, reap_leftovers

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


def _records(workers):
    """作業プロセスの記録（動いている待ち行列のロックは除く）."""
    return [f for f in workers.iterdir() if not f.name.endswith(".lock")]


@pytest.fixture
def queues(tmp_path):
    made = []

    def make(command):
        q = JobQueue(command=command, workers_dir=tmp_path / "workers")
        made.append(q)
        return q

    yield make
    for q in made:
        q.stop(timeout=1.0)


def _stages(log):
    def command(kind, root, model):
        extra = ["--stems", model] if kind == "stems" else []
        return [sys.executable, FAKE, "stages", str(log), str(root), *extra]
    return command


def _log(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_default_command(monkeypatch, tmp_path):
    monkeypatch.setattr(jobs, "BEATCUT_BIN", None)
    with pytest.raises(RuntimeError):
        jobs.default_command("analyze", tmp_path, None)
    monkeypatch.setattr(jobs, "BEATCUT_BIN", Path("/x/beatcut"))
    assert jobs.default_command("analyze", tmp_path, None) == [
        sys.executable, "/x/beatcut", "analyze", str(tmp_path), "--progress"]
    assert jobs.default_command("stems", tmp_path, "htdemucs_6s")[-2:] == ["--stems", "htdemucs_6s"]


def test_runs_one_at_a_time_in_order(queues, tmp_path):
    log = tmp_path / "log.jsonl"
    q = queues(_stages(log))
    roots = [tmp_path / f"{i}.beatcut" for i in range(3)]
    submitted = [q.submit("analyze", r) for r in roots]
    for job in submitted:
        q.wait(job)
    assert [j.status for j in submitted] == ["done"] * 3
    events = _log(log)
    assert events == [e for r in roots for e in ({"start": str(r), "argv": [str(r)]}, {"end": str(r)})]
    assert not q.busy()
    assert _records(tmp_path / "workers") == []


def test_submit_dedupes(queues, tmp_path):
    gate = tmp_path / "gate"

    def command(kind, root, model):
        return [sys.executable, FAKE, "gate", str(gate), "stems"]

    q = queues(command)
    a, b = tmp_path / "a.beatcut", tmp_path / "b.beatcut"
    running = q.submit("analyze", a)
    queued = q.submit("analyze", b)
    assert q.submit("analyze", a) is running
    assert q.submit("analyze", b) is queued
    other = q.submit("stems", a, "htdemucs_6s")
    assert other is not running
    assert q.submit("stems", a, "htdemucs_6s") is other
    assert q.busy()
    gate.touch()
    for job in (running, queued, other):
        q.wait(job)
    again = q.submit("analyze", a)
    assert again is not running
    q.wait(again)
    assert again.status == "done"


def test_failure_keeps_stderr_tail(queues, tmp_path):
    q = queues(lambda kind, root, model: [sys.executable, FAKE, "fail"])
    root = tmp_path / "a.beatcut"
    job = q.submit("analyze", root)
    q.wait(job)
    st = q.state(root)
    assert st["status"] == "failed"
    assert st["kind"] == "analyze"
    assert st["error"] == "\n".join(f"行 {i}" for i in range(10, 30))


def _forwarded(capfd, pred, timeout=5.0):
    """サーバーの標準エラー（fd 2）へ流れたものを、pred を満たすまで集める（流すのは別のスレッド）."""
    got = ""

    def more():
        nonlocal got
        got += capfd.readouterr().err
        return pred(got)

    _until(more, timeout)
    return got


def test_worker_stderr_reaches_server_stderr(queues, tmp_path, capfd):
    # 作業プロセスの標準エラーは全部サーバーの標準エラー（アプリではログのファイル）へ流す
    q = queues(lambda kind, root, model: [sys.executable, FAKE, "fail"])
    job = q.submit("analyze", tmp_path / "a.beatcut")
    q.wait(job)
    err = _forwarded(capfd, lambda s: "行 29\n" in s)
    assert all(f"行 {i}\n" in err for i in range(30))


def test_progress_overwrites_within_a_line(queues, tmp_path, capfd):
    # \r で上書きする進み具合（tqdm）は、最後の表示だけを 1 行として流し、最後の 20 行にも残す
    q = queues(lambda kind, root, model: [sys.executable, FAKE, "progress"])
    job = q.submit("analyze", tmp_path / "a.beatcut")
    q.wait(job)
    assert job.error == "読み込み 100%"
    err = _forwarded(capfd, lambda s: "100%" in s)
    assert [line for line in err.splitlines() if "読み込み" in line] == ["読み込み 100%"]


UNREAD_STDERR = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from beatcut.jobs import JobQueue
q = JobQueue(command=lambda kind, root, model: [sys.executable, sys.argv[2], "flood"],
             workers_dir=Path(sys.argv[3]))
job = q.submit("analyze", Path(sys.argv[3]) / "a.beatcut")
job._done.wait(5)
Path(sys.argv[4]).write_text(job.status)
q.stop(timeout=1.0)
"""


def test_unread_server_stderr_does_not_stall_jobs(tmp_path):
    # サーバーの標準エラーを誰も読まず（パイプが詰まっても）、作業は終わり、サーバーも止まる
    libexec = str(Path(jobs.__file__).resolve().parents[1])
    result = tmp_path / "result"
    proc = subprocess.Popen([sys.executable, "-c", UNREAD_STDERR, libexec, FAKE, str(tmp_path / "workers"),
                             str(result)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE)
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        reap_leftovers(tmp_path / "workers")
        pytest.fail("サーバーが止まりませんでした")
    finally:
        proc.stderr.close()
    assert result.read_text() == "done"


def test_stage_is_reported(queues, tmp_path):
    gate = tmp_path / "gate"
    q = queues(lambda kind, root, model: [sys.executable, FAKE, "gate", str(gate), "features"])
    root = tmp_path / "a.beatcut"
    assert q.state(root) is None
    job = q.submit("analyze", root)
    assert _until(lambda: q.state(root)["stage"] == "features")
    assert q.state(root)["status"] == "running"
    gate.touch()
    q.wait(job)
    assert q.state(root) == {"kind": "analyze", "status": "done", "stage": "features", "error": None}


def test_stage_ignores_non_json_lines(queues, tmp_path):
    log = tmp_path / "log.jsonl"
    q = queues(_stages(log))
    root = tmp_path / "a.beatcut"
    job = q.submit("analyze", root)
    q.wait(job)
    assert q.state(root)["status"] == "done"
    assert q.state(root)["stage"] == "vocals"


def test_stop_kills_grandchildren(queues, tmp_path):
    pidfile = tmp_path / "pid"
    q = queues(lambda kind, root, model: [sys.executable, FAKE, "hang", str(pidfile)])
    root = tmp_path / "a.beatcut"
    job = q.submit("analyze", root)
    waiting = q.submit("analyze", tmp_path / "b.beatcut")
    assert _until(pidfile.exists)
    grandchild = int(pidfile.read_text())
    assert len(_records(tmp_path / "workers")) == 1
    q.stop(timeout=2.0)
    q.wait(job)
    q.wait(waiting)
    assert job.status == "failed"
    assert waiting.status == "failed" and waiting.error
    assert _until(lambda: _gone(grandchild))
    assert list((tmp_path / "workers").iterdir()) == []
    assert not q.busy()
    with pytest.raises(RuntimeError):
        q.submit("analyze", root)


def test_stop_kills_after_timeout(queues, tmp_path):
    pidfile = tmp_path / "pid"
    q = queues(lambda kind, root, model: [sys.executable, FAKE, "stubborn", str(pidfile)])
    job = q.submit("analyze", tmp_path / "a.beatcut")
    assert _until(pidfile.exists)
    worker = int(pidfile.read_text())
    started = time.monotonic()
    q.stop(timeout=0.3)
    assert time.monotonic() - started < 3
    assert job.status == "failed"
    assert _gone(worker)
    assert list((tmp_path / "workers").iterdir()) == []


def test_reap_leftovers(tmp_path):
    workers = tmp_path / "workers"
    pidfile = tmp_path / "pid"
    argv = [sys.executable, FAKE, "hang", str(pidfile)]
    worker = subprocess.Popen(argv, start_new_session=True)
    gone = subprocess.Popen(["true"])
    gone.wait()
    try:
        assert _until(pidfile.exists)
        grandchild = int(pidfile.read_text())
        jobs.write_record(workers, worker.pid, argv)
        jobs.write_record(workers, gone.pid, argv)
        assert reap_leftovers(workers) == 1
        worker.wait(timeout=5)
        assert _until(lambda: _gone(grandchild))
    finally:
        if worker.poll() is None:
            os.killpg(worker.pid, 9)
            worker.wait()
    assert list(workers.iterdir()) == []
    assert reap_leftovers(tmp_path / "none") == 0


def test_reap_leftovers_spares_workers_of_a_running_server(tmp_path):
    workers = tmp_path / "workers"
    pidfile = tmp_path / "pid"
    argv = [sys.executable, FAKE, "hang", str(pidfile)]
    owner = jobs.OwnerLock(workers)  # 動いている別のサーバーの名乗り
    worker = subprocess.Popen(argv, start_new_session=True)
    try:
        assert _until(pidfile.exists)
        jobs.write_record(workers, worker.pid, argv, owner.name)
        assert reap_leftovers(workers) == 0
        time.sleep(0.1)
        assert worker.poll() is None
        assert (workers / str(worker.pid)).exists()
        owner.release()  # そのサーバーが終わった（落ちた）
        assert reap_leftovers(workers) == 1
        worker.wait(timeout=5)
    finally:
        owner.release()
        if worker.poll() is None:
            os.killpg(worker.pid, 9)
            worker.wait()
    assert list(workers.iterdir()) == []


def test_reap_leftovers_removes_locks_of_ended_servers(tmp_path):
    workers = tmp_path / "workers"
    held = jobs.OwnerLock(workers)
    workers.joinpath("server-1-dead.lock").touch()  # 落ちたサーバーが残した名乗り
    assert reap_leftovers(workers) == 0
    assert sorted(f.name for f in workers.iterdir()) == [held.name]
    held.release()
    assert list(workers.iterdir()) == []


def test_queue_holds_its_owner_lock_until_stopped(tmp_path):
    workers = tmp_path / "workers"
    q = JobQueue(command=lambda kind, root, model: ["true"], workers_dir=workers)
    locks = [f.name for f in workers.iterdir()]
    assert len(locks) == 1 and locks[0].endswith(".lock")
    assert reap_leftovers(workers) == 0
    assert [f.name for f in workers.iterdir()] == locks
    q.stop(timeout=1.0)
    assert list(workers.iterdir()) == []


def test_reap_leftovers_skips_unrelated_groups(tmp_path):
    workers = tmp_path / "workers"
    decoys = [subprocess.Popen(["sleep", "60"], start_new_session=True) for _ in range(2)]
    try:
        argv = [sys.executable, FAKE, "hang", "x"]
        # 別の起動のときの記録
        workers.mkdir()
        (workers / str(decoys[0].pid)).write_text(json.dumps({"boot": "other", "argv": ["sleep", "60"]}))
        # グループはあるが、作業プロセスのコマンド行ではない
        jobs.write_record(workers, decoys[1].pid, argv)
        (workers / "12345").write_text("壊れた記録")
        assert reap_leftovers(workers) == 0
        assert list(workers.iterdir()) == []
        time.sleep(0.1)
        assert [d.poll() for d in decoys] == [None, None]
    finally:
        for d in decoys:
            d.kill()
            d.wait()


def test_reap_leftovers_kills_grandchildren_left_alone(tmp_path):
    """サーバーも作業プロセスも落ち、プロジェクトのファイルで動く孫だけが残ったグループも止める."""
    workers = tmp_path / "workers"
    root = tmp_path / "曲.beatcut"
    pidfile = tmp_path / "pid"
    # 孫の代わり: コマンド行にプロジェクトのパスを持ち、beatcut の CLI のパスは持たない
    script = ("import subprocess, sys; c = subprocess.Popen(['sleep', '60']); "
              "open(sys.argv[2], 'w').write(str(c.pid)); c.wait()")
    child = subprocess.Popen([sys.executable, "-c", script, str(root / "analysis" / "work" / "track.wav"),
                              str(pidfile)], start_new_session=True)
    decoy = subprocess.Popen(["sleep", "60"], start_new_session=True)
    try:
        assert _until(lambda: pidfile.exists() and pidfile.read_text())
        sleeper = int(pidfile.read_text())
        argv = [sys.executable, FAKE, "hang", "x"]
        jobs.write_record(workers, child.pid, argv, "server-1-dead.lock", root)
        jobs.write_record(workers, decoy.pid, argv, "server-1-dead.lock", root)
        assert reap_leftovers(workers) == 1
        child.wait(timeout=5)
        assert _until(lambda: _gone(sleeper))
        time.sleep(0.1)
        assert decoy.poll() is None
        assert list(workers.iterdir()) == []
    finally:
        for p in (child, decoy):
            if p.poll() is None:
                os.killpg(p.pid, 9)
                p.wait()


def test_record_failure_stops_the_started_worker(queues, tmp_path, monkeypatch):
    """作業プロセスを起動したあと記録を書けなければ、そのグループを止めてから作業を失敗にする."""
    pidfile = tmp_path / "pid"
    started = []

    def broken(workers_dir, pgid, argv, owner=None, root=None):
        started.append(pgid)
        assert _until(pidfile.exists)  # 孫が起きてから失敗する
        raise OSError("書けません")

    monkeypatch.setattr(jobs, "write_record", broken)
    log = tmp_path / "log.jsonl"
    q = queues(lambda kind, root, model: ([sys.executable, FAKE, "hang", str(pidfile)] if kind == "stems"
                                         else _stages(log)(kind, root, model)))
    first = q.submit("stems", tmp_path / "a.beatcut", "htdemucs_6s")
    q.wait(first)
    assert first.status == "failed" and "書けません" in first.error
    assert _gone(started[0]) and _until(lambda: _gone(int(pidfile.read_text())))
    monkeypatch.undo()
    second = q.submit("analyze", tmp_path / "b.beatcut")
    q.wait(second)
    assert second.status == "done"


def test_worker_leftovers_are_killed_on_exit(queues, tmp_path):
    pidfile = tmp_path / "pid"
    q = queues(lambda kind, root, model: [sys.executable, FAKE, "orphan", str(pidfile)])
    job = q.submit("analyze", tmp_path / "a.beatcut")
    q.wait(job)
    assert job.status == "done"
    assert _until(lambda: _gone(int(pidfile.read_text())))
    assert _records(tmp_path / "workers") == []


def test_root_with_newline_and_japanese(queues, tmp_path):
    log = tmp_path / "log.jsonl"
    q = queues(_stages(log))
    root = tmp_path / "曲 a\nb.beatcut"
    job = q.submit("stems", root, "htdemucs_6s")
    q.wait(job)
    assert job.status == "done"
    assert _log(log)[0] == {"start": str(root), "argv": [str(root), "--stems", "htdemucs_6s"]}
    assert q.state(root)["kind"] == "stems"
