"""Open-Meteo marine (sea state) fetch. fill_sea_state_gaps stays in aegean_forecast.py:
it post-processes via extract_sea_state_records (not yet extracted), and importing that
from here would be circular."""
from forecast.config import SEA_DAILY, MEDIUM_RANGE_DAYS, TRIP_TZ, CELL_SELECTION
from forecast.util import fetch, kernel_points


def sea_state(lat, lon, model=None):
    """One HTTP call for all 9 points of the 3x3 kernel around (lat, lon) --
    same batching as medium_range(). Marine has no per-model consensus step
    (single model, "best_match" unless `model` names one), so the kernel
    here is the only combining -- see extract_sea_state_records()."""
    points = kernel_points(lat, lon)
    params = {
        "latitude": ",".join(str(p[0]) for p in points),
        "longitude": ",".join(str(p[1]) for p in points),
        "daily": SEA_DAILY,
        "forecast_days": MEDIUM_RANGE_DAYS,
        "timezone": TRIP_TZ.key,
        "cell_selection": CELL_SELECTION,
    }
    if model:
        params["models"] = model
    return fetch("https://marine-api.open-meteo.com/v1/marine", params)


# best_match resolves to Meteo-France MFWAM in the Aegean, which stops ~9-10
# days out; ECMWF WAM runs the full 15 days. Trip dates best_match leaves
# blank are filled from it, tagged by `source` so the dashboard marks them.
SEA_FILL_MODEL = "ecmwf_wam025"
SEA_FILL_LABEL = "ECMWF WAM"
