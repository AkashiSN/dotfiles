"""重複の組（`GET /duplicates`）の要約と、解消（`POST /duplicates/resolve`）の計画。通信はしない。"""

import library
import timeutil

MISMATCH_SECONDS = 60
SKIP_STACKED_TRASH = "ゴミ箱へ送る側がスタックに入っている"
SKIP_STACK_UNKNOWN = "スタックの有無を確かめられない"
SKIP_NO_KEEP = "残すものが組に無い"
SKIP_NOTHING_TO_TRASH = "ゴミ箱へ送るものが無い"


def format_size(n):
    """バイト数を `3.2MB` のように読みやすくする。不明なら `?`。"""
    if not isinstance(n, (int, float)) or isinstance(n, bool) or n < 0:
        return "?"
    value = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return "%d%s" % (value, unit) if unit == "B" else "%.1f%s" % (value, unit)
        value /= 1024


def _resolution(asset):
    exif = asset.get("exifInfo") or {}
    w = exif.get("exifImageWidth") or asset.get("width")
    h = exif.get("exifImageHeight") or asset.get("height")
    return "%s×%s" % (w, h) if w and h else None


def summarize(group, index):
    """組を表示用にまとめる。index は checksum（base64）をキーにした Takeout の索引、無ければ None。

    dateMismatch は、瞬間を読めた資産どうしが 1 分以上食い違うとき True。
    """
    suggested = set(group.get("suggestedKeepAssetIds") or [])
    assets, instants = [], []
    for a in group.get("assets") or []:
        when = library.current_instant(a)
        if when is not None:
            instants.append(when)
        assets.append({
            "id": a["id"],
            "name": a.get("originalFileName") or a["id"],
            "size": (a.get("exifInfo") or {}).get("fileSizeInByte"),
            "resolution": _resolution(a),
            "takenJst": timeutil.to_jst_str(when) if when else None,
            "stacked": bool(a.get("stack")),
            "suggested": a["id"] in suggested,
            "takeout": bool(index) and a.get("checksum") in index,
        })
    mismatch = len(instants) >= 2 and (max(instants) - min(instants)).total_seconds() >= MISMATCH_SECONDS
    return {"duplicateId": group["duplicateId"], "assets": assets, "dateMismatch": mismatch}


def resolve_plan(groups, keep, suggested):
    """`POST /duplicates/resolve` の groups と、飛ばした (duplicateId, 理由) を返す。

    suggested なら全組をサーバの提案どおりに、そうでなければ keep（duplicateId → 残す id）の組だけを扱う。
    keep が組に無い id や組を指していれば ValueError。ゴミ箱へ送る側にスタックの資産がある組は、
    既存のスタックを壊さないため飛ばす。
    """
    by_id = {g["duplicateId"]: g for g in groups}
    if suggested:
        wanted = [(g, list(g.get("suggestedKeepAssetIds") or [])) for g in groups]
    else:
        wanted = []
        for dup_id, ids in (keep or {}).items():
            if dup_id not in by_id:
                raise ValueError("重複の組 %s がありません" % dup_id)
            wanted.append((by_id[dup_id], list(ids)))
    plan, skipped = [], []
    for g, keep_ids in wanted:
        dup_id = g["duplicateId"]
        members = {a["id"]: a for a in g.get("assets") or []}
        outside = [i for i in keep_ids if i not in members]
        if outside:
            raise ValueError("%s は組 %s の資産ではありません" % (", ".join(outside), dup_id))
        if not keep_ids:
            skipped.append((dup_id, SKIP_NO_KEEP))
            continue
        trash = [i for i in members if i not in keep_ids]
        if not trash:
            skipped.append((dup_id, SKIP_NOTHING_TO_TRASH))
        elif any(members[i].get("stack") for i in trash):
            skipped.append((dup_id, SKIP_STACKED_TRASH))
        elif any("stack" not in members[i] for i in trash):
            # stack キーが無い資産は、スタックに入っていないとは限らない。確かめられないので解消しない。
            skipped.append((dup_id, SKIP_STACK_UNKNOWN))
        else:
            plan.append({"duplicateId": dup_id, "keepAssetIds": keep_ids, "trashAssetIds": trash})
    return plan, skipped
