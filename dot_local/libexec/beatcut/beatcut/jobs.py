"""解析と分離を作業プロセスで 1 つずつ回す待ち行列.

作業プロセスはそれぞれ新しいプロセスグループで起動し、<workers_dir>/<pgid> に起動の識別・コマンド行・
持ち主（待ち行列の OwnerLock の名前）・プロジェクトのパスを JSON で記録する（サーバーが落ちても、次の起動で
reap_leftovers が止められるように）。記録を書けなければそのグループを止めて回収し、作業を失敗にする。
終わったらグループに残った子も止め、回収して記録を消す。
段階は作業プロセスの標準出力の {"stage": キー} の行から拾う。標準エラーは読み続けて最後の 20 行を持ち、
行ごとにサーバーの標準エラーへ流す（流すのは別のスレッドで、詰まったら行を捨てる。読むのは止めない）。
\r で上書きする進み具合は、行の中の最後の表示だけを 1 行として扱う。
"""
from __future__ import annotations

import collections
import fcntl
import functools
import io
import json
import os
import queue
import signal
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Callable

from .analysis import STAGES
from .project import write_json_atomic
from .registry import state_dir

KINDS = ("analyze", "stems")
ERROR_LINES = 20
FORWARD_LINES = 1000  # サーバーの標準エラーへ流すのを待てる行の数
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


class StateDirError(Exception):
    """状態のディレクトリに作業の記録を置けない（作れない・書けない）。"""


class OwnerLock:
    """待ち行列（サーバー）が動いている印。<workers_dir>/server-<pid>-<乱数>.lock を LOCK_EX で持ち続ける.

    ロックは見える前に取る（別名で作って取ってから名前を変える）ので、reap_leftovers が取れるロックは
    持ち主が終わった（落ちた）ものだけ。release でファイルを消してロックを放す。
    """

    def __init__(self, workers_dir: Path):
        workers_dir = Path(workers_dir)
        self.name = f"server-{os.getpid()}-{uuid.uuid4().hex[:8]}.lock"
        self.path = workers_dir / self.name
        tmp = workers_dir / (self.name + ".tmp")
        try:
            workers_dir.mkdir(parents=True, exist_ok=True)
            fd = os.open(tmp, os.O_RDWR | os.O_CREAT, 0o600)
        except OSError as e:
            raise StateDirError(f"状態のディレクトリ（{workers_dir}）に作業の記録を置けませんでした（{e}）") from e
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            os.replace(tmp, self.path)
        except BaseException:
            os.close(fd)
            tmp.unlink(missing_ok=True)
            raise
        self._fd: int | None = fd

    def release(self) -> None:
        if self._fd is None:
            return
        self.path.unlink(missing_ok=True)
        os.close(self._fd)
        self._fd = None


def _take_if_free(lock: Path) -> int | None:
    """持ち主の終わったロックを取って fd を返す。持ち主が動いていれば None。ファイルが無ければ -1."""
    try:
        fd = os.open(lock, os.O_RDWR)
    except FileNotFoundError:
        return -1
    except OSError:
        return None
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return None
    return fd


def _owner_running(workers_dir: Path, owner) -> bool:
    """記録の持ち主のロックを今も誰かが持っているか。持ち主の無い・形の違う記録は False."""
    if not isinstance(owner, str) or not owner.endswith(".lock") or Path(owner).name != owner:
        return False
    fd = _take_if_free(workers_dir / owner)
    if fd is None:
        return True
    if fd >= 0:
        os.close(fd)
    return False


def write_record(workers_dir: Path, pgid: int, argv: list[str], owner: str | None = None,
                 root: Path | None = None) -> None:
    write_json_atomic(Path(workers_dir) / str(pgid),
                      {"boot": _boot_id(), "argv": argv, "owner": owner, "root": str(root) if root else None})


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
    """持ち主の終わった記録の作業プロセスのグループへ SIGKILL を送り、記録を消す。送れた数を返す。

    持ち主（OwnerLock）がまだ動いている記録には触らない（別のサーバーが回している作業）。
    同じ起動のうちの記録で、そのグループに作業プロセスのコマンド行か、プロジェクトのパスを含むコマンド行
    （作業プロセスが落ちて残った demucs / audio-separator / ffmpeg など）が今も居るときだけ送る
    （PID が使い回された無関係のグループは止めない）。持ち主の終わったロックのファイルも消す。
    """
    workers_dir = Path(workers_dir) if workers_dir else workers_default()
    if not workers_dir.is_dir():
        return 0
    boot = _boot_id()
    groups = None
    n = 0
    for f in workers_dir.iterdir():
        if f.name.endswith(".tmp"):
            continue  # OwnerLock が作っている途中
        if f.name.endswith(".lock"):
            fd = _take_if_free(f)
            if fd is not None and fd >= 0:
                f.unlink(missing_ok=True)
                os.close(fd)
            continue
        try:
            rec = json.loads(f.read_text(encoding="utf-8"))
            if _owner_running(workers_dir, rec.get("owner")):
                continue
            argv = [str(a) for a in rec["argv"]]
            root = rec.get("root")
            same_boot = boot is not None and rec.get("boot") == boot
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            same_boot = False
        if same_boot and f.name.isdigit() and argv:
            if groups is None:
                groups = _group_commands()
            markers = [_marker(argv)] + ([root] if isinstance(root, str) and root else [])
            ours = any(m in c for c in groups.get(int(f.name), ()) for m in markers)
            if ours and _signal_group(int(f.name), signal.SIGKILL):
                n += 1
        f.unlink(missing_ok=True)
    return n


class _Forwarder:
    """作業プロセスの標準エラーの行を、サーバーの標準エラー（fd 2）へ流すプロセスに 1 つのスレッド.

    put は待たない。待ちの行が FORWARD_LINES を超えたら捨てて数え、次に入れられたときに「（N 行を省きました）」を
    先に流す。書くのは fd 2 へ直に（sys.stderr のバッファを通さない）。読む人がいなくて書き込みで止まっても、
    デーモンのスレッドなので待ち行列の停止とプロセスの終了を止めない。
    """

    def __init__(self):
        self._lines: queue.Queue[str] = queue.Queue(maxsize=FORWARD_LINES)
        self._lock = threading.Lock()
        self._dropped = 0
        self._thread: threading.Thread | None = None

    def put(self, line: str) -> None:
        with self._lock:
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name="beatcut-stderr", daemon=True)
                self._thread.start()
            try:
                if self._dropped:
                    self._lines.put_nowait(f"（{self._dropped} 行を省きました）")
                    self._dropped = 0
                self._lines.put_nowait(line)
            except queue.Full:
                self._dropped += 1

    def _run(self) -> None:
        while True:
            data = (self._lines.get() + "\n").encode("utf-8", errors="replace")
            try:
                while data:
                    data = data[os.write(2, data):]
            except OSError:
                pass


_forwarder = _Forwarder()


def _last_shown(line: bytes) -> bytes:
    """\r で上書きした行の、最後に見えている表示."""
    parts = [p for p in line.split(b"\r") if p]
    return parts[-1] if parts else b""


def _stderr_lines(stream):
    """作業プロセスの標準エラーを行ごとに返す。\r で上書きした表示は最後のものだけにする."""
    buf = b""
    while chunk := stream.read1(65536):
        *lines, buf = (buf + chunk).split(b"\n")
        for line in lines:
            yield _last_shown(line).decode("utf-8", errors="replace")
        # 改行の無い進み具合が溜まり続けないよう、上書きされた表示は捨てる
        buf = buf[buf.rstrip(b"\r").rfind(b"\r") + 1:]
    if buf:
        yield _last_shown(buf).decode("utf-8", errors="replace")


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
        self._owner = OwnerLock(self.workers_dir)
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
        self._owner.release()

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
                                start_new_session=True)
        try:
            write_record(self.workers_dir, proc.pid, cmd, self._owner.name, job.root)
        except BaseException:
            # 記録の無い作業プロセスは次の起動で止められないので、ここで止めて回収する
            _signal_group(proc.pid, signal.SIGKILL)
            proc.wait()
            proc.stdout.close()
            proc.stderr.close()
            (self.workers_dir / str(proc.pid)).unlink(missing_ok=True)
            raise
        self._proc = proc
        return proc

    def _watch(self, job: Job, proc: subprocess.Popen) -> None:
        tail: collections.deque[str] = collections.deque(maxlen=ERROR_LINES)

        def read_stages():
            for line in io.TextIOWrapper(proc.stdout, encoding="utf-8", errors="replace"):
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if isinstance(msg, dict) and msg.get("stage") in STAGES:
                    with self._cond:
                        job.stage = msg["stage"]

        def read_errors():
            for line in _stderr_lines(proc.stderr):
                tail.append(line)
                _forwarder.put(line)

        readers = [threading.Thread(target=read_stages, daemon=True),
                   threading.Thread(target=read_errors, daemon=True)]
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
