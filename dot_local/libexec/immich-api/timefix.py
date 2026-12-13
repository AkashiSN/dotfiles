"""撮影日時の指定し直し（set-time）と一律のずらし（shift-time）。"""

import client
import library
import timeutil

BATCH = 500


def _instant_of(asset):
    """資産の撮影の瞬間。exif の dateTimeOriginal を先に、無い・offset が無いなら fileCreatedAt。"""
    value = (asset.get("exifInfo") or {}).get("dateTimeOriginal")
    if value:
        try:
            return timeutil.parse_aware(value)
        except ValueError:
            pass
    return library.current_instant(asset)


def fetch_assets(c, ids):
    """id ごとに `GET /assets/{id}` で取る。重複は除く。"""
    out = []
    for i in dict.fromkeys(ids):
        out.append(c.request("GET", "/assets/%s" % i))
    return out


def set_time_plan(c, ids, value, from_id):
    """(対象＝ids とスタックの仲間, 書く瞬間) を返す。

    value は offset 付きの datetime。from_id を渡すとその資産の撮影の瞬間を使う。
    使える瞬間が無ければ ValueError（タイムゾーンを推測しない）。
    """
    if from_id is not None:
        when = _instant_of(c.request("GET", "/assets/%s" % from_id))
        if when is None:
            raise ValueError("%s の撮影日時を読めません（オフセット付きの値がありません）" % from_id)
    else:
        when = value
    return library.expand_stacks(c, fetch_assets(c, ids)), when


def _put_batches(c, ids, extra):
    """500 件ずつ PUT /assets する。失敗した (件数, 理由) を返す。401 は呼び出し側へ上げる。"""
    failed = []
    for n in range(0, len(ids), BATCH):
        chunk = ids[n:n + BATCH]
        try:
            c.request("PUT", "/assets", dict(extra, ids=chunk))
        except client.AuthError:
            raise
        except client.ApiError as e:
            failed.append((len(chunk), "HTTP %d: %s" % (e.status, e)))
    return failed


def apply_set_time(c, ids, when):
    return _put_batches(c, ids, {"dateTimeOriginal": timeutil.iso_jst(when)})


def apply_shift(c, ids, minutes):
    return _put_batches(c, ids, {"dateTimeRelative": minutes})
