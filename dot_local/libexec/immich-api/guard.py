"""取り返しのつかない呼び出しの判定。通信はしない（ensure_trash_enabled だけ読む）。"""

import urllib.parse

import client


class TrashDisabled(client.ApiError):
    """サーバのゴミ箱が無効（削除が完全削除になる）。"""


def _norm(method, path):
    """大文字の method と、比べるための path。

    送るときと同じく %-エンコードしてからクエリを落とし、%XX を戻して小文字にする。
    `/api` 接頭辞と末尾 `/` も落とす。サーバが大小や %XX を読み替えても、同じ呼び出しと見なすため。
    """
    target = client.encode_target(path).split("?", 1)[0]
    p = "/" + urllib.parse.unquote(target).lower().strip("/")
    if p == "/api" or p.startswith("/api/"):
        p = p[len("/api"):] or "/"
    return method.upper(), p.rstrip("/") or "/"


def _forces(body):
    """force が付いているか。False / null / 無し以外（"true" や 1 も）は完全削除の指示と見なす。"""
    if not isinstance(body, dict) or "force" not in body:
        return False
    return body["force"] is not False and body["force"] is not None


def check_raw(method, path, body):
    """`--force` が無ければ送らない呼び出しなら、その理由を返す。通してよければ None。"""
    m, p = _norm(method, path)
    if m == "DELETE" and p == "/assets" and _forces(body):
        return "DELETE /assets に force が付いています。ゴミ箱を経ずに完全に削除します"
    if m == "POST" and p == "/trash/empty":
        return "POST /trash/empty はゴミ箱を空にします。元に戻せません"
    if m == "DELETE" and (p == "/admin/users" or p.startswith("/admin/users/")):
        return "/admin/users 配下の DELETE はユーザを消します。元に戻せません"
    if m == "DELETE" and (p == "/stacks" or p.startswith("/stacks/")):
        return "DELETE /stacks はスタックを解体します"
    return None


def needs_trash(method, path, body):
    """ゴミ箱へ送るつもりの操作か。ゴミ箱が無効だと完全削除になる。"""
    m, p = _norm(method, path)
    if m == "DELETE" and p == "/assets":
        return not _forces(body)
    return m == "POST" and p == "/duplicates/resolve"


def ensure_trash_enabled(c):
    """サーバのゴミ箱が無効なら ApiError。"""
    features = c.request("GET", "/server/features")
    if not (isinstance(features, dict) and features.get("trash")):
        raise TrashDisabled(0, "サーバのゴミ箱が無効です。この操作は完全に削除します")
