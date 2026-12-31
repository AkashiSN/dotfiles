"""試験用の偽 Immich サーバ。127.0.0.1 の空きポートで待ち受ける。

routes[(METHOD, path)] = (status, body) または (status, body, headers)。
route が callable なら (request) を渡して同じ形の組を返させる（ページ送りなど要求ごとに変える応答用）。
body は dict/list なら JSON、bytes ならそのまま、None なら空で返す。
"""

import http.server
import json
import sys
import threading
from collections import namedtuple

Request = namedtuple("Request", "method path headers body")


class _QuietServer(http.server.ThreadingHTTPServer):
    """相手が先に切った接続（BrokenPipe / ConnectionReset）の追跡表示を出さない。"""

    def handle_error(self, request, client_address):
        if isinstance(sys.exc_info()[1], (BrokenPipeError, ConnectionResetError)):
            return
        super().handle_error(request, client_address)


class FakeImmich:
    def __init__(self):
        self.routes = {}
        self.serve_version(3, 4, 2)
        self.requests = []
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _handle(self):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                try:
                    body = json.loads(raw) if raw else None
                except ValueError:
                    body = raw
                outer.requests.append(Request(self.command, self.path, self.headers, body))
                route = outer.routes.get((self.command, self.path))
                if route is None:
                    route = (404, {"message": "not found"})
                if callable(route):
                    route = route(outer.requests[-1])
                status, payload, *rest = route
                extra = rest[0] if rest else {}
                if isinstance(payload, (bytes, bytearray)):
                    data, ctype = bytes(payload), "application/octet-stream"
                elif payload is None:
                    data, ctype = b"", None
                else:
                    data, ctype = json.dumps(payload).encode(), "application/json"
                self.send_response(status)
                if ctype:
                    self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                for key, value in extra.items():
                    if isinstance(value, (list, tuple)):
                        for v in value:
                            self.send_header(key, v)
                    else:
                        self.send_header(key, value)
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _handle

        self._server = _QuietServer(("127.0.0.1", 0), Handler)
        self.url = "http://127.0.0.1:%d" % self._server.server_address[1]

    def serve_version(self, major, minor, patch):
        """GET /server/version が返す版を決める（既定は 3.4.2）。"""
        self.routes[("GET", "/api/server/version")] = (200, {"major": major, "minor": minor, "patch": patch})

    def body_of(self, method, path):
        """最後に来た (method, path) の要求本体（JSON なら decode 済み）。"""
        for req in reversed(self.requests):
            if req.method == method and req.path == path:
                return req.body
        return None

    def __enter__(self):
        threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        return self

    def __exit__(self, *exc):
        self._server.shutdown()
        self._server.server_close()
