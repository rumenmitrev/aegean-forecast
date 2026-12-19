import math

import pytest

from forecast import trend as t

NOW = "2027-04-10T12:00+00:00"
DAY = "2027-04-14"


def run(stamp, wm=None, src="medium", flag="", d=None, gust=None, wave=None, mx=None):
    rec = {"spot": "A", "date": DAY, "source": src, "flag": flag}
    for k, v in (("wind_mean", wm), ("dir", d), ("gust", gust), ("wind_max", mx)):
        if v is not None:
            rec[k] = v
    sea = [{"spot": "A", "date": DAY, "source": "best_match", "wave": wave}] if wave is not None else []
    return {"run_stamp": stamp, "wind": [rec], "sea": sea}


def tr(runs, field="wind_mean", now=NOW, settings=None):
    return t.compute_trends(runs, now, settings)[("A", DAY, field)]


def test_weights():
    assert t.run_weight(0, "medium") == 1.0
    assert t.run_weight(24, "medium") == pytest.approx(0.5)
    assert t.run_weight(48, "ec46") == pytest.approx(0.25 * 0.3)
    assert t.run_weight(-5, "medium") == 1.0


def test_weighted_value_hand_computed():
    # run at now (w=1, 14) and 24 h earlier (w=.5, 8): (14+4)/1.5 = 12
    r = tr([run("2027-04-09T12:00+00:00", 8), run("2027-04-10T12:00+00:00", 14)])
    assert r["value"] == pytest.approx(12.0)
    assert r["n_runs"] == 2 and r["delta_last"] == 6
    # weighted std: sqrt((1*4 + .5*16)/1.5) = 2.828
    assert r["spread"] == pytest.approx(math.sqrt((1 * 4 + 0.5 * 16) / 1.5))


def test_source_weight():
    a = run("2027-04-10T12:00+00:00", 10, "medium")
    b = run("2027-04-10T12:00+00:00", 20, "ec46")
    a["wind"].append(b["wind"][0])
    r = tr([a])
    assert r["value"] == pytest.approx((10 + 20 * 0.3) / 1.3)
    assert r["n_runs"] == 1
    assert [s["source"] for s in r["series"]] == ["medium"]  # one value per run
    assert r["series"][0]["lead_days"] == 4


def test_max_age_and_max_runs():
    old = run("2027-04-01T12:00+00:00", 99)
    r = tr([old, run("2027-04-10T12:00+00:00", 10)])
    assert r["value"] == 10 and r["n_runs"] == 1
    runs = [run(f"2027-04-{d:02d}T12:00+00:00", 5 + d) for d in range(7, 11)]
    assert tr(runs, settings={"max_runs": 2})["n_runs"] == 2


def test_direction_circular():
    r = tr([run("2027-04-10T11:00+00:00", d=350), run("2027-04-10T12:00+00:00", d=10)], "dir")
    assert min(r["value"], 360 - r["value"]) < 1.0
    assert r["delta_last"] == pytest.approx(20)
    assert r["spread"] < 20


def test_direction_variable():
    r = tr([run("2027-04-10T12:00+00:00", d=45), run("2027-04-10T12:00+00:00", d=225)], "dir")
    assert r["value"] is None and r["variable"] and r["confidence"] == "low"


def _seq(vals, **kw):
    return [run(f"2027-04-{5 + i:02d}T12:00+00:00", v, **kw) for i, v in enumerate(vals)]


def test_steady():
    r = tr(_seq([10, 10.5, 10, 10.2]))
    assert r["stability"] == "steady" and r["confidence"] == "high"


def test_drifting():
    up = tr(_seq([8, 10, 12, 14]))
    assert up["stability"] == "drifting up" and up["drift"] > 0
    assert tr(_seq([14, 12, 10, 8]))["stability"] == "drifting down"
    assert tr(_seq([14, 12, 10, 8]))["drift"] < 0


def test_flip_flop():
    r = tr(_seq([8, 16, 8, 16]))
    assert r["stability"] == "flip-flopping" and r["confidence"] == "low"


def test_single_run_and_ec46_only():
    r = tr([run("2027-04-10T12:00+00:00", 10)])
    assert r["stability"] == "single run" and r["confidence"] == "medium"
    assert r["delta_last"] is None and r["spread"] == 0
    e = tr([run("2027-04-10T12:00+00:00", 10, "ec46")])
    assert e["confidence"] == "low"


def test_flag_blocks_high():
    runs = _seq([10, 10, 10, 10])
    runs[-1]["wind"][0]["flag"] = "wind"
    assert tr(runs)["confidence"] == "medium"


def test_two_runs_not_high():
    assert tr(_seq([10, 10]))["confidence"] == "medium"


def test_wide_spread_low():
    # alternating small but wide-spread values not flip (changes < thr?) -> use big steady spread
    r = tr(_seq([2, 2, 20, 20]))
    assert r["confidence"] == "low"


def test_none_values_skipped():
    runs = _seq([10, None, 12])
    r = tr(runs)
    assert r["n_runs"] == 2
    assert t.compute_trends(runs, NOW).get(("A", DAY, "gust")) is None


def test_wave_from_sea_and_gust():
    runs = [run("2027-04-10T12:00+00:00", 10, gust=20, wave=1.5)]
    res = t.compute_trends(runs, NOW)
    assert res[("A", DAY, "wave")]["value"] == 1.5
    assert res[("A", DAY, "gust")]["value"] == 20


def test_table_text():
    runs = _seq([10, 11, 10], d=270, gust=18, wave=1.0)
    res = t.compute_trends(runs, NOW)
    txt = t.trend_table_text(res, ["A", "Nowhere"], [DAY, "2027-04-20"])
    assert "A" in txt and "W" in txt and "steady" in txt
    assert "Nowhere" not in txt and len(txt) < 300
