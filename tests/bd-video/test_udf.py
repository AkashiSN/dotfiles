import binascii
import hashlib
import io
import os
import random
import shutil
import struct
import subprocess

import pytest
import udf
from conftest import CHECK_ISO

SECTOR = 2048
AVDP = 256
VDS_ITEMS = {1: "PVD", 4: "IUVD", 5: "PD", 6: "LVD", 7: "USD", 8: "TD"}


def ng_lines(result):
    return [line for line in result.stdout.splitlines() if line.startswith("NG   ")]


def assert_ng(result, *words):
    """不合格で、words を全部含む NG の行があること。"""
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Traceback" not in result.stderr
    assert any(all(w in line for w in words) for line in ng_lines(result)), result.stdout


class Image:
    """ISO の複製。検査のプログラムを使わずに、記述子の場所を探して書き換える。"""

    def __init__(self, path):
        self.path = path
        self.data = bytearray(path.read_bytes())
        self.last = len(self.data) // SECTOR - 1
        self.main_vds = self.u32(AVDP * SECTOR + 20)
        self.reserve_vds = self.u32(AVDP * SECTOR + 28)
        self.lvid = self.u32(self.vd(6) + 436) * SECTOR
        self.partition = self.u32(self.vd(5) + 188)
        self.metadata_icb = (self.partition + self.u32(self.vd(6) + 486)) * SECTOR
        self.mirror_icb = (self.partition + self.u32(self.vd(6) + 490)) * SECTOR

    def u32(self, pos):
        return struct.unpack_from("<I", self.data, pos)[0]

    def vd(self, tag, reserve=False):
        """VDS の中の、種類が tag の記述子の位置。"""
        first = self.reserve_vds if reserve else self.main_vds
        for n in range(first, first + 16):
            if struct.unpack_from("<H", self.data, n * SECTOR)[0] == tag:
                return n * SECTOR
        raise AssertionError(tag)

    def metadata(self, mirror=False):
        """メタデータパーティションの先頭の位置。"""
        icb = self.mirror_icb if mirror else self.metadata_icb
        return (self.partition + self.u32(icb + 220)) * SECTOR

    def find(self, path, mirror=False):
        """path の（ファイル識別記述子の位置, ファイルエントリの位置）。"""
        base = self.metadata(mirror)
        icb = base + self.u32(base + 404) * SECTOR
        for name in path.split("/"):
            pos = base + self.u32(icb + 220) * SECTOR
            end = pos + self.u32(icb + 216)
            while pos < end:
                size = self.data[pos + 19]
                if self.data[pos + 39 : pos + 38 + size] == name.encode():
                    break
                pos += (38 + size + 3) // 4 * 4
            assert pos < end, name
            icb = base + self.u32(pos + 24) * SECTOR
        return pos, icb

    def put(self, pos, data):
        self.data[pos : pos + len(data)] = data

    def flip(self, pos):
        self.data[pos] ^= 0xFF

    def seal(self, pos):
        """pos の記述子の CRC とチェックサムを付け直す。"""
        size = struct.unpack_from("<H", self.data, pos + 10)[0]
        struct.pack_into("<H", self.data, pos + 8, binascii.crc_hqx(self.data[pos + 16 : pos + 16 + size], 0))
        self.data[pos + 4] = 0
        self.data[pos + 4] = sum(self.data[pos : pos + 16]) & 0xFF

    def save(self):
        self.path.write_bytes(self.data)
        return self.path


@pytest.fixture
def image(iso_30p, tmp_path):
    path = tmp_path / "image.iso"
    shutil.copyfile(iso_30p, path)
    return Image(path)


# ---------- 正しい ISO ----------
@pytest.mark.parametrize("name, chapters", [("iso_30p", 2), ("iso_24p", 1)])
def test_good(name, chapters, request, check):
    r = check(request.getfixturevalue(name), "--chapters", chapters)
    assert r.returncode == 0, r.stdout + r.stderr
    assert ng_lines(r) == []
    assert r.stdout.startswith("OK   ")


@pytest.mark.skipif(not os.path.exists("/usr/bin/python3"), reason="/usr/bin/python3 が無い")
def test_system_python(iso_30p):
    """macOS に付いている古い python3 でも動く。"""
    r = subprocess.run(["/usr/bin/python3", "-I", str(CHECK_ISO), str(iso_30p)], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


def test_files_match_mount(iso_30p, tmp_path):
    mount = tmp_path / "mnt"
    mount.mkdir()
    subprocess.run(
        ["hdiutil", "attach", "-readonly", "-nobrowse", "-mountpoint", str(mount), str(iso_30p)],
        check=True, capture_output=True,
    )  # fmt: skip
    try:
        found = [(p.relative_to(mount).as_posix(), p) for p in mount.rglob("*")]
        want_dirs = {name for name, p in found if p.is_dir()}
        want = {
            name: (p.stat().st_size, hashlib.sha256(p.read_bytes()).hexdigest()) for name, p in found if p.is_file()
        }
    finally:
        subprocess.run(["hdiutil", "detach", "-force", str(mount)], check=True, capture_output=True)
    with open(iso_30p, "rb") as f:
        volume = udf.Volume(f, iso_30p.stat().st_size)
        got = {name: (x.size, hashlib.sha256(x.read()).hexdigest()) for name, x in volume.files.items()}
        stream = volume.files["BDMV/STREAM/00000.m2ts"]
        whole = stream.read()
        assert stream.read(5000, 3000) == whole[5000:8000]
        assert stream.read(stream.size - 10) == whole[-10:]
        assert stream.read(stream.size - 10, 100) == whole[-10:]
        assert stream.read(stream.size, 1) == b""
    assert got == want
    assert volume.dirs == want_dirs
    assert volume.label == "OPENING"


def test_read_across_extents():
    """離れた範囲に分かれたファイルを、続きとして読む。"""
    f = io.BytesIO(bytes(range(100)))
    x = udf.File(f, 25, [(10, 10), (50, 10), (90, 5)])
    want = [*range(10, 20), *range(50, 60), *range(90, 95)]
    assert list(x.read()) == want
    assert list(x.read(5, 17)) == want[5:22]
    assert list(x.read(20)) == want[20:]


# ---------- 記述子を 1 つ壊す ----------
@pytest.mark.parametrize(
    "where, words",
    [
        (lambda i: 17 * SECTOR + 5, ["ボリューム認識", "NSR03"]),
        (lambda i: AVDP * SECTOR + 40, ["256 セクタ目の AVDP", "CRC"]),
        (lambda i: i.last * SECTOR + 40, ["末尾の AVDP", "CRC"]),
        (lambda i: (i.last - 256) * SECTOR + 40, ["末尾から 256 セクタ手前の AVDP", "CRC"]),
        *[
            (lambda i, t=t: i.vd(t) + 16, ["VDS（主）", name, "CRC"])
            for t, name in VDS_ITEMS.items()
        ],
        *[
            (lambda i, t=t: i.vd(t, reserve=True) + 16, ["VDS（予備）", name, "CRC"])
            for t, name in VDS_ITEMS.items()
        ],
        (lambda i: i.lvid + 40, ["LVID", "CRC"]),
        (lambda i: i.metadata_icb + 40, ["メタデータファイル", "CRC"]),
        (lambda i: i.mirror_icb + 40, ["メタデータのミラー", "CRC"]),
        (lambda i: i.metadata() + 320, ["FSD", "CRC"]),
        (lambda i: i.metadata(mirror=True) + 320, ["ミラー", "同じ内容"]),
        (lambda i: i.find("BDMV/index.bdmv")[1] + 40, ["BDMV/index.bdmv", "ファイルエントリ", "CRC"]),
        (lambda i: i.find("BDMV/index.bdmv")[0] + 39, ["BDMV", "ファイル識別記述子", "CRC"]),
    ],
)  # fmt: skip
def test_broken_udf(image, check, where, words):
    image.flip(where(image))
    r = check(image.save())
    assert_ng(r, *words)
    # 壊れた所のほかも調べ続けている
    assert "OK   1 層 BD-R に収まる" in r.stdout


def test_tag_fields(image, check):
    """CRC の範囲の外にある、タグ自身のチェックサム・番地・版を見る。"""
    good = bytes(image.data)
    pos = image.vd(6)
    for at, seal, word in ((pos + 4, False, "チェックサム"), (pos + 12, True, "番地"), (pos + 2, True, "版")):
        image.data[:] = good
        image.flip(at)
        if seal:
            image.seal(pos)
        assert_ng(check(image.save()), "VDS（主）", "LVD", word)


def test_reserve_differs(image, check):
    """予備の VDS が、記述子としては正しくても主と違う内容。"""
    pos = image.vd(1, reserve=True)
    image.flip(pos + 30)
    image.seal(pos)
    assert_ng(check(image.save()), "VDS", "主と予備")


@pytest.mark.parametrize("item", ["IUVD", "LVD", "メタデータ", "LVID", "FSD"])
def test_revision(image, check, item):
    places = {
        "IUVD": [(image.vd(4, r), 44) for r in (False, True)],
        "LVD": [(image.vd(6, r), 240) for r in (False, True)],
        "メタデータ": [(image.vd(6, r), 474) for r in (False, True)],
        "LVID": [(image.lvid, 136)],
        "FSD": [(image.metadata(m), 440) for m in (False, True)],
    }[item]
    for pos, field in places:
        assert image.data[pos + field : pos + field + 2] == b"\x50\x02"
        image.put(pos + field, b"\x01\x02")
        image.seal(pos)
    assert_ng(check(image.save()), item, "2.50", "0x0201")


# ---------- ファイル ----------
def move(image, path, lbn):
    """path の最初の範囲を、パーティションの lbn 番地へ移したことにする。"""
    for mirror in (False, True):
        icb = image.find(path, mirror)[1]
        image.put(icb + 220, struct.pack("<I", lbn))
        image.seal(icb)


def test_overlap(image, check):
    other = image.u32(image.find("BDMV/STREAM/00000.m2ts")[1] + 220)
    move(image, "BDMV/index.bdmv", other + 3)
    assert_ng(check(image.save()), "重な", "BDMV/index.bdmv", "BDMV/STREAM/00000.m2ts")


def test_overlap_with_metadata(image, check):
    """メタデータの置き場所に重なるファイル。"""
    move(image, "BDMV/index.bdmv", 40)
    assert_ng(check(image.save()), "重な", "BDMV/index.bdmv", "メタデータ")


def test_extent_outside(image, check):
    good = bytes(image.data)
    length = image.u32(image.vd(5) + 192)
    for path, lbn in (("BDMV/index.bdmv", 0x7FFFFFFF), ("BDMV/STREAM/00000.m2ts", length - 1)):
        image.data[:] = good
        move(image, path, lbn)
        assert_ng(check(image.save()), path, "外")


def test_length_mismatch(image, check):
    """ファイルの大きさと、範囲の合計が合わない。"""
    for mirror in (False, True):
        icb = image.find("BDMV/index.bdmv", mirror)[1]
        image.put(icb + 56, struct.pack("<Q", 5000))
        image.seal(icb)
    assert_ng(check(image.save()), "BDMV/index.bdmv", "大きさ")


def test_directory_loop(image, check):
    """子フォルダが親のファイルエントリを指していても、止まらずに不合格にする。"""
    for mirror in (False, True):
        fid = image.find("BDMV/STREAM", mirror)[0]
        image.put(fid + 24, struct.pack("<I", image.u32(image.find("BDMV", mirror)[0] + 24)))
        image.seal(fid)
    assert_ng(check(image.save()), "BDMV/STREAM", "2 か所")


def test_backup_differs(iso_30p, damage, check):
    path = "BDMV/BACKUP/PLAYLIST/00000.mpls"
    with open(iso_30p, "rb") as f:
        old = udf.Volume(f, iso_30p.stat().st_size).files[path].read(60, 1)
    r = check(damage(iso_30p, path, 60, bytes([old[0] ^ 1])))
    assert_ng(r, path, "同じ内容")
    assert len(ng_lines(r)) == 1


@pytest.mark.parametrize(
    "path, new",
    [
        ("CERTIFICATE", b"CERTIFICATX"),
        ("BDMV/CLIPINF/00000.clpi", b"00000.clpx"),
        ("BDMV/BACKUP/CLIPINF/00000.clpi", b"00000.clpx"),
    ],
)
def test_missing(image, check, path, new):
    for mirror in (False, True):
        fid = image.find(path, mirror)[0]
        image.put(fid + 39, new)
        image.seal(fid)
    assert_ng(check(image.save()), path, "がある")


# ---------- CRC は正しいが規格に合わない値 ----------
def rewrite(image, places, field, data):
    """places の各記述子の field に data を書き、CRC を付け直す。"""
    for pos in places:
        image.put(pos + field, data)
        image.seal(pos)


def both(find):
    """主と予備（またはメタデータとミラー）の両方の位置。"""
    return [find(False), find(True)]


@pytest.mark.parametrize("field, size, name", [(498, 4, "割り当て"), (502, 2, "位置揃え")])
@pytest.mark.parametrize("unit", [0, 1, 16, 48])
def test_metadata_unit_size(image, check, field, size, name, unit):
    """単位を小さく書いて、メタデータの位置揃えの検査を素通りさせない。"""
    rewrite(image, both(lambda r: image.vd(6, r)), field, unit.to_bytes(size, "little"))
    assert_ng(check(image.save()), "VDS（主）", "LVD", name, "32 の倍数")


@pytest.mark.parametrize("value", [0, 2, 3, 4])
def test_access_type(image, check, value):
    rewrite(image, both(lambda r: image.vd(5, r)), 184, struct.pack("<I", value))
    assert_ng(check(image.save()), "VDS（主）", "PD", "読み出し専用", f"（{value}）")


@pytest.mark.parametrize("field", [56, 64, 72, 80, 88])
def test_partition_space_table(image, check, field):
    rewrite(image, both(lambda r: image.vd(5, r)), field, struct.pack("<II", SECTOR, 1))
    assert_ng(check(image.save()), "VDS（主）", "PD", "空き領域")


def test_partition_start_alignment(image, check):
    rewrite(image, both(lambda r: image.vd(5, r)), 188, struct.pack("<I", image.partition + 1))
    assert_ng(check(image.save()), "VDS（主）", "PD", "32 の倍数")


def to_long_ad(image, icb, part):
    """short_ad 1 つの範囲の一覧を、同じ場所を指す long_ad に書き換える。"""
    image.data[icb + 34] |= 1
    image.put(icb + 212, struct.pack("<I", 16))
    image.put(icb + 224, struct.pack("<HHI", part, 0, 0))
    image.put(icb + 10, struct.pack("<H", 232 - 16))
    image.seal(icb)


@pytest.mark.parametrize("name", ["メタデータファイル", "メタデータのミラー", "BDMV"])
def test_long_ad_for_metadata(image, check, name):
    if name == "BDMV":
        for _fid, icb in both(lambda m: image.find("BDMV", m)):
            to_long_ad(image, icb, 1)
    else:
        to_long_ad(image, image.mirror_icb if "ミラー" in name else image.metadata_icb, 0)
    assert_ng(check(image.save()), name, "範囲の書き方", "種類に合わない")


def test_file_with_stream(image, check):
    icbs = [icb for _fid, icb in both(lambda m: image.find("BDMV/index.bdmv", m))]
    rewrite(image, icbs, 152, struct.pack("<IIH", SECTOR, 3, 1))
    assert_ng(check(image.save()), "BDMV/index.bdmv", "ストリーム")


@pytest.mark.parametrize("name", ["ルート", "BDMV/index.bdmv"])
def test_link_count_zero(image, check, name):
    if name == "ルート":
        bases = both(image.metadata)
        icbs = [base + image.u32(base + 404) * SECTOR for base in bases]
    else:
        icbs = [icb for _fid, icb in both(lambda m: image.find(name, m))]
    rewrite(image, icbs, 48, b"\0\0")
    assert_ng(check(image.save()), name, "リンク数")


def test_metadata_link_count(image, check):
    rewrite(image, [image.metadata_icb], 48, b"\1\0")
    assert_ng(check(image.save()), "メタデータファイル", "リンク数")


def test_file_version(image, check):
    fids = [fid for fid, _icb in both(lambda m: image.find("BDMV/index.bdmv", m))]
    rewrite(image, fids, 16, b"\2\0")
    assert_ng(check(image.save()), "BDMV", "ファイルの版")


def test_overlap_with_anchor(image, check):
    """パーティションが、末尾から 256 セクタ手前の AVDP だけに重なる。"""
    length = image.u32(image.vd(5) + 192)
    new = struct.pack("<I", image.last - 256 + 1 - image.partition)
    assert image.last - 256 + 1 == image.reserve_vds
    assert struct.unpack("<I", new)[0] > length
    rewrite(image, both(lambda r: image.vd(5, r)), 192, new)
    rewrite(image, [image.lvid], 88, new)
    r = check(image.save())
    assert_ng(r, "重な", "パーティション", "末尾から 256 セクタ手前の AVDP")
    assert len(ng_lines(r)) == 1


def test_open_integrity(image, check):
    rewrite(image, [image.lvid], 28, struct.pack("<I", 0))
    assert_ng(check(image.save()), "LVID", "close")


@pytest.mark.parametrize("field", [128, 132])
def test_wrong_counts(image, check, field):
    rewrite(image, [image.lvid], field, struct.pack("<I", image.u32(image.lvid + field) + 1))
    r = check(image.save())
    assert_ng(r, "LVID", "ファイルとフォルダの数")
    assert len(ng_lines(r)) == 1


@pytest.mark.parametrize("name", ["メタデータファイル", "メタデータのミラー"])
def test_metadata_misaligned(image, check, name):
    icb = image.mirror_icb if "ミラー" in name else image.metadata_icb
    rewrite(image, [icb], 220, struct.pack("<I", image.u32(icb + 220) + 1))
    assert_ng(check(image.save()), name, "揃っていない")


def test_entry_tag_location(image, check):
    for _fid, icb in both(lambda m: image.find("BDMV/index.bdmv", m)):
        image.data[icb + 12] ^= 1
        image.seal(icb)
    assert_ng(check(image.save()), "BDMV/index.bdmv", "ファイルエントリ", "番地")


# ---------- ISO でないもの・大きさ ----------
@pytest.mark.parametrize("kind", ["empty", "random", "half", "odd"])
def test_not_iso(iso_30p, tmp_path, check, kind):
    path = tmp_path / "bad.iso"
    if kind == "empty":
        path.write_bytes(b"")
    elif kind == "random":
        path.write_bytes(random.Random(0).randbytes(1 << 20))
    else:
        data = iso_30p.read_bytes()
        path.write_bytes(data[: len(data) // 2] if kind == "half" else data[:-1])
    r = check(path)
    assert_ng(r, "AVDP")
    assert r.stderr == ""


def test_capacity():
    assert udf.fits(25_025_314_816)
    assert not udf.fits(25_025_314_817)


def test_usage(iso_30p, tmp_path, check):
    for args in ((iso_30p, "--chapters", "0"), (iso_30p, "--chapters", "x"), (iso_30p, "extra"),
                 (tmp_path / "none.iso",), (tmp_path,)):  # fmt: skip
        r = check(*args)
        assert r.returncode == 2, args
        assert "Traceback" not in r.stderr
