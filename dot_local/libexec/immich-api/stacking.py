"""JPEG と RAW の組を見つけてスタックにする（stack-raw の計画部）。

組は「所有者 + 拡張子を除いた名前 + カメラの make/model」の鍵で決める。撮影時刻は鍵にしない
（時刻の補正が JPEG だけを書き換えることがあり、ずれた組を取りこぼすため）。
撮影時刻（EXIF の dateTimeOriginal）は同点を割るときだけ使う:
- 鍵に JPEG と RAW が 1 つずつなら時刻を問わず組む。ただし両方の時刻が読めて 1 日より離れていれば、
  カメラの連番が一周した別の写真なので組まない。
- 鍵に同じ拡張子が複数あれば、撮影時刻が 2 秒以内で互いに相手がただ 1 つの (JPEG, RAW) だけを組む。
  残りは機械が選ばず、組まずに報告する。
すでにスタックに入っている資産は触らない（`POST /stacks` は既存スタックを呑み込むため）。
stack キーの無い資産は、入っているかを確かめられないので、その組を組まない。
"""

import collections

import timeutil

RAW_EXTS_DEFAULT = ("CR2", "CR3", "NEF", "ARW", "DNG", "RAF", "ORF", "RW2")
JPEG_EXTS = ("JPG", "JPEG")

REASON_MULTI = "同じ拡張子が複数ある"
REASON_NO_PARTNER = "相方が無い"
REASON_STACKED = "既にスタックに入っている"
REASON_NO_CAMERA = "カメラ情報が無い"
REASON_UNKNOWN_STACK = "スタックの有無を確かめられない"
REASON_FAR_APART = "撮影日時が離れている"

# 同じシャッターの JPEG と RAW とみなす撮影時刻の差（秒）
MATCH_SECONDS = 2
# 1 組だけの鍵で、これより離れていれば別の写真とみなす（時差や片側だけの日付修正は通す）
FAR_SECONDS = 86400

Group = collections.namedtuple("Group", "primary_id member_ids by_time", defaults=(False,))
Refusal = collections.namedtuple("Refusal", "reason asset_ids key")


def _split(name):
    stem, dot, ext = (name or "").rpartition(".")
    if not dot:
        return name or "", ""
    return stem, ext.upper()


def _camera(asset):
    exif = asset.get("exifInfo") or {}
    return (exif.get("make") or "").strip(), (exif.get("model") or "").strip()


def _taken(asset):
    """EXIF の撮影の瞬間。無い・読めない・オフセットが無いものは None（タイムゾーンを補わない）。"""
    value = (asset.get("exifInfo") or {}).get("dateTimeOriginal")
    if not isinstance(value, str):
        return None
    try:
        return timeutil.parse_aware(value)
    except ValueError:
        return None


def _gap(x, y):
    return abs((x - y).total_seconds())


def _stack_reason(members):
    """組の資産のスタックの状態で組めない理由。組めるなら None。"""
    if any(m.get("stack") for m in members):
        return REASON_STACKED
    if any("stack" not in m for m in members):
        return REASON_UNKNOWN_STACK
    return None


def _ordered(jpeg, raw, primary):
    return (jpeg, raw) if primary == "jpeg" else (raw, jpeg)


def _match_by_time(jpegs, raws):
    """撮影時刻が MATCH_SECONDS 以内で、互いに相手がただ 1 つの (JPEG, RAW) を返す。"""
    jt = [_taken(j) for j in jpegs]
    rt = [_taken(r) for r in raws]
    near = [[jt[i] is not None and rt[k] is not None and _gap(jt[i], rt[k]) <= MATCH_SECONDS
             for k in range(len(raws))] for i in range(len(jpegs))]
    pairs = []
    for i in range(len(jpegs)):
        ks = [k for k in range(len(raws)) if near[i][k]]
        if len(ks) == 1 and sum(near[x][ks[0]] for x in range(len(jpegs))) == 1:
            pairs.append((jpegs[i], raws[ks[0]]))
    return pairs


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
            # 範囲は起点を絞るだけなので、起点を含まない組は組まず、起点でない資産は報告しない
            in_scope = (lambda i: True) if start_ids is None else (lambda i: i in start_ids)
            paired = set()
            for jpeg, raw in _match_by_time(jpegs, raws):
                pair_ids = (jpeg["id"], raw["id"])
                paired.update(pair_ids)
                if not any(in_scope(i) for i in pair_ids):
                    continue
                reason = _stack_reason((jpeg, raw))
                if reason:
                    refusals.append(Refusal(reason, pair_ids, label))
                else:
                    first, second = _ordered(jpeg, raw, primary)
                    groups.append(Group(first["id"], (first["id"], second["id"]), True))
            rest = tuple(i for i in ids if i not in paired and in_scope(i))
            if rest:
                refusals.append(Refusal(REASON_MULTI, rest, label))
            continue
        if not jpegs:
            refusals.append(Refusal(REASON_NO_PARTNER, ids, label))
            continue
        jpeg, raw = jpegs[0], raws[0]
        reason = _stack_reason(members)
        if reason is None:
            jt, rt = _taken(jpeg), _taken(raw)
            if jt is not None and rt is not None and _gap(jt, rt) > FAR_SECONDS:
                reason = REASON_FAR_APART
        if reason:
            refusals.append(Refusal(reason, ids, label))
        else:
            first, second = _ordered(jpeg, raw, primary)
            groups.append(Group(first["id"], (first["id"], second["id"])))
    return groups, refusals
