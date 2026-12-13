"""Google Takeout の tgz を頭から読み、写真の SHA1 と .json の撮影情報から索引を作る。

NAS へ単独で送って動かすため、標準ライブラリだけを使い、他の immich-api のモジュールは
import しない。tgz は展開せずストリームで読む。
"""

import base64
import hashlib
import json
import os
import posixpath
import re
import sys
import tarfile
import time
import zlib

MEDIA_EXTS = frozenset(
    "jpg jpeg png gif heic heif webp bmp tif tiff dng cr2 cr3 nef arw raf orf rw2 "
    "mp4 mov m4v 3gp avi mkv mts m2ts webm mpg mpeg wmv".split()
)
VIDEO_EXTS = frozenset("mp4 mov m4v 3gp avi mkv mts m2ts webm mpg mpeg wmv".split())

# Takeout が .json の名前に使う、拡張子を含む名前の最大文字数
SIDECAR_NAME_LIMIT = 46
EDITED_SUFFIXES = ("-edited", "-編集済み")
CHUNK = 1024 * 1024
JSON_MAX_BYTES = 16 * 1024 * 1024
PROGRESS_INTERVAL = 3.0
EXAMPLE_LIMIT = 20
# tgz 1 本の読み込みで起こりうる失敗。1 本が壊れていても他の本は続ける
PART_ERRORS = (tarfile.TarError, EOFError, zlib.error, OSError)

_NUMBERED = re.compile(r"^(.*)\((\d+)\)(\.[^./]*)$")


def _ext(name):
    return os.path.splitext(name)[1].lstrip(".").lower()


def is_media(name):
    return _ext(name) in MEDIA_EXTS


class _CountingReader:
    """読んだ（圧縮済みの）バイト数を数えるファイルの包み。"""

    def __init__(self, f):
        self._f = f
        self.count = 0

    def read(self, n=-1):
        data = self._f.read(n)
        self.count += len(data)
        return data


def _geo_triplet(g):
    if not isinstance(g, dict):
        return None
    lat, lon = g.get("latitude"), g.get("longitude")
    if not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)):
        return None
    if lat == 0 and lon == 0:
        return None
    alt = g.get("altitude")
    return [float(lat), float(lon), float(alt) if isinstance(alt, (int, float)) else 0.0]


def _parse_sidecar(path, raw):
    """写真の .json なら {"path","title","taken","geo"}、そうでなければ None。"""
    try:
        doc = json.loads(raw)
        taken = int(doc["photoTakenTime"]["timestamp"])
    except (ValueError, KeyError, TypeError):
        return None
    if taken <= 0:
        # 0 や負は「日時が無い」の印。1970 年として書かせない（位置は使える）。
        taken = None
    geo = _geo_triplet(doc.get("geoData")) or _geo_triplet(doc.get("geoDataExif"))
    title = doc.get("title")
    return {"path": path, "title": title if isinstance(title, str) else None, "taken": taken, "geo": geo}


def _sha1_b64(f):
    h = hashlib.sha1()
    while True:
        chunk = f.read(CHUNK)
        if not chunk:
            break
        h.update(chunk)
    return base64.b64encode(h.digest()).decode("ascii")


def _part_name(path):
    name = os.path.basename(path)
    return name[:-4] if name.lower().endswith(".tgz") else name


def scan_tgz(path, out_dir, progress):
    """tgz を 1 本読み、<名前>.media.jsonl と <名前>.meta.jsonl を out_dir へ書く。

    progress(読んだ圧縮バイト数) をメンバーごとに呼ぶ。書き終えたら .part を改名し、
    最後に <名前>.done を置く。
    """
    os.makedirs(out_dir, exist_ok=True)
    name = _part_name(path)
    media_final = os.path.join(out_dir, name + ".media.jsonl")
    meta_final = os.path.join(out_dir, name + ".meta.jsonl")
    media_part, meta_part = media_final + ".part", meta_final + ".part"
    with open(path, "rb") as raw, open(media_part, "w", encoding="utf-8") as mf, open(
        meta_part, "w", encoding="utf-8"
    ) as tf:
        counter = _CountingReader(raw)
        with tarfile.open(fileobj=counter, mode="r|gz") as tar:
            for member in tar:
                if not member.isfile():
                    continue
                base = posixpath.basename(member.name)
                if is_media(base):
                    f = tar.extractfile(member)
                    rec = {"path": member.name, "size": member.size, "sha1": _sha1_b64(f)}
                    mf.write(json.dumps(rec) + "\n")
                elif base.lower().endswith(".json") and member.size <= JSON_MAX_BYTES:
                    rec = _parse_sidecar(member.name, tar.extractfile(member).read())
                    if rec is not None:
                        tf.write(json.dumps(rec) + "\n")
                progress(counter.count)
        progress(counter.count)
    os.replace(media_part, media_final)
    os.replace(meta_part, meta_final)
    with open(os.path.join(out_dir, name + ".done"), "w") as d:
        d.write("")


def _strip_edited(stem):
    for suf in EDITED_SUFFIXES:
        if stem.endswith(suf):
            return stem[: -len(suf)]
    return stem


def _names_for(name):
    """1 つのメディア名から、同じフォルダの .json の名前候補を (名前, 確実か) で優先順に返す。

    `<名前>.json` と `IMG.jpg(1).json` の形は名前が一意に決まるので確実。46 文字で
    切った名前は別の写真と衝突しうるので確実ではない。
    """
    out = [(name + ".json", True)]
    m = _NUMBERED.match(name)
    if m:
        out.append(("%s%s(%s).json" % (m.group(1), m.group(3), m.group(2)), True))
    out.append((name[:SIDECAR_NAME_LIMIT] + ".json", False))
    return out


def _candidates_ex(media_path):
    folder, name = posixpath.split(media_path)
    stem, ext = os.path.splitext(name)
    names = _names_for(name)
    plain = _strip_edited(stem)
    if plain != stem:
        names += _names_for(plain + ext)
    seen, out = set(), []
    for n, strong in names:
        p = posixpath.join(folder, n)
        if p not in seen:
            seen.add(p)
            out.append((p, strong))
    return out


def sidecar_candidates(media_path):
    """同じフォルダの .json のパス候補を優先順に返す（重複なし）。"""
    return [p for p, _ in _candidates_ex(media_path)]


def _original_key(name):
    """同じ写真の編集版をまとめる名前（-edited / -編集済み を落とす）。"""
    stem, ext = os.path.splitext(name)
    return _strip_edited(stem) + ext


def _original_titles(name):
    """title と照らす原名の候補。(n) は別の写真なので落とさず、-edited だけ落とす。"""
    stem, ext = os.path.splitext(name)
    out = [name]
    plain = _strip_edited(stem)
    if plain != stem:
        out.append(plain + ext)
    return out


def join(media, meta):
    """media と meta を突き合わせ、sha1 → {"taken","geo","path"} と集計を返す。

    確実でない突き合わせ（46 文字の切り詰め・title）は、同じ .json を別の写真が
    名乗ったら曖昧として、どちらも組まない。
    """
    by_path = {}
    by_title = {}
    for m in meta:
        by_path.setdefault(m["path"], m)
        title = m.get("title")
        if isinstance(title, str) and title:
            by_title.setdefault((posixpath.dirname(m["path"]), title), []).append(m)
    media = list(media)

    def resolve(path):
        """(meta, 確実か) か None。"""
        for c, strong in _candidates_ex(path):
            if c in by_path:
                return by_path[c], strong
        folder, name = posixpath.split(path)
        for t in _original_titles(name):
            hits = by_title.get((folder, t), [])
            if len(hits) == 1:
                return hits[0], False
        return None

    found = [resolve(r["path"]) for r in media]
    claims = {}
    for r, f in zip(media, found):
        if f is not None:
            claims.setdefault(f[0]["path"], set()).add(_original_key(posixpath.basename(r["path"])))

    chosen = [None] * len(media)
    ambiguous = []
    for i, (r, f) in enumerate(zip(media, found)):
        if f is None:
            continue
        if f[1] or len(claims[f[0]["path"]]) == 1:
            chosen[i] = f[0]
        else:
            ambiguous.append(i)

    # Live Photo: 同じ stem の画像がちょうど 1 枚だけ組めているときだけ、動画も同じ .json を使う
    stems = {}
    for i, r in enumerate(media):
        n = posixpath.basename(r["path"])
        if _ext(n) not in VIDEO_EXTS and chosen[i] is not None:
            stems.setdefault((posixpath.dirname(r["path"]), os.path.splitext(n)[0]), []).append(chosen[i])
    for i, r in enumerate(media):
        n = posixpath.basename(r["path"])
        if chosen[i] is None and i not in ambiguous and _ext(n) in VIDEO_EXTS:
            hits = stems.get((posixpath.dirname(r["path"]), os.path.splitext(n)[0]), [])
            if len(hits) == 1:
                chosen[i] = hits[0]

    result = {}
    matched = conflicts = 0
    unmatched = []
    for r, c in zip(media, chosen):
        if c is None:
            unmatched.append(r)
            continue
        matched += 1
        cur = result.get(r["sha1"])
        if cur is None:
            result[r["sha1"]] = {"taken": c["taken"], "geo": c["geo"], "path": r["path"]}
        elif cur["taken"] != c["taken"]:
            conflicts += 1
    # 同じ写真が別のフォルダで組めていれば、組めなかったとは数えない
    lost = [r for r in unmatched if r["sha1"] not in result]
    stats = {
        "matched": matched,
        "unmatched": len(lost),
        "unmatchedExamples": [r["path"] for r in lost[:EXAMPLE_LIMIT]],
        "conflicts": conflicts,
        "ambiguous": len(ambiguous),
    }
    return result, stats


def _write_json_atomic(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)
    os.replace(tmp, path)


def main(argv):
    src = out = None
    args = list(argv)
    try:
        while args:
            a = args.pop(0)
            if a == "--src":
                src = args.pop(0)
            elif a == "--out":
                out = args.pop(0)
            else:
                raise ValueError(a)
    except (IndexError, ValueError):
        src = None
    if not src or not out:
        sys.stderr.write("使い方: takeout_index.py --src <dir> --out <dir>\n")
        return 2
    try:
        parts = sorted(
            os.path.join(src, n)
            for n in os.listdir(src)
            if n.startswith("takeout-") and n.lower().endswith(".tgz")
        )
        os.makedirs(out, exist_ok=True)
        total = sum(os.path.getsize(p) for p in parts)
    except OSError as e:
        sys.stderr.write("読めません: %s\n" % e)
        return 2
    done = [_part_name(p) for p in parts if os.path.exists(os.path.join(out, _part_name(p) + ".done"))]
    base = sum(os.path.getsize(p) for p in parts if _part_name(p) in done)
    progress_path = os.path.join(out, "progress.json")
    state = {"last": 0.0}

    def write(current, read, force=False):
        now = time.monotonic()
        if not force and now - state["last"] < PROGRESS_INTERVAL:
            return
        state["last"] = now
        _write_json_atomic(
            progress_path,
            {"current": current, "bytesRead": base + read, "bytesTotal": total, "done": list(done)},
        )

    write(None, 0, force=True)
    failed = 0
    for p in parts:
        name = _part_name(p)
        if name in done:
            continue
        write(name, 0, force=True)
        try:
            scan_tgz(p, out, lambda n, name=name: write(name, n))
        except PART_ERRORS as e:
            # .done を置かないので、再実行でこの本からやり直せる
            sys.stderr.write("%s を読めませんでした（次の本へ進みます）: %s\n" % (os.path.basename(p), e))
            failed += 1
            base += os.path.getsize(p)
            write(None, 0, force=True)
            continue
        done.append(name)
        base += os.path.getsize(p)
        write(None, 0, force=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
