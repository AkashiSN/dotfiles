"""解析と分離を作業プロセスで 1 つずつ回す待ち行列.

作業プロセスはそれぞれ新しいプロセスグループで起動し、<workers_dir>/<pgid> に起動の識別とコマンド行を
JSON で記録する（サーバーが落ちても、次の起動で reap_leftovers が止められるように）。終わったらグループに
残った子も止め、回収して記録を消す。
段階は作業プロセスの標準出力の {"stage": キー} の行から拾い、標準エラーは最後の 20 行を持つ。
"""
from __future__ import annotations

import collections
import functools
import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Callable

from .analysis import STAGES
from .project import write_json_atomic
from .registry import state_dir

KINDS = ("analyze", "stems")
ERROR_LINES = 20
STOPPED = "中断しました"

# beatcut の CLI のパス。CLI が起動時に入れる
BEATCUT_BIN: Path | None = None


def default_command(kind: str, root: Path, model: str | None) -> list[str]:
    if BEATCUT_BIN is None:
        raise RuntimeError("beatcut の CLI のパス（jobs.BEATCUT_BIN）が設定されていません")
    cmd = [sys.executable, str(BEATCUT_BIN), "analyze", str(root), "--progress"]
    if kind == "stems":
        cmd += ["--stems", model]
    return cmd


def workers_default() -> Path:
    return state_dir() / "workers"


class Job:
    def __init__(self, kind: str, root: Path, model: str | None):
        self.kind = kind
        self.root = root
        self.model = model
        self.status = "queued"
        self.stage: str | None = None
        self.error: str | None = None
        self._done = threading.Event()

    def key(self):
        return (self.kind, self.root, self.model)

    def as_dict(self) -> dict:
        return {"kind": self.kind, "status": self.status, "stage": self.stage, "error": self.error}


def _signal_group(pgid: int, sig: int) -> bool:
    try:
        os.killpg(pgid, sig)
        return True
    except (ProcessLookupError, PermissionError):
        return False


@functools.lru_cache(maxsize=1)
def _boot_id() -> str | None:
    """起動ごとに変わる値（起動した時刻）。取れなければ None。"""
    try:
        if sys.platform == "darwin":
            out = subprocess.run(["sysctl", "-n", "kern.boottime"], capture_output=True, text=True,
                                 timeout=5).stdout
            return out.split("}")[0].strip(" {") or None
        with open("/proc/stat", encoding="ascii") as f:
            for line in f:
                if line.startswith("btime "):
                    return line.split()[1]
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def _marker(argv: list[str]) -> str:
    """作業プロセスのコマンド行に必ず含まれる文字列（起動したスクリプトのパス）。"""
    return argv[1] if len(argv) > 1 else argv[0]


def write_record(workers_dir: Path, pgid: int, argv: list[str]) -> None:
    write_json_atomic(Path(workers_dir) / str(pgid), {"boot": _boot_id(), "argv": argv})


def _group_commands() -> dict[int, list[str]]:
    out = subprocess.run(["ps", "-A", "-ww", "-o", "pgid=,command="], capture_output=True, text=True,
                         errors="replace", timeout=10).stdout
    groups: dict[int, list[str]] = {}
    for line in out.splitlines():
        head, _, command = line.strip().partition(" ")
        if head.isdigit():
            groups.setdefault(int(head), []).append(command)
    return groups


def reap_leftovers(workers_dir: Path | None = None) -> int:
    """記録に残った作業プロセスのグループへ SIGKILL を送り、記録を消す。送れた数を返す。

    同じ起動のうちの記録で、そのグループに作業プロセスのコマンド行が今も居るときだけ送る
    （PID が使い回された無関係のグループは止めない）。
    """
    workers_dir = Path(workers_dir) if workers_dir else workers_default()
    if not workers_dir.is_dir():
        return 0
    boot = _boot_id()
    groups = None
    n = 0
    for f in workers_dir.iterdir():
        try:
            rec = json.loads(f.read_text(encoding="utf-8"))
            argv = [str(a) for a in rec["argv"]]
            same_boot = boot is not None and rec.get("boot") == boot
        except (OSError, ValueError, KeyError, TypeError):
            same_boot = False
        if same_boot and f.name.isdigit() and argv:
            if groups is None:
                groups = _group_commands()
            marker = _marker(argv)
            if any(marker in c for c in groups.get(int(f.name), ())) and _signal_group(int(f.name), signal.SIGKILL):
                n += 1
        f.unlink(missing_ok=True)
    return n


class JobQueue:
    def __init__(self, command: Callable[[str, Path, str | None], list[str]] = default_command,
                 workers_dir: Path | None = None):
        self.command = command
        self.workers_dir = Path(workers_dir) if workers_dir else workers_default()
        self._cond = threading.Condition()
        self._queue: collections.deque[Job] = collections.deque()
        self._latest: dict[Path, Job] = {}
        self._current: Job | None = None
        self._proc: subprocess.Popen | None = None
        self._stopping = False
        self._thread = threading.Thread(target=self._run, name="beatcut-jobs", daemon=True)
        self._thread.start()

    def submit(self, kind: str, root: Path, model: str | None = None) -> Job:
        if kind not in KINDS:
            raise ValueError(f"知らない作業です: {kind}")
        root = Path(root)
        with self._cond:
            if self._stopping:
                raise RuntimeError("待ち行列は止まっています")
            for job in (self._current, *self._queue):
                if job is not None and job.key() == (kind, root, model):
                    return job
            job = Job(kind, root, model)
            self._queue.append(job)
            self._latest[root] = job
            self._cond.notify_all()
            return job

    def wait(self, job: Job) -> None:
        job._done.wait()

    def state(self, root: Path) -> dict | None:
        with self._cond:
            job = self._latest.get(Path(root))
            return job.as_dict() if job else None

    def busy(self) -> bool:
        with self._cond:
            return self._current is not None or bool(self._queue)

    def stop(self, timeout: float = 5.0) -> None:
        """受け付けを止め、待っている作業を中断にし、実行中の作業プロセスのグループを止めて回収する。"""
        with self._cond:
            self._stopping = True
            while self._queue:
                self._finish(self._queue.popleft(), "failed", STOPPED)
            proc = self._proc
            self._cond.notify_all()
        if proc is not None:
            self._kill_group(proc, timeout)
        self._thread.join(timeout)
        with self._cond:
            if self._current is not None:
                self._finish(self._current, "failed", STOPPED)
                self._current = None

    def _kill_group(self, proc: subprocess.Popen, timeout: float) -> None:
        pgid = proc.pid
        _signal_group(pgid, signal.SIGTERM)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            proc.poll()
            if not _signal_group(pgid, 0):
                break
            time.sleep(0.05)
        else:
            _signal_group(pgid, signal.SIGKILL)
        proc.wait()
        (self.workers_dir / str(pgid)).unlink(missing_ok=True)

    def _finish(self, job: Job, status: str, error: str | None) -> None:
        job.status = status
        job.error = error
        job._done.set()

    def _run(self) -> None:
        while True:
            with self._cond:
                while not self._queue and not self._stopping:
                    self._cond.wait()
                if self._stopping:
                    return
                job = self._queue.popleft()
                self._current = job
                try:
                    proc = self._start(job)
                except Exception as e:  # noqa: BLE001 — 起動できなければその作業だけ失敗にする
                    self._finish(job, "failed", str(e))
                    self._current = None
                    continue
                job.status = "running"
            self._watch(job, proc)

    def _start(self, job: Job) -> subprocess.Popen:
        cmd = self.command(job.kind, job.root, job.model)
        self.workers_dir.mkdir(parents=True, exist_ok=True)
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                start_new_session=True, text=True, encoding="utf-8", errors="replace")
        write_record(self.workers_dir, proc.pid, cmd)
        self._proc = proc
        return proc

    def _watch(self, job: Job, proc: subprocess.Popen) -> None:
        tail: collections.deque[str] = collections.deque(maxlen=ERROR_LINES)

        def read_stages():
            for line in proc.stdout:
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if isinstance(msg, dict) and msg.get("stage") in STAGES:
                    with self._cond:
                        job.stage = msg["stage"]

        readers = [threading.Thread(target=read_stages, daemon=True),
                   threading.Thread(target=lambda: tail.extend(line.rstrip("\n") for line in proc.stderr),
                                    daemon=True)]
        for r in readers:
            r.start()
        rc = proc.wait()
        with self._cond:
            stopping = self._stopping
        if not stopping:
            # 親が先に落ちても、グループに残った子（demucs など）を残さない
            _signal_group(proc.pid, signal.SIGKILL)
            (self.workers_dir / str(proc.pid)).unlink(missing_ok=True)
        for r in readers:
            r.join()
        with self._cond:
            self._proc = None
            self._current = None
            if rc == 0:
                self._finish(job, "done", None)
            elif stopping:
                self._finish(job, "failed", STOPPED)
            else:
                self._finish(job, "failed", "\n".join(tail))
            self._cond.notify_all()
