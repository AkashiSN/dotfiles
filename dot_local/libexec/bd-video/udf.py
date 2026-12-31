"""ISO の UDF 2.50 を、先頭から番地だけをたどって読む・確かめる。

判定の拠り所は ECMA-167 第 3 版と OSTA UDF 2.50（正誤表を含む ECMA TR/112-3）。コメントの節番号もこの 2 つのもの。
作った側（tsMuxeR）の書き方には合わせない。
この検査が読み方を知らない構造は、規格が許していても FormatError にする（不合格の側に倒す）。

番地には 3 種類ある。
  セクタ          ISO の先頭から数える（ボリューム認識・AVDP・VDS・LVID）
  パーティション  物理パーティションの先頭から数える（ファイルの中身、メタデータファイル）
  メタデータ      メタデータファイルの先頭から数える（FSD・ファイルエントリ・フォルダの一覧）
"""

import binascii
import collections
import struct

BLOCK = 2048
# 1 層 BD-R の容量
MAX_BYTES = 25_025_314_816
REVISION = 0x0250
# BD の誤り訂正の単位（64KB）をブロック数で表したもの（UDF 2.50 正誤表 7.11）
ECC_BLOCKS = 32
# フォルダ 1 つの一覧の大きさの上限。壊れた値で大量に読み込まないための歯止め
MAX_DIR_BYTES = 1 << 20
COMPARE_CHUNK = 1 << 20

TAG_PVD, TAG_AVDP, TAG_IUVD, TAG_PD, TAG_LVD, TAG_USD, TAG_TD, TAG_LVID = 1, 2, 4, 5, 6, 7, 8, 9
TAG_FSD, TAG_FID, TAG_EFE = 256, 257, 266
VDS_NAMES = {TAG_PVD: "PVD", TAG_IUVD: "IUVD", TAG_PD: "PD", TAG_LVD: "LVD", TAG_USD: "USD"}

TYPE_DIR, TYPE_FILE, TYPE_STREAM_DIR, TYPE_REALTIME, TYPE_METADATA, TYPE_MIRROR = 4, 5, 13, 249, 250, 251
FID_DIR, FID_DELETED, FID_PARENT = 0x02, 0x04, 0x08

REQUIRED_FILES = (
    "BDMV/index.bdmv",
    "BDMV/MovieObject.bdmv",
    "BDMV/PLAYLIST/00000.mpls",
    "BDMV/CLIPINF/00000.clpi",
    "BDMV/STREAM/00000.m2ts",
)
REQUIRED_DIRS = ("CERTIFICATE",)
# BACKUP に写しを置くもの（BDMV からの相対）
BACKED_UP = ("index.bdmv", "MovieObject.bdmv", "PLAYLIST/", "CLIPINF/", "BDJO/")


class FormatError(Exception):
    """解釈できない構造。"""


ERRORS = (FormatError, struct.error, IndexError, OSError)


def need(ok, message):
    if not ok:
        raise FormatError(message)


def unpack(fmt, data, offset):
    return struct.unpack_from("<" + fmt, data, offset)


def blocks(size):
    return (size + BLOCK - 1) // BLOCK


# ---------- 読む ----------
class File:
    """ISO の中の、いくつかの範囲に分かれていてもよいひと続きのデータ。"""

    def __init__(self, f, size, extents):
        self._f = f
        self.size = size
        self.extents = extents

    def read(self, offset=0, n=-1):
        """offset から n バイト（負なら最後まで）読む。末尾を越えた分は返さない。"""
        end = self.size if n < 0 else min(self.size, offset + n)
        out = []
        pos = 0
        for start, length in self.extents:
            a, b = max(offset, pos), min(end, pos + length)
            if a < b:
                self._f.seek(start + a - pos)
                data = self._f.read(b - a)
                need(len(data) == b - a, "ISO が途中で終わっている")
                out.append(data)
            pos += length
        return b"".join(out)


class Image:
    """ISO 全体。"""

    def __init__(self, f, size):
        self.f = f
        self.size = size
        self.last = size // BLOCK - 1

    def sector(self, lba):
        need(0 <= lba <= self.last, f"セクタ {lba} が ISO の外")
        self.f.seek(lba * BLOCK)
        data = self.f.read(BLOCK)
        need(len(data) == BLOCK, f"セクタ {lba} を読めない")
        return data


def check_tag(data, want, location, size, name):
    """記述子のタグ（ECMA-167 3/7.2、UDF 2.2.1・2.3.1）を確かめる。size は記述子の大きさ。"""
    need(len(data) >= 16, f"{name}: 記述子が途中で切れている")
    ident, version = unpack("HH", data, 0)
    need((sum(data[:16]) - data[4]) & 0xFF == data[4], f"{name}: タグのチェックサムが合わない")
    need(ident == want, f"{name}: 記述子の種類が {want} でない（{ident}）")
    need(version == 3, f"{name}: 記述子の版が 3 でない（{version}）")
    crc, crc_len, where = unpack("HHI", data, 8)
    need(16 + crc_len <= len(data), f"{name}: 記述子が途中で切れている")
    need(binascii.crc_hqx(data[16 : 16 + crc_len], 0) == crc, f"{name}: 中身の CRC が合わない")
    need(crc_len == size - 16, f"{name}: CRC の対象が記述子の大きさと合わない（{crc_len} と {size - 16}）")
    need(where == location, f"{name}: タグの番地 {where} が実際の番地 {location} と違う")


def check_revision(revision, name):
    need(revision == REVISION, f"{name}: UDF のリビジョンが 2.50 でない（0x{revision:04X}）")


def check_ident(data, offset, ident, name):
    """UDF の識別子（EntityID）と、それに付くリビジョンを確かめる。"""
    got = data[offset + 1 : offset + 24].rstrip(b"\0")
    need(got == ident, f"{name}: 識別子が {ident.decode()} でない")
    check_revision(unpack("H", data, offset + 24)[0], name)


def check_charset(data, offset, name):
    need(
        data[offset : offset + 64] == b"\0OSTA Compressed Unicode".ljust(64, b"\0"),
        f"{name}: 文字集合が OSTA Compressed Unicode でない",
    )


def decode_name(data, name):
    """OSTA Compressed Unicode（先頭の 1 バイトが 1 文字のビット数）を文字列にする。"""
    if not data:
        return ""
    need(data[0] in (8, 16), f"{name}: 文字の形式 {data[0]} を読めない")
    try:
        return data[1:].decode("latin-1" if data[0] == 8 else "utf-16-be")
    except UnicodeDecodeError:
        raise FormatError(f"{name}: 名前を文字として読めない") from None


# ---------- ボリュームの構造 ----------
def check_recognition(image):
    """ボリューム認識: 16 セクタ目から BEA01、NSR03、TEA01 の順に並ぶ。"""
    for lba, ident in ((16, b"BEA01"), (17, b"NSR03"), (18, b"TEA01")):
        need(image.sector(lba)[:7] == b"\0" + ident + b"\1", f"{lba} セクタ目が {ident.decode()} でない")


def read_anchor(image, lba):
    """AVDP を読み、VDS の（主, 予備）の範囲を（先頭のセクタ, セクタ数）で返す。"""
    data = image.sector(lba)
    check_tag(data, TAG_AVDP, lba, 512, "AVDP")
    main_len, main, reserve_len, reserve = unpack("4I", data, 16)
    need(min(main_len, reserve_len) >= 16 * BLOCK, "VDS の範囲が 16 セクタより短い")
    return (main, main_len // BLOCK), (reserve, reserve_len // BLOCK)


# *_icb はパーティションの番地、fsd はメタデータの番地、integrity（LVID）はセクタ。
# fsd と integrity は（先頭, ブロック数）
Vds = collections.namedtuple(
    "Vds", "label part_start part_blocks metadata_icb mirror_icb alloc_unit align_unit fsd integrity raw"
)


def read_vds(image, extent):
    """ボリューム記述子の並び（VDS）を読む。"""
    first, count = extent
    found = {}
    raw = []
    for lba in range(first, first + count):
        data = image.sector(lba)
        ident = unpack("H", data, 0)[0]
        if ident == TAG_TD:
            check_tag(data, TAG_TD, lba, 512, "TD")
            break
        need(ident in VDS_NAMES, f"セクタ {lba} の記述子の種類 {ident} を読めない")
        name = VDS_NAMES[ident]
        size = 512
        if ident == TAG_LVD:
            size = 440 + unpack("I", data, 264)[0]
        elif ident == TAG_USD:
            size = 24 + 8 * unpack("I", data, 20)[0]
        check_tag(data, ident, lba, size, name)
        need(ident not in found, f"{name} が 2 つある")
        found[ident] = data
        # タグには番地が入っているので、主と予備を比べるときは中身だけを使う
        raw.append((ident, data[16:size]))
    else:
        raise FormatError("終わりの印（TD）が無い")
    for ident, name in VDS_NAMES.items():
        need(ident in found, f"{name} が無い")

    check_charset(found[TAG_PVD], 200, "PVD")
    check_charset(found[TAG_PVD], 264, "PVD")
    check_ident(found[TAG_IUVD], 20, b"*UDF LV Info", "IUVD")
    check_charset(found[TAG_IUVD], 52, "IUVD")

    pd = found[TAG_PD]
    part_number = unpack("H", pd, 22)[0]
    need(unpack("H", pd, 20)[0] & 1, "PD: パーティションの領域が割り当てられていない")
    need(pd[25:48].rstrip(b"\0") == b"+NSR03", "PD: パーティションの中身が NSR03 でない")
    # メタデータの対応表を置けるのは 1 か 4（UDF 2.2.10）、BD-R は 1 か 2（正誤表 7.11）なので、残るのは 1 だけ
    access = unpack("I", pd, 184)[0]
    need(access == 1, f"PD: アクセスの種類が読み出し専用（1）でない（{access}）")
    # 未割り当て・整合性・解放済みの表とビットマップ（UDF 2.3.3・2.3.3.1、正誤表 7.11）
    need(not any(pd[56:96]), "PD: 空き領域の表かビットマップがある")
    part_start, part_blocks = unpack("II", pd, 188)
    need(part_start % ECC_BLOCKS == 0, f"PD: パーティションの先頭 {part_start} が 32 の倍数でない")

    lvd = found[TAG_LVD]
    check_charset(lvd, 20, "LVD")
    need(unpack("I", lvd, 212)[0] == BLOCK, "LVD: 論理ブロックが 2048 バイトでない")
    check_ident(lvd, 216, b"*OSTA UDF Compliant", "LVD")
    label = decode_name(lvd[84 : 84 + min(lvd[211], 127)], "LVD")
    # パーティションの対応表は、0 番が物理、1 番がメタデータ（UDF 2.2.4・2.2.10）
    maps_len, maps = unpack("II", lvd, 264)
    need((maps, maps_len) == (2, 70), "LVD: パーティションの対応表が、物理とメタデータの 2 つでない")
    need(lvd[440:442] == b"\1\6" and lvd[446:448] == b"\2\x40", "LVD: パーティションの対応表の形式を読めない")
    need(unpack("HH", lvd, 442) == (1, part_number), "LVD: 対応表の 0 番が PD のパーティションを指していない")
    check_ident(lvd, 450, b"*UDF Metadata Partition", "LVD のメタデータパーティション")
    need(unpack("HH", lvd, 482) == (1, part_number), "LVD: 対応表の 1 番が PD のパーティションを指していない")
    metadata_icb, mirror_icb, _bitmap_icb, alloc_unit, align_unit = unpack("IIIIH", lvd, 486)
    need(lvd[504] & 1, "LVD: メタデータのミラーが別の場所に写されていない")
    for unit, name in ((alloc_unit, "割り当て"), (align_unit, "位置揃え")):
        need(unit > 0 and unit % ECC_BLOCKS == 0, f"LVD: メタデータの{name}の単位が 32 の倍数でない（{unit}）")
    fsd_len, fsd_block, fsd_part = unpack("IIH", lvd, 248)
    need(fsd_part == 1 and BLOCK <= fsd_len < 1 << 30, "LVD: FSD の場所がメタデータパーティションでない")
    integrity_len, integrity = unpack("II", lvd, 432)
    need(integrity_len >= 4 * BLOCK, "LVD: LVID の範囲が 8KB より短い")
    return Vds(
        label=label,
        part_start=part_start,
        part_blocks=part_blocks,
        metadata_icb=metadata_icb,
        mirror_icb=mirror_icb,
        alloc_unit=alloc_unit,
        align_unit=align_unit,
        fsd=(fsd_block, blocks(fsd_len)),
        integrity=(integrity, integrity_len // BLOCK),
        raw=raw,
    )


Integrity = collections.namedtuple("Integrity", "part_blocks metadata_blocks files dirs")


def read_integrity(image, vds):
    """LVID（書き込みが完了したかと、ファイルの数の記録）を読む。"""
    lba = vds.integrity[0]
    data = image.sector(lba)
    parts, use_len = unpack("II", data, 72)
    check_tag(data, TAG_LVID, lba, 80 + 8 * parts + use_len, "LVID")
    need(parts == 2 and use_len >= 46, "パーティションの数か付加情報の長さがおかしい")
    need(unpack("I", data, 28)[0] == 1, "書き込みが完了した状態（close）でない")
    need(unpack("I", data, 32)[0] == 0, "続きの範囲があり、読み方を知らない")
    for revision in unpack("HHH", data, 136):
        check_revision(revision, "LVID")
    after = image.sector(lba + 1)
    if any(after):
        check_tag(after, TAG_TD, lba + 1, 512, "LVID の次の TD")
    return Integrity(*unpack("II", data, 88), *unpack("II", data, 128))


# ---------- ファイルエントリ ----------
# extents は（パーティションの番号, ブロック, バイト数）の列
Entry = collections.namedtuple("Entry", "type size extents")


def read_entry(data, location, partition, name):
    """拡張ファイルエントリ（EFE）を読む。partition はこの記述子自身があるパーティションの番号。"""
    name += ": ファイルエントリ"
    ea_len, ad_len = unpack("II", data, 208)
    size = 216 + ea_len + ad_len
    check_tag(data, TAG_EFE, location, size, name)
    need(unpack("H", data, 20)[0] == 4, f"{name}: ICB の方式が 4 でない")
    info_len, object_size, recorded = unpack("QQQ", data, 56)
    file_type = data[27]
    # メタデータファイルとミラーは 0（UDF 2.2.13）。ほかはフォルダの一覧から指されているので 1 以上
    links = unpack("H", data, 48)[0]
    need((links == 0) == (file_type in (TYPE_METADATA, TYPE_MIRROR)), f"{name}: リンク数 {links} がおかしい")
    need(unpack("I", data, 152)[0] == 0, f"{name}: ストリームのフォルダが付いていて、読み方を知らない")

    # 範囲の書き方は、ファイルの中身が long_ad、ほかは short_ad（UDF 2.2.13・2.2.13.1）
    kind = unpack("H", data, 34)[0] & 7
    need(kind in (0, 1), f"{name}: 範囲の書き方 {kind} を読めない")
    need((kind == 1) == (file_type in (TYPE_FILE, TYPE_REALTIME)), f"{name}: 範囲の書き方 {kind} が種類に合わない")
    step = 16 if kind else 8
    need(ad_len % step == 0, f"{name}: 範囲の一覧の長さがおかしい")
    extents = []
    for pos in range(216 + ea_len, size, step):
        length, block = unpack("II", data, pos)
        need(length >> 30 == 0, f"{name}: 記録されていない範囲か一覧の続きがあり、読み方を知らない")
        need(length > 0, f"{name}: 長さ 0 の範囲がある")
        extents.append((unpack("H", data, pos + 8)[0] if kind else partition, block, length))
    need(all(x[2] % BLOCK == 0 for x in extents[:-1]), f"{name}: 途中の範囲がブロックの切れ目で終わっていない")
    total = sum(x[2] for x in extents)
    need(info_len == object_size == total, f"{name}: 大きさ {info_len} が範囲の合計 {total} と違う")
    need(recorded == sum(blocks(x[2]) for x in extents), f"{name}: 記録済みのブロック数が範囲と合わない")
    return Entry(file_type, info_len, extents)


def locate(image, vds, entry, name):
    """物理パーティションにあるデータを、範囲を ISO 内のバイト位置に直した File で返す。"""
    out = []
    for part, block, length in entry.extents:
        need(part == 0, f"{name}: 中身が物理パーティションに無い")
        end = block + blocks(length)
        need(
            end <= vds.part_blocks and vds.part_start + end <= image.last + 1,
            f"{name}: 範囲（ブロック {block} から {length} バイト）がパーティションか ISO の外に出ている",
        )
        out.append(((vds.part_start + block) * BLOCK, length))
    return File(image.f, entry.size, out)


def read_metadata(image, vds, mirror=False):
    """メタデータファイルかそのミラーを読む。"""
    name = "ミラー" if mirror else "本体"
    icb = vds.mirror_icb if mirror else vds.metadata_icb
    need(icb < vds.part_blocks, f"{name}: 番地 {icb} がパーティションの外")
    entry = read_entry(image.sector(vds.part_start + icb), icb, 0, name)
    need(entry.type == (TYPE_MIRROR if mirror else TYPE_METADATA), f"{name}: ファイルの種類が {entry.type}")
    need(entry.size > 0, f"{name}: 空")
    for _part, block, length in entry.extents:
        need(
            block % vds.align_unit == 0 and length % (vds.alloc_unit * BLOCK) == 0,
            f"{name}: 範囲（ブロック {block} から {length} バイト）が割り当ての単位に揃っていない",
        )
    return locate(image, vds, entry, name)


def metadata_block(meta, block):
    data = meta.read(block * BLOCK, BLOCK)
    need(len(data) == BLOCK, f"ブロック {block} がメタデータの外")
    return data


def read_icb_address(data, offset, name):
    """ファイルエントリの場所（long_ad）を読み、メタデータの番地を返す。"""
    length, block, part = unpack("IIH", data, offset)
    need(length == BLOCK and part == 1, f"{name}: ファイルエントリの場所がメタデータパーティションでない")
    return block


def read_fsd(vds, meta):
    """FSD を読み、（ルート, システムストリーム）のファイルエントリの番地を返す。後者は無ければ None。"""
    block = vds.fsd[0]
    data = metadata_block(meta, block)
    check_tag(data, TAG_FSD, block, 512, "FSD")
    check_charset(data, 48, "FSD")
    check_charset(data, 240, "FSD")
    check_ident(data, 416, b"*OSTA UDF Compliant", "FSD")
    need(unpack("I", data, 448)[0] == 0, "FSD: 続きがあり、読み方を知らない")
    root = read_icb_address(data, 400, "FSD のルート")
    has_stream = unpack("I", data, 464)[0] > 0
    return root, read_icb_address(data, 464, "FSD のシステムストリーム") if has_stream else None


Fid = collections.namedtuple("Fid", "name is_dir icb")


def read_directory(meta, entry, name):
    """フォルダの一覧を読み、（親の番地, 子の列）を返す。"""
    need(entry.size <= MAX_DIR_BYTES, f"{name}: フォルダの一覧が大きすぎる（{entry.size} バイト）")
    data = b""
    where = []
    for part, block, length in entry.extents:
        need(part == 1, f"{name}: フォルダの一覧がメタデータパーティションに無い")
        piece = meta.read(block * BLOCK, length)
        need(len(piece) == length, f"{name}: フォルダの一覧がメタデータの外に出ている")
        data += piece
        where += range(block, block + blocks(length))

    name += ": ファイル識別記述子"
    parent = None
    children = []
    seen = set()
    pos = 0
    while pos < len(data):
        rec = data[pos : pos + BLOCK]
        name_at = 38 + unpack("H", rec, 36)[0]
        name_end = name_at + rec[19]
        size = (name_end + 3) // 4 * 4
        check_tag(rec, TAG_FID, where[pos // BLOCK], size, name)
        pos += size
        version = unpack("H", rec, 16)[0]
        need(version == 1, f"{name}: ファイルの版が 1 でない（{version}）")
        flags = rec[18]
        if flags & FID_DELETED:
            continue
        child = decode_name(rec[name_at:name_end], name)
        icb = read_icb_address(rec, 20, f"{name} {child!r}")
        if flags & FID_PARENT:
            need(parent is None and not child, f"{name}: 親を指す項目が 2 つあるか、名前が付いている")
            parent = icb
            continue
        need(parent is not None, f"{name}: 先頭が親を指す項目でない")
        need(child and "/" not in child and child not in seen, f"{name}: 名前 {child!r} が使えないか重複している")
        seen.add(child)
        children.append(Fid(child, bool(flags & FID_DIR), icb))
    need(parent is not None, f"{name}: 親を指す項目が無い")
    return parent, children


# ---------- ボリューム ----------
def first_good(calls):
    """順に試し、最初に読めたものを返す。どれも読めなければ最後の例外を出す。"""
    error = None
    for call in calls:
        try:
            return call()
        except ERRORS as e:
            error = e
    raise error


class Volume:
    """ISO の中のファイルの一覧。

    主の記述子が壊れていれば、予備やミラーで読み進める（合否は check が別に見る）。
    ルートに着けなければ例外を出す。着いた後に読めなかった項目は errors に入れ、残りを読む。
    """

    def __init__(self, f, size):
        image = Image(f, size)
        self.image = image
        self.vds = first_good(
            lambda lba=lba, which=which: read_vds(image, read_anchor(image, lba)[which])
            for lba in (256, image.last, image.last - 256)
            for which in (0, 1)
        )
        self.label = self.vds.label
        self.files = {}
        self.dirs = set()
        self.errors = []
        # 重なりを調べるための（先頭, ブロック数, 名前）。physical はセクタ、logical はメタデータの番地
        self.physical = []
        self.logical = [(*self.vds.fsd, "FSD")]

        self._meta, root, stream = first_good(lambda mirror=mirror: self._open(mirror) for mirror in (False, True))
        self._walk(root)
        if stream is not None:
            self._walk(stream, "システムストリーム")

    def _open(self, mirror):
        meta = read_metadata(self.image, self.vds, mirror)
        root, stream = read_fsd(self.vds, meta)
        read_entry(metadata_block(meta, root), root, 1, "ルート")
        return meta, root, stream

    def _walk(self, top, hidden=""):
        """top のフォルダから全部たどる。hidden があればその名前で呼び、files と dirs には入れない。"""
        visited = set()
        todo = [(Fid(hidden, True, top), top)]
        while todo:
            (path, is_dir, block), parent = todo.pop()
            name = path or "ルート"
            try:
                need(block not in visited, f"{name}: ファイルエントリが 2 か所から指されている")
                visited.add(block)
                self.logical.append((block, 1, f"{name} のファイルエントリ"))
                entry = read_entry(metadata_block(self._meta, block), block, 1, name)
                if not is_dir:
                    need(entry.type in (TYPE_FILE, TYPE_REALTIME), f"{name}: ファイルの種類が {entry.type}")
                    found = locate(self.image, self.vds, entry, name)
                    self.physical += [(start // BLOCK, blocks(length), name) for start, length in found.extents]
                    if not hidden:
                        self.files[path] = found
                    continue
                want = TYPE_STREAM_DIR if hidden else TYPE_DIR
                need(entry.type == want, f"{name}: フォルダの種類が {entry.type}")
                self.logical += [(start, blocks(length), f"{name} の一覧") for _, start, length in entry.extents]
                if path and not hidden:
                    self.dirs.add(path)
                up, children = read_directory(self._meta, entry, name)
                need(up == parent, f"{name}: 親フォルダの番地が違う")
                prefix = path + "/" if path else ""
                todo += [(child._replace(name=prefix + child.name), block) for child in children]
            except ERRORS as e:
                self.errors.append(str(e))


# ---------- 検査 ----------
def fits(size):
    return size <= MAX_BYTES


def attempt(report, name, call, *args):
    """call が読めれば OK、読めなければ理由を付けて NG を出す。読めなければ None を返す。"""
    try:
        value = call(*args)
    except ERRORS as e:
        report(False, f"{name}: {e}")
        return None
    report(True, name)
    return value


def check_same(a, b):
    same = a.size == b.size and all(
        a.read(pos, COMPARE_CHUNK) == b.read(pos, COMPARE_CHUNK) for pos in range(0, a.size, COMPARE_CHUNK)
    )
    need(same, "違いがある")


def check_overlap(regions):
    end, owner = 0, ""
    for start, count, name in sorted(regions):
        need(start >= end, f"{owner} と {name} が重なっている")
        end, owner = start + count, name


def check_anchors(image, report):
    """AVDP を調べ、（読めたもののうち最初の 1 つ, AVDP が置かれた範囲の列）を返す。"""
    regions = [(256, 1, "256 セクタ目の AVDP")]
    anchors = [attempt(report, "256 セクタ目の AVDP", read_anchor, image, 256)]
    # UDF 2.2.3: 256、N、N-256（N は最後のセクタ）のうち 2 か所以上。使わない場所は 0 で埋まっている
    for lba, name in ((image.last - 256, "末尾から 256 セクタ手前の AVDP"), (image.last, "末尾の AVDP")):
        if lba > 256 and any(image.sector(lba)):
            regions.append((lba, 1, name))
            anchors.append(attempt(report, name, read_anchor, image, lba))
    report(len(regions) > 1, "末尾側にも AVDP がある")
    good = [a for a in anchors if a]
    if not good:
        return None, regions
    report(all(a == good[0] for a in good), "どの AVDP も同じ VDS を指す")
    return good[0], regions


def check_structure(image, report):
    """AVDP からメタデータまでの構造を調べる。"""
    anchor, anchor_regions = check_anchors(image, report)
    if not anchor:
        return
    main = attempt(report, "VDS（主）", read_vds, image, anchor[0])
    reserve = attempt(report, "VDS（予備）", read_vds, image, anchor[1])
    if main and reserve:
        report(main.raw == reserve.raw, "VDS の主と予備が同じ内容")
    vds = main or reserve
    if not vds:
        return

    integrity = attempt(report, "LVID", read_integrity, image, vds)
    meta = attempt(report, "メタデータファイル", read_metadata, image, vds)
    mirror = attempt(report, "メタデータのミラー", read_metadata, image, vds, True)
    if meta:
        attempt(report, "FSD", read_fsd, vds, meta)
    if mirror:
        attempt(report, "ミラーの FSD", read_fsd, vds, mirror)
    if meta and mirror:
        attempt(report, "メタデータとミラーが同じ内容", check_same, meta, mirror)
    if integrity and meta:
        report(
            integrity[:2] == (vds.part_blocks, meta.size // BLOCK),
            "LVID に書かれたパーティションの大きさが実際と同じ",
        )

    layout = [
        (0, 19, "ボリューム認識"),
        *anchor_regions,
        (*anchor[0], "VDS（主）"),
        (*anchor[1], "VDS（予備）"),
        (*vds.integrity, "LVID"),
        (vds.part_start, vds.part_blocks, "パーティション"),
    ]
    attempt(report, "管理領域とパーティションが互いに重ならない", check_overlap, layout)
    end = max(start + count for start, count, _ in layout)
    report(end <= image.last + 1, "管理領域とパーティションが ISO に収まる")


def check_files(volume, report):
    """ファイルの範囲の重なり、必要なファイル、BACKUP を調べる。"""
    vds = volume.vds
    regions = list(volume.physical)
    for mirror, icb, name in (
        (False, vds.metadata_icb, "メタデータファイル"),
        (True, vds.mirror_icb, "メタデータのミラー"),
    ):
        regions.append((vds.part_start + icb, 1, f"{name}のファイルエントリ"))
        try:
            extents = read_metadata(volume.image, vds, mirror).extents
        except ERRORS:
            continue  # 理由は check_structure が出している
        regions += [(start // BLOCK, blocks(length), name) for start, length in extents]
    attempt(report, "ファイルの範囲が互いに重ならない", check_overlap, regions)
    attempt(report, "ファイルエントリとフォルダの一覧が互いに重ならない", check_overlap, volume.logical)

    for path in REQUIRED_FILES:
        report(path in volume.files, f"{path} がある")
    for path in REQUIRED_DIRS:
        report(path in volume.dirs, f"{path} フォルダがある")

    top, backup = "BDMV/", "BDMV/BACKUP/"
    mains = {p[len(top) :] for p in volume.files if p[len(top) :].startswith(BACKED_UP) and p.startswith(top)}
    copies = {p[len(backup) :] for p in volume.files if p.startswith(backup)}
    for name in sorted(mains | copies):
        if name not in copies:
            report(False, f"{backup}{name} がある")
        elif name not in mains:
            report(False, f"{backup}{name} の元の {top}{name} がある")
        else:
            attempt(
                report,
                f"{backup}{name} が本体と同じ内容",
                check_same,
                volume.files[top + name],
                volume.files[backup + name],
            )


def check(f, size, report):
    """検査 1（UDF 2.50）・2（ファイル）・8（容量）。ファイルの一覧を読めれば Volume を返す。"""
    image = Image(f, size)
    report(fits(size), f"1 層 BD-R に収まる（{size} バイト、上限 {MAX_BYTES} バイト）")
    report(size > 0 and size % BLOCK == 0, "ISO の大きさが 2048 バイトの倍数")
    attempt(report, "ボリューム認識（NSR03）", check_recognition, image)
    try:
        check_structure(image, report)
    except ERRORS as e:
        report(False, f"UDF の構造: {e}")
    try:
        volume = Volume(f, size)
    except ERRORS as e:
        report(False, f"ファイルの一覧を読める: {e}")
        return None
    for error in volume.errors:
        report(False, error)
    if not volume.errors:
        report(True, f"ルートから全ファイルに着く（ファイル {len(volume.files)}、フォルダ {len(volume.dirs)}）")
        try:
            integrity = read_integrity(image, volume.vds)
        except ERRORS:
            pass  # 理由は check_structure が出している
        else:
            # フォルダの数はルートを含む（UDF 2.2.6.4）
            report(
                (integrity.files, integrity.dirs) == (len(volume.files), len(volume.dirs) + 1),
                "LVID に書かれたファイルとフォルダの数が実際と同じ",
            )
    check_files(volume, report)
    return volume
