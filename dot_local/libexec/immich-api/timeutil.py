"""期間・日時の扱い。"""

import datetime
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


JST = datetime.timezone(datetime.timedelta(hours=9), "JST")


def parse_shift(text):
    """`+1h30m` / `-90` / `-2h` を分にする。単位の無い数は分。読めなければ ValueError。"""
    m = re.fullmatch(r"([+-]?)(?:(\d+)|(?:(\d+)d)?(?:(\d+)h)?(?:(\d+)m)?)", text.strip())
    if not m or not any(g is not None for g in m.groups()[1:]):
        raise ValueError("ずらし幅を読めません: %r（+1h30m / -90 / -2h。単位なしは分）" % text)
    _, bare, d, h, mi = m.groups()
    minutes = int(bare) if bare is not None else int(d or 0) * 1440 + int(h or 0) * 60 + int(mi or 0)
    return -minutes if m.group(1) == "-" else minutes


def parse_aware(text):
    """ISO 8601 の日時を読む。オフセット（`+09:00` / `Z`）が無ければ ValueError。"""
    try:
        dt = datetime.datetime.fromisoformat(text.strip())
    except ValueError:
        raise ValueError("日時を読めません: %r（例 2019-08-12T14:03:00+09:00）" % text) from None
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("日時にオフセットがありません: %r（+09:00 や Z を付けてください）" % text)
    return dt


def to_jst_str(dt):
    """表示用の `2019-08-12 14:03:00 JST`。"""
    return dt.astimezone(JST).strftime("%Y-%m-%d %H:%M:%S JST")


def iso_jst(dt):
    """Immich へ書く `2019-08-12T14:03:00.000+09:00`。"""
    local = dt.astimezone(JST)
    return local.strftime("%Y-%m-%dT%H:%M:%S.") + "%03d+09:00" % (local.microsecond // 1000)


def iso_keep(dt):
    """Immich へ書く値を、dt 自身のオフセットのまま `2019-08-12T23:00:00.000+02:00` にする。"""
    return dt.isoformat(timespec="milliseconds")
