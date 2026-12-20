import datetime
import os
import stat
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "dot_local", "libexec", "immich-api"))

import offset  # noqa: E402
import offset_store  # noqa: E402

UTC = datetime.timezone.utc


def shot(i, number, hour, camera="Canon X"):
    return offset.Shot(i, "IMG_%04d.JPG" % number, camera, number, datetime.datetime(2010, 6, 5, hour, 0, tzinfo=UTC))


class OffsetStoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = mock.patch.dict(os.environ, {"XDG_STATE_HOME": self.tmp.name})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_save_load_roundtrip_and_mode(self):
        self.assertIsNone(offset_store.load())
        data = {"version": 1, "assets": {"a": {"name": "IMG_0001.JPG"}}, "excluded": ["a"]}
        offset_store.save(data)
        self.assertEqual(offset_store.load(), data)
        self.assertEqual(stat.S_IMODE(os.stat(offset_store.path()).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(offset_store.path().parent).st_mode), 0o700)

    def test_build_records_candidates_and_neighbors(self):
        cand, near = shot("c", 5, 20), shot("n", 6, 11)
        c = offset.Candidate(cand, 9.0, cand.taken - datetime.timedelta(minutes=540))
        g = offset.Group("k", "Canon X", ["c"], ["n", "c"])
        data = offset_store.build([cand, near, shot("far", 900, 1)], [c], [g], None)
        self.assertEqual(set(data["assets"]), {"c", "n"})
        self.assertTrue(data["assets"]["c"]["candidate"])
        self.assertEqual(data["assets"]["c"]["fixed"], "2010-06-05T20:00:00+09:00")
        self.assertEqual(data["assets"]["c"]["diffHours"], 9.0)
        self.assertFalse(data["assets"]["n"]["candidate"])
        self.assertNotIn("fixed", data["assets"]["n"])
        self.assertEqual(data["groups"], [{"key": "k", "camera": "Canon X", "candidateIds": ["c"], "neighborIds": ["n", "c"]}])
        self.assertEqual(data["shiftMinutes"], 540)

    def test_rescan_keeps_decisions(self):
        a, b = shot("a", 1, 20), shot("b", 50, 20)
        cands = [offset.Candidate(s, 9.0, s.taken - datetime.timedelta(minutes=540)) for s in (a, b)]
        groups = [offset.Group("k1", "Canon X", ["a"], []), offset.Group("k2", "Canon X", ["b", "a"], [])]
        previous = {"excluded": ["a", "gone"], "confirmed": ["k1", "k2"], "written": ["w"],
                    "groups": [{"key": "k1", "candidateIds": ["a"]}, {"key": "k2", "candidateIds": ["b"]}]}
        data = offset_store.build([a, b], cands, groups, previous)
        self.assertEqual(data["excluded"], ["a"])
        self.assertEqual(data["confirmed"], ["k1"])
        self.assertEqual(data["written"], ["w"])

    def test_targets(self):
        data = {"groups": [{"key": "k1", "candidateIds": ["a", "b", "c"]},
                           {"key": "k2", "candidateIds": ["d"]},
                           {"key": "k3", "candidateIds": ["e"]}],
                "confirmed": ["k1", "k3"], "excluded": ["b"], "written": ["e"]}
        self.assertEqual(offset_store.targets(data), ["a", "c"])


if __name__ == "__main__":
    unittest.main()
