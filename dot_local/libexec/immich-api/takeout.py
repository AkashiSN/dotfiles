"""NAS 上で Google Takeout の索引を作らせ、結果を回収して手元の索引にする。"""

import datetime
import json
import os
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import takeout_index  # noqa: E402
import client  # noqa: E402
import library  # noqa: E402
import timeutil  # noqa: E402
from session import state_dir  # noqa: E402

REMOTE_DIR = '"$HOME"/.cache/immich-api-takeout'
REMOTE_OUT = REMOTE_DIR + "/out"
INDEX_NAME = "takeout-index.jsonl"
LOG_TAIL_LINES = 20
EXAMPLE_LIMIT = 10


# ssh 先のシェルが rc ファイルやバナーで標準出力へ余計な行を混ぜても、
# 本体だけを取り出せるよう、結果をこの 2 行で挟んで返させる。
BEGIN = "@@immich-api-takeout-begin@@"
END = "@@immich-api-takeout-end@@"


class SshError(Exception):
    pass


def default_ssh(host):
    def run(args, stdin=None):
        # BatchMode で対話に止まらず、"--" で先頭が "-" のホスト名をオプションと取り違えない
        return subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "--", host] + list(args), input=stdin, capture_output=True
        )

    return run


def _remote(ssh, command, stdin=None, marked=False):
    """リモートでコマンドを 1 本走らせる。失敗は SshError。

    marked なら command の標準出力だけを BEGIN と END の間から取り出して返す。
    """
    if marked:
        command = "echo %s; %s; rc=$?; echo; echo %s; exit $rc" % (BEGIN, command, END)
    try:
        r = ssh([command], stdin)
    except OSError as e:
        raise SshError("ssh を実行できません: %s" % e)
    if r.returncode != 0:
        raise SshError(r.stderr.decode("utf-8", "replace").strip() or "ssh が失敗しました (exit %d)" % r.returncode)
    text = r.stdout.decode("utf-8", "replace")
    if not marked:
        return text
    lines = text.splitlines()
    try:
        begin = lines.index(BEGIN)
        end = len(lines) - 1 - lines[::-1].index(END)
    except ValueError:
        raise SshError("応答の形が想定と違います（途中で切れた可能性があります）")
    if end < begin:
        raise SshError("応答の形が想定と違います")
    return "\n".join(lines[begin + 1 : end])


INDEX_SCRIPT = Path(__file__).resolve().parent / "takeout_index.py"


def _upload(ssh, script):
    _remote(ssh, "mkdir -p %s && cat > %s/takeout_index.py" % (REMOTE_OUT, REMOTE_DIR), script)


def _is_running(ssh):
    # pid が再利用されても別のプロセスを走行中と見なさないよう、cmdline も確かめる
    cmd = (
        'p=$(cat {d}/pid 2>/dev/null); if [ -n "$p" ] && kill -0 "$p" 2>/dev/null '
        "&& tr '\\0' ' ' < /proc/$p/cmdline 2>/dev/null | grep -q takeout_index; then echo running; else echo stopped; fi"
    ).format(d=REMOTE_DIR)
    return "running" in _remote(ssh, cmd, marked=True).split()


def _list(ssh, directory):
    return [n for n in _remote(ssh, "ls -1 -- %s 2>/dev/null; true" % directory, marked=True).split("\n") if n]


def _show_progress(ssh):
    try:
        p = json.loads(_remote(ssh, "cat %s/progress.json" % REMOTE_OUT, marked=True))
    except (SshError, ValueError):
        print("実行中です。進捗はまだ書かれていません。")
        return
    total = p.get("bytesTotal") or 0
    pct = 100.0 * p.get("bytesRead", 0) / total if total else 0.0
    print("実行中です: current=%s  %.1f%% (%d / %d バイト)  完了 %d 本" % (p.get("current") or "-", pct, p.get("bytesRead", 0), total, len(p.get("done", []))))


def _fetch_jsonl(ssh, name):
    rows = []
    for line in _remote(ssh, "cat -- %s/%s" % (REMOTE_OUT, shlex.quote(name)), marked=True).splitlines():
        if line.strip():
            rows.append(json.loads(line))
    return rows


def _write_index(index):
    d = state_dir()
    d.mkdir(parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".takeout-index.")  # mkstemp は 0600 で作る
    try:
        with os.fdopen(fd, "w") as f:
            for sha1, v in index.items():
                f.write(json.dumps({"sha1": sha1, "taken": v["taken"], "geo": v["geo"], "path": v["path"]}) + "\n")
        os.replace(tmp, d / INDEX_NAME)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    return d / INDEX_NAME


def _collect(ssh, names):
    media, meta = [], []
    for n in names:
        media += _fetch_jsonl(ssh, n + ".media.jsonl")
        meta += _fetch_jsonl(ssh, n + ".meta.jsonl")
    index, stats = takeout_index.join(media, meta)
    path = _write_index(index)
    print("索引を書きました: %s（%d 件）" % (path, len(index)))
    print("matched=%d unmatched=%d ambiguous=%d conflicts=%d" % (stats["matched"], stats["unmatched"], stats["ambiguous"], stats["conflicts"]))
    for ex in stats.get("unmatchedExamples", [])[:EXAMPLE_LIMIT]:
        print("  対応なし: " + ex.encode("utf-8", "replace").decode("utf-8"))


def _start(ssh, src):
    cmd = "nohup python3 {d}/takeout_index.py --src {s} --out {o} > {d}/log 2>&1 < /dev/null & echo $! > {d}/pid".format(
        d=REMOTE_DIR, s=shlex.quote(src), o=REMOTE_OUT
    )
    _remote(ssh, cmd)


def index_cmd(host, src, ssh=None):
    """状態を見て次の一歩（起動・進捗表示・回収）を 1 つ行う。"""
    ssh = ssh or default_ssh(host)
    try:
        script = INDEX_SCRIPT.read_bytes()
    except OSError as e:
        print("immich-api: NAS へ送る %s を読めません: %s" % (INDEX_SCRIPT, e), file=sys.stderr)
        return 1
    try:
        _upload(ssh, script)
        if _is_running(ssh):
            _show_progress(ssh)
            return 0
        parts = [n[:-4] for n in _list(ssh, shlex.quote(src)) if n.startswith("takeout-") and n.lower().endswith(".tgz")]
        if not parts:
            print("immich-api: %s に takeout-*.tgz がありません" % src, file=sys.stderr)
            return 1
        done = set(_list(ssh, REMOTE_OUT))
        if all(n + ".done" in done for n in parts):
            try:
                _collect(ssh, parts)
            except SshError:
                raise
            except Exception as e:  # 壊れた・途中で切れた jsonl など
                print("immich-api: NAS から回収したデータを読めませんでした: %s: %s" % (type(e).__name__, e), file=sys.stderr)
                return 1
            return 0
        log = _remote(ssh, "tail -n %d %s/log 2>/dev/null; true" % (LOG_TAIL_LINES, REMOTE_DIR), marked=True).strip()
        if log:
            print("前回のログ（末尾）:\n" + log)
        _start(ssh, src)
    except SshError as e:
        print("immich-api: ssh に失敗しました: %s" % e, file=sys.stderr)
        return 1
    print("NAS で索引づくりを始めました。数時間かかります。もう一度 `immich-api takeout index` で進捗を見られます。")
    return 0


def load_index(path=None):
    """takeout-index.jsonl を sha1 → {"taken","geo","path"} で返す。無ければ None。"""
    path = Path(path) if path else state_dir() / INDEX_NAME
    if not path.exists():
        return None
    index = {}
    with open(path, encoding="utf-8") as f:
        for line in f:
            if line.strip():
                r = json.loads(line)
                index[r["sha1"]] = {"taken": r["taken"], "geo": r["geo"], "path": r["path"]}
    return index


def fix_plan(assets, index, min_diff_s, dates, geo):
    """索引に checksum がある資産ごとに、直す日時と位置の組を作る。

    日時は今の撮影瞬間と索引の taken が min_diff_s 以上ずれているとき（今が読めないときも）。
    索引の taken が None（`.json` に使える日時が無い）なら日時は直さない。
    位置は Immich に位置が無く、索引に位置があるときだけで、既にある位置は上書きしない。
    exifInfo が無い資産は位置の有無が分からないので、位置を入れない。
    """
    plan = []
    for a in assets:
        hit = index.get(a.get("checksum"))
        if hit is None:
            continue
        entry = {"id": a["id"]}
        if dates and hit["taken"] is not None:
            taken = datetime.datetime.fromtimestamp(hit["taken"], datetime.timezone.utc)
            now = library.current_instant(a)
            if now is None:
                entry["dateTimeOriginal"] = timeutil.iso_jst(taken)
            else:
                diff = abs(int((now - taken).total_seconds()))
                if diff >= min_diff_s:
                    entry["dateTimeOriginal"] = timeutil.iso_jst(taken)
                    entry["diff_s"] = diff
        exif = a.get("exifInfo")
        if geo and hit["geo"] is not None and isinstance(exif, dict) and exif.get("latitude") is None:
            entry["latitude"], entry["longitude"] = hit["geo"][0], hit["geo"][1]
        if len(entry) > 1:
            plan.append(entry)
    return plan


def partner_dates(plan, stack_partners):
    """日時を変える資産のスタックの仲間へ送る日時を {仲間の id: {"dateTimeOriginal", "from"}} で返す。

    from は日時を写す元の資産の id。計画の項目が自分の日時を持つ仲間は除く（その項目で書く）。
    """
    own = {e["id"] for e in plan if "dateTimeOriginal" in e}
    out = {}
    for e in plan:
        if "dateTimeOriginal" not in e:
            continue
        for pid in stack_partners.get(e["id"], []):
            if pid not in own and pid not in out:
                out[pid] = {"dateTimeOriginal": e["dateTimeOriginal"], "from": e["id"]}
    return out


def apply_fix(c, plan, stack_partners):
    """計画を 1 件ずつ PATCH /assets/{id} で書く。(成功数, 失敗数) を返す。401 は呼び出し側へ上げる。

    日時を変える資産のスタックの仲間には同じ日時を書く。仲間が計画に位置だけの項目を
    持つなら、その項目の更新に日時を足し、1 つの資産への書き込みは 1 回に保つ。
    """
    bodies = {e["id"]: {k: v for k, v in e.items() if k not in ("id", "diff_s")} for e in plan}
    for pid, p in partner_dates(plan, stack_partners).items():
        bodies.setdefault(pid, {})["dateTimeOriginal"] = p["dateTimeOriginal"]
    ok = bad = 0
    for aid, body in bodies.items():
        try:
            c.request("PATCH", "/assets/%s" % aid, body)
            ok += 1
        except client.AuthError:
            raise
        except (client.ApiError, client.TransportError) as e:
            print("immich-api: %s を書けません: %s" % (aid, e), file=sys.stderr)
            bad += 1
    return ok, bad
