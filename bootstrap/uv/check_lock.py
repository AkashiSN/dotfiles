"""bootstrap/uv/<tool>/ の requirements.txt（lockfile）が、パッケージの依存条件を満たすか確かめる。

  python3 -I bootstrap/uv/check_lock.py    全ツールを調べる。1 つでも食い違えば非 0

共有ストアへの導入（uv pip sync）は lockfile をそのまま入れ、版どうしの条件を確かめない。
そこで、lockfile の版を制約にして requirements.in を解決し直す。
  - 条件に合わない版があれば、uv が解決に失敗する
  - 足りない・余っている版があれば、解決の結果と lockfile の差に出る
メタデータだけを読み、パッケージのインストールもビルドもしない。--universal なので、
どの OS で実行しても mac と Linux の両方を確かめる。公開からの日数の判定（--exclude-newer）は
lockfile を作るときのものなので、ここではかけない。
"""

import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from lib import normalize

HERE = os.path.dirname(os.path.abspath(__file__))
PIN = re.compile(r"^([A-Za-z0-9][\w.-]*)==([^\s;\\]+)", re.MULTILINE)


def pins(text: str) -> set:
    return {(normalize(name), version) for name, version in PIN.findall(text)}


def diff_pins(lock: str, resolved: str) -> list:
    want, have = pins(resolved), pins(lock)
    return [f"lockfile に無い: {n}=={v}" for n, v in sorted(want - have)] + [
        f"lockfile に余っている: {n}=={v}" for n, v in sorted(have - want)
    ]


def check(tool_dir: str, python_version: str, run=subprocess.run) -> list:
    """食い違いを文字列のリストで返す（空なら問題なし）。"""
    with open(os.path.join(tool_dir, "requirements.txt"), encoding="utf-8") as f:
        lock = f.read()
    if not pins(lock):
        return ["requirements.txt に版の固定が 1 つも無い"]
    r = run(
        [
            "uv", "pip", "compile", "--quiet", "--universal", "--no-build", "--no-header", "--no-annotate",
            f"--python-version={python_version}", "--constraints=requirements.txt", "requirements.in",
        ],
        cwd=tool_dir, capture_output=True, text=True,
    )  # fmt: skip
    if r.returncode != 0:
        return [r.stderr.strip() or f"uv が {r.returncode} で終了"]
    return diff_pins(lock, r.stdout)


def main() -> int:
    with open(os.path.join(HERE, "../../dot_config/uv/dot_python-version"), encoding="utf-8") as f:
        python_version = f.read().strip()
    tools = sorted(d for d in os.listdir(HERE) if os.path.isfile(os.path.join(HERE, d, "requirements.in")))
    if not tools:
        print("調べる lockfile が無い", file=sys.stderr)
        return 1
    failed = False
    for tool in tools:
        errors = check(os.path.join(HERE, tool), python_version)
        print(f"{'NG' if errors else 'ok'}: bootstrap/uv/{tool}/requirements.txt", flush=True)
        for e in errors:
            print(e)
        failed = failed or bool(errors)
    if failed:
        print("lockfile を作り直す（bootstrap/uv/README.md。Renovate の PR なら本文の rebase/retry にチェックを入れる）")
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
