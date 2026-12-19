"""Turning raw API responses into per-spot daily records, and records into runs.csv rows."""
from forecast.config import (
    DIR_FLAG_MIN_WIND_KT, MEDIUM_MODELS, POSEIDON_MS_TO_KT, POSEIDON_WAVE_FIELDS,
    POSEIDON_WAVE_MODEL, POSEIDON_WIND_FIELDS, POSEIDON_WIND_MODEL, SPREAD_DIR_DEG,
    SPREAD_WIND_KT, TRIP_END, TRIP_START,
)
from forecast.util import angular_diff, circular_mean_deg, mean, trip_dates
from forecast.sources.poseidon import parse_poseidon_series


def extract_ec46_records(name, data):
    d = data["daily"]
    out = []
    for i, day in trip_dates(d["time"]):
        g = lambda k: d.get(k, [None] * len(d["time"]))[i]
        out.append({
            "spot": name, "date": day, "source": "ec46",
            "wind_mean": g("wind_speed_10m_mean"), "wind_max": g("wind_speed_10m_max"),
            "gust": g("wind_gusts_10m_max"), "dir": g("wind_direction_10m_dominant"),
            "rain": g("precipitation_sum"),
            "temp_lo": g("temperature_2m_min"), "temp_hi": g("temperature_2m_max"),
        })
    return out


def extract_medium_records(name, cells):
    """cells: the 9 kernel-point responses from medium_range(), in
    kernel_points() order. For each model, combine across the 9 cells first
    -- MEAN for wind/temp/rain/direction (smooths single-cell grid noise),
    MAX for gust (a worst-case figure -- averaging it away would blunt real
    local peaks instead of surfacing them). Everything below this point is
    unchanged from before the kernel: it just receives per-model values that
    are now kernel-combined instead of single-cell, and still averages
    (wind/temp/rain/direction) or worst-cases (gust) those across the three
    models the same way, with the same disagreement flag."""
    ref_time = cells[len(cells) // 2]["daily"]["time"]
    out = []
    for i, day in trip_dates(ref_time):
        per_model = {}
        for m in MEDIUM_MODELS:
            def series(key, _cells=cells, _i=i, _m=m):
                return [c["daily"].get(f"{key}_{_m}", [None] * len(ref_time))[_i] for c in _cells]
            cell_gusts = [v for v in series("wind_gusts_10m_max") if v is not None]
            per_model[m] = {
                "wind_mean": mean(series("wind_speed_10m_mean")),
                "wind_max": mean(series("wind_speed_10m_max")),
                "gust": max(cell_gusts) if cell_gusts else None,
                "dir": circular_mean_deg(series("wind_direction_10m_dominant")),
                "rain": mean(series("precipitation_sum")),
                "temp_lo": mean(series("temperature_2m_min")),
                "temp_hi": mean(series("temperature_2m_max")),
            }
        speeds = [v["wind_mean"] for v in per_model.values() if v["wind_mean"] is not None]
        dirs = [v["dir"] for v in per_model.values() if v["dir"] is not None]
        gusts = [v["gust"] for v in per_model.values() if v["gust"] is not None]
        maxes = [v["wind_max"] for v in per_model.values() if v["wind_max"] is not None]

        flags = []
        if len(speeds) >= 2 and (max(speeds) - min(speeds)) > SPREAD_WIND_KT:
            flags.append("wind")
        # Only compare directions between models that are actually blowing
        # above the minimum threshold -- a near-calm model's arbitrary bearing
        # should not trigger a direction flag.
        active_dirs = [v["dir"] for v in per_model.values()
                       if v.get("wind_mean") is not None
                       and v["wind_mean"] >= DIR_FLAG_MIN_WIND_KT
                       and v.get("dir") is not None]
        dir_diffs = [angular_diff(a, b) for idx, a in enumerate(active_dirs) for b in active_dirs[idx + 1:]]
        if len(active_dirs) >= 2 and any(x is not None and x > SPREAD_DIR_DEG for x in dir_diffs):
            flags.append("dir")

        max_dir_diff = max((x for x in dir_diffs if x is not None), default=None)
        # Strict min_r=0.5 here only: we want VAR when the models disagree on
        # direction, not as a default for per-model kernel averages, Poseidon
        # daily means, or the 500 hPa flow (all use the default 0.15).
        dir_mean = circular_mean_deg(dirs, min_r=0.5)
        out.append({
            "spot": name, "date": day, "source": "medium",
            "wind_mean": mean([v["wind_mean"] for v in per_model.values()]),
            "wind_max": mean([v["wind_max"] for v in per_model.values()]),
            "gust": max(gusts) if gusts else None,
            "dir": dir_mean,
            # True when directions exist but cancel out (opposed/scattered models).
            # Lets the dashboard distinguish VAR from genuinely missing data.
            "dir_var": dir_mean is None and len(dirs) >= 2,
            "rain": mean([v["rain"] for v in per_model.values()]),
            "temp_lo": mean([v["temp_lo"] for v in per_model.values()]),
            "temp_hi": mean([v["temp_hi"] for v in per_model.values()]),
            "flag": "+".join(flags),
            # min-max across models -- shown instead of the bare mean when the
            # "wind" flag fires, since e.g. mean(6, 20) = 13 misrepresents both.
            "wind_span": (min(speeds), max(speeds)) if speeds else None,
            # Same span for the daily max wind, so the Wind (max) card can
            # show it on wind-flagged days instead of a mean that sits below
            # the windier model's *mean* (e.g. max 14 vs mean span 6-18).
            "wind_max_span": (min(maxes), max(maxes)) if len(maxes) >= 2 else None,
            "gust_span": (min(gusts), max(gusts)) if len(gusts) >= 2 else None,
            "dir_spread": round(max_dir_diff) if max_dir_diff is not None else None,
            # Drop models where every field is None (beyond their forecast horizon).
            "per_model": {m: v for m, v in per_model.items()
                          if any(val is not None for val in v.values())},
        })
    return out


def extract_sea_state_records(name, cells):
    """cells: the 9 kernel-point marine responses from sea_state(), in
    kernel_points() order. Wave height is the kernel MAX -- same reasoning
    as gust in extract_medium_records(): a boat crossing this patch of sea
    can meet the roughest cell in it, not just the exact-point one, so
    averaging it away would understate the real worst case. Period and
    direction are the kernel mean -- less clearly a worst-case quantity, so
    smoothed like wind/temp/rain rather than maxed like wave/gust."""
    ref_time = cells[len(cells) // 2]["daily"]["time"]
    out = []
    for i, day in trip_dates(ref_time):
        def series(key, _cells=cells, _i=i):
            return [c["daily"].get(key, [None] * len(ref_time))[_i] for c in _cells]
        waves = [v for v in series("wave_height_max") if v is not None]
        out.append({
            "spot": name, "date": day, "source": "best_match",
            "wave": max(waves) if waves else None,
            "period": mean(series("wave_period_max")),
            "dir": circular_mean_deg(series("wave_direction_dominant")),
        })
    return out


def extract_poseidon_records(name, wind_data, wave_data):
    """Daily aggregate from HCMR's 3-hourly point series -- single point, no
    3x3 kernel (this is a small, independent additive tier, not folded into
    the medium-range kernel/consensus machinery tiers 2-3 use). wind_mean/
    dir/rain/temp are the day's mean/circular-mean/sum/min-max, matching the
    semantics of the same-named fields elsewhere. wind_max is the day's
    highest 3-hourly sample -- HCMR's model has no separate gust field, so
    this is deliberately labeled 'wind_max', not 'gust', to avoid implying a
    value HCMR doesn't actually provide. Wave height is the day's max (same
    worst-case-matters reasoning as gust/wave elsewhere); HCMR's wave model
    gives no period, so there's no wave-period figure for this tier."""
    wind_series = parse_poseidon_series(wind_data, POSEIDON_WIND_FIELDS)
    wave_series = parse_poseidon_series(wave_data, POSEIDON_WAVE_FIELDS)

    by_day = {}
    for local_dt, vals in wind_series:
        date = local_dt.date()
        if TRIP_START <= date <= TRIP_END:
            by_day.setdefault(date, {"wind": [], "wave": []})["wind"].append(vals)
    for local_dt, vals in wave_series:
        date = local_dt.date()
        if TRIP_START <= date <= TRIP_END:
            by_day.setdefault(date, {"wind": [], "wave": []})["wave"].append(vals)

    out = []
    for date in sorted(by_day):
        wind_vals, wave_vals = by_day[date]["wind"], by_day[date]["wave"]
        speeds_kt = [v["w10"] * POSEIDON_MS_TO_KT for v in wind_vals if v.get("w10") is not None]
        # wangle is the direction the wind blows TO; convert to FROM (meteorological
        # standard) by adding 180°, confirmed by cross-check with Open-Meteo GFS.
        dirs = [(v["wangle"] + 180) % 360 for v in wind_vals if v.get("wangle") is not None]
        rains = [v["rain"] for v in wind_vals if v.get("rain") is not None]
        temps = [v["t2m"] for v in wind_vals if v.get("t2m") is not None]
        waves = [v["wht"] for v in wave_vals if v.get("wht") is not None]
        # Paired with wht's own validity, not checked independently -- a
        # masked/land wave cell (wht is None) still reports a wangle value
        # (observed: a uniform 0 rather than -999), which would otherwise
        # read as a real "due north" direction for a wave that doesn't exist.
        # WW3 wangle is also propagation direction (TO); convert to FROM for consistency.
        wave_dirs = [(v["wangle"] + 180) % 360 for v in wave_vals if v.get("wht") is not None and v.get("wangle") is not None]

        out.append({
            "spot": name, "date": date.isoformat(),
            "wind_mean": mean(speeds_kt), "wind_max": max(speeds_kt) if speeds_kt else None,
            "dir": circular_mean_deg(dirs),
            "rain": sum(rains) if rains else None,
            "temp_lo": min(temps) if temps else None, "temp_hi": max(temps) if temps else None,
            "wave": max(waves) if waves else None,
            "wave_dir": circular_mean_deg(wave_dirs),
        })
    return out


def ec46_run_rows(records, run_date):
    return [{
        "run_date": run_date, "tier": "ec46", "model": "ecmwf_ec46_ensemble_mean",
        "spot": r["spot"], "date": r["date"],
        "wind_mean": r["wind_mean"], "wind_max": r["wind_max"],
        "gust": r["gust"], "dir": r["dir"], "rain": r["rain"],
        "temp_lo": r["temp_lo"], "temp_hi": r["temp_hi"],
    } for r in records]


def medium_run_rows(records, run_date):
    rows = []
    for r in records:
        for m, vals in r["per_model"].items():
            rows.append({
                "run_date": run_date, "tier": "medium", "model": m,
                "spot": r["spot"], "date": r["date"],
                "wind_mean": vals["wind_mean"], "wind_max": vals["wind_max"],
                "gust": vals["gust"], "dir": vals["dir"], "rain": vals["rain"],
                "temp_lo": vals["temp_lo"], "temp_hi": vals["temp_hi"],
            })
    return rows


def sea_state_run_rows(records, run_date):
    return [{
        "run_date": run_date, "tier": "sea", "model": f"openmeteo_marine_{r.get('source', 'best_match')}",
        "spot": r["spot"], "date": r["date"],
        "wave": r["wave"], "period": r["period"], "wave_dir": r["dir"],
    } for r in records]


def poseidon_run_rows(records, run_date):
    return [{
        "run_date": run_date, "tier": "poseidon", "model": f"HCMR_{POSEIDON_WIND_MODEL}_{POSEIDON_WAVE_MODEL}",
        "spot": r["spot"], "date": r["date"],
        "wind_mean": r["wind_mean"], "wind_max": r["wind_max"], "dir": r["dir"],
        "rain": r["rain"], "temp_lo": r["temp_lo"], "temp_hi": r["temp_hi"],
        "wave": r["wave"], "wave_dir": r["wave_dir"],
    } for r in records]


def by_date(records):
    dates = sorted({r["date"] for r in records})
    return [(date, [r for r in records if r["date"] == date]) for date in dates]
