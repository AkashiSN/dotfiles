#!/usr/bin/env python3
"""DVD-Video の ISO を、家庭用プレーヤーと同じ見方で確かめる。

家庭用プレーヤーはファイル名で探さず、IFO に書かれたセクタの番地で VOB や BUP を読みにいく。
パソコンの再生ソフト（ffmpeg・VLC など）はファイル名で探すので、番地がずれていても再生できてしまい、
この種の不具合を見つけられない。ここでは ISO9660 のディレクトリから各ファイルの実際の位置（LBA）を読み、
VIDEO_TS.IFO / VTS_xx_0.IFO に書かれた番地と照らし合わせる。UDF 1.02 があるかも見る。

使い方: check-iso.py <ISO>
終了コード: 0 = 家庭用プレーヤーで読める並び、1 = 読めないおそれがある
"""
import struct
import sys

SECTOR = 2048


def read(f, lba, n=SECTOR):
    f.seek(lba * SECTOR)
    return f.read(n)


def iso9660_dir(f, lba, size):
    """ISO9660 のディレクトリを読み、{名前: (LBA, 大きさ, ディレクトリか)} を返す。"""
    out = {}
    data = read(f, lba, size)
    pos = 0
    while pos < len(data):
        n = data[pos]
        if n == 0:  # セクタの残りは空き。次のセクタへ
            pos = (pos // SECTOR + 1) * SECTOR
            continue
        rec = data[pos:pos + n]
        ext, = struct.unpack("<I", rec[2:6])
        length, = struct.unpack("<I", rec[10:14])
        flags = rec[25]
        name_len = rec[32]
        name = rec[33:33 + name_len]
        if name not in (b"\x00", b"\x01"):
            out[name.decode("ascii", "replace").split(";")[0].upper()] = (ext, length, bool(flags & 2))
        pos += n
    return out


def main(iso):
    ok = True

    def check(cond, msg):
        nonlocal ok
        print(("OK   " if cond else "NG   ") + msg)
        ok = ok and bool(cond)
        return cond

    with open(iso, "rb") as f:
        # 記述子（セクタ 16 から）: ISO9660 の PVD と UDF の NSR02 を探す
        pvd = None
        nsr = None
        for s in range(16, 40):
            d = read(f, s)
            ident = d[1:6]
            if ident == b"CD001" and d[0] == 1 and pvd is None:
                pvd = d
            if ident in (b"NSR02", b"NSR03"):
                nsr = ident.decode()
            if ident == b"CD001" and d[0] == 255 and nsr:
                break
        if not check(pvd is not None, "ISO9660 がある（家庭用プレーヤーは UDF と ISO9660 の両方を見る）"):
            print("結果: 家庭用プレーヤーでは再生できないおそれがある")
            return False
        check(nsr == "NSR02", f"UDF 1.02（NSR02）がある（見つかったもの: {nsr or 'なし'}）")

        root_ext, = struct.unpack("<I", pvd[156 + 2:156 + 6])
        root_len, = struct.unpack("<I", pvd[156 + 10:156 + 14])
        root = iso9660_dir(f, root_ext, root_len)
        if not check("VIDEO_TS" in root and root["VIDEO_TS"][2], "VIDEO_TS フォルダがある"):
            print("結果: 家庭用プレーヤーでは再生できないおそれがある")
            return False
        files = iso9660_dir(f, root["VIDEO_TS"][0], root["VIDEO_TS"][1])
        pos = {k: v[0] for k, v in files.items()}
        size = {k: v[1] for k, v in files.items()}

        if not check("VIDEO_TS.IFO" in pos, "VIDEO_TS.IFO がある"):
            print("結果: 家庭用プレーヤーでは再生できないおそれがある")
            return False
        a = pos["VIDEO_TS.IFO"]
        vmg = read(f, a, 0x200)
        check(vmg[:12] == b"DVDVIDEO-VMG", "VIDEO_TS.IFO の中身が VMG")
        vmg_last, = struct.unpack(">I", vmg[0x0C:0x10])
        vmg_ifo_last, = struct.unpack(">I", vmg[0x1C:0x20])
        vmg_menu, = struct.unpack(">I", vmg[0xC0:0xC4])
        tt_srpt, = struct.unpack(">I", vmg[0xC4:0xC8])
        want = a + vmg_last - vmg_ifo_last
        check(pos.get("VIDEO_TS.BUP") == want, f"VIDEO_TS.BUP の位置 {pos.get('VIDEO_TS.BUP')} = IFO が示す {want}")
        if vmg_menu:
            check(pos.get("VIDEO_TS.VOB") == a + vmg_menu,
                  f"VIDEO_TS.VOB（メニュー）の位置 {pos.get('VIDEO_TS.VOB')} = IFO が示す {a + vmg_menu}")

        # タイトル表から、各タイトルセットの頭の番地（VIDEO_TS.IFO の頭から数える）を読む
        t = read(f, a + tt_srpt)
        n_titles, = struct.unpack(">H", t[0:2])
        check(n_titles >= 1, f"タイトルが {n_titles} 本")
        vts_start = {}
        for i in range(n_titles):
            e = t[8 + 12 * i:8 + 12 * (i + 1)]
            vts_start[e[6]], = struct.unpack(">I", e[8:12])

        for vtsn, start in sorted(vts_start.items()):
            ifo = f"VTS_{vtsn:02d}_0.IFO"
            v = a + start
            if not check(pos.get(ifo) == v, f"{ifo} の位置 {pos.get(ifo)} = VIDEO_TS.IFO が示す {v}"):
                continue
            vts = read(f, v, 0x200)
            check(vts[:12] == b"DVDVIDEO-VTS", f"{ifo} の中身が VTS")
            ts_last, = struct.unpack(">I", vts[0x0C:0x10])
            ifo_last, = struct.unpack(">I", vts[0x1C:0x20])
            menu_vob, = struct.unpack(">I", vts[0xC0:0xC4])
            title_vob, = struct.unpack(">I", vts[0xC4:0xC8])
            if menu_vob:
                name = f"VTS_{vtsn:02d}_0.VOB"
                check(pos.get(name) == v + menu_vob, f"{name}（メニュー）の位置 {pos.get(name)} = IFO が示す {v + menu_vob}")
            # 本編の VOB（1GB ごとに _1, _2 … と分かれる）がすき間なく続くか
            want = v + title_vob
            k = 1
            while f"VTS_{vtsn:02d}_{k}.VOB" in pos:
                name = f"VTS_{vtsn:02d}_{k}.VOB"
                check(pos[name] == want, f"{name} の位置 {pos[name]} = IFO が示す {want}")
                want = pos[name] + (size[name] + SECTOR - 1) // SECTOR
                k += 1
            check(k > 1, f"VTS_{vtsn:02d} の本編の VOB が {k - 1} 本")
            bup = f"VTS_{vtsn:02d}_0.BUP"
            want = v + ts_last - ifo_last
            check(pos.get(bup) == want, f"{bup} の位置 {pos.get(bup)} = IFO が示す {want}")

    print("結果:", "家庭用プレーヤーで読める並びになっている" if ok else "家庭用プレーヤーでは再生できないおそれがある")
    return ok


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print(__doc__.strip().splitlines()[-2], file=sys.stderr)
        sys.exit(2)
    sys.exit(0 if main(sys.argv[1]) else 1)
