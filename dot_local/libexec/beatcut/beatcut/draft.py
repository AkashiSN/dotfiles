"""下書きの計算: おおまかな範囲（セクションの切り替え）と各つなぎ目の試したカット位置から、実際に切る範囲を決める.

どれも入出力を持たない純粋関数で、引数を書き換えず新しい値を返す。
つなぎ目の鍵は、おおまかな範囲を cutter._num で書いた "12-20" の形。
"""

from .cutter import _num, _parse_ranges

_EPS = 1e-6


def range_key(a: float, b: float) -> str:
    """範囲 a-b の鍵（"12-20"、"20.125-24"）."""
    return f"{_num(float(a))}-{_num(float(b))}"


def _is_joint(a: float, b: float, last_bar: float) -> bool:
    """範囲 a-b がつなぎ目になるか（0 から始まる頭の切り取りと、最後の小節まで続く終わりの切り取りは違う）."""
    return a > 0 and b < last_bar


def interior_keys(remove: list[str], last_bar: int) -> list[str]:
    """接する範囲をまとめたうち、頭にも終わりにもかからない（つなぎ目になる）範囲の鍵."""
    return [range_key(a, b) for a, b in _parse_ranges(remove) if _is_joint(a, b, last_bar)]


def actual_remove(remove: list[str], trials: dict, last_bar: int) -> list[str]:
    """つなぎ目になる範囲を、その鍵の 1 位の組 "from-to" に置き換えた範囲の並び（履歴が空ならそのまま）."""
    out = []
    for a, b in _parse_ranges(remove):
        lst = trials.get(range_key(a, b)) if _is_joint(a, b, last_bar) else None
        if lst:
            a, b = lst[0]["from"], lst[0]["to"]
        out.append(range_key(a, b))
    return out


def _same(t: dict, frm: float, to: float) -> bool:
    return abs(t["from"] - frm) < _EPS and abs(t["to"] - to) < _EPS


def add_trial(lst: list[dict], frm: float, to: float, *, memo: str = "", auto: bool = False,
              added: float = 0.0) -> list[dict]:
    """同じ組が無ければ末尾に足した新しい履歴を返す."""
    if any(_same(t, frm, to) for t in lst):
        return list(lst)
    return [*lst, dict(**{"from": frm, "to": to}, memo=memo, auto=auto, added=added)]


def promote_trial(lst: list[dict], frm: float, to: float) -> list[dict]:
    """その組を先頭へ動かした新しい履歴を返す（無ければ足して先頭へ）."""
    hit = [t for t in lst if _same(t, frm, to)]
    entry = hit[0] if hit else {"from": frm, "to": to, "memo": "", "auto": False, "added": 0.0}
    return [entry, *(t for t in lst if not _same(t, frm, to))]


def clean_trials(lst) -> list[dict]:
    """履歴の形を確かめて正規化する（from < to の数、memo は文字列、auto は真偽、added は数で無ければ 0.0）。違えば ValueError."""
    if not isinstance(lst, list):
        raise ValueError("試したカット位置は配列で渡してください")
    out = []
    for t in lst:
        if not isinstance(t, dict):
            raise ValueError("試したカット位置はオブジェクトで渡してください")
        frm, to = t.get("from"), t.get("to")
        if isinstance(frm, bool) or isinstance(to, bool) or not isinstance(frm, (int, float)) \
                or not isinstance(to, (int, float)):
            raise ValueError("from / to は数で指定してください")
        if not frm < to:
            raise ValueError(f"from が to より後ろです: {frm} {to}")
        memo = t.get("memo", "")
        if not isinstance(memo, str):
            raise ValueError("memo は文字列で指定してください")
        added = t.get("added", 0.0)
        added = float(added) if isinstance(added, (int, float)) and not isinstance(added, bool) else 0.0
        out.append({"from": float(frm), "to": float(to), "memo": memo, "auto": bool(t.get("auto", False)),
                    "added": added})
    return out


def restore(info: dict, last_bar: int) -> tuple[list[str], dict[str, tuple[float, float]]]:
    """書き出した曲の記録から（おおまかな範囲の並び, 鍵 → 組）を取り出す.

    記録に pairs があればそれを使い、無ければ joins の bar_from / bar_to を鍵にも組にもする。
    頭と終わりの範囲は記録の remove から取る。
    """
    pairs = {}
    if info.get("pairs"):
        for p in info["pairs"]:
            pairs[p["key"]] = (p["from"], p["to"])
    else:
        for j in info.get("joins", []):
            pairs[range_key(j["bar_from"], j["bar_to"])] = (j["bar_from"], j["bar_to"])
    edges = [(a, b) for a, b in _parse_ranges(info.get("remove", [])) if not _is_joint(a, b, last_bar)]
    spans = edges + [tuple(float(x) for x in k.split("-")) for k in pairs]
    rough = [range_key(a, b) for a, b in sorted(spans)]
    return rough, pairs
