"""Hourly multi-model wind (+ wave) GRID over the sailing area, in the format
the weather router (router/router.js, Router.makeGridField) consumes:

    {lats:[asc], lons:[asc], times:[ISO UTC 'YYYY-MM-DDTHH:MMZ'],
     tws[t][i][j] kn, twd[t][i][j] deg FROM, gust[t][i][j] kn, hs[t][i][j] m,
     spread[t][i][j] kn (max-min model speed; the router ignores it),
     models:[codes that returned data], step_deg, fetched_at}

Consensus per point/hour (documented choices):
  * tws    = MEAN of the model speeds (scalar mean).  The alternative, |mean
             u/v vector|, would shrink the speed whenever the models merely
             disagree on direction (N 10 + S 10 -> 0 kn), which says "calm"
             when every model says "10 kn gale-ish"; the router should plan on
             the typical speed, and `spread` carries the disagreement.
  * twd    = direction (FROM) of the mean u/v vector, so opposite directions
             never fake a mean.  When the models nearly cancel (resultant < 10 %
             of the mean speed, i.e. directions > ~169 deg apart) the vector
             direction is noise, so we fall back to the direction of the
             STRONGEST model (first listed wins a tie).
  * gust   = MAX across models (worst case, the pipeline's gust philosophy).
  * spread = max - min model speed.
  * models with a null speed (or direction) are skipped for that quantity; if
    none has data the cell is null.
Hs comes from the marine API (default model, cell_selection=sea): null over
land / outside the marine grid.

CLI (testing, ignores the trip window):
    python3 -m forecast.sources.wind_grid --days 3 --out PATH
"""
import argparse
import datetime as dt
import gzip
import json
import math
import sys
import time

from forecast.config import MEDIUM_MODELS, MEDIUM_RANGE_DAYS
from forecast.util import fetch

WIND_URL = "https://api.open-meteo.com/v1/forecast"
MARINE_URL = "https://marine-api.open-meteo.com/v1/marine"
WIND_VARS = ("wind_speed_10m", "wind_direction_10m", "wind_gusts_10m")
CHUNK = 100                 # max locations per request
PAUSE_PER_LOCATION_S = 0.1  # ~600 location-calls/min, Open-Meteo's per-minute quota
CANCEL_FRACTION = 0.1       # resultant < this x mean speed -> use strongest model's direction


# ---- grid geometry -----------------------------------------------------------
def _axis(lo, hi, step):
    n = max(1, math.ceil((hi - lo) / step - 1e-9))
    return [round(lo + k * step, 4) for k in range(n + 1)]


def grid_points(bbox, step_deg):
    """(lats, lons), both ascending, covering bbox = [minLon, minLat, maxLon, maxLat]
    (the last row/column may overshoot the bbox by < step_deg)."""
    return _axis(bbox[1], bbox[3], step_deg), _axis(bbox[0], bbox[2], step_deg)


def grid_window(now_utc, trip_start, trip_end, tz, pad_hours=0, horizon_days=MEDIUM_RANGE_DAYS):
    """(start, end) UTC hours to fetch: the trip (local midnight of trip_start to
    local midnight after trip_end, plus pad_hours so late legs have wind data)
    clipped to [now floored to the hour, now + horizon_days]. None when the trip
    is over or starts beyond the horizon."""
    now = now_utc.astimezone(dt.timezone.utc).replace(minute=0, second=0, microsecond=0)
    t0 = dt.datetime.combine(trip_start, dt.time(), tzinfo=tz).astimezone(dt.timezone.utc)
    t1 = dt.datetime.combine(trip_end + dt.timedelta(days=1), dt.time(), tzinfo=tz) \
        .astimezone(dt.timezone.utc)
    if t1 <= now:
        return None
    start = max(t0, now)
    end = min(t1 + dt.timedelta(hours=pad_hours), now + dt.timedelta(days=horizon_days))
    return (start, end) if end > start else None


# ---- consensus ---------------------------------------------------------------
def consensus(speeds, dirs, gusts):
    """-> (tws, twd, gust, spread) from per-model lists (None = no data)."""
    sp = [(i, s) for i, s in enumerate(speeds) if s is not None]
    if not sp:
        return None, None, _max(gusts), None
    vals = [s for _, s in sp]
    tws = sum(vals) / len(vals)
    vecs = [(i, s, dirs[i]) for i, s in sp if dirs[i] is not None]
    twd = None
    if vecs:
        u = sum(-s * math.sin(math.radians(d)) for _, s, d in vecs) / len(vecs)
        v = sum(-s * math.cos(math.radians(d)) for _, s, d in vecs) / len(vecs)
        mean_sp = sum(s for _, s, _ in vecs) / len(vecs)
        if math.hypot(u, v) > CANCEL_FRACTION * mean_sp and mean_sp > 0:
            twd = math.degrees(math.atan2(-u, -v)) % 360
        else:  # near-cancelling (or calm): strongest model's direction, first wins ties
            twd = max(vecs, key=lambda x: (x[1], -x[0]))[2] % 360
    return tws, twd, _max(gusts), max(vals) - min(vals)


def _max(vals):
    vals = [v for v in vals if v is not None]
    return max(vals) if vals else None


# ---- fetching ----------------------------------------------------------------
def _chunks(points, size=None):
    size = size or CHUNK
    return [points[k:k + size] for k in range(0, len(points), size)]


def _request(url, chunk, start, end, extra, pause):
    """One multi-location request -> list of per-location dicts (input order)."""
    params = {"latitude": ",".join(str(p[0]) for p in chunk),
              "longitude": ",".join(str(p[1]) for p in chunk),
              "start_hour": f"{start:%Y-%m-%dT%H:00}", "end_hour": f"{end:%Y-%m-%dT%H:00}",
              "timezone": "UTC", "cell_selection": "sea", **extra}
    res = fetch(url, params)
    res = res if isinstance(res, list) else [res]  # one location -> bare dict
    if len(res) != len(chunk):
        raise ValueError(f"Open-Meteo returned {len(res)} locations for {len(chunk)} requested")
    if pause:
        time.sleep(pause)
    return res


def _series(hourly, var, model, n):
    """Hourly list for var from a response: 'var_model' key, else bare 'var'
    (single-model requests), else all-None."""
    for key in (f"{var}_{model}", var):
        if key in hourly:
            return hourly[key]
    return [None] * n


def fetch_wind_grid(bbox, start_utc, end_utc, step_deg=0.2, models=MEDIUM_MODELS,
                    with_waves=True, pause=None):
    """Fetch the consensus grid for [start_utc, end_utc] inclusive, hourly.
    pause: seconds between requests (default 0.1 s per location, ~Open-Meteo's quota)."""
    models = list(models)
    lats, lons = grid_points(bbox, step_deg)
    points = [(la, lo) for la in lats for lo in lons]  # row-major: index = i*len(lons)+j
    start = start_utc.astimezone(dt.timezone.utc).replace(minute=0, second=0, microsecond=0)
    end = end_utc.astimezone(dt.timezone.utc).replace(minute=0, second=0, microsecond=0)

    wind = []
    for ch in _chunks(points):
        wind += _request(WIND_URL, ch, start, end, {
            "hourly": ",".join(WIND_VARS), "models": ",".join(models), "wind_speed_unit": "kn"},
            PAUSE_PER_LOCATION_S * len(ch) if pause is None else pause)
    raw_times = wind[0]["hourly"]["time"]
    n = len(raw_times)
    times = [t if t.endswith("Z") else t + "Z" for t in raw_times]

    waves = None
    if with_waves:
        try:
            waves = []
            for ch in _chunks(points):
                waves += _request(MARINE_URL, ch, start, end, {"hourly": "wave_height"},
                                  PAUSE_PER_LOCATION_S * len(ch) if pause is None else pause)
        except Exception as e:  # waves are optional
            print(f"  wind_grid: marine fetch failed, hs = null: {e}", file=sys.stderr)
            waves = None

    def plane():
        return [[[None] * len(lons) for _ in lats] for _ in range(n)]
    tws, twd, gust, spread = plane(), plane(), plane(), plane()
    hs = plane() if waves is not None else None
    used = set()
    for k, loc in enumerate(wind):
        i, j = divmod(k, len(lons))
        h = loc["hourly"]
        per = {m: [_series(h, v, m, n) for v in WIND_VARS] for m in models}
        for m, (s, d, g) in per.items():
            if any(x is not None for x in s):
                used.add(m)
        for t in range(n):
            res = consensus([per[m][0][t] for m in models], [per[m][1][t] for m in models],
                            [per[m][2][t] for m in models])
            tws[t][i][j], twd[t][i][j], gust[t][i][j], spread[t][i][j] = res
        if waves is not None:
            wh = waves[k]["hourly"]
            idx = {t: x for x, t in enumerate(wh.get("time", []))}
            wv = wh.get("wave_height", [])
            for t in range(n):
                x = idx.get(raw_times[t])
                hs[t][i][j] = wv[x] if x is not None and x < len(wv) else None

    grid = {"lats": lats, "lons": lons, "times": times,
            "tws": tws, "twd": twd, "gust": gust, "spread": spread,
            "models": [m for m in models if m in used], "step_deg": step_deg,
            "fetched_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    if hs is not None:
        grid["hs"] = hs
    return grid


# ---- persistence -------------------------------------------------------------
def _round(x):
    if isinstance(x, float):
        return round(x, 1)
    if isinstance(x, list):
        return [_round(v) for v in x]
    if isinstance(x, dict):
        return {k: (v if k in ("lats", "lons") else _round(v)) for k, v in x.items()}
    return x


def save_grid(path, grid):
    """Gzipped JSON, numbers rounded to 1 decimal (axes kept exact), sorted keys,
    gzip mtime=0 -> identical bytes for identical grids."""
    data = json.dumps(_round(grid), sort_keys=True, separators=(",", ":")).encode()
    with open(path, "wb") as raw:
        with gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0, compresslevel=9) as gz:
            gz.write(data)


def load_grid(path):
    with gzip.open(path, "rt") as f:
        return json.load(f)


# ---- CLI ---------------------------------------------------------------------
def main(argv=None):
    import json as _json
    from forecast.config import COASTLINE_JSON
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--days", type=float, default=3, help="hours from now to fetch = days*24")
    ap.add_argument("--out", required=True)
    ap.add_argument("--step", type=float, default=0.2)
    ap.add_argument("--no-waves", action="store_true")
    a = ap.parse_args(argv)
    bbox = _json.load(open(COASTLINE_JSON))["bbox"]
    now = dt.datetime.now(dt.timezone.utc).replace(minute=0, second=0, microsecond=0)
    g = fetch_wind_grid(bbox, now, now + dt.timedelta(hours=round(a.days * 24)),
                        step_deg=a.step, with_waves=not a.no_waves)
    save_grid(a.out, g)
    import os
    print(f"wrote {a.out}: {len(g['lats'])}x{len(g['lons'])} pts, {len(g['times'])} h, "
          f"models={g['models']}, {os.path.getsize(a.out)} bytes")


if __name__ == "__main__":
    main()
