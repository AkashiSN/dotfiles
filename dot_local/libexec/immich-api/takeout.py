"""NAS 上で Google Takeout の索引を作らせ、結果を回収して手元の索引にする。"""

import json
import os
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import takeout_index  # noqa: E402
from session import state_dir  # noqa: E402

REMOTE_DIR = '"$HOME"/.cache/immich-api-takeout'
REMOTE_OUT = REMOTE_DIR + "/out"
INDEX_NAME = "takeout-index.jsonl"
LOG_TAIL_LINES = 20
EXAMPLE_LIMIT = 10


class SshError(Exception):
    pass


def default_ssh(host):
    def run(args, stdin=None):
        return subprocess.run(["ssh", host] + list(args), input=stdin, capture_output=True)

    return run


def _remote(ssh, command, stdin=None):
    """リモートでコマンドを 1 本走らせ、標準出力を文字列で返す。失敗は SshError。"""
    r = ssh([command], stdin)
    if r.returncode != 0:
        raise SshError(r.stderr.decode("utf-8", "replace").strip() or "ssh が失敗しました (exit %d)" % r.returncode)
    return r.stdout.decode("utf-8", "replace")


def _upload(ssh):
    script = (Path(__file__).resolve().parent / "takeout_index.py").read_bytes()
    _remote(ssh, "mkdir -p %s && cat > %s/takeout_index.py" % (REMOTE_OUT, REMOTE_DIR), script)


def _is_running(ssh):
    cmd = 'if [ -f {d}/pid ] && kill -0 "$(cat {d}/pid)" 2>/dev/null; then echo running; else echo stopped; fi'.format(d=REMOTE_DIR)
    return _remote(ssh, cmd).strip() == "running"


def _list(ssh, directory):
    return [n for n in _remote(ssh, "ls -1 -- %s 2>/dev/null; true" % directory).split("\n") if n]


def _show_progress(ssh):
    try:
        p = json.loads(_remote(ssh, "cat %s/progress.json" % REMOTE_OUT))
    except (SshError, ValueError):
        print("実行中です。進捗はまだ書かれていません。")
        return
    total = p.get("bytesTotal") or 0
    pct = 100.0 * p.get("bytesRead", 0) / total if total else 0.0
    print("実行中です: current=%s  %.1f%% (%d / %d バイト)  完了 %d 本" % (p.get("current") or "-", pct, p.get("bytesRead", 0), total, len(p.get("done", []))))


def _fetch_jsonl(ssh, name):
    rows = []
    for line in _remote(ssh, "cat -- %s/%s" % (REMOTE_OUT, shlex.quote(name))).splitlines():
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
    cmd = "cd {d} && nohup python3 {d}/takeout_index.py --src {s} --out {o} > {d}/log 2>&1 < /dev/null & echo $! > {d}/pid".format(
        d=REMOTE_DIR, s=shlex.quote(src), o=REMOTE_OUT
    )
    _remote(ssh, cmd)


def index_cmd(host, src, ssh=None):
    """状態を見て次の一歩（起動・進捗表示・回収）を 1 つ行う。"""
    ssh = ssh or default_ssh(host)
    try:
        _upload(ssh)
        if _is_running(ssh):
            _show_progress(ssh)
            return 0
        parts = [n[:-4] for n in _list(ssh, shlex.quote(src)) if n.startswith("takeout-") and n.lower().endswith(".tgz")]
        if not parts:
            print("immich-api: %s に takeout-*.tgz がありません" % src, file=sys.stderr)
            return 1
        done = set(_list(ssh, REMOTE_OUT))
        if all(n + ".done" in done for n in parts):
            _collect(ssh, parts)
            return 0
        log = _remote(ssh, "tail -n %d %s/log 2>/dev/null; true" % (LOG_TAIL_LINES, REMOTE_DIR)).strip()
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
