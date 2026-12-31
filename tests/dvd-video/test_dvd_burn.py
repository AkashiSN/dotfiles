"""dvd-video の burn と、make のファイルの扱い。

本物の hdiutil burn や取り出しに届かないよう、bd-video のテストと同じく二重に止める。
  - DVD_TEST_BIN を渡すと、スクリプトの PATH はそのフォルダだけになる。偽物が無ければ「見つかりません」で止まる
  - 本物の drutil / hdiutil / diskutil の実行を sandbox-exec で禁じる
"""

import os
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(platform.system() != "Darwin", reason="hdiutil / drutil は macOS だけにある")

TOOL = Path(__file__).resolve().parents[2] / "dot_local/bin/executable_dvd-video"
REAL = ("/usr/bin/drutil", "/usr/bin/hdiutil", "/usr/sbin/diskutil")
SANDBOX = "(version 1)(allow default)(deny process-exec " + " ".join(f'(literal "{p}")' for p in REAL) + ")"
PLAIN = (
    "awk basename cat chflags chmod cmp cut df dirname find grep ls mkdir mktemp mv readlink rm sed sort tail tr wc"
).split()
HEAD = """\
 Vendor   Product           Rev 
 PIONEER  BD-RW   BDR-UD02  1.00

"""  # noqa: W291
# 空の DVD-R を入れた実機（PIONEER BDR-UD02）の drutil status の表示そのまま
REAL_BLANK_DVDR = (
    HEAD
    + """\
           Type: DVD-R                Name: /dev/disk5
   Write Speeds: 2x, 3x, 4x, 6x, 8x
   Overwritable:  510:38:38         blocks:  2297888 /   4.71GB /   4.38GiB
     Space Free:  510:38:38         blocks:  2297888 /   4.71GB /   4.38GiB
     Space Used:   00:00:00         blocks:        0 /   0.00MB /   0.00MiB
    Writability: appendable, blank, overwritable
      Book Type: DVD-R (v5)
       Media ID: CMC MAG. AM3

"""
)
NO_DISC = HEAD + "           Type: No Media Inserted\n\n"
BUSY = HEAD + "           Type: Media Is Busy\n\n"


def status(kind="DVD-R", *, blocks=2297888, writability="appendable, blank, overwritable"):
    """実機の表示の値だけを差し替えたもの。デバイス名は、本物のディスクを指さないよう実在しない番号にする。"""
    text = REAL_BLANK_DVDR
    for old, new in (
        ("Type: DVD-R     ", f"Type: {kind:<10}"),
        ("/dev/disk5", "/dev/disk987"),
        ("  2297888", f"{blocks:9d}"),
        ("appendable, blank, overwritable", writability),
    ):
        assert old in text
        text = text.replace(old, new)
    return text


def without(label):
    return re.sub(rf"(?m)^ *{label}:.*\n", "", status())


LOG = 'printf "%s\\n" "${0##*/} $*" >>"$FAKE/log"\n'
FAKES = {
    "drutil": """
        case "$1" in
        list) cat "$FAKE/list"; [[ ! -e "$FAKE/list-fails" ]] ;;
        status)
            cat "$FAKE/status"
            # 1 回目の表示を出したあとで、ディスクが入れ替わる
            [[ ! -e "$FAKE/swap" || $(grep -c "^drutil status" "$FAKE/log") != 1 ]] || cat "$FAKE/swap" >"$FAKE/status"
            [[ ! -e "$FAKE/status-fails" ]] ;;
        eject) [[ ! -e "$FAKE/eject-fails" ]] ;;
        *) exit 99 ;;
        esac""",
    "hdiutil": """
        case "$1" in
        burn)
            cat "${!#}" >"$FAKE/burned"
            # テスト書き込みのあとで、ディスクが出てくる
            [[ "$*" != *-testburn* || ! -e "$FAKE/after-test" ]] || cat "$FAKE/after-test" >"$FAKE/status"
            [[ ! -e "$FAKE/burn-fails" ]] ;;
        attach) printf '/dev/disk986          \\t                               \\t%s\\n' "$FAKE/iso-mount" ;;
        detach) ;;
        *) exit 99 ;;
        esac""",
    "diskutil": """
        [[ "$*" == "info /dev/disk987" ]] || exit 99
        echo "   Mount Point:               $FAKE/disc-mount" """,
    "sleep": "",
    # make の道具。中身は作らず、呼ばれたことだけを残す
    "ffprobe": """
        case "$*" in
        *width*) echo 1920,1080,30000/1001 ;;
        *duration*) echo 10 ;;
        *) echo 1 ;;
        esac""",
    "ffmpeg": '[[ "${!#}" == /dev/null ]] || echo mpg >"${!#}"',
    "dvdauthor": 'mkdir -p DVD/VIDEO_TS; echo dvdauthor の表示; [[ ! -e "$FAKE/dvdauthor-fails" ]]',
    "mkisofs": """
        while [[ "$1" != -o ]]; do shift; done
        echo 新しい ISO >"$2"
        [[ ! -e "$FAKE/mkisofs-fails" ]]""",
}


class Dvd:
    def __init__(self, tmp):
        self.dir, self.bin, self.out = tmp / "fake", tmp / "bin", tmp / "結婚 式"
        for folder in (self.dir, self.bin, self.out):
            folder.mkdir()
        self.iso = self.out / "a.iso"
        self.data = os.urandom(5000)
        self.src = tmp / "movie.mov"
        self.src.write_text("元の動画")
        self.put("list", "   Vendor   Product\n1  FAKE\n")
        self.put("status", status())
        self.put("log", "")
        for side in ("iso-mount", "disc-mount"):
            folder = self.dir / side / "VIDEO_TS"
            folder.mkdir(parents=True)
            for name in ("VIDEO_TS.IFO", "VTS_01_1.VOB"):
                (folder / name).write_text(name)
        self.check()
        for name in PLAIN:
            (self.bin / name).symlink_to(shutil.which(name, path="/usr/bin:/bin:/usr/sbin:/sbin"))
        self.tool("python3", f'exec "{sys.executable}" "$@"')
        for name, body in FAKES.items():
            self.tool(name, LOG + body)

    def put(self, name, text=""):
        (self.dir / name).write_text(text)

    def tool(self, name, body):
        path = self.bin / name
        path.write_text("#!/bin/bash\n" + body + "\n")
        path.chmod(0o755)

    def check(self, code=0, then=""):
        self.put(
            "check.py",
            "import os, sys\n"
            "with open(os.environ['FAKE'] + '/log', 'a') as f:\n"
            "    print('check', *sys.argv[1:], file=f)\n"
            f"{then}\nsys.exit({code})\n",
        )

    def run(self, *args, env=None):
        return subprocess.run(
            ["/usr/bin/sandbox-exec", "-p", SANDBOX, "/bin/bash", str(TOOL), *map(str, args)],
            env={**os.environ, "DVD_TEST_BIN": str(self.bin), "DVD_CHECK_ISO": str(self.dir / "check.py"),
                 "FAKE": str(self.dir), **(env or {})},
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60,
        )  # fmt: skip

    def burn(self, *args):
        self.iso.write_bytes(self.data)
        return self.run("burn", self.iso, *args)

    def make(self, *args, out="a.iso"):
        return self.run("make", self.src, "-o", self.out / out, *args)

    def calls(self, prefix=""):
        """記録。毎回変わる複製の場所は SNAP と書く。"""
        text = re.sub(rf"{re.escape(str(self.out))}/\.dvd-video\.\w{{6}}/disc\.iso", "SNAP", (self.dir / "log").read_text())
        return [line for line in text.splitlines() if line.startswith(prefix)]

    def left(self):
        return sorted(p.name for p in self.out.iterdir())


@pytest.fixture
def dvd(tmp_path):
    return Dvd(tmp_path)


BURN = "hdiutil burn -speed 4 -forceclose -verifyburn -noeject SNAP"


def refused(dvd, r, *words):
    assert r.returncode == 1, r.stderr
    assert all(word in r.stderr for word in words), r.stderr
    assert not dvd.calls("hdiutil")
    assert not dvd.calls("drutil eject")
    assert dvd.left() in (["a.iso"], ["a.failed.iso"])


def failed(dvd, r, *words):
    """焼いたが、確かめられずに終わった。"""
    assert r.returncode == 1, r.stderr
    assert all(word in r.stderr for word in words), r.stderr
    assert BURN in dvd.calls()
    assert not dvd.calls("drutil eject")
    assert "完了" not in r.stderr
    assert dvd.left() == ["a.iso"]


# ---------- 本物に届かないこと ----------
@pytest.mark.parametrize("path", REAL)
def test_sandbox_blocks_the_real_tools(path):
    p = subprocess.run(["/usr/bin/sandbox-exec", "-p", SANDBOX, path, "help"], capture_output=True, text=True)
    assert p.returncode != 0 and "not permitted" in p.stderr


@pytest.mark.parametrize("name", ["drutil", "hdiutil", "diskutil", "python3", "cmp", "chflags"])
def test_missing_fake_stops_the_burn(dvd, name):
    (dvd.bin / name).unlink()
    refused(dvd, dvd.burn(), f"{name} が見つかりません")


def test_empty_test_bin_does_not_fall_back(dvd):
    r = dvd.run("status", env={"DVD_TEST_BIN": ""})
    assert r.returncode != 0
    assert "DVD_TEST_BIN" in r.stderr


# ---------- burn ----------
@pytest.mark.parametrize("args", [(), ("--no-test",)])
def test_no_test_burn_by_default(dvd, args):
    r = dvd.burn(*args)
    assert r.returncode == 0, r.stderr
    assert dvd.calls("hdiutil") == [
        BURN, "hdiutil attach -readonly -nobrowse SNAP", "hdiutil detach -quiet /dev/disk986"
    ]  # fmt: skip
    assert dvd.calls("check") == ["check SNAP"]
    assert dvd.calls()[-1] == "drutil eject"
    assert "完了" in r.stderr
    assert dvd.left() == ["a.iso"]


def test_test_burn_on_request(dvd):
    assert dvd.burn("--test").returncode == 0
    assert dvd.calls("hdiutil burn") == ["hdiutil burn -testburn -noeject -speed 4 SNAP", BURN]


def test_failed_test_burn_stops(dvd):
    dvd.put("burn-fails")
    r = dvd.burn("--test")
    assert r.returncode == 1
    assert "テスト書き込みに失敗" in r.stderr
    assert dvd.calls("hdiutil burn") == ["hdiutil burn -testburn -noeject -speed 4 SNAP"]


def test_failed_check(dvd):
    dvd.check(1)
    refused(dvd, dvd.burn(), "焼きません")


FAILED_NAMES = ["a.failed.iso", "a.FAILED.iso", "a.2.FaIlEd.iso", "a.failed.ISO"]


@pytest.mark.parametrize("name", FAILED_NAMES)
@pytest.mark.parametrize("how", ["direct", "link", "other-case"])
def test_iso_rejected_by_make(dvd, name, how):
    real = dvd.out / name
    real.write_bytes(dvd.data)
    dvd.iso = real
    if how == "link":
        dvd.iso = dvd.out / "good.iso"
        dvd.iso.symlink_to(real)
    elif how == "other-case":
        dvd.iso = dvd.out / name.swapcase()
        if not dvd.iso.exists():
            pytest.skip("大文字と小文字を区別するボリューム")
    r = dvd.burn()
    assert r.returncode == 1
    assert "make の検査に落ちた" in r.stderr
    assert not dvd.calls("check") and not dvd.calls("hdiutil")


def test_missing_checker(dvd):
    (dvd.dir / "check.py").unlink()
    refused(dvd, dvd.burn(), "検査のプログラムがありません")


def test_blank_status_with_a_failure_is_not_blank(dvd):
    dvd.put("status-fails")
    refused(dvd, dvd.burn(), "読み取れません", status().rstrip("\n"))


def test_failed_list_is_no_drive(dvd):
    dvd.put("list-fails")
    refused(dvd, dvd.burn(), "ドライブが見つかりません")


TWO_DRIVES = "   Vendor   Product\n1  FAKE\n2  FAKE\n"


def test_two_drives(dvd):
    dvd.put("list", TWO_DRIVES)
    refused(dvd, dvd.burn("--test"), "ドライブが 2 台")


def test_second_drive_appears_before_the_burn(dvd):
    """1 回目の確認のあとで 2 台目がつながる。"""
    dvd.put("more", TWO_DRIVES)
    dvd.tool("drutil", LOG + FAKES["drutil"] + '\nrc=$?; [[ "$1" != status ]] || cat "$FAKE/more" >"$FAKE/list"; exit $rc')
    refused(dvd, dvd.burn(), "ドライブが 2 台")


def test_second_drive_appears_during_the_test_burn(dvd):
    dvd.put("more", TWO_DRIVES)
    dvd.tool("hdiutil", LOG + 'cat "$FAKE/more" >"$FAKE/list"\n' + FAKES["hdiutil"])
    r = dvd.burn("--test")
    assert r.returncode == 1
    assert "ドライブが 2 台" in r.stderr
    assert dvd.calls("hdiutil burn") == ["hdiutil burn -testburn -noeject -speed 4 SNAP"]


def test_drives_and_disc_are_checked_right_before_each_burn(dvd):
    assert dvd.burn("--test").returncode == 0
    log = [" ".join(line.split()[:2]) for line in dvd.calls()]
    for at in [n for n, line in enumerate(log) if line == "hdiutil burn"]:
        assert log[at - 2 : at] == ["drutil list", "drutil status"]


def test_real_blank_status_is_blank(dvd):
    dvd.put("status", REAL_BLANK_DVDR)
    r = dvd.burn("--test")
    assert len(dvd.calls("hdiutil burn")) == 2, r.stderr


def test_default_status_is_the_real_one():
    assert status().replace("disk987", "disk5") == REAL_BLANK_DVDR


USED = "     Space Used:   00:00:00         blocks:        0 /   0.00MB /   0.00MiB\n"
FREE = next(line for line in status().splitlines(True) if "Space Free" in line)
WRITABLE = "    Writability: appendable, blank, overwritable\n"
# 空のように見えても、行の重複・欠け・食い違いがある表示
CONTRADICTIONS = {
    "used-1": status().replace(USED, USED.replace("       0 /", "       1 /")),
    "used-time": status().replace(USED, USED.replace("00:00:00", "00:00:01")),
    "used-missing": status().replace(USED, ""),
    "used-twice": status().replace(USED, USED * 2),
    "used-other": status().replace(USED, USED + USED.replace("       0 /", "     500 /")),
    "used-strange": status().replace(USED, "     Space Used: ?\n"),
    "free-twice": status().replace(FREE, FREE * 2),
    "free-strange": status().replace(FREE, FREE + "     Space Free: ?\n"),
    "writability-twice": status().replace(WRITABLE, WRITABLE * 2),
    "writability-before": status().replace(WRITABLE, "    Writability: appendable\n" + WRITABLE),
    "writability-empty-after": status().replace(WRITABLE, WRITABLE + "    Writability: \n"),
}

UNUSABLE = {
    "none": (NO_DISC, ["ディスクが入っていません"]),
    "busy": (BUSY, ["ディスクを読み込んでいます"]),
    "written": (status(blocks=0, writability=""), ["DVD-R は書き込み済み"]),
    "appendable": (status(writability="appendable"), ["DVD-R は書き込み済み"]),
    "small": (status(blocks=2), ["収まりません", "5000", "4096"]),
    **{
        kind: (status(kind), [f"入っているディスクは {kind} です", "空の DVD-R を入れて"])
        for kind in ("BD-R", "BD-RE", "BD-ROM", "CD-R", "CD-RW", "DVD+R", "DVD+R DL", "DVD-R DL", "DVD-RW", "DVD+RW", "DVD-RAM")
    },
    **{
        name: (text, ["読み取れません", text.rstrip("\n")])
        for name, text in {
            "unknown-type": status("Unknown"),
            "empty": "",
            "no-type": without("Type"),
            "no-writability": without("Writability"),
            "no-free": without("Space Free"),
            "not-blank": status(writability="not blank"),
            "two-discs": status() + status(),
            **CONTRADICTIONS,
        }.items()
    },
}  # fmt: skip


@pytest.mark.parametrize("name", UNUSABLE)
def test_unusable_disc(dvd, name):
    text, words = UNUSABLE[name]
    dvd.put("status", text)
    refused(dvd, dvd.burn("--test"), *words)


@pytest.mark.parametrize("name", ["none", "written", "small", "BD-R", "unknown-type"])
def test_disc_swapped_right_before_the_burn(dvd, name):
    text, words = UNUSABLE[name]
    dvd.put("swap", text)
    refused(dvd, dvd.burn(), *words)
    assert len(dvd.calls("drutil status")) == 2


def test_smallest_disc_that_fits(dvd):
    dvd.put("status", status(blocks=3))
    assert dvd.burn().returncode == 0


def insert_after(dvd, seconds, text):
    """待ち始めて seconds 回目に、ディスクが入る。その前は、読み込み中の表示を挟む。"""
    dvd.put("insert", text)
    dvd.put("busy", BUSY)
    dvd.tool(
        "sleep",
        LOG + f'''n=$(grep -c ^sleep "$FAKE/log")
        [[ $n != {seconds - 1} ]] || cat "$FAKE/busy" >"$FAKE/status"
        [[ $n != {seconds} ]] || cat "$FAKE/insert" >"$FAKE/status"
        [[ $n -lt 500 ]] || kill $PPID''',
    )


def test_waits_for_the_disc_after_a_test_burn(dvd):
    """テスト書き込みで出てきたディスクを入れ直すまで、上限を設けずに待つ。"""
    dvd.put("after-test", NO_DISC)
    insert_after(dvd, 100, status())
    r = dvd.burn("--test")
    assert r.returncode == 0, r.stderr
    assert dvd.calls("sleep") == ["sleep 1"] * 100
    assert dvd.calls("hdiutil burn")[1:] == [BURN]


@pytest.mark.parametrize("name", ["BD-R", "written", "small", "unknown-type"])
def test_another_disc_after_a_test_burn(dvd, name):
    text, words = UNUSABLE[name]
    dvd.put("after-test", NO_DISC)
    insert_after(dvd, 3, text)
    r = dvd.burn("--test")
    assert r.returncode == 1
    assert all(word in r.stderr for word in words), r.stderr
    assert dvd.calls("hdiutil burn") == ["hdiutil burn -testburn -noeject -speed 4 SNAP"]
    assert not dvd.calls("drutil eject")


def test_original_changed_after_the_check(dvd):
    dvd.check(then=f"open({str(dvd.iso)!r}, 'wb').write(b'changed')")
    assert dvd.burn().returncode == 0
    assert dvd.iso.read_bytes() == b"changed"
    assert (dvd.dir / "burned").read_bytes() == dvd.data


def test_failed_burn(dvd):
    dvd.put("burn-fails")
    failed(dvd, dvd.burn(), "書き込みか照合に失敗")


@pytest.mark.parametrize("damage", ["differ", "missing", "extra", "unreadable-both"])
def test_disc_differs(dvd, damage):
    disc = dvd.dir / "disc-mount/VIDEO_TS"
    if damage == "differ":
        (disc / "VTS_01_1.VOB").write_text("x")
    elif damage == "missing":
        (disc / "VTS_01_1.VOB").unlink()
    elif damage == "extra":
        (disc / "extra").write_text("x")
    else:  # どちらも読めないと、空のハッシュどうしが同じに見える
        for side in ("disc-mount", "iso-mount"):
            (dvd.dir / side / "VIDEO_TS/VTS_01_1.VOB").chmod(0)
    failed(dvd, dvd.burn(), "一致しません")
    assert dvd.calls("hdiutil detach")


def test_iso_without_files_is_not_a_match(dvd):
    for side in ("disc-mount", "iso-mount"):
        for f in (dvd.dir / side / "VIDEO_TS").iterdir():
            f.unlink()
    failed(dvd, dvd.burn(), "突き合わせは未実施")


def test_partial_listing_is_not_a_match(dvd):
    more = dvd.dir / "iso-mount/VIDEO_TS/more"
    more.mkdir()
    more.chmod(0)
    try:
        failed(dvd, dvd.burn(), "一覧を取れません")
    finally:
        more.chmod(0o755)


@pytest.mark.parametrize("extra", [False, True])
@pytest.mark.parametrize(
    "broken, word", [("exit 1", "数えられません"), ("exit 0", "件数が合いません")], ids=["fails", "prints-nothing"]
)
def test_count_failure_is_not_a_match(dvd, extra, broken, word):
    if extra:
        (dvd.dir / "disc-mount/VIDEO_TS/extra").write_text("x")
    (dvd.bin / "tr").unlink()
    dvd.tool("tr", f'[[ "$1" != -dc ]] || {{ {broken}; }}\nexec /usr/bin/tr "$@"')
    failed(dvd, dvd.burn(), word, "突き合わせは未実施")


def test_wrong_count_is_not_a_match(dvd):
    (dvd.bin / "wc").unlink()
    dvd.tool("wc", 'n=$(/usr/bin/wc "$@"); [[ $n -gt 9 ]] || n=$((n + 1)); echo "$n"')
    failed(dvd, dvd.burn(), "件数が合いません", "突き合わせは未実施")


def test_eject_failure_is_not_a_burn_failure(dvd):
    dvd.put("eject-fails")
    r = dvd.burn()
    assert r.returncode == 0
    assert "取り出せません" in r.stderr and "完了" in r.stderr


# ---------- make のファイルの扱い ----------
def test_make_leaves_only_the_iso(dvd):
    dvd.iso.write_text("前の ISO")
    r = dvd.make()
    assert r.returncode == 0, r.stderr
    assert dvd.iso.read_text() == "新しい ISO\n"
    assert dvd.left() == ["a.iso"]


@pytest.mark.parametrize("linked", [False, True])
def test_make_does_not_touch_someone_elses_work_folder(dvd, linked):
    real = dvd.dir / "real" if linked else dvd.out / "a.work"
    real.mkdir()
    (real / "movie.mpg").write_text("大事")
    if linked:
        (dvd.out / "a.work").symlink_to(real)
    assert dvd.make().returncode == 0
    assert (real / "movie.mpg").read_text() == "大事"
    r = dvd.make("--keep")
    assert r.returncode == 1
    assert "前からあります" in r.stderr
    assert (real / "movie.mpg").read_text() == "大事"
    assert dvd.left() == ["a.iso", "a.work"]


def test_make_keep(dvd):
    r = dvd.make("--keep")
    assert r.returncode == 0, r.stderr
    assert dvd.left() == ["a.iso", "a.work"]
    assert sorted(p.name for p in (dvd.out / "a.work").iterdir()) == ["DVD", "dvd.xml", "dvdauthor.log", "movie.mpg"]


@pytest.mark.parametrize("tool", ["dvdauthor", "mkisofs"])
def test_make_failure_keeps_the_previous_iso(dvd, tool):
    dvd.put(f"{tool}-fails")
    dvd.iso.write_text("前の ISO")
    r = dvd.make()
    assert r.returncode == 1
    assert tool in r.stderr
    assert (tool != "dvdauthor") or "dvdauthor の表示" in r.stderr
    assert dvd.iso.read_text() == "前の ISO"
    assert dvd.left() == ["a.iso"]


def test_make_check_failure(dvd):
    dvd.check(1)
    dvd.iso.write_text("前の ISO")
    (dvd.out / "a.failed.iso").mkdir()
    r = dvd.make()
    assert r.returncode == 1
    assert str(dvd.out / "a.2.failed.iso") in r.stderr
    assert dvd.iso.read_text() == "前の ISO"
    assert dvd.left() == ["a.2.failed.iso", "a.failed.iso", "a.iso"]
    assert not list((dvd.out / "a.failed.iso").iterdir())
    dvd.check()
    r = dvd.make()
    assert r.returncode == 0
    assert "a.2.failed.iso が残っています" in r.stderr
    assert dvd.left() == ["a.2.failed.iso", "a.failed.iso", "a.iso"]


@pytest.mark.parametrize("name", ["a.failed.iso", "a.FAILED.iso", "a.2.FaIlEd.iso", "a.mov"])
def test_make_bad_output_name(dvd, name):
    r = dvd.make(out=name)
    assert r.returncode == 1
    assert "名前" in r.stderr
    assert dvd.left() == []


def test_make_does_not_overwrite_an_old_failed_iso_in_another_case(dvd):
    (dvd.out / "foot.failed.iso").write_text("mine")
    r = dvd.make(out="foot.FAILED.iso")
    assert r.returncode == 1
    assert (dvd.out / "foot.failed.iso").read_text() == "mine"


def test_make_lists_old_failed_isos_in_any_case(dvd):
    names = ["A.FAILED.ISO", "a.2.FaIlEd.iso"]
    for name in names:
        (dvd.out / name).write_text("前の失敗作")
    r = dvd.make()
    assert r.returncode == 0, r.stderr
    assert all(f"{dvd.out / name} が残っています" in r.stderr for name in names)


def test_make_output_is_the_source(dvd):
    dvd.src = dvd.src.rename(dvd.out / "a.iso")
    r = dvd.make()
    assert r.returncode == 1
    assert "同じファイル" in r.stderr
    assert dvd.src.read_text() == "元の動画"


@pytest.mark.parametrize("kind", ["folder", "link"])
def test_make_output_is_not_a_plain_file(dvd, kind):
    if kind == "folder":
        dvd.iso.mkdir()
    else:
        dvd.iso.symlink_to(dvd.src)
    r = dvd.make()
    assert r.returncode == 1
    assert not dvd.calls("ffmpeg")
    assert dvd.src.read_text() == "元の動画"


def test_make_source_that_cannot_be_read(dvd):
    dvd.tool("ffprobe", "exit 1")
    r = dvd.make()
    assert r.returncode == 1
    assert "動画として読めません" in r.stderr
