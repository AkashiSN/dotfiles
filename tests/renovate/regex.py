"""renovate.json の customManagers の matchStrings を対象ファイルへ当て、拾われる依存を確かめる。
npm / pip-compile manager は対象のファイルと、lockfile のヘッダが Renovate の読める形かを確かめる。

Renovate の正規表現は JS 風なので、Python の re へ渡す前に名前付きグループを
`(?<name>...)` から `(?P<name>...)` へ直す（`(?<=` / `(?<!` の後読みはそのまま）。
"""

import json
import re
import sys
from pathlib import Path

repo = Path(sys.argv[1])
conf = json.loads((repo / ".github/renovate.json").read_text())


def js_to_py(rx):
    return re.sub(r"\(\?<(?![=!])", "(?P<", rx)


def scan(desc_key):
    """description に desc_key を含む manager を適用し、{(depName, currentValue, digest)} を返す。"""
    mgrs = [m for m in conf["customManagers"] if desc_key in m.get("description", "")]
    assert len(mgrs) == 1, f"manager {desc_key!r} が {len(mgrs)} 個"
    m = mgrs[0]
    found = set()
    for f in sorted(repo.rglob("*")):
        rel = f.relative_to(repo).as_posix()
        if not f.is_file() or rel.startswith((".git/", ".superpowers/")):
            continue
        if not any(re.search(js_to_py(p.strip("/")), rel) for p in m["managerFilePatterns"]):
            continue
        text = f.read_text()
        for ms in m["matchStrings"]:
            for hit in re.finditer(js_to_py(ms), text):
                g = hit.groupdict()
                found.add(
                    (
                        g.get("depName") or m.get("depNameTemplate"),
                        g.get("currentValue"),
                        g.get("currentDigest"),
                    )
                )
    return found


def read_var(rel, var):
    return re.search(rf'^{var}="([^"]+)"', (repo / rel).read_text(), re.M).group(1)


def read_pin(rel, regex):
    return re.search(regex, (repo / rel).read_text(), re.M).group(1)


failed = 0


def check(name, got, want):
    global failed
    ok = want <= got and got
    print(("PASS" if ok else "FAIL") + f": {name}")
    if not ok:
        failed += 1
        print(f"  expected (subset): {sorted(want, key=str)}\n  actual: {sorted(got, key=str)}")


def files_matching(patterns):
    out = set()
    for f in sorted(repo.rglob("*")):
        rel = f.relative_to(repo).as_posix()
        if not f.is_file() or rel.startswith((".git/", ".superpowers/")):
            continue
        if any(re.search(js_to_py(p.strip("/")), rel) for p in patterns):
            out.add(rel)
    return out


# npm / pip-compile manager は共有ストアの lockfile だけを対象にする
check(
    "npm manager: bootstrap/npm/package.json",
    files_matching(conf["npm"]["managerFilePatterns"]),
    {"bootstrap/npm/package.json"},
)
uv_locks = {p.relative_to(repo).as_posix() for p in (repo / "bootstrap/uv").glob("*/requirements.txt")}
check("pip-compile manager: bootstrap/uv/<tool>/requirements.txt", files_matching(conf["pip-compile"]["managerFilePatterns"]), uv_locks)
if files_matching(conf["pip-compile"]["managerFilePatterns"]) != uv_locks:
    failed += 1
    print("FAIL: pip-compile manager が lockfile 以外を拾う")

# 既定で有効な pip_requirements も requirements.txt を拾い、推移的な依存まで個別に上げるので止めておく
ok = conf.get("pip_requirements", {}).get("enabled") is False
print(("PASS" if ok else "FAIL") + ": pip_requirements manager は無効")
failed += not ok

# lockfile のヘッダは Renovate が読み直せる形にする（値は --<名前>=<値>、Renovate が知っているオプションだけ）
UV_FLAGS = {"--universal", "--generate-hashes", "--no-strip-extras", "--all-extras", "--emit-index-url"}
UV_WITH_VALUE = {"--python-version", "--exclude-newer", "--output-file"}
for lock in sorted(uv_locks):
    lines = (repo / lock).read_text().splitlines()
    cmd = lines[1].lstrip("#").split() if len(lines) > 1 else []
    bad = []
    if cmd[:3] != ["uv", "pip", "compile"] or "requirements.in" not in cmd:
        bad.append("uv pip compile ... requirements.in の形でない")
    for a in cmd[3:]:
        if a == "requirements.in":
            continue
        name = a.split("=", 1)[0]
        if name in UV_FLAGS and "=" not in a:
            continue
        if name in UV_WITH_VALUE and "=" in a:
            continue
        bad.append(a)
    if "--output-file=requirements.txt" not in cmd or "--generate-hashes" not in cmd:
        bad.append("--output-file=requirements.txt と --generate-hashes が要る")
    py = (repo / "dot_config/uv/dot_python-version").read_text().strip()
    if f"--python-version={py}" not in cmd:
        bad.append(f"--python-version={py}（dot_python-version）と揃っていない")
    print(("FAIL" if bad else "PASS") + f": {lock} のヘッダ" + (f": {bad}" if bad else ""))
    failed += bool(bad)

# Renovate が版を選ぶときに待つ日数は、lockfile の --exclude-newer=P<n>D と揃える
# （短いと、uv が使えない版を選んで lockfile の再生成に失敗する）
ages = {
    r["minimumReleaseAge"]
    for r in conf["packageRules"]
    if r.get("matchManagers") == ["pip-compile"] and "minimumReleaseAge" in r
}
for lock in sorted(uv_locks):
    days = re.search(r"--exclude-newer=P(\d+)D\b", (repo / lock).read_text())
    want = {f"{days.group(1)} days"} if days else None
    ok = ages == want
    print(("PASS" if ok else "FAIL") + f": {lock} の --exclude-newer と minimumReleaseAge")
    if not ok:
        failed += 1
        print(f"  expected: {want}\n  actual: {ages}")

check(
    "RUST_VERSION",
    scan("Rust の toolchain"),
    {("rust-lang/rust", read_var("bootstrap/25-shared-rust.sh", "RUST_VERSION"), None)},
)

check(
    "AGMSG_VERSION / AGMSG_COMMIT",
    scan("agmsg"),
    {
        (
            "fujibee/agmsg",
            read_var("bootstrap/22-shared-agmsg.sh", "AGMSG_VERSION"),
            read_var("bootstrap/22-shared-agmsg.sh", "AGMSG_COMMIT"),
        )
    },
)

kiro = scan("Kiro CLI")
check(
    "Kiro: aqua.yaml の kiro.dev/kiro-cli",
    kiro,
    {("kiro.dev/kiro-cli", read_pin("dot_config/aquaproj-aqua/aqua.yaml", r"name: kiro\.dev/kiro-cli@(\S+)"), None)},
)

if failed:
    sys.exit(1)
