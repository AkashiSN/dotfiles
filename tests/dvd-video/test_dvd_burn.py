"""dvd-video burn の呼び出し方。本物の hdiutil / drutil には、偽物の関数とサンドボックスの両方で届かないようにする。"""
import subprocess
from pathlib import Path

import pytest

TOOL = Path(__file__).resolve().parents[2] / "dot_local/bin/executable_dvd-video"
DENY = "(version 1)(allow default)" + "".join(
    f'(deny process-exec (literal "/usr/bin/{t}") (literal "/usr/sbin/{t}"))' for t in ("hdiutil", "drutil", "diskutil"))
FAKES = """
python3() { return 0; }
drutil() { if [[ $1 == list ]]; then printf 'Vendor\\n1 FAKE\\n'; else echo '    Writability: appendable, blank'; fi; }
hdiutil() { echo "$*" >>"$LOG"; [[ $* == *-testburn* ]]; }
export -f python3 drutil hdiutil
exec bash "$@"
"""


def burn(tmp_path, *args):
    """本番の書き込みで失敗させて、そこまでに呼んだ hdiutil の引数を返す"""
    iso, log = tmp_path / "a.iso", tmp_path / "log"
    iso.write_bytes(b"x")
    subprocess.run(["/usr/bin/sandbox-exec", "-p", DENY, "bash", "-c", FAKES, "x", str(TOOL), "burn", str(iso), *args],
                   env={"PATH": "/usr/bin:/bin:/usr/sbin", "LOG": str(log)}, capture_output=True, text=True)
    return [line.replace(str(iso), "ISO") for line in log.read_text().splitlines()]


REAL = "burn -speed 4 -forceclose -verifyburn -noeject ISO"


@pytest.mark.parametrize("args", [(), ("--no-test",)])
def test_no_test_burn_by_default(tmp_path, args):
    assert burn(tmp_path, *args) == [REAL]


def test_test_burn_on_request(tmp_path):
    assert burn(tmp_path, "--test") == ["burn -testburn -noeject -speed 4 ISO", REAL]


def test_sandbox_blocks_the_real_tools():
    for tool in ("hdiutil", "drutil"):
        p = subprocess.run(["/usr/bin/sandbox-exec", "-p", DENY, f"/usr/bin/{tool}", "help"], capture_output=True)
        assert p.returncode != 0 and b"not permitted" in p.stderr
