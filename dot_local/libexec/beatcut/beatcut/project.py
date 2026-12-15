"""プロジェクト: 曲のそばの <曲名>.beatcut/ に、曲のコピー・解析・切った版・状態（project.json）をまとめる.

プロジェクトの中のパスはすべてプロジェクトのルートからの相対で持つので、フォルダごと動かしても開ける。
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import shutil
import tempfile
import threading
from pathlib import Path
from typing import Callable

FORMAT = 1
SUFFIX = ".beatcut"
_LOCK = threading.RLock()  # 状態の読み直し・更新をプロセス内で直列にする


class ProjectError(Exception):
    pass


def file_sha1(path: Path) -> str:
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def write_json_atomic(path: Path, obj) -> None:
    """同じディレクトリの一時ファイルへ書いてから os.replace で置き換える（途中の状態を残さない）."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


class Project:
    def __init__(self, root: Path, state: dict):
        self.root = Path(root)
        self.state = state

    @property
    def _json(self) -> Path:
        return self.root / "project.json"

    @property
    def song(self) -> Path:
        return self.root / self.state["song"]

    @property
    def analysis_dir(self) -> Path:
        return self.root / "analysis"

    @property
    def stems_dir(self) -> Path:
        return self.analysis_dir / "stems"

    @property
    def cuts_dir(self) -> Path:
        return self.root / "cuts"

    @property
    def markers_dir(self) -> Path:
        return self.root / "markers"

    @property
    def previews_dir(self) -> Path:
        return self.root / "previews"

    def save(self) -> None:
        write_json_atomic(self._json, self.state)

    def _read(self) -> dict:
        return json.loads(self._json.read_text(encoding="utf-8"))

    def reload(self) -> None:
        with _LOCK:
            self.state = self._read()

    def snapshot(self) -> dict:
        """ディスクの最新の状態の複製（読み直しも self.state に反映する）。読むだけのときはこれを使う."""
        with _LOCK:
            self.state = self._read()
            return copy.deepcopy(self.state)

    def update(self, fn: Callable[[dict], None]) -> dict:
        """ディスクから読み直して fn を当て、保存する。別のハンドルでの更新を取りこぼさない.

        fn は読み直した新しい dict に当て、保存してから self.state を差し替えるので、ほかのスレッドが
        読んでいる self.state を途中で書き換えない。
        """
        with _LOCK:
            state = self._read()
            fn(state)
            write_json_atomic(self._json, state)
            self.state = state
            return copy.deepcopy(state)

    @classmethod
    def create(cls, song: Path) -> "Project":
        song = Path(song).resolve()
        root = song.parent / f"{song.stem}{SUFFIX}"
        root.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(song, root / song.name)  # 曲は移さずコピーする
        state = dict(
            format=FORMAT, song=song.name, song_sha1=file_sha1(song),
            edit=dict(remove=[], mute=[], search=True, trim=True, xfade_ms=20.0),
            previews=[], cuts={}, last_tab="",
        )
        p = cls(root, state)
        p.save()
        return p

    @classmethod
    def open(cls, root: Path) -> "Project":
        root = Path(root)
        try:
            state = json.loads((root / "project.json").read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise ProjectError(f"{root} に project.json がありません") from None
        if state.get("format") != FORMAT:
            raise ProjectError(f"{root} は対応していない形式です（format={state.get('format')}）")
        return cls(root, state)

    @classmethod
    def for_input(cls, path: Path) -> tuple["Project", str]:
        """コマンドの引数から（プロジェクト, 開くタブ）を決める.

        *.beatcut ならそれを開いて最後に見ていたタブ、*.beatcut/cuts/<x>.wav ならそのプロジェクトのタブ x、
        ばらの音声なら隣の <曲名>.beatcut（無ければ作る。あれば曲の中身が同じときだけ開く）。
        """
        path = Path(path).resolve()
        if path.suffix == SUFFIX and path.is_dir():
            p = cls.open(path)
            return p, p.state.get("last_tab", "")
        if path.parent.name == "cuts" and path.parent.parent.suffix == SUFFIX:
            return cls.open(path.parent.parent), path.stem
        root = path.parent / f"{path.stem}{SUFFIX}"
        if not (root / "project.json").exists():
            return cls.create(path), ""
        p = cls.open(root)
        if p.state["song_sha1"] != file_sha1(path):
            raise ProjectError(f"中身の違う {root.name} が既にあります")
        return p, ""
