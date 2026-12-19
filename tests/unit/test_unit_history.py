import datetime as dt
import gzip
import json

from forecast import history as h

SPOTS = {"A": (37.0, 24.0), "B": (37.5, 24.5)}
TS, TE = dt.date(2027, 4, 10), dt.date(2027, 4, 17)


def _wind(spot="A", day="2027-04-12", mean=10.04, src="medium", flag=""):
    return {"spot": spot, "date": day, "source": src, "wind_mean": mean, "wind_max": 12.26,
            "gust": 18, "dir": 270.0, "dir_var": False, "rain": 0, "flag": flag,
            "per_model": {"x": 1}, "wind_span": (1, 2)}


def _sea(spot="A", day="2027-04-12"):
    return {"spot": spot, "date": day, "source": "best_match", "wave": 1.234, "period": 5.0, "dir": 300}


def _save(d, stamp, **kw):
    return h.save_run(d, stamp, TS, TE, kw.get("spots", SPOTS),
                      kw.get("wind", [_wind()]), kw.get("sea", [_sea()]))


def test_round_trip(tmp_path):
    p = _save(tmp_path, "2027-04-10T10:00+03:00")
    assert p.endswith(".json.gz") and ":" not in p.split("/")[-1]
    runs = h.load_runs(tmp_path, TS, TE, SPOTS)
    assert len(runs) == 1
    r = runs[0]
    assert r["schema"] == h.SCHEMA and r["run_stamp"] == "2027-04-10T10:00+03:00"
    assert r["wind"][0]["wind_mean"] == 10.0 and r["wind"][0]["wind_max"] == 12.3
    assert "per_model" not in r["wind"][0]
    assert r["sea"][0]["wave"] == 1.2 and r["sea"][0]["wave_dir"] == 300.0


def test_deterministic_bytes(tmp_path):
    a = _save(tmp_path / "a", "2027-04-10T10:00+03:00")
    b = _save(tmp_path / "b", "2027-04-10T10:00+03:00")
    assert open(a, "rb").read() == open(b, "rb").read()


def test_empty_skipped(tmp_path):
    assert h.save_run(tmp_path, "2027-04-10T10:00+03:00", TS, TE, SPOTS, [], None) is None
    assert not list(tmp_path.iterdir())


def test_foreign_trip_and_spots_ignored(tmp_path):
    _save(tmp_path, "2027-04-10T10:00+03:00")
    h.save_run(tmp_path, "2027-04-10T11:00+03:00", dt.date(2027, 5, 1), dt.date(2027, 5, 8),
               SPOTS, [_wind()], [])
    _save(tmp_path, "2027-04-10T12:00+03:00", spots={"A": (1.0, 2.0)})
    runs = h.load_runs(tmp_path, TS, TE, SPOTS)
    assert [r["run_stamp"] for r in runs] == ["2027-04-10T10:00+03:00"]


def test_corrupt_and_foreign_schema_skipped(tmp_path, capsys):
    _save(tmp_path, "2027-04-10T10:00+03:00")
    (tmp_path / "bad.json.gz").write_bytes(b"not gzip")
    with gzip.open(tmp_path / "old.json.gz", "wb") as f:
        f.write(json.dumps({"schema": 99}).encode())
    assert len(h.load_runs(tmp_path, TS, TE, SPOTS)) == 1
    err = capsys.readouterr().err
    assert "bad.json.gz" in err and "old.json.gz" in err


def test_max_age_and_ordering(tmp_path):
    for s in ("2027-04-10T10:00+03:00", "2027-04-08T10:00+03:00", "2027-04-09T22:00+03:00"):
        _save(tmp_path, s)
    allr = h.load_runs(tmp_path, TS, TE, SPOTS)
    assert [r["run_stamp"] for r in allr] == ["2027-04-08T10:00+03:00", "2027-04-09T22:00+03:00",
                                             "2027-04-10T10:00+03:00"]
    recent = h.load_runs(tmp_path, TS, TE, SPOTS, max_age_days=1, now="2027-04-10T12:00+03:00")
    assert len(recent) == 2


def test_missing_dir(tmp_path):
    assert h.load_runs(tmp_path / "nope", TS, TE, SPOTS) == []


def test_size_estimate(tmp_path):
    spots = {f"Spot {i}": (37 + i / 10, 24 + i / 10) for i in range(15)}
    days = [(TS + dt.timedelta(days=i)).isoformat() for i in range(8)]
    wind = [_wind(s, d) for s in spots for d in days]
    sea = [_sea(s, d) for s in spots for d in days]
    p = h.save_run(tmp_path, "2027-04-10T10:00+03:00", TS, TE, spots, wind, sea)
    import os
    size = os.path.getsize(p)
    print("bytes/run:", size)
    assert size < 15000
