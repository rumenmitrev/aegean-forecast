"""HCMR Poseidon regional-model fetch and series parsing."""
import datetime as dt
import sys
import time

from forecast.config import (
    POSEIDON_BASE, POSEIDON_WAVE_MODEL, POSEIDON_WAVE_FIELDS,
    POSEIDON_WAVE_FALLBACK_OFFSETS_DEG, TRIP_TZ,
)
from forecast.util import fetch


def poseidon_forecast(model, lat, lon):
    """One HTTP call for a single point's short-range time series (3-hourly
    steps, UTC timestamps) from HCMR's regional model. Reuses fetch() with
    no query params since this API is purely path-based, unlike Open-Meteo.

    A short delay before each call: confirmed live during development that
    rapid-fire requests to this specific host can trip a transient 503 (rate
    limit or similar), recovering within ~15-30s -- a real, observed fragility
    unlike Open-Meteo/ECMWF's production infra elsewhere in this file. 7
    spots x 2 models = 14 calls/run; ~0.3s each adds a few seconds total,
    negligible for a once-daily job, cheap insurance against the same thing
    happening on the real run."""
    time.sleep(0.3)
    url = f"{POSEIDON_BASE}/{model}/{lat:.4f}/{lon:.4f}"
    for attempt in range(3):
        try:
            return fetch(url, {})
        except Exception as e:
            if attempt == 2:
                raise
            wait = 5 * (2 ** attempt)   # 5s, 10s
            print(f"  Poseidon {model} {lat}/{lon}: {e} — retrying in {wait}s ({attempt+1}/2)...",
                  file=sys.stderr)
            time.sleep(wait)


def parse_poseidon_series(data, fields):
    """[{"date": "...Z", "data": "v1,v2,..."}] -> [(local_datetime, {field:
    value})]. Converts HCMR's UTC timestamps to TRIP_TZ before any date-
    bucketing happens, matching trip_dates() for every other tier (whose
    timestamps arrive already localized, via Open-Meteo's timezone param).

    -999 is HCMR's own "no data" sentinel (confirmed from their own client
    code: `if(-999==x)return" - "`) -- e.g. a spot too close to shore for
    their wave grid. Converted to None here, not left as a real -999 value
    that would otherwise silently wreck every mean/min/max downstream."""
    out = []
    for entry in data:
        local_dt = dt.datetime.fromisoformat(entry["date"].replace("Z", "+00:00")).astimezone(TRIP_TZ)
        raw = entry.get("data")
        if not raw:
            continue
        values = [None if v in ("", None) or float(v) == -999 else float(v) for v in raw.split(",")]
        out.append((local_dt, dict(zip(fields, values))))
    return out


def poseidon_wave_forecast(lat, lon):
    """Wave point forecast with a small fallback search -- see
    POSEIDON_WAVE_FALLBACK_OFFSETS_DEG above for why this exists and why
    it's a short ordered list of candidates, not a kernel. Tries the exact
    point first; only if every timestep there is masked does it try each
    offset in turn, stopping at the first with any real data."""
    data = poseidon_forecast(POSEIDON_WAVE_MODEL, lat, lon)
    if any(v.get("wht") is not None for _, v in parse_poseidon_series(data, POSEIDON_WAVE_FIELDS)):
        return data
    for dlat, dlon in POSEIDON_WAVE_FALLBACK_OFFSETS_DEG:
        candidate = poseidon_forecast(POSEIDON_WAVE_MODEL, lat + dlat, lon + dlon)
        if any(v.get("wht") is not None for _, v in parse_poseidon_series(candidate, POSEIDON_WAVE_FIELDS)):
            print(f"  (wave: exact point masked, using a valid cell {dlat:+.2f},{dlon:+.2f} deg away instead)")
            return candidate
    return data  # every candidate masked too -- return the original (all-None) response
