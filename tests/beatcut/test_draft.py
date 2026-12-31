import pytest

from beatcut import draft


def test_actual_remove_uses_first_trial():
    trials = {"12-20": [{"from": 12, "to": 20.125, "memo": "", "auto": False}, {"from": 12, "to": 20, "memo": "", "auto": True}]}
    assert draft.actual_remove(["12-20", "37-97"], trials, 124) == ["12-20.125", "37-97"]


def test_head_and_tail_ranges_have_no_join():
    assert draft.interior_keys(["0-4", "12-20", "121-124"], 124) == ["12-20"]
    assert draft.actual_remove(["0-4", "121-124"], {}, 124) == ["0-4", "121-124"]


def test_adjacent_ranges_merge_into_one_key():
    assert draft.interior_keys(["8-12", "12-16"], 124) == ["8-16"]


def test_range_key():
    assert draft.range_key(12.0, 20) == "12-20"
    assert draft.range_key(20.125, 24) == "20.125-24"


def test_add_trial_skips_same_pair_and_appends():
    lst = draft.add_trial([], 12, 20, auto=True)
    lst = draft.add_trial(lst, 12, 20.125)
    assert [(t["from"], t["to"]) for t in draft.add_trial(lst, 12, 20.1250000001)] == [(12, 20), (12, 20.125)]


def test_add_trial_does_not_mutate_input():
    lst = []
    draft.add_trial(lst, 12, 20)
    assert lst == []


def test_promote_trial_moves_to_top():
    lst = [{"from": 12, "to": 20, "memo": "", "auto": True}, {"from": 12, "to": 20.125, "memo": "x", "auto": False}]
    assert draft.promote_trial(lst, 12, 20.125)[0]["memo"] == "x"


def test_promote_trial_adds_missing_pair_on_top():
    out = draft.promote_trial([{"from": 12, "to": 20, "memo": "", "auto": True}], 12, 21)
    assert [(t["from"], t["to"]) for t in out] == [(12, 21), (12, 20)]


def test_clean_trials_rejects_reversed_pair():
    with pytest.raises(ValueError):
        draft.clean_trials([{"from": 20, "to": 12, "memo": "", "auto": False}])


def test_clean_trials_normalizes():
    out = draft.clean_trials([{"from": 12, "to": 20, "memo": "m"}])
    assert out == [{"from": 12.0, "to": 20.0, "memo": "m", "auto": False, "added": 0.0}]


def test_restore_from_old_cut_uses_actual_joins():
    info = {"remove": ["0-4", "12-20"], "joins": [{"bar_from": 11.0, "bar_to": 20.0}]}
    assert draft.restore(info, 124) == (["0-4", "11-20"], {"11-20": (11.0, 20.0)})


def test_restore_with_pairs_keeps_rough_key():
    info = {"remove": ["12-20.125"], "joins": [{"bar_from": 12.0, "bar_to": 20.125}], "pairs": [{"key": "12-20", "from": 12, "to": 20.125}]}
    assert draft.restore(info, 124) == (["12-20"], {"12-20": (12, 20.125)})
