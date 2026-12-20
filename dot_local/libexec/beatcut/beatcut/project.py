"""プロジェクト: 曲のそばの <曲名>.beatcut/ に、曲のコピー・解析・書き出した曲・状態（project.json）をまとめる.

プロジェクトの中のパスはすべてプロジェクトのルートからの相対で持つので、フォルダごと動かしても開ける。
"""

from __future__ import annotations

import contextlib
import copy
import fcntl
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
_HELD: dict[Path, int] = {}  # このプロセスが flock を持っているプロジェクトと、入れ子の深さ（_LOCK の中で読み書きする）
_ANALYSIS_LOCK = threading.Lock()  # _ANALYSIS_HELD の読み書きだけを守る（解析の間は持たない）
_ANALYSIS_HELD: dict[tuple[Path, int], int] = {}  # 解析の鍵を持っている（プロジェクト, スレッド）と、入れ子の深さ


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


@contextlib.contextmanager
def project_lock(root: Path):
    """プロジェクトの読み直し〜書き込みを、プロセス内（_LOCK）とプロセスの間（<root>/.project.lock の flock）で直列にする.

    CLI とサーバーが同じプロジェクトを同時に書いても更新を取りこぼさない。同じスレッドの入れ子では flock を取り直さない。
    """
    root = Path(root).resolve()
    with _LOCK:
        if _HELD.get(root):
            _HELD[root] += 1
            try:
                yield
            finally:
                _HELD[root] -= 1
            return
        fd = os.open(root / ".project.lock", os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            _HELD[root] = 1
            try:
                yield
            finally:
                del _HELD[root]
        finally:
            os.close(fd)  # 閉じると flock も外れる


@contextlib.contextmanager
def analysis_lock(root: Path):
    """解析・分離をプロセスの間で 1 つにする（<root>/.analysis.lock の flock）.

    長い処理を包むので _LOCK は取らず、ほかのプロジェクトや同じプロジェクトの更新を止めない。
    鍵を持つスレッド自身の入れ子では取り直さない（同じプロセスの別スレッドも flock で待つ）。
    """
    root = Path(root).resolve()
    key = (root, threading.get_ident())
    with _ANALYSIS_LOCK:
        if _ANALYSIS_HELD.get(key):
            _ANALYSIS_HELD[key] += 1
            nested = True
        else:
            nested = False
    if nested:
        try:
            yield
        finally:
            with _ANALYSIS_LOCK:
                _ANALYSIS_HELD[key] -= 1
        return
    fd = os.open(root / ".analysis.lock", os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        with _ANALYSIS_LOCK:
            _ANALYSIS_HELD[key] = 1
        try:
            yield
        finally:
            with _ANALYSIS_LOCK:
                del _ANALYSIS_HELD[key]
    finally:
        os.close(fd)  # 閉じると flock も外れる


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
        読んでいる self.state を途中で書き換えない。ほかのプロセス（CLI とサーバー）とは project_lock で直列にする。
        """
        with project_lock(self.root):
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
        プロジェクトの中のほかのファイル（曲のコピーなど）ならそのプロジェクトの元の曲、ばらの音声なら隣の
        <曲名>.beatcut（無ければ作る。あれば曲の中身が同じときだけ開く）。無いパスと、プロジェクトでも
        その中でもないフォルダは何も作らずに断る。
        """
        path = Path(path).resolve()
        if not path.exists():
            raise ProjectError(f"{path} がありません")
        up = enclosing_project(path)
        if up == path:
            p = cls.open(path)
            return p, p.state.get("last_tab", "")
        if up is not None:
            rel = path.relative_to(up).parts
            return cls.open(up), (path.stem if len(rel) == 2 and rel[0] == "cuts" else "")
        if path.is_dir():
            raise ProjectError(f"{path.name} はプロジェクト（<曲名>{SUFFIX} のフォルダ）ではありません。"
                               f"曲のファイルか {SUFFIX} のフォルダを指定してください")
        root = path.parent / f"{path.stem}{SUFFIX}"
        if not (root / "project.json").exists():
            return cls.create(path), ""
        p = cls.open(root)
        if p.state["song_sha1"] != file_sha1(path):
            raise ProjectError(f"中身の違う {root.name} が既にあります")
        return p, ""


def enclosing_project(path: Path) -> Path | None:
    """path そのものか、path を含む *.beatcut のフォルダ。どちらでもなければ None."""
    path = Path(path).resolve()
    for up in (path, *path.parents):
        if up.suffix == SUFFIX and up.is_dir():
            return up
    return None


def resolve_input(path: Path) -> tuple[Project, str, bool]:
    """引数から（プロジェクト, タブ, 書き出した曲のファイルを渡されたか）を決める."""
    path = Path(path).resolve()
    p, tab = Project.for_input(path)
    cuts = p.state.get("cuts", {})
    if tab and tab not in cuts:
        if not path.is_dir():
            raise ProjectError(f"{path.name} はこのプロジェクトに書き出した曲として記録されていません")
        tab = ""  # 最後に見ていた書き出した曲が無くなっていたら元の曲を開く
    elif tab and path.is_dir() and not (p.root / cuts[tab]["file"]).is_file():
        tab = ""  # 最後に見ていた書き出した曲のファイルが消えていても元の曲を開く
    return p, tab, bool(tab) and not path.is_dir()
