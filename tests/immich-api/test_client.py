import contextlib
import io
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "dot_local", "libexec", "immich-api"))
sys.path.insert(0, os.path.dirname(__file__))

import cli  # noqa: E402
import client  # noqa: E402
from fake_immich import FakeImmich  # noqa: E402


def run_cli(argv, url, token="tok", stdin=""):
    out, err = io.StringIO(), io.StringIO()
    env = {"IMMICH_URL": url} if url else {}
    with mock.patch.dict(os.environ, env, clear=True), \
            mock.patch.object(cli, "_token_for", return_value=token), \
            mock.patch.object(sys, "stdin", io.StringIO(stdin)), \
            contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(argv)
    return code, out.getvalue(), err.getvalue()


class ClientTest(unittest.TestCase):
    def test_normalize_url(self):
        for raw in ("https://h", "https://h/", "https://h/api", "https://h/api/"):
            self.assertEqual(client.normalize_url(raw), "https://h")

    def test_user_agent_is_sent(self):
        with FakeImmich() as f:
            f.routes[("GET", "/api/server/ping")] = (200, {"res": "pong"})
            client.Client(f.url, None).request("GET", "/server/ping")
            self.assertEqual(f.requests[-1].headers["User-Agent"], "immich-api/0.1.0")

    def test_bearer_and_api_prefix(self):
        with FakeImmich() as f:
            f.routes[("GET", "/api/albums")] = (200, [])
            c = client.Client(f.url, "secret")
            c.request("GET", "/albums")
            c.request("GET", "/api/albums")
            self.assertEqual([r.path for r in f.requests], ["/api/albums"] * 2)
            for r in f.requests:
                self.assertEqual(r.headers["Authorization"], "Bearer secret")

    def test_no_token_sends_no_authorization(self):
        with FakeImmich() as f:
            f.routes[("GET", "/api/x")] = (200, {})
            client.Client(f.url, None).request("GET", "/x")
            self.assertIsNone(f.requests[-1].headers["Authorization"])

    def test_401_raises_auth_error(self):
        with FakeImmich() as f:
            f.routes[("GET", "/api/albums")] = (401, {"message": "Invalid user token"})
            with self.assertRaises(client.AuthError) as cm:
                client.Client(f.url, "t").request("GET", "/albums")
            self.assertEqual(cm.exception.status, 401)

    def test_error_carries_status_and_message(self):
        with FakeImmich() as f:
            f.routes[("GET", "/api/x")] = (400, {"message": "bad"})
            with self.assertRaises(client.ApiError) as cm:
                client.Client(f.url, "t").request("GET", "/x")
            self.assertEqual((cm.exception.status, str(cm.exception)), (400, "bad"))

    def test_204_is_none_and_headers_kept(self):
        with FakeImmich() as f:
            f.routes[("DELETE", "/api/sessions/1")] = (204, None, {"Set-Cookie": "a=b"})
            c = client.Client(f.url, "t")
            self.assertIsNone(c.request("DELETE", "/sessions/1"))
            self.assertEqual(c.last_headers["set-cookie"], "a=b")

    def test_cookies_are_sent(self):
        with FakeImmich() as f:
            f.routes[("GET", "/api/x")] = (200, {})
            client.Client(f.url, None).request("GET", "/x", cookies={"a": "1", "b": "2"})
            self.assertEqual(f.requests[-1].headers["Cookie"], "a=1; b=2")

    def test_raw_returns_bytes(self):
        with FakeImmich() as f:
            f.routes[("GET", "/api/assets/1/original")] = (200, b"\x00\x01")
            self.assertEqual(client.Client(f.url, "t").request("GET", "/assets/1/original", raw=True), b"\x00\x01")


class ClientRobustnessTest(unittest.TestCase):
    def test_normalize_keeps_host_named_api(self):
        self.assertEqual(client.normalize_url("http://api"), "http://api")
        self.assertEqual(client.normalize_url("http://api/"), "http://api")
        self.assertEqual(client.normalize_url("http://api/api"), "http://api")
        self.assertEqual(client.normalize_url("https://h:8080/api/"), "https://h:8080")

    def test_urlopen_gets_a_timeout(self):
        with mock.patch("urllib.request.OpenerDirector.open", side_effect=TimeoutError("t")) as op:
            with self.assertRaises(client.ApiError):
                client.Client("http://127.0.0.1:1", None).request("GET", "/x")
        self.assertEqual(op.call_args.kwargs.get("timeout"), 60)

    def test_http_exception_becomes_api_error(self):
        import http.client
        with mock.patch("urllib.request.OpenerDirector.open", side_effect=http.client.RemoteDisconnected("gone")):
            with self.assertRaises(client.ApiError):
                client.Client("http://127.0.0.1:1", None).request("GET", "/x")

    def test_malformed_json_body_is_api_error(self):
        for raw in (False, True):
            with FakeImmich() as f:
                f.routes[("GET", "/api/x")] = (200, b"{oops", {"Content-Type": "application/json"})
                with self.assertRaises(client.ApiError, msg="raw=%s" % raw):
                    client.Client(f.url, "t").request("GET", "/x", raw=raw)

    def test_redirect_is_not_followed(self):
        with FakeImmich() as target:
            target.routes[("GET", "/api/x")] = (200, {"ok": True})
            with FakeImmich() as f:
                f.routes[("GET", "/api/x")] = (302, None, {"Location": target.url + "/api/x"})
                with self.assertRaises(client.ApiError) as cm:
                    client.Client(f.url, "secret").request("GET", "/x")
                self.assertEqual(cm.exception.status, 302)
            self.assertEqual(target.requests, [])


class CliTest(unittest.TestCase):
    def test_raw_call_prints_json_and_exits_0(self):
        with FakeImmich() as f:
            f.routes[("GET", "/api/albums")] = (200, [{"id": "a"}])
            code, out, _ = run_cli(["GET", "/albums"], f.url)
            self.assertEqual(code, 0)
            self.assertIn('"id": "a"', out)
            self.assertIn("\n  ", out)  # 整形されている

    def test_401_exits_3(self):
        with FakeImmich() as f:
            f.routes[("GET", "/api/albums")] = (401, {"message": "x"})
            code, _, err = run_cli(["GET", "/albums"], f.url)
            self.assertEqual(code, 3)
            self.assertIn("immich-api login", err)
            self.assertNotIn("Traceback", err)

    def test_other_error_exits_1(self):
        with FakeImmich() as f:
            f.routes[("GET", "/api/x")] = (500, {"message": "boom"})
            code, _, err = run_cli(["GET", "/x"], f.url)
            self.assertEqual(code, 1)
            self.assertIn("HTTP 500: boom", err)

    def test_body_from_argument(self):
        with FakeImmich() as f:
            f.routes[("POST", "/api/albums")] = (201, {"id": "n"})
            code, _, _ = run_cli(["POST", "/albums", '{"albumName": "x"}'], f.url)
            self.assertEqual(code, 0)
            self.assertEqual(f.body_of("POST", "/api/albums"), {"albumName": "x"})

    def test_body_from_stdin(self):
        with FakeImmich() as f:
            f.routes[("POST", "/api/search/metadata")] = (200, {"assets": {"items": []}})
            code, _, _ = run_cli(["POST", "/search/metadata", "-"], f.url, stdin='{"size": 5}')
            self.assertEqual(code, 0)
            self.assertEqual(f.body_of("POST", "/api/search/metadata"), {"size": 5})

    def test_invalid_json_body_exits_2(self):
        with FakeImmich() as f:
            code, _, _ = run_cli(["POST", "/x", "{oops"], f.url)
            self.assertEqual(code, 2)
            self.assertEqual(f.requests, [])

    def test_binary_response_requires_output(self):
        with FakeImmich() as f:
            f.routes[("GET", "/api/assets/1/original")] = (200, b"\x89PNG")
            code, out, err = run_cli(["GET", "/assets/1/original"], f.url)
            self.assertEqual(code, 2)
            self.assertIn("-o", err)
            self.assertEqual(out, "")

    def test_binary_response_written_with_output(self):
        with FakeImmich() as f, tempfile.TemporaryDirectory() as d:
            f.routes[("GET", "/api/assets/1/original")] = (200, b"\x89PNG")
            dest = os.path.join(d, "o.bin")
            code, _, _ = run_cli(["GET", "/assets/1/original", "-o", dest], f.url)
            self.assertEqual(code, 0)
            with open(dest, "rb") as fh:
                self.assertEqual(fh.read(), b"\x89PNG")

    def test_missing_immich_url_exits_2(self):
        code, _, err = run_cli(["GET", "/albums"], None)
        self.assertEqual(code, 2)
        self.assertIn("export IMMICH_URL=", err)

    def test_usage_error_exits_2(self):
        code, _, _ = run_cli([], "http://127.0.0.1:1")
        self.assertEqual(code, 2)

    def test_unreachable_server_exits_1(self):
        code, _, err = run_cli(["GET", "/x"], "http://127.0.0.1:1")
        self.assertEqual(code, 1)
        self.assertNotIn("Traceback", err)


class EncodeTargetTest(unittest.TestCase):
    def test_encodes_non_ascii_and_space_keeps_delimiters(self):
        self.assertEqual(client.encode_target("/albums?q=京都 夏&x=1"), "/albums?q=%E4%BA%AC%E9%83%BD%20%E5%A4%8F&x=1")

    def test_keeps_existing_escapes(self):
        self.assertEqual(client.encode_target("/a%20b?q=%E4%BA%AC"), "/a%20b?q=%E4%BA%AC")
        self.assertEqual(client.encode_target("/a%zz"), "/a%25zz")


class CliEncodingTest(unittest.TestCase):
    def test_japanese_query_reaches_server_decoded(self):
        import urllib.parse
        with FakeImmich() as f:
            f.routes[("GET", "/api/albums?q=%E4%BA%AC%E9%83%BD")] = (200, [])
            code, _, err = run_cli(["GET", "/albums?q=京都"], f.url)
            path = f.requests[-1].path
        self.assertEqual(code, 0, err)
        self.assertEqual(urllib.parse.parse_qs(urllib.parse.urlsplit(path).query), {"q": ["京都"]})

    def test_space_in_path_is_sent(self):
        with FakeImmich() as f:
            f.routes[("GET", "/api/albums/a%20b")] = (200, {"id": "x"})
            code, _, err = run_cli(["GET", "/albums/a b"], f.url)
        self.assertEqual(code, 0, err)

    def test_unsendable_url_is_usage_error(self):
        code, _, err = run_cli(["GET", "/albums"], "photos.example.invalid")
        self.assertEqual(code, 2)
        self.assertNotIn("Traceback", err)
        self.assertIn("送れません", err)


class CliRobustnessTest(unittest.TestCase):
    def test_output_file_unopenable_exits_1(self):
        with FakeImmich() as f:
            f.routes[("GET", "/api/assets/1/original")] = (200, b"\x00\x01")
            with tempfile.TemporaryDirectory() as d:
                code, _, err = run_cli(["GET", "/assets/1/original", "-o", os.path.join(d, "no", "x.bin")], f.url)
            self.assertEqual(code, 1)
            self.assertNotIn("Traceback", err)
            self.assertIn("immich-api:", err)

    def test_malformed_json_response_exits_1(self):
        with FakeImmich() as f:
            f.routes[("GET", "/api/x")] = (200, b"{oops", {"Content-Type": "application/json"})
            code, _, err = run_cli(["GET", "/x"], f.url)
            self.assertEqual(code, 1)
            self.assertNotIn("Traceback", err)

    def test_connection_failure_exits_1(self):
        import http.client
        with mock.patch("urllib.request.OpenerDirector.open", side_effect=http.client.RemoteDisconnected("gone")):
            code, _, err = run_cli(["GET", "/x"], "http://127.0.0.1:1")
        self.assertEqual(code, 1)
        self.assertNotIn("Traceback", err)


if __name__ == "__main__":
    unittest.main()
