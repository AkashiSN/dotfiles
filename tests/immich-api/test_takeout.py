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

import cli  # noqa: E402
import takeout  # noqa: E402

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

    def test_load_index_missing(self):
        self.assertIsNone(takeout.load_index())

    def test_src_required(self):
        env = {k: v for k, v in os.environ.items() if k != "IMMICH_TAKEOUT_SRC"}
        err = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), contextlib.redirect_stderr(err):
            self.assertEqual(cli.main(["takeout", "index"]), 2)


if __name__ == "__main__":
    unittest.main()
