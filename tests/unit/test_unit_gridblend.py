import datetime as dt

import pytest

from forecast.gridblend import blend_grids

NOW = "2026-04-10T12:00:00Z"
HL = 24


def grid(fetched, times, tws, twd=0.0, gust=None, hs=None, lats=(36.0, 36.2), lons=(24.0,), spread=1.0):
    ni, nj = len(lats), len(lons)

    def plane(v):
        return [[[v] * nj for _ in range(ni)] for _ in times]
    g = {"lats": list(lats), "lons": list(lons), "times": list(times),
         "tws": plane(tws), "twd": plane(twd), "gust": plane(gust if gust is not None else tws + 5),
         "spread": plane(spread), "models": ["m"], "step_deg": 0.2, "fetched_at": fetched}
    if hs is not None:
        g["hs"] = plane(hs)
    return g


T = ["2026-04-11T00:00Z", "2026-04-11T01:00Z"]


def test_identical_grids_unchanged():
    a = grid("2026-04-09T12:00:00Z", T, 10.0, 90.0, 15.0, 1.0)
    b = grid("2026-04-10T00:00:00Z", T, 10.0, 90.0, 15.0, 1.0)
    out = blend_grids([a, b], NOW, HL)
    for f in ("tws", "twd", "gust", "hs"):
        assert out[f] == b[f]
    assert out["runs_blended"] == 2 and out["fetched_at"] == [a["fetched_at"], b["fetched_at"]]
    assert out["times"] == T and out["lats"] == b["lats"]


def test_known_weights():
    # ages 24 h and 0 h, half-life 24 -> weights 0.5 and 1
    old = grid("2026-04-09T12:00:00Z", T, 10.0, hs=1.0, gust=20.0)
    new = grid("2026-04-10T12:00:00Z", T, 16.0, hs=2.0, gust=26.0)
    out = blend_grids([old, new], NOW, HL)
    assert out["tws"][0][0][0] == pytest.approx((0.5 * 10 + 16) / 1.5, abs=0.06)
    assert out["gust"][0][0][0] == pytest.approx((0.5 * 20 + 26) / 1.5, abs=0.06)
    assert out["hs"][0][0][0] == pytest.approx((0.5 * 1 + 2) / 1.5, abs=0.06)


def test_spread_from_newest():
    old = grid("2026-04-09T12:00:00Z", T, 10.0, spread=9.0)
    new = grid("2026-04-10T12:00:00Z", T, 10.0, spread=2.0)
    assert blend_grids([old, new], NOW, HL)["spread"] == new["spread"]


def test_direction_wraps():
    old = grid("2026-04-10T12:00:00Z", T, 10.0, 350.0)
    new = grid("2026-04-10T12:00:00Z", T, 10.0, 10.0)
    d = blend_grids([old, new], NOW, HL)["twd"][0][0][0]
    assert min(d, 360 - d) < 0.2  # ~0 (equal weights), not 180


def test_direction_weighted_toward_newer():
    old = grid("2026-04-09T12:00:00Z", T, 10.0, 350.0)  # w 0.5
    new = grid("2026-04-10T12:00:00Z", T, 10.0, 20.0)   # w 1
    d = blend_grids([old, new], NOW, HL)["twd"][0][0][0]
    assert 0 < d < 20


def test_time_partially_covered():
    old = grid("2026-04-09T12:00:00Z", T[:1], 10.0)
    new = grid("2026-04-10T12:00:00Z", T, 16.0)
    out = blend_grids([old, new], NOW, HL)
    assert out["tws"][0][0][0] == pytest.approx(14.0, abs=0.06)   # both
    assert out["tws"][1][0][0] == 16.0                            # newest alone
    assert out["times"] == T


def test_nulls_skipped():
    old = grid("2026-04-09T12:00:00Z", T, 10.0, hs=1.0)
    new = grid("2026-04-10T12:00:00Z", T, 16.0, hs=None)
    new["hs"] = [[[None], [None]] for _ in T]
    new["tws"][0][0][0] = None
    new["twd"][0][0][0] = None
    out = blend_grids([old, new], NOW, HL)
    assert out["tws"][0][0][0] == 10.0 and out["twd"][0][0][0] == 0.0
    assert out["hs"][0][0][0] == 1.0       # only the old grid has a value
    assert out["tws"][0][1][0] == pytest.approx(14.0, abs=0.06)
    both_null = grid("2026-04-10T12:00:00Z", T, 5.0)
    both_null["tws"][0][0][0] = None
    both_null["twd"][0][0][0] = None
    only = blend_grids([both_null], NOW, HL)
    assert only["tws"][0][0][0] is None and only["twd"][0][0][0] is None
    assert "hs" not in only


def test_mismatched_axes_skipped(capsys):
    other = grid("2026-04-09T12:00:00Z", T, 99.0, lats=(36.0, 36.4))
    new = grid("2026-04-10T12:00:00Z", T, 16.0)
    out = blend_grids([other, new], NOW, HL)
    assert out["tws"] == new["tws"] and out["runs_blended"] == 1
    assert "different grid axes" in capsys.readouterr().err


def test_empty():
    assert blend_grids([], NOW, HL) is None
