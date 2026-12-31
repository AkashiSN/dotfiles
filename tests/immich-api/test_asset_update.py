"""資産の更新に使うメソッド（v3 は PUT、v4 からは PATCH）の選び分け。"""

import datetime
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "dot_local", "libexec", "immich-api"))
sys.path.insert(0, os.path.dirname(__file__))

import client  # noqa: E402
import offset  # noqa: E402
import takeout  # noqa: E402
import timefix  # noqa: E402
from fake_immich import FakeImmich  # noqa: E402

TAKEN = "2019-08-12T14:03:00.000+09:00"


def writes(srv):
    return [(r.method, r.path, r.body) for r in srv.requests if r.method in ("PUT", "PATCH")]


class AssetUpdateMethodTest(unittest.TestCase):
    def test_v3_uses_put(self):
        with FakeImmich() as srv:
            srv.routes[("PUT", "/api/assets/a")] = (200, {})
            srv.routes[("PUT", "/api/assets")] = (204, None)
            c = client.Client(srv.url, "t")
            c.update_asset("a", {"latitude": 1.0})
            c.update_assets({"ids": ["a"]})
            self.assertEqual(writes(srv), [("PUT", "/api/assets/a", {"latitude": 1.0}), ("PUT", "/api/assets", {"ids": ["a"]})])

    def test_v4_uses_patch(self):
        with FakeImmich() as srv:
            srv.serve_version(4, 0, 1)
            srv.routes[("PATCH", "/api/assets/a")] = (200, {})
            srv.routes[("PATCH", "/api/assets")] = (204, None)
            c = client.Client(srv.url, "t")
            c.update_asset("a", {"latitude": 1.0})
            c.update_assets({"ids": ["a"]})
            self.assertEqual(writes(srv), [("PATCH", "/api/assets/a", {"latitude": 1.0}), ("PATCH", "/api/assets", {"ids": ["a"]})])

    def test_version_is_fetched_once(self):
        with FakeImmich() as srv:
            srv.routes[("PUT", "/api/assets")] = (204, None)
            c = client.Client(srv.url, "t")
            c.update_assets({"ids": ["a"]})
            c.update_assets({"ids": ["b"]})
            self.assertEqual([r.path for r in srv.requests].count("/api/server/version"), 1)

    def test_unreadable_version_stops_before_writing(self):
        for payload in ({"major": "x"}, {}, None):
            with self.subTest(payload=payload), FakeImmich() as srv:
                srv.routes[("GET", "/api/server/version")] = (200, payload)
                with self.assertRaises(client.ApiError):
                    client.Client(srv.url, "t").update_assets({"ids": ["a"]})
                self.assertEqual(writes(srv), [])


class CommandsOnV4Test(unittest.TestCase):
    def test_set_time_and_shift_time(self):
        with FakeImmich() as srv:
            srv.serve_version(4, 0, 1)
            srv.routes[("PATCH", "/api/assets")] = (204, None)
            c = client.Client(srv.url, "t")
            self.assertTrue(timefix.apply_set_time(c, ["a"], TAKEN).ok)
            self.assertTrue(timefix.apply_shift(c, ["a"], 90).ok)
            self.assertEqual(writes(srv), [("PATCH", "/api/assets", {"dateTimeOriginal": TAKEN, "ids": ["a"]}),
                                           ("PATCH", "/api/assets", {"dateTimeRelative": 90, "ids": ["a"]})])

    def test_takeout_fix(self):
        with FakeImmich() as srv:
            srv.serve_version(4, 0, 1)
            srv.routes[("PATCH", "/api/assets/a")] = (200, {})
            result = takeout.apply_fix(client.Client(srv.url, "t"), [{"id": "a", "latitude": 35.0, "longitude": 139.0}], {})
            self.assertEqual(result, (1, 0))
            self.assertEqual(writes(srv), [("PATCH", "/api/assets/a", {"latitude": 35.0, "longitude": 139.0})])

    def test_fix_offset(self):
        taken = datetime.datetime.fromisoformat("2010-06-05T20:43:06+09:00")
        fixed = taken - datetime.timedelta(hours=9)
        data = {"assets": {"a": {"name": "A.JPG", "taken": taken.isoformat(), "fixed": fixed.isoformat()}}}
        with FakeImmich() as srv:
            srv.serve_version(4, 0, 1)
            srv.routes[("GET", "/api/assets/a")] = (200, {"id": "a", "exifInfo": {"dateTimeOriginal": taken.isoformat()}})
            srv.routes[("PATCH", "/api/assets/a")] = (200, {})
            result = offset.apply_fix(client.Client(srv.url, "t"), data, ["a"])
            self.assertEqual((result.written, result.failed), (["a"], []))
            self.assertEqual(writes(srv), [("PATCH", "/api/assets/a", {"dateTimeOriginal": "2010-06-05T11:43:06.000+09:00"})])


if __name__ == "__main__":
    unittest.main()
