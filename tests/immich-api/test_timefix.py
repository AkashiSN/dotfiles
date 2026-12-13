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
from fake_immich import FakeImmich  # noqa: E402


def asset(i, name=None, created="2019-08-12T05:03:00.000Z", original=None, stack=None):
    exif = {}
    if original is not None:
        exif["dateTimeOriginal"] = original
    return {"id": i, "originalFileName": name or i + ".JPG", "fileCreatedAt": created,
            "exifInfo": exif, "stack": stack, "isTrashed": False}


class TimefixCliTest(unittest.TestCase):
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

    def puts(self, srv):
        return [r for r in srv.requests if r.method == "PUT"]

    def serve_stacked(self, srv):
        stack = {"id": "s", "assetCount": 2, "primaryAssetId": "a"}
        a, raw = asset("a", "A.JPG", stack=stack), asset("a-raw", "A.CR2", stack=stack)
        srv.routes[("GET", "/api/assets/a")] = (200, a)
        srv.routes[("GET", "/api/stacks/s")] = (200, {"id": "s", "assets": [a, raw]})
        srv.routes[("PUT", "/api/assets")] = (204, None)

    def test_set_time_requires_offset(self):
        code, _, err = self.run_cli(["set-time", "2019-08-12T14:03", "--ids", "a"], "http://127.0.0.1:1")
        self.assertEqual(code, 2)
        self.assertIn("オフセット", err)

    def test_set_time_needs_value_or_from(self):
        code, _, _ = self.run_cli(["set-time", "--ids", "a"], "http://127.0.0.1:1")
        self.assertEqual(code, 2)

    def test_set_time_needs_ids(self):
        code, _, _ = self.run_cli(["set-time", "2019-08-12T14:03:00+09:00"], "http://127.0.0.1:1")
        self.assertEqual(code, 2)

    def test_set_time_from_asset(self):
        with FakeImmich() as srv:
            self.serve_stacked(srv)
            srv.routes[("GET", "/api/assets/b")] = (200, asset("b", original="2019-08-12T05:03:00.000+00:00"))
            code, _, _ = self.run_cli(["set-time", "--from", "b", "--ids", "a", "--apply"], srv.url)
            puts = self.puts(srv)
        self.assertEqual(code, 0)
        self.assertEqual(puts[0].body["dateTimeOriginal"], "2019-08-12T14:03:00.000+09:00")

    def test_set_time_from_falls_back_to_file_created(self):
        with FakeImmich() as srv:
            self.serve_stacked(srv)
            srv.routes[("GET", "/api/assets/b")] = (200, asset("b", created="2019-08-12T05:03:00.000Z", original="2019-08-12T14:03:00"))
            code, _, _ = self.run_cli(["set-time", "--from", "b", "--ids", "a", "--apply"], srv.url)
            puts = self.puts(srv)
        self.assertEqual(code, 0)
        self.assertEqual(puts[0].body["dateTimeOriginal"], "2019-08-12T14:03:00.000+09:00")

    def test_set_time_from_unusable_exits_1(self):
        with FakeImmich() as srv:
            self.serve_stacked(srv)
            srv.routes[("GET", "/api/assets/b")] = (200, asset("b", created="2019-08-12T05:03:00", original=None))
            code, _, err = self.run_cli(["set-time", "--from", "b", "--ids", "a", "--apply"], srv.url)
            puts = self.puts(srv)
        self.assertEqual(code, 1)
        self.assertEqual(puts, [])
        self.assertIn("b", err)

    def test_set_time_includes_stack_members(self):
        with FakeImmich() as srv:
            self.serve_stacked(srv)
            code, _, _ = self.run_cli(["set-time", "2019-08-12T14:03:00+09:00", "--ids", "a", "--apply"], srv.url)
            puts = self.puts(srv)
        self.assertEqual(code, 0)
        self.assertEqual(puts[0].body["ids"], ["a", "a-raw"])

    def test_set_time_dry_run_sends_nothing(self):
        with FakeImmich() as srv:
            self.serve_stacked(srv)
            code, out, _ = self.run_cli(["set-time", "2019-08-12T15:00:00+09:00", "--ids", "a"], srv.url)
            puts = self.puts(srv)
        self.assertEqual(code, 0)
        self.assertEqual(puts, [])
        self.assertIn("A.JPG: 2019-08-12 14:03:00 JST → 2019-08-12 15:00:00 JST", out)
        self.assertIn("2 件", out)
        self.assertIn("--apply", out)

    def test_set_time_unknown_current_shows_fumei(self):
        with FakeImmich() as srv:
            srv.routes[("GET", "/api/assets/a")] = (200, asset("a", created="2019-08-12T05:03:00"))
            code, out, _ = self.run_cli(["set-time", "2019-08-12T15:00:00+09:00", "--ids", "a"], srv.url)
        self.assertEqual(code, 0)
        self.assertIn("不明 → 2019-08-12 15:00:00 JST", out)

    def test_set_time_apply_failure_exits_1(self):
        with FakeImmich() as srv:
            self.serve_stacked(srv)
            srv.routes[("PUT", "/api/assets")] = (400, {"message": "bad"})
            code, out, err = self.run_cli(["set-time", "2019-08-12T15:00:00+09:00", "--ids", "a", "--apply"], srv.url)
        self.assertEqual(code, 1)
        self.assertIn("HTTP 400", err)

    def test_401_exits_3(self):
        with FakeImmich() as srv:
            srv.routes[("GET", "/api/assets/a")] = (401, {"message": "no"})
            code, _, _ = self.run_cli(["set-time", "2019-08-12T15:00:00+09:00", "--ids", "a"], srv.url)
        self.assertEqual(code, 3)

    def test_shift_requires_scope(self):
        code, _, _ = self.run_cli(["shift-time", "--by", "+1h"], "http://127.0.0.1:1")
        self.assertEqual(code, 2)

    def test_shift_bad_by_is_usage_error(self):
        code, _, _ = self.run_cli(["shift-time", "--by", "xx", "--ids", "a"], "http://127.0.0.1:1")
        self.assertEqual(code, 2)

    def test_shift_bad_taken_after_is_usage_error(self):
        code, _, err = self.run_cli(["shift-time", "--by", "1h", "--taken-after", "2019-08-12"], "http://127.0.0.1:1")
        self.assertEqual(code, 2)
        self.assertIn("オフセット", err)

    def test_shift_sends_relative_minutes(self):
        with FakeImmich() as srv:
            self.serve_stacked(srv)
            code, _, _ = self.run_cli(["shift-time", "--by", "+1h30m", "--ids", "a", "--apply"], srv.url)
            puts = self.puts(srv)
        self.assertEqual(code, 0)
        self.assertEqual(puts[0].body, {"ids": ["a", "a-raw"], "dateTimeRelative": 90})

    def test_shift_dry_run_shows_shifted_time(self):
        with FakeImmich() as srv:
            self.serve_stacked(srv)
            code, out, _ = self.run_cli(["shift-time", "--by", "-1h", "--ids", "a"], srv.url)
            puts = self.puts(srv)
        self.assertEqual(code, 0)
        self.assertEqual(puts, [])
        self.assertIn("A.JPG: 2019-08-12 14:03:00 JST → 2019-08-12 13:03:00 JST", out)

    def test_shift_by_equals_form(self):
        with FakeImmich() as srv:
            self.serve_stacked(srv)
            code, _, _ = self.run_cli(["shift-time", "--by=-1h", "--ids", "a", "--apply"], srv.url)
            puts = self.puts(srv)
        self.assertEqual(puts[0].body["dateTimeRelative"], -60)

    def test_shift_scope_merges_ids_and_search(self):
        with FakeImmich() as srv:
            self.serve_stacked(srv)
            srv.routes[("POST", "/api/search/metadata")] = (
                200, {"assets": {"items": [asset("a"), asset("c")], "nextCursor": None}})
            code, _, _ = self.run_cli(["shift-time", "--by", "5", "--ids", "a", "--album", "x", "--apply"], srv.url)
            puts = self.puts(srv)
        self.assertEqual(code, 0)
        self.assertEqual(puts[0].body["ids"], ["a", "c", "a-raw"])

    def test_shift_search_without_stack_key_fills_and_expands(self):
        bare = asset("a", "A.JPG")
        del bare["stack"]
        with FakeImmich() as srv:
            self.serve_stacked(srv)
            srv.routes[("POST", "/api/search/metadata")] = (200, {"assets": {"items": [bare], "nextCursor": None}})
            code, _, _ = self.run_cli(["shift-time", "--by", "5", "--album", "x", "--apply"], srv.url)
            puts = self.puts(srv)
        self.assertEqual(code, 0)
        self.assertEqual(puts[0].body["ids"], ["a", "a-raw"])

    def test_shift_unknown_stack_exits_1_without_writing(self):
        bare = asset("a", "A.JPG")
        del bare["stack"]
        with FakeImmich() as srv:
            srv.routes[("POST", "/api/search/metadata")] = (200, {"assets": {"items": [bare], "nextCursor": None}})
            srv.routes[("GET", "/api/assets/a")] = (500, {"message": "x"})
            srv.routes[("PUT", "/api/assets")] = (204, None)
            code, _, err = self.run_cli(["shift-time", "--by", "5", "--album", "x", "--apply"], srv.url)
            puts = self.puts(srv)
        self.assertEqual(code, 1)
        self.assertEqual(puts, [])
        self.assertIn("スタックの有無を確かめられない", err)

    def test_set_time_unknown_stack_exits_1_without_writing(self):
        bare = asset("a", "A.JPG")
        del bare["stack"]
        with FakeImmich() as srv:
            srv.routes[("GET", "/api/assets/a")] = (200, bare)
            srv.routes[("PUT", "/api/assets")] = (204, None)
            code, _, err = self.run_cli(["set-time", "2019-08-12T15:00:00+09:00", "--ids", "a", "--apply"], srv.url)
            puts = self.puts(srv)
        self.assertEqual(code, 1)
        self.assertEqual(puts, [])
        self.assertIn("スタックの有無を確かめられない", err)

    def test_batches_of_500(self):
        items = [asset("i%d" % n) for n in range(1200)]
        with FakeImmich() as srv:
            srv.routes[("POST", "/api/search/metadata")] = (200, {"assets": {"items": items, "nextCursor": None}})
            srv.routes[("PUT", "/api/assets")] = (204, None)
            code, _, _ = self.run_cli(["shift-time", "--by", "1", "--album", "x", "--apply"], srv.url)
            puts = self.puts(srv)
        self.assertEqual(code, 0)
        self.assertEqual([len(p.body["ids"]) for p in puts], [500, 500, 200])

    def test_batch_failure_continues_and_exits_1(self):
        items = [asset("i%d" % n) for n in range(1200)]
        with FakeImmich() as srv:
            srv.routes[("POST", "/api/search/metadata")] = (200, {"assets": {"items": items, "nextCursor": None}})
            srv.routes[("PUT", "/api/assets")] = lambda req: (400, {"message": "bad"}) if "i0" in req.body["ids"] else (204, None)
            code, _, err = self.run_cli(["shift-time", "--by", "1", "--album", "x", "--apply"], srv.url)
            puts = self.puts(srv)
        self.assertEqual(code, 1)
        self.assertEqual(len(puts), 3)
        self.assertIn("500", err)


if __name__ == "__main__":
    unittest.main()
