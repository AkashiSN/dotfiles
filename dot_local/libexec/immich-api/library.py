"""自分のライブラリの資産を読む共通層（stack-raw / set-time / dupes / takeout fix が使う）。"""

import timeutil

PAGE_SIZE = 1000


def search_all(c, filters):
    """`POST /search/metadata` を nextCursor が尽きるまで呼び、ゴミ箱のものを除いて返す。"""
    body = dict(filters, size=PAGE_SIZE, withExif=True, withStacked=True)
    body.pop("withDeleted", None)
    out = []
    while True:
        page = (c.request("POST", "/search/metadata", body) or {}).get("assets") or {}
        out.extend(a for a in page.get("items") or [] if not a.get("isTrashed"))
        cursor = page.get("nextCursor")
        if not cursor:
            return out
        body["cursor"] = cursor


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


def expand_stacks(c, assets):
    """スタックに入っている資産の仲間を足す。スタックごとに 1 回だけ取り、id で重複を除く。"""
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
