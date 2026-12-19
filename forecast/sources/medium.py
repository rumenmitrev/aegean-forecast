"""Open-Meteo medium-range multi-model fetch (3x3 kernel)."""
from forecast.config import DAILY, MEDIUM_RANGE_DAYS, MEDIUM_MODELS, TRIP_TZ, CELL_SELECTION
from forecast.util import fetch, kernel_points


def medium_range(lat, lon):
    """One HTTP call for all 9 points of the 3x3 kernel around (lat, lon) --
    Open-Meteo accepts comma-separated multi-location lat/lon and returns a
    JSON array in the same order, so the wider kernel costs nothing extra in
    requests. Returns that list of 9 per-cell responses, consumed by
    extract_medium_records()."""
    points = kernel_points(lat, lon)
    return fetch("https://api.open-meteo.com/v1/forecast", {
        "latitude": ",".join(str(p[0]) for p in points),
        "longitude": ",".join(str(p[1]) for p in points),
        "daily": DAILY,
        "models": ",".join(MEDIUM_MODELS),
        "forecast_days": MEDIUM_RANGE_DAYS,
        "wind_speed_unit": "kn",
        "timezone": TRIP_TZ.key,
        "cell_selection": CELL_SELECTION,
    })
