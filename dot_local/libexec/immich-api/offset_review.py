"""`fix-offset review` の確認ページを出す小さな HTTP サーバ（127.0.0.1 だけで待ち受ける）。"""

import copy
import http.server
import json
import secrets
import threading
from urllib.parse import unquote

import client
import offset_store

REVIEW_PORT = 8766
PAGE_NAME = "fix-offset.html"


def _embed(obj):
    # </script> で本文が切れないよう、"</" を "<\/" にする（JSON としては同じ値）。
    return json.dumps(obj, ensure_ascii=False).replace("</", "<\\/")


def make_server(c, data, port, page_path, web_url):
    """確認ページのサーバを作る（まだ待ち受けは始めない）。data は保存と同じ形で、変更はここへ反映して保存する。

    すべての道筋は実行ごとの秘密 `/<secret>/` の下に置き、ほかは 404 にする。127.0.0.1 は同じマシンのほかの
    ユーザからも届き、Host や Content-Type も自由に付けられるので、秘密を知らなければ確認済みにしたり持ち主の
    トークンでサムネイルを読んだりできないようにする。秘密は返すサーバの `secret` に置く。
    """
    secret = secrets.token_urlsafe(16)
    template = page_path.read_text(encoding="utf-8").replace("__IMMICH__", _embed(web_url))
    candidates = {i for i, a in data["assets"].items() if a.get("candidate")}
    keys = {g["key"] for g in data["groups"]}
    lock = threading.Lock()

    def toggle(field, value, on):
        with lock:
            items = [x for x in data.get(field) or [] if x != value]
            if on:
                items.append(value)
            # 保存できたときだけ手元の内容も変える（失敗したらページの表示と保存をそろえたままにする）。
            offset_store.save(dict(data, **{field: items}))
            data[field] = items

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, code, body, ctype, cache="no-store"):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache)
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def _json(self, obj, code=200):
            self._send(code, json.dumps(obj, ensure_ascii=False).encode(), "application/json; charset=utf-8")

        def _allowed(self, post=False):
            """このページからの要求だけを受け付ける。

            127.0.0.1 で待ち受けても、ブラウザで開いたほかのサイトからは要求を送れる（Host を書き換える
            DNS rebinding や、フォームのクロスオリジン送信）。Host と Origin がこのサーバであることを確かめ、
            POST は Content-Type を application/json に限る（ほかのサイトからこれを付けて送るにはプリフライトが
            要り、このサーバは CORS を許可しないので、ブラウザが送らない）。
            """
            port_ = self.server.server_address[1]
            hosts = {"127.0.0.1:%d" % port_, "localhost:%d" % port_}
            ok = self.headers.get("Host", "") in hosts
            if post:
                origin = self.headers.get("Origin")
                ok = ok and (origin is None or origin in {"http://" + h for h in hosts}) and \
                    self.headers.get("Content-Type", "").split(";")[0].strip() == "application/json"
            if not ok:
                self._send(403, b"forbidden", "text/plain")
            return ok

        def _route(self):
            """秘密の後ろのパス（`/<secret>/thumb/x` なら `thumb/x`）。秘密が合わなければ 404 を返して None。"""
            head, sep, rest = self.path.split("?")[0][1:].partition("/")
            if sep and secrets.compare_digest(head.encode("utf-8", "surrogateescape"), secret.encode()):
                return rest
            self._send(404, b"not found", "text/plain")
            return None

        def do_GET(self):
            if not self._allowed():
                return
            path = self._route()
            if path is None:
                return
            if path in ("", "index.html"):
                with lock:
                    page = template.replace("__DATA__", _embed(data))
                self._send(200, page.encode(), "text/html; charset=utf-8")
            elif path.startswith("thumb/"):
                self._thumb(unquote(path[len("thumb/"):]))
            else:
                self._send(404, b"not found", "text/plain")

        def _thumb(self, asset_id):
            # 保存に載っている id だけを Immich へ取りに行く（任意の資産をこのサーバ経由で読ませない）。
            if asset_id not in data["assets"]:
                self._send(404, b"not found", "text/plain")
                return
            # 要求ごとに複製する。last_headers を並行する要求どうしで取り違えないため。
            cc = copy.copy(c)
            try:
                body = cc.request("GET", "/assets/%s/thumbnail?size=thumbnail" % asset_id, raw=True)
            except (client.ApiError, ValueError) as e:
                self._send(502, ("Immich: %s" % e).encode(), "text/plain; charset=utf-8")
                return
            ctype = cc.last_headers.get("content-type", "application/octet-stream")
            self._send(200, body or b"", ctype, cache="private, max-age=86400")

        def do_POST(self):
            if not self._allowed(post=True):
                return
            path = self._route()
            if path is None:
                return
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            except ValueError:
                self._json({"error": "JSON として読めません"}, 400)
                return
            if not isinstance(body, dict):
                self._json({"error": "要求の形が違います"}, 400)
                return
            try:
                self._post(path, body)
            except OSError as e:
                self._json({"error": "保存できません: %s" % e}, 500)

        def _post(self, path, body):
            if path == "api/exclude":
                if not isinstance(body.get("id"), str) or body["id"] not in candidates or not isinstance(body.get("excluded"), bool):
                    self._json({"error": "候補の id と excluded（true / false）を送ってください"}, 400)
                    return
                toggle("excluded", body["id"], body["excluded"])
            elif path == "api/confirm":
                if not isinstance(body.get("key"), str) or body["key"] not in keys or not isinstance(body.get("confirmed"), bool):
                    self._json({"error": "まとまりの key と confirmed（true / false）を送ってください"}, 400)
                    return
                toggle("confirmed", body["key"], body["confirmed"])
            else:
                self._send(404, b"not found", "text/plain")
                return
            self._json({"ok": True})

    server = http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.secret = secret
    return server
