import threading

import fixture
import numpy as np
import soundfile as sf
from beatcut.cutter import flac_to_wav, to_pcm24, write_pcm24
from beatcut.project import file_sha1
from beatcut.server import make_server


def _signal():
    rng = np.random.default_rng(0)
    x = rng.uniform(-1.2, 1.2, (2, 5000))  # 範囲外も入れて端の丸めを見る
    x[:, :4] = [[0.5 / 2**23, 1.5 / 2**23, -0.5 / 2**23, 1.0]] * 2  # 偶数への丸めと上端
    return x


def test_to_pcm24_rounds_half_even_and_clips():
    q = to_pcm24(_signal())
    assert q.dtype == np.int32 and q.shape == (5000, 2)
    assert q[:4, 0].tolist() == [0, 2, 0, 2**23 - 1]
    assert q.min() == -(2**23) and q.max() == 2**23 - 1


def test_flac_roundtrip_equals_direct_wav(tmp_path):
    x = _signal()
    write_pcm24(x, tmp_path / "a.flac", 44100)
    write_pcm24(x, tmp_path / "direct.wav", 44100)
    flac_to_wav(tmp_path / "a.flac", tmp_path / "via.wav")
    assert (tmp_path / "via.wav").read_bytes() == (tmp_path / "direct.wav").read_bytes()
    got, _ = sf.read(str(tmp_path / "direct.wav"), dtype="int32")
    assert np.array_equal(got >> 8, to_pcm24(x))


def test_screen_save_and_cli_cut_give_the_same_file(tmp_path, capsys):
    import test_cli
    import test_server

    proj = fixture.make_project(tmp_path / "w", seconds=40.0)
    s = make_server(proj, 0)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    try:
        r = test_server.post(s, "/api/cut", dict(remove=["8-12"], mute=[], search=True, trim=True, xfade_ms=20.0))
        saved = test_server.post(s, "/api/save", {"id": r["id"]})
    finally:
        s.shutdown()
        s.server_close()
    assert saved["written"] is True
    cuts = sorted((proj.root / "cuts").iterdir())
    m = test_cli._entry()
    m.main(["cut", str(proj.root), "--remove", "8-12"])
    assert "書き出さなかった" in capsys.readouterr().out
    assert sorted((proj.root / "cuts").iterdir()) == cuts and len(cuts) == 1
    prev = proj.root / "previews" / f"{r['id']}.flac"
    a, _ = sf.read(str(prev), dtype="int32")
    b, _ = sf.read(str(cuts[0]), dtype="int32")
    assert np.array_equal(a, b) and cuts[0].stem.endswith(file_sha1(cuts[0])[:8])
