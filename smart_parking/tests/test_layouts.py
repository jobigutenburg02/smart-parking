import json

import pytest

from ui import layouts

ZONE = [[0.2, 0.3], [0.7, 0.3], [0.8, 0.9], [0.1, 0.9]]


@pytest.fixture(autouse=True)
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(layouts, "STORE", tmp_path / "lane_layouts.json")
    return layouts.STORE


def test_unknown_clip_uses_the_default():
    assert layouts.load("a") == (layouts.DEFAULT_ZONE, layouts.DEFAULT_LINE)


def test_zone_is_kept_per_clip_and_entry_lane_keeps_the_line():
    layouts.save("a", ZONE, 0.6)
    layouts.save("a", [[0.25, 0.3], *ZONE[1:]], None)       # the entry lane sends no line
    assert layouts.load("a")[0][0] == (0.25, 0.3) and layouts.load("a")[1] == 0.6
    assert layouts.load("b")[0] == layouts.DEFAULT_ZONE
    assert layouts.for_lane("a", "Entry", "Toward bottom").line_y is None
    assert layouts.for_lane("a", "Exit", "Toward top").line_y == 0.6


def test_entry_lane_can_save_a_zone_that_excludes_the_hidden_line():
    small = [[0.1, 0.1], [0.3, 0.1], [0.3, 0.3], [0.1, 0.3]]
    layouts.save("a", small, None)
    assert layouts.load("a")[0] == tuple(map(tuple, small)) and 0.1 < layouts.load("a")[1] < 0.3
    layouts.save("a", layouts.DEFAULT_ZONE, None)           # back to the default zone
    assert layouts.load("a")[1] == pytest.approx(layouts.DEFAULT_LINE, abs=0.001)


@pytest.mark.parametrize("zone,line", [
    (ZONE[:3], 0.6), ([[0.9, 0.3], *ZONE[1:]], 0.6), ([[-1, 0.3], *ZONE[1:]], 0.6),
    ([[float("nan"), 0.3], *ZONE[1:]], 0.6), (ZONE, 0.95), (None, 0.6),
])
def test_unusable_zones_are_refused(zone, line, store):
    with pytest.raises((ValueError, TypeError)):
        layouts.save("a", zone, line)
    assert not store.exists()


def test_damaged_store_falls_back_to_the_default(store):
    store.write_text("{not json")
    assert layouts.load("a")[0] == layouts.DEFAULT_ZONE
    store.write_text(json.dumps({"a": {"zone": "?"}}))
    assert layouts.load("a")[0] == layouts.DEFAULT_ZONE
