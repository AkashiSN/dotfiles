"""Immich の HTTP クライアント（標準ライブラリだけ）。"""

import http.client
import json
import re
import urllib.error
import urllib.request
from urllib.parse import quote, urlsplit, urlunsplit

VERSION = "0.1.0"
# Cloudflare は既定の Python-urllib を弾くので、常に固有の User-Agent を送る。
USER_AGENT = "immich-api/" + VERSION
TIMEOUT_S = 60


def normalize_url(raw):
    """末尾の `/` と `/api` を落とした基点 URL にする。"""
    parts = urlsplit(raw.strip())
    path = parts.path.rstrip("/")
    # 落とすのはパスの末尾の /api だけ。ホスト名が api でも壊さない。
    if path.endswith("/api"):
        path = path[: -len("/api")]
    return urlunsplit((parts.scheme, parts.netloc, path.rstrip("/"), "", ""))


# パスとクエリの区切りとして意味を持つ文字は残す。それ以外（日本語・空白など）は %XX にする。
_SAFE = "/?&=:@!$'()*+,;"
_ESCAPED = re.compile(r"(%[0-9A-Fa-f]{2})")


def encode_target(path):
    """パスとクエリを送れる形に %-エンコードする。既にある `%XX` はそのまま残す。"""
    parts = _ESCAPED.split(path)
    return "".join(p if i % 2 else quote(p, safe=_SAFE) for i, p in enumerate(parts))


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class AuthError(ApiError):
    """401（未ログイン・期限切れ）。"""


class TransportError(ApiError):
    """接続できない・途中で切れた・時間切れ（HTTP の応答が無い）。"""

    def __init__(self, message):
        super().__init__(0, message)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    # Bearer を別のホストへ送らないよう、リダイレクトは辿らず 3xx のまま返す。
    def redirect_request(self, *args, **kwargs):
        return None


_opener = urllib.request.build_opener(_NoRedirect)


class Client:
    def __init__(self, base_url, token):
        self.base_url = normalize_url(base_url)
        self.token = token
        self.last_headers = {}
        self._update_method = None

    def request(self, method, path, body=None, *, cookies=None, raw=False):
        """API を呼ぶ。JSON を decode して返す（204 は None、raw=True は bytes）。

        送れない URL になったときは ValueError（呼び出し側で使い方の誤りとして扱う）。
        """
        path = encode_target(path)
        if not path.startswith("/"):
            path = "/" + path
        if path != "/api" and not path.startswith("/api/"):
            path = "/api" + path
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        if cookies:
            headers["Cookie"] = "; ".join("%s=%s" % kv for kv in cookies.items())
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self.base_url + path, data=data, headers=headers, method=method)
        try:
            with _opener.open(req, timeout=TIMEOUT_S) as resp:
                self._keep_headers(resp)
                payload = resp.read()
        except urllib.error.HTTPError as e:
            self._keep_headers(e)
            message = _error_message(e.read(), e.reason)
            cls = AuthError if e.code == 401 else ApiError
            raise cls(e.code, message) from None
        except (OSError, http.client.HTTPException) as e:
            raise TransportError(str(e) or type(e).__name__) from None
        decoded = None
        if payload.strip() and (not raw or "json" in self.last_headers.get("content-type", "")):
            try:
                decoded = json.loads(payload)
            except ValueError as e:
                raise ApiError(200, "応答を JSON として読めません: %s" % e) from None
        return payload if raw else decoded

    def update_asset(self, asset_id, body):
        """1 つの資産を書き換える。"""
        return self.request(self._asset_update_method(), "/assets/%s" % asset_id, body)

    def update_assets(self, body):
        """body の ids の資産をまとめて書き換える。"""
        return self.request(self._asset_update_method(), "/assets", body)

    def _asset_update_method(self):
        """資産の更新に使うメソッド。サーバは v3 までは PUT だけ、v4 からは PATCH だけを受け付ける。

        版が読めなければ、推測で書かずに ApiError。
        """
        if self._update_method is None:
            version = self.request("GET", "/server/version")
            major = version.get("major") if isinstance(version, dict) else None
            if not isinstance(major, int):
                raise ApiError(200, "サーバの版を読めません: %r" % (version,))
            self._update_method = "PATCH" if major >= 4 else "PUT"
        return self._update_method

    def _keep_headers(self, resp):
        # set-cookie のように同名が複数ある応答ヘッダは、改行で連結して残す。
        headers = {}
        for key, value in resp.headers.items():
            key = key.lower()
            headers[key] = headers[key] + "\n" + value if key in headers else value
        self.last_headers = headers


def _error_message(payload, fallback):
    try:
        message = json.loads(payload).get("message")
    except (ValueError, AttributeError):
        message = None
    if isinstance(message, list):
        message = "; ".join(str(m) for m in message)
    return str(message) if message else str(fallback)
