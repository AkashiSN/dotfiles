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
import dupes  # noqa: E402
from fake_immich import FakeImmich  # noqa: E402


def da(i, created="2019-08-12T05:03:00.000Z", original=None, checksum=None, stack=None, size=3 * 1024 * 1024,
       name="IMG_1.JPG"):
    exif = {"fileSizeInByte": size, "exifImageWidth": 4000, "exifImageHeight": 3000}
    if original is not None:
        exif["dateTimeOriginal"] = original
    return {"id": i, "originalFileName": name, "checksum": checksum or "ck-" + i,
            "fileCreatedAt": created, "exifInfo": exif, "stack": stack}


def group(dup_id, assets, suggested):
    return {"duplicateId": dup_id, "assets": assets, "suggestedKeepAssetIds": suggested}


class SummarizeTest(unittest.TestCase):
    def test_date_mismatch_flag(self):
        g = group("d", [da("a", created="2019-08-12T05:03:00.000Z"), da("b", created="2019-08-12T05:05:00.000Z")], ["a"])
        self.assertTrue(dupes.summarize(g, None)["dateMismatch"])
        g = group("d", [da("a", created="2019-08-12T05:03:00.000Z"), da("b", created="2019-08-12T14:03:30.000+09:00")], ["a"])
        self.assertFalse(dupes.summarize(g, None)["dateMismatch"])
        g = group("d", [da("a", created="2019-08-12T05:03:00.000Z"), da("b", created="2019-08-12T14:03:00.000+09:00")], ["a"])
        self.assertFalse(dupes.summarize(g, None)["dateMismatch"])

    def test_unknown_instants_are_not_mismatch(self):
        g = group("d", [da("a"), da("b", created="2020-01-01T00:00:00")], ["a"])
        self.assertFalse(dupes.summarize(g, None)["dateMismatch"])

    def test_takeout_mark_from_index(self):
        g = group("d", [da("a"), da("b")], ["a"])
        s = dupes.summarize(g, {"ck-b": {}})
        self.assertEqual([a["takeout"] for a in s["assets"]], [False, True])
        self.assertEqual([a["takeout"] for a in dupes.summarize(g, None)["assets"]], [False, False])

    def test_asset_fields(self):
        g = group("d", [da("a", stack={"id": "s"})], ["a"])
        a = dupes.summarize(g, None)["assets"][0]
        self.assertEqual((a["name"], a["resolution"], a["stacked"], a["suggested"]), ("IMG_1.JPG", "4000×3000", True, True))
        self.assertEqual(a["takenJst"], "2019-08-12 14:03:00 JST")

    def test_format_size(self):
        self.assertEqual(dupes.format_size(3355443), "3.2MB")
        self.assertEqual(dupes.format_size(None), "?")


class ResolvePlanTest(unittest.TestCase):
    def test_resolve_suggested(self):
        gs = [group("d", [da("a"), da("b"), da("c")], ["a", "c"])]
        plan, skipped = dupes.resolve_plan(gs, None, True)
        self.assertEqual(plan, [{"duplicateId": "d", "keepAssetIds": ["a", "c"], "trashAssetIds": ["b"]}])
        self.assertEqual(skipped, [])

    def test_resolve_skips_stacked_trash(self):
        gs = [group("d", [da("a"), da("b", stack={"id": "s"})], ["a"])]
        plan, skipped = dupes.resolve_plan(gs, None, True)
        self.assertEqual(plan, [])
        self.assertEqual(skipped, [("d", "ゴミ箱へ送る側がスタックに入っている")])

    def test_planner_skips_missing_stack_key(self):
        gs = [group("d", [da("a"), nostack(da("b"))], ["a"])]
        plan, skipped = dupes.resolve_plan(gs, None, True)
        self.assertEqual((plan, skipped), ([], [("d", "スタックの有無を確かめられない")]))

    def test_stacked_keep_is_fine(self):
        gs = [group("d", [da("a", stack={"id": "s"}), da("b")], ["a"])]
        plan, _ = dupes.resolve_plan(gs, None, True)
        self.assertEqual(len(plan), 1)

    def test_suggested_empty_keep_skipped(self):
        gs = [group("d", [da("a"), da("b")], [])]
        plan, skipped = dupes.resolve_plan(gs, None, True)
        self.assertEqual((plan, skipped), ([], [("d", "残すものが組に無い")]))

    def test_resolve_keep_must_be_member(self):
        gs = [group("d", [da("a"), da("b")], ["a"])]
        with self.assertRaises(ValueError):
            dupes.resolve_plan(gs, {"d": ["zzz"]}, False)
        with self.assertRaises(ValueError):
            dupes.resolve_plan(gs, {"nope": ["a"]}, False)

    def test_explicit_keep(self):
        gs = [group("d", [da("a"), da("b")], ["a"]), group("e", [da("x"), da("y")], ["x"])]
        plan, _ = dupes.resolve_plan(gs, {"d": ["b"]}, False)
        self.assertEqual(plan, [{"duplicateId": "d", "keepAssetIds": ["b"], "trashAssetIds": ["a"]}])


class TargetTest(unittest.TestCase):
    def test_is_target(self):
        same = group("d", [da("a", name="IMG_1.JPG"), da("b", name="img_1.jpeg")], ["a"])
        self.assertTrue(dupes.is_target(same))
        self.assertFalse(dupes.is_target(group("d", [da("a", name="IMG_1.JPG"), da("b", name="IMG_1.CR2")], ["a"])))
        self.assertFalse(dupes.is_target(group("d", [da("a", name="IMG_1902.CR2"), da("b", name="IMG_1903.CR2")], ["a"])))
        three = group("d", [da("a"), da("b"), da("c", name="IMG_2.JPG")], ["a"])
        self.assertFalse(dupes.is_target(three))

    def test_plan_skips_jpeg_and_raw_pair(self):
        gs = [group("d", [da("a", name="IMG_1282.JPG"), da("b", name="IMG_1282.CR2")], ["a"])]
        for suggested, keep in ((True, None), (False, {"d": ["a"]})):
            plan, skipped = dupes.resolve_plan(gs, keep, suggested)
            self.assertEqual((plan, skipped), ([], [("d", dupes.SKIP_NAME_DIFFERS)]))

    def test_plan_skips_burst_and_partial_match(self):
        gs = [group("d", [da("a", name="IMG_1902.CR2"), da("b", name="IMG_1903.CR2")], ["a"]),
              group("e", [da("x"), da("y"), da("z", name="IMG_2.JPG")], ["x"])]
        plan, skipped = dupes.resolve_plan(gs, None, True)
        self.assertEqual(plan, [])
        self.assertEqual([d for d, _ in skipped], ["d", "e"])

    def test_plan_resolves_case_and_jpeg_variants(self):
        gs = [group("d", [da("a", name="IMG_1.JPG"), da("b", name="img_1.jpeg")], ["a"])]
        plan, skipped = dupes.resolve_plan(gs, None, True)
        self.assertEqual((len(plan), skipped), (1, []))


def nostack(a):
    a = dict(a)
    del a["stack"]
    return a


class DupesCliTest(unittest.TestCase):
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

    def serve(self, srv, trash=True, groups=None):
        groups = groups if groups is not None else [group("d", [da("a"), da("b")], ["a"])]
        srv.routes[("GET", "/api/duplicates")] = (200, groups)
        srv.routes[("GET", "/api/server/features")] = (200, {"trash": trash})
        srv.routes[("POST", "/api/duplicates/resolve")] = (200, [{"id": g["duplicateId"], "success": True} for g in groups])
        srv.routes[("PATCH", "/api/assets")] = (204, None)

    def methods(self, srv):
        return [(r.method, r.path) for r in srv.requests]

    def test_list_shows_marks(self):
        with FakeImmich() as srv:
            self.serve(srv, groups=[group("d", [da("a"), da("b", created="2019-08-13T05:03:00.000Z")], ["a"])])
            code, out, _ = self.run_cli(["dupes"], srv.url)
        self.assertEqual(code, 0)
        self.assertIn("IMG_1.JPG", out)
        self.assertIn("3.0MB", out)
        self.assertIn("4000×3000", out)
        self.assertIn("撮影日時が食い違っています", out)
        self.assertIn("同期されることがあります", out)

    def test_list_shows_target_and_counts(self):
        gs = [group("d", [da("a"), da("b")], ["a"]), group("e", [da("x"), da("y", name="IMG_1.CR2")], ["x"])]
        with FakeImmich() as srv:
            self.serve(srv, groups=gs)
            code, out, _ = self.run_cli(["dupes", "list"], srv.url)
        self.assertEqual(code, 0)
        self.assertIn("重複の組: 2 組（解消の対象 1 組、対象外 1 組）", out)
        self.assertIn("[d] ◎解消の対象", out)
        self.assertIn("[e] －対象外", out)

    def test_list_json_has_target(self):
        import json
        gs = [group("d", [da("a"), da("b")], ["a"]), group("e", [da("x"), da("y", name="IMG_1.CR2")], ["x"])]
        with FakeImmich() as srv:
            self.serve(srv, groups=gs)
            _, out, _ = self.run_cli(["dupes", "list", "--json"], srv.url)
        self.assertEqual([g["target"] for g in json.loads(out)], [True, False])

    def test_resolve_cli_skips_jpeg_raw_pair(self):
        gs = [group("d", [da("a", name="IMG_1282.JPG"), da("b", name="IMG_1282.CR2")], ["a"])]
        for argv in (["dupes", "resolve", "--suggested", "--apply"], ["dupes", "resolve", "d", "--keep", "a", "--apply"]):
            with FakeImmich() as srv:
                self.serve(srv, groups=gs)
                code, out, _ = self.run_cli(argv, srv.url)
                sent = self.methods(srv)
            self.assertEqual(code, 0)
            self.assertIn("名前か拡張子が違う", out)
            self.assertNotIn(("POST", "/api/duplicates/resolve"), sent)

    def test_list_json(self):
        import json
        with FakeImmich() as srv:
            self.serve(srv)
            code, out, _ = self.run_cli(["dupes", "list", "--json"], srv.url)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)[0]["duplicateId"], "d")

    def test_resolve_dry_run_sends_nothing(self):
        with FakeImmich() as srv:
            self.serve(srv)
            code, out, _ = self.run_cli(["dupes", "resolve", "d", "--keep", "a"], srv.url)
            sent = self.methods(srv)
        self.assertEqual(code, 0)
        self.assertNotIn(("POST", "/api/duplicates/resolve"), sent)
        self.assertNotIn(("GET", "/api/server/features"), sent)
        self.assertIn("--apply", out)

    def test_resolve_apply_posts(self):
        with FakeImmich() as srv:
            self.serve(srv)
            code, _, _ = self.run_cli(["dupes", "resolve", "d", "--keep", "a", "--apply"], srv.url)
            body = srv.body_of("POST", "/api/duplicates/resolve")
        self.assertEqual(code, 0)
        self.assertEqual(body, {"groups": [{"duplicateId": "d", "keepAssetIds": ["a"], "trashAssetIds": ["b"]}]})

    def test_resolve_apply_checks_trash(self):
        with FakeImmich() as srv:
            self.serve(srv, trash=False)
            code, _, err = self.run_cli(["dupes", "resolve", "--suggested", "--apply"], srv.url)
            sent = self.methods(srv)
            self.assertEqual(code, 1)
            self.assertIn("完全に削除", err)
            self.assertNotIn(("POST", "/api/duplicates/resolve"), sent)
            code, _, _ = self.run_cli(["dupes", "resolve", "--suggested", "--apply", "--force"], srv.url)
        self.assertEqual(code, 0)
        self.assertIsNotNone(srv.body_of("POST", "/api/duplicates/resolve"))

    def test_usage_errors(self):
        u = "http://127.0.0.1:1"
        self.assertEqual(self.run_cli(["dupes", "resolve"], u)[0], 2)
        self.assertEqual(self.run_cli(["dupes", "resolve", "d", "--suggested"], u)[0], 2)
        self.assertEqual(self.run_cli(["dupes", "resolve", "d"], u)[0], 2)
        self.assertEqual(self.run_cli(["dupes", "resolve", "--suggested", "--date-from", "a"], u)[0], 2)

    def test_keep_not_member_exits_2(self):
        with FakeImmich() as srv:
            self.serve(srv)
            code, _, err = self.run_cli(["dupes", "resolve", "d", "--keep", "zzz", "--apply"], srv.url)
            sent = self.methods(srv)
        self.assertEqual(code, 2)
        self.assertNotIn(("POST", "/api/duplicates/resolve"), sent)

    def test_skipped_reported_and_not_sent(self):
        with FakeImmich() as srv:
            self.serve(srv, groups=[group("d", [da("a"), da("b", stack={"id": "s"})], ["a"])])
            code, out, _ = self.run_cli(["dupes", "resolve", "--suggested", "--apply"], srv.url)
            sent = self.methods(srv)
        self.assertEqual(code, 0)
        self.assertIn("ゴミ箱へ送る側がスタックに入っている", out)
        self.assertNotIn(("POST", "/api/duplicates/resolve"), sent)

    def test_resolve_failure_exits_1(self):
        with FakeImmich() as srv:
            self.serve(srv)
            srv.routes[("POST", "/api/duplicates/resolve")] = (200, [{"id": "d", "success": False, "error": "boom"}])
            code, _, err = self.run_cli(["dupes", "resolve", "--suggested", "--apply"], srv.url)
        self.assertEqual(code, 1)
        self.assertIn("boom", err)

    def resolve_with(self, response, groups=None):
        with FakeImmich() as srv:
            self.serve(srv, groups=groups)
            srv.routes[("POST", "/api/duplicates/resolve")] = response
            return self.run_cli(["dupes", "resolve", "--suggested", "--apply"], srv.url)

    def test_resolve_matches_results_by_id(self):
        gs = [group("d", [da("a"), da("b")], ["a"]), group("e", [da("x"), da("y")], ["x"])]
        code, out, err = self.resolve_with((200, [{"id": "e", "success": False, "error": "boom"},
                                                  {"id": "d", "success": True}]), gs)
        self.assertEqual(code, 1)
        self.assertIn("解消しました: 1 組（失敗 1 組、未確認 0 組）", out)
        self.assertIn("組 e を解消できません: boom", err)

    def test_resolve_missing_entry_is_unconfirmed(self):
        gs = [group("d", [da("a"), da("b")], ["a"]), group("e", [da("x"), da("y")], ["x"])]
        code, out, err = self.resolve_with((200, [{"id": "d", "success": True}]), gs)
        self.assertEqual(code, 1)
        self.assertIn("解消しました: 1 組（失敗 0 組、未確認 1 組）", out)
        self.assertIn("組 e は未確認", err)

    def test_resolve_non_list_response_is_unconfirmed(self):
        code, out, err = self.resolve_with((200, {"ok": True}))
        self.assertEqual(code, 1)
        self.assertIn("解消しました: 0 組（失敗 0 組、未確認 1 組）", out)
        self.assertIn("一覧ではない", err)
        code, out, _ = self.resolve_with((204, None))
        self.assertEqual(code, 1)
        self.assertIn("未確認 1 組", out)

    def test_resolve_timeout_after_post_may_have_run(self):
        import time
        import client

        def slow(req):
            time.sleep(0.6)
            return 200, [{"id": "d", "success": True}]
        with mock.patch.object(client, "TIMEOUT_S", 0.2):
            code, out, err = self.resolve_with(slow)
        self.assertEqual(code, 1)
        self.assertIn("解消された可能性があります", err)
        self.assertNotIn("解消しました", out)

    def test_date_from_sets_time_before_resolve(self):
        stack = {"id": "s", "assetCount": 2, "primaryAssetId": "a"}
        a = da("a", stack=stack)
        b = da("b", created="2020-01-01T00:00:00.000Z", original="2019-08-12T14:03:00.000+09:00")
        raw = da("a-raw", stack=stack)
        with FakeImmich() as srv:
            self.serve(srv, groups=[group("d", [a, b], ["a"])])
            srv.routes[("GET", "/api/stacks/s")] = (200, {"id": "s", "assets": [a, raw]})
            code, _, _ = self.run_cli(["dupes", "resolve", "d", "--keep", "a", "--date-from", "b", "--apply"], srv.url)
            sent = self.methods(srv)
            put = srv.body_of("PATCH", "/api/assets")
        self.assertEqual(code, 0)
        self.assertEqual(put["ids"], ["a", "a-raw"])
        self.assertEqual(put["dateTimeOriginal"], "2019-08-12T14:03:00.000+09:00")
        self.assertLess(sent.index(("PATCH", "/api/assets")), sent.index(("POST", "/api/duplicates/resolve")))

    def test_date_from_put_failure_does_not_resolve(self):
        b = da("b", created="2020-01-01T00:00:00.000Z", original="2019-08-12T14:03:00.000+09:00")
        with FakeImmich() as srv:
            self.serve(srv, groups=[group("d", [da("a"), b], ["a"])])
            srv.routes[("PATCH", "/api/assets")] = (400, {"message": "bad"})
            code, _, err = self.run_cli(["dupes", "resolve", "d", "--keep", "a", "--date-from", "b", "--apply"], srv.url)
            sent = self.methods(srv)
        self.assertEqual(code, 1)
        self.assertIn("HTTP 400", err)
        self.assertIn("解消はしていません", err)
        self.assertNotIn(("POST", "/api/duplicates/resolve"), sent)

    def test_missing_stack_key_filled_from_asset_get(self):
        stack = {"id": "s", "assetCount": 2, "primaryAssetId": "b"}
        with FakeImmich() as srv:
            self.serve(srv, groups=[group("d", [nostack(da("a")), nostack(da("b"))], ["a"])])
            srv.routes[("GET", "/api/assets/a")] = (200, da("a"))
            srv.routes[("GET", "/api/assets/b")] = (200, da("b", stack=stack))
            code, out, _ = self.run_cli(["dupes", "resolve", "--suggested", "--apply"], srv.url)
            sent = self.methods(srv)
        self.assertEqual(code, 0)
        self.assertIn("ゴミ箱へ送る側がスタックに入っている", out)
        self.assertNotIn(("POST", "/api/duplicates/resolve"), sent)

    def test_asset_get_failure_skips_group(self):
        with FakeImmich() as srv:
            self.serve(srv, groups=[group("d", [nostack(da("a")), nostack(da("b"))], ["a"])])
            srv.routes[("GET", "/api/assets/a")] = (200, da("a"))
            srv.routes[("GET", "/api/assets/b")] = (500, {"message": "x"})
            code, out, _ = self.run_cli(["dupes", "resolve", "--suggested", "--apply"], srv.url)
            sent = self.methods(srv)
        self.assertEqual(code, 0)
        self.assertIn("スタックの有無を確かめられない", out)
        self.assertNotIn(("POST", "/api/duplicates/resolve"), sent)

    def test_date_from_with_missing_stack_key_expands_after_fill(self):
        stack = {"id": "s", "assetCount": 2, "primaryAssetId": "a"}
        a, raw = da("a", stack=stack), da("a-raw", stack=stack)
        b = nostack(da("b", original="2019-08-12T14:03:00.000+09:00"))
        with FakeImmich() as srv:
            self.serve(srv, groups=[group("d", [nostack(a), b], ["a"])])
            srv.routes[("GET", "/api/assets/a")] = (200, a)
            srv.routes[("GET", "/api/assets/b")] = (200, da("b", original="2019-08-12T14:03:00.000+09:00"))
            srv.routes[("GET", "/api/stacks/s")] = (200, {"id": "s", "assets": [a, raw]})
            code, _, _ = self.run_cli(["dupes", "resolve", "d", "--keep", "a", "--date-from", "b", "--apply"], srv.url)
            put = srv.body_of("PATCH", "/api/assets")
        self.assertEqual(code, 0)
        self.assertEqual(put["ids"], ["a", "a-raw"])

    def test_date_from_dry_run_and_validation(self):
        with FakeImmich() as srv:
            self.serve(srv)
            code, out, _ = self.run_cli(["dupes", "resolve", "d", "--keep", "a", "--date-from", "b"], srv.url)
            self.assertEqual(code, 0)
            self.assertIn("2019-08-12 14:03:00 JST", out)
            self.assertNotIn("PATCH", [m for m, _ in self.methods(srv)])
            code, _, _ = self.run_cli(["dupes", "resolve", "d", "--keep", "a", "--date-from", "zzz"], srv.url)
            self.assertEqual(code, 2)

    def test_date_from_unusable_exits_1(self):
        with FakeImmich() as srv:
            self.serve(srv, groups=[group("d", [da("a"), da("b", created="2019-08-12T05:03:00")], ["a"])])
            code, _, _ = self.run_cli(["dupes", "resolve", "d", "--keep", "a", "--date-from", "b", "--apply"], srv.url)
            sent = self.methods(srv)
        self.assertEqual(code, 1)
        self.assertNotIn(("POST", "/api/duplicates/resolve"), sent)


if __name__ == "__main__":
    unittest.main()
