import contextlib
import io
import os
import stat
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "dot_local", "libexec", "immich-api"))
sys.path.insert(0, os.path.dirname(__file__))

import cli  # noqa: E402
import offset_store  # noqa: E402
from fake_immich import FakeImmich  # noqa: E402


def photo(i, number, taken):
    return {"id": i, "originalFileName": "IMG_%04d.JPG" % number, "isTrashed": False,
            "exifInfo": {"make": "Canon", "model": "EOS Kiss X4", "dateTimeOriginal": taken}}


def library():
    items = [photo("n%d" % k, 1280 + k, "2010-06-05T02:%02d:00.000Z" % (40 + k)) for k in (0, 1, 3, 4, 5)]
    items.append(photo("bad", 1282, "2010-06-05T11:43:06.000Z"))
    return items


class CliTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def run_cli(self, argv, url):
        out, err = io.StringIO(), io.StringIO()
        env = {"IMMICH_URL": url, "XDG_STATE_HOME": self.tmp.name}
        with mock.patch.dict(os.environ, env, clear=True), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(argv)
        return code, out.getvalue(), err.getvalue()


class FixOffsetScanTest(CliTestBase):

    def test_scan_prints_summary_and_saves(self):
        with FakeImmich() as srv:
            srv.routes[("POST", "/api/search/metadata")] = (200, {"assets": {"items": library(), "nextPage": None}})
            code, out, _ = self.run_cli(["fix-offset", "scan"], srv.url)
            self.assertEqual(srv.body_of("POST", "/api/search/metadata")["type"], "IMAGE")
        self.assertEqual(code, 0)
        self.assertIn("候補: 1 件（まとまり 1 個）", out)
        self.assertIn("Canon EOS Kiss X4 2010: 1 件", out)
        self.assertIn("IMG_1282.JPG: 2010-06-05 20:43:06 JST → 2010-06-05 11:43:06 JST", out)
        self.assertIn("fix-offset review", out)
        with mock.patch.dict(os.environ, {"XDG_STATE_HOME": self.tmp.name}):
            data = offset_store.load()
            mode = stat.S_IMODE(os.stat(offset_store.path()).st_mode)
        self.assertEqual(mode, 0o600)
        self.assertEqual(data["groups"][0]["candidateIds"], ["bad"])

    def test_rescan_via_cli_keeps_decisions(self):
        with FakeImmich() as srv:
            srv.routes[("POST", "/api/search/metadata")] = (200, {"assets": {"items": library(), "nextPage": None}})
            self.assertEqual(self.run_cli(["fix-offset", "scan"], srv.url)[0], 0)
            with mock.patch.dict(os.environ, {"XDG_STATE_HOME": self.tmp.name}):
                data = offset_store.load()
                key = data["groups"][0]["key"]
                offset_store.save(dict(data, excluded=["bad"], confirmed=[key]))
            self.assertEqual(self.run_cli(["fix-offset", "scan"], srv.url)[0], 0)
        with mock.patch.dict(os.environ, {"XDG_STATE_HOME": self.tmp.name}):
            data = offset_store.load()
        self.assertEqual((data["excluded"], data["confirmed"]), (["bad"], [key]))

    def test_scan_without_login(self):
        with FakeImmich() as srv:
            srv.routes[("POST", "/api/search/metadata")] = (401, {"message": "unauthorized"})
            code, _, err = self.run_cli(["fix-offset", "scan"], srv.url)
        self.assertEqual(code, 3)
        self.assertIn("login", err)

    def test_unknown_subcommand_is_usage_error(self):
        code, _, err = self.run_cli(["fix-offset"], "http://127.0.0.1:1")
        self.assertEqual(code, 2)
        self.assertIn("review [--port N] [--no-open]", err)
        self.assertIn("apply [--limit N] [--apply]", err)


class FixOffsetApplyTest(CliTestBase):
    def save_data(self, confirmed=True):
        row = lambda n: {"name": "IMG_%04d.JPG" % n, "taken": "2010-06-05T11:43:06+00:00",  # noqa: E731
                         "fixed": "2010-06-05T11:43:06+09:00", "candidate": True}
        data = {"assets": {"a": row(1), "b": row(2), "u": row(50)},
                "groups": [{"key": "g1", "camera": "Canon", "candidateIds": ["a", "b"], "neighborIds": []},
                           {"key": "g2", "camera": "Canon", "candidateIds": ["u"], "neighborIds": []}],
                "confirmed": ["g1"] if confirmed else [], "excluded": [], "written": []}
        with mock.patch.dict(os.environ, {"XDG_STATE_HOME": self.tmp.name}):
            offset_store.save(data)

    def stored(self):
        with mock.patch.dict(os.environ, {"XDG_STATE_HOME": self.tmp.name}):
            return offset_store.load()

    def routes(self, srv):
        for i in "abu":
            srv.routes[("GET", "/api/assets/%s" % i)] = (200, {"id": i, "exifInfo": {"dateTimeOriginal": "2010-06-05T11:43:06.000Z"}})
            srv.routes[("PATCH", "/api/assets/%s" % i)] = (200, {})

    def test_cli_apply_dry_run(self):
        self.save_data()
        with FakeImmich() as srv:
            self.routes(srv)
            code, out, _ = self.run_cli(["fix-offset", "apply"], srv.url)
            self.assertEqual(srv.requests, [])
        self.assertEqual(code, 0)
        self.assertIn("書く: 2 件（確認済み 1 まとまり。未確認 1 まとまりの 1 件は書きません）。書くなら --apply", out)
        self.assertIn("IMG_0001.JPG: 2010-06-05 20:43:06 JST → 2010-06-05 11:43:06 JST", out)

    def test_cli_apply_limit_and_save(self):
        self.save_data()
        with FakeImmich() as srv:
            self.routes(srv)
            code, out, _ = self.run_cli(["fix-offset", "apply", "--limit", "1", "--apply"], srv.url)
            puts = [r.path for r in srv.requests if r.method == "PATCH"]
        self.assertEqual((code, puts), (0, ["/api/assets/a"]))
        self.assertIn("書きました: 1 件 / 既に直っていた: 0 件 / scan の後に変わったので飛ばした: 0 件 / 失敗: 0 件", out)
        self.assertIn("stack-raw", out)
        self.assertEqual(self.stored()["written"], ["a"])

    def test_cli_apply_failure_exit_code(self):
        self.save_data()
        with FakeImmich() as srv:
            self.routes(srv)
            srv.routes[("PATCH", "/api/assets/a")] = (500, {"message": "boom"})
            code, out, err = self.run_cli(["fix-offset", "apply", "--apply"], srv.url)
        self.assertEqual(code, 1)
        self.assertIn("失敗: 1 件", out)
        self.assertIn("IMG_0001.JPG", err)
        self.assertEqual(self.stored()["written"], ["b"])

    def test_cli_apply_auth_saves_and_exits_3(self):
        self.save_data()
        with FakeImmich() as srv:
            self.routes(srv)
            srv.routes[("GET", "/api/assets/b")] = (401, {"message": "no"})
            code, _, err = self.run_cli(["fix-offset", "apply", "--apply"], srv.url)
        self.assertEqual(code, 3)
        self.assertIn("login", err)
        self.assertEqual(self.stored()["written"], ["a"])

    def test_cli_apply_abort_message(self):
        self.save_data()
        with FakeImmich() as srv, mock.patch.object(cli.library, "_sleep"), \
                mock.patch.object(cli.library, "ABORT_AFTER", 1):
            self.routes(srv)
            srv.routes[("GET", "/api/assets/a")] = (500, {"message": "boom"})
            code, out, err = self.run_cli(["fix-offset", "apply", "--apply"], srv.url)
            self.assertFalse(any(q.path == "/api/assets/b" for q in srv.requests))
        self.assertEqual(code, 1)
        self.assertIn("失敗: 1 件", out)
        self.assertIn("打ち切り: 1 件。サーバの様子を見てから同じコマンドを叩き直してください", err)
        self.assertEqual(self.stored()["written"], [])

    def test_apply_without_scan(self):
        code, _, err = self.run_cli(["fix-offset", "apply"], "http://127.0.0.1:1")
        self.assertEqual(code, 1)
        self.assertIn("fix-offset scan", err)


if __name__ == "__main__":
    unittest.main()
