"""forecast.sources.wind_grid: grid points, chunking, consensus, window, persistence (no network)."""
import datetime as dt
import math
from zoneinfo import ZoneInfo

import pytest

from forecast.sources import wind_grid as wg

UTC = dt.timezone.utc


def test_grid_points_cover_bbox_ascending():
    lats, lons = wg.grid_points([23.75, 35.95, 28.67, 38.2], 0.2)
    assert lats == sorted(lats) and lons == sorted(lons)
    assert lats[0] == 35.95 and lats[-1] >= 38.2 and lats[-1] - 38.2 < 0.2
    assert lons[0] == 23.75 and lons[-1] >= 28.67 and lons[-1] - 28.67 < 0.2
    assert (len(lats), len(lons)) == (13, 26)
    assert wg.grid_points([0, 0, 1, 1], 0.5) == ([0.0, 0.5, 1.0], [0.0, 0.5, 1.0])


def cons(speeds, dirs, gusts=None):
    return wg.consensus(speeds, dirs, gusts or [None] * len(speeds))


def test_consensus_same_direction():
    tws, twd, _, spread = cons([10, 20], [90, 90])
    assert tws == pytest.approx(15) and twd == pytest.approx(90) and spread == 10


def test_consensus_opposite_directions_keep_speed_mean():
    tws, twd, _, spread = cons([10, 10], [0, 180])
    assert tws == pytest.approx(10) and spread == 0
    assert twd == 0  # resultant cancels -> strongest model's (first on ties) direction


def test_consensus_cancel_fallback_picks_strongest():
    tws, twd, _, _ = cons([10, 12], [0, 180])
    assert twd == 180 and tws == pytest.approx(11)


def test_consensus_wraparound_vector_mean():
    _, twd, _, _ = cons([10, 10], [350, 10])
    assert min(twd, 360 - twd) < 1e-6


def test_consensus_gust_is_max_and_missing_models_skipped():
    tws, twd, gust, spread = cons([None, 8, 12], [None, 270, 270], [20, None, 25])
    assert tws == pytest.approx(10) and twd == pytest.approx(270) and gust == 25 and spread == 4


def test_consensus_all_null():
    assert cons([None, None], [None, None]) == (None, None, None, None)


def test_consensus_speed_without_direction():
    tws, twd, _, _ = cons([10], [None])
    assert tws == 10 and twd is None


# ---- fake Open-Meteo ---------------------------------------------------------
class FakeAPI:
    """Wind: speed = 10 + lat-index-ish encoding so stitching errors show up."""
    def __init__(self, models, hours=3):
        self.models, self.hours, self.calls = models, hours, []

    def __call__(self, url, params, attempts=3):
        self.calls.append((url, params))
        lats = [float(x) for x in params["latitude"].split(",")]
        lons = [float(x) for x in params["longitude"].split(",")]
        assert len(lats) <= wg.CHUNK
        times = [f"2026-04-20T{h:02d}:00" for h in range(self.hours)]
        out = []
        for la, lo in zip(lats, lons):
            if "marine" in url:
                out.append({"hourly": {"time": times, "wave_height": [la + lo / 100] * self.hours}})
                continue
            h = {"time": times}
            for k, m in enumerate(params["models"].split(",")):
                h[f"wind_speed_10m_{m}"] = [la + k] * self.hours
                h[f"wind_direction_10m_{m}"] = [90.0] * self.hours
                h[f"wind_gusts_10m_{m}"] = [lo + k] * self.hours
            out.append({"hourly": h})
        return out


BBOX = [10.0, 40.0, 10.5, 40.3]  # step 0.1 -> 4 lats x 6 lons = 24 pts


def run(monkeypatch, api, **kw):
    monkeypatch.setattr(wg, "fetch", api)
    s = dt.datetime(2026, 4, 20, 0, 30, tzinfo=UTC)
    return wg.fetch_wind_grid(BBOX, s, s + dt.timedelta(hours=2), step_deg=0.1, **kw)


def test_fetch_stitches_and_orders(monkeypatch):
    api = FakeAPI(["a", "b"])
    g = run(monkeypatch, api, models=["a", "b"])
    assert len(g["lats"]) == 4 and len(g["lons"]) == 6
    assert g["times"][0] == "2026-04-20T00:00Z" and len(g["times"]) == 3
    for i, la in enumerate(g["lats"]):
        for j, lo in enumerate(g["lons"]):
            assert g["tws"][1][i][j] == pytest.approx(la + 0.5)
            assert g["gust"][1][i][j] == pytest.approx(lo + 1)
            assert g["spread"][1][i][j] == pytest.approx(1)
            assert g["twd"][1][i][j] == pytest.approx(90)
            assert g["hs"][1][i][j] == pytest.approx(la + lo / 100)
    assert g["models"] == ["a", "b"] and g["step_deg"] == 0.1 and g["fetched_at"].endswith("Z")
    wind_call = api.calls[0][1]
    assert wind_call["models"] == "a,b" and wind_call["wind_speed_unit"] == "kn"
    assert wind_call["timezone"] == "UTC" and wind_call["cell_selection"] == "sea"
    assert wind_call["start_hour"] == "2026-04-20T00:00" and wind_call["end_hour"] == "2026-04-20T02:00"


def test_chunking_over_100(monkeypatch):
    api = FakeAPI(["a"])
    monkeypatch.setattr(wg, "CHUNK", 7)  # 24 points -> 4 wind + 4 marine requests
    g = run(monkeypatch, api, models=["a"])
    assert len(api.calls) == 8
    sizes = [len(p["latitude"].split(",")) for _, p in api.calls[:4]]
    assert sizes == [7, 7, 7, 3]
    # chunk boundaries cut through rows; values must still land in the right cell
    for i, la in enumerate(g["lats"]):
        for j, lo in enumerate(g["lons"]):
            assert g["tws"][0][i][j] == pytest.approx(la)  # single model -> k=0
            assert g["gust"][2][i][j] == pytest.approx(lo)


def test_no_waves_and_marine_failure(monkeypatch):
    api = FakeAPI(["a"])
    g = run(monkeypatch, api, models=["a"], with_waves=False)
    assert "hs" not in g and all("marine" not in u for u, _ in api.calls)

    def flaky(url, params, attempts=3):
        if "marine" in url:
            raise RuntimeError("down")
        return FakeAPI(["a"])(url, params)
    monkeypatch.setattr(wg, "fetch", flaky)
    s = dt.datetime(2026, 4, 20, tzinfo=UTC)
    g = wg.fetch_wind_grid(BBOX, s, s + dt.timedelta(hours=2), 0.1, ["a"])
    assert "hs" not in g and g["tws"][0][0][0] is not None


def test_unsuffixed_single_model_and_missing_model(monkeypatch):
    def api(url, params, attempts=3):
        n = len(params["latitude"].split(","))
        if "marine" in url:
            return [{"hourly": {"time": ["2026-04-20T00:00"], "wave_height": [None]}}] * n
        h = {"time": ["2026-04-20T00:00"], "wind_speed_10m": [5.0], "wind_direction_10m": [180],
             "wind_gusts_10m": [9.0]}
        return [{"hourly": dict(h)} for _ in range(n)]
    monkeypatch.setattr(wg, "fetch", api)
    s = dt.datetime(2026, 4, 20, tzinfo=UTC)
    g = wg.fetch_wind_grid(BBOX, s, s, 0.1, ["x", "y"])
    # bare keys are found for every model (documented quirk of single-model requests)
    assert g["tws"][0][0][0] == 5 and g["hs"][0][0][0] is None


def test_location_count_mismatch_raises(monkeypatch):
    monkeypatch.setattr(wg, "fetch", lambda u, p, attempts=3: [{"hourly": {"time": []}}])
    s = dt.datetime(2026, 4, 20, tzinfo=UTC)
    with pytest.raises(ValueError):
        wg.fetch_wind_grid(BBOX, s, s, 0.1, ["a"])


# ---- window ------------------------------------------------------------------
ATH = ZoneInfo("Europe/Athens")
D = dt.date


def win(now, a, b, **kw):
    return wg.grid_window(now, D.fromisoformat(a), D.fromisoformat(b), ATH, **kw)


def test_window_inside_horizon():
    now = dt.datetime(2026, 4, 10, 8, 40, tzinfo=UTC)
    s, e = win(now, "2026-04-18", "2026-04-24")
    assert s == dt.datetime(2026, 4, 17, 21, 0, tzinfo=UTC)  # Athens EEST midnight
    assert e == dt.datetime(2026, 4, 24, 21, 0, tzinfo=UTC)


def test_window_clipped_to_horizon_and_now():
    now = dt.datetime(2026, 4, 10, 8, 40, tzinfo=UTC)
    s, e = win(now, "2026-04-12", "2026-05-20", horizon_days=15)
    assert s == dt.datetime(2026, 4, 11, 21, 0, tzinfo=UTC)
    assert e == dt.datetime(2026, 4, 25, 8, 0, tzinfo=UTC)
    s, _ = win(now, "2026-04-01", "2026-04-12")  # trip underway -> starts now, floored
    assert s == dt.datetime(2026, 4, 10, 8, 0, tzinfo=UTC)


def test_window_none_when_past_or_beyond():
    now = dt.datetime(2026, 4, 10, 8, tzinfo=UTC)
    assert win(now, "2026-03-01", "2026-03-08") is None
    assert win(now, "2026-05-01", "2026-05-08") is None
    assert win(now, "2026-04-26", "2026-05-01", horizon_days=15) is None


def test_window_pad_extends_end_but_not_past_horizon():
    now = dt.datetime(2026, 4, 10, 8, 40, tzinfo=UTC)
    _, e = win(now, "2026-04-17", "2026-04-22", pad_hours=12)
    assert e == dt.datetime(2026, 4, 23, 9, 0, tzinfo=UTC)  # 21:00Z + 12 h
    _, e = win(now, "2026-04-12", "2026-05-20", pad_hours=12, horizon_days=15)
    assert e == dt.datetime(2026, 4, 25, 8, 0, tzinfo=UTC)  # still clipped to the horizon


def test_window_none_when_trip_over_even_with_pad():
    now = dt.datetime(2026, 4, 10, 8, tzinfo=UTC)
    assert win(now, "2026-04-01", "2026-04-09", pad_hours=12) is None


# ---- persistence -------------------------------------------------------------
def sample():
    return {"lats": [35.95, 36.15], "lons": [23.75], "times": ["2026-04-20T00:00Z"],
            "tws": [[[10.04], [None]]], "twd": [[[90.26], [None]]], "gust": [[[12.5], [None]]],
            "models": ["a"], "step_deg": 0.2, "fetched_at": "2026-04-20T00:00:00Z"}


def test_save_load_roundtrip_and_determinism(tmp_path):
    p1, p2 = tmp_path / "a.json.gz", tmp_path / "b.json.gz"
    wg.save_grid(p1, sample())
    wg.save_grid(p2, sample())
    assert p1.read_bytes() == p2.read_bytes()
    g = wg.load_grid(p1)
    assert g["tws"] == [[[10.0], [None]]] and g["twd"] == [[[90.3], [None]]]
    assert g["lats"] == [35.95, 36.15] and g["models"] == ["a"] and g["step_deg"] == 0.2
