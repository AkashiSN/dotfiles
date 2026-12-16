"""撮影時刻が 9 時間先に記録された Canon の写真を、前後の番号の写真から見つける。"""

import collections
import datetime
import re
import statistics
import sys

import client
import library
import timeutil

SHIFT_MINUTES = 540
NEIGHBOR_RANGE = 5           # 近くとみなすファイル番号の幅（±）
NEIGHBOR_WINDOW = 2 * 86400  # 近くとみなす時刻差（秒）
MIN_NEIGHBORS = 4
SHIFT_RANGE_SECONDS = (8 * 3600, 10 * 3600)
GROUP_NUMBER_GAP = 10
GROUP_PAD = 5

_NAME = re.compile(r"^(?:IMG|_MG)_(\d{4})\.[A-Za-z0-9]+$", re.IGNORECASE)

Shot = collections.namedtuple("Shot", "id name camera number taken")
Candidate = collections.namedtuple("Candidate", "shot diff_hours fixed")
Group = collections.namedtuple("Group", "key camera candidate_ids neighbor_ids")


def parse_name(name):
    """`IMG_1282.JPG` / `_MG_5763.CR2` のファイル番号。合わない名前は None。"""
    m = _NAME.match(name or "")
    return int(m.group(1)) if m else None


def shots(assets):
    """検索結果から判定の対象を作る。機種・撮影時刻（オフセット付き）・名前の番号が揃うものだけ。"""
    out = []
    for a in assets:
        number = parse_name(a.get("originalFileName"))
        exif = a.get("exifInfo") or {}
        make, model, dto = exif.get("make"), exif.get("model"), exif.get("dateTimeOriginal")
        if number is None or not make or not model or not dto:
            continue
        try:
            taken = timeutil.parse_aware(dto)
        except ValueError:
            continue
        out.append(Shot(a["id"], a["originalFileName"], "%s %s" % (make, model), number, taken))
    return out


def _index(shots_):
    """機種 -> 番号 -> 写真 の索引。"""
    byn = collections.defaultdict(lambda: collections.defaultdict(list))
    for s in shots_:
        byn[s.camera][s.number].append(s)
    return byn


def detect(shots_):
    """番号が近い同機種の写真より 8〜10 時間先の写真を候補にする。基準は記録された時刻そのまま。"""
    byn = _index(shots_)
    out = []
    for s in shots_:
        near = [u for k in range(s.number - NEIGHBOR_RANGE, s.number + NEIGHBOR_RANGE + 1)
                for u in byn[s.camera].get(k, [])
                if u.id != s.id and abs((u.taken - s.taken).total_seconds()) < NEIGHBOR_WINDOW]
        if len(near) < MIN_NEIGHBORS:
            continue
        diff = s.taken.timestamp() - statistics.median(u.taken.timestamp() for u in near)
        if SHIFT_RANGE_SECONDS[0] <= diff <= SHIFT_RANGE_SECONDS[1]:
            out.append(Candidate(s, diff / 3600, s.taken - datetime.timedelta(minutes=SHIFT_MINUTES)))
    return out


def _close(a, b):
    return abs((a.taken - b.taken).total_seconds()) <= NEIGHBOR_WINDOW


def group(candidates, shots_):
    """候補を撮影のまとまり（同機種・番号が近く・時刻が近い）に分け、確認ページに並べる前後の写真を付ける。"""
    byn = _index(shots_)
    by_camera = collections.defaultdict(list)
    for c in candidates:
        by_camera[c.shot.camera].append(c)
    out = []
    for camera in sorted(by_camera):
        runs = []
        for c in sorted(by_camera[camera], key=lambda c: (c.shot.number, c.shot.taken, c.shot.id)):
            last = runs[-1][-1] if runs else None
            if (last and c.shot.number - last.shot.number <= GROUP_NUMBER_GAP
                    and _close(c.shot, last.shot)):
                runs[-1].append(c)
            else:
                runs.append([c])
        for run in runs:
            lo = min(c.shot.number for c in run)
            hi = max(c.shot.number for c in run)
            near = [u for k in range(lo - GROUP_PAD, hi + GROUP_PAD + 1)
                    for u in byn[camera].get(k, [])
                    if any(_close(u, c.shot) for c in run)]
            near.sort(key=lambda u: (u.number, u.taken, u.id))
            key = "%s|%04d-%04d|%s" % (camera, lo, hi, run[0].fixed.astimezone(timeutil.JST).date().isoformat())
            out.append(Group(key, camera, [c.shot.id for c in run], [u.id for u in near]))
    return out


PROGRESS_EVERY = 500


class ApplyResult:
    """`apply_fix` の結果。written / already / changed は id、failed は (id, 理由)。"""

    def __init__(self):
        self.written = []
        self.already = []
        self.changed = []
        self.failed = []
        self.auth = False


def _stderr_progress(done, total):
    print("書いています: %d/%d" % (done, total), file=sys.stderr, flush=True)


def _instant(value):
    """日時文字列の瞬間。読めない・無い・オフセットが無いときは None。"""
    try:
        return timeutil.parse_aware(value) if value else None
    except ValueError:
        return None


def apply_fix(c, data, ids, progress=_stderr_progress):
    """ids を 1 件ずつ、いまの撮影時刻が scan のときのままなら 9 時間戻して書く。

    比べるのは文字列でなく瞬間。いまの値が保存の taken と同じなら PUT して written、
    fixed と同じなら書かずに already、それ以外（読めない・無いを含む）は scan の後に変わったとみて changed。
    written / already の id はその場で data["written"] に足す（保存は呼び出し側）。
    API の失敗は failed に入れて続け、401 は auth を立てて止める。
    """
    result = ApplyResult()
    total = len(ids)
    for n, i in enumerate(ids, 1):
        row = data["assets"][i]
        try:
            got = library.get_asset(c, i)
            now = _instant(((got or {}).get("exifInfo") or {}).get("dateTimeOriginal"))
            taken = timeutil.parse_aware(row["taken"])
            if now is not None and now == taken:
                c.request("PUT", "/assets/%s" % i,
                          {"dateTimeOriginal": timeutil.iso_jst(taken - datetime.timedelta(minutes=SHIFT_MINUTES))})
                result.written.append(i)
                data.setdefault("written", []).append(i)
            elif now is not None and now == timeutil.parse_aware(row["fixed"]):
                result.already.append(i)
                data.setdefault("written", []).append(i)
            else:
                result.changed.append(i)
        except client.AuthError:
            result.auth = True
            break
        except client.TransportError as e:
            result.failed.append((i, "接続: %s" % e))
        except client.ApiError as e:
            result.failed.append((i, "HTTP %d: %s" % (e.status, e)))
        if total > PROGRESS_EVERY and n % PROGRESS_EVERY == 0:
            progress(n, total)
    return result
