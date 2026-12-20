import copy
import json
import os
import sys

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import area_config_text as act  # noqa: E402
from aegean_forecast import strip_json_comments  # noqa: E402

REAL = open(os.path.join(ROOT, "area.json"), encoding="utf-8").read()


def reparse(text):
    return json.loads(strip_json_comments(text))


def comment_lines(text):
    return [l for l in text.split("\n") if l.strip().startswith("//")]


def check(text, new):
    d = reparse(new)  # same parser as the pipeline
    for l in comment_lines(text):
        assert l in new.split("\n"), l
    return d


STOPS = [
    {"name": "Lavrion", "lat": 37.7136, "lon": 24.0562, "depart": "2027-04-16"},
    {"name": "Syros", "lat": 37.4433, "lon": 24.9411},
]

SMALL = """// head // not stripped
{
  // trip
  "trip_start": "2027-04-16",
  "x": "a // b",
  // the spots
  "spots": [
    {"name": "A", "lat": 37.10, "lon": 24.0, "short": "Aa", "short_mobile": "AAA"},
    {"name": "B [x] \\"q\\"", "lat": 37.5, "lon": 24.5, "short": "Bb", "short_mobile": "BBB"}
  ]
}
"""


def test_real_unchanged_is_identical():
    spots, stops = act.extract_points(REAL)
    assert act.splice_config(REAL, spots, stops) == REAL


def test_real_spots_only_and_stops_none():
    spots, _ = act.extract_points(REAL)
    assert act.splice_config(REAL, spots, None) == REAL
    assert act.splice_config(REAL, None, None) == REAL


def test_change_one_lat_changes_one_line():
    spots, stops = act.extract_points(REAL)
    spots = copy.deepcopy(spots)
    spots[2]["lat"] = 37.3
    new = act.splice_config(REAL, spots, stops)
    a, b = REAL.split("\n"), new.split("\n")
    assert len(a) == len(b)
    diff = [i for i in range(len(a)) if a[i] != b[i]]
    assert len(diff) == 1 and '"lat": 37.3,' in b[diff[0]]
    assert check(REAL, new)["spots"][2]["lat"] == 37.3


def test_add_remove_reorder_spots():
    spots, _ = act.extract_points(REAL)
    spots = copy.deepcopy(spots)
    spots.reverse()
    spots.pop(0)
    spots.append({"name": "New", "lat": 37.0, "lon": 25.0, "short": "N", "short_mobile": "NEW"})
    new = act.splice_config(REAL, spots)
    d = check(REAL, new)
    assert d["spots"] == spots
    n_real = len(act.extract_points(REAL)[0])
    assert new.count('"short_mobile":') - REAL.count('"short_mobile":') == len(spots) - n_real
    # everything outside the array is untouched
    i = REAL.index('"spots"')
    assert new[:i] == REAL[:i]
    # empty spots
    assert check(REAL, act.splice_config(REAL, []))["spots"] == []


def test_insert_stops_into_real_routing():
    spots, _ = act.extract_points(REAL)
    new = act.splice_config(REAL, spots, STOPS)
    d = check(REAL, new)
    assert d["routing"]["stops"] == STOPS
    assert list(d["routing"])[0] == "stops"
    assert d["routing"]["boat"] == reparse(REAL)["routing"]["boat"]
    assert d["spots"] == spots
    # second save with same stops is a fixed point
    assert act.splice_config(new, spots, STOPS) == new
    # remove them again -> stops key stays, empty
    assert check(new, act.splice_config(new, None, []))["routing"]["stops"] == []


def test_insert_routing_when_missing():
    new = act.splice_config(SMALL, None, STOPS)
    d = check(SMALL, new)
    assert d["routing"] == {"stops": STOPS}
    assert d["spots"] == reparse(SMALL)["spots"]
    # routing sits above the spots comment block, which stays attached to spots
    assert new.index('"routing": {') < new.index("// the spots") < new.index('"spots": [')
    # no stops -> no routing invented
    assert act.splice_config(SMALL, None, []) == SMALL


def test_insert_stops_into_empty_and_nonempty_routing():
    t = SMALL.replace('  "spots"', '  "routing": {},\n  "spots"')
    d = check(t, act.splice_config(t, None, STOPS))
    assert d["routing"] == {"stops": STOPS}
    t = SMALL.replace('  "spots"', '  "routing": {\n    // k\n    "limits": {"a": 1}\n  },\n  "spots"')
    d = check(t, act.splice_config(t, None, STOPS))
    assert d["routing"]["limits"] == {"a": 1} and d["routing"]["stops"] == STOPS


def test_tricky_strings():
    spots = [
        {"name": "Kea Channel (Lavrion/Makronisos–Kea)", "lat": 37.65, "lon": 24.2, "short": "Kea Ch.", "short_mobile": "KeC"},
        {"name": 'we "ird" // [x]{y} → Σ', "lat": 1, "lon": 2, "short": "a,b", "short_mobile": "ABC"},
    ]
    stops = [{"name": "Port // [1] → \"x\"", "lat": 37.1, "lon": 24.1, "depart": "2027-04-16"}]
    new = act.splice_config(SMALL, spots, stops)
    d = check(SMALL, new)
    assert d["spots"][0] == spots[0]
    assert d["spots"][1]["name"] == spots[1]["name"]
    assert d["routing"]["stops"] == stops
    assert "→" in new and "\\u" not in new
    assert d["x"] == "a // b"
    # round trip stable
    sp, st = act.extract_points(new)
    assert act.splice_config(new, sp, st) == new


def test_rounding_and_numbers():
    new = act.splice_config(SMALL, [{"name": "A", "lat": 37.123456, "lon": 24, "short": "a", "short_mobile": "AAA"}])
    assert '"lat": 37.1235, "lon": 24.0' in new


def test_local_strip_matches_pipeline():
    for t in (REAL, SMALL):
        assert act.strip_json_comments(t) == strip_json_comments(t)


def test_bad_input():
    with pytest.raises(ValueError):
        act.splice_spots('{"a": 1}', [])
