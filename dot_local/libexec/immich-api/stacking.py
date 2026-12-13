"""JPEG と RAW の組を見つけてスタックにする（stack-raw の計画部）。

組は「所有者 + 拡張子を除いた名前 + カメラの make/model」だけで決める。撮影時刻は使わない
（時刻の補正が JPEG だけを書き換えることがあり、ずれた組を取りこぼすため）。
同じ拡張子の候補が複数あるときは機械が選ばず、組まずに報告する。
すでにスタックに入っている資産は触らない（`POST /stacks` は既存スタックを呑み込むため）。
stack キーの無い資産は、入っているかを確かめられないので、その鍵ごと組まない。
"""

import collections

RAW_EXTS_DEFAULT = ("CR2", "CR3", "NEF", "ARW", "DNG", "RAF", "ORF", "RW2")
JPEG_EXTS = ("JPG", "JPEG")

REASON_MULTI = "同じ拡張子が複数ある"
REASON_NO_PARTNER = "相方が無い"
REASON_STACKED = "既にスタックに入っている"
REASON_NO_CAMERA = "カメラ情報が無い"
REASON_UNKNOWN_STACK = "スタックの有無を確かめられない"

Group = collections.namedtuple("Group", "primary_id member_ids")
Refusal = collections.namedtuple("Refusal", "reason asset_ids key")


def _split(name):
    stem, dot, ext = (name or "").rpartition(".")
    if not dot:
        return name or "", ""
    return stem, ext.upper()


def _camera(asset):
    exif = asset.get("exifInfo") or {}
    return (exif.get("make") or "").strip(), (exif.get("model") or "").strip()


def plan(assets, start_ids, raw_exts, primary, ignore_camera):
    """資産の一覧から、スタックにできる組と、組めない理由を返す。

    start_ids は範囲で選んだ起点の id（None は全部）。起点を 1 つも含まない鍵は結果に出さない。
    相方は assets 全体（範囲の外も含む）から探す。RAW を持たない鍵は候補ではないので報告しない。
    """
    raws_up = {e.upper() for e in raw_exts}
    buckets = collections.OrderedDict()
    for asset in assets:
        stem, ext = _split(asset.get("originalFileName"))
        if ext in JPEG_EXTS:
            kind = "jpeg"
        elif ext in raws_up:
            kind = "raw"
        else:
            continue
        make, model = _camera(asset)
        key = (asset.get("ownerId"), stem.casefold()) + (() if ignore_camera else (make, model))
        buckets.setdefault(key, {"jpeg": [], "raw": [], "label": stem})[kind].append(asset)

    groups, refusals = [], []
    for key, b in buckets.items():
        jpegs, raws = b["jpeg"], b["raw"]
        if not raws:
            continue
        members = jpegs + raws
        if start_ids is not None and not any(m["id"] in start_ids for m in members):
            continue
        ids = tuple(m["id"] for m in members)
        label = b["label"]
        if not ignore_camera:
            make, model = key[2], key[3]
            if not make or not model:
                refusals.append(Refusal(REASON_NO_CAMERA, ids, label))
                continue
            label = "%s (%s %s)" % (label, make, model)
        if len(jpegs) > 1 or len(raws) > 1:
            refusals.append(Refusal(REASON_MULTI, ids, label))
        elif not jpegs:
            refusals.append(Refusal(REASON_NO_PARTNER, ids, label))
        elif any(m.get("stack") for m in members):
            refusals.append(Refusal(REASON_STACKED, ids, label))
        elif any("stack" not in m for m in members):
            refusals.append(Refusal(REASON_UNKNOWN_STACK, ids, label))
        else:
            first, second = (jpegs[0], raws[0]) if primary == "jpeg" else (raws[0], jpegs[0])
            groups.append(Group(first["id"], (first["id"], second["id"])))
    return groups, refusals
