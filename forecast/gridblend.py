"""Most-probable wind grid: blend the hourly grids of the last few runs.

Pure functions, no I/O. A grid is the router format of
forecast/sources/wind_grid.py (lats, lons, times, tws/twd/gust/spread[/hs]
[t][i][j]) plus `fetched_at` ('YYYY-MM-DDTHH:MM:SSZ').

The blend lives on the NEWEST grid's axes and times. Every grid (the newest
included) contributes at the hours it covers with weight 0.5 ** (age_h /
half_life_h), age = now - fetched_at -- the same recipe as the per-day trend.
  tws, gust, hs : weighted mean (nulls skipped)
  twd           : weighted circular mean (unit vectors), so 350 and 10 give 0
  spread        : taken from the newest grid (it is the models' disagreement
                  at that run, not something to average across runs)
Grids on different axes (another step or bbox) cannot be combined cell by cell
and are skipped, with a note on stderr.
"""
import math
import sys

from forecast.history import parse_stamp

_FIELDS = ("tws", "gust", "hs")


def _stamp(s):
    """ISO stamp ('Z' suffix allowed) or datetime -> aware datetime."""
    return parse_stamp(s.replace("Z", "+00:00") if isinstance(s, str) else s)


def _age_hours(grid, now):
    return max((_stamp(now) - _stamp(grid["fetched_at"])).total_seconds() / 3600.0, 0.0)


def _same_axes(a, b):
    return a["lats"] == b["lats"] and a["lons"] == b["lons"]


def blend_grids(grids, now, half_life_hours):
    """-> blended grid (newest grid's axes/times), or None for an empty list.
    Adds `runs_blended` (grids actually used) and `fetched_at` (list, oldest
    first). `grids` is ordered oldest -> newest."""
    if not grids:
        return None
    newest = grids[-1]
    used = []
    for g in grids[:-1]:
        if _same_axes(g, newest):
            used.append(g)
        else:
            print(f"  grid blend: skipping run {g.get('fetched_at')}: different grid axes/step "
                  f"than the newest run", file=sys.stderr)
    used.append(newest)

    times = newest["times"]
    nt, ni, nj = len(times), len(newest["lats"]), len(newest["lons"])
    weights = [0.5 ** (_age_hours(g, now) / half_life_hours) for g in used]
    index = [{t: k for k, t in enumerate(g["times"])} for g in used]
    has_hs = any("hs" in g for g in used)

    def plane():
        return [[[None] * nj for _ in range(ni)] for _ in range(nt)]
    out = {k: plane() for k in ("tws", "twd", "gust")}
    if has_hs:
        out["hs"] = plane()

    for t, stamp in enumerate(times):
        srcs = [(g, w, index[n][stamp]) for n, (g, w) in enumerate(zip(used, weights))
                if stamp in index[n]]
        for i in range(ni):
            for j in range(nj):
                for f in _FIELDS:
                    if f == "hs" and not has_hs:
                        continue
                    num = den = 0.0
                    for g, w, k in srcs:
                        v = g[f][k][i][j] if f in g else None
                        if v is not None:
                            num += w * v
                            den += w
                    if den:
                        out[f][t][i][j] = round(num / den, 1)
                x = y = den = 0.0
                for g, w, k in srcs:
                    d = g["twd"][k][i][j]
                    if d is not None:
                        x += w * math.sin(math.radians(d))
                        y += w * math.cos(math.radians(d))
                        den += w
                if den:
                    if math.hypot(x, y) > 1e-6 * den:
                        out["twd"][t][i][j] = round(math.degrees(math.atan2(x, y)) % 360, 1)
                    else:  # exactly opposite: take the heaviest run's direction
                        best = max((s for s in srcs if s[0]["twd"][s[2]][i][j] is not None),
                                   key=lambda s: s[1])
                        out["twd"][t][i][j] = best[0]["twd"][best[2]][i][j]

    res = {"lats": newest["lats"], "lons": newest["lons"], "times": times,
           "tws": out["tws"], "twd": out["twd"], "gust": out["gust"],
           "spread": newest["spread"], "models": newest.get("models", []),
           "step_deg": newest.get("step_deg"),
           "runs_blended": len(used), "fetched_at": [g["fetched_at"] for g in used]}
    if has_hs:
        res["hs"] = out["hs"]
    return res
