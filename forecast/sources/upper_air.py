"""Upper-air (500 hPa) and convection (CAPE / SST-T850) fetches via Open-Meteo."""
import sys

from forecast.config import SPOTS, MEDIUM_RANGE_DAYS, TRIP_TZ, CELL_SELECTION
from forecast.util import fetch, deg_to_compass, circular_mean_deg


def fetch_500hpa(dates):
    """Daily-mean 500 hPa geopotential height (m), temperature (°C), wind
    speed (kt) and direction (°) for the central Aegean, from GFS (best
    pressure-level horizon among the configured models via Open-Meteo).
    Returns a dict {date_str: {z500, t500, ws500, wd500}} for trip dates
    that have data; empty dict on any failure."""
    coords = list(SPOTS.values())
    clat = round(sum(c[0] for c in coords) / len(coords), 2)
    clon = round(sum(c[1] for c in coords) / len(coords), 2)
    try:
        r = fetch("https://api.open-meteo.com/v1/forecast", {
            "latitude": clat, "longitude": clon,
            "hourly": "geopotential_height_500hPa,temperature_500hPa,windspeed_500hPa,winddirection_500hPa",
            "models": "gfs_seamless",
            "wind_speed_unit": "kn",
            "forecast_days": MEDIUM_RANGE_DAYS,
            "timezone": TRIP_TZ.key,
            "cell_selection": CELL_SELECTION,
        })
    except Exception as e:
        print(f"500 hPa fetch skipped: {e}", file=sys.stderr)
        return {}

    h = r.get("hourly", {})
    times = h.get("time", [])
    z_vals = h.get("geopotential_height_500hPa", [])
    t_vals = h.get("temperature_500hPa", [])
    ws_vals = h.get("windspeed_500hPa", [])
    wd_vals = h.get("winddirection_500hPa", [])

    date_set = {d.isoformat() if hasattr(d, "isoformat") else d for d in dates}
    day_buckets = {d: {"z": [], "t": [], "ws": [], "wd": []} for d in date_set}
    for i, ts in enumerate(times):
        day = ts[:10]
        if day not in day_buckets:
            continue
        b = day_buckets[day]
        if i < len(z_vals) and z_vals[i] is not None:  b["z"].append(z_vals[i])
        if i < len(t_vals) and t_vals[i] is not None:  b["t"].append(t_vals[i])
        if i < len(ws_vals) and ws_vals[i] is not None: b["ws"].append(ws_vals[i])
        if i < len(wd_vals) and wd_vals[i] is not None: b["wd"].append(wd_vals[i])

    out = {}
    for day, b in day_buckets.items():
        if not b["z"]:
            continue
        out[day] = {
            "z500": round(sum(b["z"]) / len(b["z"])),
            "t500": round(sum(b["t"]) / len(b["t"]), 1) if b["t"] else None,
            "ws500": round(sum(b["ws"]) / len(b["ws"])) if b["ws"] else None,
            "wd500": deg_to_compass(circular_mean_deg(b["wd"])) if b["wd"] else None,
        }
    return out


def fetch_convection(dates):
    """Daily convection indicators: worst-case CAPE and SST-T850 across all
    spots (squalls are local; a centroid average can hide a dangerous spot).
    One batched Open-Meteo call fetches all spots at once.

    Uses daily-max CAPE and daily-min T850 (coldest air = worst instability).
    SST is the last available value from the marine forecast, carried forward
    for dates beyond that horizon (changes slowly in autumn).

    Thresholds (Mediterranean): CAPE > 500 J/kg = moderate convective
    potential; SST-T850 > 13°C = elevated waterspout / squall risk.
    Note: GFS CAPE has low skill beyond ~5 days; treat it as a rough signal."""
    spot_list = list(SPOTS.values())
    lats = ",".join(str(c[0]) for c in spot_list)
    lons = ",".join(str(c[1]) for c in spot_list)
    out = {}

    try:
        r1 = fetch("https://api.open-meteo.com/v1/forecast", {
            "latitude": lats, "longitude": lons,
            "daily": "cape_max",
            "hourly": "temperature_850hPa",
            "models": "gfs_seamless",
            "forecast_days": MEDIUM_RANGE_DAYS,
            "timezone": TRIP_TZ.key,
            "cell_selection": CELL_SELECTION,
        })
        # Normalise single-location response to list
        if isinstance(r1, dict):
            r1 = [r1]
        # Worst (max) CAPE across spots per day
        cape_by_date = {}
        for spot_data in r1:
            for t, v in zip(spot_data["daily"]["time"], spot_data["daily"]["cape_max"]):
                if v is not None:
                    cape_by_date[t] = max(cape_by_date.get(t, 0), v)
        # Min T850 across spots per day (coldest air = worst instability)
        t850_min_by_date = {}
        for spot_data in r1:
            for t, v in zip(spot_data["hourly"]["time"], spot_data["hourly"]["temperature_850hPa"]):
                if v is None:
                    continue
                day = t[:10]
                if day not in t850_min_by_date or v < t850_min_by_date[day]:
                    t850_min_by_date[day] = v
    except Exception as e:
        print(f"Convection CAPE/T850 fetch skipped: {e}", file=sys.stderr)
        return {}

    # SST: single central point is fine (varies little over 150 km in autumn).
    # SST: daily mean where the marine model has data, last available value
    # carried forward for dates beyond that horizon (changes slowly in autumn).
    sst_by_date = {}   # date -> (value, is_carried_forward)
    try:
        coords = list(SPOTS.values())
        clat = round(sum(c[0] for c in coords) / len(coords), 2)
        clon = round(sum(c[1] for c in coords) / len(coords), 2)
        r2 = fetch("https://marine-api.open-meteo.com/v1/marine", {
            "latitude": clat, "longitude": clon,
            "hourly": "sea_surface_temperature",
            "forecast_days": MEDIUM_RANGE_DAYS,
            "timezone": TRIP_TZ.key,
            "cell_selection": CELL_SELECTION,
        })
        # Build daily means from hourly data
        day_vals: dict = {}
        sst_last = sst_last_date = None
        for t, v in zip(r2["hourly"]["time"], r2["hourly"]["sea_surface_temperature"]):
            if v is None:
                continue
            day = t[:10]
            day_vals.setdefault(day, []).append(v)
            if sst_last_date is None or day >= sst_last_date:
                sst_last_date = day
                sst_last = v  # keep updating; last non-None is carry-forward value
        for day, vals in day_vals.items():
            sst_by_date[day] = (round(sum(vals) / len(vals), 1), False)
        # Fill trip dates beyond marine horizon using carry-forward
        date_set_temp = {d.isoformat() if hasattr(d, "isoformat") else d for d in dates}
        if sst_last is not None:
            for date in date_set_temp:
                if date not in sst_by_date:
                    sst_by_date[date] = (round(sst_last, 1), True)
    except Exception as e:
        print(f"Convection SST fetch skipped: {e}", file=sys.stderr)

    date_set = {d.isoformat() if hasattr(d, "isoformat") else d for d in dates}
    for date in date_set:
        cape = cape_by_date.get(date)
        t850 = t850_min_by_date.get(date)
        if t850 is not None:
            t850 = round(t850, 1)
        sst_entry = sst_by_date.get(date)
        sst = sst_entry[0] if sst_entry else None
        sst_cf = sst_entry[1] if sst_entry else False
        delta = round(sst - t850, 1) if sst is not None and t850 is not None else None
        out[date] = {
            "cape": round(cape) if cape is not None else None,
            "t850": t850, "sst": sst,
            "sstCarriedForward": sst_cf,
            "delta": delta,
        }
    return out
