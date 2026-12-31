import datetime
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "dot_local", "libexec", "immich-api"))
sys.path.insert(0, os.path.dirname(__file__))

import client  # noqa: E402
import library  # noqa: E402
import offset  # noqa: E402
from fake_immich import FakeImmich  # noqa: E402

KISS = "Canon EOS Kiss X4"


def asset(i, name, model=KISS, dto="2010-06-05T02:40:00+00:00", make="Canon"):
    exif = {}
    if make:
        exif["make"] = make
    if model:
        exif["model"] = model
    if dto:
        exif["dateTimeOriginal"] = dto
    return {"id": i, "originalFileName": name, "exifInfo": exif}


START = datetime.datetime(2010, 6, 5, 2, 39, tzinfo=datetime.timezone.utc)


def at(minute, plus_hours=0):
    """02:00Z から minute 分後（+ plus_hours 時間）の ISO 8601。"""
    t = START.replace(minute=0) + datetime.timedelta(minutes=minute, hours=plus_hours)
    return t.isoformat()


def base(numbers=range(1278, 1287), exts=("JPG", "CR2"), skip=()):
    """Kiss X4 の基準の写真。番号ごとに 1 分刻み。"""
    out = []
    for n in numbers:
        for ext in exts:
            if (n, ext) in skip:
                continue
            out.append(asset("%d-%s" % (n, ext), "IMG_%04d.%s" % (n, ext), dto=at(39 + n - 1278)))
    return out


def replace(assets, aid, dto):
    return [dict(a, exifInfo=dict(a["exifInfo"], dateTimeOriginal=dto)) if a["id"] == aid else a for a in assets]


def detect(assets):
    return offset.detect(offset.shots(assets))


class DetectTest(unittest.TestCase):
    def test_detects_jpeg_only_shift(self):
        a = replace(base(), "1282-JPG", "2010-06-05T11:43:00+00:00")
        cands = detect(a)
        self.assertEqual([c.shot.id for c in cands], ["1282-JPG"])
        self.assertAlmostEqual(cands[0].diff_hours, 9.0, places=1)
        self.assertEqual(cands[0].fixed, datetime.datetime(2010, 6, 5, 2, 43, tzinfo=datetime.timezone.utc))

    def test_both_files_shifted(self):
        a = replace(replace(base(), "1282-JPG", "2010-06-05T11:43:00+00:00"), "1282-CR2", "2010-06-05T11:43:00+00:00")
        self.assertEqual(sorted(c.shot.id for c in detect(a)), ["1282-CR2", "1282-JPG"])

    def test_needs_four_neighbors(self):
        a = [asset("a", "IMG_1280.JPG", dto=at(40)), asset("b", "IMG_1281.JPG", dto=at(41)),
             asset("c", "IMG_1283.JPG", dto=at(43)),
             asset("x", "IMG_1282.JPG", dto="2010-06-05T11:42:00+00:00")]
        self.assertEqual(detect(a), [])
        a.append(asset("d", "IMG_1284.JPG", dto=at(44)))
        self.assertEqual([c.shot.id for c in detect(a)], ["x"])

    def test_eight_and_ten_hours_inclusive(self):
        cases = [("2010-06-05T10:43:00+00:00", True),    # +8h
                 ("2010-06-05T12:43:00+00:00", True),    # +10h
                 ("2010-06-05T10:42:00+00:00", False),   # +7h59m
                 ("2010-06-05T12:44:00+00:00", False)]   # +10h01m
        for dto, expected in cases:
            a = replace(base(), "1282-JPG", dto)
            self.assertEqual(bool(detect(a)), expected, dto)

    def test_number_wrap_is_not_neighbor(self):
        old = [asset("o%d" % n, "IMG_%04d.JPG" % n, dto="2015-06-05T02:%02d:00+00:00" % (n - 5720))
               for n in range(5760, 5767) if n != 5763]
        new = asset("new", "IMG_5763.JPG", dto="2018-06-05T11:43:00+00:00")
        self.assertEqual(detect(old + [new]), [])

    def test_other_camera_is_not_neighbor(self):
        a = replace(base(), "1282-JPG", "2010-06-05T11:43:00+00:00")
        for x in a:
            if x["id"] != "1282-JPG":
                x["exifInfo"]["model"] = "Canon EOS 70D"
        self.assertEqual(detect(a), [])


class ShotsTest(unittest.TestCase):
    def test_shots_skips_unusable(self):
        a = [asset("ok", "IMG_0001.JPG"),
             asset("dsc", "DSC_0001.JPG"),
             asset("nomake", "IMG_0002.JPG", make=None),
             asset("nodto", "IMG_0003.JPG", dto=None),
             asset("naive", "IMG_0004.JPG", dto="2010-06-05T02:40:00")]
        got = offset.shots(a)
        self.assertEqual([s.id for s in got], ["ok"])
        self.assertEqual(got[0].camera, KISS)
        self.assertEqual(got[0].number, 1)

    def test_shots_skips_apple(self):
        # iPhone も IMG_nnnn の連番だが、撮影時刻をタイムゾーン付きで記録するので判定しない。
        a = [asset("ok", "IMG_0001.JPG"),
             asset("iphone", "IMG_0002.HEIC", make="Apple", model="iPhone 15 Pro Max"),
             asset("iphone-lower", "IMG_0003.JPG", make="apple", model="iPhone 7")]
        self.assertEqual([s.id for s in offset.shots(a)], ["ok"])

    def test_camera_name_does_not_repeat_make(self):
        a = [asset("canon", "IMG_0001.JPG"),
             asset("other", "IMG_0002.JPG", make="NIKON CORPORATION", model="D750")]
        self.assertEqual([s.camera for s in offset.shots(a)], [KISS, "NIKON CORPORATION D750"])

    def test_parse_name(self):
        self.assertEqual(offset.parse_name("_mg_5763.cr2"), 5763)
        self.assertEqual(offset.parse_name("IMG_1282.JPG"), 1282)
        self.assertIsNone(offset.parse_name("IMG_12.JPG"))
        self.assertIsNone(offset.parse_name("DSC_0001.JPG"))


def shifted_set(*numbers):
    """番号 1270〜1309 の JPG のうち、指定した番号だけ +9h にしたもの。"""
    a = base(range(1270, 1310), exts=("JPG",))
    for n in numbers:
        a = replace(a, "%d-JPG" % n, at(39 + n - 1278, plus_hours=9))
    return a


class GroupTest(unittest.TestCase):
    def groups(self, a):
        shots = offset.shots(a)
        return offset.group(offset.detect(shots), shots)

    def test_group_splits_by_number_gap(self):
        a = shifted_set(1282, 1300)
        gs = self.groups(a)
        self.assertEqual([g.candidate_ids for g in gs], [["1282-JPG"], ["1300-JPG"]])
        a = shifted_set(1282, 1290)
        gs = self.groups(a)
        self.assertEqual([g.candidate_ids for g in gs], [["1282-JPG", "1290-JPG"]])

    def test_group_neighbors(self):
        a = shifted_set(1282)
        (g,) = self.groups(a)
        self.assertEqual(g.neighbor_ids, ["%d-JPG" % n for n in range(1277, 1288)])
        self.assertEqual(g.candidate_ids, ["1282-JPG"])
        self.assertEqual(g.camera, KISS)

    def test_group_key_is_stable(self):
        (g1,) = self.groups(shifted_set(1282))
        (g2,) = self.groups(list(reversed(shifted_set(1282))))
        self.assertEqual(g1.key, g2.key)
        self.assertEqual(g1.key, "%s|1282-1282|2010-06-05" % KISS)

    def test_group_number_wrap_does_not_fragment(self):
        # 同じ機種で番号が一周し、2010 年と 2013 年に同じ番号 100〜119 がある。全部が候補。
        shots, cands = [], []
        for year in (2010, 2013):
            t0 = datetime.datetime(year, 6, 5, 11, 0, tzinfo=datetime.timezone.utc)
            for n in range(100, 120):
                s = offset.Shot("%d-%d" % (year, n), "IMG_%04d.JPG" % n, "Canon " + KISS, n,
                                t0 + datetime.timedelta(minutes=n))
                shots.append(s)
                cands.append(offset.Candidate(s, 9.0, s.taken - datetime.timedelta(hours=9)))
        gs = offset.group(cands, shots)
        self.assertEqual([len(g.candidate_ids) for g in gs], [20, 20])
        for g in gs:
            years = {i.split("-")[0] for i in g.candidate_ids + g.neighbor_ids}
            self.assertEqual(len(years), 1, g.key)
            self.assertEqual(len(g.neighbor_ids), 20)


TAKEN = "2010-06-05T11:43:06+00:00"
FIXED = "2010-06-05T11:43:06+09:00"  # 保存の fixed（taken − 9h の瞬間）
FIXED_PUT = "2010-06-05T11:43:06.000+09:00"


def apply_data(*ids):
    return {"assets": {i: {"name": "IMG_%s.JPG" % i, "taken": TAKEN, "fixed": FIXED} for i in ids},
            "written": []}


def get_route(values):
    """id -> GET の dateTimeOriginal。"""
    return {("GET", "/api/assets/%s" % i): (200, {"id": i, "exifInfo": {"dateTimeOriginal": v}})
            for i, v in values.items()}


class ApplyFixTest(unittest.TestCase):
    def apply(self, srv, data, ids):
        c = client.Client(srv.url, "tok")
        return offset.apply_fix(c, data, ids, progress=lambda *a: None)

    def puts(self, srv):
        return [r for r in srv.requests if r.method == "PUT"]

    def test_apply_writes_minus_nine_hours(self):
        data = apply_data("a")
        with FakeImmich() as srv:
            srv.routes.update(get_route({"a": "2010-06-05T11:43:06.000Z"}))
            srv.routes[("PUT", "/api/assets/a")] = (200, {})
            r = self.apply(srv, data, ["a"])
            self.assertEqual(srv.body_of("PUT", "/api/assets/a"), {"dateTimeOriginal": "2010-06-05T11:43:06.000+09:00"})
        self.assertEqual((r.written, r.already, r.changed, r.failed, r.auth), (["a"], [], [], [], False))
        self.assertEqual(data["written"], ["a"])

    def test_apply_does_not_touch_stack_members(self):
        data = apply_data("a")
        with FakeImmich() as srv:
            srv.routes[("GET", "/api/assets/a")] = (200, {"id": "a", "stack": {"id": "s", "assetCount": 2},
                                                         "exifInfo": {"dateTimeOriginal": "2010-06-05T20:43:06.000+09:00"}})
            srv.routes[("PUT", "/api/assets/a")] = (200, {})
            self.apply(srv, data, ["a"])
            paths = [r.path for r in srv.requests]
        self.assertEqual(paths, ["/api/assets/a", "/api/server/version", "/api/assets/a"])
        self.assertTrue(all("stacks" not in p for p in paths))
        self.assertEqual(self.puts(srv)[0].body, {"dateTimeOriginal": FIXED_PUT})

    def test_instants_are_compared_not_strings(self):
        data = apply_data("a")
        with FakeImmich() as srv:
            srv.routes.update(get_route({"a": "2010-06-05T20:43:06.000+09:00"}))  # taken と同じ瞬間（別表記）
            srv.routes[("PUT", "/api/assets/a")] = (200, {})
            r = self.apply(srv, data, ["a"])
        self.assertEqual(r.written, ["a"])

    def test_already_fixed_is_marked_written(self):
        data = apply_data("a")
        with FakeImmich() as srv:
            srv.routes.update(get_route({"a": "2010-06-05T02:43:06.000Z"}))
            r = self.apply(srv, data, ["a"])
            self.assertEqual(self.puts(srv), [])
        self.assertEqual((r.already, r.written), (["a"], []))
        self.assertEqual(data["written"], ["a"])

    def test_changed_since_scan_is_skipped(self):
        data = apply_data("a", "b", "c")
        with FakeImmich() as srv:
            srv.routes.update(get_route({"a": "2011-01-01T00:00:00.000Z", "b": None, "c": "garbage"}))
            r = self.apply(srv, data, ["a", "b", "c"])
            self.assertEqual(self.puts(srv), [])
        self.assertEqual(r.changed, ["a", "b", "c"])
        self.assertEqual(data["written"], [])

    def test_api_error_continues(self):
        data = apply_data("a", "b")
        with FakeImmich() as srv:
            srv.routes.update(get_route({"a": "2010-06-05T11:43:06.000Z", "b": "2010-06-05T11:43:06.000Z"}))
            srv.routes[("PUT", "/api/assets/a")] = (500, {"message": "boom"})
            srv.routes[("PUT", "/api/assets/b")] = (200, {})
            r = self.apply(srv, data, ["a", "b"])
        self.assertEqual([i for i, _ in r.failed], ["a"])
        self.assertIn("500", r.failed[0][1])
        self.assertEqual((r.written, data["written"]), (["b"], ["b"]))

    def test_auth_error_keeps_written(self):
        data = apply_data("a", "b", "c")
        with FakeImmich() as srv:
            srv.routes.update(get_route({"a": "2010-06-05T11:43:06.000Z", "c": "2010-06-05T11:43:06.000Z"}))
            srv.routes[("GET", "/api/assets/b")] = (401, {"message": "unauthorized"})
            srv.routes[("PUT", "/api/assets/a")] = (200, {})
            r = self.apply(srv, data, ["a", "b", "c"])
            self.assertFalse(any(q.path == "/api/assets/c" for q in srv.requests))
        self.assertTrue(r.auth)
        self.assertEqual((r.written, data["written"]), (["a"], ["a"]))

    def test_progress_every_500(self):
        data = apply_data(*["x%d" % k for k in range(501)])
        calls = []
        with FakeImmich() as srv:
            srv.routes.update(get_route({i: "2011-01-01T00:00:00.000Z" for i in data["assets"]}))
            offset.apply_fix(client.Client(srv.url, "tok"), data, list(data["assets"]), progress=lambda *a: calls.append(a))
        self.assertEqual(calls, [(500, 501)])

    def test_apply_aborts_after_consecutive_failures(self):
        ids = ["x%d" % k for k in range(7)]
        data = apply_data(*ids)
        with FakeImmich() as srv, mock.patch.object(library, "_sleep"):
            for i in ids:
                srv.routes[("GET", "/api/assets/%s" % i)] = (500, {"message": "boom"})
            r = self.apply(srv, data, ids)
            attempted = sorted({q.path for q in srv.requests})
        self.assertEqual(attempted, ["/api/assets/%s" % i for i in ids[:5]])
        self.assertEqual([i for i, _ in r.failed], ids[:5])
        self.assertEqual(r.aborted, ids[5:])
        self.assertEqual((r.written, data["written"]), ([], []))

    def test_apply_success_resets_failure_streak(self):
        ids = ["x%d" % k for k in range(9)]
        data = apply_data(*ids)
        with FakeImmich() as srv, mock.patch.object(library, "_sleep"):
            for i in ids:
                srv.routes[("GET", "/api/assets/%s" % i)] = (500, {"message": "boom"})
            srv.routes.update(get_route({"x4": "2011-01-01T00:00:00.000Z"}))  # 5 件目は応答がある
            r = self.apply(srv, data, ids)
        self.assertEqual(r.aborted, [])
        self.assertEqual(len(r.failed), 8)
        self.assertEqual(r.changed, ["x4"])


if __name__ == "__main__":
    unittest.main()
