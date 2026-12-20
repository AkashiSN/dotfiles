import contextlib
import io
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

LIBEXEC = os.path.join(os.path.dirname(__file__), "..", "..", "dot_local", "libexec", "immich-api")
sys.path.insert(0, LIBEXEC)

import cli  # noqa: E402
import client  # noqa: E402
import offset_review  # noqa: E402
import offset_store  # noqa: E402

PAGE = Path(LIBEXEC) / "fix-offset.html"
WEB = "https://photos.example.com"
KEY = "Canon EOS Kiss X4|1280-1285|2010-06-05"


class StubClient:
    """Immich の代わり。呼び出しを calls に積み、決めた bytes と content-type を返す。"""

    def __init__(self, fail=False):
        self.calls = []
        self.fail = fail
        self.last_headers = {}

    def request(self, method, path, body=None, *, raw=False):
        self.calls.append((method, path, raw))
        if self.fail:
            raise client.ApiError(500, "boom")
        self.last_headers = {"content-type": "image/webp"}
        return b"WEBPDATA"


def sample():
    return {
        "version": 1,
        "assets": {
            "n1": {"name": "IMG_1281.JPG", "camera": "Canon EOS Kiss X4", "number": 1281,
                   "taken": "2010-06-05T02:41:00+00:00", "candidate": False},
            "bad": {"name": "IMG_1282</script>.JPG", "camera": "Canon EOS Kiss X4", "number": 1282,
                    "taken": "2010-06-05T11:43:06+00:00", "candidate": True,
                    "fixed": "2010-06-05T11:43:06+09:00", "diffHours": 9.0},
        },
        "groups": [{"key": KEY, "camera": "Canon EOS Kiss X4", "candidateIds": ["bad"], "neighborIds": ["n1", "bad"]}],
        "excluded": [],
        "confirmed": [],
        "written": [],
    }


class ReviewServerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patcher = mock.patch.dict(os.environ, {"XDG_STATE_HOME": tmp.name})
        patcher.start()
        self.addCleanup(patcher.stop)
        offset_store.save(sample())
        self.stub = StubClient()
        self.srv = offset_review.make_server(self.stub, offset_store.load(), 0, PAGE, WEB)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.base = "http://127.0.0.1:%d" % self.srv.server_address[1]

    def call(self, path, body=None, headers=None, secret=None):
        """path はページの中の相対パス。secret を省くとサーバの秘密を前に付ける（"" なら付けない）。"""
        prefix = "/" if secret == "" else "/%s/" % (self.srv.secret if secret is None else secret)
        path = prefix + path.lstrip("/")
        data = None if body is None else json.dumps(body).encode()
        h = {"Content-Type": "application/json"} if body is not None else {}
        h.update(headers or {})
        req = urllib.request.Request(self.base + path, data=data, headers=h, method="POST" if data else "GET")
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, resp.headers.get("Content-Type"), resp.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers.get("Content-Type"), e.read()

    def test_page_embeds_data(self):
        code, ctype, body = self.call("/")
        self.assertEqual(code, 200)
        self.assertIn("text/html", ctype)
        text = body.decode()
        self.assertIn("IMG_1282<\\/script>.JPG", text)
        self.assertNotIn("IMG_1282</script>", text)
        self.assertNotIn("__DATA__", text)
        self.assertNotIn("__IMMICH__", text)
        self.assertIn(WEB, text)

    def test_thumb_proxies_known_id(self):
        code, ctype, body = self.call("/thumb/bad")
        self.assertEqual((code, ctype, body), (200, "image/webp", b"WEBPDATA"))
        self.assertEqual(self.stub.calls, [("GET", "/assets/bad/thumbnail?size=thumbnail", True)])

    def test_thumb_unknown_id_404(self):
        code, _, _ = self.call("/thumb/other")
        self.assertEqual(code, 404)
        self.assertEqual(self.stub.calls, [])

    def test_thumb_immich_failure_502(self):
        self.stub.fail = True
        code, _, _ = self.call("/thumb/bad")
        self.assertEqual(code, 502)

    def test_exclude_and_confirm_saved(self):
        self.assertEqual(self.call("/api/exclude", {"id": "bad", "excluded": True})[0], 200)
        code, _, body = self.call("/api/confirm", {"key": KEY, "confirmed": True})
        self.assertEqual((code, json.loads(body)), (200, {"ok": True}))
        data = offset_store.load()
        self.assertEqual((data["excluded"], data["confirmed"]), (["bad"], [KEY]))
        self.call("/api/exclude", {"id": "bad", "excluded": False})
        self.call("/api/confirm", {"key": KEY, "confirmed": False})
        data = offset_store.load()
        self.assertEqual((data["excluded"], data["confirmed"]), ([], []))

    def test_exclude_non_candidate_400(self):
        self.assertEqual(self.call("/api/exclude", {"id": "n1", "excluded": True})[0], 400)
        self.assertEqual(self.call("/api/confirm", {"key": "nope", "confirmed": True})[0], 400)
        self.assertEqual(self.call("/api/exclude", {"id": "bad", "excluded": "yes"})[0], 400)
        self.assertEqual(offset_store.load()["excluded"], [])

    def test_rejects_foreign_origin(self):
        code, _, _ = self.call("/api/exclude", {"id": "bad", "excluded": True}, {"Origin": "http://evil.example"})
        self.assertEqual(code, 403)
        self.assertEqual(offset_store.load()["excluded"], [])

    def test_rejects_wrong_host(self):
        code, _, _ = self.call("/", headers={"Host": "evil.example:%d" % self.srv.server_address[1]})
        self.assertEqual(code, 403)

    def test_secret_is_random_per_server(self):
        other = offset_review.make_server(StubClient(), offset_store.load(), 0, PAGE, WEB)
        self.addCleanup(other.server_close)
        self.assertGreaterEqual(len(self.srv.secret), 16)
        self.assertNotEqual(self.srv.secret, other.secret)

    def test_wrong_or_missing_secret_404(self):
        for secret in ("", "wrong", self.srv.secret[:-1]):
            with self.subTest(secret=secret):
                self.assertEqual(self.call("/", secret=secret)[0], 404)
                self.assertEqual(self.call("/thumb/bad", secret=secret)[0], 404)
                self.assertEqual(self.call("/api/exclude", {"id": "bad", "excluded": True}, secret=secret)[0], 404)
                self.assertEqual(self.call("/api/confirm", {"key": KEY, "confirmed": True}, secret=secret)[0], 404)
        self.assertEqual(self.call("/" + self.srv.secret, secret="")[0], 404)  # 末尾の / が無いものも
        self.assertEqual(self.stub.calls, [])
        data = offset_store.load()
        self.assertEqual((data["excluded"], data["confirmed"]), ([], []))

    def test_page_uses_relative_urls(self):
        text = self.call("/")[2].decode()
        self.assertNotIn('"/thumb/', text)
        self.assertNotIn('"/api/', text)

    def test_rejects_form_content_type(self):
        code, _, _ = self.call("/api/exclude", {"id": "bad", "excluded": True}, {"Content-Type": "text/plain"})
        self.assertEqual(code, 403)
        self.assertEqual(offset_store.load()["excluded"], [])


class ReviewCliTest(unittest.TestCase):
    def test_review_without_scan(self):
        out, err = io.StringIO(), io.StringIO()
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.dict(os.environ, {"IMMICH_URL": WEB, "XDG_STATE_HOME": tmp}, clear=True), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["fix-offset", "review", "--no-open"])
        self.assertEqual(code, 1)
        self.assertIn("immich-api fix-offset scan", err.getvalue())

    def test_review_prints_url_with_secret(self):
        out, err = io.StringIO(), io.StringIO()
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.dict(os.environ, {"IMMICH_URL": WEB, "XDG_STATE_HOME": tmp}, clear=True), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            offset_store.save(sample())
            srv = offset_review.make_server(StubClient(), sample(), 0, PAGE, WEB)
            srv.serve_forever = mock.Mock(side_effect=KeyboardInterrupt)
            with mock.patch.object(offset_review, "make_server", return_value=srv):
                code = cli.main(["fix-offset", "review", "--no-open"])
        self.assertEqual(code, 0)
        self.assertIn("http://127.0.0.1:%d/%s/" % (srv.server_address[1], srv.secret), err.getvalue())


if __name__ == "__main__":
    unittest.main()
