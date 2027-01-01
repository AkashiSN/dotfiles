"""自分のライブラリの資産を読む共通層（stack-raw / set-time / dupes / takeout fix が使う）。"""

import collections
import math
import sys
import time

import client
import timeutil

PAGE_SIZE = 1000


class StackUnknown(ValueError):
    """スタックに入っているかを確かめられない資産がある（仲間を足せない）。"""

    def __init__(self, ids, failures=None):
        super().__init__(
            "スタックの有無を確かめられない資産があるため止めました（スタックの一部だけを変えないため）: %s" % ", ".join(ids)
        )
        self.ids = list(ids)
        self.failures = collections.Counter(failures or {})


def search_all(c, filters):
    """`POST /search/metadata` を最後のページまで呼び、ゴミ箱のものを除いて返す。

    次のページは nextCursor（空でない文字列）があれば cursor で、無ければ nextPage を page で送る。
    """
    body = dict(filters, size=PAGE_SIZE, withExif=True, withStacked=True)
    body.pop("withDeleted", None)
    out, seen = [], set()
    while True:
        page = (c.request("POST", "/search/metadata", body) or {}).get("assets") or {}
        out.extend(a for a in page.get("items") or [] if not a.get("isTrashed"))
        cursor = page.get("nextCursor")
        next_page = page.get("nextPage")
        if cursor and isinstance(cursor, str):
            key, name, value = ("cursor", cursor), "nextCursor", cursor
        elif next_page not in (None, ""):
            key, name, value = ("page", str(next_page)), "nextPage", next_page
        else:
            return out
        # 同じ値が戻るとページ送りが終わらないので、そこで止める。
        if key in seen:
            raise client.ApiError(200, "検索のページ送りが進みません（同じ %s %r が返りました）" % (name, value))
        seen.add(key)
        body.pop("cursor", None)
        body.pop("page", None)
        if key[0] == "cursor":
            body["cursor"] = cursor
        else:
            try:
                body["page"] = int(next_page)
            except (TypeError, ValueError):
                raise client.ApiError(200, "検索の nextPage %r を整数として読めません" % (next_page,))


def scope_filters(album_ids, taken_after, taken_before):
    """範囲指定を検索フィルタにする。

    Immich の albumIds は「すべてに入っている」の意味なので、アルバムが複数なら
    1 つずつの検索に分ける（呼び出し側が id で重ねる）。
    """
    base = {}
    if taken_after:
        base["takenAfter"] = taken_after
    if taken_before:
        base["takenBefore"] = taken_before
    if not album_ids:
        return [base]
    return [dict(base, albumIds=[i]) for i in album_ids]


RETRY_DELAYS = (1, 2, 4)  # 取り直しの前に待つ秒数（4 回まで試す）
RETRY_AFTER_MAX_S = 30
_sleep = time.sleep  # テストが差し替える


def _retry_wait(c, e, delay):
    """429 の `Retry-After`（秒）があれば従い、無ければ既定の待ち時間。"""
    if e.status == 429:
        try:
            seconds = float(c.last_headers.get("retry-after", ""))
        except ValueError:
            return delay
        if math.isfinite(seconds):
            return min(max(seconds, 0), RETRY_AFTER_MAX_S)
    return delay


def _get_asset(c, asset_id):
    """`GET /assets/{id}`。429・5xx・接続の失敗は間を置いて取り直す。それでも駄目なら例外を上げる。"""
    for delay in RETRY_DELAYS + (None,):
        try:
            return c.request("GET", "/assets/%s" % asset_id)
        except client.AuthError:
            raise
        except client.ApiError as e:
            transient = isinstance(e, client.TransportError) or e.status == 429 or 500 <= e.status < 600
            if delay is None or not transient:
                raise
            _sleep(_retry_wait(c, e, delay))


get_asset = _get_asset  # 他のモジュールから使う公開名

ABORT_AFTER = 5  # 取り直しの後でも失敗した資産がこの数だけ続いたら、残りの確認をやめる
PROGRESS_EVERY = 500
ABORTED = "打ち切り"


def _stderr_progress(done, total):
    print("スタックを確認中: %d/%d" % (done, total), file=sys.stderr, flush=True)


def fill_stacks(c, assets, progress=_stderr_progress):
    """`stack` キーの無い資産を `GET /assets/{id}` で補う（その場で書き換える）。

    検索や重複一覧の応答が stack を省くことがあり、キーが無いことは「スタックに入っていない」を
    意味しない。取れなかった資産はキーが無いまま残し、呼び出し側が「不明」として扱う。
    一時的な失敗（429・5xx・接続）は取り直し、それでも取れなかった件数を原因ごと（HTTP の状態、接続は「接続」）に
    数えた Counter で返す。401 は呼び出し側へ上げる。
    取り直しの後でも失敗した資産が ABORT_AFTER 件続いたら、サーバが不調とみて残りの確認をやめ、
    残りを「打ち切り」として数える（確認が 1 件ごとに長く待つのを避ける）。成功が 1 件あれば連続は数え直す。
    確認する資産が PROGRESS_EVERY 件を超えるときは、PROGRESS_EVERY 件ごとに progress(済んだ件数, 全件数) を呼ぶ。
    """
    failures = collections.Counter()
    todo = [a for a in assets if "stack" not in a]
    consecutive = 0
    for i, a in enumerate(todo):
        try:
            got = _get_asset(c, a["id"])
        except client.AuthError:
            raise
        except client.ApiError as e:
            failures["接続" if isinstance(e, client.TransportError) else str(e.status)] += 1
            consecutive += 1
            if consecutive >= ABORT_AFTER:
                failures[ABORTED] += len(todo) - i - 1
                break
        else:
            consecutive = 0
            if isinstance(got, dict) and "stack" in got:
                a["stack"] = got["stack"]
        if len(todo) > PROGRESS_EVERY and (i + 1) % PROGRESS_EVERY == 0:
            progress(i + 1, len(todo))
    return +failures


def stack_failure_message(failures):
    """`fill_stacks` の失敗の Counter を 1 行の説明にする（失敗が無ければ None）。"""
    total = sum((failures or {}).values())
    if not total:
        return None
    causes = ", ".join("%s: %d" % kv for kv in sorted(failures.items()))
    message = "スタックの確認に失敗: %d 件（%s）。時間をおいてやり直すか、範囲を絞ってください" % (total, causes)
    if failures.get(ABORTED):
        message = "スタックの確認が %d 件続けて失敗したため、残りの確認を打ち切りました。" % ABORT_AFTER + message
    return message


def expand_stacks(c, assets):
    """スタックに入っている資産の仲間を足す。スタックごとに 1 回だけ取り、id で重複を除く。

    stack キーの無い資産は先に fill_stacks で補い、それでも分からなければ StackUnknown。
    """
    failures = fill_stacks(c, assets)
    unknown = [a["id"] for a in assets if "stack" not in a]
    if unknown:
        raise StackUnknown(unknown, failures)
    out, seen, fetched = [], set(), set()

    def add(a):
        if a["id"] not in seen:
            seen.add(a["id"])
            out.append(a)

    for a in assets:
        add(a)
    for a in assets:
        sid = (a.get("stack") or {}).get("id")
        if not sid or sid in fetched:
            continue
        fetched.add(sid)
        for member in (c.request("GET", "/stacks/%s" % sid) or {}).get("assets") or []:
            add(member)
    return out


def current_instant(asset):
    """fileCreatedAt を offset 付きの datetime で返す。無い・offset が無い・読めないなら None。"""
    value = asset.get("fileCreatedAt")
    if not value:
        return None
    try:
        return timeutil.parse_aware(value)
    except ValueError:
        return None
