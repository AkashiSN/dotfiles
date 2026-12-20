import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "dot_local", "libexec", "immich-api"))
sys.path.insert(0, os.path.dirname(__file__))

import cli  # noqa: E402
import stacking  # noqa: E402
from fake_immich import FakeImmich  # noqa: E402

RAW = stacking.RAW_EXTS_DEFAULT
R_MULTI = "同じ拡張子が複数ある"
R_NOPARTNER = "相方が無い"
R_STACKED = "既にスタックに入っている"
R_NOCAM = "カメラ情報が無い"
R_UNKNOWN = "スタックの有無を確かめられない"
R_FAR = "撮影日時が離れている"
T2015 = "2015-05-03T01:02:03.000Z"
T2026 = "2026-08-10T04:05:06.000Z"


def nostack(x):
    x = dict(x)
    del x["stack"]
    return x


def a(i, name, owner="u1", make="Canon", model="R5", stack=None, created="2024-01-01T00:00:00.000Z", taken=None):
    exif = {}
    if taken is not None:
        exif["dateTimeOriginal"] = taken
    if make is not None:
        exif["make"] = make
    if model is not None:
        exif["model"] = model
    return {"id": i, "originalFileName": name, "ownerId": owner, "exifInfo": exif,
            "stack": stack, "fileCreatedAt": created, "isTrashed": False}


class PlanTest(unittest.TestCase):
    def test_pairs_jpeg_and_cr2_jpeg_first(self):
        g, r = stacking.plan([a("1", "IMG_1.JPG"), a("2", "IMG_1.CR2")], None, RAW, "jpeg", False)
        self.assertEqual(g, [stacking.Group("1", ("1", "2"))])
        self.assertEqual(r, [])

    def test_primary_raw(self):
        g, _ = stacking.plan([a("1", "IMG_1.JPG"), a("2", "IMG_1.CR2")], None, RAW, "raw", False)
        self.assertEqual(g, [stacking.Group("2", ("2", "1"))])

    def test_case_insensitive_stem(self):
        g, _ = stacking.plan([a("1", "img_1.jpg"), a("2", "IMG_1.CR2")], None, RAW, "jpeg", False)
        self.assertEqual(len(g), 1)

    def test_time_is_not_used(self):
        g, _ = stacking.plan([a("1", "IMG_1.JPG", created="2024-01-01T09:00:00.000Z"),
                              a("2", "IMG_1.CR2", created="2024-01-01T00:00:00.000Z")], None, RAW, "jpeg", False)
        self.assertEqual(len(g), 1)

    def test_different_camera_not_paired(self):
        g, r = stacking.plan([a("1", "IMG_1.JPG", model="R5"), a("2", "IMG_1.CR2", model="R6")],
                             None, RAW, "jpeg", False)
        self.assertEqual(g, [])
        self.assertEqual([(x.reason, x.asset_ids) for x in r], [(R_NOPARTNER, ("2",))])

    def test_missing_camera_refused(self):
        g, r = stacking.plan([a("1", "IMG_1.JPG", make=None, model=None),
                              a("2", "IMG_1.CR2", make=None, model=None)], None, RAW, "jpeg", False)
        self.assertEqual(g, [])
        self.assertEqual([(x.reason, x.asset_ids) for x in r], [(R_NOCAM, ("1", "2"))])

    def test_empty_camera_counts_as_missing(self):
        _, r = stacking.plan([a("1", "IMG_1.JPG", make="  "), a("2", "IMG_1.CR2", make="  ")],
                             None, RAW, "jpeg", False)
        self.assertEqual([x.reason for x in r], [R_NOCAM])

    def test_missing_camera_ignore_camera(self):
        g, _ = stacking.plan([a("1", "IMG_1.JPG", make=None, model=None),
                              a("2", "IMG_1.CR2", make="Canon", model="R5")], None, RAW, "jpeg", True)
        self.assertEqual(g, [stacking.Group("1", ("1", "2"))])

    def test_duplicate_extension_refused(self):
        g, r = stacking.plan([a("1", "IMG_1.JPG"), a("3", "IMG_1.jpg"), a("2", "IMG_1.CR2")],
                             None, RAW, "jpeg", False)
        self.assertEqual(g, [])
        self.assertEqual([(x.reason, x.asset_ids) for x in r], [(R_MULTI, ("1", "3", "2"))])

    def test_duplicate_extension_ignore_camera(self):
        g, r = stacking.plan([a("1", "IMG_1.JPG", model="R5"), a("3", "IMG_1.JPG", model="R6"),
                              a("2", "IMG_1.CR2")], None, RAW, "jpeg", True)
        self.assertEqual(g, [])
        self.assertEqual([x.reason for x in r], [R_MULTI])

    def test_already_stacked_refused(self):
        g, r = stacking.plan([a("1", "IMG_1.JPG", stack={"id": "s"}), a("2", "IMG_1.CR2")],
                             None, RAW, "jpeg", False)
        self.assertEqual(g, [])
        self.assertEqual([(x.reason, x.asset_ids) for x in r], [(R_STACKED, ("1", "2"))])

    def test_missing_stack_key_refused(self):
        g, r = stacking.plan([a("1", "IMG_1.JPG"), nostack(a("2", "IMG_1.CR2"))], None, RAW, "jpeg", False)
        self.assertEqual(g, [])
        self.assertEqual([(x.reason, x.asset_ids) for x in r], [(R_UNKNOWN, ("1", "2"))])
        self.assertEqual(stacking.REASON_UNKNOWN_STACK, R_UNKNOWN)

    def test_partner_outside_scope(self):
        g, _ = stacking.plan([a("1", "IMG_1.JPG"), a("2", "IMG_1.CR2")], {"1"}, RAW, "jpeg", False)
        self.assertEqual(g, [stacking.Group("1", ("1", "2"))])

    def test_key_without_start_not_reported(self):
        g, r = stacking.plan([a("1", "IMG_1.JPG"), a("2", "IMG_1.CR2"), a("3", "IMG_2.CR2")],
                             {"1"}, RAW, "jpeg", False)
        self.assertEqual(len(g), 1)
        self.assertEqual(r, [])

    def test_jpeg_alone_not_reported_as_group(self):
        g, r = stacking.plan([a("1", "IMG_1.JPG"), a("2", "IMG_2.JPG"), a("3", "IMG_2.JPEG")],
                             None, RAW, "jpeg", False)
        self.assertEqual((g, r), ([], []))

    def test_raw_alone_has_no_partner(self):
        _, r = stacking.plan([a("2", "IMG_1.cr2")], None, RAW, "jpeg", False)
        self.assertEqual([(x.reason, x.asset_ids) for x in r], [(R_NOPARTNER, ("2",))])

    def test_other_owner_not_paired(self):
        g, _ = stacking.plan([a("1", "IMG_1.JPG", owner="u1"), a("2", "IMG_1.CR2", owner="u2")],
                             None, RAW, "jpeg", False)
        self.assertEqual(g, [])

    def test_raw_ext_option_limits_raws(self):
        g, _ = stacking.plan([a("1", "IMG_1.JPG"), a("2", "IMG_1.NEF")], None, ("CR2",), "jpeg", False)
        self.assertEqual(g, [])

    def test_non_image_extension_ignored(self):
        g, r = stacking.plan([a("1", "IMG_1.PNG"), a("2", "IMG_1.CR2")], None, RAW, "jpeg", False)
        self.assertEqual(g, [])
        self.assertEqual([x.reason for x in r], [R_NOPARTNER])


class TimeTieBreakTest(unittest.TestCase):
    def plan(self, items, primary="jpeg"):
        return stacking.plan(items, None, RAW, primary, False)

    def test_wrap_around_picks_same_second_pair(self):
        g, r = self.plan([a("1", "IMG_0110.JPG", taken=T2015), a("2", "IMG_0110.JPG", taken=T2026),
                          a("3", "IMG_0110.CR2", taken="2026-08-10T13:05:06.000+09:00")])
        self.assertEqual(g, [stacking.Group("2", ("2", "3"), True)])
        self.assertEqual([(x.reason, x.asset_ids) for x in r], [(R_MULTI, ("1",))])

    def test_two_years_two_groups(self):
        g, r = self.plan([a("1", "IMG_1.JPG", taken=T2015), a("2", "IMG_1.JPG", taken=T2026),
                          a("3", "IMG_1.CR2", taken=T2026), a("4", "IMG_1.CR2", taken="2015-05-03T01:02:04.000Z")],
                         primary="raw")
        self.assertEqual(g, [stacking.Group("4", ("4", "1"), True), stacking.Group("3", ("3", "2"), True)])
        self.assertEqual(r, [])

    def test_ambiguous_within_two_seconds_refused(self):
        g, r = self.plan([a("1", "IMG_1.JPG", taken="2026-08-10T04:05:05.000Z"),
                          a("2", "IMG_1.JPG", taken="2026-08-10T04:05:07.000Z"),
                          a("3", "IMG_1.CR2", taken=T2026)])
        self.assertEqual(g, [])
        self.assertEqual([(x.reason, x.asset_ids) for x in r], [(R_MULTI, ("1", "2", "3"))])

    def test_stacked_in_time_pair_refused(self):
        g, r = self.plan([a("1", "IMG_1.JPG", taken=T2015), a("2", "IMG_1.JPG", taken=T2026, stack={"id": "s"}),
                          a("3", "IMG_1.CR2", taken=T2026)])
        self.assertEqual(g, [])
        self.assertEqual([(x.reason, x.asset_ids) for x in r], [(R_STACKED, ("2", "3")), (R_MULTI, ("1",))])

    def test_unknown_stack_in_time_pair_refused(self):
        g, r = self.plan([a("1", "IMG_1.JPG", taken=T2015), nostack(a("2", "IMG_1.JPG", taken=T2026)),
                          a("3", "IMG_1.CR2", taken=T2026)])
        self.assertEqual(g, [])
        self.assertEqual([(x.reason, x.asset_ids) for x in r], [(R_UNKNOWN, ("2", "3")), (R_MULTI, ("1",))])

    def test_missing_time_in_multi_key_refused(self):
        g, r = self.plan([a("1", "IMG_1.JPG"), a("2", "IMG_1.JPG", taken=T2026),
                          a("3", "IMG_1.CR2", taken=T2026), a("4", "IMG_1.CR2")])
        self.assertEqual(g, [stacking.Group("2", ("2", "3"), True)])
        self.assertEqual([(x.reason, x.asset_ids) for x in r], [(R_MULTI, ("1", "4"))])

    def test_offsetless_or_bad_time_is_unusable(self):
        g, r = self.plan([a("1", "IMG_1.JPG", taken="2026-08-10T04:05:06"), a("2", "IMG_1.JPG", taken="x"),
                          a("3", "IMG_1.CR2", taken=T2026)])
        self.assertEqual(g, [])
        self.assertEqual([x.reason for x in r], [R_MULTI])

    def test_single_pair_years_apart_refused(self):
        g, r = self.plan([a("1", "IMG_1.JPG", taken="2023-08-10T04:05:06.000Z"), a("2", "IMG_1.CR2", taken=T2026)])
        self.assertEqual(g, [])
        self.assertEqual([(x.reason, x.asset_ids) for x in r], [(R_FAR, ("1", "2"))])
        self.assertEqual(stacking.REASON_FAR_APART, R_FAR)

    def test_single_pair_nine_hours_apart_paired(self):
        g, r = self.plan([a("1", "IMG_1.JPG", taken="2026-08-10T13:05:06.000Z"), a("2", "IMG_1.CR2", taken=T2026)])
        self.assertEqual(g, [stacking.Group("1", ("1", "2"))])
        self.assertFalse(g[0].by_time)
        self.assertEqual(r, [])

    def test_single_pair_one_time_missing_paired(self):
        g, r = self.plan([a("1", "IMG_1.JPG"), a("2", "IMG_1.CR2", taken=T2026)])
        self.assertEqual(g, [stacking.Group("1", ("1", "2"))])
        self.assertEqual(r, [])

    def test_scope_skips_time_pair_without_start(self):
        items = [a("1", "IMG_1.JPG", taken=T2015), a("2", "IMG_1.JPG", taken=T2026), a("3", "IMG_1.CR2", taken=T2026)]
        g, r = stacking.plan(items, {"1"}, RAW, "jpeg", False)
        self.assertEqual(g, [])
        self.assertEqual([(x.reason, x.asset_ids) for x in r], [(R_MULTI, ("1",))])

    def test_scope_keeps_time_pair_with_start(self):
        items = [a("1", "IMG_1.JPG", taken=T2015), a("2", "IMG_1.JPG", taken=T2026), a("3", "IMG_1.CR2", taken=T2026)]
        g, r = stacking.plan(items, {"3"}, RAW, "jpeg", False)
        self.assertEqual(g, [stacking.Group("2", ("2", "3"), True)])
        self.assertEqual(r, [])

    def test_match_boundary_two_seconds(self):
        g, _ = self.plan([a("1", "IMG_1.JPG", taken="2026-08-10T04:05:08.000Z"), a("2", "IMG_1.JPG", taken=T2015),
                          a("3", "IMG_1.CR2", taken=T2026)])
        self.assertEqual(g, [stacking.Group("1", ("1", "3"), True)])
        g, r = self.plan([a("1", "IMG_1.JPG", taken="2026-08-10T04:05:08.001Z"), a("2", "IMG_1.JPG", taken=T2015),
                          a("3", "IMG_1.CR2", taken=T2026)])
        self.assertEqual(g, [])
        self.assertEqual([x.reason for x in r], [R_MULTI])

    def test_far_boundary_one_day(self):
        g, _ = self.plan([a("1", "IMG_1.JPG", taken="2026-08-11T04:05:06.000Z"), a("2", "IMG_1.CR2", taken=T2026)])
        self.assertEqual(len(g), 1)
        g, r = self.plan([a("1", "IMG_1.JPG", taken="2026-08-11T04:05:07.000Z"), a("2", "IMG_1.CR2", taken=T2026)])
        self.assertEqual(g, [])
        self.assertEqual([x.reason for x in r], [R_FAR])

    def test_chain_refused(self):
        # A と B がどちらも X の 2 秒以内（A↔X, B↔X）なら、どれも組まない
        g, r = self.plan([a("A", "IMG_1.JPG", taken="2026-08-10T04:05:05.000Z"),
                          a("B", "IMG_1.JPG", taken="2026-08-10T04:05:07.500Z"),
                          a("X", "IMG_1.CR2", taken=T2026), a("Y", "IMG_1.CR2", taken="2026-08-10T04:05:09.000Z")])
        self.assertEqual(g, [])
        self.assertEqual([(x.reason, x.asset_ids) for x in r], [(R_MULTI, ("A", "B", "X", "Y"))])

    def test_single_pair_stacked_wins_over_far(self):
        _, r = self.plan([a("1", "IMG_1.JPG", taken=T2015, stack={"id": "s"}), a("2", "IMG_1.CR2", taken=T2026)])
        self.assertEqual([x.reason for x in r], [R_STACKED])


class StackRawCliTest(unittest.TestCase):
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

    def serve(self, srv, items):
        def search(req):
            body = req.body or {}
            if body.get("albumIds"):
                ids = [x for x in items if x["id"] in ("1", "2")]
                return 200, {"assets": {"items": ids, "nextCursor": None}}
            return 200, {"assets": {"items": items, "nextCursor": None}}
        srv.routes[("POST", "/api/search/metadata")] = search

    def pairs(self):
        return [a("1", "A.JPG"), a("2", "A.CR2"), a("3", "B.JPG"), a("4", "B.CR2"), a("5", "C.CR2")]

    def test_dry_run_posts_nothing(self):
        with FakeImmich() as srv:
            self.serve(srv, self.pairs())
            code, out, _ = self.run_cli(["stack-raw"], srv.url)
            posts = [r for r in srv.requests if r.path == "/api/stacks"]
        self.assertEqual(code, 0)
        self.assertEqual(posts, [])
        self.assertIn("2 組", out)
        self.assertIn(R_NOPARTNER, out)
        self.assertIn("C.CR2", out)
        self.assertEqual(len([r for r in srv.requests if r.path == "/api/search/metadata"]), 1)
        self.assertEqual(srv.requests[0].body["type"], "IMAGE")

    def test_failed_stack_lookups_are_summarized_on_stderr(self):
        items = [a("1", "A.JPG"), a("2", "A.CR2")]
        for x in items:
            x.pop("stack", None)
        with FakeImmich() as srv, mock.patch.object(cli.library, "_sleep"):
            self.serve(srv, items)
            srv.routes[("GET", "/api/assets/1")] = (429, {"message": "slow"})
            srv.routes[("GET", "/api/assets/2")] = (404, {"message": "x"})
            code, _, err = self.run_cli(["stack-raw"], srv.url)
        self.assertEqual(code, 0)
        self.assertIn("スタックの確認に失敗: 2 件（404: 1, 429: 1）", err)

    def test_json_output(self):
        with FakeImmich() as srv:
            self.serve(srv, self.pairs())
            code, out, _ = self.run_cli(["stack-raw", "--json", "--primary", "raw"], srv.url)
        data = json.loads(out)
        self.assertEqual(code, 0)
        self.assertEqual(data["groups"][0], {"primaryId": "2", "memberIds": ["2", "1"], "byTime": False})
        self.assertEqual(data["refusals"][0]["reason"], R_NOPARTNER)

    def test_album_scope_limits_starts(self):
        with FakeImmich() as srv:
            self.serve(srv, self.pairs())
            code, out, _ = self.run_cli(["stack-raw", "--album", "x", "--json"], srv.url)
        self.assertEqual([g["primaryId"] for g in json.loads(out)["groups"]], ["1"])
        self.assertEqual(code, 0)

    def test_raw_ext_comma_case_insensitive(self):
        with FakeImmich() as srv:
            self.serve(srv, [a("1", "A.JPG"), a("2", "A.NEF"), a("3", "B.JPG"), a("4", "B.CR2")])
            _, out, _ = self.run_cli(["stack-raw", "--raw-ext", "nef", "--json"], srv.url)
        self.assertEqual([g["primaryId"] for g in json.loads(out)["groups"]], ["1"])

    def test_apply_posts_stacks_and_continues_on_error(self):
        with FakeImmich() as srv:
            self.serve(srv, self.pairs())
            n = []

            def stacks(req):
                n.append(1)
                return (400, {"message": "bad"}) if len(n) == 1 else (201, {"id": "s"})
            srv.routes[("POST", "/api/stacks")] = stacks
            code, out, err = self.run_cli(["stack-raw", "--apply"], srv.url)
            posts = [r.body for r in srv.requests if r.path == "/api/stacks"]
        self.assertEqual(posts, [{"assetIds": ["1", "2"]}, {"assetIds": ["3", "4"]}])
        self.assertEqual(code, 1)
        self.assertIn("HTTP 400", err)

    def test_apply_success_exit_0(self):
        with FakeImmich() as srv:
            self.serve(srv, self.pairs())
            srv.routes[("POST", "/api/stacks")] = (201, {"id": "s"})
            code, out, _ = self.run_cli(["stack-raw", "--apply"], srv.url)
        self.assertEqual(code, 0)

    def stack_posts(self, srv):
        return [r for r in srv.requests if r.path == "/api/stacks"]

    def test_missing_stack_key_filled_then_stacked_refused(self):
        items = [nostack(a("1", "A.JPG")), nostack(a("2", "A.CR2"))]
        with FakeImmich() as srv:
            self.serve(srv, items)
            srv.routes[("GET", "/api/assets/1")] = (200, a("1", "A.JPG"))
            srv.routes[("GET", "/api/assets/2")] = (200, a("2", "A.CR2", stack={"id": "s"}))
            srv.routes[("POST", "/api/stacks")] = (201, {"id": "s2"})
            code, out, _ = self.run_cli(["stack-raw", "--apply", "--json"], srv.url)
            posts = self.stack_posts(srv)
        self.assertEqual(code, 0)
        self.assertEqual(posts, [])
        self.assertEqual(json.loads(out)["refusals"][0]["reason"], R_STACKED)

    def test_missing_stack_key_filled_as_unstacked_pairs(self):
        items = [nostack(a("1", "A.JPG")), a("2", "A.CR2"), nostack(a("9", "Z.JPG"))]
        with FakeImmich() as srv:
            self.serve(srv, items)
            srv.routes[("GET", "/api/assets/1")] = (200, a("1", "A.JPG"))
            srv.routes[("POST", "/api/stacks")] = (201, {"id": "s2"})
            code, _, _ = self.run_cli(["stack-raw", "--apply"], srv.url)
            posts = [r.body for r in self.stack_posts(srv)]
            gets = [r.path for r in srv.requests if r.method == "GET"]
        self.assertEqual(code, 0)
        self.assertEqual(posts, [{"assetIds": ["1", "2"]}])
        # 組の候補でない資産（相方の RAW が無い Z.JPG）までは確かめに行かない
        self.assertEqual(gets, ["/api/assets/1"])

    def test_missing_stack_key_get_fails_refused(self):
        items = [nostack(a("1", "A.JPG")), a("2", "A.CR2")]
        with FakeImmich() as srv:
            self.serve(srv, items)
            srv.routes[("GET", "/api/assets/1")] = (500, {"message": "x"})
            srv.routes[("POST", "/api/stacks")] = (201, {"id": "s2"})
            code, out, _ = self.run_cli(["stack-raw", "--apply"], srv.url)
            posts = self.stack_posts(srv)
        self.assertEqual(code, 0)
        self.assertEqual(posts, [])
        self.assertIn(R_UNKNOWN, out)

    def test_apply_sends_nothing_for_stacked_or_multi(self):
        items = [a("1", "A.JPG", stack={"id": "s"}), a("2", "A.CR2", stack={"id": "s"}),
                 a("3", "B.JPG"), a("4", "B.JPG"), a("5", "B.CR2"),
                 a("6", "C.JPG"), a("7", "C.CR2"), a("8", "C.CR2")]
        items[3]["originalFileName"] = "b.jpg"  # 名前の大小違いでも同じ鍵（JPEG が 2 枚）
        with FakeImmich() as srv:
            self.serve(srv, items)
            srv.routes[("POST", "/api/stacks")] = (201, {"id": "s2"})
            code, out, _ = self.run_cli(["stack-raw", "--apply", "--json"], srv.url)
            posts = self.stack_posts(srv)
        self.assertEqual(code, 0)
        self.assertEqual(posts, [])
        self.assertEqual(sorted(r["reason"] for r in json.loads(out)["refusals"]), sorted([R_STACKED, R_MULTI, R_MULTI]))

    def test_time_tie_break_output_and_apply(self):
        items = [a("1", "IMG_0110.JPG", taken=T2015), a("2", "IMG_0110.JPG", taken=T2026),
                 a("3", "IMG_0110.CR2", taken=T2026),
                 a("4", "IMG_0200.JPG", taken=T2015), a("5", "IMG_0200.CR2", taken=T2026),
                 a("6", "IMG_0300.JPG", taken=T2015), a("7", "IMG_0300.JPG", taken=T2026, stack={"id": "s"}),
                 a("8", "IMG_0300.CR2", taken=T2026)]
        with FakeImmich() as srv:
            self.serve(srv, items)
            code, out, _ = self.run_cli(["stack-raw"], srv.url)
            srv.routes[("POST", "/api/stacks")] = (201, {"id": "s2"})
            code_j, out_j, _ = self.run_cli(["stack-raw", "--apply", "--json"], srv.url)
            posts = [r.body for r in self.stack_posts(srv)]
        self.assertEqual((code, code_j), (0, 0))
        self.assertIn("組める: 1 組", out)
        self.assertIn("うち撮影時刻で同点を割った: 1 組", out)
        self.assertIn("%s: 1 件" % R_FAR, out)
        data = json.loads(out_j)
        self.assertEqual(data["groups"], [{"primaryId": "2", "memberIds": ["2", "3"], "byTime": True}])
        # スタック入りの 7 を含む組は送らない
        self.assertEqual(posts, [{"assetIds": ["2", "3"]}])

    def test_bad_primary_is_usage_error(self):
        code, _, _ = self.run_cli(["stack-raw", "--primary", "x"], "http://127.0.0.1:1")
        self.assertEqual(code, 2)

    def test_offsetless_taken_after_is_usage_error(self):
        code, _, err = self.run_cli(["stack-raw", "--taken-after", "2019-08-12"], "http://127.0.0.1:1")
        self.assertEqual(code, 2)
        self.assertIn("オフセット", err)

    def test_401_exits_3(self):
        with FakeImmich() as srv:
            srv.routes[("POST", "/api/search/metadata")] = (401, {"message": "no"})
            code, _, _ = self.run_cli(["stack-raw"], srv.url)
        self.assertEqual(code, 3)


if __name__ == "__main__":
    unittest.main()
