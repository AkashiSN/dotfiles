import datetime
import io
import os
import sys
import unittest
from unittest import mock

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


    def test_search_all_stops_on_repeated_cursor(self):
        with FakeImmich() as srv:
            srv.routes[("POST", "/api/search/metadata")] = page([asset("a")], "same")
            with self.assertRaises(client.ApiError) as cm:
                library.search_all(client.Client(srv.url, "t"), {})
            n = len(srv.requests)
        self.assertIn("nextCursor", str(cm.exception))
        self.assertNotIsInstance(cm.exception, client.AuthError)
        self.assertEqual(n, 2)

    def test_search_all_follows_next_page(self):
        def pg(items, nxt):
            return 200, {"assets": {"items": items, "nextCursor": None, "nextPage": nxt}}
        with FakeImmich() as srv:
            def route(req):
                n = (req.body or {}).get("page")
                if n is None:
                    return pg([asset("a")], "2")
                if n == 2:
                    return pg([asset("b")], "3")
                return pg([asset("c")], None)
            srv.routes[("POST", "/api/search/metadata")] = route
            out = library.search_all(client.Client(srv.url, "t"), {})
            bodies = [r.body for r in srv.requests]
        self.assertEqual([a["id"] for a in out], ["a", "b", "c"])
        self.assertEqual(len(bodies), 3)
        self.assertNotIn("page", bodies[0])
        self.assertEqual([bodies[1]["page"], bodies[2]["page"]], [2, 3])
        self.assertTrue(all("cursor" not in b for b in bodies))

    def test_search_all_stops_on_repeated_next_page(self):
        with FakeImmich() as srv:
            srv.routes[("POST", "/api/search/metadata")] = (
                200, {"assets": {"items": [asset("a")], "nextCursor": None, "nextPage": "2"}})
            with self.assertRaises(client.ApiError) as cm:
                library.search_all(client.Client(srv.url, "t"), {})
            n = len(srv.requests)
        self.assertIn("nextPage", str(cm.exception))
        self.assertEqual(n, 2)


class FillStacksTest(unittest.TestCase):
    def nostack(self, i):
        return {"id": i, "isTrashed": False}

    def test_missing_stack_filled_from_asset_get(self):
        with FakeImmich() as srv:
            srv.routes[("GET", "/api/assets/a")] = (200, asset("a", stack={"id": "s1"}))
            srv.routes[("GET", "/api/assets/b")] = (200, asset("b"))
            items = [self.nostack("a"), self.nostack("b"), asset("c")]
            library.fill_stacks(client.Client(srv.url, "t"), items)
            paths = [r.path for r in srv.requests]
        self.assertEqual([x["stack"] for x in items], [{"id": "s1"}, None, None])
        self.assertEqual(paths, ["/api/assets/a", "/api/assets/b"])

    def test_get_failure_or_missing_key_stays_unknown(self):
        with FakeImmich() as srv, mock.patch.object(library, "_sleep") as sleep:
            srv.routes[("GET", "/api/assets/a")] = (500, {"message": "x"})
            srv.routes[("GET", "/api/assets/b")] = (200, {"id": "b"})
            items = [self.nostack("a"), self.nostack("b")]
            failures = library.fill_stacks(client.Client(srv.url, "t"), items)
        self.assertEqual([("stack" in x) for x in items], [False, False])
        self.assertEqual(dict(failures), {"500": 1})
        self.assertEqual(sleep.call_count, 3)

    def test_429_then_200_is_filled_after_waiting(self):
        with FakeImmich() as srv, mock.patch.object(library, "_sleep") as sleep:
            calls = []

            def route(req):
                calls.append(1)
                if len(calls) == 1:
                    return 429, {"message": "slow"}, {"Retry-After": "7"}
                return 200, asset("a", stack={"id": "s1"})
            srv.routes[("GET", "/api/assets/a")] = route
            items = [self.nostack("a")]
            failures = library.fill_stacks(client.Client(srv.url, "t"), items)
        self.assertEqual(items[0]["stack"], {"id": "s1"})
        self.assertEqual(sum(failures.values()), 0)
        sleep.assert_called_once_with(7.0)

    def test_5xx_retried_with_backoff_then_succeeds(self):
        with FakeImmich() as srv, mock.patch.object(library, "_sleep") as sleep:
            calls = []

            def route(req):
                calls.append(1)
                return (503, {"message": "x"}) if len(calls) < 4 else (200, asset("a"))
            srv.routes[("GET", "/api/assets/a")] = route
            items = [self.nostack("a")]
            failures = library.fill_stacks(client.Client(srv.url, "t"), items)
        self.assertIn("stack", items[0])
        self.assertEqual(sum(failures.values()), 0)
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [1, 2, 4])

    def test_404_is_not_retried(self):
        with FakeImmich() as srv, mock.patch.object(library, "_sleep") as sleep:
            srv.routes[("GET", "/api/assets/a")] = (404, {"message": "x"})
            items = [self.nostack("a")]
            failures = library.fill_stacks(client.Client(srv.url, "t"), items)
            n = len(srv.requests)
        self.assertNotIn("stack", items[0])
        self.assertEqual(dict(failures), {"404": 1})
        self.assertEqual(n, 1)
        sleep.assert_not_called()

    def test_transport_error_retried_and_counted(self):
        with mock.patch.object(library, "_sleep") as sleep:
            items = [self.nostack("a")]
            failures = library.fill_stacks(client.Client("http://127.0.0.1:1", "t"), items)
        self.assertNotIn("stack", items[0])
        self.assertEqual(dict(failures), {"接続": 1})
        self.assertEqual(sleep.call_count, 3)

    def test_consecutive_failures_abort_remaining_lookups(self):
        with FakeImmich() as srv, mock.patch.object(library, "_sleep"):
            for i in "abcdefg":
                srv.routes[("GET", "/api/assets/" + i)] = (500, {"message": "x"})
            items = [self.nostack(i) for i in "abcdefg"]
            failures = library.fill_stacks(client.Client(srv.url, "t"), items)
            paths = {r.path for r in srv.requests}
        self.assertEqual(paths, {"/api/assets/" + i for i in "abcde"})
        self.assertEqual(dict(failures), {"500": 5, "打ち切り": 2})
        self.assertTrue(all("stack" not in x for x in items))
        self.assertIn("打ち切り", library.stack_failure_message(failures))
        self.assertIn("5 件続けて", library.stack_failure_message(failures))

    def test_success_resets_consecutive_counter(self):
        with FakeImmich() as srv, mock.patch.object(library, "_sleep"):
            ids = "abcdefgh"
            for i in ids:
                ok = i == "e"
                srv.routes[("GET", "/api/assets/" + i)] = (200, asset(i)) if ok else (500, {"message": "x"})
            items = [self.nostack(i) for i in ids]
            failures = library.fill_stacks(client.Client(srv.url, "t"), items)
            n = len(srv.requests)
        self.assertEqual(dict(failures), {"500": 7})
        self.assertIn("stack", items[4])
        self.assertEqual(n, 4 * 4 + 1 + 3 * 4)  # 失敗 7 件 x 4 回 + 成功 1 回

    def test_retry_after_nan_and_inf_fall_back_to_default_delay(self):
        for value in ("nan", "inf", "-inf"):
            with FakeImmich() as srv, mock.patch.object(library, "_sleep") as sleep:
                calls = []

                def route(req):
                    calls.append(1)
                    if len(calls) == 1:
                        return 429, {"message": "slow"}, {"Retry-After": value}
                    return 200, asset("a")
                srv.routes[("GET", "/api/assets/a")] = route
                items = [self.nostack("a")]
                failures = library.fill_stacks(client.Client(srv.url, "t"), items)
            self.assertEqual(sum(failures.values()), 0)
            sleep.assert_called_once_with(1)

    class _StubClient:
        def request(self, method, path, body=None):
            return {"id": path.rsplit("/", 1)[1], "stack": None}

    def test_progress_every_500_when_over_500(self):
        seen = []
        items = [self.nostack(str(i)) for i in range(1200)]
        library.fill_stacks(self._StubClient(), items, progress=lambda d, t: seen.append((d, t)))
        self.assertEqual(seen, [(500, 1200), (1000, 1200)])

    def test_no_progress_up_to_500(self):
        seen = []
        items = [self.nostack(str(i)) for i in range(500)]
        library.fill_stacks(self._StubClient(), items, progress=lambda d, t: seen.append((d, t)))
        self.assertEqual(seen, [])

    def test_default_progress_prints_to_stderr(self):
        items = [self.nostack(str(i)) for i in range(1200)]
        with mock.patch("sys.stderr", new=io.StringIO()) as err:
            library.fill_stacks(self._StubClient(), items)
        self.assertEqual(err.getvalue().splitlines(), ["スタックを確認中: 500/1200", "スタックを確認中: 1000/1200"])

    def test_failure_message(self):
        self.assertIsNone(library.stack_failure_message({}))
        msg = library.stack_failure_message({"429": 2, "接続": 1})
        self.assertIn("3 件", msg)
        self.assertIn("429: 2, 接続: 1", msg)

    def test_auth_error_propagates(self):
        with FakeImmich() as srv:
            srv.routes[("GET", "/api/assets/a")] = (401, {"message": "no"})
            with self.assertRaises(client.AuthError):
                library.fill_stacks(client.Client(srv.url, "t"), [self.nostack("a")])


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


    def test_expand_stacks_fills_missing_stack_first(self):
        with FakeImmich() as srv:
            srv.routes[("GET", "/api/assets/a")] = (200, asset("a", stack=self.stack))
            srv.routes[("GET", "/api/stacks/s1")] = (200, {"id": "s1", "assets": [asset("a"), asset("b")]})
            out = library.expand_stacks(client.Client(srv.url, "t"), [{"id": "a", "isTrashed": False}])
        self.assertEqual(sorted(x["id"] for x in out), ["a", "b"])

    def test_expand_stacks_unknown_stack_raises(self):
        with FakeImmich() as srv:
            srv.routes[("GET", "/api/assets/a")] = (404, {"message": "x"})
            with self.assertRaises(library.StackUnknown) as cm:
                library.expand_stacks(client.Client(srv.url, "t"), [{"id": "a"}, asset("z")])
            stacks = [r for r in srv.requests if r.path.startswith("/api/stacks")]
        self.assertEqual(cm.exception.ids, ["a"])
        self.assertEqual(stacks, [])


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
