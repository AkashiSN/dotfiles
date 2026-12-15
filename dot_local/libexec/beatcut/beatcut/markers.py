"""映像の切り替え点: 拍・小節・音ハメの点を EDL / Resolve のマーカーにする."""

from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path

def _cut_points(data, every="bar", align="attack", lead=1, fps=24000 / 1001, picks=None):
    """映像の切り替え点（曲の頭からのフレーム番号）.

    every: beat（拍ごと）/ bar（小節の頭）/ 2bar / 4bar / hits（画面で選んだ音ハメの点 picks。秒）。
    align: attack（音の立ち上がり）/ beat（検出した拍）。hits では align を使わない。
    lead フレーム前倒しし、フレームへは切り捨てる（映像の切り替えが音より後ろにならない）。
    """
    import math

    if every == "hits":
        ts = data.get("picks") or [] if picks is None else picks
        return sorted({f for f in (math.floor((t - lead / fps) * fps + 1e-6) for t in ts) if f >= 0})
    beats, pos_, att = data["beats"], data["beat_positions"], data["attacks"]
    idx = list(range(len(beats)))
    if every != "beat":
        n = {"bar": 1, "2bar": 2, "4bar": 4}[every]
        heads = [i for i in idx if pos_[i] == 1]
        idx = heads[::n]
    out = []
    for i in idx:
        t = (att[i] if align == "attack" else beats[i]) - lead / fps
        f = math.floor(t * fps + 1e-6)
        if f >= 0:
            out.append(f)
    return sorted(set(out))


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


def _resolve_markers(song: Path, data, every, align, lead, color="Mint", picks=None):
    """Resolve の今のタイムラインで、この曲のクリップに切り替え点のクリップマーカーを打つ.

    クリップマーカーの位置はメディア（曲のファイル）の頭から数えたフレームで、クリップを動かしても頭をトリム
    しても音の同じ所に付いてくる。曲のファイルの時間軸で解析しているので、曲のフレームをそのまま渡せばよい
    （頭の無音やトリムも関係ない）。曲全体の切り替え点を打つので、後でクリップを伸ばしても出てくる。
    マーカーには曲ごとの印（customData）を付け、打ち直すときは同じ曲のマーカーだけ消す。以前の版が打った
    タイムラインマーカー（同じ曲の印、または曲を区別しない印でこの曲のクリップの範囲にあるもの）も片付ける。
    """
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
    tl = resolve.GetProjectManager().GetCurrentProject().GetCurrentTimeline()
    if tl is None:
        raise RuntimeError("Resolve でタイムラインが開かれていません")
    fps = float(tl.GetSetting("timelineFrameRate"))
    fps = {23.976: 24000 / 1001, 29.97: 30000 / 1001, 59.94: 60000 / 1001}.get(round(fps, 3), fps)
    frames = _cut_points(data, every, align, lead, fps, picks)
    if not frames:
        raise RuntimeError("打つ点がありません（音ハメは画面で点を選んでから打ってください）")
    items = []
    for t in range(1, tl.GetTrackCount("audio") + 1):
        for it in tl.GetItemListInTrack("audio", t) or []:
            mp = it.GetMediaPoolItem()
            if mp and Path(mp.GetClipProperty("File Path") or "").resolve() == song:
                items.append(it)
    if not items:
        raise RuntimeError(f"今のタイムライン「{tl.GetName()}」の音声トラックに {song.name} のクリップがありません")
    tag = f"{RESOLVE_TAG}:{song.name}:{hashlib.sha1(str(song).encode()).hexdigest()[:8]}"

    def mine(cd):
        return cd in (tag, RESOLVE_TAG)

    # 以前の版が打ったタイムラインマーカーを片付ける
    t0 = tl.GetStartFrame()
    spans = [(it.GetStart(), it.GetEnd()) for it in items]
    removed = 0
    for fid, m in list((tl.GetMarkers() or {}).items()):
        cd = m.get("customData", "")
        if cd == tag or (cd == RESOLVE_TAG and any(a <= fid + t0 < b for a, b in spans)):
            removed += bool(tl.DeleteMarkerAtFrame(fid))
    n = 0
    for it in items:
        # Resolve の DeleteMarkerByCustomData は 1 回に 1 個しか消さないので、1 個ずつ消す
        for fid, m in list((it.GetMarkers() or {}).items()):
            if mine(m.get("customData", "")):
                removed += bool(it.DeleteMarkerAtFrame(fid))
        for k, f in enumerate(frames, 1):
            how = "音ハメ（選んだ点）" if every == "hits" else f"{every} / {align}"
            if it.AddMarker(f, color, f"{song.stem} 切り替え {k}", f"{how} / 前倒し {lead:g}f", 1, tag):
                n += 1
    return dict(timeline=tl.GetName(), clips=len(items), markers=n, removed=removed, fps=round(fps, 3))


