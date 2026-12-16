"""`fix-offset` の判定結果と持ち主の判断（外す・確認済み・書き済み）の保存。"""

import datetime
import json
import os
import tempfile
from pathlib import Path

import offset
import session
import timeutil

VERSION = 1


def path():
    return session.state_dir() / "fix-offset.json"


def load():
    """保存した内容。無ければ None。"""
    try:
        with open(path(), encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return None


def save(data):
    """ディレクトリ 0700・ファイル 0600 で、一時ファイルから置き換えて書く。"""
    target = path()
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(target.parent, 0o700)
    fd, tmp = tempfile.mkstemp(dir=str(target.parent), prefix=".fix-offset-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=1)
        os.chmod(tmp, 0o600)
        os.replace(tmp, target)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def _asset(s, candidate):
    row = {"name": s.name, "camera": s.camera, "number": s.number,
           "taken": s.taken.astimezone(datetime.timezone.utc).isoformat(), "candidate": candidate is not None}
    if candidate is not None:
        row["fixed"] = candidate.fixed.astimezone(timeutil.JST).isoformat()
        row["diffHours"] = candidate.diff_hours
    return row


def build(shots, candidates, groups, previous):
    """今回の判定から保存する内容を作る。前回の判断のうち今回も有効なものを引き継ぐ。"""
    previous = previous or {}
    by_id = {s.id: s for s in shots}
    cand_by_id = {c.shot.id: c for c in candidates}
    wanted = set(cand_by_id)
    for g in groups:
        wanted.update(g.neighbor_ids)
    assets = {i: _asset(by_id[i], cand_by_id.get(i)) for i in sorted(wanted) if i in by_id}
    old_ids = {g["key"]: g["candidateIds"] for g in previous.get("groups") or []}
    return {
        "version": VERSION,
        "scannedAt": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
        "shiftMinutes": offset.SHIFT_MINUTES,
        "assets": assets,
        "groups": [{"key": g.key, "camera": g.camera, "candidateIds": list(g.candidate_ids),
                    "neighborIds": list(g.neighbor_ids)} for g in groups],
        "excluded": [i for i in previous.get("excluded") or [] if i in cand_by_id],
        "confirmed": [g.key for g in groups
                      if g.key in (previous.get("confirmed") or []) and old_ids.get(g.key) == list(g.candidate_ids)],
        "written": list(previous.get("written") or []),
    }


def targets(data):
    """確認済みのまとまりの候補のうち、外していない・書いていない id。まとまり順・番号順。"""
    skip = set(data.get("excluded") or []) | set(data.get("written") or [])
    confirmed = set(data.get("confirmed") or [])
    return [i for g in data.get("groups") or [] if g["key"] in confirmed
            for i in g["candidateIds"] if i not in skip]
