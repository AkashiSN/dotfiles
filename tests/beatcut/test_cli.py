import argparse
import importlib.machinery
import importlib.util
from pathlib import Path

import pytest

ENTRY = Path(__file__).resolve().parents[2] / "dot_local" / "bin" / "executable_beatcut"


def _entry():
    loader = importlib.machinery.SourceFileLoader("beatcut_entry", str(ENTRY))
    spec = importlib.util.spec_from_loader("beatcut_entry", loader)
    m = importlib.util.module_from_spec(spec)
    loader.exec_module(m)
    return m


@pytest.mark.parametrize("cmd", ["analyze", "open"])
def test_cut_version_is_not_analyzed(tmp_path, monkeypatch, cmd):
    m = _entry()
    cut = tmp_path / "曲_削除8-16_0123abcd.wav"
    cut.write_bytes(b"w")
    monkeypatch.setattr(m, "run_into", lambda *a, **k: pytest.fail("analyzed the cut version"))
    monkeypatch.setattr(m, "_cut_map", lambda song: dict(song=str(tmp_path / "曲.flac")))
    monkeypatch.setattr(m, "song_data", lambda song: dict(sections=[], phrases=[], cut_from=dict(song="曲.flac")))
    monkeypatch.setattr(m, "serve", lambda args: None)
    args = argparse.Namespace(song=str(cut), cmd=cmd, out=None)
    m.analyze(args) if cmd == "analyze" else m.open_(args)
    assert not (tmp_path / "曲_削除8-16_0123abcd.beatcut").exists()
