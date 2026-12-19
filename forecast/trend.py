"""Lagged-ensemble trend: combine the forecasts the pipeline produced in
successive runs for the same trip day into one most-probable value plus a
stability/confidence read-out. Pure functions, no I/O.

`runs` is what history.load_runs returns (oldest -> newest)."""
import datetime as dt
import math

from forecast.history import parse_stamp
from forecast.util import deg_to_compass
from forecast.config import SPOT_LABELS

FIELDS = ("wind_mean", "wind_max", "gust", "dir", "wave", "rain")
_WIND_KEYS = ("wind_mean", "wind_max", "gust", "dir", "rain", "wave")


def default_settings():
    return {
        "max_runs": 8,
        "max_age_days": 5,
        "half_life_hours": 24,
        "source_weights": {"medium": 1.0, "ec46": 0.3},
        "default_source_weight": 0.5,   # sources not listed above (e.g. best_match)
        "stability_runs": 5,            # how many recent runs judge stability
        "min_dir_r": 0.15,              # weaker resultant => direction "variable"
        "thresholds": {"wind_mean": 3, "wind_max": 3, "gust": 4,
                       "wave": 0.3, "dir": 30, "rain": 2},
    }


def _settings(s):
    d = default_settings()
    for k, v in (s or {}).items():
        if isinstance(v, dict) and isinstance(d.get(k), dict):
            d[k] = {**d[k], **v}
        else:
            d[k] = v
    return d


def settings_from_area(area_trend):
    """Defaults overlaid with area.json's "trend" block (None/{} => defaults)."""
    return _settings(area_trend)


def run_weight(age_hours, source, settings=None):
    """0.5 ** (age/half_life) x source weight."""
    s = _settings(settings)
    sw = s["source_weights"].get(source, s["default_source_weight"])
    return (0.5 ** (max(age_hours, 0.0) / s["half_life_hours"])) * sw


def _wmean(pairs):
    tw = sum(w for _, w in pairs)
    return sum(v * w for v, w in pairs) / tw if tw else None


def _wstd(pairs, mu):
    tw = sum(w for _, w in pairs)
    return math.sqrt(sum(w * (v - mu) ** 2 for v, w in pairs) / tw) if tw else 0.0


def _signed_diff(a, b):
    """Signed shortest angular a - b in (-180, 180]."""
    return (a - b + 180) % 360 - 180


def _wcircular(pairs, min_r):
    """Weighted circular mean (util.circular_mean_deg maths, with weights).
    Returns (mean_deg or None when resultant R < min_r, circular std in deg)."""
    tw = sum(w for _, w in pairs)
    x = sum(w * math.cos(math.radians(v)) for v, w in pairs) / tw
    y = sum(w * math.sin(math.radians(v)) for v, w in pairs) / tw
    r = math.hypot(x, y)
    std = 180.0 if r < 1e-6 else min(180.0, math.degrees(math.sqrt(-2 * math.log(min(r, 1.0)))))
    mean = None if r < min_r else math.degrees(math.atan2(y, x)) % 360
    return mean, std


def _slope_per_day(points):
    n = len(points)
    if n < 2:
        return None
    mt = sum(t for t, _ in points) / n
    mv = sum(v for _, v in points) / n
    den = sum((t - mt) ** 2 for t, _ in points)
    return sum((t - mt) * (v - mv) for t, v in points) / den if den else None


def _collect(runs, now, st):
    out = {}

    def add(key, i, when, age_h, run, rec, v):
        out.setdefault(key, []).append(
            {"i": i, "when": when, "age_h": age_h, "stamp": run["run_stamp"],
             "source": rec.get("source", ""), "flag": rec.get("flag", ""), "value": v})

    for i, run in enumerate(runs):
        when = parse_stamp(run["run_stamp"])
        age_h = (now - when).total_seconds() / 3600
        if age_h > st["max_age_days"] * 24:
            continue
        for rec in run.get("wind", []):
            for f in _WIND_KEYS:
                if rec.get(f) is not None:
                    add((rec["spot"], rec["date"], f), i, when, age_h, run, rec, rec[f])
        for rec in run.get("sea", []):
            if rec.get("wave") is not None:
                add((rec["spot"], rec["date"], "wave"), i, when, age_h, run, rec, rec["wave"])
    return out


def _lead_days(stamp, date_iso):
    try:
        return (dt.date.fromisoformat(date_iso) - parse_stamp(stamp).date()).days
    except ValueError:
        return None


def _one(obs, field, st, key):
    thr = st["thresholds"][field]
    is_dir = field == "dir"
    run_ids = sorted({o["i"] for o in obs})[-st["max_runs"]:]
    obs = [o for o in obs if o["i"] in run_ids]
    pairs = [(o["value"], run_weight(o["age_h"], o["source"], st)) for o in obs]
    variable = False
    if is_dir:
        value, spread = _wcircular(pairs, st["min_dir_r"])
        variable = value is None
    else:
        value = _wmean(pairs)
        spread = _wstd(pairs, value)

    # one value per run (highest source weight wins) for tendency/stability
    per_run = {}
    for o in obs:
        w = run_weight(0, o["source"], st)
        if o["i"] not in per_run or w > per_run[o["i"]][1]:
            per_run[o["i"]] = (o, w)
    seq = [per_run[i][0] for i in sorted(per_run)]
    vals = [o["value"] for o in seq]
    n_runs = len(seq)

    def diff(a, b):
        return _signed_diff(a, b) if is_dir else a - b

    delta_last = diff(vals[-1], vals[-2]) if n_runs >= 2 else None
    recent = seq[-st["stability_runs"]:]
    rv = [o["value"] for o in recent]
    changes = [diff(rv[k + 1], rv[k]) for k in range(len(rv) - 1)]
    pts = []
    for o in recent:
        t = (o["when"] - recent[-1]["when"]).total_seconds() / 86400
        pts.append((t, rv[-1] + _signed_diff(o["value"], rv[-1]) if is_dir else o["value"]))
    drift = _slope_per_day(pts)

    if n_runs < 2:
        stability = "single run"
    elif len(changes) >= 2 and all(abs(c) >= thr for c in changes) and \
            all(changes[k] * changes[k + 1] < 0 for k in range(len(changes) - 1)):
        stability = "flip-flopping"
    elif abs(sum(changes)) > thr and (all(c >= 0 for c in changes) or all(c <= 0 for c in changes)):
        stability = "drifting up" if sum(changes) > 0 else "drifting down"
    else:
        stability = "steady"

    only_ec46 = all(o["source"] == "ec46" for o in obs)
    if stability == "flip-flopping" or spread > 2 * thr or only_ec46 or variable:
        confidence = "low"
    elif stability == "steady" and spread <= thr and n_runs >= 3 and not seq[-1]["flag"]:
        confidence = "high"
    else:
        confidence = "medium"

    series = [{"run_stamp": o["stamp"], "value": o["value"], "source": o["source"],
               "lead_days": _lead_days(o["stamp"], key[1])} for o in seq]
    return {"value": value, "variable": variable, "n_runs": n_runs, "spread": spread,
            "delta_last": delta_last, "drift": drift, "stability": stability,
            "confidence": confidence, "series": series}


def compute_trends(runs, now_stamp, settings=None):
    """-> {(spot, date, field): TrendResult} for wind_mean, wind_max, gust, dir, wave, rain.

    TrendResult keys: value, variable (dir only: resultant too weak), n_runs,
    spread, delta_last, drift (units/day, LSQ over last `stability_runs` runs),
    stability, confidence, series [{run_stamp, value, source, lead_days}].

    Most probable value = weighted mean over the latest `max_runs` runs no older
    than `max_age_days`; weight = 0.5 ** (age_h / half_life_h) x source weight.
    `dir` uses a weighted circular mean (value None + variable=True when the
    resultant R < min_dir_r) and circular std (deg) as spread. `gust` is already
    a worst-case (max over models) per run, and is averaged across runs like the
    other fields -- a typical worst case, not an all-time max.

    Stability (successive run-to-run changes over the last `stability_runs`):
      flip-flopping: >=2 changes, all >= threshold, alternating sign;
      drifting up/down: changes one-signed and |sum| > threshold (for dir,
        "up" = veering/clockwise); single run: one run only; else steady.
    Confidence:
      low    = flip-flopping, spread > 2x threshold, ec46-only, or variable dir;
      high   = steady, spread <= threshold, >= 3 runs, latest run's flag empty;
      medium = everything else (incl. a single medium run).
    """
    st = _settings(settings)
    now = parse_stamp(now_stamp)
    res = {}
    for key, obs in _collect(runs, now, st).items():
        if key[2] in st["thresholds"] and obs:
            res[key] = _one(obs, key[2], st, key)
    return res


def trend_table_text(trends, spots, dates):
    """Compact table for a Claude prompt: one line per spot/date."""
    short = {sp: SPOT_LABELS.get(sp, {}).get("short") or sp for sp in spots}
    w = max((len(v) for v in short.values()), default=4)
    lines = ["spot | date | wind(max) gust dir | wave | wind stability | wind conf | runs"]
    for spot in spots:
        for d in dates:
            d = d.isoformat() if hasattr(d, "isoformat") else str(d)
            wm, wx, gu, di, wv = (trends.get((spot, d, f)) for f in
                                  ("wind_mean", "wind_max", "gust", "dir", "wave"))
            lead = wm or wx or gu or wv
            if not lead:
                continue

            def n(t, fmt):
                return format(t["value"], fmt) if t and t["value"] is not None else "-"
            if di is None:
                dtxt = "-"
            elif di["value"] is None:
                dtxt = "VAR"
            else:
                dtxt = deg_to_compass(di["value"])
            lines.append(f"{short[spot]:<{w}} | {d[5:]} | {n(wm, '.0f')}({n(wx, '.0f')}) {n(gu, '.0f')} {dtxt}"
                         f" | {n(wv, '.1f')} | {lead['stability']} | {lead['confidence']} | {lead['n_runs']}")
    return "\n".join(lines)
