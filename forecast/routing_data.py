"""Data the weather router needs, prepared by the forecast run: the hourly
most-probable wind grid (site/wind_grid.json) and the dashboard's
payload["routing"] block. Orchestration lives in aegean_forecast.main()."""
import gzip
import json
import os
import pathlib
import sys

from forecast import history, trend
from forecast.gridblend import blend_grids
from forecast.sources import wind_grid

GRID_FILE = "wind_grid.json"


def _read_cache(cache_dir):
    """[(path, grid)] for every readable cached grid (unreadable ones ignored)."""
    found = []
    if not os.path.isdir(str(cache_dir)):
        return found
    for fn in sorted(os.listdir(str(cache_dir))):
        if not fn.endswith(".json.gz"):
            continue
        path = os.path.join(str(cache_dir), fn)
        try:
            g = wind_grid.load_grid(path)
            history.parse_stamp(str(g["fetched_at"]).replace("Z", "+00:00"))
            g["lats"], g["lons"], g["times"], g["tws"], g["twd"]  # noqa: B018
            found.append((path, g))
        except Exception as e:
            print(f"  grid cache: ignoring {fn}: {e}", file=sys.stderr)
    found.sort(key=lambda pg: history.parse_stamp(pg[1]["fetched_at"].replace("Z", "+00:00")))
    return found


def prune_cache(cache_dir, trip_start, trip_end, keep):
    """Keep the newest `keep` grids of this trip window, delete the rest
    (other trips' grids included). Unreadable files are left alone."""
    window = {"trip_start": str(trip_start), "trip_end": str(trip_end)}
    same = [(p, g) for p, g in _read_cache(cache_dir)
            if all(g.get(k) == v for k, v in window.items())]
    stale = [p for p, g in _read_cache(cache_dir)
             if not all(g.get(k) == v for k, v in window.items())]
    for p in stale + [p for p, _ in same[:max(len(same) - keep, 0)]]:
        try:
            os.remove(p)
        except OSError as e:
            print(f"  grid cache: could not delete {p}: {e}", file=sys.stderr)
    return [g for _, g in same[-keep:]] if keep > 0 else []


def update_wind_grid(now, run_stamp, trip_start, trip_end, tz, bbox, models, trend_area,
                     step_deg, pad_hours, keep_runs, cache_dir, site_dir, fetch=None):
    """Fetch this run's grid, cache it, blend the cached runs, write
    site_dir/wind_grid.json. -> info dict for payload["routing"]["grid"], or
    None (window closed, or nothing usable). Never raises: failures go to stderr."""
    window = wind_grid.grid_window(now, trip_start, trip_end, tz, pad_hours)
    if window is None:
        return None
    start, end = window
    fetch = fetch or wind_grid.fetch_wind_grid
    cache_dir = pathlib.Path(cache_dir)
    try:
        grid = fetch(bbox, start, end, step_deg=step_deg, models=models)
        grid["trip_start"], grid["trip_end"] = str(trip_start), str(trip_end)
        cache_dir.mkdir(parents=True, exist_ok=True)
        wind_grid.save_grid(cache_dir / (history._safe_stamp(run_stamp) + ".json.gz"), grid)
    except Exception as e:
        print(f"Wind grid: fetch failed ({e}); using cached runs, if any.", file=sys.stderr)
    try:
        grids = prune_cache(cache_dir, trip_start, trip_end, keep_runs)
        if not grids:
            return None
        half_life = trend.settings_from_area(trend_area)["half_life_hours"]
        blend = blend_grids(grids, run_stamp, half_life)
        site_dir = pathlib.Path(site_dir)
        site_dir.mkdir(exist_ok=True)
        path = site_dir / GRID_FILE
        path.write_text(json.dumps(wind_grid._round(blend), sort_keys=True,
                                   separators=(",", ":")), encoding="utf-8")
    except Exception as e:
        print(f"Wind grid: blend/write failed ({e}); continuing without a grid.", file=sys.stderr)
        return None
    size = path.stat().st_size
    gz = len(gzip.compress(path.read_bytes(), 6, mtime=0))
    info = {"url": GRID_FILE, "start": blend["times"][0], "end": blend["times"][-1],
            "models": blend["models"], "runsBlended": blend["runs_blended"],
            "stepDeg": blend["step_deg"]}
    print(f"Wind grid: {len(blend['lats'])}x{len(blend['lons'])} points, {len(blend['times'])} h, "
          f"models {'/'.join(blend['models'])}, {blend['runs_blended']} run(s) blended, "
          f"{size // 1024} kB ({gz // 1024} kB compressed) -> {path.name}")
    return info


def default_stops(spots, trip_start):
    """First spot -> last spot, first stop departing on trip_start."""
    names = list(spots)
    a, b = names[0], names[-1]
    return [{"name": a, "lat": spots[a][0], "lon": spots[a][1], "depart": str(trip_start)},
            {"name": b, "lat": spots[b][0], "lon": spots[b][1]}]


def _close(a, b, nm=0.1):
    import math
    dy = (b["lat"] - a["lat"]) * 60
    dx = (b["lon"] - a["lon"]) * 60 * math.cos(math.radians((a["lat"] + b["lat"]) / 2))
    return math.hypot(dx, dy) < nm


def grid_note(days_out, medium_range_days, trip_start, trip_over=False):
    """Why there is no grid (phrased like the other tiers' "opens ~" notes)."""
    if trip_over:
        return "Routing closed -- the trip is over"
    if days_out > medium_range_days:
        opens = trip_start - __import__("datetime").timedelta(days=medium_range_days)
        return f"Routing opens ~{opens} ({medium_range_days} days before the trip)"
    return "Routing wind grid not available this run -- rerun the forecast"


def build_routing_payload(routing, spots, trip_start, grid_info, opens_note):
    """payload["routing"]: boat, limits, settings, stops, circular, grid, gridNote."""
    stops = routing.get("stops")
    if not stops or len(stops) < 2:
        stops = default_stops(spots, trip_start)
    else:
        stops = [dict(s) for s in stops]
        if "depart" not in stops[0]:
            stops[0]["depart"] = str(trip_start)
    return {
        "boat": routing.get("boat"),
        "limits": routing.get("limits"),
        "settings": {k: routing.get(k) for k in ("land_clearance_nm", "waypoint_radius_nm",
                                                 "time_step_min", "heading_step_deg")},
        "stops": stops,
        "circular": _close(stops[0], stops[-1]),
        "grid": grid_info,
        "gridNote": None if grid_info else opens_note,
    }
