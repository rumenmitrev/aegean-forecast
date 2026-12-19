#!/usr/bin/env python3
"""Fetch ONE hourly wind(+wave) forecast grid from Open-Meteo for the coastline bbox.

Writes router/fixtures/grid_<date>.json.gz in the router grid format:
  {meta, lats[asc], lons[asc], times[ISO UTC], tws[t][i][j] kn, twd[t][i][j] deg FROM, gust, hs (m, null on land)}
Usage: python3 router/fetch_grid_fixture.py
"""
import gzip, json, math, os, sys, time, datetime as dt
import requests

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
STEP = 0.2
HOURS = 72
CHUNK = 100

bbox = json.load(open(os.path.join(ROOT, "coastline.json")))["bbox"]
def axis(lo, hi):
    n = math.ceil((hi - lo) / STEP - 1e-9)
    return [round(lo + k * STEP, 4) for k in range(n + 1)]
lats, lons = axis(bbox[1], bbox[3]), axis(bbox[0], bbox[2])
pts = [(la, lo) for la in lats for lo in lons]
print(f"grid {len(lats)} x {len(lons)} = {len(pts)} points", file=sys.stderr)

def get(url, params):
    for attempt in range(6):
        r = requests.get(url, params=params, timeout=60, headers={"User-Agent": "sailing-router-fixture/1.0"})
        if r.status_code == 429:
            wait = float(r.headers.get("Retry-After", 5 * (attempt + 1)))
            print(f"429, sleeping {wait}s", file=sys.stderr); time.sleep(wait); continue
        r.raise_for_status()
        return r.json()
    raise RuntimeError("too many retries")

def fetch(url, hourly, extra):
    out = []
    for k in range(0, len(pts), CHUNK):
        chunk = pts[k:k + CHUNK]
        params = dict(latitude=",".join(f"{p[0]}" for p in chunk), longitude=",".join(f"{p[1]}" for p in chunk),
                      hourly=hourly, timezone="UTC", forecast_days=4, **extra)
        res = get(url, params)
        out += res if isinstance(res, list) else [res]
        time.sleep(1)
    return out

wind = fetch("https://api.open-meteo.com/v1/forecast", "wind_speed_10m,wind_direction_10m,wind_gusts_10m",
             dict(models="ecmwf_ifs025", wind_speed_unit="kn", cell_selection="sea"))
try:
    wave = fetch("https://marine-api.open-meteo.com/v1/marine", "wave_height", dict(cell_selection="sea"))
except Exception as e:  # waves are optional
    print("marine fetch failed, hs = null:", e, file=sys.stderr); wave = None

alltimes = wind[0]["hourly"]["time"]
now = dt.datetime.now(dt.timezone.utc).replace(minute=0, second=0, microsecond=0)
i0 = next((i for i, t in enumerate(alltimes) if dt.datetime.fromisoformat(t).replace(tzinfo=dt.timezone.utc) >= now), 0)
sl = slice(i0, i0 + HOURS + 1)
times = [t + ":00Z" if len(t) == 16 else t for t in alltimes[sl]]

def r1(v): return None if v is None else round(v, 1)
def cube(results, key, wmap=None):
    res = []
    for ti in range(len(times)):
        plane = []
        for i in range(len(lats)):
            row = []
            for j in range(len(lons)):
                h = results[i * len(lons) + j]["hourly"]
                if key not in h: row.append(None); continue
                row.append(r1(h[key][sl][ti]))
            plane.append(row)
        res.append(plane)
    return res

grid = {
    "meta": {"source": "Open-Meteo (ecmwf_ifs025 wind, marine wave_height)", "recorded_utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
             "spacing_deg": STEP, "bbox": bbox, "units": {"tws": "kn", "twd": "deg from", "hs": "m"}},
    "lats": lats, "lons": lons, "times": times,
    "tws": cube(wind, "wind_speed_10m"), "twd": cube(wind, "wind_direction_10m"), "gust": cube(wind, "wind_gusts_10m"),
}
if wave: grid["hs"] = cube(wave, "wave_height")
name = os.path.join(HERE, "fixtures", f"grid_{now.strftime('%Y-%m-%d')}.json.gz")
os.makedirs(os.path.dirname(name), exist_ok=True)
with gzip.open(name, "wt") as f: json.dump(grid, f, separators=(",", ":"))
print("wrote", name, os.path.getsize(name), "bytes", times[0], "->", times[-1])
