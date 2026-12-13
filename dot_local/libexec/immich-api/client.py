"""Immich の HTTP クライアント（標準ライブラリだけ）。"""

import json
import urllib.error
import urllib.request

VERSION = "0.1.0"
# Cloudflare は既定の Python-urllib を弾くので、常に固有の User-Agent を送る。
USER_AGENT = "immich-api/" + VERSION


def normalize_url(raw):
    """末尾の `/` と `/api` を落とした基点 URL にする。"""
    url = raw.strip().rstrip("/")
    if url.endswith("/api"):
        url = url[: -len("/api")]
    return url.rstrip("/")


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class AuthError(ApiError):
    """401（未ログイン・期限切れ）。"""


class Client:
    def __init__(self, base_url, token):
        self.base_url = normalize_url(base_url)
        self.token = token
        self.last_headers = {}

    def request(self, method, path, body=None, *, cookies=None, raw=False):
        """API を呼ぶ。JSON を decode して返す（204 は None、raw=True は bytes）。"""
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
            with urllib.request.urlopen(req) as resp:
                self._keep_headers(resp)
                payload = resp.read()
        except urllib.error.HTTPError as e:
            self._keep_headers(e)
            message = _error_message(e.read(), e.reason)
            cls = AuthError if e.code == 401 else ApiError
            raise cls(e.code, message) from None
        if raw:
            return payload
        return json.loads(payload) if payload.strip() else None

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
