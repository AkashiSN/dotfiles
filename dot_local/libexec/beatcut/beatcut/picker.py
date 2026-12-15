"""曲やプロジェクトを選ぶファイルのダイアログ.

Picker は pick(kind) で選んだパスを返す（取り消しは None）。kind は "song"（曲）か "project"（.beatcut のフォルダ）。
ダイアログは同時に 1 つだけ出せる。選択中にもう一度 pick すると PickerBusy。
  AppPicker  デスクトップのアプリが親プロセスのとき。ダイアログはアプリが出し、標準入出力の JSON の行でやり取りする
  OsaPicker  macOS。osascript で Finder のダイアログを出す
  NoPicker   ダイアログを出せない環境
"""

from __future__ import annotations

import json
import subprocess
import sys
import threading
from pathlib import Path
from typing import Callable, TextIO

KINDS = ("song", "project")


class PickerBusy(Exception):
    """別のダイアログが開いている."""


class Picker:
    available = True

    def __init__(self):
        self._lock = threading.Lock()

    @property
    def busy(self) -> bool:
        return self._lock.locked()

    def pick(self, kind: str) -> Path | None:
        if kind not in KINDS:
            raise ValueError(f"選べるのは song か project です: {kind!r}")
        if not self._lock.acquire(blocking=False):
            raise PickerBusy("選択中です")
        try:
            return self._pick(kind)
        finally:
            self._lock.release()

    def _pick(self, kind: str) -> Path | None:
        raise NotImplementedError


class NoPicker(Picker):
    available = False

    def _pick(self, kind: str) -> Path | None:
        raise RuntimeError("この環境ではダイアログを出せません")


class AppPicker(Picker):
    """アプリへ {"id": n, "op": "pick", "kind": …} を 1 行で書き、{"id": n, "path": …} か {"id": n, "cancel": true} を待つ.

    サーバーは待ち受けを始めたら send で {"op": "ready", "instance": …} を 1 度書く（アプリが自分の子の名乗りを知る）。

    読み取りは別のスレッド 1 本。形の崩れた行と、待っていない id の返事は捨てる。入力が EOF になると（アプリが
    終わった）待っている要求も以後の要求も None（取り消し）で終える。available は True のまま。
    on_eof は入力が EOF になったときに読み取りのスレッドから 1 度だけ呼ぶ（サーバーはこれで終わり始める）。
    """

    def __init__(self, out: TextIO, inp: TextIO, on_eof: Callable[[], None] | None = None):
        super().__init__()
        self._out, self._inp = out, inp
        self._on_eof = on_eof
        self._write_lock = threading.Lock()
        self._cond = threading.Condition()
        self._replies: dict[int, str | None] = {}
        self._waiting: set[int] = set()
        self._closed = False
        self._next = 0
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        try:
            for line in self._inp:
                try:
                    msg = json.loads(line)
                    n = msg["id"]
                    if isinstance(n, bool) or not isinstance(n, int):
                        continue
                    if msg.get("cancel") is True:
                        reply = None
                    elif isinstance(msg.get("path"), str) and msg["path"]:
                        reply = msg["path"]
                    else:
                        continue
                except (ValueError, KeyError, TypeError, AttributeError):
                    continue
                with self._cond:
                    if n in self._waiting:
                        self._replies[n] = reply
                        self._cond.notify_all()
        except (OSError, ValueError):
            pass
        with self._cond:
            self._closed = True
            self._cond.notify_all()
        if self._on_eof is not None:
            self._on_eof()

    def send(self, msg: dict) -> bool:
        """アプリへ 1 行の JSON を書く。書けなければ（アプリが終わった）False."""
        line = json.dumps(msg, ensure_ascii=False) + "\n"
        with self._write_lock:
            try:
                self._out.write(line)
                self._out.flush()
            except (OSError, ValueError):
                return False
        return True

    def _pick(self, kind: str) -> Path | None:
        with self._cond:
            if self._closed:
                return None
            self._next += 1
            n = self._next
            self._waiting.add(n)
        try:
            if not self.send(dict(id=n, op="pick", kind=kind)):
                return None
            with self._cond:
                self._cond.wait_for(lambda: n in self._replies or self._closed)
                reply = self._replies.pop(n, None)
        finally:
            with self._cond:
                self._waiting.discard(n)
        return Path(reply) if reply else None


# 選ぶ種類ごとの固定のスクリプト。パスやユーザーの入力は埋め込まない
_SCRIPTS = {
    "song": ('POSIX path of (choose file of type {"flac", "wav", "mp3", "m4a", "aiff"} '
             'with prompt "曲を選んでください")'),
    "project": 'POSIX path of (choose folder with prompt "プロジェクト（.beatcut）を選んでください")',
}


class OsaPicker(Picker):
    """osascript の choose file / choose folder。取り消し（終了コード 1、-128）は None."""

    def _pick(self, kind: str) -> Path | None:
        r = subprocess.run(["osascript", "-e", _SCRIPTS[kind]], capture_output=True, encoding="utf-8")
        if r.returncode == 1 and ("User canceled" in r.stderr or "-128" in r.stderr):
            return None
        if r.returncode != 0:
            raise RuntimeError(r.stderr.strip() or f"osascript が失敗しました（終了コード {r.returncode}）")
        out = r.stdout.removesuffix("\n")  # パスの改行は残し、osascript が足す最後の 1 つだけ外す
        return Path(out) if out else None


def default_picker(app_mode: bool, stdin: TextIO, stdout: TextIO,
                   on_eof: Callable[[], None] | None = None) -> Picker:
    """on_eof は app_mode のときだけ使う（AppPicker を参照）."""
    if app_mode:
        return AppPicker(stdout, stdin, on_eof)
    if sys.platform == "darwin":
        return OsaPicker()
    return NoPicker()
