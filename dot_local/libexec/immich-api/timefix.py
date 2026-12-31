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


class PutResult:
    """一括更新の結果。ids を「書けた / 断られた / 未確認 / 送っていない」に分ける。"""

    def __init__(self):
        self.written = []
        self.failed = []  # (ids, 理由): サーバが断った
        self.unconfirmed = []  # (ids, 理由): 応答が無く、サーバで書かれたか分からない
        self.unsent = []  # 401 で止めたため送っていない
        self.auth = False

    @property
    def ok(self):
        return not (self.failed or self.unconfirmed or self.unsent)


def _put_batches(c, ids, extra):
    """500 件ずつ PATCH /assets し、PutResult を返す。

    断られた・応答が無い組があっても残りは送る。401 を受けたら、残りは送らずに止める。
    """
    result = PutResult()
    for n in range(0, len(ids), BATCH):
        chunk = ids[n:n + BATCH]
        if result.auth:
            result.unsent.extend(chunk)
            continue
        try:
            c.request("PATCH", "/assets", dict(extra, ids=chunk))
        except client.AuthError as e:
            result.auth = True
            result.failed.append((chunk, "HTTP 401: %s" % e))
        except client.TransportError as e:
            result.unconfirmed.append((chunk, str(e)))
        except client.ApiError as e:
            result.failed.append((chunk, "HTTP %d: %s" % (e.status, e)))
        else:
            result.written.extend(chunk)
    return result


def apply_set_time(c, ids, value):
    """value はオフセット付きの ISO 8601 文字列（そのまま dateTimeOriginal に書く）。"""
    return _put_batches(c, ids, {"dateTimeOriginal": value})


def apply_shift(c, ids, minutes):
    return _put_batches(c, ids, {"dateTimeRelative": minutes})
