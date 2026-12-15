from beatcut.cutter import default_name, place_by_hash


def test_default_name_lists_settings():
    assert default_name("曲", ["6-44", "70-89"]) == "曲_削除6-44_70-89"
    assert default_name("曲", [], search=False) == "曲_無音削除_探索なし"
    assert default_name("曲", ["1-2"], mute=["guitar:3-4"], trim=False, xfade_ms=40) == "曲_削除1-2_guitar3-4抜き_無音残し_xfade40ms"


def test_place_by_hash_same_content_reuses_path(tmp_path):
    src = tmp_path / "a.wav"
    src.write_bytes(b"abc")
    d = tmp_path / "out"
    p1, w1 = place_by_hash(src, d, "曲")
    p2, w2 = place_by_hash(src, d, "曲")
    assert w1 is True and w2 is False and p1 == p2


def test_place_by_hash_different_content_gets_other_name(tmp_path):
    a = tmp_path / "a.wav"
    a.write_bytes(b"abc")
    b = tmp_path / "b.wav"
    b.write_bytes(b"abd")
    d = tmp_path / "out"
    p1, _ = place_by_hash(a, d, "曲")
    p2, w = place_by_hash(b, d, "曲")
    assert w is True and p1 != p2
    assert len(p1.stem.rsplit("_", 1)[1]) == 8
