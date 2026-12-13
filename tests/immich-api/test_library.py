import datetime
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "dot_local", "libexec", "immich-api"))
sys.path.insert(0, os.path.dirname(__file__))

import client  # noqa: E402
import library  # noqa: E402
from fake_immich import FakeImmich  # noqa: E402


def asset(i, **kw):
    return dict({"id": i, "isTrashed": False, "stack": None}, **kw)


def page(items, cursor=None):
    return 200, {"assets": {"items": items, "nextCursor": cursor, "count": len(items), "total": len(items)}}


class SearchAllTest(unittest.TestCase):
    def test_search_all_follows_cursor(self):
        with FakeImmich() as srv:
            def route(req):
                if (req.body or {}).get("cursor") == "c2":
                    return page([asset("c")])
                return page([asset("a"), asset("b")], "c2")
            srv.routes[("POST", "/api/search/metadata")] = route
            out = library.search_all(client.Client(srv.url, "t"), {"type": "IMAGE"})
            bodies = [r.body for r in srv.requests]
        self.assertEqual([a["id"] for a in out], ["a", "b", "c"])
        self.assertNotIn("cursor", bodies[0])
        self.assertEqual(bodies[1]["cursor"], "c2")
        self.assertEqual(bodies[0]["size"], 1000)
        self.assertTrue(bodies[0]["withExif"] and bodies[0]["withStacked"])
        self.assertEqual(bodies[0]["type"], "IMAGE")
        self.assertNotIn("withDeleted", bodies[0])

    def test_search_all_drops_trashed(self):
        with FakeImmich() as srv:
            srv.routes[("POST", "/api/search/metadata")] = page([asset("a"), asset("t", isTrashed=True)])
            out = library.search_all(client.Client(srv.url, "t"), {})
        self.assertEqual([a["id"] for a in out], ["a"])


class ScopeFiltersTest(unittest.TestCase):
    def test_no_albums(self):
        self.assertEqual(library.scope_filters([], None, None), [{}])
        self.assertEqual(library.scope_filters([], "A", "B"), [{"takenAfter": "A", "takenBefore": "B"}])

    def test_one_filter_per_album(self):
        self.assertEqual(library.scope_filters(["x", "y"], "A", None),
                         [{"albumIds": ["x"], "takenAfter": "A"}, {"albumIds": ["y"], "takenAfter": "A"}])


class ExpandStacksTest(unittest.TestCase):
    def setUp(self):
        self.stack = {"id": "s1", "primaryAssetId": "a", "assetCount": 2}

    def test_expand_stacks_calls_each_stack_once(self):
        with FakeImmich() as srv:
            srv.routes[("GET", "/api/stacks/s1")] = (200, {"id": "s1", "assets": [asset("a"), asset("b")]})
            a = asset("a", stack=self.stack)
            c = asset("c", stack=self.stack)
            out = library.expand_stacks(client.Client(srv.url, "t"), [a, c])
            calls = [r for r in srv.requests if r.path == "/api/stacks/s1"]
        self.assertEqual(len(calls), 1)
        self.assertEqual(sorted(x["id"] for x in out), ["a", "b", "c"])

    def test_expand_stacks_dedupes(self):
        with FakeImmich() as srv:
            srv.routes[("GET", "/api/stacks/s1")] = (200, {"id": "s1", "assets": [asset("a"), asset("b")]})
            out = library.expand_stacks(client.Client(srv.url, "t"),
                                        [asset("a", stack=self.stack), asset("b", stack=self.stack), asset("z")])
        self.assertEqual([x["id"] for x in out].count("a"), 1)
        self.assertEqual(sorted(x["id"] for x in out), ["a", "b", "z"])


class CurrentInstantTest(unittest.TestCase):
    def test_current_instant_is_aware_utc(self):
        dt = library.current_instant({"fileCreatedAt": "2019-08-12T05:03:00.000Z"})
        self.assertEqual(dt.utcoffset(), datetime.timedelta(0))
        self.assertEqual(dt, datetime.datetime(2019, 8, 12, 5, 3, tzinfo=datetime.timezone.utc))

    def test_missing_or_naive_is_none(self):
        self.assertIsNone(library.current_instant({}))
        self.assertIsNone(library.current_instant({"fileCreatedAt": None}))
        self.assertIsNone(library.current_instant({"fileCreatedAt": "2019-08-12T05:03:00"}))
        self.assertIsNone(library.current_instant({"fileCreatedAt": "garbage"}))


if __name__ == "__main__":
    unittest.main()
