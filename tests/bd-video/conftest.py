"""bd-video のテストで使う合成動画と、make の実行。"""

import itertools
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
LIBEXEC = ROOT / "dot_local" / "libexec" / "bd-video"
CHECK_ISO = LIBEXEC / "executable_check-iso.py"
sys.path.insert(0, str(LIBEXEC))
BD_VIDEO = ROOT / "dot_local" / "bin" / "executable_bd-video"
TSMUXER = Path(os.environ.get("TSMUXER", Path.home() / ".local/libexec/bd-video/tsMuxeR"))


def _ffmpeg(*args):
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", *map(str, args)], check=True)


@pytest.fixture(scope="session")
def clip(tmp_path_factory):
    """合成動画を作る関数。1 本ごとに別のフォルダへ置く。

    opts:
      video        映像の lavfi の元（既定は動く testsrc2）
      vf           映像に足すフィルタ
      vargs        映像の符号化に足す引数
      sound        音声の lavfi の元（既定は 440Hz）
      audio_dur    音声の長さ（既定は dur と同じ）
      audio_delay  音声を遅らせる秒数
      video_delay  映像を遅らせる秒数
      rotation     表示の回転（ffmpeg の -display_rotation。反時計回りの度数）
    """
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg が無い")

    def make(name, *, rate="30000/1001", size="1920x1080", dur=3, audio=True, **opts):
        video = opts.pop("video", "testsrc2")
        vf = opts.pop("vf", None)
        vargs = opts.pop("vargs", [])
        sound = opts.pop("sound", "sine=frequency=440")
        audio_dur = opts.pop("audio_dur", dur)
        audio_delay = opts.pop("audio_delay", 0)
        video_delay = opts.pop("video_delay", 0)
        rotation = opts.pop("rotation", None)
        assert not opts, f"知らない指定: {opts}"

        path = tmp_path_factory.mktemp("clip") / name
        src = video + (":" if "=" in video else "=") + f"size={size}:rate={rate}"
        args = ["-itsoffset", video_delay, "-t", dur, "-f", "lavfi", "-i", src]
        if audio:
            args += ["-itsoffset", audio_delay, "-t", audio_dur, "-f", "lavfi", "-i", sound]
        args += ["-map", "0:v"]
        if vf:
            args += ["-vf", vf]
        args += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", *vargs]
        if audio:
            args += ["-map", "1:a", "-c:a", "aac", "-ar", "48000"]
        _ffmpeg(*args, path)
        if rotation is not None:
            plain = path.with_name("plain" + path.suffix)
            path.rename(plain)
            _ffmpeg("-display_rotation", rotation, "-i", plain, "-c", "copy", path)
            plain.unlink()
        return path

    return make


@pytest.fixture(scope="session")
def run_make(tmp_path_factory):
    """`bd-video make` を、合否を固定した偽の検査で動かす関数。

    偽の検査は、受け取った引数を `fake-check: ...` の形で標準出力へ出す。
    圧縮は速い設定にする。env={"BD_X264_PRESET": None} で既定の設定になる。
    """
    if (platform.system(), platform.machine()) != ("Darwin", "arm64"):
        pytest.skip("tsMuxeR は macOS の Apple Silicon だけで動く")
    if not os.access(TSMUXER, os.X_OK):
        pytest.skip(f"{TSMUXER} が無い")
    fakes = tmp_path_factory.mktemp("fake-check")
    for name, code in (("ok", 0), ("ng", 1)):
        (fakes / f"{name}.py").write_text(
            "import os, sys\n"
            "assert os.path.getsize(sys.argv[1]) > 0\n"
            "print('fake-check:', *sys.argv[1:])\n"
            f"sys.exit({code})\n"
        )

    def run(*args, check_ok=True, env=None, cwd=None):
        full = {
            **os.environ,
            "TSMUXER": str(TSMUXER),
            "BD_CHECK_ISO": str(fakes / ("ok.py" if check_ok else "ng.py")),
            "BD_X264_PRESET": "veryfast",
            **(env or {}),
        }
        return subprocess.run(
            ["/bin/bash", str(BD_VIDEO), "make", *map(str, args)],
            env={k: v for k, v in full.items() if v is not None},
            cwd=cwd,
            capture_output=True,
            text=True,
        )

    return run


def _build(run_make, out, *clips):
    r = run_make(*clips, "-o", out, "--keep", env={"BD_X264_PRESET": None})
    assert r.returncode == 0, r.stderr
    return out


@pytest.fixture(scope="session")
def iso_30p(clip, run_make, tmp_path_factory):
    """29.97p の 6 秒 + 4 秒。圧縮は既定の設定。作業フォルダは iso.with_suffix(".work")。"""
    a = clip("opening.mov", dur=6)
    b = clip("profile.mov", dur=4)
    return _build(run_make, tmp_path_factory.mktemp("iso30p") / "p30.iso", a, b)


@pytest.fixture(scope="session")
def iso_24p(clip, run_make, tmp_path_factory):
    """23.976p の 3 秒を 1 本。圧縮は既定の設定。作業フォルダは iso.with_suffix(".work")。"""
    a = clip("film.mov", rate="24000/1001")
    return _build(run_make, tmp_path_factory.mktemp("iso24p") / "p24.iso", a)


@pytest.fixture(scope="session")
def iso_60i(clip, run_make, tmp_path_factory):
    """59.94p から変換した本物の 59.94i の 2 秒 + 1 秒。圧縮は既定の設定。作業フォルダは iso.with_suffix(".work")。"""
    a = clip("opening.mov", rate="60000/1001", dur=2)
    b = clip("profile.mov", rate="60000/1001", dur=1)
    return _build(run_make, tmp_path_factory.mktemp("iso60i") / "i60.iso", a, b)


@pytest.fixture
def check():
    """check-iso.py を、make と同じ起動のしかたで動かす関数。"""

    def run(iso, *args):
        return subprocess.run(
            ["python3", "-I", str(CHECK_ISO), str(iso), *map(str, args)], capture_output=True, text=True
        )

    return run


@pytest.fixture
def damage(tmp_path):
    """ISO を複製し、ISO 内のファイル path の offset バイト目から data を書いたものを返す関数。

    backup=True なら BDMV/BACKUP の同じファイルにも書く（BACKUP に無いファイルは本体だけ）。
    """
    import udf

    count = itertools.count(1)

    def run(iso, path, offset, data, *, backup=True):
        out = tmp_path / f"{Path(iso).stem}-damage{next(count)}.iso"
        shutil.copyfile(iso, out)
        with open(out, "r+b") as f:
            files = udf.Volume(f, out.stat().st_size).files
            targets = [files[path]]
            copy = files.get(path.replace("BDMV/", "BDMV/BACKUP/", 1))
            if backup and copy:
                targets.append(copy)
            for target in targets:
                assert offset + len(data) <= target.size
                rest, pos = data, offset
                for start, length in target.extents:
                    if pos < length and rest:
                        f.seek(start + pos)
                        f.write(rest[: length - pos])
                        rest = rest[length - pos :]
                        pos = length
                    pos -= length
        return out

    return run
