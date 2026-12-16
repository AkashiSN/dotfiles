import contextlib
import io
import json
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


class FixOffsetScanTest(unittest.TestCase):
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
        self.assertEqual(list(json.loads(json.dumps(data["groups"]))[0]["candidateIds"]), ["bad"])

    def test_scan_without_login(self):
        with FakeImmich() as srv:
            srv.routes[("POST", "/api/search/metadata")] = (401, {"message": "unauthorized"})
            code, _, err = self.run_cli(["fix-offset", "scan"], srv.url)
        self.assertEqual(code, 3)
        self.assertIn("login", err)

    def test_unknown_subcommand_is_usage_error(self):
        code, _, _ = self.run_cli(["fix-offset"], "http://127.0.0.1:1")
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
