"""bootstrap/24-shared-uv.sh が使う、uv のツールの venv まわりの小道具。

  python3 -I lib.py name <requirements.in>     トップレベルのパッケージの正規化名を出す
  python3 -I lib.py console-scripts <venv> <requirements.in>   そのツールのコマンド名を 1 行 1 つ出す

コマンドは、requirements.in に書いたトップレベルのパッケージの console_scripts だけ
（依存が持つ f2py などは出さない）。
"""

import glob
import importlib.metadata
import os
import re
import sys


def normalize(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def top_level(requirements_in: str) -> str:
    for line in requirements_in.splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            return normalize(re.split(r"[\[=<>!~;\s]", line, maxsplit=1)[0])
    raise ValueError("requirements.in にパッケージが無い")


def console_scripts(site_dirs: list, dist: str) -> list:
    for d in importlib.metadata.distributions(path=site_dirs):
        if normalize(d.metadata["Name"]) == normalize(dist):
            return sorted(e.name for e in d.entry_points if e.group == "console_scripts")
    raise LookupError(f"{dist} が {site_dirs} に無い")


def main(argv: list) -> None:
    cmd = argv[1]
    if cmd == "name":
        with open(argv[2], encoding="utf-8") as f:
            print(top_level(f.read()))
    elif cmd == "console-scripts":
        with open(argv[3], encoding="utf-8") as f:
            dist = top_level(f.read())
        sites = glob.glob(os.path.join(argv[2], "lib", "python*", "site-packages"))
        print("\n".join(console_scripts(sites, dist)))
    else:
        sys.exit(f"unknown command: {cmd}")


if __name__ == "__main__":
    main(sys.argv)
