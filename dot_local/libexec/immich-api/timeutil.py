"""期間・日時の扱い。"""

import re

_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}


def parse_duration(text):
    """`30m` / `12h` / `7d` / 秒数を秒にする。読めない・0 以下は ValueError。"""
    m = re.fullmatch(r"(\d+)([smhd]?)", text.strip())
    if not m:
        raise ValueError("期間を読めません: %r（30m / 12h / 7d / 秒数）" % text)
    seconds = int(m.group(1)) * _UNITS[m.group(2) or "s"]
    if seconds <= 0:
        raise ValueError("期間は 1 秒以上にしてください: %r" % text)
    return seconds
