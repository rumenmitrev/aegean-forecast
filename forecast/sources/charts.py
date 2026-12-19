"""ECMWF OpenCharts synoptic chart lookup and download."""
import re
import sys
import time

import requests

from forecast.config import CHART_PROJECTION, CHART_PRODUCT


def opencharts_product(product, valid_time=None, projection=CHART_PROJECTION, base_time=None):
    params = {"projection": projection}
    if valid_time:
        params["valid_time"] = valid_time
    if base_time:
        params["base_time"] = base_time
    url = f"https://charts.ecmwf.int/opencharts-api/v1/products/{product}/"
    for attempt in range(4):
        r = requests.get(url, params=params, timeout=30)
        if r.status_code == 429 and attempt < 3:
            wait = int(r.headers.get("Retry-After", 10 * (2 ** attempt)))
            print(f"  ECMWF 429 rate-limit; waiting {wait}s (retry {attempt + 1}/3)...", file=sys.stderr)
            time.sleep(wait)
            continue
        if r.status_code in (400, 404):
            # These carry a JSON error body (e.g. the list of valid timestamps)
            # that chart_for_date needs -- don't let raise_for_status() eat it.
            return r.json()
        r.raise_for_status()
        return r.json()


def chart_link(data):
    """Pull (href, description) out of an opencharts response, or None if
    the response doesn't have the shape we expect."""
    link = data.get("data", {}).get("link", {}).get("href")
    desc = data.get("data", {}).get("attributes", {}).get("description")
    return (link, desc) if link and desc else None


_OPENCHARTS_TS = r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z)"
_long_base_time_cache = {}


def long_range_base_time(product):
    """Newest 00Z/12Z base time for `product`, or None. With no base_time,
    opencharts serves the newest run -- which is a 06Z/18Z run for half the
    day, and those only reach +144h vs +240h for 00Z/12Z. Asking for an
    impossible base_time makes the error body list the real ones."""
    if product not in _long_base_time_cache:
        data = opencharts_product(product, base_time="1900-01-01T00:00:00Z")
        times = re.findall(_OPENCHARTS_TS, str(data.get("error", "")))
        long_runs = sorted(t for t in times if t[11:13] in ("00", "12"))
        _long_base_time_cache[product] = long_runs[-1] if long_runs else None
    return _long_base_time_cache[product]


# product -> last valid time the newest (no base_time) run reaches, learned
# from the first failed lookup's error body; later dates past it skip
# straight to the 00Z/12Z run instead of spending a request (ECMWF 429s).
_latest_run_reach = {}


def _chart_from_base(date, product, base_time):
    data = opencharts_product(product, f"{date.isoformat()}T00:00:00Z", base_time=base_time)
    result = chart_link(data) if "error" not in data else None
    if result:
        return result

    # Exact midnight step may be missing; retry with the latest step ECMWF
    # actually published for this calendar date (still lists later dates too).
    timestamps = re.findall(_OPENCHARTS_TS, str(data.get("error", "")))
    if base_time is None and timestamps:
        _latest_run_reach[product] = max(timestamps)
    same_day = [t for t in timestamps if t.startswith(date.isoformat())]
    if same_day:
        data = opencharts_product(product, same_day[-1], base_time=base_time)
        return chart_link(data) if "error" not in data else None
    return None


def chart_for_date(date, product=None):
    """(image_url, description) for the ECMWF synoptic chart valid on `date`,
    or (None, reason) once `date` is beyond the current forecast horizon.
    Tries the newest run first, then the newest 00Z/12Z run (longer reach)."""
    if product is None:
        product = CHART_PRODUCT
    reach = _latest_run_reach.get(product)
    if reach is None or date.isoformat() <= reach[:10]:
        result = _chart_from_base(date, product, None)
        if result:
            return result
    base_time = long_range_base_time(product)
    if base_time:
        result = _chart_from_base(date, product, base_time)
        if result:
            return result
    return None, "beyond current forecast horizon"


def save_chart(url, dest):
    r = requests.get(url, timeout=30)
    r.raise_for_status()
    dest.write_bytes(r.content)
