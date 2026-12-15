import argparse
import importlib.machinery
import importlib.util
from pathlib import Path

import pytest

import fixture

ENTRY = Path(__file__).resolve().parents[2] / "dot_local" / "bin" / "executable_beatcut"


def _entry():
    loader = importlib.machinery.SourceFileLoader("beatcut_entry", str(ENTRY))
    spec = importlib.util.spec_from_loader("beatcut_entry", loader)
    m = importlib.util.module_from_spec(spec)
    loader.exec_module(m)
    return m


@pytest.mark.parametrize("cmd", ["analyze", "open"])
def test_cut_version_is_not_analyzed(tmp_path, monkeypatch, cmd):
    from beatcut.cutter import Cutter, save_cut

    m = _entry()
    p = fixture.make_project(tmp_path, seconds=40.0)
    c = Cutter(p)
    out, joins, keep = c.render(["8-12"])
    c.write(out, tmp_path / "w.wav")
    cut, _ = save_cut(p, tmp_path / "w.wav", dict(remove=["8-12"], mute=[], search=True, trim=True, xfade_ms=20.0),
                      keep, c.head_cut, joins)
    monkeypatch.setattr(m, "run_into", lambda *a, **k: pytest.fail("analyzed the cut version"))
    monkeypatch.setattr(m, "serve", lambda *a, **k: None)
    args = argparse.Namespace(song=str(cut), cmd=cmd, out=None, port=0, no_open=True)
    m.analyze(args) if cmd == "analyze" else m.open_(args)
    assert not (p.cuts_dir / f"{cut.stem}.beatcut").exists()
