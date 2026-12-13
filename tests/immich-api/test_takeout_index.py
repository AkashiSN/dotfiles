import base64
import hashlib
import io
import json
import os
import sys
import tarfile
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "dot_local", "libexec", "immich-api"))

import takeout_index as ti  # noqa: E402

D = "Takeout/Google フォト/Photos from 2019/"


def sidecar(title, taken=1565586180, geo=None, exif=None):
    z = {"latitude": 0.0, "longitude": 0.0, "altitude": 0.0}
    return json.dumps(
        {
            "title": title,
            "photoTakenTime": {"timestamp": str(taken), "formatted": "x"},
            "geoData": geo or z,
            "geoDataExif": exif or z,
        }
    ).encode()


def make_tgz(path, members):
    with tarfile.open(path, "w:gz") as tar:
        for name, data in members.items():
            ti_ = tarfile.TarInfo(name)
            ti_.size = len(data)
            tar.addfile(ti_, io.BytesIO(data))


def read_jsonl(path):
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f]


class JoinCase(unittest.TestCase):
    def pair(self, media_name, json_name, title=None, media_folder=D, json_folder=D, taken=100):
        media = [{"path": media_folder + media_name, "size": 1, "sha1": "S1"}]
        meta = [{"path": json_folder + json_name, "title": title, "taken": taken, "geo": None}]
        return ti.join(media, meta)

    def test_plain_sidecar(self):
        res, st = self.pair("a.jpg", "a.jpg.json")
        self.assertEqual(res["S1"]["taken"], 100)
        self.assertEqual(st["matched"], 1)

    def test_numbered_duplicate(self):
        res, _ = self.pair("IMG_1234(1).JPG", "IMG_1234.JPG(1).json")
        self.assertIn("S1", res)

    def test_truncated_46(self):
        name = "x" * 46 + "abcd.jpg"
        self.assertEqual(len(name), 54)
        res, _ = self.pair(name, name[:46] + ".json")
        self.assertIn("S1", res)

    def test_edited_uses_original(self):
        res, _ = self.pair("IMG_1-edited.jpg", "IMG_1.jpg.json")
        self.assertIn("S1", res)
        res, _ = self.pair("IMG_1-編集済み.jpg", "IMG_1.jpg.json")
        self.assertIn("S1", res)

    def test_title_match_when_unique(self):
        res, _ = self.pair("weird.jpg", "other.json", title="weird.jpg")
        self.assertIn("S1", res)
        media = [{"path": D + "w.jpg", "size": 1, "sha1": "S1"}]
        meta = [
            {"path": D + "p.json", "title": "w.jpg", "taken": 1, "geo": None},
            {"path": D + "q.json", "title": "w.jpg", "taken": 2, "geo": None},
        ]
        self.assertEqual(ti.join(media, meta)[0], {})

    def test_live_photo_video(self):
        media = [
            {"path": D + "IMG_9.HEIC", "size": 1, "sha1": "I"},
            {"path": D + "IMG_9.MP4", "size": 1, "sha1": "V"},
        ]
        meta = [{"path": D + "IMG_9.HEIC.json", "title": "IMG_9.HEIC", "taken": 7, "geo": None}]
        res, st = ti.join(media, meta)
        self.assertEqual(res["V"]["taken"], 7)
        self.assertEqual(st["unmatched"], 0)
        # 画像が無ければ動画は組めない
        res, st = ti.join(media[1:], meta)
        self.assertEqual(res, {})
        self.assertEqual(st["unmatched"], 1)

    def test_same_folder_only(self):
        res, st = self.pair("a.jpg", "a.jpg.json", json_folder="Takeout/other/")
        self.assertEqual(res, {})

    def test_sha1_dedup_and_conflict(self):
        media = [
            {"path": "A/a.jpg", "size": 1, "sha1": "S"},
            {"path": "B/a.jpg", "size": 1, "sha1": "S"},
        ]
        meta = [
            {"path": "A/a.jpg.json", "title": "a.jpg", "taken": 1, "geo": None},
            {"path": "B/a.jpg.json", "title": "a.jpg", "taken": 2, "geo": None},
        ]
        res, st = ti.join(media, meta)
        self.assertEqual(len(res), 1)
        self.assertEqual(res["S"]["taken"], 1)
        self.assertEqual(st["conflicts"], 1)

    def test_unmatched_counted(self):
        media = [{"path": D + "a.jpg", "size": 1, "sha1": "S"}, {"path": D + "b.jpg", "size": 1, "sha1": "T"}]
        meta = [{"path": D + "a.jpg.json", "title": "a.jpg", "taken": 1, "geo": None}]
        res, st = ti.join(media, meta)
        self.assertEqual(st["matched"], 1)
        self.assertEqual(st["unmatched"], 1)
        self.assertEqual(st["unmatchedExamples"], [D + "b.jpg"])


class JoinSafetyCase(unittest.TestCase):
    def media(self, *names, folder=D):
        return [{"path": folder + n, "size": 1, "sha1": "S" + n} for n in names]

    def meta(self, *names, folder=D):
        return [{"path": folder + n, "title": None, "taken": 5, "geo": None} for n in names]

    def test_numbered_copy_does_not_take_original_sidecar(self):
        media = self.media("IMG_1.JPG", "IMG_1(1).JPG")
        meta = [{"path": D + "IMG_1.JPG.json", "title": "IMG_1.JPG", "taken": 5, "geo": None}]
        res, st = ti.join(media, meta)
        self.assertEqual(list(res), ["SIMG_1.JPG"])
        self.assertEqual(st["unmatched"], 1)

    def test_46_prefix_collision_is_ambiguous(self):
        a, b = "x" * 46 + "AA.jpg", "x" * 46 + "BB.jpg"
        res, st = ti.join(self.media(a, b), self.meta("x" * 46 + ".json"))
        self.assertEqual(res, {})
        self.assertEqual(st["ambiguous"], 2)
        self.assertEqual(st["unmatched"], 2)

    def test_46_prefix_single_claimant_matches(self):
        a = "x" * 46 + "AA.jpg"
        res, st = ti.join(self.media(a), self.meta("x" * 46 + ".json"))
        self.assertEqual(len(res), 1)
        self.assertEqual(st["ambiguous"], 0)

    def test_live_photo_needs_exactly_one_image(self):
        media = self.media("IMG_9.HEIC", "IMG_9.JPG", "IMG_9.MP4")
        meta = self.meta("IMG_9.HEIC.json", "IMG_9.JPG.json")
        res, st = ti.join(media, meta)
        self.assertNotIn("SIMG_9.MP4", res)
        self.assertEqual(st["unmatched"], 1)

    def test_non_string_title_ignored(self):
        meta = [{"path": D + "z.json", "title": ["x"], "taken": 1, "geo": None}]
        self.assertEqual(ti.join(self.media("a.jpg"), meta)[0], {})
        title_rec = ti._parse_sidecar("z.json", b'{"title": {"a": 1}, "photoTakenTime": {"timestamp": "3"}}')
        self.assertIsNone(title_rec["title"])


class ScanCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.src = os.path.join(self.tmp.name, "src")
        self.out = os.path.join(self.tmp.name, "out")
        os.makedirs(self.src)

    def test_sha1_is_base64(self):
        data = b"hello photo"
        p = os.path.join(self.src, "takeout-1.tgz")
        make_tgz(p, {D + "a.jpg": data})
        ti.scan_tgz(p, self.out, lambda n: None)
        rec = read_jsonl(os.path.join(self.out, "takeout-1.media.jsonl"))[0]
        self.assertEqual(rec["sha1"], base64.b64encode(hashlib.sha1(data).digest()).decode())
        self.assertEqual((rec["path"], rec["size"]), (D + "a.jpg", len(data)))
        self.assertTrue(os.path.exists(os.path.join(self.out, "takeout-1.done")))
        self.assertFalse(os.path.exists(os.path.join(self.out, "takeout-1.media.jsonl.part")))

    def test_non_photo_json_ignored(self):
        p = os.path.join(self.src, "takeout-1.tgz")
        make_tgz(
            p,
            {
                "Takeout/Google フォト/print-subscriptions.json": b"{}",
                "Takeout/Google フォト/アルバム/メタデータ.json": b'{"title": "x"}',
                "Takeout/Google フォト/broken.json": b"not json",
                D + "a.jpg.json": sidecar("a.jpg"),
                D + "note.txt": b"x",
            },
        )
        ti.scan_tgz(p, self.out, lambda n: None)
        meta = read_jsonl(os.path.join(self.out, "takeout-1.meta.jsonl"))
        self.assertEqual([m["path"] for m in meta], [D + "a.jpg.json"])
        self.assertEqual(meta[0]["taken"], 1565586180)
        self.assertEqual(read_jsonl(os.path.join(self.out, "takeout-1.media.jsonl")), [])

    def test_nonpositive_taken_is_no_date(self):
        for ts in (0, -1):
            m = ti._parse_sidecar("x.json", sidecar("a.jpg", taken=ts, geo={"latitude": 35.0, "longitude": 139.0}))
            self.assertIsNone(m["taken"])
            self.assertEqual(m["geo"][:2], [35.0, 139.0])
        self.assertEqual(ti._parse_sidecar("x.json", sidecar("a.jpg", taken=5))["taken"], 5)

    def test_geo_zero_falls_back_then_null(self):
        p = os.path.join(self.src, "takeout-1.tgz")
        g = {"latitude": 35.6, "longitude": 139.7, "altitude": 10.0}
        make_tgz(
            p,
            {
                D + "a.jpg.json": sidecar("a.jpg", geo=g),
                D + "b.jpg.json": sidecar("b.jpg", exif=g),
                D + "c.jpg.json": sidecar("c.jpg"),
            },
        )
        ti.scan_tgz(p, self.out, lambda n: None)
        geos = {m["title"]: m["geo"] for m in read_jsonl(os.path.join(self.out, "takeout-1.meta.jsonl"))}
        self.assertEqual(geos, {"a.jpg": [35.6, 139.7, 10.0], "b.jpg": [35.6, 139.7, 10.0], "c.jpg": None})

    def test_sidecar_in_other_part(self):
        make_tgz(os.path.join(self.src, "takeout-1.tgz"), {D + "a.jpg": b"data"})
        make_tgz(os.path.join(self.src, "takeout-2.tgz"), {D + "a.jpg.json": sidecar("a.jpg")})
        self.assertEqual(ti.main(["--src", self.src, "--out", self.out]), 0)
        media, meta = [], []
        for n in ("takeout-1", "takeout-2"):
            media += read_jsonl(os.path.join(self.out, n + ".media.jsonl"))
            meta += read_jsonl(os.path.join(self.out, n + ".meta.jsonl"))
        res, st = ti.join(media, meta)
        self.assertEqual(st["matched"], 1)
        self.assertEqual(list(res.values())[0]["taken"], 1565586180)
        with open(os.path.join(self.out, "progress.json")) as f:
            prog = json.load(f)
        self.assertEqual(prog["done"], ["takeout-1", "takeout-2"])
        self.assertEqual(prog["bytesRead"], prog["bytesTotal"])

    def test_done_parts_are_skipped(self):
        make_tgz(os.path.join(self.src, "takeout-1.tgz"), {D + "a.jpg": b"one"})
        make_tgz(os.path.join(self.src, "takeout-2.tgz"), {D + "b.jpg": b"two"})
        os.makedirs(self.out)
        open(os.path.join(self.out, "takeout-1.done"), "w").close()
        with open(os.path.join(self.out, "takeout-2.media.jsonl.part"), "w") as f:
            f.write("stale\n")
        self.assertEqual(ti.main(["--src", self.src, "--out", self.out]), 0)
        self.assertFalse(os.path.exists(os.path.join(self.out, "takeout-1.media.jsonl")))
        rec = read_jsonl(os.path.join(self.out, "takeout-2.media.jsonl"))
        self.assertEqual([r["path"] for r in rec], [D + "b.jpg"])

    def test_bad_part_is_skipped_and_reported(self):
        make_tgz(os.path.join(self.src, "takeout-1.tgz"), {D + "a.jpg": b"one"})
        bad = os.path.join(self.src, "takeout-2.tgz")
        make_tgz(bad, {D + "b.jpg": os.urandom(200000)})
        with open(bad, "rb") as f:
            data = f.read()
        with open(bad, "wb") as f:
            f.write(data[: len(data) // 2])
        make_tgz(os.path.join(self.src, "takeout-3.tgz"), {D + "c.jpg": b"three"})
        self.assertEqual(ti.main(["--src", self.src, "--out", self.out]), 1)
        self.assertTrue(os.path.exists(os.path.join(self.out, "takeout-1.done")))
        self.assertFalse(os.path.exists(os.path.join(self.out, "takeout-2.done")))
        self.assertTrue(os.path.exists(os.path.join(self.out, "takeout-3.done")))
        with open(os.path.join(self.out, "progress.json")) as f:
            self.assertEqual(json.load(f)["done"], ["takeout-1", "takeout-3"])

    def test_missing_src(self):
        self.assertEqual(ti.main(["--src", os.path.join(self.tmp.name, "nope"), "--out", self.out]), 2)

    def test_non_utf8_member_name(self):
        name = D + "a\udce9.jpg"
        make_tgz(os.path.join(self.src, "takeout-1.tgz"), {name: b"data", name + ".json": sidecar("a.jpg")})
        self.assertEqual(ti.main(["--src", self.src, "--out", self.out]), 0)
        media = read_jsonl(os.path.join(self.out, "takeout-1.media.jsonl"))
        meta = read_jsonl(os.path.join(self.out, "takeout-1.meta.jsonl"))
        res, st = ti.join(media, meta)
        self.assertEqual(st["matched"], 1)

    def test_usage_error(self):
        self.assertEqual(ti.main([]), 2)


if __name__ == "__main__":
    unittest.main()
