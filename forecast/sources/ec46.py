"""Open-Meteo seasonal (EC46 ensemble-mean) fetch."""
from forecast.config import DAILY, EXTENDED_RANGE_DAYS, TRIP_TZ, CELL_SELECTION
from forecast.util import fetch


def ec46(lat, lon):
    return fetch("https://seasonal-api.open-meteo.com/v1/seasonal", {
        "latitude": lat, "longitude": lon,
        "daily": DAILY,
        "models": "ecmwf_ec46_ensemble_mean",
        "forecast_days": EXTENDED_RANGE_DAYS,
        "wind_speed_unit": "kn",
        "timezone": TRIP_TZ.key,
        "cell_selection": CELL_SELECTION,
    })
