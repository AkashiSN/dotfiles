"""開いたプロジェクトの登録簿（短い id とプロジェクトのルートの対応）.

<状態のディレクトリ>/projects.json に { id: {root, name, last_opened, hidden} } を持つ。
読み直し〜書き込みは projects.json.lock の flock で、プロセスの間でも直列にする。
"""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import threading
import time
from pathlib import Path

from .project import write_json_atomic

_LOCK = threading.Lock()
_ID_LEN = 10


def state_dir() -> Path:
    env = os.environ.get("BEATCUT_STATE_DIR")
    return Path(env) if env else Path.home() / ".local" / "state" / "beatcut"


def _digest(root: str) -> str:
    return hashlib.sha1(root.encode("utf-8")).hexdigest()


class Registry:
    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path else state_dir() / "projects.json"

    @contextlib.contextmanager
    def _locked(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with _LOCK:
            fd = os.open(str(self.path) + ".lock", os.O_RDWR | os.O_CREAT, 0o644)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                yield
            finally:
                os.close(fd)  # 閉じると flock も外れる

    def _load(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def record(self, root: Path) -> str:
        root_s = str(Path(root).resolve())
        with self._locked():
            data = self._load()
            pid = next((k for k, v in data.items() if v.get("root") == root_s), None)
            if pid is None:
                full = _digest(root_s)
                n = _ID_LEN
                while full[:n] in data and n < len(full):
                    n += 1
                pid = full[:n]
            now = time.time()
            latest = max((v.get("last_opened", 0) for v in data.values()), default=0)
            data[pid] = {
                "root": root_s,
                "name": Path(root_s).name,
                "last_opened": max(now, latest + 1e-6),
                "hidden": False,
            }
            write_json_atomic(self.path, data)
            return pid

    def resolve(self, pid: str) -> Path | None:
        e = self._load().get(pid)
        return Path(e["root"]) if e and e.get("root") else None

    def recent(self, limit: int = 20) -> list[dict]:
        items = [(k, v) for k, v in self._load().items() if not v.get("hidden")]
        items.sort(key=lambda kv: kv[1].get("last_opened", 0), reverse=True)
        return [
            {
                "id": k,
                "root": v["root"],
                "name": v.get("name") or Path(v["root"]).name,
                "last_opened": v.get("last_opened", 0),
                "exists": Path(v["root"]).is_dir(),
            }
            for k, v in items[:limit]
        ]

    def hide(self, pid: str) -> None:
        with self._locked():
            data = self._load()
            if pid in data:
                data[pid]["hidden"] = True
                write_json_atomic(self.path, data)
