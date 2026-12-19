"""Dashboard block builders, opencharts helpers."""
import pytest
import requests

import aegean_forecast as af

SPOTS = list(af.SPOTS)
D = af.all_dates()[:3]


def rec(spot, date, **kw):
    return {"spot": spot, "date": date, "source": "medium", **kw}


# ------------------------------------------------------------ param block
def test_param_block_available():
    recs = [rec(SPOTS[0], D[0], wind_mean=5.04), rec(SPOTS[0], D[1], wind_mean=9.0),
            rec(SPOTS[1], D[0], wind_mean=2.0)]
    b = af.build_param_block(recs, D, "wind_mean", "Wind", "kt", 0, "SRC", "nope")
    assert b["available"] is True and b["label"] == "Wind" and b["unit"] == "kt"
    assert b["decimals"] == 0 and b["sourceLabel"] == "SRC" and b["cellNotes"] is None
    assert set(b["series"]) == set(SPOTS)
    assert b["series"][SPOTS[0]] == [5.0, 9.0, None]
    assert b["series"][SPOTS[1]] == [2.0, None, None]
    assert b["series"][SPOTS[2]] == [None, None, None]
    assert b["tripExtremes"] == {"lowValue": 2.0, "lowPlace": SPOTS[1],
                                 "highValue": 9.0, "highPlace": SPOTS[0]}
    assert b["placeRange"][SPOTS[0]] == [5.0, 9.0]
    assert b["placeRange"][SPOTS[2]] is None


def test_param_block_no_data_is_placeholder():
    recs = [rec(SPOTS[0], D[0], wind_mean=None)]
    b = af.build_param_block(recs, D, "wind_mean", "Wind", "kt", 0, "SRC", "opens later")
    assert b == {"available": False, "label": "Wind", "unit": "kt", "opensNote": "opens later"}
    assert af.build_param_block([], D, "wind_mean", "W", "kt", 0, "S", "n")["available"] is False


def test_param_block_ignores_records_outside_dates_and_cellnotes():
    recs = [rec(SPOTS[0], D[0], wind_mean=1.0, source="ec46"), rec(SPOTS[0], "2000-01-01", wind_mean=99)]
    b = af.build_param_block(recs, D, "wind_mean", "W", "kt", 0, "S", "n")
    assert b["tripExtremes"]["highValue"] == 1.0
    assert b["cellNotes"][SPOTS[0]][0] == af.FILL_NOTES["ec46"]


def test_param_block_rounds_to_one_decimal():
    b = af.build_param_block([rec(SPOTS[0], D[0], wave=1.26)], D, "wave", "Wave", "m", 1, "S", "n")
    assert b["series"][SPOTS[0]][0] == 1.3


# -------------------------------------------------------- direction block
def test_direction_block():
    recs = [rec(SPOTS[0], D[0], dir=90), rec(SPOTS[0], D[1], dir=100),
            rec(SPOTS[1], D[0], dir=None, dir_var=True), rec(SPOTS[1], D[1], dir=0)]
    b = af.build_direction_block(recs, D, "dir", "Dir", "SRC", "n")
    assert b["available"] is True and b["type"] == "direction" and b["unit"] == ""
    assert b["series"][SPOTS[0]] == ["E", "E", None]
    assert b["series"][SPOTS[1]] == ["VAR", "N", None]
    assert b["predominant"][SPOTS[0]] == "E"
    assert b["predominant"][SPOTS[1]] == "N"
    assert b["predominant"][SPOTS[2]] is None
    assert b["sourceLabel"] == "SRC" and b["cellNotes"] is None


def test_direction_block_predominant_var_is_none():
    recs = [rec(SPOTS[0], D[0], dir=0), rec(SPOTS[0], D[1], dir=180)]
    b = af.build_direction_block(recs, D, "dir", "Dir", "S", "n")
    assert b["predominant"][SPOTS[0]] is None


def test_direction_block_no_data():
    b = af.build_direction_block([rec(SPOTS[0], D[0], dir=None)], D, "dir", "Dir", "S", "soon")
    assert b == {"available": False, "label": "Dir", "unit": "", "opensNote": "soon"}


def test_direction_block_var_only_is_placeholder():
    # CURRENT BEHAVIOUR: a day with only dir_var (dir None) counts as "no data" for the
    # availability check, so an all-VAR record set yields the placeholder block.
    b = af.build_direction_block([rec(SPOTS[0], D[0], dir=None, dir_var=True)], D, "dir", "Dir", "S", "n")
    assert b["available"] is False


def test_placeholder_block():
    assert af.placeholder_block("L", "u", "note") == {"available": False, "label": "L", "unit": "u",
                                                     "opensNote": "note"}


# ------------------------------------------------------------ chart_link
def test_chart_link():
    ok = {"data": {"link": {"href": "http://x/img.png"}, "attributes": {"description": "desc"}}}
    assert af.chart_link(ok) == ("http://x/img.png", "desc")
    assert af.chart_link({}) is None
    assert af.chart_link({"data": {}}) is None
    assert af.chart_link({"data": {"link": {"href": "h"}, "attributes": {}}}) is None
    assert af.chart_link({"data": {"link": {"href": ""}, "attributes": {"description": "d"}}}) is None


# ---------------------------------------------- long_range_base_time etc.
class R:
    def __init__(self, status, payload, headers=None):
        self.status_code, self._p, self.headers = status, payload, headers or {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))

    def json(self):
        return self._p


def test_long_range_base_time_picks_newest_00_12(monkeypatch):
    err = ("Invalid base_time. Valid: 2027-04-10T12:00:00Z, 2027-04-11T00:00:00Z, "
           "2027-04-11T06:00:00Z, 2027-04-11T12:00:00Z, 2027-04-11T18:00:00Z")
    calls = []

    def fake(url, params=None, timeout=None):
        calls.append((url, params))
        return R(400, {"error": err})
    monkeypatch.setattr(requests, "get", fake)
    assert af.long_range_base_time("unit-test-prod-a") == "2027-04-11T12:00:00Z"
    assert calls[0][1]["base_time"] == "1900-01-01T00:00:00Z" and "unit-test-prod-a" in calls[0][0]
    assert af.long_range_base_time("unit-test-prod-a") == "2027-04-11T12:00:00Z"   # cached
    assert len(calls) == 1


def test_long_range_base_time_none_when_only_6_18(monkeypatch):
    monkeypatch.setattr(requests, "get", lambda *a, **k: R(404, {"error": "x 2027-04-11T06:00:00Z 2027-04-11T18:00:00Z"}))
    assert af.long_range_base_time("unit-test-prod-b") is None


def test_long_range_base_time_no_error_body(monkeypatch):
    monkeypatch.setattr(requests, "get", lambda *a, **k: R(400, {}))
    assert af.long_range_base_time("unit-test-prod-c") is None


def test_opencharts_returns_json_on_400_404_and_raises_otherwise(monkeypatch):
    monkeypatch.setattr(requests, "get", lambda *a, **k: R(404, {"error": "e"}))
    assert af.opencharts_product("p") == {"error": "e"}
    monkeypatch.setattr(requests, "get", lambda *a, **k: R(500, {}))
    with pytest.raises(requests.HTTPError):
        af.opencharts_product("p")


def test_opencharts_params_and_429_retry(monkeypatch):
    seen, sleeps = [], []
    q = [R(429, {}, {"Retry-After": "3"}), R(200, {"data": 1})]

    def fake(url, params=None, timeout=None):
        seen.append(params)
        return q.pop(0)
    monkeypatch.setattr(requests, "get", fake)
    monkeypatch.setattr(af.time, "sleep", lambda s: sleeps.append(s))
    assert af.opencharts_product("p", valid_time="V", base_time="B") == {"data": 1}
    assert seen[0] == {"projection": af.CHART_PROJECTION, "valid_time": "V", "base_time": "B"}
    assert sleeps == [3]


def test_chart_for_date_horizon(monkeypatch):
    import datetime as dt
    monkeypatch.setattr(requests, "get", lambda *a, **k: R(400, {"error": ""}))
    assert af.chart_for_date(dt.date(2027, 4, 16), product="unit-test-prod-d") == \
        (None, "beyond current forecast horizon")


def test_chart_for_date_success(monkeypatch):
    import datetime as dt
    ok = {"data": {"link": {"href": "H"}, "attributes": {"description": "D"}}}
    monkeypatch.setattr(requests, "get", lambda *a, **k: R(200, ok))
    assert af.chart_for_date(dt.date(2027, 4, 16), product="unit-test-prod-e") == ("H", "D")


def test_chart_for_date_retries_with_same_day_timestamp(monkeypatch):
    import datetime as dt
    ok = {"data": {"link": {"href": "H2"}, "attributes": {"description": "D2"}}}
    seen = []

    def fake(url, params=None, timeout=None):
        seen.append(dict(params))
        if params.get("valid_time") == "2027-04-16T00:00:00Z":
            return R(400, {"error": "valid: 2027-04-16T06:00:00Z 2027-04-16T18:00:00Z 2027-04-17T00:00:00Z"})
        return R(200, ok)
    monkeypatch.setattr(requests, "get", fake)
    assert af.chart_for_date(dt.date(2027, 4, 16), product="unit-test-prod-f") == ("H2", "D2")
    assert seen[1]["valid_time"] == "2027-04-16T18:00:00Z"      # latest step on that date
