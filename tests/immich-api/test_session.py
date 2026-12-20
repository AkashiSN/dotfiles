import contextlib
import datetime
import io
import json
import os
import socket
import sys
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "dot_local", "libexec", "immich-api"))
sys.path.insert(0, os.path.dirname(__file__))

import cli  # noqa: E402
import client  # noqa: E402
import session  # noqa: E402
from fake_immich import FakeImmich  # noqa: E402

COOKIES = {"Set-Cookie": ["immich_oauth_state=S1; Path=/; HttpOnly", "immich_oauth_code_verifier=V1; Path=/; HttpOnly"]}


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def iso(delta_s):
    t = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=delta_s)
    return t.isoformat()


def browser_to(port, query):
    """認可 URL を開く代わりに、戻り先へ GET する。"""

    def open_browser(url):
        urllib.request.urlopen("http://127.0.0.1:%d/callback?%s" % (port, query), timeout=10).read()

    return open_browser


def immich_routes(f, expires_at=None):
    f.routes[("POST", "/api/oauth/authorize")] = (201, {"url": "https://idp.example/auth?state=S1"}, COOKIES)
    f.routes[("POST", "/api/oauth/callback")] = (
        201,
        {"accessToken": "parent-token", "userEmail": "me@example.com", "name": "Me"},
    )
    f.routes[("GET", "/api/sessions")] = (200, [{"id": "other", "current": False}, {"id": "parent-id", "current": True}])
    child = {"id": "child-id", "token": "child-token"}
    if expires_at:
        child["expiresAt"] = expires_at
    f.routes[("POST", "/api/sessions")] = (201, child)


class StateTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = mock.patch.dict(os.environ, {"XDG_STATE_HOME": self.tmp.name})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.state_file = Path(self.tmp.name) / "immich-api" / "session.json"

    def put_state(self, url, expires_in=3600, **extra):
        state = {
            "url": url, "token": "old-child", "sessionId": "old-child-id", "parentSessionId": "old-parent",
            "expiresAt": iso(expires_in), "userName": "Me", "userEmail": "me@example.com",
        }
        state.update(extra)
        session.save(state)
        return state


class LoginTest(StateTestCase):
    def login(self, f, query="code=c&state=S1", **kw):
        port = free_port()
        kw.setdefault("duration_s", 43200)
        return session.login(f.url, port=port, open_browser=browser_to(port, query), **kw)

    def test_login_saves_child_token_only(self):
        with FakeImmich() as f:
            immich_routes(f)
            st = self.login(f)
            saved = json.loads(self.state_file.read_text())
            self.assertEqual(saved["token"], "child-token")
            self.assertEqual(st["token"], "child-token")
            self.assertNotIn("parent-token", json.dumps(saved))
            self.assertEqual(saved["parentSessionId"], "parent-id")
            self.assertEqual(saved["sessionId"], "child-id")
            self.assertEqual(saved["url"], f.url)
            self.assertEqual((saved["userName"], saved["userEmail"]), ("Me", "me@example.com"))
            self.assertEqual(oct(os.stat(self.state_file).st_mode & 0o777), "0o600")
            self.assertEqual(oct(os.stat(self.state_file.parent).st_mode & 0o777), "0o700")
            self.assertEqual(
                f.body_of("POST", "/api/sessions"),
                {"duration": 43200, "deviceType": "CLI", "deviceOS": "immich-api"},
            )
            self.assertEqual(os.listdir(self.state_file.parent), ["session.json"])  # 一時ファイルが残らない

    def test_login_expiry_comes_from_server_or_duration(self):
        with FakeImmich() as f:
            immich_routes(f, expires_at="2030-01-01T00:00:00.000Z")
            self.assertEqual(self.login(f)["expiresAt"], "2030-01-01T00:00:00.000Z")
        with FakeImmich() as f:
            immich_routes(f)
            st = self.login(f, duration_s=600)
            left = (datetime.datetime.fromisoformat(st["expiresAt"]) - datetime.datetime.now(datetime.timezone.utc))
            self.assertTrue(500 < left.total_seconds() <= 600)

    def test_callback_sends_state_and_verifier(self):
        with FakeImmich() as f:
            immich_routes(f)
            port = free_port()
            session.login(f.url, duration_s=60, port=port, open_browser=browser_to(port, "code=c&state=S1"))
            body = f.body_of("POST", "/api/oauth/callback")
            self.assertEqual(body["state"], "S1")
            self.assertEqual(body["codeVerifier"], "V1")
            self.assertEqual(body["url"], "http://127.0.0.1:%d/callback?code=c&state=S1" % port)
            cookie = [r for r in f.requests if r.path == "/api/oauth/callback"][0].headers["Cookie"]
            self.assertIn("immich_oauth_state=S1", cookie)
            self.assertIn("immich_oauth_code_verifier=V1", cookie)
            self.assertEqual(
                f.body_of("POST", "/api/oauth/authorize"), {"redirectUri": "http://127.0.0.1:%d/callback" % port}
            )

    def test_parent_token_is_used_only_for_session_setup(self):
        with FakeImmich() as f:
            immich_routes(f)
            self.login(f)
            for r in f.requests:
                auth = r.headers.get("Authorization")
                if r.path in ("/api/sessions",):
                    self.assertEqual(auth, "Bearer parent-token")

    def test_state_mismatch_is_rejected(self):
        with FakeImmich() as f:
            immich_routes(f)
            with self.assertRaises(client.ApiError):
                self.login(f, query="code=c&state=EVIL")
            self.assertFalse(self.state_file.exists())
            self.assertIsNone(f.body_of("POST", "/api/oauth/callback"))

    def test_idp_error_is_reported(self):
        with FakeImmich() as f:
            immich_routes(f)
            with self.assertRaises(client.ApiError) as cm:
                self.login(f, query="error=access_denied&error_description=nope")
            self.assertIn("access_denied", str(cm.exception))
            self.assertFalse(self.state_file.exists())

    def test_other_paths_get_404_and_listening_continues(self):
        with FakeImmich() as f:
            immich_routes(f)
            port = free_port()

            def browser(url):
                with contextlib.suppress(Exception):
                    urllib.request.urlopen("http://127.0.0.1:%d/favicon.ico" % port, timeout=10).read()
                urllib.request.urlopen("http://127.0.0.1:%d/callback?code=c&state=S1" % port, timeout=10).read()

            st = session.login(f.url, duration_s=60, port=port, open_browser=browser)
            self.assertEqual(st["token"], "child-token")

    def test_timeout_gives_up(self):
        with FakeImmich() as f:
            immich_routes(f)
            with self.assertRaises(client.ApiError):
                session.login(f.url, duration_s=60, port=free_port(), open_browser=lambda u: None, timeout_s=1)
            self.assertFalse(self.state_file.exists())

    def test_port_in_use_is_reported(self):
        with FakeImmich() as f, socket.socket() as s:
            immich_routes(f)
            s.bind(("127.0.0.1", 0))
            s.listen()
            with self.assertRaises(client.ApiError):
                session.login(f.url, duration_s=60, port=s.getsockname()[1], open_browser=lambda u: None)

    def test_failed_session_creation_logs_out_parent(self):
        with FakeImmich() as f:
            immich_routes(f)
            f.routes[("POST", "/api/sessions")] = (500, {"message": "boom"})
            f.routes[("POST", "/api/auth/logout")] = (200, {"successful": True})
            with self.assertRaises(client.ApiError):
                self.login(f)
            self.assertFalse(self.state_file.exists())
            logout = [r for r in f.requests if r.path == "/api/auth/logout"]
            self.assertEqual(len(logout), 1)
            self.assertEqual(logout[0].headers["Authorization"], "Bearer parent-token")

    def test_idle_connection_does_not_block_deadline_or_callback(self):
        with FakeImmich() as f:
            immich_routes(f)
            port = free_port()
            idle = []

            def browser(url):
                idle.append(socket.create_connection(("127.0.0.1", port)))  # 何も送らない先行接続
                time.sleep(0.3)
                urllib.request.urlopen("http://127.0.0.1:%d/callback?code=c&state=S1" % port, timeout=20).read()

            t0 = time.monotonic()
            st = session.login(f.url, duration_s=60, port=port, open_browser=browser, timeout_s=30)
            self.assertEqual(st["token"], "child-token")
            self.assertLess(time.monotonic() - t0, 15)
            idle[0].close()

    def test_idle_connection_still_hits_deadline(self):
        with FakeImmich() as f:
            immich_routes(f)
            port = free_port()
            held = []
            t0 = time.monotonic()
            with self.assertRaises(client.ApiError):
                session.login(
                    f.url, duration_s=60, port=port, timeout_s=1,
                    open_browser=lambda u: held.append(socket.create_connection(("127.0.0.1", port))),
                )
            self.assertLess(time.monotonic() - t0, 12)
            held[0].close()

    def _failing_login(self, f, routes=None):
        immich_routes(f)
        f.routes.update(routes or {})
        f.routes[("POST", "/api/auth/logout")] = (200, {"successful": True})

    def _assert_parent_logged_out(self, f):
        logout = [r for r in f.requests if r.path == "/api/auth/logout"]
        self.assertEqual(len(logout), 1)
        self.assertEqual(logout[0].headers["Authorization"], "Bearer parent-token")
        self.assertFalse(self.state_file.exists())

    def test_missing_child_token_logs_out_parent(self):
        with FakeImmich() as f:
            self._failing_login(f, {("POST", "/api/sessions"): (201, {"id": "child-id"})})
            with self.assertRaises(session.LoginError):
                self.login(f)
            self._assert_parent_logged_out(f)

    def test_sessions_not_a_list_logs_out_parent(self):
        with FakeImmich() as f:
            self._failing_login(f, {("GET", "/api/sessions"): (200, {"oops": 1})})
            with self.assertRaises(session.LoginError):
                self.login(f)
            self._assert_parent_logged_out(f)

    def test_missing_access_token_is_login_error(self):
        with FakeImmich() as f:
            self._failing_login(f, {("POST", "/api/oauth/callback"): (201, {"name": "Me"})})
            with self.assertRaises(session.LoginError):
                self.login(f)

    def test_unwritable_state_logs_out_parent(self):
        with FakeImmich() as f:
            self._failing_login(f)
            with mock.patch.object(session, "save", side_effect=PermissionError("denied")):
                with self.assertRaises(PermissionError):
                    self.login(f)
            self._assert_parent_logged_out(f)

    def test_relogin_deletes_previous_parent(self):
        with FakeImmich() as f:
            immich_routes(f)
            f.routes[("DELETE", "/api/sessions/old-parent")] = (204, None)
            self.put_state(f.url)
            self.login(f)
            deletes = [r for r in f.requests if r.method == "DELETE"]
            self.assertEqual([r.path for r in deletes], ["/api/sessions/old-parent"])
            self.assertEqual(deletes[0].headers["Authorization"], "Bearer old-child")

    def test_relogin_continues_when_old_delete_fails(self):
        with FakeImmich() as f:
            immich_routes(f)
            f.routes[("DELETE", "/api/sessions/old-parent")] = (401, {"message": "gone"})
            self.put_state(f.url)
            self.assertEqual(self.login(f)["token"], "child-token")

    def test_relogin_skips_delete_for_other_url_or_expired(self):
        with FakeImmich() as f:
            immich_routes(f)
            self.put_state("http://other.example", )
            self.login(f)
            self.put_state(f.url, expires_in=-10)
            self.login(f)
            self.assertEqual([r for r in f.requests if r.method == "DELETE"], [])


class LogoutStatusTest(StateTestCase):
    def test_logout_deletes_parent_and_state(self):
        with FakeImmich() as f:
            f.routes[("DELETE", "/api/sessions/old-parent")] = (204, None)
            self.put_state(f.url)
            self.assertEqual(session.logout(f.url), "deleted")
            self.assertFalse(self.state_file.exists())
            req = f.requests[-1]
            self.assertEqual((req.method, req.path), ("DELETE", "/api/sessions/old-parent"))
            self.assertEqual(req.headers["Authorization"], "Bearer old-child")

    def test_logout_expired_only_removes_state(self):
        with FakeImmich() as f:
            self.put_state(f.url, expires_in=-10)
            self.assertEqual(session.logout(f.url), "expired")
            self.assertFalse(self.state_file.exists())
            self.assertEqual(f.requests, [])

    def test_logout_when_server_says_401_removes_state(self):
        with FakeImmich() as f:
            f.routes[("DELETE", "/api/sessions/old-parent")] = (401, {"message": "x"})
            self.put_state(f.url)
            self.assertEqual(session.logout(f.url), "expired")
            self.assertFalse(self.state_file.exists())

    def test_logout_when_parent_is_gone_removes_state(self):
        with FakeImmich() as f:
            f.routes[("DELETE", "/api/sessions/old-parent")] = (404, {"message": "Not found"})
            self.put_state(f.url)
            self.assertEqual(session.logout(f.url), "gone")
            self.assertFalse(self.state_file.exists())

    def test_logout_other_error_keeps_state(self):
        with FakeImmich() as f:
            f.routes[("DELETE", "/api/sessions/old-parent")] = (500, {"message": "x"})
            self.put_state(f.url)
            with self.assertRaises(client.ApiError):
                session.logout(f.url)
            self.assertTrue(self.state_file.exists())

    def test_logout_without_state(self):
        self.assertEqual(session.logout("http://127.0.0.1:1"), "none")

    def test_logout_other_url_keeps_state(self):
        self.put_state("http://other.example")
        self.assertEqual(session.logout("http://127.0.0.1:1"), "none")
        self.assertTrue(self.state_file.exists())

    def test_state_for_other_url_is_ignored(self):
        self.put_state("http://other.example")
        self.assertIsNone(session.load("http://127.0.0.1:1"))

    def test_load_marks_expired(self):
        self.put_state("http://h", expires_in=-5)
        self.assertTrue(session.load("http://h")["expired"])
        self.put_state("http://h", expires_in=500)
        self.assertFalse(session.load("http://h")["expired"])

    def test_corrupt_state_is_treated_as_missing(self):
        self.state_file.parent.mkdir(parents=True)
        self.state_file.write_text("{oops")
        self.assertIsNone(session.load("http://h"))

    def test_status_logged_in(self):
        with FakeImmich() as f:
            f.routes[("GET", "/api/users/me")] = (200, {"name": "Me"})
            self.put_state(f.url, expires_in=3600)
            st = session.status(f.url)
            self.assertTrue(st["loggedIn"])
            self.assertTrue(st["valid"])
            self.assertEqual(st["userName"], "Me")
            self.assertTrue(3500 < st["remainingS"] <= 3600)

    def test_status_rejected_by_server(self):
        with FakeImmich() as f:
            f.routes[("GET", "/api/users/me")] = (401, {"message": "x"})
            self.put_state(f.url)
            st = session.status(f.url)
            self.assertTrue(st["loggedIn"])
            self.assertFalse(st["valid"])

    def test_status_expired_and_missing(self):
        self.put_state("http://h", expires_in=-5)
        st = session.status("http://h")
        self.assertFalse(st["loggedIn"])
        self.assertTrue(st["expired"])
        self.assertFalse(session.status("http://nobody")["loggedIn"])


class CliSessionTest(StateTestCase):
    def run_cli(self, argv, url, extra_env=None):
        out, err = io.StringIO(), io.StringIO()
        env = {"IMMICH_URL": url, "XDG_STATE_HOME": self.tmp.name}
        env.update(extra_env or {})
        with mock.patch.dict(os.environ, env, clear=True), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_expired_state_exits_3(self):
        with FakeImmich() as f:
            self.put_state(f.url, expires_in=-10)
            code, _, err = self.run_cli(["GET", "/albums"], f.url)
            self.assertEqual(code, 3)
            self.assertIn("期限が切れ", err)
            self.assertIn("immich-api login", err)
            self.assertEqual(f.requests, [])

    def test_saved_token_is_sent(self):
        with FakeImmich() as f:
            f.routes[("GET", "/api/albums")] = (200, [])
            self.put_state(f.url)
            code, _, _ = self.run_cli(["GET", "/albums"], f.url)
            self.assertEqual(code, 0)
            self.assertEqual(f.requests[-1].headers["Authorization"], "Bearer old-child")

    def test_login_command_no_browser(self):
        with FakeImmich() as f:
            immich_routes(f)
            port = free_port()
            printed = []

            def fake_login(url, *, duration_s, port, open_browser, timeout_s=180):
                open_browser("https://idp.example/auth")
                return {"userName": "Me", "userEmail": "e@example.com", "expiresAt": iso(600)}

            with mock.patch.object(session, "login", side_effect=fake_login) as m:
                code, out, err = self.run_cli(
                    ["login", "--duration", "30m", "--no-browser"], f.url, {"IMMICH_API_PORT": str(port)}
                )
            self.assertEqual(code, 0, err)
            self.assertEqual(m.call_args.kwargs["duration_s"], 1800)
            self.assertEqual(m.call_args.kwargs["port"], port)
            self.assertIn("https://idp.example/auth", out + err)
            self.assertIn("Me", out)
            self.assertIn("+09:00", out)

    def test_login_missing_child_token_exits_1_no_traceback(self):
        with FakeImmich() as f:
            immich_routes(f)
            f.routes[("POST", "/api/sessions")] = (201, {"id": "x"})
            f.routes[("POST", "/api/auth/logout")] = (200, {})
            port = free_port()
            with mock.patch.object(cli.webbrowser, "open", side_effect=browser_to(port, "code=c&state=S1")):
                code, _, err = self.run_cli(["login"], f.url, {"IMMICH_API_PORT": str(port)})
            self.assertEqual(code, 1)
            self.assertNotIn("Traceback", err)
            self.assertEqual(len([r for r in f.requests if r.path == "/api/auth/logout"]), 1)

    def test_login_unwritable_state_exits_1_no_traceback(self):
        with FakeImmich() as f:
            immich_routes(f)
            f.routes[("POST", "/api/auth/logout")] = (200, {})
            port = free_port()
            blocker = Path(self.tmp.name) / "blocker"
            blocker.write_text("")  # 状態ディレクトリの親がファイルなので作れない
            with mock.patch.object(cli.webbrowser, "open", side_effect=browser_to(port, "code=c&state=S1")):
                code, _, err = self.run_cli(
                    ["login"], f.url, {"IMMICH_API_PORT": str(port), "XDG_STATE_HOME": str(blocker)}
                )
            self.assertEqual(code, 1)
            self.assertNotIn("Traceback", err)
            self.assertEqual(len([r for r in f.requests if r.path == "/api/auth/logout"]), 1)

    def test_login_bad_duration_exits_2(self):
        code, _, err = self.run_cli(["login", "--duration", "abc"], "http://127.0.0.1:1")
        self.assertEqual(code, 2)

    def test_login_bad_port_exits_2(self):
        code, _, _ = self.run_cli(["login"], "http://127.0.0.1:1", {"IMMICH_API_PORT": "x"})
        self.assertEqual(code, 2)

    def test_login_failure_exits_1(self):
        with mock.patch.object(session, "login", side_effect=session.LoginError("だめ")):
            code, _, err = self.run_cli(["login"], "http://127.0.0.1:1")
        self.assertEqual(code, 1)
        self.assertIn("だめ", err)
        self.assertNotIn("Traceback", err)

    def test_logout_command(self):
        with FakeImmich() as f:
            f.routes[("DELETE", "/api/sessions/old-parent")] = (204, None)
            self.put_state(f.url)
            code, out, _ = self.run_cli(["logout"], f.url)
            self.assertEqual(code, 0)
            self.assertIn("ログアウト", out)
            self.assertFalse(self.state_file.exists())

    def test_logout_gone_command_explains(self):
        with FakeImmich() as f:
            f.routes[("DELETE", "/api/sessions/old-parent")] = (404, {"message": "Not found"})
            self.put_state(f.url)
            code, out, _ = self.run_cli(["logout"], f.url)
        self.assertEqual(code, 0)
        self.assertIn("見つかりませんでした", out)
        self.assertFalse(self.state_file.exists())

    def test_logout_expired_mentions_settings(self):
        with FakeImmich() as f:
            self.put_state(f.url, expires_in=-10)
            code, out, err = self.run_cli(["logout"], f.url)
            self.assertEqual(code, 0)
            self.assertIn("ログイン中のデバイス", out + err)

    def test_status_command(self):
        with FakeImmich() as f:
            f.routes[("GET", "/api/users/me")] = (200, {"name": "Me"})
            self.put_state(f.url)
            code, out, _ = self.run_cli(["status"], f.url)
            self.assertEqual(code, 0)
            self.assertIn("Me", out)
            self.assertIn("+09:00", out)
            self.assertNotIn("old-child", out)

    def test_status_not_logged_in_exits_3(self):
        code, out, _ = self.run_cli(["status"], "http://127.0.0.1:1")
        self.assertEqual(code, 3)
        self.assertIn("ログインしていません", out)

    def test_status_expired_exits_3(self):
        self.put_state("http://127.0.0.1:1", expires_in=-5)
        code, out, _ = self.run_cli(["status"], "http://127.0.0.1:1")
        self.assertEqual(code, 3)
        self.assertIn("期限が切れ", out)


if __name__ == "__main__":
    unittest.main()
