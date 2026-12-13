import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "dot_local", "libexec", "immich-api"))
sys.path.insert(0, os.path.dirname(__file__))

import client  # noqa: E402
import guard  # noqa: E402
from fake_immich import FakeImmich  # noqa: E402
from test_client import run_cli  # noqa: E402


class CheckRawTest(unittest.TestCase):
    def test_guard_blocks(self):
        self.assertIsNotNone(guard.check_raw("DELETE", "/assets", {"ids": ["a"], "force": True}))
        self.assertIsNotNone(guard.check_raw("POST", "/trash/empty", None))
        self.assertIsNotNone(guard.check_raw("DELETE", "/admin/users/u1", None))
        self.assertIsNotNone(guard.check_raw("DELETE", "/stacks", {"ids": ["s"]}))
        self.assertIsNotNone(guard.check_raw("DELETE", "/api/stacks/s1", None))

    def test_guard_allows(self):
        self.assertIsNone(guard.check_raw("DELETE", "/assets", {"ids": ["a"]}))
        self.assertIsNone(guard.check_raw("PATCH", "/albums/x", {"albumName": "y"}))
        self.assertIsNone(guard.check_raw("GET", "/stacks", None))
        self.assertIsNone(guard.check_raw("GET", "/admin/users", None))
        self.assertIsNone(guard.check_raw("DELETE", "/assets", {"ids": ["a"], "force": False}))

    def test_path_is_normalized(self):
        self.assertIsNotNone(guard.check_raw("POST", "/api/trash/empty/", None))
        self.assertIsNotNone(guard.check_raw("POST", "/trash/empty/", None))
        self.assertIsNotNone(guard.check_raw("delete", "/api/admin/users/u1/", None))
        self.assertIsNotNone(guard.check_raw("DELETE", "/api/assets/", {"force": True}))
        self.assertIsNotNone(guard.check_raw("POST", "/trash/empty?x=1", None))

    def test_case_and_escapes_do_not_bypass(self):
        self.assertIsNotNone(guard.check_raw("POST", "/Trash/Empty", None))
        self.assertIsNotNone(guard.check_raw("POST", "/API/TRASH/EMPTY", None))
        self.assertIsNotNone(guard.check_raw("POST", "/%74rash/empty", None))
        self.assertIsNotNone(guard.check_raw("POST", "/trash%2Fempty", None))
        self.assertIsNotNone(guard.check_raw("DELETE", "/Stacks/s1", None))
        self.assertIsNotNone(guard.check_raw("DELETE", "/admin/%75sers/u1", None))

    def test_any_truthy_or_odd_force_blocks(self):
        for v in (True, "true", "false", 1, 0, "", [], {}):
            self.assertIsNotNone(guard.check_raw("DELETE", "/assets", {"ids": ["a"], "force": v}), repr(v))
            self.assertFalse(guard.needs_trash("DELETE", "/assets", {"ids": ["a"], "force": v}), repr(v))
        for body in ({"ids": ["a"]}, {"ids": ["a"], "force": False}, {"ids": ["a"], "force": None}):
            self.assertIsNone(guard.check_raw("DELETE", "/assets", body))

    def test_non_dict_body_is_safe(self):
        self.assertIsNone(guard.check_raw("DELETE", "/assets", ["a"]))
        self.assertIsNone(guard.check_raw("DELETE", "/assets", None))


class NeedsTrashTest(unittest.TestCase):
    def test_needs_trash(self):
        self.assertTrue(guard.needs_trash("DELETE", "/assets", {"ids": ["a"]}))
        self.assertTrue(guard.needs_trash("DELETE", "/api/assets/", {"ids": ["a"], "force": False}))
        self.assertTrue(guard.needs_trash("POST", "/duplicates/resolve", {"groups": []}))
        self.assertFalse(guard.needs_trash("DELETE", "/assets", {"ids": ["a"], "force": True}))
        self.assertFalse(guard.needs_trash("GET", "/assets", None))
        self.assertFalse(guard.needs_trash("PATCH", "/albums/x", {}))


class EnsureTrashTest(unittest.TestCase):
    def test_enabled_passes(self):
        with FakeImmich() as f:
            f.routes[("GET", "/api/server/features")] = (200, {"trash": True})
            guard.ensure_trash_enabled(client.Client(f.url, "t"))

    def test_disabled_raises(self):
        with FakeImmich() as f:
            f.routes[("GET", "/api/server/features")] = (200, {"trash": False})
            with self.assertRaises(client.ApiError):
                guard.ensure_trash_enabled(client.Client(f.url, "t"))


class CliGuardTest(unittest.TestCase):
    def test_blocked_without_force_sends_nothing(self):
        with FakeImmich() as f:
            code, out, err = run_cli(["POST", "/trash/empty"], f.url)
            self.assertEqual(code, 1)
            self.assertIn("--force", err)
            self.assertEqual(f.requests, [])

    def test_encoded_variant_blocked_in_cli(self):
        with FakeImmich() as f:
            code, _, err = run_cli(["POST", "/%74rash/Empty"], f.url)
            sent = list(f.requests)
        self.assertEqual(code, 1)
        self.assertEqual(sent, [])
        self.assertIn("--force", err)

    def test_force_sends(self):
        with FakeImmich() as f:
            f.routes[("POST", "/api/trash/empty")] = (200, {"count": 0})
            code, out, err = run_cli(["POST", "/trash/empty", "--force"], f.url)
            self.assertEqual(code, 0)
            self.assertEqual(len(f.requests), 1)

    def test_trash_disabled_blocks_resolve(self):
        with FakeImmich() as f:
            f.routes[("GET", "/api/server/features")] = (200, {"trash": False})
            f.routes[("POST", "/api/duplicates/resolve")] = (200, {})
            code, out, err = run_cli(["POST", "/duplicates/resolve", '{"groups": []}'], f.url)
            self.assertEqual(code, 1)
            self.assertIn("完全に削除", err)
            self.assertEqual([r.path for r in f.requests], ["/api/server/features"])
            code, out, err = run_cli(["POST", "/duplicates/resolve", '{"groups": []}', "--force"], f.url)
            self.assertEqual(code, 0)
            self.assertEqual(f.requests[-1].path, "/api/duplicates/resolve")

    def test_trash_enabled_lets_delete_through(self):
        with FakeImmich() as f:
            f.routes[("GET", "/api/server/features")] = (200, {"trash": True})
            f.routes[("DELETE", "/api/assets")] = (204, None)
            code, out, err = run_cli(["DELETE", "/assets", '{"ids": ["a"]}'], f.url)
            self.assertEqual(code, 0)
            self.assertEqual(f.requests[-1].method, "DELETE")


if __name__ == "__main__":
    unittest.main()
