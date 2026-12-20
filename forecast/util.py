"""Generic pure helpers: bearings/compass maths, number formatting, trip-date
iteration, the 3x3 sampling kernel, and the shared HTTP fetch() retry helper."""
import datetime as dt
import math
import sys
import time

import requests

from forecast.config import KERNEL_OFFSETS, KERNEL_STEP_DEG, SPOTS, TRIP_END, TRIP_START, TRIP_TZ


def kernel_points(lat, lon):
    """3x3 grid of (lat, lon) pairs around a spot, row-major (dlat outer,
    dlon inner) so index 4 (of 9) is always the exact-point center cell."""
    return [(round(lat + dlat, 4), round(lon + dlon, 4))
            for dlat in KERNEL_OFFSETS for dlon in KERNEL_OFFSETS]


def kernel_span_km():
    """Approximate (north-south, east-west) edge-to-edge km span of the 3x3
    kernel at these spots' average latitude -- for the human-readable
    descriptions in console output and the Claude prompt only, not used in
    any actual calculation. A degree of latitude is ~111km everywhere; a
    degree of longitude shrinks by cos(latitude), which is why the two
    numbers differ."""
    avg_lat = mean([lat for lat, lon in SPOTS.values()])
    span_deg = KERNEL_STEP_DEG * 2
    return span_deg * 111.0, span_deg * 111.0 * math.cos(math.radians(avg_lat))


def deg_to_compass(d):
    if d is None:
        return "-"
    return ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE",
            "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"][int((d + 11.25) // 22.5) % 16]


def angular_diff(a, b):
    if a is None or b is None:
        return None
    return abs((a - b + 180) % 360 - 180)


def circular_mean_deg(values, min_r=0.15):
    """Circular mean of bearings. Returns None when the resultant vector is
    too short (min_r < 1.0), meaning the directions are too scattered to
    summarise as a single bearing -- e.g. NE+SW. Caller should render None
    as 'VAR' rather than missing data."""
    vals = [v for v in values if v is not None]
    if not vals:
        return None
    x = sum(math.cos(math.radians(v)) for v in vals)
    y = sum(math.sin(math.radians(v)) for v in vals)
    r = math.hypot(x, y) / len(vals)
    if r < min_r:
        return None
    return math.degrees(math.atan2(y, x)) % 360


def mean(values):
    vals = [v for v in values if v is not None]
    return sum(vals) / len(vals) if vals else None


def fmt_num(v, width=5, decimals=0):
    return f"{v:{width}.{decimals}f}" if v is not None else f"{'-':>{width}}"


def fnum(v, decimals=1):
    return f"{v:.{decimals}f}" if v is not None else "-"


def now_athens_date():
    # Name is stale after a NEW AREA change (behavior already follows TRIP_TZ,
    # wherever that points) -- harmless to leave, or rename at your leisure.
    return dt.datetime.now(TRIP_TZ).date()


def trip_dates(times):
    for i, day in enumerate(times):
        date = dt.date.fromisoformat(day)
        if TRIP_START <= date <= TRIP_END:
            yield i, day


def fetch(url, params, attempts=3):
    # Open-Meteo occasionally times out or 5xxs on the batched kernel calls;
    # without a retry one slow response blanks a whole spot for the run.
    for attempt in range(attempts):
        try:
            # 60s: the 9-point x 3-model medium-range batch has timed out at
            # 30s three times running (26 Sep CI run lost Keramoti entirely).
            r = requests.get(url, params=params, timeout=60)
            # 429: Open-Meteo's per-minute quota counts every kernel point
            # (9 per spot per call), so a route with many spots can trip it
            # mid-run -- wait out the minute instead of losing the spot.
            if r.status_code == 429 and attempt < attempts - 1:
                wait = int(r.headers.get("Retry-After", 60))
                print(f"  429 rate-limited by {url.split('/')[2]}; waiting {wait}s "
                      f"(retry {attempt + 1}/{attempts - 1})...", file=sys.stderr)
                time.sleep(wait)
                continue
            if r.status_code < 500 or attempt == attempts - 1:
                r.raise_for_status()
                return r.json()
        except (requests.Timeout, requests.ConnectionError):
            if attempt == attempts - 1:
                raise
        time.sleep(5 * (attempt + 1))


def all_dates():
    dates, d = [], TRIP_START
    while d <= TRIP_END:
        dates.append(d.isoformat())
        d += dt.timedelta(days=1)
    return dates


TRIP_OVER_NOTE = "Trip is over -- no forecast for past dates"


def trip_phase(today):
    """'before', 'during' (today within trip_start..trip_end) or 'after' the trip."""
    if today < TRIP_START:
        return "before"
    return "during" if today <= TRIP_END else "after"
