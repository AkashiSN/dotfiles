"""bd-video の check / burn / status。ドライブには触れず、drutil / hdiutil / diskutil / dd / caffeinate の偽物で確かめる。

本物の hdiutil burn や取り出しに届かないよう、二重に止める。
  - BD_TEST_BIN を渡すと、スクリプトの PATH はそのフォルダだけになる。偽物が無ければ「見つかりません」で止まる
  - 本物の drutil / hdiutil / diskutil の実行を sandbox-exec で禁じる（PATH の差し替えが壊れても届かない）
"""

import hashlib
import os
import platform
import re
import shutil
import subprocess
import sys

import pytest
from conftest import BD_VIDEO

pytestmark = pytest.mark.skipif(
    (platform.system(), platform.machine()) != ("Darwin", "arm64"), reason="macOS の Apple Silicon だけで動く"
)

REAL = ("/usr/bin/drutil", "/usr/bin/hdiutil", "/usr/sbin/diskutil")
SANDBOX = "(version 1)(allow default)(deny process-exec " + " ".join(f'(literal "{p}")' for p in REAL) + ")"
# 焼く・取り出すことと関係の無い、本物を使う道具
PLAIN = "awk basename cat cmp cut dirname find grep head mktemp readlink rm sed shasum sort tr uname wc".split()
# 実在しない番号。dd の偽物が呼ばれなければ、開けずに失敗する
DISK = "disk987"
BLOCK = 2048
MAX_BLOCKS = 12219392

DRIVE = """\
   Vendor   Product           Rev   Bus       SupportLevel
1  PIONEER  BD-RW   BDR-UD02  1.00  USB       Unsupported
"""
HEAD = """\
 Vendor   Product           Rev 
 PIONEER  BD-RW   BDR-UD02  1.00

"""  # noqa: W291
NO_DISC = HEAD + "           Type: No Media Inserted\n\n"
BUSY = HEAD + "           Type: Media Is Busy\n\n"


# 空の 1 層 BD-R を入れた実機（PIONEER BDR-UD02、macOS 27）の drutil status の表示そのまま
REAL_BLANK_BDR = (
    HEAD
    + """\
           Type: BD-R                 Name: /dev/disk5
   Write Speeds: 2x, 4x, 6x
   Overwritable: 2715:25:17         blocks: 12219392 /  25.03GB /  23.31GiB
     Space Free: 2715:25:17         blocks: 12219392 /  25.03GB /  23.31GiB
     Space Used:   00:00:00         blocks:        0 /   0.00MB /   0.00MiB
    Writability: appendable, blank, overwritable
       Media ID: RITEK BR3

"""
)


def status(kind="BD-R", *, blocks=MAX_BLOCKS, speeds="2x, 4x, 6x", writability="appendable, blank, overwritable"):
    """実機の表示の値だけを差し替えたもの。空の BD-R 以外（BD-RE、書き込み済みなど）の値は推測。

    /dev/disk5 は本物のディスクでありうるので、デバイス名は必ず実在しない番号にする。
    """
    text = REAL_BLANK_BDR
    for old, new in (
        ("Type: BD-R      ", f"Type: {kind:<10}"),
        ("/dev/disk5", f"/dev/{DISK}"),
        ("2x, 4x, 6x", speeds),
        (f"{MAX_BLOCKS:8d}", f"{blocks:8d}"),
        ("appendable, blank, overwritable", writability),
    ):
        assert old in text
        text = text.replace(old, new)
    return text


WRITTEN = status(blocks=0, writability="")

LOG = 'printf "%s\\n" "${0##*/} $*" >>"$FAKE/log"\n'
FAKES = {
    "drutil": """
        case "$1" in
        list) cat "$FAKE/list" ;;
        status) cat "$FAKE/status" ;;
        eject) [[ ! -e "$FAKE/eject-fails" ]] ;;
        *) exit 99 ;;
        esac""",
    "hdiutil": """
        case "$1" in
        burn)
            cat "$FAKE/status-after" >"$FAKE/status"
            [[ ! -e "$FAKE/burn-fails" ]] ;;
        info) [[ ! -e "$FAKE/info-fails" ]] && cat "$FAKE/images" ;;
        attach) printf '/dev/disk986          \\t                               \\t%s\\n' "$FAKE/iso-mount" ;;
        detach) ;;
        *) exit 99 ;;
        esac""",
    "diskutil": f"""
        [[ "$*" == "info /dev/{DISK}" ]] || exit 99
        echo "   Mount Point:               $FAKE/disc-mount" """,
    # ディスクの読み出しだけを、ファイルの読み出しに置き換える
    "dd": f"""
        [[ "$1" == if=/dev/r{DISK} ]] || exit 99
        shift
        if [[ -s "$FAKE/dd-errors" ]]; then
            line=$(head -n 1 "$FAKE/dd-errors")
            [[ -e "$FAKE/dd-always" ]] || sed -i '' 1d "$FAKE/dd-errors"
            echo "dd: /dev/r{DISK}: $line" >&2
            exit 1
        fi
        [[ ! -e "$FAKE/dd-cut" || "$*" != *bs=1048576* ]] || {{ echo "dd: /dev/r{DISK}: Input/output error" >&2; exit 1; }}
        exec /bin/dd if="$FAKE/disc" "$@" """,
    "sleep": "",
    # 渡されたコマンドは、本物と同じように PATH から探して動かす
    "caffeinate": """
        [[ "$1" == -i ]] || exit 99
        shift
        exec "$@" """,
}


class Burner:
    def __init__(self, tmp):
        self.dir = tmp / "fake"
        self.bin = tmp / "bin"
        self.dir.mkdir()
        self.bin.mkdir()
        self.iso = tmp / "結婚 式.iso"
        self.data = os.urandom((1 << 20) + 3 * BLOCK)  # 1MiB で割り切れない大きさ
        self.iso.write_bytes(self.data)
        self.put("disc", self.data + os.urandom(5 * BLOCK))  # ISO の後ろに余りがある
        self.put("list", DRIVE)
        self.put("status", status())
        self.put("status-after", WRITTEN)
        self.put("log", "")
        self.put("images", "framework       : 710.60.3\ndriver          : 710.60.3\n")
        for side in ("iso-mount", "disc-mount"):
            for name in ("BDMV/index.bdmv", "BDMV/STREAM/00000.m2ts"):
                path = self.dir / side / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(name.encode() * 100)
        self.check()

        system = "/usr/bin:/bin:/usr/sbin:/sbin"
        for name in PLAIN:
            (self.bin / name).symlink_to(shutil.which(name, path=system))
        self.tool("python3", f'exec "{sys.executable}" "$@"')
        for name, body in FAKES.items():
            self.tool(name, LOG + body)

    def tool(self, name, body):
        path = self.bin / name
        path.write_text("#!/bin/bash\n" + body + "\n")
        path.chmod(0o755)

    def put(self, name, data):
        path = self.dir / name
        path.write_bytes(data if isinstance(data, bytes) else data.encode())
        return path

    def check(self, code=0, then=""):
        """検査の偽物。then は検査のあとに実行する Python。"""
        self.put(
            "check.py",
            "import os, sys\n"
            "with open(os.environ['FAKE'] + '/log', 'a') as f:\n"
            "    print('check', *sys.argv[1:], file=f)\n"
            "print('NG   偽の検査の項目')\n"
            "print('OK   合った項目')\n"
            f"{then}\n"
            f"sys.exit({code})\n",
        )

    def run(self, *args, answer="", env=None):
        return subprocess.run(
            ["/usr/bin/sandbox-exec", "-p", SANDBOX, "/bin/bash", str(BD_VIDEO), *map(str, args)],
            env={**os.environ, "BD_TEST_BIN": str(self.bin), "BD_CHECK_ISO": str(self.dir / "check.py"),
                 "FAKE": str(self.dir), **(env or {})},
            input=answer, capture_output=True, text=True, timeout=60,
        )  # fmt: skip

    def burn(self, *args, **kw):
        return self.run("burn", self.iso, *args, **kw)

    def calls(self, prefix=""):
        return [line for line in (self.dir / "log").read_text().splitlines() if line.startswith(prefix)]

    @property
    def ejected(self):
        return bool(self.calls("drutil eject") or self.calls("drutil tray"))


@pytest.fixture
def burner(tmp_path):
    return Burner(tmp_path)


def refused(burner, result, *words):
    """理由を出して、焼かずに 1 で終わった。"""
    assert result.returncode == 1, result.stderr
    for word in words:
        assert word in result.stderr
    assert not burner.calls("hdiutil burn")
    assert not burner.ejected


def burned_but_failed(burner, result, *words):
    """焼いたが、突き合わせに通らず、取り出さずに 1 で終わった。"""
    assert result.returncode == 1, result.stderr
    for word in words:
        assert word in result.stderr
    assert len(burner.calls("hdiutil burn")) == 1
    assert not burner.ejected
    assert "完了" not in result.stderr


# ---------- 本物に届かないこと ----------
@pytest.mark.parametrize("path", REAL)
def test_real_tools_cannot_run(path):
    r = subprocess.run(
        ["/usr/bin/sandbox-exec", "-p", SANDBOX, "/bin/bash", "-c", f"{path} help"], capture_output=True, text=True
    )
    assert r.returncode == 126
    assert "Operation not permitted" in r.stderr


@pytest.mark.parametrize("name", ["drutil", "hdiutil", "diskutil", "dd", "shasum", "python3", "cmp", "caffeinate"])
def test_missing_fake_stops_the_burn(burner, name):
    (burner.bin / name).unlink()
    refused(burner, burner.burn(), f"{name} が見つかりません")


@pytest.mark.parametrize("caffeinate", ["fake", "/usr/bin/caffeinate"])
def test_caffeinate_cannot_reach_the_real_hdiutil(burner, caffeinate):
    """caffeinate が本物に差し替わっても、偽物の hdiutil だけが動き、本物は PATH でも絶対パスでも動かない。"""
    program = burner.bin / "caffeinate" if caffeinate == "fake" else caffeinate

    def run(command):
        return subprocess.run(
            ["/usr/bin/sandbox-exec", "-p", SANDBOX, str(program), "-i", command, "info"],
            env={"PATH": str(burner.bin), "FAKE": str(burner.dir)}, capture_output=True, text=True,
        )  # fmt: skip

    assert run("hdiutil").returncode == 0
    assert burner.calls("hdiutil") == ["hdiutil info"]
    burner.put("info-fails", "")
    assert run("hdiutil").returncode == 1  # 失敗も伝わる
    (burner.bin / "hdiutil").unlink()
    r = run("hdiutil")
    assert r.returncode != 0
    assert re.search("not found|No such file", r.stderr), r.stderr
    r = run("/usr/bin/hdiutil")
    assert r.returncode != 0
    assert "Operation not permitted" in r.stderr


def test_burn_does_not_look_for_hdiutil_outside_the_test_bin(burner):
    """hdiutil があると確かめたあとで偽物が消えても、本物を探しに行かない。"""
    burner.check(then=f"os.unlink({str(burner.bin / 'hdiutil')!r})")
    r = burner.burn()
    assert r.returncode == 1
    assert len(burner.calls("caffeinate -i hdiutil burn")) == 1
    # sandbox に止められたのでなく、PATH に無い
    assert "hdiutil: not found" in r.stderr
    assert "Operation not permitted" not in r.stderr
    assert not burner.ejected


def test_empty_test_bin_does_not_fall_back(burner):
    r = burner.run("status", env={"BD_TEST_BIN": ""})
    assert r.returncode != 0
    assert "BD_TEST_BIN" in r.stderr


# ---------- check ----------
@pytest.mark.parametrize("code", [0, 1, 2, 3])
def test_check_passes_the_exit_code_through(burner, code):
    burner.check(code)
    r = burner.run("check", burner.iso)
    assert r.returncode == code
    assert "偽の検査の項目" in r.stdout
    assert burner.calls() == [f"check {burner.iso}"]


@pytest.mark.parametrize("args", [[], ["a.iso", "b.iso"], ["--help"]])
def test_check_usage(burner, args):
    r = burner.run("check", *args)
    assert r.returncode == 1
    assert "bd-video check <ISO>" in r.stdout
    assert not burner.calls()


def test_missing_checker_is_not_a_check_result(burner):
    r = burner.run("check", burner.iso, env={"BD_CHECK_ISO": "/nonexistent.py"})
    assert r.returncode == 1
    assert "検査のプログラムがありません" in r.stderr


# ---------- status ----------
def test_status(burner):
    r = burner.run("status")
    assert r.returncode == 0
    assert r.stdout == DRIVE + status()
    assert burner.calls() == ["drutil list", "drutil status"]


# ---------- 焼かない ----------
@pytest.mark.parametrize("code", [1, 2, 3])
def test_failed_check_never_burns(burner, code):
    burner.check(code)
    r = burner.burn()
    refused(burner, r, "検査", "OK   合った項目")
    # 落ちた項目だけを、最後にもう一度出す
    assert r.stderr.splitlines()[-3:-1] == ["検査に落ちた項目:", "NG   偽の検査の項目"]


def test_iso_rejected_by_make_never_burns(burner):
    """make が落とした ISO は、check だけなら通るもの（チャプターの数が違うなど）でも焼かない。"""
    burner.iso = burner.iso.rename(burner.iso.with_suffix(".failed.iso"))
    refused(burner, burner.burn(), ".failed.iso", "make の検査に落ちた")
    assert not burner.calls()


def test_checker_that_crashes_never_burns(burner):
    burner.check(then="raise RuntimeError('壊れた')")
    refused(burner, burner.burn(), "検査")


def test_there_is_no_way_to_skip_the_check(burner):
    for option in ("--no-check", "--force", "--skip-check", "--no-test"):
        r = burner.burn(option)
        assert r.returncode == 1
        assert not burner.calls()


@pytest.mark.parametrize("listing", ["", DRIVE.splitlines(True)[0], "Sorry, no CD/DVD drives were found.\n"])
def test_no_drive(burner, listing):
    burner.put("list", listing)
    refused(burner, burner.burn(), "ドライブが見つかりません", "USB ハブ")


def test_two_drives(burner):
    burner.put("list", DRIVE + "2  ASUS     BW-16D1X-U        A105  USB       Unsupported\n")
    refused(burner, burner.burn(), "ドライブが 2 台")


@pytest.mark.parametrize(
    "text, words",
    [
        (NO_DISC, ["ディスクが入っていません"]),
        (BUSY, ["ディスクを読み込んでいます"]),
        (WRITTEN, ["書き込み済み"]),
        (status(writability="appendable"), ["書き込み済み"]),
        (status("BD-RE", writability="erasable, overwritable"), ["書き込み済み"]),
        (status("BD-ROM", blocks=0, writability=""), ["BD-ROM", "BD-R を入れて"]),
        (status("DVD-R"), ["DVD-R", "BD-R を入れて"]),
        (status("DVD+R DL"), ["DVD+R DL", "BD-R を入れて"]),
        (status("CD-R"), ["CD-R", "BD-R を入れて"]),
        (status(blocks=514), ["収まりません"]),
        (status(blocks=2 * MAX_BLOCKS), ["1 層"]),
    ],
    ids=["none", "busy", "written", "appendable", "bdre-written", "bdrom", "dvd-r", "dvd+r-dl", "cd-r", "small", "dual"],
)  # fmt: skip
def test_unusable_disc(burner, text, words):
    burner.put("status", text)
    refused(burner, burner.burn(answer="y\n"), *words)


def without(label):
    return re.sub(rf"(?m)^ *{label}:.*\n", "", status())


@pytest.mark.parametrize(
    "text",
    [
        "",
        HEAD,
        "drutil: 知らない表示\n",
        status("BD-R XL"),
        status("Unknown"),
        without("Type"),
        without("Writability"),
        without("Space Free"),
        status(writability="not blank"),
        status(writability="blank?"),
        status() + status(),
    ],
    ids=["empty", "head", "other", "bd-r-xl", "unknown", "no-type", "no-writability", "no-free", "not-blank", "blank?", "twice"],
)  # fmt: skip
def test_status_that_is_not_understood_is_shown(burner, text):
    burner.put("status", text)
    r = burner.burn(answer="y\n")
    refused(burner, r, "読み取れません", text.rstrip("\n"))


def test_smallest_disc_that_fits(burner):
    burner.put("status", status(blocks=515))
    assert burner.burn().returncode == 0


@pytest.mark.parametrize("speed", ["0", "-1", "max", "4x", "", "2.4"])
def test_bad_speed(burner, speed):
    r = burner.burn("--speed", speed)
    assert r.returncode != 0
    assert not burner.calls()


@pytest.mark.parametrize("args", [[], ["nothing.iso"], ["/"]])
def test_burn_usage(burner, args):
    r = burner.run("burn", *args)
    assert r.returncode == 1
    assert "bd-video burn <ISO> [--speed <倍速>]" in r.stdout
    assert not burner.calls()


# ---------- 焼く ----------
def test_default_status_is_the_real_one():
    assert status().replace(DISK, "disk5") == REAL_BLANK_BDR


def test_blank_bdr(burner):
    r = burner.burn()
    assert r.returncode == 0, r.stderr
    assert burner.calls("hdiutil") == [
        f"hdiutil burn -noaddpmap -nosynthesize -forceclose -verifyburn -noeject -speed 4 {burner.iso}"
    ]
    assert burner.calls("caffeinate") == ["caffeinate -i " + burner.calls("hdiutil")[0]]
    log = burner.calls()
    assert log[0] == f"check {burner.iso}"
    assert log[-1] == "drutil eject"
    assert "配る枚数を焼く前に、この 1 枚を家庭用のレコーダーで確かめる" in r.stderr
    assert "BD-RE" not in r.stderr


@pytest.mark.parametrize(
    "speeds, args, expected",
    [
        ("2x, 4x", [], 4),
        ("2x", [], 2),
        ("1x, 2x, 6x", [], 2),
        ("6x, 8x", [], 4),  # 4 倍以下が無ければ 4 を渡し、ドライブの一番遅い速さに任せる
        ("", [], 4),
        ("2x, 4x, 6x", ["--speed", "6"], 6),
        ("4x, 6x", ["--speed", "2"], 2),
    ],
)
def test_speed(burner, speeds, args, expected):
    burner.put("status", status(speeds=speeds))
    r = burner.burn(*args)
    assert r.returncode == 0, r.stderr
    assert f" -speed {expected} " in burner.calls("hdiutil burn")[0]


@pytest.mark.parametrize("answer", ["", "\n", "n\n", "yes\n", "Y\n", "y"])
def test_bdre_is_not_burned_without_y(burner, answer):
    burner.put("status", status("BD-RE"))
    r = burner.burn(answer=answer)
    refused(burner, r, "BD-RE", "配布用ではありません")


def test_bdre_with_y(burner):
    burner.put("status", status("BD-RE"))
    r = burner.burn(answer="y\n")
    assert r.returncode == 0, r.stderr
    assert "配布用ではありません" in r.stderr
    assert len(burner.calls("hdiutil burn")) == 1


# ---------- 焼く直前にもう一度ディスクを見る ----------
@pytest.mark.parametrize(
    "text, words",
    [
        (WRITTEN, ["書き込み済み"]),
        (NO_DISC, ["ディスクが入っていません"]),
        (status("DVD-R"), ["DVD-R"]),
        (status("BD-RE"), ["BD-R から BD-RE に"]),
        (status(blocks=514), ["収まりません"]),
        ("", ["読み取れません"]),
    ],
    ids=["written", "none", "dvd-r", "bd-re", "small", "unknown"],
)
def test_disc_swapped_during_the_second_hash(burner, text, words):
    burner.put("swap", text)
    (burner.bin / "shasum").unlink()
    burner.tool(
        "shasum",
        LOG + '[[ $(grep -c ^shasum "$FAKE/log") != 2 ]] || cat "$FAKE/swap" >"$FAKE/status"\n'
        'exec /usr/bin/shasum "$@"',
    )
    r = burner.burn(answer="y\n")
    assert len(burner.calls("shasum")) == 2
    refused(burner, r, *words)


def test_nothing_but_the_disc_check_runs_right_before_the_burn(burner):
    (burner.bin / "shasum").unlink()
    burner.tool("shasum", LOG + 'exec /usr/bin/shasum "$@"')
    assert burner.burn().returncode == 0
    log = [line.split()[0:2] for line in burner.calls()]
    at = log.index(["caffeinate", "-i"])
    assert log[at + 1] == ["hdiutil", "burn"]
    assert log[at - 3 : at] == [["shasum", "-a"], ["drutil", "list"], ["drutil", "status"]]


# ---------- hdiutil burn の失敗 ----------
@pytest.fixture
def failing(burner):
    burner.put("burn-fails", "")
    return burner


DO_NOT_USE = "このディスクは使わないでください"


def test_failed_burn_with_the_disc_still_blank(failing):
    failing.put("status-after", status())
    r = failing.burn()
    burned_but_failed(
        failing, r, "書き込みに失敗しました。ディスクは空のままのようです", "bd-video status", status().rstrip("\n")
    )
    assert "始められません" not in r.stderr
    assert DO_NOT_USE not in r.stderr
    assert not failing.calls("dd")


def test_failed_burn_with_matching_contents(failing):
    r = failing.burn()
    burned_but_failed(failing, r, "書き込みか照合に失敗", "ISO と一致しています", "成功とはみなしません")


def test_failed_burn_with_different_contents(failing):
    failing.put("disc", b"x" + failing.data[1:])
    r = failing.burn()
    burned_but_failed(failing, r, "書き込みか照合に失敗", "一致しません", DO_NOT_USE)


def test_failed_burn_that_cannot_be_compared(failing):
    failing.put("dd-errors", "Input/output error\n")
    failing.put("dd-always", "")
    r = failing.burn()
    burned_but_failed(failing, r, "書き込みか照合に失敗", "突き合わせは未実施", "Input/output error")


@pytest.mark.parametrize("after", [NO_DISC, BUSY, "", "drutil: 知らない表示"], ids=["none", "busy", "empty", "other"])
def test_failed_burn_with_unreadable_state(failing, after):
    failing.put("status-after", after)
    r = failing.burn()
    burned_but_failed(failing, r, "ディスクの状態を読み取れません", after.rstrip("\n"))
    assert "一致" not in r.stderr.replace("一致を確かめる", "")
    assert failing.calls("sleep") == ["sleep 1"] * 60


def test_failed_burn_with_a_state_not_understood_but_a_device(failing):
    text = without("Writability")
    failing.put("status-after", text)
    r = failing.burn()
    burned_but_failed(failing, r, "ディスクの状態を読み取れません", text.rstrip("\n"), "ISO と一致しています")


def test_failed_burn_waits_until_the_state_is_known(failing):
    failing.put("status-after", BUSY)
    failing.tool("sleep", LOG + f"cat <<'END' >\"$FAKE/status\"\n{status()}\nEND")
    burned_but_failed(failing, failing.burn(), "空のままのようです")
    assert len(failing.calls("sleep")) == 1


# ---------- ISO が途中で変わる ----------
FLIP = "with open(sys.argv[1], 'r+b') as f:\n    f.seek(5000)\n    f.write(b'changed')"


def test_iso_changed_during_the_check(burner):
    burner.check(then=FLIP)
    refused(burner, burner.burn(), "変わりました")


def change_during_burn(burner):
    """焼いている間に ISO が差し替わり、ディスクも差し替わった中身になる。"""
    changed = b"x" + burner.data[1:]
    new = burner.put("new", changed)
    body = FAKES["hdiutil"].replace("burn)", f'burn)\ncat "{new}" >"{burner.iso}"; cat "{new}" >"$FAKE/disc"', 1)
    burner.tool("hdiutil", LOG + body)


def test_iso_changed_during_the_burn(burner):
    change_during_burn(burner)
    burned_but_failed(burner, burner.burn(), "一致しません")


def test_iso_changed_during_the_burn_with_mounted_comparison(burner):
    change_during_burn(burner)
    burner.put("dd-errors", "Permission denied\n")
    burner.put("dd-always", "")
    burned_but_failed(burner, burner.burn(), "変わりました")


# ---------- 焼いたあとの突き合わせ ----------
@pytest.mark.parametrize("where", [0, 1 << 19, -1], ids=["first", "middle", "last"])
def test_one_byte_differs(burner, where):
    data = bytearray(burner.data)
    data[where] ^= 1
    burner.put("disc", bytes(data))
    burned_but_failed(burner, burner.burn(), "一致しません")


def test_disc_is_shorter_than_the_iso(burner):
    burner.put("disc", burner.data[:-BLOCK])
    burned_but_failed(burner, burner.burn())


def test_read_error_in_the_middle(burner):
    burner.put("dd-cut", "")
    burned_but_failed(burner, burner.burn(), "読めません")


def test_waits_for_the_disc_to_come_back(burner):
    burner.put("dd-errors", "No such file or directory\nResource busy\nInput/output error\n")
    r = burner.burn()
    assert r.returncode == 0, r.stderr
    assert burner.calls("sleep") == ["sleep 1"] * 3


@pytest.mark.parametrize("after", [NO_DISC, BUSY, "", status()], ids=["none", "busy", "empty", "still-blank"])
def test_disc_never_comes_back(burner, after):
    burner.put("status-after", after)
    burned_but_failed(burner, burner.burn(), "突き合わせは未実施")
    assert burner.calls("sleep") == ["sleep 1"] * 60


def test_disc_never_becomes_readable(burner):
    burner.put("dd-errors", "Input/output error\n")
    burner.put("dd-always", "")
    burned_but_failed(burner, burner.burn(), "突き合わせは未実施", "Input/output error")
    assert not burner.calls("hdiutil attach")


def manual_command(result):
    """表示された、手で突き合わせるコマンド。"""
    (line,) = [x.strip() for x in result.stderr.splitlines() if x.strip().startswith("sudo ")]
    return line


@pytest.mark.parametrize("extra", [3 * BLOCK, 0, BLOCK - (1 << 20)], ids=["both", "whole-mib", "small"])
def test_manual_comparison_is_shown(burner, extra):
    data = os.urandom((1 << 20) + extra)
    burner.iso.write_bytes(data)
    burner.put("disc", data + os.urandom(5 * BLOCK))
    burner.put("dd-errors", "Input/output error\n")
    burner.put("dd-always", "")
    r = burner.burn()
    digest = hashlib.sha256(data).hexdigest()
    burned_but_failed(burner, r, "突き合わせは未実施", digest, "bd-video status")

    # 表示されたものを、そのまま偽物で動かす
    command = manual_command(r)
    assert "of=" not in command
    burner.put("dd-errors", "")
    burner.tool("sudo", 'exec "$@"')
    burner.tool("sh", 'exec /bin/sh "$@"')
    out = subprocess.run(
        ["/usr/bin/sandbox-exec", "-p", SANDBOX, "/bin/bash", "-c", command],
        env={"PATH": str(burner.bin), "FAKE": str(burner.dir)}, capture_output=True, text=True,
    )  # fmt: skip
    assert out.stdout.split()[0] == digest, out.stderr


def test_manual_comparison_without_a_device_name(burner):
    burner.put("status-after", NO_DISC)
    r = burner.burn()
    burned_but_failed(burner, r, hashlib.sha256(burner.data).hexdigest())
    assert "if=/dev/rdiskN " in manual_command(r)
    assert DISK not in manual_command(r)


def test_manual_comparison_is_not_shown_after_a_match_or_a_mismatch(burner):
    assert "sudo" not in burner.burn().stderr
    burner.put("status", status())
    burner.put("disc", b"x" + burner.data[1:])
    assert "sudo" not in burner.burn().stderr


# ---------- デバイスを直接読めないとき ----------
@pytest.fixture(params=["Permission denied", "Operation not permitted"])
def unreadable(burner, request):
    burner.put("dd-errors", request.param + "\n")
    burner.put("dd-always", "")
    return burner


def test_mounted_comparison(unreadable):
    r = unreadable.burn()
    assert r.returncode == 0, r.stderr
    assert "マウント" in r.stderr
    assert unreadable.calls("hdiutil attach") == [f"hdiutil attach -readonly -nobrowse {unreadable.iso}"]
    assert unreadable.calls("hdiutil detach") == ["hdiutil detach -quiet /dev/disk986"]
    assert unreadable.ejected


def differ(d):
    (d / "disc-mount/BDMV/index.bdmv").write_bytes(b"x")


def missing(d):
    (d / "disc-mount/BDMV/STREAM/00000.m2ts").unlink()


def extra(d):
    (d / "disc-mount/BDMV/extra").write_bytes(b"x")


@pytest.mark.parametrize("damage", [differ, missing, extra])
def test_mounted_comparison_finds(unreadable, damage):
    damage(unreadable.dir)
    burned_but_failed(unreadable, unreadable.burn(), "一致しません")
    assert unreadable.calls("hdiutil detach")


def test_iso_without_files_is_not_a_match(unreadable):
    for side in ("iso-mount", "disc-mount"):
        shutil.rmtree(unreadable.dir / side / "BDMV")
        (unreadable.dir / side / "BDMV").mkdir()
    burned_but_failed(unreadable, unreadable.burn())


def test_iso_mounted_by_the_owner_stays_mounted(unreadable):
    unreadable.put("images", "image-path      : /x.iso\n/dev/disk986\t\t/Volumes/X\n")
    r = unreadable.burn()
    assert r.returncode == 0, r.stderr
    assert not unreadable.calls("hdiutil detach")
    assert "マウントしたまま" in r.stderr


def test_other_images_do_not_matter(unreadable):
    unreadable.put("images", "/dev/disk98\t\t/Volumes/X\n/dev/disk9861\t\t/Volumes/Y\n")
    assert unreadable.burn().returncode == 0
    assert unreadable.calls("hdiutil detach") == ["hdiutil detach -quiet /dev/disk986"]


def test_iso_stays_mounted_when_the_owner_is_unknown(unreadable):
    unreadable.put("info-fails", "")
    r = unreadable.burn()
    assert r.returncode == 0, r.stderr
    assert not unreadable.calls("hdiutil detach")
    assert "マウントしたまま" in r.stderr


def test_disc_is_never_mounted(unreadable):
    shutil.rmtree(unreadable.dir / "disc-mount")
    burned_but_failed(unreadable, unreadable.burn(), "マウントされません", "突き合わせは未実施")


# ---------- 焼いたあとのディスクの表示 ----------
@pytest.mark.parametrize("hdiutil_fails", [False, True])
@pytest.mark.parametrize("result", ["match", "differ", "undone"])
def test_status_after_the_burn_is_shown_once(burner, hdiutil_fails, result):
    """書き込み済みのディスクの表示は実機で未確認なので、どう終わっても、そのまま見せる。"""
    if hdiutil_fails:
        burner.put("burn-fails", "")
    if result == "differ":
        burner.put("disc", b"x" + burner.data[1:])
    if result == "undone":
        burner.put("dd-cut", "")
    r = burner.burn()
    assert (r.returncode == 0) == (result == "match" and not hdiutil_fails)
    assert r.stderr.count(WRITTEN.rstrip("\n")) == 1


def test_status_is_shown_before_the_eject(burner):
    burner.tool("drutil", LOG + FAKES["drutil"].replace("eject)", "eject) echo EJECT >&2;"))
    r = burner.burn()
    assert r.returncode == 0
    assert 0 < r.stderr.index(WRITTEN.rstrip("\n")) < r.stderr.index("EJECT")


def test_eject_failure_is_not_a_burn_failure(burner):
    burner.put("eject-fails", "")
    r = burner.burn()
    assert r.returncode == 0
    assert "取り出せません" in r.stderr
    assert "レコーダーで確かめる" in r.stderr
