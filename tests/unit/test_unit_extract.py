"""extract_* functions: API response -> daily records."""
import datetime as dt

import pytest

import aegean_forecast as af

S = af.TRIP_START
ONE = dt.timedelta(days=1)
DAY = S.isoformat()
TIMES = [(S - ONE).isoformat(), DAY, (af.TRIP_END + ONE).isoformat()]   # only index 1 is in-trip
M = af.MEDIUM_MODELS
VARS = {"ws": "wind_speed_10m_mean", "wx": "wind_speed_10m_max", "g": "wind_gusts_10m_max",
        "d": "wind_direction_10m_dominant", "r": "precipitation_sum",
        "tl": "temperature_2m_min", "th": "temperature_2m_max"}


def medium_cells(per_model, times=TIMES):
    """per_model: {model: {short_var: scalar | list-of-9}} -> 9 kernel cell responses
    with the in-trip day at index 1 (neighbours are None)."""
    cells = []
    for c in range(9):
        daily = {"time": list(times)}
        for m, vals in per_model.items():
            for short, v in vals.items():
                x = v[c] if isinstance(v, (list, tuple)) else v
                daily[f"{VARS[short]}_{m}"] = [None, x, None]
        cells.append({"daily": daily})
    return cells


def calm(model_vals=None):
    return {"ws": 10, "wx": 12, "g": 20, "d": 90, "r": 0, "tl": 10, "th": 20}


def one(cells):
    out = af.extract_medium_records("Spot", cells)
    assert len(out) == 1
    return out[0]


# ---------------------------------------------------------------- medium
def test_medium_only_trip_dates_emitted():
    r = one(medium_cells({m: calm() for m in M}))
    assert r["date"] == DAY and r["spot"] == "Spot" and r["source"] == "medium"


def test_medium_no_trip_dates_gives_empty():
    cells = medium_cells({m: calm() for m in M}, times=["1999-01-01", "1999-01-02", "1999-01-03"])
    assert af.extract_medium_records("S", cells) == []


def test_medium_kernel_mean_and_max():
    m0 = M[0]
    pm = {m: calm() for m in M}
    pm[m0] = {"ws": [0, 0, 0, 0, 18, 0, 0, 0, 0], "wx": [1, 2, 3, 4, 5, 6, 7, 8, 9],
              "g": [10, 11, 12, 13, 40, 15, 16, 17, 18], "d": 90,
              "r": [9, 0, 0, 0, 0, 0, 0, 0, 0], "tl": [0, 0, 0, 0, 9, 0, 0, 0, 0],
              "th": [18, 0, 0, 0, 0, 0, 0, 0, 0]}
    r = one(medium_cells(pm))
    p = r["per_model"][m0]
    assert p["wind_mean"] == pytest.approx(2.0)          # kernel MEAN
    assert p["wind_max"] == pytest.approx(5.0)
    assert p["gust"] == 40                               # kernel MAX
    assert p["rain"] == pytest.approx(1.0)
    assert p["temp_lo"] == pytest.approx(1.0) and p["temp_hi"] == pytest.approx(2.0)
    assert p["dir"] == pytest.approx(90)


def test_medium_cross_model_mean_vs_max_gust():
    vals = [(10, 20), (12, 25), (14, 31)]
    pm = {m: {**calm(), "ws": w, "g": g} for m, (w, g) in zip(M, vals)}
    r = one(medium_cells(pm))
    assert r["wind_mean"] == pytest.approx(12)
    assert r["gust"] == 31
    assert r["wind_span"] == (10, 14)
    assert r["gust_span"] == (20, 31)
    assert r["flag"] == ""                               # spread 4 <= SPREAD_WIND_KT


def test_medium_wind_flag_threshold():
    base = 10
    def run(delta):
        pm = {m: calm() for m in M}
        pm[M[0]]["ws"] = base
        pm[M[1]]["ws"] = base + delta
        return one(medium_cells(pm))
    assert "wind" not in run(af.SPREAD_WIND_KT)["flag"]        # exactly at threshold: not flagged
    assert "wind" in run(af.SPREAD_WIND_KT + 0.5)["flag"]


def test_medium_wind_max_span():
    pm = {m: calm() for m in M}
    pm[M[0]]["wx"], pm[M[1]]["wx"], pm[M[2]]["wx"] = 8, 14, 11
    r = one(medium_cells(pm))
    assert r["wind_max_span"] == (8, 14)
    assert r["wind_max"] == pytest.approx(11)


def test_medium_dir_flag_threshold():
    def run(d2):
        pm = {m: calm() for m in M}
        pm[M[0]]["d"], pm[M[1]]["d"], pm[M[2]]["d"] = 90, 90 + d2, 90
        return one(medium_cells(pm))
    ok = run(af.SPREAD_DIR_DEG)
    assert "dir" not in ok["flag"] and ok["dir_spread"] == af.SPREAD_DIR_DEG
    bad = run(af.SPREAD_DIR_DEG + 10)
    assert bad["flag"] == "dir" and bad["dir_spread"] == af.SPREAD_DIR_DEG + 10


def test_medium_dir_flag_ignores_calm_model():
    pm = {m: calm() for m in M}
    pm[M[0]].update(ws=af.DIR_FLAG_MIN_WIND_KT - 1, d=270)   # calm model points the other way
    pm[M[1]]["d"] = pm[M[2]]["d"] = 90
    r = one(medium_cells(pm))
    assert "dir" not in r["flag"]
    assert r["dir_spread"] == 0                               # bearing of calm model ignored
    # ...but it still takes part in the plain direction mean input list
    assert r["per_model"][M[0]]["dir"] == pytest.approx(270)


def test_medium_dir_var_when_cancel():
    pm = {m: calm() for m in M}
    pm[M[0]]["d"], pm[M[1]]["d"] = 0, 180
    pm[M[2]]["d"] = None
    r = one(medium_cells(pm))
    assert r["dir"] is None and r["dir_var"] is True
    assert "dir" in r["flag"]


def test_medium_dir_strict_min_r():
    # 0 and 140: default threshold would give 70, medium consensus uses min_r=0.5 -> VAR
    pm = {m: calm() for m in M}
    pm[M[0]]["d"], pm[M[1]]["d"] = 0, 140
    pm[M[2]]["d"] = None
    r = one(medium_cells(pm))
    assert r["dir"] is None and r["dir_var"] is True


def test_medium_dir_agree_no_var():
    r = one(medium_cells({m: calm() for m in M}))
    assert r["dir"] == pytest.approx(90) and r["dir_var"] is False and r["dir_spread"] == 0


def test_medium_all_none_model_dropped():
    pm = {m: calm() for m in M[:2]}
    pm[M[2]] = {k: None for k in VARS}
    r = one(medium_cells(pm))
    assert set(r["per_model"]) == set(M[:2])
    assert r["wind_mean"] == pytest.approx(10)
    assert r["wind_span"] == (10, 10)
    assert r["gust_span"] == (20, 20) and r["wind_max_span"] == (12, 12)


def test_medium_missing_model_keys_treated_as_none():
    pm = {M[0]: calm()}                    # other models absent from the response entirely
    r = one(medium_cells(pm))
    assert set(r["per_model"]) == {M[0]}
    # CURRENT BEHAVIOUR, possibly inconsistent: with a single model wind_span is (x, x)
    # whereas wind_max_span / gust_span need >= 2 values and are None.
    assert r["wind_span"] == (10, 10)
    assert r["wind_max_span"] is None and r["gust_span"] is None
    assert r["flag"] == "" and r["dir_var"] is False


def test_medium_no_models_at_all():
    r = one(medium_cells({}))
    assert r["wind_mean"] is None and r["gust"] is None and r["dir"] is None
    assert r["wind_span"] is None and r["per_model"] == {} and r["dir_spread"] is None


# ------------------------------------------------------------------ ec46
def test_ec46_records():
    data = {"daily": {"time": TIMES,
                      "wind_speed_10m_mean": [1, 2, 3], "wind_speed_10m_max": [4, 5, 6],
                      "wind_gusts_10m_max": [7, 8, 9], "wind_direction_10m_dominant": [10, 20, 30],
                      "precipitation_sum": [0, 1, 2], "temperature_2m_min": [5, 6, 7],
                      "temperature_2m_max": [15, 16, 17]}}
    out = af.extract_ec46_records("X", data)
    assert out == [{"spot": "X", "date": DAY, "source": "ec46", "wind_mean": 2, "wind_max": 5,
                    "gust": 8, "dir": 20, "rain": 1, "temp_lo": 6, "temp_hi": 16}]


def test_ec46_missing_variable_is_none():
    out = af.extract_ec46_records("X", {"daily": {"time": TIMES, "wind_speed_10m_mean": [1, 2, 3]}})
    assert out[0]["wind_mean"] == 2 and out[0]["gust"] is None and out[0]["rain"] is None


# ------------------------------------------------------------- sea state
def marine_cells(wave, period, wdir, times=TIMES):
    return [{"daily": {"time": list(times),
                       "wave_height_max": [None, wave[c], None],
                       "wave_period_max": [None, period[c], None],
                       "wave_direction_dominant": [None, wdir[c], None]}} for c in range(9)]


def test_sea_state_kernel_max_and_mean():
    wave = [0.5, 1.0, 0.2, 0.3, 0.4, 2.2, 0.1, 0.0, 0.6]
    period = [4, 6, 4, 6, 4, 6, 4, 6, 5]
    out = af.extract_sea_state_records("X", marine_cells(wave, period, [350, 10] * 4 + [0]))
    assert len(out) == 1
    r = out[0]
    assert r["wave"] == 2.2                       # max
    assert r["period"] == pytest.approx(sum(period) / 9)
    assert r["dir"] == pytest.approx(0, abs=1e-6) or r["dir"] == pytest.approx(360, abs=1e-6)
    assert r["source"] == "best_match" and r["date"] == DAY and r["spot"] == "X"


def test_sea_state_all_none():
    n = [None] * 9
    r = af.extract_sea_state_records("X", marine_cells(n, n, n))[0]
    assert r["wave"] is None and r["period"] is None and r["dir"] is None


def test_sea_state_partial_none_ignored():
    wave = [None] * 8 + [1.5]
    r = af.extract_sea_state_records("X", marine_cells(wave, [None] * 9, [None] * 9))[0]
    assert r["wave"] == 1.5


# ----------------------------------------------- fill gaps / cell_notes
def _fake_marine_get(monkeypatch, fill_wave, seen):
    import requests

    class R:
        status_code = 200
        headers = {}
        def __init__(self, p): self.p = p
        def raise_for_status(self): pass
        def json(self): return self.p

    def fake_get(url, params=None, timeout=None):
        seen.append((url, params))
        cells = marine_cells([fill_wave] * 9, [7] * 9, [180] * 9)
        return R(cells)
    monkeypatch.setattr(requests, "get", fake_get)


def test_fill_sea_state_gaps(monkeypatch):
    seen = []
    _fake_marine_get(monkeypatch, 1.1, seen)
    spot = next(iter(af.SPOTS))
    lat, lon = af.SPOTS[spot]
    recs = [{"spot": spot, "date": DAY, "source": "best_match", "wave": None, "period": None, "dir": None},
            {"spot": spot, "date": "2027-04-17", "source": "best_match", "wave": 0.4, "period": 5, "dir": 10}]
    af.fill_sea_state_gaps(spot, lat, lon, recs)
    assert recs[0]["wave"] == pytest.approx(1.1) and recs[0]["period"] == 7
    assert recs[0]["dir"] == pytest.approx(180) and recs[0]["source"] == af.SEA_FILL_MODEL
    assert recs[1]["wave"] == 0.4 and recs[1]["source"] == "best_match"   # untouched
    assert seen[0][1]["models"] == af.SEA_FILL_MODEL and "marine" in seen[0][0]
    assert len(seen) == 1


def test_fill_sea_state_gaps_noop_without_gaps(monkeypatch):
    seen = []
    _fake_marine_get(monkeypatch, 1.1, seen)
    recs = [{"spot": "a", "date": DAY, "source": "best_match", "wave": 0.4, "period": 5, "dir": 10}]
    af.fill_sea_state_gaps("a", 1.0, 2.0, recs)
    assert seen == [] and recs[0]["wave"] == 0.4


def test_fill_sea_state_gaps_fill_without_data_leaves_gap(monkeypatch):
    seen = []
    _fake_marine_get(monkeypatch, None, seen)
    recs = [{"spot": "a", "date": DAY, "source": "best_match", "wave": None, "period": None, "dir": None}]
    af.fill_sea_state_gaps("a", 1.0, 2.0, recs)
    assert recs[0]["wave"] is None and recs[0]["source"] == "best_match"


def test_cell_notes():
    spots = list(af.SPOTS)
    dates = [DAY, "2027-04-17"]
    assert af.cell_notes([], dates) is None
    assert af.cell_notes([{"spot": spots[0], "date": DAY, "source": "medium"}], dates) is None
    recs = [{"spot": spots[0], "date": "2027-04-17", "source": af.SEA_FILL_MODEL},
            {"spot": spots[1], "date": DAY, "source": "ec46"}]
    notes = af.cell_notes(recs, dates)
    assert set(notes) == set(spots)
    assert notes[spots[0]] == [None, af.FILL_NOTES[af.SEA_FILL_MODEL]]
    assert notes[spots[1]] == [af.FILL_NOTES["ec46"], None]
    assert all(n == [None, None] for s, n in notes.items() if s not in spots[:2])


# -------------------------------------------------------------- poseidon
def test_parse_poseidon_series_sentinel_and_tz():
    fields = ["a", "b", "c"]
    data = [{"date": "2027-04-16T21:00:00Z", "data": "1.5,-999,3"},    # 00:00 next day in Athens (UTC+3)
            {"date": "2027-04-16T00:00:00Z", "data": ",2,-999.0"},
            {"date": "2027-04-16T03:00:00Z", "data": ""},               # skipped
            {"date": "2027-04-16T06:00:00Z"}]                           # skipped
    out = af.parse_poseidon_series(data, fields)
    assert len(out) == 2
    assert out[0][0].date() == dt.date(2027, 4, 17) and out[0][0].tzinfo is not None
    assert out[0][1] == {"a": 1.5, "b": None, "c": 3.0}
    assert out[1][1] == {"a": None, "b": 2.0, "c": None}


def _pwind(t, w10=None, wangle=None, rain=0.0, t2m=15.0):
    vals = [t2m, w10, wangle, 0, 0, rain, 0]            # POSEIDON_WIND_FIELDS order
    return {"date": t, "data": ",".join("-999" if v is None else str(v) for v in vals)}


def _pwave(t, wht=None, wangle=0):
    return {"date": t, "data": ",".join(["-999" if wht is None else str(wht), "0", str(wangle)])}


def test_poseidon_fields_order_assumed():
    assert af.POSEIDON_WIND_FIELDS[:3] == ["t2m", "w10", "wangle"] and af.POSEIDON_WIND_FIELDS[5] == "rain"
    assert af.POSEIDON_WAVE_FIELDS == ["wht", "dummy", "wangle"]


def test_poseidon_records_units_and_direction():
    d = DAY
    wind = [_pwind(f"{d}T00:00:00Z", w10=5.0, wangle=0, rain=1.0, t2m=10),
            _pwind(f"{d}T03:00:00Z", w10=10.0, wangle=0, rain=0.5, t2m=18),
            _pwind("1999-01-01T00:00:00Z", w10=99, wangle=0)]            # outside trip
    wave = [_pwave(f"{d}T00:00:00Z", wht=0.8, wangle=90), _pwave(f"{d}T03:00:00Z", wht=1.4, wangle=90)]
    out = af.extract_poseidon_records("P", wind, wave)
    assert len(out) == 1
    r = out[0]
    assert r["date"] == d and r["spot"] == "P"
    assert r["wind_mean"] == pytest.approx(7.5 * af.POSEIDON_MS_TO_KT)
    assert r["wind_max"] == pytest.approx(10 * af.POSEIDON_MS_TO_KT)
    assert r["dir"] == pytest.approx(180)                 # TO 0 -> FROM 180
    assert r["rain"] == pytest.approx(1.5)
    assert (r["temp_lo"], r["temp_hi"]) == (10, 18)
    assert r["wave"] == 1.4 and r["wave_dir"] == pytest.approx(270)


def test_poseidon_wangle_wrap_mod_360():
    wind = [_pwind(f"{DAY}T00:00:00Z", w10=1, wangle=270)]
    r = af.extract_poseidon_records("P", wind, [])[0]
    assert r["dir"] == pytest.approx(90)


def test_poseidon_masked_wave_cell_has_no_dir_and_empty_fields_none():
    wind = [_pwind(f"{DAY}T00:00:00Z", w10=None, wangle=None, rain=None, t2m=None)]
    wave = [_pwave(f"{DAY}T00:00:00Z", wht=None, wangle=0)]
    r = af.extract_poseidon_records("P", wind, wave)[0]
    assert r["wave"] is None and r["wave_dir"] is None
    assert r["wind_mean"] is None and r["wind_max"] is None and r["dir"] is None
    assert r["rain"] is None and r["temp_lo"] is None


def test_poseidon_wave_only_day_still_emitted():
    r = af.extract_poseidon_records("P", [], [_pwave(f"{DAY}T00:00:00Z", wht=0.5)])
    assert len(r) == 1 and r[0]["wave"] == 0.5 and r[0]["wind_mean"] is None
