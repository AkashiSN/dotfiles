import json
import os
import threading
from pathlib import Path

import pytest

from beatcut.picker import AppPicker, NoPicker, OsaPicker, PickerBusy, default_picker


class Pipes:
    """AppPicker とアプリ役のテストをつなぐパイプの両端."""

    def __init__(self):
        r1, w1 = os.pipe()  # picker -> アプリ
        r2, w2 = os.pipe()  # アプリ -> picker
        self.to_app = open(w1, "w", encoding="utf-8")
        self.app_in = open(r1, "r", encoding="utf-8")
        self.to_picker = open(w2, "w", encoding="utf-8")
        self.picker_in = open(r2, "r", encoding="utf-8")

    def reply(self, obj):
        self.to_picker.write((obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False)) + "\n")
        self.to_picker.flush()

    def close(self):
        for f in (self.to_app, self.app_in, self.to_picker, self.picker_in):
            try:
                f.close()
            except OSError:
                pass


@pytest.fixture
def pipes():
    p = Pipes()
    yield p
    p.close()


def pick_in_thread(picker, kind):
    out = {}

    def run():
        try:
            out["r"] = picker.pick(kind)
        except Exception as e:  # noqa: BLE001
            out["e"] = e

    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t, out


def test_app_picker_roundtrip_with_newline_path(pipes):
    p = AppPicker(pipes.to_app, pipes.picker_in)
    t, out = pick_in_thread(p, "song")
    req = json.loads(pipes.app_in.readline())
    assert req["op"] == "pick" and req["kind"] == "song" and isinstance(req["id"], int)
    pipes.reply("これは壊れた行")  # 捨てる
    pipes.reply({"id": req["id"] + 100, "path": "/tmp/other"})  # 待っていない id は捨てる
    pipes.reply({"id": req["id"], "path": "/tmp/a\nb 曲.flac"})
    t.join(5)
    assert out["r"] == Path("/tmp/a\nb 曲.flac")
    assert not p.busy
    t, out = pick_in_thread(p, "project")  # 2 回目は別の id
    req2 = json.loads(pipes.app_in.readline())
    assert req2["kind"] == "project" and req2["id"] != req["id"]
    pipes.reply({"id": req2["id"], "cancel": True})
    t.join(5)
    assert out["r"] is None


def test_app_picker_eof_cancels(pipes):
    p = AppPicker(pipes.to_app, pipes.picker_in)
    t, out = pick_in_thread(p, "song")
    pipes.app_in.readline()
    pipes.to_picker.close()
    t.join(5)
    assert not t.is_alive() and out["r"] is None
    assert p.pick("project") is None  # 以後の要求もすぐ取り消し
    assert p.available


def test_app_picker_eof_calls_on_eof(pipes):
    eof = threading.Event()
    AppPicker(pipes.to_app, pipes.picker_in, on_eof=eof.set)
    assert not eof.wait(0.1)
    pipes.to_picker.close()
    assert eof.wait(5)


def test_app_picker_busy(pipes):
    p = AppPicker(pipes.to_app, pipes.picker_in)
    t, out = pick_in_thread(p, "song")
    req = json.loads(pipes.app_in.readline())
    assert p.busy
    with pytest.raises(PickerBusy):
        p.pick("song")
    pipes.reply({"id": req["id"], "cancel": True})
    t.join(5)
    assert out["r"] is None and not p.busy


def test_bad_kind(pipes):
    with pytest.raises(ValueError):
        AppPicker(pipes.to_app, pipes.picker_in).pick("other")


def test_osa_picker_scripts_and_results(monkeypatch):
    import subprocess

    calls = []
    result = {}

    def fake_run(cmd, **kw):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, **result)

    monkeypatch.setattr(subprocess, "run", fake_run)
    p = OsaPicker()
    result.update(returncode=0, stdout="/Users/x/a b\nc.flac\n", stderr="")
    assert p.pick("song") == Path("/Users/x/a b\nc.flac")
    assert "choose file of type" in calls[-1][2] and "flac" in calls[-1][2]
    result.update(returncode=0, stdout="/Users/x/曲.beatcut/\n", stderr="")
    assert p.pick("project") == Path("/Users/x/曲.beatcut")
    assert "choose folder" in calls[-1][2]
    result.update(returncode=1, stdout="", stderr="execution error: User canceled. (-128)")
    assert p.pick("song") is None
    result.update(returncode=2, stdout="", stderr="boom")
    with pytest.raises(RuntimeError, match="boom"):
        p.pick("song")


def test_default_picker(monkeypatch, pipes):
    assert isinstance(default_picker(True, pipes.picker_in, pipes.to_app), AppPicker)
    monkeypatch.setattr("sys.platform", "darwin")
    assert isinstance(default_picker(False, None, None), OsaPicker)
    monkeypatch.setattr("sys.platform", "linux")
    n = default_picker(False, None, None)
    assert isinstance(n, NoPicker) and not n.available


def test_no_picker_unavailable():
    assert NoPicker().available is False
