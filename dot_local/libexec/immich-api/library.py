"""自分のライブラリの資産を読む共通層（stack-raw / set-time / dupes / takeout fix が使う）。"""

import client
import timeutil

PAGE_SIZE = 1000


class StackUnknown(ValueError):
    """スタックに入っているかを確かめられない資産がある（仲間を足せない）。"""

    def __init__(self, ids):
        super().__init__(
            "スタックの有無を確かめられない資産があるため止めました（スタックの一部だけを変えないため）: %s" % ", ".join(ids)
        )
        self.ids = list(ids)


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


def fill_stacks(c, assets):
    """`stack` キーの無い資産を `GET /assets/{id}` で補う（その場で書き換える）。

    検索や重複一覧の応答が stack を省くことがあり、キーが無いことは「スタックに入っていない」を
    意味しない。取れなかった資産はキーが無いまま残し、呼び出し側が「不明」として扱う。
    401 は呼び出し側へ上げる。
    """
    for a in assets:
        if "stack" in a:
            continue
        try:
            got = c.request("GET", "/assets/%s" % a["id"])
        except client.AuthError:
            raise
        except client.ApiError:
            continue
        if isinstance(got, dict) and "stack" in got:
            a["stack"] = got["stack"]


def expand_stacks(c, assets):
    """スタックに入っている資産の仲間を足す。スタックごとに 1 回だけ取り、id で重複を除く。

    stack キーの無い資産は先に fill_stacks で補い、それでも分からなければ StackUnknown。
    """
    fill_stacks(c, assets)
    unknown = [a["id"] for a in assets if "stack" not in a]
    if unknown:
        raise StackUnknown(unknown)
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
