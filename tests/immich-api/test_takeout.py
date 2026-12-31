import contextlib
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "dot_local", "libexec", "immich-api"))

sys.path.insert(0, os.path.dirname(__file__))

import cli  # noqa: E402
import takeout  # noqa: E402
from fake_immich import FakeImmich  # noqa: E402

SRC = "/mnt/hdd/google photos"


def sha(c):
    return c * 27 + "="


class FakeSsh:
    """呼ばれたコマンドを記録し、筋書きどおりに返す ssh の偽物。"""

    def __init__(self, running=False, parts=(), done=(), progress=None, log="", files=None, fail_on=None, noise=""):
        self.noise = noise
        self.running, self.parts, self.done = running, list(parts), list(done)
        self.progress, self.log, self.files = progress, log, files or {}
        self.fail_on = fail_on
        self.calls = []

    def __call__(self, args, stdin=None):
        cmd = " ".join(args)
        self.calls.append((cmd, stdin))
        out = ""
        if self.fail_on and self.fail_on in cmd:
            return subprocess.CompletedProcess(args, 255, b"", b"ssh: connect failed")
        if "cat >" in cmd:
            pass
        elif "kill -0" in cmd:
            out = "running\n" if self.running else "stopped\n"
        elif "progress.json" in cmd:
            if self.progress is None:
                return subprocess.CompletedProcess(args, 1, b"", b"no such file")
            out = json.dumps(self.progress)
        elif "tail" in cmd:
            out = self.log
        elif "nohup" in cmd:
            pass
        elif "ls -1" in cmd:
            out = "\n".join(self.done if "immich-api-takeout/out" in cmd else self.parts) + "\n"
        elif "cat -- " in cmd:
            for name, data in self.files.items():
                if name in cmd:
                    out = data
        if takeout.BEGIN in cmd:
            out = "%s%s\n%s\n%s\n%s" % (self.noise, takeout.BEGIN, out, takeout.END, self.noise)
        return subprocess.CompletedProcess(args, 0, out.encode(), b"")

    def started(self):
        return [c for c, _ in self.calls if "nohup" in c]


def jl(rows):
    return "".join(json.dumps(r) + "\n" for r in rows)


class TakeoutTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = mock.patch.dict(os.environ, {"XDG_STATE_HOME": self.tmp.name})
        env.start()
        self.addCleanup(env.stop)

    def run_cmd(self, fake):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = takeout.index_cmd("nas", SRC, fake)
        return rc, out.getvalue(), err.getvalue()

    def test_starts_when_nothing_running(self):
        fake = FakeSsh(parts=["takeout-1.tgz"], done=[])
        rc, out, _ = self.run_cmd(fake)
        self.assertEqual(rc, 0)
        self.assertEqual(len(fake.started()), 1)
        self.assertTrue(fake.started()[0].startswith("nohup python3"))
        self.assertIn("'/mnt/hdd/google photos'", fake.started()[0])
        self.assertIn("数時間", out)
        sent = [s for c, s in fake.calls if "cat >" in c]
        self.assertTrue(sent and b"def join" in sent[0])

    def test_shows_progress_when_running(self):
        fake = FakeSsh(running=True, progress={"current": "takeout-2", "bytesRead": 50, "bytesTotal": 200, "done": ["takeout-1"]})
        rc, out, _ = self.run_cmd(fake)
        self.assertEqual(rc, 0)
        self.assertEqual(fake.started(), [])
        self.assertIn("takeout-2", out)
        self.assertIn("25.0%", out)

    def test_prints_log_before_restart(self):
        fake = FakeSsh(parts=["takeout-1.tgz"], log="takeout-1.tgz を読めませんでした\n")
        rc, out, _ = self.run_cmd(fake)
        self.assertIn("読めませんでした", out)
        self.assertEqual(len(fake.started()), 1)

    def test_fetches_and_joins_when_done(self):
        media = [{"path": "Takeout/a/IMG.jpg", "size": 1, "sha1": sha("A")}, {"path": "Takeout/a/日本.jpg", "size": 1, "sha1": sha("B")}]
        meta = [{"path": "Takeout/a/IMG.jpg.json", "title": "IMG.jpg", "taken": "2020-01-02T03:04:05+00:00", "geo": None}]
        fake = FakeSsh(parts=["takeout-1.tgz"], done=["takeout-1.done"], files={"takeout-1.media.jsonl": jl(media), "takeout-1.meta.jsonl": jl(meta)})
        with mock.patch.object(takeout.takeout_index, "join", return_value=({sha("A"): {"taken": "t", "geo": None, "path": "p\udcff"}}, {"matched": 1, "unmatched": 1, "ambiguous": 0, "conflicts": 0, "unmatchedExamples": ["x"]})) as j:
            rc, out, _ = self.run_cmd(fake)
        self.assertEqual(rc, 0)
        self.assertEqual(fake.started(), [])
        self.assertEqual(j.call_args[0][0], media)
        path = takeout.state_dir() / "takeout-index.jsonl"
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        rec = json.loads(path.read_text().splitlines()[0])
        self.assertEqual(rec, {"sha1": sha("A"), "taken": "t", "geo": None, "path": "p\udcff"})
        self.assertIn("matched", out)
        self.assertTrue(path.read_text().isascii())
        self.assertEqual(takeout.load_index()[sha("A")]["taken"], "t")

    def test_real_join_roundtrip(self):
        media = [{"path": "T/a/IMG.jpg", "size": 1, "sha1": sha("A")}]
        meta = [{"path": "T/a/IMG.jpg.json", "title": "IMG.jpg", "taken": "2020-01-02T03:04:05+00:00", "geo": None}]
        fake = FakeSsh(parts=["takeout-1.tgz"], done=["takeout-1.done"], files={"takeout-1.media.jsonl": jl(media), "takeout-1.meta.jsonl": jl(meta)})
        rc, _, _ = self.run_cmd(fake)
        self.assertEqual(rc, 0)
        self.assertIn(sha("A"), takeout.load_index())

    def test_ssh_failure_exits_1(self):
        rc, _, err = self.run_cmd(FakeSsh(fail_on="cat >"))
        self.assertEqual(rc, 1)
        self.assertIn("connect failed", err)

    def test_noise_around_payload_is_ignored(self):
        noise = "Welcome banner\nrunning\n"
        fake = FakeSsh(running=False, parts=["takeout-1.tgz"], done=[], noise=noise)
        self.run_cmd(fake)
        self.assertEqual(len(fake.started()), 1)  # 雑音の running で走行中と誤認しない
        media = [{"path": "T/a/IMG.jpg", "size": 1, "sha1": sha("A")}]
        meta = [{"path": "T/a/IMG.jpg.json", "title": "IMG.jpg", "taken": "2020-01-02T03:04:05+00:00", "geo": None}]
        fake = FakeSsh(parts=["takeout-1.tgz"], done=["takeout-1.done"], noise="hello\n{bad json\n",
                       files={"takeout-1.media.jsonl": jl(media), "takeout-1.meta.jsonl": jl(meta)})
        rc, _, _ = self.run_cmd(fake)
        self.assertEqual(rc, 0)
        self.assertIn(sha("A"), takeout.load_index())

    def test_noise_does_not_hide_running(self):
        fake = FakeSsh(running=True, progress={"current": "c", "bytesRead": 1, "bytesTotal": 2, "done": []}, noise="motd\nstopped\n")
        self.run_cmd(fake)
        self.assertEqual(fake.started(), [])

    def test_missing_end_marker_exits_1(self):
        fake = FakeSsh(parts=["takeout-1.tgz"])
        orig = fake.__call__
        def broken(args, stdin=None):
            r = orig(args, stdin)
            return subprocess.CompletedProcess(args, 0, r.stdout.replace(takeout.END.encode(), b""), b"")
        rc, _, err = self.run_cmd(broken)
        self.assertEqual(rc, 1)
        self.assertNotIn("Traceback", err)

    def test_ssh_missing_exits_1(self):
        def boom(args, stdin=None):
            raise FileNotFoundError(2, "No such file", "ssh")
        rc, _, err = self.run_cmd(boom)
        self.assertEqual(rc, 1)
        self.assertIn("ssh", err)

    def test_malformed_jsonl_exits_1(self):
        fake = FakeSsh(parts=["takeout-1.tgz"], done=["takeout-1.done"], files={"takeout-1.media.jsonl": '{"path": "x"\n', "takeout-1.meta.jsonl": ""})
        rc, _, err = self.run_cmd(fake)
        self.assertEqual(rc, 1)
        self.assertNotIn("Traceback", err)
        self.assertIsNone(takeout.load_index())

    def test_join_failure_exits_1(self):
        fake = FakeSsh(parts=["takeout-1.tgz"], done=["takeout-1.done"], files={"takeout-1.media.jsonl": jl([{"path": "x"}]), "takeout-1.meta.jsonl": ""})
        rc, _, err = self.run_cmd(fake)
        self.assertEqual(rc, 1)
        self.assertIn("読めませんでした", err)

    def test_start_command_shape(self):
        fake = FakeSsh(parts=["takeout-1.tgz"])
        self.run_cmd(fake)
        cmd = fake.started()[0]
        self.assertIn("echo $! > ", cmd)
        self.assertIn("/pid", cmd.split("echo $! > ")[1])
        self.assertIn("< /dev/null", cmd)
        self.assertNotIn("cd ", cmd)

    def test_part_names_are_quoted_in_cat(self):
        fake = FakeSsh(parts=["takeout-1 a.tgz"], done=["takeout-1 a.done"], files={})
        self.run_cmd(fake)
        cats = [c for c, _ in fake.calls if "cat -- " in c]
        self.assertTrue(any("'takeout-1 a.media.jsonl'" in c for c in cats))
        self.assertTrue(any("'takeout-1 a.meta.jsonl'" in c for c in cats))

    def test_no_tgz_exits_1(self):
        fake = FakeSsh(parts=["readme.txt"])
        rc, _, err = self.run_cmd(fake)
        self.assertEqual(rc, 1)
        self.assertIn("takeout-*.tgz", err)
        self.assertEqual(fake.started(), [])

    def test_partially_done_restarts_without_collecting(self):
        fake = FakeSsh(parts=["takeout-1.tgz", "takeout-2.tgz"], done=["takeout-1.done"])
        rc, _, _ = self.run_cmd(fake)
        self.assertEqual(rc, 0)
        self.assertEqual(len(fake.started()), 1)
        self.assertFalse([c for c, _ in fake.calls if "cat -- " in c])
        self.assertFalse((takeout.state_dir() / "takeout-index.jsonl").exists())

    def test_log_tail_printed_before_start(self):
        fake = FakeSsh(parts=["takeout-1.tgz"], log="BOOM\n")
        rc, out, _ = self.run_cmd(fake)
        order = [c for c, _ in fake.calls if "tail" in c or "nohup" in c]
        self.assertIn("tail", order[0])
        self.assertIn("nohup", order[1])
        self.assertIn("BOOM", out)

    def test_unmatched_examples_capped_at_10(self):
        fake = FakeSsh(parts=["takeout-1.tgz"], done=["takeout-1.done"], files={"takeout-1.media.jsonl": "", "takeout-1.meta.jsonl": ""})
        stats = {"matched": 0, "unmatched": 15, "ambiguous": 0, "conflicts": 0, "unmatchedExamples": ["p%d" % i for i in range(15)]}
        with mock.patch.object(takeout.takeout_index, "join", return_value=({}, stats)):
            _, out, _ = self.run_cmd(fake)
        self.assertEqual(out.count("対応なし"), 10)

    def test_running_check_verifies_cmdline(self):
        fake = FakeSsh(parts=["takeout-1.tgz"])
        self.run_cmd(fake)
        cmd = [c for c, _ in fake.calls if "kill -0" in c][0]
        self.assertIn("/proc/$p/cmdline", cmd)
        self.assertIn("takeout_index", cmd)

    def test_default_ssh_argv(self):
        with mock.patch.object(takeout.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, b"", b"")) as run:
            takeout.default_ssh("-weird")(["echo hi"], b"x")
        self.assertEqual(run.call_args[0][0], ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "--", "-weird", "echo hi"])
        self.assertEqual(run.call_args[1]["input"], b"x")

    def test_unreadable_index_script_exits_1(self):
        ssh = FakeSsh(parts=["takeout-1.tgz"])
        err = io.StringIO()
        with mock.patch.object(takeout, "INDEX_SCRIPT", takeout.Path(self.tmp.name) / "missing.py"), \
                contextlib.redirect_stderr(err):
            code = takeout.index_cmd("nas", SRC, ssh=ssh)
        self.assertEqual(code, 1)
        self.assertEqual(ssh.calls, [])
        self.assertIn("missing.py", err.getvalue())
        self.assertIn("読めません", err.getvalue())

    def test_load_index_missing(self):
        self.assertIsNone(takeout.load_index())

    def test_src_required(self):
        env = {k: v for k, v in os.environ.items() if k != "IMMICH_TAKEOUT_SRC"}
        err = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), contextlib.redirect_stderr(err):
            self.assertEqual(cli.main(["takeout", "index"]), 2)


TAKEN = 1565586180  # 2019-08-12T05:03:00Z = 14:03:00 JST


def fx(i, checksum, created="2019-08-12T05:03:00.000Z", lat=None, name=None, stack=None):
    exif = {"latitude": lat} if lat is not None else {}
    return {"id": i, "originalFileName": name or i + ".JPG", "checksum": checksum, "fileCreatedAt": created,
            "exifInfo": exif, "stack": stack, "isTrashed": False}


def entry(taken=TAKEN, geo=None):
    return {"taken": taken, "geo": geo, "path": "p.json"}


class FixPlanTest(unittest.TestCase):
    H = 24 * 3600

    def plan(self, assets, index, dates=True, geo=True):
        return takeout.fix_plan(assets, index, self.H, dates, geo)

    def test_matches_by_checksum_not_name(self):
        a = fx("a", sha("b"), created="2020-01-01T00:00:00.000Z", name="IMG.JPG")
        self.assertEqual(self.plan([a], {sha("a"): entry()}), [])

    def test_min_diff_24h(self):
        idx = {sha("a"): entry()}
        near = fx("a", sha("a"), created="2019-08-11T06:03:00.000Z")  # 23h
        far = fx("b", sha("a"), created="2019-08-11T04:03:00.000Z")  # 25h
        self.assertEqual(self.plan([near], idx), [])
        p = self.plan([far], idx)
        self.assertEqual([e["id"] for e in p], ["b"])
        self.assertEqual(p[0]["diff_s"], 25 * 3600)

    def test_written_value_is_jst(self):
        p = self.plan([fx("a", sha("a"), created="2020-01-01T00:00:00.000Z")], {sha("a"): entry()})
        self.assertEqual(p[0]["dateTimeOriginal"], "2019-08-12T14:03:00.000+09:00")

    def test_no_usable_current_time_is_candidate(self):
        p = self.plan([fx("a", sha("a"), created="2019-08-12T05:03:00")], {sha("a"): entry()})
        self.assertEqual(p, [{"id": "a", "dateTimeOriginal": "2019-08-12T14:03:00.000+09:00"}])

    def test_geo_only_when_missing(self):
        idx = {sha("a"): entry(geo=[35.0, 139.0, 1.0])}
        has = fx("a", sha("a"), lat=1.0)
        none = fx("b", sha("a"))
        self.assertEqual(self.plan([has], idx), [])
        self.assertEqual(self.plan([none], idx), [{"id": "b", "latitude": 35.0, "longitude": 139.0}])

    def test_geo_null_in_index_skipped(self):
        self.assertEqual(self.plan([fx("a", sha("a"))], {sha("a"): entry(geo=None)}), [])

    def test_missing_exif_info_gets_no_geo(self):
        idx = {sha("a"): entry(geo=[35.0, 139.0, 1.0])}
        a = fx("a", sha("a"), created="2020-01-01T00:00:00.000Z")
        del a["exifInfo"]
        p = self.plan([a], idx)
        self.assertEqual([k for k in p[0] if k not in ("id", "diff_s")], ["dateTimeOriginal"])
        b = fx("b", sha("a"))
        b["exifInfo"] = None
        self.assertEqual(self.plan([b], idx), [])

    def test_taken_none_in_index_writes_no_date(self):
        a = fx("a", sha("a"), created="2020-01-01T00:00:00.000Z")
        self.assertEqual(self.plan([a], {sha("a"): entry(taken=None)}), [])
        p = self.plan([a], {sha("a"): entry(taken=None, geo=[35.0, 139.0, 1.0])})
        self.assertEqual(p, [{"id": "a", "latitude": 35.0, "longitude": 139.0}])

    def test_no_dates_no_geo_flags(self):
        idx = {sha("a"): entry(geo=[35.0, 139.0, 1.0])}
        a = fx("a", sha("a"), created="2020-01-01T00:00:00.000Z")
        p = self.plan([a], idx, dates=False)
        self.assertEqual(p, [{"id": "a", "latitude": 35.0, "longitude": 139.0}])
        p = self.plan([a], idx, geo=False)
        self.assertEqual([k for k in p[0] if k not in ("id", "diff_s")], ["dateTimeOriginal"])


class FixCliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def run_cli(self, argv, url, index=None):
        if index is not None:
            with mock.patch.dict(os.environ, {"XDG_STATE_HOME": self.tmp.name}):
                takeout._write_index(index)
        out, err = io.StringIO(), io.StringIO()
        env = {"IMMICH_URL": url, "XDG_STATE_HOME": self.tmp.name}
        with mock.patch.dict(os.environ, env, clear=True), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(argv)
        return code, out.getvalue(), err.getvalue()

    def serve(self, srv, assets):
        srv.routes[("POST", "/api/search/metadata")] = (200, {"assets": {"items": assets, "nextCursor": None}})

    def puts(self, srv):
        return [r for r in srv.requests if r.method == "PATCH"]

    def test_stack_partner_gets_same_date(self):
        stack = {"id": "s", "assetCount": 2, "primaryAssetId": "a"}
        a = fx("a", sha("a"), created="2020-01-01T00:00:00.000Z", stack=stack)
        raw = fx("a-raw", sha("z"), created="2020-01-01T00:00:00.000Z", stack=stack)
        with FakeImmich() as srv:
            self.serve(srv, [a])
            srv.routes[("GET", "/api/stacks/s")] = (200, {"id": "s", "assets": [a, raw]})
            srv.routes[("PATCH", "/api/assets/a")] = (204, None)
            srv.routes[("PATCH", "/api/assets/a-raw")] = (204, None)
            code, _, _ = self.run_cli(["takeout", "fix", "--apply"], srv.url, {sha("a"): entry()})
            puts = self.puts(srv)
        self.assertEqual(code, 0)
        self.assertEqual({r.path: r.body for r in puts},
                         {"/api/assets/a": {"dateTimeOriginal": "2019-08-12T14:03:00.000+09:00"},
                          "/api/assets/a-raw": {"dateTimeOriginal": "2019-08-12T14:03:00.000+09:00"}})

    def test_partner_in_plan_not_put_twice(self):
        stack = {"id": "s", "assetCount": 2, "primaryAssetId": "a"}
        a = fx("a", sha("a"), created="2020-01-01T00:00:00.000Z", stack=stack)
        b = fx("b", sha("b"), created="2020-01-01T00:00:00.000Z", stack=stack)
        with FakeImmich() as srv:
            self.serve(srv, [a, b])
            srv.routes[("GET", "/api/stacks/s")] = (200, {"id": "s", "assets": [a, b]})
            srv.routes[("PATCH", "/api/assets/a")] = (204, None)
            srv.routes[("PATCH", "/api/assets/b")] = (204, None)
            code, _, _ = self.run_cli(["takeout", "fix", "--apply"], srv.url, {sha("a"): entry(), sha("b"): entry(TAKEN + 60)})
            paths = [r.path for r in self.puts(srv)]
        self.assertEqual(code, 0)
        self.assertEqual(sorted(paths), ["/api/assets/a", "/api/assets/b"])

    def test_dry_run_counts_dates_and_geo_separately(self):
        geo = [35.0, 139.0, 1.0]
        assets = [fx("a", sha("a"), created="2020-01-01T00:00:00.000Z"),
                  fx("b", sha("b"), created="2019-08-12T05:03:00.000Z"),
                  fx("c", sha("c"), created="2020-01-01T00:00:00.000Z", lat=1.0, name="C.JPG")]
        idx = {sha("a"): entry(geo=geo), sha("b"): entry(geo=geo), sha("c"): entry(geo=geo)}
        with FakeImmich() as srv:
            self.serve(srv, assets)
            code, out, _ = self.run_cli(["takeout", "fix"], srv.url, idx)
            puts = self.puts(srv)
        self.assertEqual(code, 0)
        self.assertEqual(puts, [])
        self.assertIn("撮影日時を直す: 2 件", out)
        self.assertIn("位置を入れる: 2 件", out)
        self.assertIn("C.JPG: 2020-01-01 09:00:00 JST → 2019-08-12 14:03:00 JST（差 ", out)
        self.assertIn("--apply", out)

    def test_apply_sends_date_and_geo_in_one_put(self):
        a = fx("a", sha("a"), created="2020-01-01T00:00:00.000Z")
        with FakeImmich() as srv:
            self.serve(srv, [a])
            srv.routes[("PATCH", "/api/assets/a")] = (204, None)
            code, _, _ = self.run_cli(["takeout", "fix", "--apply"], srv.url, {sha("a"): entry(geo=[35.0, 139.0, 1.0])})
            puts = self.puts(srv)
        self.assertEqual(code, 0)
        self.assertEqual(len(puts), 1)
        self.assertEqual(puts[0].body, {"dateTimeOriginal": "2019-08-12T14:03:00.000+09:00", "latitude": 35.0, "longitude": 139.0})

    def test_failure_continues_and_exits_1(self):
        assets = [fx("a", sha("a"), created="2020-01-01T00:00:00.000Z"), fx("b", sha("b"), created="2020-01-01T00:00:00.000Z")]
        with FakeImmich() as srv:
            self.serve(srv, assets)
            srv.routes[("PATCH", "/api/assets/a")] = (400, {"message": "bad"})
            srv.routes[("PATCH", "/api/assets/b")] = (204, None)
            code, out, _ = self.run_cli(["takeout", "fix", "--apply"], srv.url, {sha("a"): entry(), sha("b"): entry()})
            n = len(self.puts(srv))
        self.assertEqual((code, n), (1, 2))
        self.assertIn("失敗 1", out)

    def test_auth_error_exits_3(self):
        with FakeImmich() as srv:
            srv.routes[("POST", "/api/search/metadata")] = (401, {"message": "no"})
            code, _, _ = self.run_cli(["takeout", "fix"], srv.url, {sha("a"): entry()})
        self.assertEqual(code, 3)

    def test_json_dumps_plan(self):
        with FakeImmich() as srv:
            self.serve(srv, [fx("a", sha("a"), created="2020-01-01T00:00:00.000Z")])
            code, out, _ = self.run_cli(["takeout", "fix", "--json"], srv.url, {sha("a"): entry()})
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["plan"][0]["id"], "a")

    def test_missing_index_exits_1(self):
        code, _, err = self.run_cli(["takeout", "fix"], "http://127.0.0.1:1")
        self.assertEqual(code, 1)
        self.assertIn("takeout index", err)

    def test_no_dates_and_no_geo_exits_2(self):
        code, _, _ = self.run_cli(["takeout", "fix", "--no-dates", "--no-geo"], "http://127.0.0.1:1")
        self.assertEqual(code, 2)

    def test_dupes_list_marks_takeout(self):
        g = {"duplicateId": "d", "assets": [fx("a", sha("a")), fx("b", sha("b"))]}
        for a in g["assets"]:
            a["exifInfo"] = {"fileSizeInByte": 1}
        with FakeImmich() as srv:
            srv.routes[("GET", "/api/duplicates")] = (200, [g])
            code, out, _ = self.run_cli(["dupes", "list", "--json"], srv.url, {sha("b"): entry()})
        self.assertEqual(code, 0)
        self.assertEqual([a["takeout"] for a in json.loads(out)[0]["assets"]], [False, True])

    def stacked_pair(self):
        stack = {"id": "s", "assetCount": 2, "primaryAssetId": "a"}
        a = fx("a", sha("a"), created="2020-01-01T00:00:00.000Z", stack=stack)
        b = fx("b", sha("b"), created="2019-08-12T05:03:00.000Z", stack=stack)
        return a, b

    def serve_stack(self, srv, a, b, strip=False):
        # 仲間の stack を欠いた応答でも、stacks の資産 id だけで仲間を決められる
        members = [{"id": a["id"]}, {"id": b["id"]}] if strip else [a, b]
        srv.routes[("GET", "/api/stacks/s")] = (200, {"id": "s", "assets": members})
        srv.routes[("PATCH", "/api/assets/a")] = (204, None)
        srv.routes[("PATCH", "/api/assets/b")] = (204, None)

    def test_geo_only_partner_gets_date_in_single_put(self):
        a, b = self.stacked_pair()
        geo = [35.0, 139.0, 1.0]
        with FakeImmich() as srv:
            self.serve(srv, [a, b])
            self.serve_stack(srv, a, b)
            code, _, _ = self.run_cli(["takeout", "fix", "--apply"], srv.url, {sha("a"): entry(), sha("b"): entry(geo=geo)})
            puts = self.puts(srv)
        self.assertEqual(code, 0)
        self.assertEqual({r.path: r.body for r in puts}["/api/assets/b"],
                         {"dateTimeOriginal": "2019-08-12T14:03:00.000+09:00", "latitude": 35.0, "longitude": 139.0})
        self.assertEqual(sorted(r.path for r in puts), ["/api/assets/a", "/api/assets/b"])

    def test_dry_run_counts_stack_partners(self):
        a, b = self.stacked_pair()
        with FakeImmich() as srv:
            self.serve(srv, [a, b])
            self.serve_stack(srv, a, b)
            code, out, _ = self.run_cli(["takeout", "fix"], srv.url, {sha("a"): entry()})
            puts = self.puts(srv)
        self.assertEqual(code, 0)
        self.assertEqual(puts, [])
        self.assertIn("スタックの仲間も日時を合わせる: 1 件", out)

    def test_partners_from_stacks_response_ids(self):
        a, b = self.stacked_pair()
        with FakeImmich() as srv:
            self.serve(srv, [a])
            self.serve_stack(srv, a, b, strip=True)
            code, _, _ = self.run_cli(["takeout", "fix", "--apply"], srv.url, {sha("a"): entry()})
            paths = [r.path for r in self.puts(srv)]
        self.assertEqual(code, 0)
        self.assertEqual(sorted(paths), ["/api/assets/a", "/api/assets/b"])

    def test_mover_without_stack_key_filled_and_partner_dated(self):
        a, b = self.stacked_pair()
        bare = dict(a)
        del bare["stack"]
        with FakeImmich() as srv:
            self.serve(srv, [bare])
            self.serve_stack(srv, a, b)
            srv.routes[("GET", "/api/assets/a")] = (200, a)
            code, _, _ = self.run_cli(["takeout", "fix", "--apply"], srv.url, {sha("a"): entry()})
            paths = [r.path for r in self.puts(srv)]
        self.assertEqual(code, 0)
        self.assertEqual(sorted(paths), ["/api/assets/a", "/api/assets/b"])

    def test_mover_with_unknown_stack_exits_1_without_writing(self):
        a, _ = self.stacked_pair()
        del a["stack"]
        with FakeImmich() as srv:
            self.serve(srv, [a])
            srv.routes[("GET", "/api/assets/a")] = (500, {"message": "x"})
            srv.routes[("PATCH", "/api/assets/a")] = (204, None)
            code, _, err = self.run_cli(["takeout", "fix", "--apply"], srv.url, {sha("a"): entry()})
            puts = self.puts(srv)
        self.assertEqual(code, 1)
        self.assertEqual(puts, [])
        self.assertIn("スタックの有無を確かめられない", err)

    def test_geo_only_item_needs_no_stack_check(self):
        a = fx("a", sha("a"))
        del a["stack"]
        with FakeImmich() as srv:
            self.serve(srv, [a])
            srv.routes[("PATCH", "/api/assets/a")] = (204, None)
            code, _, _ = self.run_cli(["takeout", "fix", "--apply"], srv.url, {sha("a"): entry(geo=[35.0, 139.0, 1.0])})
            gets = [r.path for r in srv.requests if r.method == "GET"]
        self.assertEqual(code, 0)
        self.assertEqual(gets, [])

    def test_json_lists_partners_with_dates(self):
        a, b = self.stacked_pair()
        with FakeImmich() as srv:
            self.serve(srv, [a, b])
            self.serve_stack(srv, a, b)
            code, out, _ = self.run_cli(["takeout", "fix", "--json"], srv.url, {sha("a"): entry()})
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual([e["id"] for e in data["plan"]], ["a"])
        self.assertEqual(data["partners"], [{"id": "b", "dateTimeOriginal": "2019-08-12T14:03:00.000+09:00", "from": "a"}])

    def test_json_apply_keeps_stdout_json(self):
        with FakeImmich() as srv:
            self.serve(srv, [fx("a", sha("a"), created="2020-01-01T00:00:00.000Z")])
            srv.routes[("PATCH", "/api/assets/a")] = (204, None)
            code, out, err = self.run_cli(["takeout", "fix", "--json", "--apply"], srv.url, {sha("a"): entry()})
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["plan"][0]["id"], "a")
        self.assertIn("書きました", err)

    def test_dupes_list_survives_corrupt_index(self):
        with FakeImmich() as srv:
            srv.routes[("GET", "/api/duplicates")] = (200, [])
            with mock.patch.dict(os.environ, {"XDG_STATE_HOME": self.tmp.name}):
                takeout.state_dir().mkdir(parents=True, exist_ok=True)
                (takeout.state_dir() / takeout.INDEX_NAME).write_text("{broken\n")
            code, out, err = self.run_cli(["dupes", "list", "--json"], srv.url)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out), [])
        self.assertIn("索引", err)


if __name__ == "__main__":
    unittest.main()
