import datetime as dt
import json
from zoneinfo import ZoneInfo

import pytest

from forecast import routing_data as rd
from forecast.sources import wind_grid as wg

UTC = dt.timezone.utc
ATH = ZoneInfo("Europe/Athens")
D = dt.date
NOW = dt.datetime(2026, 4, 10, 8, 40, tzinfo=UTC)
BBOX = [24.0, 36.0, 24.2, 36.2]


def fake_grid(bbox, start, end, step_deg=0.2, models=(), **kw):
    times = [(start + dt.timedelta(hours=h)).strftime("%Y-%m-%dT%H:00Z")
             for h in range(int((end - start).total_seconds() // 3600) + 1)]
    lats, lons = wg.grid_points(BBOX, step_deg)
    pl = lambda v: [[[v] * len(lons) for _ in lats] for _ in times]
    return {"lats": lats, "lons": lons, "times": times, "tws": pl(10.0), "twd": pl(90.0),
            "gust": pl(14.0), "spread": pl(1.0), "models": ["m"], "step_deg": step_deg,
            "fetched_at": NOW.strftime("%Y-%m-%dT%H:%M:%SZ")}


def run(tmp_path, stamp="2026-04-10T11:40+03:00", fetch=fake_grid, keep=3, now=NOW):
    return rd.update_wind_grid(now, stamp, D(2026, 4, 12), D(2026, 4, 13), ATH, BBOX, ["m"], {},
                               0.2, 12, keep, tmp_path / "cache", tmp_path / "site", fetch=fetch)


def test_window_closed_no_fetch(tmp_path):
    def boom(*a, **k):
        raise AssertionError("must not fetch")
    far = dt.datetime(2026, 1, 1, tzinfo=UTC)
    assert run(tmp_path, fetch=boom, now=far) is None
    assert not (tmp_path / "site").exists()


def test_writes_blend_and_caches(tmp_path):
    info = run(tmp_path)
    assert info["url"] == "wind_grid.json" and info["runsBlended"] == 1
    assert info["stepDeg"] == 0.2 and info["models"] == ["m"]
    blend = json.loads((tmp_path / "site" / "wind_grid.json").read_text())
    assert blend["times"][0] == info["start"] and blend["times"][-1] == info["end"]
    assert len(list((tmp_path / "cache").glob("*.json.gz"))) == 1


def test_pad_extends_end(tmp_path):
    info = run(tmp_path)
    # trip ends local midnight after 13 Apr = 12 Apr 21:00Z... +12 h pad
    assert info["end"] == "2026-04-14T09:00Z"


def test_prune_keeps_newest_and_drops_other_trip(tmp_path):
    cache = tmp_path / "cache"
    for k in range(4):
        run(tmp_path, stamp=f"2026-04-10T1{k}:00+03:00",
            fetch=lambda b, s, e, **kw: {**fake_grid(b, s, e), "fetched_at": f"2026-04-10T0{k}:00:00Z"}, keep=3)
    assert len(list(cache.glob("*.json.gz"))) == 3
    other = fake_grid(BBOX, NOW, NOW + dt.timedelta(hours=2))
    other.update(trip_start="2020-01-01", trip_end="2020-01-02")
    wg.save_grid(cache / "other.json.gz", other)
    (cache / "junk.json.gz").write_bytes(b"nope")
    run(tmp_path, stamp="2026-04-10T15:00+03:00")
    names = {p.name for p in cache.glob("*")}
    assert "other.json.gz" not in names and "junk.json.gz" in names


def test_fetch_failure_uses_cache_else_none(tmp_path, capsys):
    def bad(*a, **k):
        raise RuntimeError("down")
    assert run(tmp_path, fetch=bad) is None
    run(tmp_path)
    assert run(tmp_path, stamp="2026-04-10T12:00+03:00", fetch=bad)["runsBlended"] == 1
    assert "fetch failed" in capsys.readouterr().err


SPOTS = {"A": (37.0, 24.0), "B": (37.5, 24.5), "C": (37.0, 24.0)}


def test_payload_defaults_and_note():
    p = rd.build_routing_payload({"boat": {"x": 1}, "limits": {"y": 2}, "time_step_min": 30},
                                 SPOTS, D(2026, 5, 1), None, "Routing opens ~2026-04-16")
    assert p["stops"] == [{"name": "A", "lat": 37.0, "lon": 24.0, "depart": "2026-05-01"},
                          {"name": "C", "lat": 37.0, "lon": 24.0}]
    assert p["circular"] is True and p["grid"] is None and p["gridNote"].startswith("Routing opens")
    assert p["settings"]["time_step_min"] == 30 and p["boat"] == {"x": 1}


def test_payload_explicit_stops_and_grid():
    stops = [{"name": "X", "lat": 37.0, "lon": 24.0}, {"name": "Y", "lat": 37.5, "lon": 24.0}]
    p = rd.build_routing_payload({"stops": stops}, SPOTS, D(2026, 5, 1), {"url": "wind_grid.json"}, "n")
    assert p["stops"][0]["depart"] == "2026-05-01" and "depart" not in stops[0]
    assert p["circular"] is False and p["gridNote"] is None and p["grid"]["url"] == "wind_grid.json"


def test_grid_note():
    assert rd.grid_note(30, 15, D(2026, 5, 1)) == "Routing opens ~2026-04-16 (15 days before the trip)"
    assert "not available" in rd.grid_note(5, 15, D(2026, 5, 1))
