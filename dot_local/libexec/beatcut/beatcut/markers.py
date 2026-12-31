"""映像の切り替え点: 拍・小節・音ハメの点を EDL / Resolve のマーカーにする."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .cutter import time_map
from .project import Project, file_sha1, project_lock, write_json_atomic

INTERVALS = ("none", "beat", "bar", "2bar", "4bar")
MERGE_S = 1 / 30  # 拍のマーカーと手で選んだマーカーがこれ以内に並んだら 1 本にまとめる
KEY_TOL = 1e-3  # 外した拍のマーカーを拍の時刻で照合する幅


FPS = {23.976: 24000 / 1001, 29.97: 30000 / 1001, 59.94: 60000 / 1001}


def fps_of(v) -> float:
    """fps の表記（23.976 / "29.97" など）を実際のフレームレートにする（23.976 は 24000/1001）."""
    f = float(v)
    return FPS.get(round(f, 3), f)


def _tc(frame, fps):
    n = round(fps)
    return f"{frame // (3600 * n):02d}:{frame // (60 * n) % 60:02d}:{frame // n % 60:02d}:{frame % n:02d}"


def _parse_tc(tc, fps):
    n = round(fps)
    h, m, sec, f = (int(x) for x in tc.replace(";", ":").split(":"))
    return ((h * 60 + m) * 60 + sec) * n + f


def _markers_edl(frames, fps, title, start_tc="01:00:00:00", src_offset=0.0, color="ResolveColorBlue"):
    """Resolve の「タイムラインマーカーを EDL から読み込む」で読める EDL.

    start_tc は曲のクリップを置いたタイムラインの位置、src_offset は曲の何秒目からそのクリップを再生しているか。
    """
    base = _parse_tc(start_tc, fps) - round(src_offset * fps)
    lines = [f"TITLE: {title}", "FCM: NON-DROP FRAME", ""]
    k = 0
    for f in frames:
        t = base + f
        if t < _parse_tc(start_tc, fps):
            continue
        k += 1
        a, b = _tc(t, fps), _tc(t + 1, fps)
        lines += [f"{k:03d}  001      V     C        {a} {b} {a} {b}  ", f" |C:{color} |M:切り替え {k} |D:1", ""]
    return "\n".join(lines)


RESOLVE_MODULES = "/Library/Application Support/Blackmagic Design/DaVinci Resolve/Developer/Scripting/Modules"
RESOLVE_TAG = "beatcut"
COLORS = {"beat": "Mint", "pick": "Sand", "both": "Sand"}


# --------------------------------------------------------------------------------------
# マーカーの状態（タブごとに markers/<キー>.json）
# --------------------------------------------------------------------------------------
@dataclass
class MarkerState:
    """拍のマーカー（interval / align）と手で選んだマーカー（picks）、外した拍のマーカー（excluded）.

    excluded は拍の時刻（beats[i]）で持つので、align を変えても外した拍は外れたまま。applied は最後に
    Resolve へ打ち切ったときの state_hash で、サーバーだけが書く。
    """

    interval: str = "bar"
    align: str = "attack"
    lead: float = 1.0
    excluded: list[float] = field(default_factory=list)
    picks: list[float] = field(default_factory=list)
    applied: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "MarkerState":
        known = {k: d[k] for k in ("interval", "align", "lead", "excluded", "picks", "applied") if k in d}
        st = cls(**known)
        st.excluded = [float(t) for t in st.excluded]
        st.picks = [float(t) for t in st.picks]
        return st


def state_path(project: Project, key: str) -> Path:
    return project.markers_dir / f"{key or '_original'}.json"


def _read_state(project: Project, key: str) -> MarkerState | None:
    path = state_path(project, key)
    return MarkerState.from_dict(json.loads(path.read_text(encoding="utf-8"))) if path.exists() else None


def load_state(project: Project, key: str, save: bool = True) -> MarkerState:
    """タブのマーカーの状態。元の曲で未保存なら既定値、書き出した曲で未保存なら元の曲の状態をその曲の時刻へ写したもの.

    save なら写したものを保存する（書き出した曲を初めて開いたときの一度だけの写し）。save=False は保存せずに返すだけなので、
    タブの見出しのように書き出した曲を開かずに本数を数えるときに使う（その後に元の曲で変えた分も、開いたときに写る）。
    写して保存するときは project_lock の中で読み直し、ほかのプロセスが先に書いた状態を上書きしない。
    """
    st = _read_state(project, key)
    if st is not None:
        return st
    if not key:
        return MarkerState()
    if not save:
        return _copied(project, key)
    with project_lock(project.root):
        st = _read_state(project, key)
        if st is None:
            st = _copied(project, key)
            write_json_atomic(state_path(project, key), st.to_dict())
        return st


def _copied(project: Project, key: str) -> MarkerState:
    """元の曲の状態を書き出した曲 key の時刻へ写したもの."""
    orig = load_state(project, "")
    m = time_map(project, key)[4]
    return MarkerState(
        interval=orig.interval, align=orig.align, lead=orig.lead,
        excluded=[u for t in orig.excluded if (u := m(t)) is not None],
        picks=[u for t in orig.picks if (u := m(t)) is not None])


def save_state(project: Project, key: str, st: MarkerState, keep_applied: bool = False) -> MarkerState:
    """状態を保存する。keep_applied なら applied はディスクの値を残す（画面からの保存。applied はサーバーと CLI だけが書く）.

    読み直し〜書き込みは project_lock の中で行い、ほかのプロセス（CLI の beats --resolve など）の更新を取りこぼさない。
    """
    with project_lock(project.root):
        if keep_applied:
            st.applied = load_state(project, key).applied
        write_json_atomic(state_path(project, key), st.to_dict())
        return st


def set_applied(project: Project, key: str, applied: str | None) -> None:
    """保存済みの状態のうち applied だけを書き換える（ディスクから読み直してから）."""
    with project_lock(project.root):
        cur = load_state(project, key)
        cur.applied = applied
        write_json_atomic(state_path(project, key), cur.to_dict())


# --------------------------------------------------------------------------------------
# 合成
# --------------------------------------------------------------------------------------
def base_markers(data: dict, interval: str, align: str) -> list[dict]:
    """拍のマーカー: key は拍の時刻 beats[i]、t は align に応じた打つ時刻."""
    if interval == "none":
        return []
    beats, pos, att = data["beats"], data["beat_positions"], data["attacks"]
    idx = list(range(len(beats)))
    if interval != "beat":
        idx = [i for i in idx if pos[i] == 1][::{"bar": 1, "2bar": 2, "4bar": 4}[interval]]
    return [{"key": beats[i], "t": att[i] if align == "attack" else beats[i]} for i in idx]


def merged(data: dict, st: MarkerState) -> list[dict]:
    """拍のマーカー（外したものを除く）と手で選んだマーカーを時刻順の 1 つの列にする.

    MERGE_S 以内に並ぶものは 1 本（手で選んだ点の時刻、kind は both）。
    """
    items = [dict(m, kind="beat") for m in base_markers(data, st.interval, st.align)
             if not any(abs(m["key"] - e) <= KEY_TOL for e in st.excluded)]
    items += [{"t": t, "kind": "pick"} for t in st.picks]
    items.sort(key=lambda m: m["t"])
    out: list[dict] = []
    for m in items:
        if out and m["t"] - out[-1]["_t0"] <= MERGE_S + 1e-9:
            g = out[-1]
            if m["kind"] == "pick":
                g["t"] = m["t"]
            g["kind"] = "pick" if g["kind"] == m["kind"] == "pick" else "both"
            g.pop("key", None)
        else:
            out.append(dict(m, _t0=m["t"]))
    return [{k: v for k, v in m.items() if k != "_t0"} for m in out]


def to_frames(times: list[float], lead: float, fps: float) -> list[int]:
    """秒を曲の頭からのフレーム番号にする。lead フレーム前倒しし、切り捨てる（映像の切り替えが音より後ろにならない）."""
    return sorted({f for f in (math.floor((t - lead / fps) * fps + 1e-6) for t in times) if f >= 0})


def state_hash(data: dict, st: MarkerState) -> str:
    """打つ内容（merged の時刻と lead）の指紋。applied と比べて、Resolve へ打った内容と今の内容が同じか見る."""
    body = json.dumps([[round(m["t"], 4) for m in merged(data, st)], st.lead])
    return hashlib.sha1(body.encode()).hexdigest()


# --------------------------------------------------------------------------------------
# 書き出し
# --------------------------------------------------------------------------------------
def export(project: Project, key: str, data: dict, st: MarkerState, fps: float, start_tc: str,
           offset: float) -> tuple[Path, Path]:
    """markers/ に EDL と CSV を書く。同じキーの前の書き出しは消す（0 本なら見出しだけで置き換える）."""
    frames = to_frames([m["t"] for m in merged(data, st)], st.lead, fps)
    stem = key or project.song.stem
    old = re.compile(rf"^{re.escape(stem)}_切り替え点_\d+本_前倒し.*\.(edl|csv)$")
    project.markers_dir.mkdir(parents=True, exist_ok=True)
    for f in project.markers_dir.iterdir():
        if old.match(f.name):
            f.unlink()
    name = f"{stem}_切り替え点_{len(frames)}本_前倒し{st.lead:g}f_{round(fps, 3):g}fps"
    edl = project.markers_dir / f"{name}.edl"
    edl.write_text(_markers_edl(frames, fps, name, start_tc, offset), encoding="utf-8")
    csv = project.markers_dir / f"{name}.csv"
    base = _parse_tc(start_tc, fps) - round(offset * fps)
    with open(csv, "w", encoding="utf-8") as f:
        f.write("曲のフレーム,曲の秒,タイムコード\n")
        for fr in frames:
            f.write(f"{fr},{fr / fps:.3f},{_tc(base + fr, fps)}\n")
    return edl, csv


# --------------------------------------------------------------------------------------
# Resolve
# --------------------------------------------------------------------------------------
def resolve_tag(sha1: str) -> str:
    return f"{RESOLVE_TAG}:{sha1[:16]}"


def _connect():
    sys.path.append(os.environ.get("RESOLVE_SCRIPT_API", "").rstrip("/") + "/Modules" if os.environ.get(
        "RESOLVE_SCRIPT_API") else RESOLVE_MODULES)
    try:
        import DaVinciResolveScript as dvr
    except ImportError:
        raise RuntimeError("DaVinci Resolve のスクリプト用モジュールが見つかりません（Resolve Studio が必要）")
    resolve = dvr.scriptapp("Resolve")
    if resolve is None:
        raise RuntimeError("Resolve に繋がりません。Resolve を起動し、環境設定 → システム → 一般 →「外部スクリプトに使用」を"
                           "「ローカル」にしてください")
    return resolve


def apply_resolve(project: Project, key: str, file: Path, data: dict, st: MarkerState, resolve=None) -> dict:
    """Resolve の今のタイムラインで、file と中身が同じ音声クリップに merged のクリップマーカーを打ち直す.

    クリップマーカーの位置はメディア（曲のファイル）の頭から数えたフレームで、クリップを動かしても音の同じ所に
    付いてくる。クリップは File Path のファイルの SHA-1 で照合する（パスは問わない。大きさが file と同じファイルだけ
    ハッシュを取る）。印（customData）は
    resolve_tag(file の SHA-1) で、打ち直すときは同じ印のクリップマーカーとタイムラインマーカーを全部消す。
    Mint は拍のマーカー、Sand は手で選んだマーカー。消す・打つに失敗した数を failed で返し、0 のときだけ
    保存済みの状態の applied だけを更新する（打つ前に外し、失敗・例外のときは外れたまま）。
    """
    file = Path(file)
    if resolve is None:
        resolve = _connect()
    tl = resolve.GetProjectManager().GetCurrentProject().GetCurrentTimeline()
    if tl is None:
        raise RuntimeError("Resolve でタイムラインが開かれていません")
    fps = fps_of(tl.GetSetting("timelineFrameRate"))
    sha = file_sha1(file)
    size = file.stat().st_size
    tag = resolve_tag(sha)
    # この呼び出しの中では同じパスを 1 回だけ調べる。大きさがタブのファイルと違うもの（動画の .mov など）は
    # 中身が同じはずがないのでハッシュを取らない（None）
    hashed: dict[Path, str | None] = {file.resolve(): sha}
    items = []
    for t in range(1, tl.GetTrackCount("audio") + 1):
        for it in tl.GetItemListInTrack("audio", t) or []:
            mp = it.GetMediaPoolItem()
            prop = mp.GetClipProperty("File Path") if mp else ""
            if not prop:
                continue
            path = Path(prop).resolve()
            if path not in hashed:
                try:
                    hashed[path] = file_sha1(path) if path.stat().st_size == size else None
                except OSError:  # 無い・読めないファイル
                    hashed[path] = None
            if hashed[path] == sha:
                items.append(it)
    if not items:
        raise RuntimeError(f"今のタイムライン「{tl.GetName()}」の音声トラックに {file.name} と同じ中身のクリップがありません")

    # Resolve を書き換える前に applied を外す（途中で失敗・例外になっても「打ち済み」と見せない）。Resolve とやり取りする
    # 間はロックを持たない
    set_applied(project, key, None)

    removed = failed = 0
    for fid, m in list((tl.GetMarkers() or {}).items()):
        if m.get("customData") == tag:
            if tl.DeleteMarkerAtFrame(fid):
                removed += 1
            else:
                failed += 1
    marks = merged(data, st)
    kinds: dict[int, str] = {}  # 同じフレームに落ちる点は 1 本にし、手で選んだ点（pick / both）を優先する
    for m in marks:
        for f in to_frames([m["t"]], st.lead, fps):
            if kinds.get(f, "beat") == "beat":
                kinds[f] = m["kind"]
    frames = sorted(kinds.items())
    n = 0
    label = key or file.stem
    for it in items:
        # Resolve の DeleteMarkerByCustomData は 1 回に 1 個しか消さないので、1 個ずつ消す
        for fid, m in list((it.GetMarkers() or {}).items()):
            if m.get("customData") == tag:
                if it.DeleteMarkerAtFrame(fid):
                    removed += 1
                else:
                    failed += 1
        for k, (f, kind) in enumerate(frames, 1):
            note = f"{st.interval} / {st.align} / 前倒し {st.lead:g}f" if kind == "beat" else f"手で選んだ点 / 前倒し {st.lead:g}f"
            if it.AddMarker(f, COLORS[kind], f"{label} 切り替え {k}", note, 1, tag):
                n += 1
            else:
                failed += 1
    if failed == 0:
        set_applied(project, key, state_hash(data, st))  # 保存済みの状態のうち applied だけを更新する
    return dict(timeline=tl.GetName(), clips=len(items), markers=n, removed=removed, fps=round(fps, 3), failed=failed)
