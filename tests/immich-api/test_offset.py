import datetime
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "dot_local", "libexec", "immich-api"))

import offset  # noqa: E402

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
        self.assertEqual(got[0].camera, "Canon " + KISS)
        self.assertEqual(got[0].number, 1)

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
        self.assertEqual(g.camera, "Canon " + KISS)

    def test_group_key_is_stable(self):
        (g1,) = self.groups(shifted_set(1282))
        (g2,) = self.groups(list(reversed(shifted_set(1282))))
        self.assertEqual(g1.key, g2.key)
        self.assertEqual(g1.key, "Canon %s|1282-1282|2010-06-05" % KISS)


if __name__ == "__main__":
    unittest.main()
