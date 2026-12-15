#!/usr/bin/env python3
"""
Sailing forecast pull, config-driven via area.json.

New area or dates: edit area.json -- trip_start/trip_end/timezone,
chart_projection, edgeone_project_name, page_title/eyebrow/heading, the
spots list (name/lat/lon/short/short_mobile), medium_models (which models
feed the medium-range consensus), and optional kernel_step_deg,
map_pad_lon/map_pad_lat, spread_wind_kt/spread_dir_deg/dir_flag_min_wind_kt,
local_knowledge, upper_air (seasonal 500 hPa thresholds for the AI prompts)
and ai (Claude on/off/auto switch). No code edit needed for any of that. What still needs a
manual step (documented in README.md): rerun fetch_coastline.py after
changing spots, and set up a fresh EdgeOne project / GitHub repo / Actions
cron if this is meant to run as a second, independent area alongside this
one -- those are about *where*/*when* it deploys, not what data it shows.

Progressively sharper picture as the trip approaches:
  >46 days out : nothing skillful yet -> says when each tier switches on.
  <=46 days out: ECMWF EC46 sub-seasonal ENSEMBLE MEAN (extended range, 36 km).
                 Coarse, smooths fronts -> read as regime/tendency, not a forecast.
  <=15 days out: medium-range consensus across independent models (area.json's
                 medium_models -- ECMWF IFS / NOAA GFS / DWD ICON by default).
                 Each model is read from a 3x3 grid kernel around every spot
                 (~30x25 km by default for this area's spots -- see
                 area.json's kernel_step_deg and KERNEL_STEP_DEG below), not
                 one point -- a boat sailing a spot experiences that whole
                 patch of sea, not a single GPS pin. Wind/temp/rain/direction
                 are the kernel MEAN (smooths single-cell grid noise); gust
                 is the kernel MAX (it's already a worst-case figure, so
                 averaging it away would blunt real local peaks, e.g. a
                 gap-wind gust one cell over). Each model's kernel values are
                 then combined the same way across models -- mean for
                 wind/temp/rain/direction, max for gust -- with a flag when
                 they disagree (real skill, real fronts; thresholds are
                 area.json's spread_wind_kt/spread_dir_deg/
                 dir_flag_min_wind_kt). Per-model detail still goes to
                 runs.csv.
  <=15 days out: sea state (significant wave height, period, direction), same
                 3x3 kernel per spot: wave height is the kernel MAX (same
                 worst-case reasoning as gust), period/direction the kernel
                 mean. Single model (Open-Meteo Marine), so no models-consensus
                 step on top -- the kernel is the only combining here.
  ~<=9-10 days  : ECMWF's own official synoptic chart (MSLP + 850 hPa wind) is
                 pulled and saved as PNG per day -- actual fronts/highs/lows,
                 not a derived number. Horizon shifts slightly run to run.
  ~<=5-6 days   : (tier 5, independent/additive, gated the same as tiers 2-3
                 but only actually populates once its own short horizon
                 reaches the trip) HCMR Poseidon's own regional Greek-seas
                 model (wind + wave, single point, no kernel) -- a second,
                 unofficial, Greece-specific opinion shown alongside tier 4's
                 ECMWF chart, not a replacement for tiers 1-3. See the
                 POSEIDON_* constants below for the real provenance/
                 stability caveats. Set area.json's poseidon_enabled to
                 false for a non-Greek area's copy.

Output is one table per calendar day, places as rows, parameters as columns,
with a RANGE row (never a single area average -- this route spans sheltered
and exposed spots, and an average of e.g. 3kt and 13kt describes nowhere on
it), followed by a trip-wide summary line per tier.

Usage:
    pip install requests
    python aegean_forecast.py
"""
import csv
import datetime as dt
import json
import math
import os
import pathlib
import re
import subprocess
import sys
import time
from zoneinfo import ZoneInfo

import requests

# ---------------------------------------------------------- area config --

# Everything specific to *this* area/trip lives in area.json, not here --
# see the module docstring. Loaded once at import time; every area-specific
# "constant" below is derived from this dict, not hand-edited in this file.
AREA_CONFIG_FILE = pathlib.Path(__file__).resolve().parent / "area.json"


def strip_json_comments(text):
    """Strip `//` line comments from area.json text, respecting string
    literals (a `//` inside a quoted value is left alone) -- lets the file
    carry a plain-language description above each parameter/group despite
    the .json extension, no comment-JSON library dependency needed. A
    strict JSON linter/validator will flag the comments as invalid even
    though this loader (and only this loader) reads them fine; trailing
    commas are still a real JSON error, comments or not."""
    out = []
    in_string = False
    escape = False
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if in_string:
            out.append(c)
            if escape:
                escape = False
            elif c == "\\":
                escape = True
            elif c == '"':
                in_string = False
            i += 1
            continue
        if c == '"':
            in_string = True
            out.append(c)
            i += 1
            continue
        if c == "/" and i + 1 < n and text[i + 1] == "/":
            while i < n and text[i] != "\n":
                i += 1
            continue
        out.append(c)
        i += 1
    return "".join(out)


def load_area_config():
    return json.loads(strip_json_comments(AREA_CONFIG_FILE.read_text(encoding="utf-8")))


_area = load_area_config()

# TRIP_TZ drives every date computation (days_out gating, run_stamp, the
# dashboard's "data captured" line) AND is fed to Open-Meteo as the timezone
# name via TRIP_TZ.key below.
TRIP_START = dt.date.fromisoformat(_area["trip_start"])
TRIP_END = dt.date.fromisoformat(_area["trip_end"])
TRIP_TZ = ZoneInfo(_area["timezone"])

# Must be one of the enum values opencharts_product() rejects with a list of
# alternatives (see chart_for_date's error path) -- area.json's
# chart_projection needs to be one of those, covering the area's location.
CHART_PROJECTION = _area["chart_projection"]

# Give a new area its own project name in area.json, or this overwrites the
# live site of whichever area last used this name instead of standing up a
# second one. RUNS_CSV/DASHBOARD_OUT/SITE_DIR/CHARTS_DIR below are relative
# to this file's own directory, so a fresh copy of the whole project (see
# README.md's new-area guide) keeps a second area's files separate on their
# own regardless.
EDGEONE_PROJECT_NAME = _area["edgeone_project_name"]

# Dashboard header text -- see dashboard_template.html's buildHeader().
PAGE_TITLE = _area["page_title"]
EYEBROW = _area["eyebrow"]
HEADING = _area["heading"]

# {"Name": (lat, lon)} -- names double as dict keys threaded through
# runs.csv, the console tables, and the dashboard payload.
SPOTS = {s["name"]: (s["lat"], s["lon"]) for s in _area["spots"]}
# {"Name": {"short": ..., "shortMobile": ...}} -- fed to the dashboard so
# labels are never auto-abbreviated (collision-prone); each spot names its
# own short forms explicitly in area.json.
SPOT_LABELS = {s["name"]: {"short": s["short"], "shortMobile": s["short_mobile"]} for s in _area["spots"]}

# North-Aegean-specific sailing effects (channel funneling, gap winds, which
# spots are sheltered), fed to the Claude prompt in generate_sailing_summary()
# -- optional; an empty string (area.json's default if omitted) just skips
# that paragraph instead of feeding the model irrelevant Aegean geography.
LOCAL_KNOWLEDGE = _area.get("local_knowledge", "")
OFFICIAL_SOURCES = _area.get("official_sources", [])

EXTENDED_RANGE_DAYS = 46
MEDIUM_RANGE_DAYS = 15

# ---- Claude on/off switch ----------------------------------------------------
# Every Claude call (sailing summary, card summaries, disagreement notes,
# chart summaries) costs API credits, and far out (EC46-only) there's little
# worth paying for. area.json's "ai" picks the mode; the AI_MODE env var
# (e.g. the GitHub workflow's "Run workflow" input) overrides it for one run:
#   "auto" -- only once the medium-range consensus covers the trip
#             (<= MEDIUM_RANGE_DAYS out, and on through the trip)
#   "on"   -- every run          "off" -- never
# JSON true/false are accepted as on/off. Anything else is a hard error, so
# a typo can't silently turn spending on (or the summary off).
AI_MODES = ("auto", "on", "off")


def resolve_ai_mode():
    env = os.environ.get("AI_MODE", "").strip().lower()
    if env and env != "config":
        source, mode = "AI_MODE env", env
    else:
        raw = _area.get("ai", "auto")
        raw = {True: "on", False: "off"}.get(raw, raw) if isinstance(raw, bool) else raw
        source, mode = 'area.json "ai"', str(raw).strip().lower()
    if mode not in AI_MODES:
        sys.exit(f"Invalid AI mode {mode!r} from {source}: use one of {', '.join(AI_MODES)}.")
    return mode, source


AI_MODE, AI_MODE_SOURCE = resolve_ai_mode()
# Set once per run by main() from AI_MODE and the days to departure; None =
# Claude allowed, otherwise the human-readable reason it's switched off.
_ai_off_reason = None


def claude_api_key():
    """The Claude API key, or None when there isn't one OR the on/off switch
    says not to call Claude this run -- every AI feature already skips
    cleanly on a missing key, so this one gate covers all of them."""
    if _ai_off_reason:
        return None
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key and ANTHROPIC_API_KEY_FILE.exists():
        api_key = ANTHROPIC_API_KEY_FILE.read_text(encoding="utf-8").strip()
    return api_key or None

CHART_PRODUCTS = [
    ("medium-mslp-wind850",  "MSLP + 850 hPa wind"),
    ("medium-z500-t850",     "500 hPa geopotential + 850 hPa temperature"),
]
CHART_PRODUCT = CHART_PRODUCTS[0][0]  # kept for the tier label / legacy paths
CHARTS_DIR = pathlib.Path(__file__).resolve().parent / "charts"
RUNS_CSV = pathlib.Path(__file__).resolve().parent / "runs.csv"
# Real OSM coastline for the map card -- built once per area by
# fetch_coastline.py, not regenerated on every forecast run (unlike
# everything else write_dashboard embeds).
COASTLINE_JSON = pathlib.Path(__file__).resolve().parent / "coastline.json"
DASHBOARD_TEMPLATE = pathlib.Path(__file__).resolve().parent / "dashboard_template.html"
DASHBOARD_OUT = pathlib.Path(__file__).resolve().parent / "dashboard.html"
# EdgeOne Pages publish: a dedicated site/ dir (index.html only, not the repo)
# gets deployed as a stable named project so every run updates the same URL.
SITE_DIR = pathlib.Path(__file__).resolve().parent / "site"
EDGEONE_TOKEN_FILE = pathlib.Path(__file__).resolve().parent / "edgeone_token.txt"
# LLM sailing summary: Claude API. Tried a local no-auth model
# (deepseek-r1:1.5b via Ollama) first -- confirmed live that it hallucinates
# ungrounded output (wrong units, fabricated place names, wrong dates) on
# this exact task, so that approach was abandoned in favor of a real model.
# Same graceful-skip pattern as the EdgeOne deploy if the key is missing.
ANTHROPIC_API_KEY_FILE = pathlib.Path(__file__).resolve().parent / "anthropic_api_key.txt"
SAILING_SUMMARY_MODEL = "claude-opus-5-5"
# Opus 5.5 defaults to "medium" effort (Opus 5 defaulted to "high"); pin it
# so summary quality matches what the prompts were tuned against.
SAILING_SUMMARY_EFFORT = "high"
# This API key is identity-linked with access to multiple workspaces, so
# every request must say which one it acts in -- not a secret itself (useless
# without the key), just an org identifier.
ANTHROPIC_WORKSPACE_ID = "wrkspc_01Kcpz2fTqn23suWv5E7VNX9"
# One shared schema across tiers so a single CSV covers wind, temp, and sea
# state -- rows just leave the columns their tier doesn't produce blank.
RUN_FIELDS = ["run_date", "tier", "model", "spot", "date",
              "wind_mean", "wind_max", "gust", "dir", "rain",
              "temp_lo", "temp_hi", "wave", "period", "wave_dir"]

# Mean wind spread (kt) or wind-direction spread (deg) across models above
# which a day is flagged as disagreeing. Overridable per area via area.json
# (a calmer/steadier cruising ground might want tighter thresholds than this
# route's mix of open channel and sheltered coast).
SPREAD_WIND_KT = _area.get("spread_wind_kt", 6)
SPREAD_DIR_DEG = _area.get("spread_dir_deg", 45)
# Below this, direction is poorly defined in near-calm air -- don't flag
# direction disagreement between models when nothing is really blowing.
DIR_FLAG_MIN_WIND_KT = _area.get("dir_flag_min_wind_kt", 5)

# How the AI prompts should read the 500 hPa numbers. These are seasonal
# (spring upper air over the Aegean is far colder and lower than autumn's),
# so they live in area.json's optional "upper_air" block next to the trip
# dates; defaults are the original early-October values.
_upper_air = _area.get("upper_air", {})
Z500_RIDGE_M = _upper_air.get("z500_ridge_m", 5850)
Z500_TROUGH_M = _upper_air.get("z500_trough_m", 5700)
T500_COLD_POOL_C = _upper_air.get("t500_cold_pool_c", -20)
T500_NORMAL_C = _upper_air.get("t500_normal_c", "-10 to -15")
TRIP_SEASON = f"{TRIP_START:%B}"

PLACE_WIDTH = max(len(n) for n in SPOTS) + 2

DAILY_VARS = [
    "wind_speed_10m_mean", "wind_speed_10m_max", "wind_gusts_10m_max",
    "wind_direction_10m_dominant", "precipitation_sum",
    "temperature_2m_mean", "temperature_2m_max", "temperature_2m_min",
]
DAILY = ",".join(DAILY_VARS)

# Sea state: separate API (marine-api.open-meteo.com), separate host from the
# atmospheric calls above. Units are meters (height) / seconds (period) by
# default -- no unit param needed. Horizon is ~9-10 days, same ballpark as
# the medium-range compare, so it's gated the same way. cell_selection is
# accepted here too (confirmed live) even though wave grids are sea-only.
SEA_DAILY = "wave_height_max,wave_period_max,wave_direction_dominant"

# The independent models averaged (wind/temp/rain/direction) or worst-cased
# (gust) into the medium-range consensus tier -- area.json's medium_models,
# each a {"code": <exact Open-Meteo model id>, "label": <human-readable
# name>}. code feeds the API call and the runs.csv model column; label is
# what console output, the dashboard, and the Claude prompt show. A
# different area might have better-skilled regional models worth using
# instead of these three global ones.
MEDIUM_MODELS = [m["code"] for m in _area["medium_models"]]
MEDIUM_MODEL_LABELS = {m["code"]: m["label"] for m in _area["medium_models"]}
MEDIUM_MODELS_LABEL = " / ".join(m["label"] for m in _area["medium_models"])
# All grid-point calls: bias toward the nearest sea cell. These are small
# islands / narrow coastlines on a 9-36 km grid -- without this, a "coastal"
# request can silently resolve to a mainland or mountaintop cell instead.
CELL_SELECTION = "sea"

# Medium-range and sea state (see kernel_points()): each model/the marine
# model is sampled on a 3x3 grid around every spot instead of one point,
# then combined -- per model before the medium-range model-vs-model
# consensus logic runs; directly (no further consensus step) for sea state,
# since Marine is a single model. Default 0.15 deg step -> edge-to-edge span
# of 0.3 deg -- at these latitudes (~39.5-40.9N) that's ~33 km north-south
# and ~25 km east-west (a degree of longitude shrinks with latitude, degree
# of latitude doesn't), so "3x3" is closer to 30x25 km than a literal
# square. Confirmed live that Open-Meteo resolves all 9 requested points to
# 9 distinct grid cells at this spacing, and that multiple locations batch
# into a single HTTP call (no extra request cost for the wider kernel).
# EC46 alone stays single-point/single-model, unaffected by this -- it's
# already someone else's 51-member ensemble mean, nothing to kernel-combine.
# Overridable per area via area.json's optional kernel_step_deg (e.g. a
# tighter archipelago or sharper local terrain might want a smaller kernel
# than this route's mix of open water and coast).
KERNEL_STEP_DEG = _area.get("kernel_step_deg", 0.15)
KERNEL_OFFSETS = (-KERNEL_STEP_DEG, 0.0, KERNEL_STEP_DEG)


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


# --------------------------------------- HCMR Poseidon (tier 5, additive) --

# Independent extra source alongside tier 4's ECMWF chart: HCMR's own
# short-range (empirically ~5-6 days, not published/guaranteed) regional
# Greek-seas model. Found by reading poseidon.hcmr.gr's own public map page
# JavaScript (it calls nodejs.hcmr.gr/forB/<model>/<lat>/<lon>) -- NOT from
# HCMR's published Swagger API (api.poseidon.hcmr.gr/swagger), which only
# covers OAuth-gated *observational* buoy/station data, no forecasts at all.
# UNOFFICIAL AND UNDOCUMENTED: there is no published contract, version, or
# stability guarantee for this endpoint, unlike every other data source in
# this file. Confirmed live during development that it works with no auth
# at this project's call volume (7 spots x 2 models, once a run) -- but it
# could change shape or disappear without notice, which is exactly why this
# tier is built to fail silently (same try/except-per-spot pattern as every
# other tier) and why it's kept fully independent of tiers 1-4's code paths.
# Greece/E.Med-specific by nature (HCMR doesn't cover other seas) -- set
# area.json's poseidon_enabled to false for a non-Greek area's copy, which
# skips fetching this tier entirely and omits it from the status strip.
POSEIDON_ENABLED = _area.get("poseidon_enabled", True)
POSEIDON_BASE = "https://nodejs.hcmr.gr/forB"
# Field order per HCMR's own model definitions (poseidon-map/code.min.js's
# `models` object) -- the API returns a bare comma-separated string per
# timestep with no field names, so this order is load-bearing, not
# discoverable from the response itself.
POSEIDON_WIND_MODEL = "METEO"
POSEIDON_WIND_FIELDS = ["t2m", "w10", "wangle", "cloud", "snow", "rain", "seag"]
# WW3 (WaveWatch III) and WAM both returned live, near-identical wave data
# in testing for this area's spots -- WW3 is the more widely used modern
# standard, picked as primary; swap to "WAM" here if it ever seems better.
POSEIDON_WAVE_MODEL = "WW3"
POSEIDON_WAVE_FIELDS = ["wht", "dummy", "wangle"]
# w10 is raw m/s (confirmed from HCMR's own unit-conversion table, which
# treats "x" -- identity -- as the m/s option); convert to knots like every
# other wind figure in this project.
POSEIDON_MS_TO_KT = 1.944
# Small nearby candidates to retry only when the wave model's exact point
# comes back fully masked (-999) -- confirmed live that this happens for
# genuinely-in-the-sea points near a coastline (a point ~5km away read fine),
# same class of problem as Open-Meteo's cell_selection="sea". Deliberately
# NOT a general 3x3 kernel: no fixed direction consistently works (a
# masked cell's nearest valid water differs per spot depending on which way
# the coast falls), so this tries a handful of directions/distances in
# order and stops at the first one that has any real data, rather than
# always fetching a fixed grid -- keeps the request count down for the 4
# (of 7) spots that never need it at all.
POSEIDON_WAVE_FALLBACK_OFFSETS_DEG = [
    (-0.05, 0), (0.05, 0), (0, 0.05), (0, -0.05),
    (-0.1, 0), (0.1, 0), (0, 0.1), (0, -0.1),
]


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


def poseidon_run_rows(records, run_date):
    return [{
        "run_date": run_date, "tier": "poseidon", "model": f"HCMR_{POSEIDON_WIND_MODEL}_{POSEIDON_WAVE_MODEL}",
        "spot": r["spot"], "date": r["date"],
        "wind_mean": r["wind_mean"], "wind_max": r["wind_max"], "dir": r["dir"],
        "rain": r["rain"], "temp_lo": r["temp_lo"], "temp_hi": r["temp_hi"],
        "wave": r["wave"], "wave_dir": r["wave_dir"],
    } for r in records]


def print_poseidon_day_tables(records):
    header = f"{'Place':<{PLACE_WIDTH}}{'Wind':>6}{'Max':>6}  {'Dir':<4}{'Rain':>6}{'T.lo':>6}{'T.hi':>6}  {'Wave':>5}  Wave Dir"
    for date, rows in by_date(records):
        print(f"\n=== {date} ===")
        print(header)
        for r in rows:
            print(f"{r['spot']:<{PLACE_WIDTH}}{fmt_num(r['wind_mean'], 6)}{fmt_num(r['wind_max'], 6)}  "
                  f"{deg_to_compass(r['dir']):<4}{fmt_num(r['rain'], 6, 1)}{fmt_num(r['temp_lo'], 6)}"
                  f"{fmt_num(r['temp_hi'], 6)}  {fmt_num(r['wave'], 5, 1)}  {deg_to_compass(r['wave_dir'])}")
        # Hyphenated "lo-hi" range strings run wider than a single value
        # (e.g. "0.1-0.3"), so -- unlike the fixed-width single-value rows
        # above -- an explicit 2-space gap is needed between adjacent range
        # columns or they can run together with no visible separation.
        rng = (f"{'RANGE':<{PLACE_WIDTH}}{col_range(rows, 'wind_mean'):>6}{col_range(rows, 'wind_max'):>6}  "
               f"{'':<4}{col_range(rows, 'rain', 1):>6}{col_range(rows, 'temp_lo'):>6}{col_range(rows, 'temp_hi'):>6}  "
               f"{col_range(rows, 'wave', 1):>5}")
        print(rng)


def print_poseidon_trip_summary(records):
    print(f"\n>>> HCMR Poseidon regional (short-range, unofficial): {TRIP_START} to {TRIP_END} <<<")
    wind_extremes = named_extremes(records, "wind_mean")
    if wind_extremes:
        lo_v, lo_s, hi_v, hi_s = wind_extremes
        print(f"wind: {lo_s} calmest at {fnum(lo_v, 0)}kt, {hi_s} windiest at {fnum(hi_v, 0)}kt")
    wave_extremes = named_extremes(records, "wave")
    if wave_extremes:
        lo_v, lo_s, hi_v, hi_s = wave_extremes
        print(f"wave: {lo_s} calmest at {fnum(lo_v)}m, {hi_s} biggest at {fnum(hi_v)}m")


# ---------------------------------------------------------------- helpers --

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


# ----------------------------------------------------------------- network --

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

# Record `source` values that are a fill-in behind the card's main source --
# marked per cell on the dashboard (cellNotes) with this tooltip text.
FILL_NOTES = {
    "ec46": "EC46 ensemble-mean fill-in (medium-range models don't reach this date yet) -- smoothed regime tendency",
    SEA_FILL_MODEL: f"{SEA_FILL_LABEL} fill-in (Open-Meteo's default wave model doesn't reach this date yet)",
}


def cell_notes(records, dates):
    """{spot: [note-or-None per date]} for fill-in cells, or None if none."""
    notes = {}
    for spot in SPOTS:
        row = []
        for d in dates:
            match = next((r for r in records if r["spot"] == spot and r["date"] == d), None)
            row.append(FILL_NOTES.get(match.get("source")) if match else None)
        notes[spot] = row
    return notes if any(n for row in notes.values() for n in row) else None


def fill_sea_state_gaps(name, lat, lon, records):
    """Fill this spot's all-None trip dates from SEA_FILL_MODEL, in place."""
    gaps = [r for r in records if r["wave"] is None]
    if not gaps:
        return
    fill = {r["date"]: r for r in extract_sea_state_records(name, sea_state(lat, lon, SEA_FILL_MODEL))}
    for r in gaps:
        f = fill.get(r["date"])
        if f and f["wave"] is not None:
            r.update(wave=f["wave"], period=f["period"], dir=f["dir"], source=SEA_FILL_MODEL)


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


# --------------------------------------------------------- run log (CSV) --

# runs.csv holds only the latest run, not history -- the first log_rows()
# call in a process overwrites the file (dropping whatever an earlier run
# left behind); later calls in the *same* run (one tier's rows apiece)
# append, so a run with several tiers active still lands together in one
# file. This trades away any before/after diffing across runs -- if that's
# ever wanted again, git history on runs.csv still has every past run's
# committed snapshot, just not accumulated in one file anymore.
_csv_reset_this_run = False


def log_rows(rows):
    if not rows:
        return
    global _csv_reset_this_run
    mode = "a" if _csv_reset_this_run else "w"
    with open(RUNS_CSV, mode, newline="") as f:
        w = csv.DictWriter(f, fieldnames=RUN_FIELDS, restval="")
        if not _csv_reset_this_run:
            w.writeheader()
            _csv_reset_this_run = True
        w.writerows(rows)


# ------------------------------------------ extract: API response -> rows --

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


# --------------------------------------------------------- day-table print --

def by_date(records):
    dates = sorted({r["date"] for r in records})
    return [(date, [r for r in records if r["date"] == date]) for date in dates]


def col_range(rows, key, decimals=0):
    """'lo-hi' across rows for one column -- a spread, never averaged away."""
    present = [r[key] for r in rows if r.get(key) is not None]
    return f"{min(present):.{decimals}f}-{max(present):.{decimals}f}" if present else "-"


def named_extremes(rows, key):
    """(low_value, low_spot, high_value, high_spot) across rows, or None."""
    present = [(r[key], r["spot"]) for r in rows if r.get(key) is not None]
    if not present:
        return None
    lo_v, lo_s = min(present, key=lambda p: p[0])
    hi_v, hi_s = max(present, key=lambda p: p[0])
    return lo_v, lo_s, hi_v, hi_s


def print_wind_day_tables(records, show_flag):
    header = f"{'Place':<{PLACE_WIDTH}}{'Wind':>6}{'Max':>6}{'Gust':>6}  {'Dir':<4}{'Rain':>6}{'T.lo':>6}{'T.hi':>6}"
    if show_flag:
        header += "  Flag"
    for date, rows in by_date(records):
        print(f"\n=== {date} ===")
        print(header)
        for r in rows:
            wind_cell = fmt_num(r["wind_mean"], 6)
            # A flagged "wind" disagreement means the models didn't converge --
            # print their span instead of a mean that sits between both and
            # matches neither (e.g. mean(6, 20) = 13 misrepresents both reads).
            if show_flag and "wind" in r["flag"].split("+") and r.get("wind_span"):
                lo, hi = r["wind_span"]
                wind_cell = f"{lo:.0f}-{hi:.0f}".rjust(6)
            line = (f"{r['spot']:<{PLACE_WIDTH}}{wind_cell}{fmt_num(r['wind_max'], 6)}"
                    f"{fmt_num(r['gust'], 6)}  {deg_to_compass(r['dir']):<4}{fmt_num(r['rain'], 6, 1)}"
                    f"{fmt_num(r['temp_lo'], 6)}{fmt_num(r['temp_hi'], 6)}")
            if show_flag:
                line += "  " + ("⚠ " + r["flag"] if r["flag"] else "")
            print(line)

        # A single area-wide average buries exactly the signal that matters on
        # a route spanning sheltered and exposed spots (a 3-13kt day averages
        # to ~8, which describes nowhere on the route) -- show the spread and
        # name which spot sits at each end instead.
        rng = (f"{'RANGE':<{PLACE_WIDTH}}{col_range(rows, 'wind_mean'):>6}{col_range(rows, 'wind_max'):>6}"
               f"{col_range(rows, 'gust'):>6}  {'':<4}{col_range(rows, 'rain', 1):>6}"
               f"{col_range(rows, 'temp_lo'):>6}{col_range(rows, 'temp_hi'):>6}")
        print(rng)
        wind_extremes = named_extremes(rows, "wind_mean")
        if wind_extremes:
            lo_v, lo_s, hi_v, hi_s = wind_extremes
            print(f"  wind: {lo_s} {lo_v:.0f}kt (calmest) -- {hi_s} {hi_v:.0f}kt (windiest)")
        if show_flag:
            n_flagged = sum(1 for r in rows if r["flag"])
            if n_flagged:
                print(f"  {n_flagged}/{len(rows)} spots flagged for model disagreement")


def print_sea_state_day_tables(records):
    header = f"{'Place':<{PLACE_WIDTH}}{'Wave m':>8}{'Period s':>10}  Dir"
    for date, rows in by_date(records):
        print(f"\n=== {date} ===")
        print(header)
        for r in rows:
            fill_mark = "  *" if r.get("source") == SEA_FILL_MODEL else ""
            print(f"{r['spot']:<{PLACE_WIDTH}}{fmt_num(r['wave'], 8, 1)}{fmt_num(r['period'], 10, 1)}  "
                  f"{deg_to_compass(r['dir'])}{fill_mark}")
        print(f"{'RANGE':<{PLACE_WIDTH}}{col_range(rows, 'wave', 1):>8}{col_range(rows, 'period', 1):>10}")
        wave_extremes = named_extremes(rows, "wave")
        if wave_extremes:
            lo_v, lo_s, hi_v, hi_s = wave_extremes
            print(f"  wave: {lo_s} {lo_v:.1f}m -- {hi_s} {hi_v:.1f}m")


def print_wind_trip_summary(label, records):
    print(f"\n>>> {label}: {TRIP_START} to {TRIP_END} <<<")
    wind_extremes = named_extremes(records, "wind_mean")
    if wind_extremes:
        lo_v, lo_s, hi_v, hi_s = wind_extremes
        print(f"wind: {lo_s} calmest at {fnum(lo_v, 0)}kt, {hi_s} windiest at {fnum(hi_v, 0)}kt over the week")
    gust_extremes = named_extremes(records, "gust")
    if gust_extremes:
        _, _, hi_v, hi_s = gust_extremes
        print(f"gust: up to {fnum(hi_v, 0)}kt at {hi_s}")
    print(f"rain {fnum(mean([r['rain'] for r in records]))} mm/day area average, "
          f"temp {fnum(mean([r['temp_lo'] for r in records]), 0)}-{fnum(mean([r['temp_hi'] for r in records]), 0)}C area average")


def print_sea_state_trip_summary(records):
    print(f"\n>>> Sea state: {TRIP_START} to {TRIP_END} <<<")
    wave_extremes = named_extremes(records, "wave")
    if wave_extremes:
        lo_v, lo_s, hi_v, hi_s = wave_extremes
        print(f"wave: {lo_s} calmest at {fnum(lo_v)}m, {hi_s} biggest at {fnum(hi_v)}m over the week")
    print(f"period {fnum(mean([r['period'] for r in records]))} s area average")


# --------------------------------------------------- dashboard.html output --

def all_dates():
    dates, d = [], TRIP_START
    while d <= TRIP_END:
        dates.append(d.isoformat())
        d += dt.timedelta(days=1)
    return dates


def build_param_block(records, dates, field, label, unit, decimals, source_label, no_data_note):
    """One parameter's dashboard payload: per-place series across the trip,
    the trip-wide named extremes, and each place's own week-to-week range.

    Falls back to an unavailable/placeholder block if every value is None --
    e.g. the sea-state tier can be "live" (the API call succeeded) while the
    marine model's real horizon still falls short of the trip dates. Charting
    an all-null series divides by a zero-width range and silently draws
    nothing, so treat "live API, no data yet" the same as "tier not open"."""
    places = list(SPOTS.keys())
    series = {}
    for spot in places:
        vals = []
        for d in dates:
            match = next((r for r in records if r["spot"] == spot and r["date"] == d), None)
            v = match.get(field) if match else None
            vals.append(round(v, 1) if v is not None else None)
        series[spot] = vals

    flat = [(v, spot) for spot, vals in series.items() for v in vals if v is not None]
    if not flat:
        return placeholder_block(label, unit, no_data_note)

    lo = min(flat, key=lambda p: p[0])
    hi = max(flat, key=lambda p: p[0])
    trip_extremes = {"lowValue": lo[0], "lowPlace": lo[1], "highValue": hi[0], "highPlace": hi[1]}

    place_range = {}
    for spot in places:
        vals = [v for v in series[spot] if v is not None]
        place_range[spot] = [min(vals), max(vals)] if vals else None

    return {
        "available": True, "label": label, "unit": unit, "decimals": decimals,
        "series": series, "tripExtremes": trip_extremes, "placeRange": place_range,
        "sourceLabel": source_label, "cellNotes": cell_notes(records, dates),
    }


def build_direction_block(records, dates, field, label, source_label, no_data_note):
    """Compass directions don't fit a numeric line chart -- table only, with
    each place's circular-mean predominant direction instead of a min-max
    range (min/max of a compass bearing isn't a meaningful summary)."""
    places = list(SPOTS.keys())
    series, raw = {}, {}
    for spot in places:
        compass_vals, deg_vals = [], []
        for d in dates:
            match = next((r for r in records if r["spot"] == spot and r["date"] == d), None)
            deg = match.get(field) if match else None
            is_var = match.get("dir_var", False) if match else False
            compass_vals.append("VAR" if is_var else (deg_to_compass(deg) if deg is not None else None))
            deg_vals.append(deg)
        series[spot] = compass_vals
        raw[spot] = deg_vals

    if not any(v is not None for vals in raw.values() for v in vals):
        return placeholder_block(label, "", no_data_note)

    predominant = {}
    for spot in places:
        cm = circular_mean_deg(raw[spot])
        predominant[spot] = deg_to_compass(cm) if cm is not None else None

    return {
        "available": True, "type": "direction", "label": label, "unit": "",
        "series": series, "predominant": predominant, "sourceLabel": source_label,
        "cellNotes": cell_notes(records, dates),
    }


def placeholder_block(label, unit, opens_note):
    return {"available": False, "label": label, "unit": unit, "opensNote": opens_note}


# ------------------------------------------------------- LLM sailing summary --

def summary_data_table(wind_records, sea_records, upper=None, convection=None):
    """Plain-text tables the model reads as its only source of truth: the
    full wind/temp/rain table (with the model-disagreement flag column),
    a per-model breakdown on any day models disagreed, sea state when
    available, and 500 hPa upper-atmosphere context when provided."""
    lines = ["place,date,source,wind_mean_kt,wind_max_kt,gust_kt,dir,rain_mm,temp_lo_c,temp_hi_c,model_flag"]
    for r in wind_records:
        src = r.get("source", "?")
        flag = r.get("flag") or ""
        if r.get("dir_var"):
            dir_str = "VAR"
        elif "dir" in flag.split("+") and r.get("per_model"):
            # Show per-model directions on flagged rows so Claude sees the split
            pm_dirs = [deg_to_compass(v["dir"]) for v in r["per_model"].values() if v.get("dir") is not None]
            dir_str = " / ".join(dict.fromkeys(pm_dirs)) if pm_dirs else "-"
        else:
            dir_str = deg_to_compass(r.get("dir")) if r.get("dir") is not None else "-"
        lines.append(f"{r['spot']},{r['date']},{src},{r.get('wind_mean')},{r.get('wind_max')},"
                      f"{r.get('gust')},{dir_str},{r.get('rain')},"
                      f"{r.get('temp_lo')},{r.get('temp_hi')},{flag or '-'}")

    if any(r.get("flag") for r in wind_records):
        lines.append("")
        lines.append("Per-model wind_mean_kt on days models disagreed (model_flag above wasn't '-'):")
        for r in wind_records:
            if r.get("flag"):
                parts = ", ".join(f"{MEDIUM_MODEL_LABELS[m]}={v['wind_mean']}" for m, v in r["per_model"].items())
                lines.append(f"{r['spot']} {r['date']}: {parts}")

    if sea_records:
        lines.append("")
        lines.append("place,date,source,wave_height_m,wave_period_s,wave_dir")
        for r in sea_records:
            wave_dir_str = deg_to_compass(r["dir"]) if r.get("dir") is not None else "-"
            lines.append(f"{r['spot']},{r['date']},{r.get('source', 'best_match')},{r.get('wave')},"
                         f"{r.get('period')},{wave_dir_str}")

    if upper:
        lines.append("")
        lines.append("500 hPa upper atmosphere, central Aegean (GFS daily mean):")
        lines.append("date,z500_m,t500_c,wind500_kt,flow500_dir")
        for day in sorted(upper):
            u = upper[day]
            lines.append(f"{day},{u['z500']},{u['t500']},{u['ws500']},{u['wd500']}")

    if convection:
        lines.append("")
        lines.append("Convection / squall / waterspout risk, area centroid (GFS + Open-Meteo Marine):")
        lines.append("date,cape_max_jkg,t850_mean_c,sst_c,sst_minus_t850_c")
        lines.append("  (CAPE>500 J/kg = moderate convective potential; SST-T850>13°C = elevated Med waterspout risk)")
        for day in sorted(convection):
            c = convection[day]
            lines.append(f"{day},{c['cape']},{c['t850']},{c['sst']},{c['delta']}")

    return "\n".join(lines)


def build_methodology_text(wind_source_label, sea_records, upper, convection):
    """Single place that builds the data-methodology paragraph given to every
    Claude prompt so all AI outputs reason from the same set of facts."""
    if wind_source_label and wind_source_label.startswith("Medium-range"):
        ns_km, ew_km = kernel_span_km()
        text = (f"How these numbers were produced: each of the models ({MEDIUM_MODELS_LABEL}) "
                f"is sampled over a 3x3 grid (~{ns_km:.0f}x{ew_km:.0f}km) around every spot -- "
                "mean for wind/temp/rain/direction, max for gust (worst cell). Models then combined "
                "the same way on top: mean for wind/temp/rain/direction, max for gust. Gust is "
                "deliberately the worst-case ceiling, not a typical condition; compare it to "
                f"wind_max, not wind_mean. model_flag marks disagreement > {SPREAD_WIND_KT}kt (wind) "
                f"or > {SPREAD_DIR_DEG}° (direction). The source column: 'medium' = kernel/consensus "
                "data as above; 'ec46' = EC46 ensemble-mean fill-in for dates beyond the medium-range "
                "horizon -- treat as smoothed regime tendency, not a day-by-day forecast; a falling "
                "mean late in the week is ensemble smoothing, not a guaranteed calming trend.")
    elif wind_source_label and wind_source_label.startswith("EC46"):
        text = ("How these numbers were produced: ECMWF EC46 51-member ensemble mean at ~36km -- "
                "smoothed regime tendency, not a day-by-day forecast. Individual fronts are averaged out.")
    else:
        text = ""
    if sea_records:
        text += (" Wave height is significant wave height (Hs, average of top 1/3 of waves); "
                 "kernel max across the grid (worst cell). Largest individual wave ~1.5-2x Hs. "
                 "Period matters: steep seas (Hs/1.56T²>0.04) are disproportionately uncomfortable. "
                 f"Sea-state source column: 'best_match' = Open-Meteo's default (Meteo-France MFWAM here); "
                 f"'{SEA_FILL_MODEL}' = {SEA_FILL_LABEL} fill-in for dates past best_match's horizon -- a "
                 "different wave model, so a step change at that boundary may be a model change, not weather.")
    if upper:
        text += (f" 500 hPa: z500>{Z500_RIDGE_M}m=ridge/stable, <{Z500_TROUGH_M}m=trough. "
                 f"t500<{T500_COLD_POOL_C}°C=cold pool/instability for the {TRIP_SEASON} Aegean "
                 f"({T500_NORMAL_C}°C is normal background).")
    if convection:
        text += (" Convection: CAPE>500 J/kg=moderate convective potential (low skill beyond ~5 days). "
                 "SST-T850>13°C=cool air over warm sea, elevated Med waterspout/squall risk. "
                 "SST marked † is carried forward past the marine model horizon (changes slowly).")
    return text


def generate_card_summaries(wind_records, wind_source_label, sea_records, upper, convection):
    """One Claude call that returns a JSON object with a 2-3 sentence plain-
    English summary for each meaningful dashboard card.  Skips gracefully on
    no API key or error.  Returns {} on failure."""
    if not wind_records:
        return {}
    api_key = claude_api_key()
    if not api_key:
        return {}

    methodology = build_methodology_text(wind_source_label, sea_records, upper, convection)
    data_table = summary_data_table(wind_records, sea_records, upper, convection)

    # Same optional area.json context the main briefing gets (funnels, lee
    # gusts, season) -- lets a card summary say *where* a number bites.
    local_knowledge_section = (f"\nLOCAL CONTEXT for this route (use only where the data supports it):\n"
                               f"{LOCAL_KNOWLEDGE}\n" if LOCAL_KNOWLEDGE else "")

    prompt = f"""You are a sailing weather analyst. The data covers {TRIP_START} to {TRIP_END}.

{methodology}
{local_knowledge_section}
DATA:
{data_table}

Write a short (2-3 sentences, plain prose, no markdown) summary for each card below.
Be specific: cite dates, spot names and numbers. Do not invent anything. Apply the \
methodology above when interpreting numbers (ec46 rows are smoothed, gust is worst-case, \
CAPE is low-skill beyond 5 days, SST† is carried forward).

Cards:
- wind_mean: Week's wind regime -- which days/spots stand out?
- wind_max: Peak sustained wind periods and how they compare to gusts.
- gust: The gust ceiling -- when and where does it peak, and what does it imply?
- wave: Sea state picture across the trip (use Hs interpretation from methodology).
- convection: Squall/waterspout risk from CAPE and SST-T850 -- cite the threshold values.

Respond ONLY with valid JSON mapping card key → summary string. Example:
{{"wind_mean": "...", "gust": "...", "wave": "...", "convection": "...", "wind_max": "..."}}"""

    try:
        import anthropic
        client = anthropic.Anthropic(
            api_key=api_key,
            default_headers={"anthropic-workspace-id": ANTHROPIC_WORKSPACE_ID},
        )
        response = client.messages.create(
            model=SAILING_SUMMARY_MODEL,
            output_config={"effort": SAILING_SUMMARY_EFFORT},
            # Same headroom as the other calls: at 2048 the JSON was cut off
            # mid-string (runs of 24-26 Sep), leaving every card blank.
            max_tokens=16000,
            messages=[{"role": "user", "content": prompt}],
        )
        raw = next((b.text for b in response.content if b.type == "text"), "")
        # Tolerant parse: the model has returned one object per card on
        # separate lines, or prose around the JSON (runs of 24-26 Sep all
        # failed a strict json.loads). Merge every JSON object in the text.
        decoder, merged, pos = json.JSONDecoder(), {}, 0
        while (start := raw.find("{", pos)) != -1:
            try:
                obj, pos = decoder.raw_decode(raw, start)
            except json.JSONDecodeError:
                pos = start + 1
                continue
            if isinstance(obj, dict):
                merged.update({k: v for k, v in obj.items() if isinstance(v, str)})
        if not merged:
            raise ValueError(f"no JSON object in reply (stop_reason={response.stop_reason}, "
                             f"{len(raw)} chars): {raw[:200]!r}")
        return merged
    except Exception as e:
        print(f"Card summaries skipped: {e}", file=sys.stderr)
        return {}


def generate_sailing_summary(wind_records, wind_source_label, sea_records, previous_run_csv, upper=None, convection=None):
    """Ask Claude (SAILING_SUMMARY_MODEL) to turn this run's data into a
    sailing-focused narrative. Returns None (never raises) if the API key
    isn't set up or the call fails, so the rest of the pipeline is
    unaffected either way -- same graceful-skip pattern as deploy_dashboard.

    previous_run_csv (raw runs.csv text from before this run overwrote it,
    or None on the very first run) lets the model call out what changed
    since last time instead of only describing a single snapshot."""
    if not wind_records:
        return None

    api_key = claude_api_key()
    if not api_key:
        print(f"Sailing summary skipped: {_ai_off_reason or 'no key (set ANTHROPIC_API_KEY or write ' + ANTHROPIC_API_KEY_FILE.name + ')'}.")
        return None

    places = ", ".join(SPOTS.keys())
    previous_section = ""
    if previous_run_csv:
        previous_section = f"""

PREVIOUS RUN'S DATA, same trip and spots, for comparison (columns: {RUN_FIELDS}).
Raw per-model rows, mixed tiers: tier=medium has one row per model (average them
yourself for the previous consensus); tier=ec46 is the smoothed ensemble mean; tier=sea
is waves. Compare like with like: this run's medium-range consensus against the
previous run's medium-range rows (per model where useful), and use ec46 rows only for
dates where this run itself is on ec46. Before calling a model split "persistent",
check which model was stronger in each run -- it can flip.
{previous_run_csv}"""

    changed_instruction = (
        "A closing section: comparing against the previous run's data, what changed since "
        "last time -- regime holding steady vs. specific days/spots getting windier, calmer, "
        "wetter, or backing/veering direction -- and what a sailor should do differently as a "
        "result. If nothing meaningfully changed, say so plainly instead of inventing a "
        "difference; a run confirming the prior one is itself useful information (rising "
        "confidence), not a non-event."
        if previous_run_csv else
        "Skip any before/after comparison -- this is the first run, nothing to compare against."
    )

    # LOCAL_KNOWLEDGE comes from area.json (optional; empty string if
    # omitted). Sent as its own paragraph only when non-empty, so a new area
    # that hasn't written one yet doesn't feed the model an empty heading.
    local_knowledge_section = f"\n{LOCAL_KNOWLEDGE}\n" if LOCAL_KNOWLEDGE else ""

    # Tells the model what it's actually looking at, so it reasons about
    # Use the shared methodology builder so all AI outputs reason from the
    # same set of facts (gust is worst-case, ec46 is smoothed, etc.).
    data_methodology = build_methodology_text(wind_source_label, sea_records, upper, convection)

    topics = [
        "The overall wind regime for the week -- direction, typical strength, how steady vs. variable.",
        "Which specific days and spots look calmest vs. roughest, and why (cite the actual numbers).",
        "Any notable rain, temperature swings, or model disagreement (model_flag / per-model spread) -- "
        "explain what disagreement means for how much to trust that day's number.",
    ]
    # Only ask for a local-effects paragraph when area.json actually supplied
    # one -- otherwise there's no context to draw it from.
    if LOCAL_KNOWLEDGE:
        topics.append("Local effects worth watching (from the context above) where the data actually supports it.")
    topics.append(changed_instruction)
    topics.append("A closing paragraph of concrete, practical routing/timing advice for the week.")
    topics_block = "\n".join(f"{i}. {t}" for i, t in enumerate(topics, start=1))

    prompt = f"""You are a sailing weather analyst briefing a skipper before a trip. The trip \
runs {TRIP_START} to {TRIP_END} across these spots: {places}. Data source for \
the wind/temp/rain figures below: {wind_source_label}.

{data_methodology}
{local_knowledge_section}
DATA:
{summary_data_table(wind_records, sea_records, upper, convection)}
{previous_section}

Write a thorough (500-700 word) sailing briefing in flowing prose, organized as a few clearly \
distinct paragraphs (blank line between each). Plain prose only -- no markdown of any kind: no \
headers, no bullet lists, no **bold** or *italic* emphasis, no numbered list. This will be \
displayed as plain text, so any markdown characters would show up literally in the output. \
Paragraph topics:
{topics_block}

Ground every claim in the actual data above -- do not invent locations, units, or dates not \
present in it."""

    try:
        import anthropic
        client = anthropic.Anthropic(
            api_key=api_key,
            default_headers={"anthropic-workspace-id": ANTHROPIC_WORKSPACE_ID},
        )
        response = client.messages.create(
            model=SAILING_SUMMARY_MODEL,
            output_config={"effort": SAILING_SUMMARY_EFFORT},
            max_tokens=16000,
            messages=[{"role": "user", "content": prompt}],
        )
        text = next((b.text for b in response.content if b.type == "text"), "")
    except ImportError:
        print("Sailing summary skipped: pip install anthropic", file=sys.stderr)
        return None
    except anthropic.APIStatusError as e:
        print(f"Sailing summary skipped: API error {e.status_code} ({e.message})", file=sys.stderr)
        return None
    except anthropic.APIConnectionError as e:
        print(f"Sailing summary skipped: connection error ({e})", file=sys.stderr)
        return None

    return text.strip() or None


def generate_disagreement_notes(wind_records, upper=None, convection=None):
    """Call Claude once with all flagged spot/date pairs and return a dict
    keyed by 'spot|||date' with a 1-3 sentence explanation of what the model
    disagreement means in practice. Returns {} if no flagged records, no API
    key, or if the call fails -- the popup just omits the AI note section."""
    flagged = [r for r in wind_records if r.get("flag")]
    if not flagged:
        return {}

    api_key = claude_api_key()
    if not api_key:
        return {}

    lines = ["spot,date,flag,wind_spread_kt,dir_spread_deg,gust_spread_kt," +
             ",".join(f"{MEDIUM_MODEL_LABELS[m]}_wind_kt" for m in MEDIUM_MODELS) + "," +
             ",".join(f"{MEDIUM_MODEL_LABELS[m]}_dir" for m in MEDIUM_MODELS) + "," +
             ",".join(f"{MEDIUM_MODEL_LABELS[m]}_gust_kt" for m in MEDIUM_MODELS)]
    for r in flagged:
        pm = r.get("per_model", {})
        ws = r.get("wind_span")
        gs = r.get("gust_span")
        wind_spread = round(ws[1] - ws[0]) if ws else ""
        gust_spread = round(gs[1] - gs[0]) if gs else ""
        dir_spread = r.get("dir_spread") or ""
        w_vals = ",".join(str(round(pm[m]["wind_mean"])) if pm.get(m) and pm[m].get("wind_mean") is not None else "" for m in MEDIUM_MODELS)
        d_vals = ",".join(deg_to_compass(pm[m]["dir"]) if pm.get(m) and pm[m].get("dir") is not None else "" for m in MEDIUM_MODELS)
        g_vals = ",".join(str(round(pm[m]["gust"])) if pm.get(m) and pm[m].get("gust") is not None else "" for m in MEDIUM_MODELS)
        lines.append(f"{r['spot']},{r['date']},{r['flag']},{wind_spread},{dir_spread},{gust_spread},{w_vals},{d_vals},{g_vals}")
    table = "\n".join(lines)

    upper_section = ""
    if upper:
        upper_lines = ["date,z500_m,t500_c,wind500_kt,flow500_dir"]
        for day in sorted(upper):
            u = upper[day]
            upper_lines.append(f"{day},{u['z500']},{u['t500']},{u['ws500']},{u['wd500']}")
        upper_section = (
            "\n\n500 hPa upper atmosphere context (GFS, central Aegean daily mean -- "
            f"z500>{Z500_RIDGE_M}m=ridge/stable, <{Z500_TROUGH_M}m=trough/disturbed; "
            f"t500<{T500_COLD_POOL_C}°C=cold pool/instability risk for the {TRIP_SEASON} Aegean, "
            f"{T500_NORMAL_C}°C is normal background):\n"
            + "\n".join(upper_lines)
        )

    conv_section = ""
    if convection:
        conv_lines = ["date,cape_max_jkg,t850_c,sst_c,sst_minus_t850_c"]
        for day in sorted(convection):
            c = convection[day]
            conv_lines.append(f"{day},{c['cape']},{c['t850']},{c['sst']},{c['delta']}")
        conv_section = ("\n\nConvection indicators (CAPE>500=moderate risk, SST-T850>13°C=waterspout risk):\n"
                        + "\n".join(conv_lines))

    local_knowledge_section = (
        "\nLocal context for this route -- use it to say whether a funnel, strait or lee-gust "
        f"zone at that spot makes the disagreement matter more (only where it applies):\n{LOCAL_KNOWLEDGE}\n"
        if LOCAL_KNOWLEDGE else "")

    prompt = f"""You are a sailing weather analyst. For each row in the table below, write exactly \
1-3 plain-English sentences (no markdown) explaining what the model disagreement means in practice \
for a sailor -- what the models are actually split on, what the upper-atmosphere and convection context \
suggests about which scenario is more likely, and the practical consequence. Use 500 hPa and CAPE data \
when available for that date.

Use only what is in the data. Be specific about the numbers. Do not use markdown. Do not invent \
anything. Respond ONLY with valid JSON: a single object mapping "spot|||date" keys to the note string.
Example key format: "{next(iter(SPOTS))}|||{TRIP_START}"
{local_knowledge_section}
Data:
{table}{upper_section}{conv_section}"""

    try:
        import anthropic
        client = anthropic.Anthropic(
            api_key=api_key,
            default_headers={"anthropic-workspace-id": ANTHROPIC_WORKSPACE_ID},
        )
        response = client.messages.create(
            model=SAILING_SUMMARY_MODEL,
            output_config={"effort": SAILING_SUMMARY_EFFORT},
            max_tokens=16000,
            messages=[{"role": "user", "content": prompt}],
        )
        raw = next((b.text for b in response.content if b.type == "text"), "")
        raw = raw.strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip()
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            # Response may be truncated mid-JSON -- extract all complete key:value
            # pairs we can find and return whatever is salvageable.
            result = {}
            for m in re.finditer(r'"([^"]+\|\|\|[^"]+)"\s*:\s*"((?:[^"\\]|\\.)*)"', raw):
                result[m.group(1)] = m.group(2)
            if result:
                print(f"  Disagreement notes: partial parse recovered {len(result)} entries", file=sys.stderr)
            return result
    except Exception as e:
        print(f"Disagreement notes skipped: {e}", file=sys.stderr)
        return {}


def generate_chart_summaries(charts_meta):
    """Send each chart PNG to Claude vision and ask for a plain-English synoptic
    summary. Returns a dict mapping 'date_product' -> summary text.
    Skips gracefully on missing API key or any call failure."""
    if not charts_meta:
        return {}
    api_key = claude_api_key()
    if not api_key:
        return {}

    import base64
    summaries = {}
    try:
        import anthropic
        client = anthropic.Anthropic(
            api_key=api_key,
            default_headers={"anthropic-workspace-id": ANTHROPIC_WORKSPACE_ID},
        )
    except ImportError:
        print("Chart summaries skipped: pip install anthropic", file=sys.stderr)
        return {}

    # Summaries are cached in a JSON file keyed by chart URL so we don't
    # re-call Claude when the chart image hasn't changed between runs.
    cache_file = CHARTS_DIR / "summaries.json"
    cache = {}
    if cache_file.exists():
        try:
            cache = json.loads(cache_file.read_text(encoding="utf-8"))
        except Exception:
            cache = {}

    for c in charts_meta:
        key = f"{c['date']}_{c['product']}"
        src = CHARTS_DIR / pathlib.Path(c["src"]).name
        url_file = CHARTS_DIR / f"{c['date']}_{c['product']}.url"
        chart_url = url_file.read_text(encoding="utf-8").strip() if url_file.exists() else key

        if chart_url in cache:
            summaries[key] = cache[chart_url]
            print(f"  Chart summary {c['date']} {c['product']}: cached")
            continue
        if not src.exists():
            continue
        try:
            img_b64 = base64.standard_b64encode(src.read_bytes()).decode()
            prompt = (
                f"This is an ECMWF official weather chart: {c['label']}, valid {c['date']}, "
                f"area South-East Europe / Aegean Sea. "
                "In 2-4 plain sentences (no markdown, no bullet points), describe what the synoptic "
                f"pattern shows and what it means practically for sailors on this route ({HEADING}): "
                "where the highs/lows/fronts are, the implied wind gradient and direction, and whether "
                "conditions look settled, transitional, or disturbed for that day."
            )
            response = client.messages.create(
                model=SAILING_SUMMARY_MODEL,
                output_config={"effort": SAILING_SUMMARY_EFFORT},
                max_tokens=512,
                messages=[{"role": "user", "content": [
                    {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": img_b64}},
                    {"type": "text", "text": prompt},
                ]}],
            )
            text = next((b.text for b in response.content if b.type == "text"), "").strip()
            if text:
                summaries[key] = text
                cache[chart_url] = text
                print(f"  Chart summary {c['date']} {c['product']}: {text[:80]}...")
        except Exception as e:
            print(f"  Chart summary {c['date']} {c['product']} skipped: {e}", file=sys.stderr)

    # Persist updated cache, pruned to only URLs present in this run so the
    # file doesn't grow unboundedly as ECMWF publishes new runs with new URLs.
    active_urls = set()
    for c in charts_meta:
        url_f = CHARTS_DIR / f"{c['date']}_{c['product']}.url"
        if url_f.exists():
            active_urls.add(url_f.read_text(encoding="utf-8").strip())
    pruned = {k: v for k, v in cache.items() if k in active_urls}
    try:
        cache_file.write_text(json.dumps(pruned, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass
    return summaries


def build_dashboard_payload(run_stamp, wind_records, wind_source_label, wind_opens_note,
                             sea_records, sea_opens_note, poseidon_records, poseidon_opens_note,
                             tiers, sailing_summary, upper=None, convection=None, card_summaries=None):
    dates = all_dates()
    params = {}

    wind_specs = [
        ("wind_mean", "Wind (mean)", "kt", 0),
        ("wind_max", "Wind (max)", "kt", 0),
        ("gust", "Gust (max)", "kt", 0),
        ("rain", "Rain", "mm", 1),
        ("temp_lo", "Temp (low)", "°C", 0),
        ("temp_hi", "Temp (high)", "°C", 0),
    ]
    disagree_notes = generate_disagreement_notes(wind_records, upper, convection) if wind_records else {}

    for key, label, unit, decimals in wind_specs:
        if wind_records:
            block = build_param_block(wind_records, dates, key, label, unit, decimals, wind_source_label,
                                      "No data for these trip dates yet -- rerun closer to the trip")
            if key == "wind_mean" and block.get("available"):
                flags_s, wind_span_s, gust_span_s, dir_spread_s, per_model_s = {}, {}, {}, {}, {}
                for spot in list(SPOTS.keys()):
                    flags_s[spot] = []
                    wind_span_s[spot] = []
                    gust_span_s[spot] = []
                    dir_spread_s[spot] = []
                    per_model_s[spot] = []
                    for d in dates:
                        m = next((r for r in wind_records if r["spot"] == spot and r["date"] == d), None)
                        flags_s[spot].append(m.get("flag") or "" if m else "")
                        wind_span_s[spot].append(list(m["wind_span"]) if m and m.get("wind_span") else None)
                        gust_span_s[spot].append(list(m["gust_span"]) if m and m.get("gust_span") else None)
                        dir_spread_s[spot].append(m.get("dir_spread") if m else None)
                        if m and m.get("flag") and m.get("per_model"):
                            pm = m["per_model"]
                            per_model_s[spot].append({
                                MEDIUM_MODEL_LABELS.get(code, code): {
                                    "wind": round(v["wind_mean"]) if v.get("wind_mean") is not None else None,
                                    "dir": deg_to_compass(v["dir"]) if v.get("dir") is not None else None,
                                    "gust": round(v["gust"]) if v.get("gust") is not None else None,
                                } for code, v in pm.items()
                            })
                        else:
                            per_model_s[spot].append(None)
                block["flags"] = flags_s
                block["windSpan"] = wind_span_s
                block["gustSpan"] = gust_span_s
                block["dirSpread"] = dir_spread_s
                block["perModel"] = per_model_s
                block["disagreeNotes"] = disagree_notes
            if key == "wind_max" and block.get("available"):
                # Per-model span of the daily max on wind-flagged days, shown
                # in place of the cross-model mean (same as wind_mean's cells).
                value_span = {}
                for spot in SPOTS:
                    value_span[spot] = []
                    for d in dates:
                        m = next((r for r in wind_records if r["spot"] == spot and r["date"] == d), None)
                        span = m.get("wind_max_span") if m and "wind" in (m.get("flag") or "").split("+") else None
                        value_span[spot].append(list(span) if span else None)
                block["valueSpan"] = value_span
            params[key] = block
        else:
            params[key] = placeholder_block(label, unit, wind_opens_note)

    if wind_records:
        dir_block = build_direction_block(wind_records, dates, "dir", "Wind direction", wind_source_label,
                                          "No data for these trip dates yet -- rerun closer to the trip")
        if dir_block.get("available"):
            # Re-use the flag data already computed for wind_mean so the
            # direction table can also show the ⚠ and open the same popup.
            wm = params.get("wind_mean", {})
            dir_block["flags"] = wm.get("flags", {})
            dir_block["dirSpread"] = wm.get("dirSpread", {})
            dir_block["perModel"] = wm.get("perModel", {})
            dir_block["gustSpan"] = wm.get("gustSpan", {})
            dir_block["windSpan"] = wm.get("windSpan", {})
            dir_block["disagreeNotes"] = wm.get("disagreeNotes", {})
            # Per-model direction strings for flagged cells, so the table can
            # show "NE / NW" instead of a misleading circular mean.
            dir_pm = {}
            for spot in list(SPOTS.keys()):
                dir_pm[spot] = []
                for d in dates:
                    m = next((r for r in wind_records if r["spot"] == spot and r["date"] == d), None)
                    flag = m.get("flag") or "" if m else ""
                    if "dir" in flag.split("+") and m and m.get("per_model"):
                        dirs_list = [
                            deg_to_compass(v["dir"])
                            for v in m["per_model"].values()
                            if v.get("dir") is not None
                        ]
                        dir_pm[spot].append(" / ".join(dict.fromkeys(dirs_list)) if dirs_list else None)
                    else:
                        dir_pm[spot].append(None)
            dir_block["dirPerModel"] = dir_pm
        params["wind_dir"] = dir_block
    else:
        params["wind_dir"] = placeholder_block("Wind direction", "", wind_opens_note)

    sea_source_label = "Open-Meteo Marine"
    if sea_records and any(r.get("source") == SEA_FILL_MODEL for r in sea_records):
        sea_source_label += f" (* = {SEA_FILL_LABEL} fill-in)"
    sea_specs = [("wave", "Wave height (Hs)", "m", 1), ("period", "Wave period", "s", 1)]
    for key, label, unit, decimals in sea_specs:
        if sea_records:
            params[key] = build_param_block(sea_records, dates, key, label, unit, decimals, sea_source_label,
                                             "Marine model doesn't reach these trip dates yet -- rerun closer to the trip")
        else:
            params[key] = placeholder_block(label, unit, sea_opens_note)

    # Steep-sea warning using wave steepness: Hs / wavelength, where
    # wavelength ≈ 1.56 * T² (deep water). steep > 0.04 catches roughly:
    # 1.0 m @ 4 s, 1.6 m @ 5 s, 2.3 m @ 6 s -- triggered by actually steep
    # seas rather than "short period" which fires too often in the Aegean.
    if sea_records and params["wave"].get("available") and params["period"].get("available"):
        steep_warn = {}
        for spot in list(SPOTS.keys()):
            steep_warn[spot] = []
            for i, d in enumerate(dates):
                ht = params["wave"]["series"][spot][i]
                per = params["period"]["series"][spot][i]
                steep = (ht / (1.56 * per ** 2)) if (ht and per) else 0
                steep_warn[spot].append(steep > 0.04)
        params["wave"]["shortPeriodWarn"] = steep_warn

    if sea_records:
        params["wave_dir"] = build_direction_block(sea_records, dates, "dir", "Wave direction", sea_source_label,
                                                    "Marine model doesn't reach these trip dates yet -- rerun closer to the trip")
    else:
        params["wave_dir"] = placeholder_block("Wave direction", "", sea_opens_note)

    # Tier 5 -- independent, additive; entirely absent from the payload (not
    # even a pending placeholder) when area.json's poseidon_enabled is false,
    # so a non-Greek area's dashboard shows no trace of a tier that could
    # never work for it.
    if POSEIDON_ENABLED:
        poseidon_specs = [
            ("poseidon_wind", "wind_mean", "Wind (mean)", "kt", 0),
            ("poseidon_wind_max", "wind_max", "Wind (max)", "kt", 0),
            ("poseidon_rain", "rain", "Rain", "mm", 1),
            ("poseidon_temp_lo", "temp_lo", "Temp (low)", "°C", 0),
            ("poseidon_temp_hi", "temp_hi", "Temp (high)", "°C", 0),
            ("poseidon_wave", "wave", "Wave height", "m", 1),
        ]
        for param_key, field, label, unit, decimals in poseidon_specs:
            if poseidon_records:
                params[param_key] = build_param_block(poseidon_records, dates, field, label, unit, decimals,
                                                       "HCMR Poseidon (unofficial)",
                                                       "No data for these trip dates yet -- rerun closer to the trip")
            else:
                params[param_key] = placeholder_block(label, unit, poseidon_opens_note)

        if poseidon_records:
            params["poseidon_wind_dir"] = build_direction_block(
                poseidon_records, dates, "dir", "Wind direction", "HCMR Poseidon (unofficial)",
                "No data for these trip dates yet -- rerun closer to the trip")
            params["poseidon_wave_dir"] = build_direction_block(
                poseidon_records, dates, "wave_dir", "Wave direction", "HCMR Poseidon (unofficial)",
                "No data for these trip dates yet -- rerun closer to the trip")
        else:
            params["poseidon_wind_dir"] = placeholder_block("Wind direction", "", poseidon_opens_note)
            params["poseidon_wave_dir"] = placeholder_block("Wave direction", "", poseidon_opens_note)

    # Synoptic charts -- scan what's been downloaded and include metadata so
    # the dashboard can render them.  Actual image files are NOT embedded here;
    # write_dashboard copies them to site/charts/ and the page references them
    # by relative path.  Only trip-date files that actually exist are included.
    trip_dates_set = set(dates)
    charts_meta = []
    prod_label_map = dict(CHART_PRODUCTS)
    if CHARTS_DIR.exists():
        for prod_id, prod_label in CHART_PRODUCTS:
            for date_str in sorted(trip_dates_set):
                f = CHARTS_DIR / f"{date_str}_{prod_id}.png"
                if f.exists():
                    charts_meta.append({
                        "date": date_str,
                        "product": prod_id,
                        "label": prod_label,
                        "src": f"charts/{f.name}",
                    })

    # Ask Claude to interpret each chart image -- only for charts that don't
    # already have a summary from a previous run (checked via the payload key).
    if charts_meta:
        print("Generating chart summaries...")
        chart_summaries = generate_chart_summaries(charts_meta)
        for c in charts_meta:
            key = f"{c['date']}_{c['product']}"
            if key in chart_summaries:
                c["summary"] = chart_summaries[key]

    return {
        "dates": dates, "runStamp": run_stamp, "places": list(SPOTS.keys()),
        "tiers": tiers, "params": params, "sailingSummary": sailing_summary,
        "pageTitle": PAGE_TITLE, "eyebrow": EYEBROW, "heading": HEADING,
        "labels": SPOT_LABELS,
        # For the footer's model-disagreement paragraph -- so it names the
        # actual configured models/thresholds instead of a hardcoded default
        # that could be wrong for a different area.json.
        "mediumModelsLabel": MEDIUM_MODELS_LABEL,
        "spreadWindKt": SPREAD_WIND_KT, "spreadDirDeg": SPREAD_DIR_DEG,
        "dirFlagMinWindKt": DIR_FLAG_MIN_WIND_KT,
        "charts": charts_meta,
        "convection": convection or {},
        "officialSources": OFFICIAL_SOURCES,
        "spotCoords": {name: list(coords) for name, coords in SPOTS.items()},
        "timezone": TRIP_TZ.key,
        "cardSummaries": card_summaries or {},
    }


def write_dashboard(payload):
    import shutil
    template = DASHBOARD_TEMPLATE.read_text(encoding="utf-8")
    coastline = COASTLINE_JSON.read_text(encoding="utf-8") if COASTLINE_JSON.exists() else "null"
    html = template.replace("__DASHBOARD_DATA_JSON__", json.dumps(payload, ensure_ascii=False))
    html = html.replace("__COASTLINE_DATA_JSON__", coastline)
    DASHBOARD_OUT.write_text(html, encoding="utf-8")
    # Separate publish dir with only index.html -- deploying SITE_DIR (not the
    # repo root) keeps runs.csv / the script / the token file off the public site.
    SITE_DIR.mkdir(exist_ok=True)
    (SITE_DIR / "index.html").write_text(html, encoding="utf-8")
    # Copy any chart images that this run's payload references into site/charts/
    # so they are deployed alongside the HTML.
    if payload.get("charts"):
        site_charts = SITE_DIR / "charts"
        site_charts.mkdir(exist_ok=True)
        for c in payload["charts"]:
            src = CHARTS_DIR / pathlib.Path(c["src"]).name
            dst = SITE_DIR / c["src"]
            if src.exists():
                shutil.copy2(src, dst)


def deploy_dashboard():
    """Publish site/ to EdgeOne Pages under a stable project name, so every
    run updates the same URL instead of minting a new one. No-ops cleanly
    (prints why) if the token isn't set up yet or the CLI isn't installed --
    this is meant to be safe to call from every run regardless."""
    token = os.environ.get("EDGEONE_API_TOKEN")
    if not token and EDGEONE_TOKEN_FILE.exists():
        token = EDGEONE_TOKEN_FILE.read_text(encoding="utf-8").strip()
    if not token:
        print(f"\nEdgeOne publish skipped: no token (set EDGEONE_API_TOKEN or write {EDGEONE_TOKEN_FILE.name}).")
        return

    script_dir = pathlib.Path(__file__).resolve().parent
    try:
        result = subprocess.run(
            ["npx", "edgeone", "makers", "deploy", str(SITE_DIR),
             "-n", EDGEONE_PROJECT_NAME, "-t", token, "--json"],
            cwd=script_dir, capture_output=True, text=True, timeout=120,
        )
    except FileNotFoundError:
        print("\nEdgeOne publish skipped: npx/node not found.")
        return
    except subprocess.TimeoutExpired:
        print("\nEdgeOne publish failed: deploy command timed out.", file=sys.stderr)
        return

    if result.returncode != 0:
        print(f"\nEdgeOne publish failed (exit {result.returncode}):", file=sys.stderr)
        print(result.stdout.strip() or result.stderr.strip(), file=sys.stderr)
        return

    # --json emits one line with a "url" field carrying ?eo_token=...&eo_time=...
    # (a signed, expiring access link). The bare *.edgeone.cool origin used to
    # serve the page on its own; since Dec 2026 EdgeOne answers it with 401
    # unless the link is signed, so the bare URL is no longer a working
    # bookmark -- a custom domain bound in the EdgeOne Makers console is the
    # stable public URL. So print the signed link every run (nothing on this
    # site or in this public repo is private -- owner's call), and in GitHub
    # Actions also put it on the run's summary page so it's one click away.
    line = next((l for l in result.stdout.splitlines() if l.strip().startswith("{")), None)
    url = None
    if line:
        try:
            data = json.loads(line)
            url = data.get("url") or data.get("deployUrl") or data.get("domain") or data.get("previewUrl")
        except json.JSONDecodeError:
            pass
    if url:
        print(f"\nPublished to EdgeOne Pages: {url.split('?')[0]}")
        if "?" in url:
            print(f"  Signed access link (the bare URL above answers 401 without it; expires): {url}")
            summary = os.environ.get("GITHUB_STEP_SUMMARY")
            if summary:
                with open(summary, "a", encoding="utf-8") as f:
                    f.write(f"### Dashboard\n\n[Open the dashboard (signed link, expires)]({url})\n\n"
                            "For a permanent link, bind a custom domain to the project in the "
                            "EdgeOne Makers console.\n")
    else:
        print(f"\nPublished to EdgeOne Pages (couldn't parse URL from output, full result below):\n{result.stdout.strip()}")


# ------------------------------------------------------------------- main --

def main():
    today = now_athens_date()
    # Minute-resolution, distinct from `today` -- shown as the dashboard's
    # "data captured" timestamp.
    run_stamp = dt.datetime.now(TRIP_TZ).isoformat(timespec="minutes")
    days_out = (TRIP_START - today).days
    print(f"Today {today}, trip starts in {days_out} days.")

    global _ai_off_reason
    if AI_MODE == "off":
        _ai_off_reason = f"Claude switched off ({AI_MODE_SOURCE} = off)"
    elif AI_MODE == "auto" and days_out > MEDIUM_RANGE_DAYS:
        _ai_off_reason = (f"Claude on auto, waits for the medium-range forecast "
                          f"(<= {MEDIUM_RANGE_DAYS} days out; trip is {days_out} days out)")
    print(f"AI summaries: {_ai_off_reason or f'enabled ({AI_MODE_SOURCE} = {AI_MODE})'}.")

    # Snapshot the previous run's data before anything below overwrites it --
    # runs.csv itself only ever holds the latest run (see log_rows), but the
    # file on disk right now is still whatever the *last* run left behind
    # (checked out fresh from git in CI), so this is the last chance to read
    # it. Feeds the LLM summary a same-trip before/after comparison without
    # needing runs.csv to accumulate history again.
    previous_run_csv = RUNS_CSV.read_text(encoding="utf-8") if RUNS_CSV.exists() else None
    # A header-only file (reset when the trip/route changes) has nothing to
    # compare against -- treat it like a first run.
    if previous_run_csv and len(previous_run_csv.strip().splitlines()) < 2:
        previous_run_csv = None

    ec46_records = medium_records = sea_records = None
    ec46_available = TRIP_START - dt.timedelta(days=EXTENDED_RANGE_DAYS)
    medium_available = TRIP_START - dt.timedelta(days=MEDIUM_RANGE_DAYS)

    print()
    if days_out > EXTENDED_RANGE_DAYS:
        print(f"ECMWF EC46 extended range (46-day) will start covering the trip from ~{ec46_available}.")
    else:
        print("##### ECMWF EC46 sub-seasonal, 51-member ENSEMBLE MEAN (36 km) #####")
        print("Ensemble mean smooths out fronts. Read wind as 'regime tendency', not a forecast.")
        records = []
        for name, (lat, lon) in SPOTS.items():
            try:
                records += extract_ec46_records(name, ec46(lat, lon))
            except Exception as e:
                print(f"{name}: failed ({e})", file=sys.stderr)
        if records:
            ec46_records = records
            log_rows(ec46_run_rows(records, run_stamp))
            print_wind_day_tables(records, show_flag=False)
            print_wind_trip_summary("EC46 extended range", records)

    print()
    if days_out > MEDIUM_RANGE_DAYS:
        print(f"Medium-range consensus ({MEDIUM_MODELS_LABEL}) will start covering the trip from ~{medium_available}.")
    else:
        print(f"##### Medium-range consensus: mean of {MEDIUM_MODELS_LABEL} #####")
        ns_km, ew_km = kernel_span_km()
        print(f"Each model sampled over a ~{ns_km:.0f}x{ew_km:.0f}km kernel (3x3 grid, {KERNEL_STEP_DEG} deg step) around "
              "every spot, not one point. Wind/temp/rain/direction = kernel mean; gust = kernel max, "
              "then worst case across the models. Flag = models disagree on wind "
              f"(>{SPREAD_WIND_KT}kt spread) or direction (>{SPREAD_DIR_DEG}deg spread, wind >= {DIR_FLAG_MIN_WIND_KT}kt). "
              "Per-model detail is in runs.csv.")
        records = []
        for name, (lat, lon) in SPOTS.items():
            try:
                records += extract_medium_records(name, medium_range(lat, lon))
            except Exception as e:
                print(f"{name}: failed ({e})", file=sys.stderr)
        if records:
            medium_records = records
            log_rows(medium_run_rows(records, run_stamp))
            print_wind_day_tables(records, show_flag=True)
            print_wind_trip_summary("Medium-range consensus", records)

    print()
    if days_out > MEDIUM_RANGE_DAYS:
        print(f"Sea state (wave height/period/direction) will start covering the trip from ~{medium_available}.")
    else:
        print("##### Sea state: significant wave height, period, direction #####")
        ns_km, ew_km = kernel_span_km()
        print(f"Same ~{ns_km:.0f}x{ew_km:.0f}km kernel as wind (3x3 grid, {KERNEL_STEP_DEG} deg step): wave height = kernel max "
              "(worst case, same reasoning as gust); period/direction = kernel mean. Single model "
              "(Open-Meteo Marine), no models-consensus step on top.")
        print(f"Dates past best_match's ~9-10 day horizon are filled from {SEA_FILL_LABEL} (marked * on the dashboard).")
        records = []
        for name, (lat, lon) in SPOTS.items():
            try:
                spot_records = extract_sea_state_records(name, sea_state(lat, lon))
                try:
                    fill_sea_state_gaps(name, lat, lon, spot_records)
                except Exception as e:
                    print(f"{name}: {SEA_FILL_LABEL} gap-fill failed ({e})", file=sys.stderr)
                records += spot_records
            except Exception as e:
                print(f"{name}: failed ({e})", file=sys.stderr)
        if records:
            sea_records = records
            log_rows(sea_state_run_rows(records, run_stamp))
            print_sea_state_day_tables(records)
            print_sea_state_trip_summary(records)

    chart_tier_live = False
    print()
    if days_out > MEDIUM_RANGE_DAYS:
        print("ECMWF official synoptic charts open up around 9-10 days out.")
    else:
        print(f"##### ECMWF official synoptic charts (fronts / highs / lows / gradient wind) #####")
        print(f"Source: charts.ecmwf.int, area '{CHART_PROJECTION.replace('opencharts_', '')}'. "
              "Real ECMWF rendering, not derived numbers -- read pressure contours for fronts/lows.")
        CHARTS_DIR.mkdir(exist_ok=True)
        any_chart = False
        for prod_id, prod_label in CHART_PRODUCTS:
            print(f"  {prod_label}:")
            date = TRIP_START
            while date <= TRIP_END:
                try:
                    url, desc = chart_for_date(date, prod_id)
                except Exception as e:
                    print(f"    {date}: failed ({e})", file=sys.stderr)
                    date += dt.timedelta(days=1)
                    continue
                if url:
                    any_chart = True
                    dest = CHARTS_DIR / f"{date.isoformat()}_{prod_id}.png"
                    url_cache = CHARTS_DIR / f"{date.isoformat()}_{prod_id}.url"
                    cached_url = url_cache.read_text(encoding="utf-8").strip() if url_cache.exists() else ""
                    if dest.exists() and cached_url == url:
                        print(f"    {date}: chart unchanged (same URL), skipping")
                        date += dt.timedelta(days=1)
                        continue
                    try:
                        save_chart(url, dest)
                        url_cache.write_text(url, encoding="utf-8")
                        print(f"    {date}: saved {dest.name}")
                    except Exception as e:
                        print(f"    {date}: failed to save chart ({e})", file=sys.stderr)
                else:
                    print(f"    {date}: {desc}")
                date += dt.timedelta(days=1)
        if not any_chart:
            print("(None of the trip dates are inside the chart horizon yet -- rerun closer to the trip.)")
        chart_tier_live = any_chart

    # Tier 5, right next to tier 4 in the console: independent, purely
    # additive HCMR Poseidon regional forecast -- see the POSEIDON_* block
    # above for what this is and its unofficial/undocumented caveats. Gated
    # the same as tiers 2-3 (attempt from 15 days out), but its own real
    # horizon is much shorter (~5-6 days, not published) -- state below
    # reflects whether trip dates actually came back, not an assumed cutoff.
    poseidon_records = None
    print()
    if not POSEIDON_ENABLED:
        pass
    elif days_out > MEDIUM_RANGE_DAYS:
        print(f"HCMR Poseidon regional forecast (unofficial) will start covering the trip from ~{medium_available} "
              "(its actual short horizon may be much narrower -- checked at that point).")
    else:
        print("##### HCMR Poseidon regional forecast: wind + wave (unofficial, Greek-seas-specific) #####")
        print("Independent second opinion alongside the ECMWF chart above -- own model, own point (no kernel), "
              "no gust or wave-period field available from this source. Not a documented/stable API; "
              "see aegean_forecast.py's POSEIDON_* comments.")
        records = []
        for name, (lat, lon) in SPOTS.items():
            try:
                wind_data = poseidon_forecast(POSEIDON_WIND_MODEL, lat, lon)
                wave_data = poseidon_wave_forecast(lat, lon)
                records += extract_poseidon_records(name, wind_data, wave_data)
            except Exception as e:
                print(f"{name}: failed ({e})", file=sys.stderr)
        if records:
            poseidon_records = records
            log_rows(poseidon_run_rows(records, run_stamp))
            print_poseidon_day_tables(records)
            print_poseidon_trip_summary(records)
        else:
            print("(Trip dates are beyond HCMR's actual short horizon yet -- rerun closer to the trip.)")

    # Medium-range consensus supersedes EC46 once it's live -- it's
    # independent models agreeing (or flagged when they don't), not a single
    # coarse ensemble mean, so prefer it for the dashboard's wind/temp/rain cards.
    # For trip dates beyond the medium-range horizon, fill in EC46 values so
    # the cards don't show blank cells for the back half of the trip.
    # Name only the models that actually returned trip data -- a model whose
    # horizon is shorter than the trip distance (ICON, ~7.5 days) is dropped
    # from per_model, and the label shouldn't claim it's in the mean.
    medium_label = MEDIUM_MODELS_LABEL
    if medium_records:
        present = {m for r in medium_records for m in r["per_model"]}
        missing = [MEDIUM_MODEL_LABELS[m] for m in MEDIUM_MODELS if m not in present]
        medium_label = " / ".join(MEDIUM_MODEL_LABELS[m] for m in MEDIUM_MODELS if m in present)
        if missing:
            medium_label += f"; {' / '.join(missing)} not in range yet"
    if medium_records and ec46_records:
        # Keyed per spot AND date: a spot whose medium-range fetch failed
        # outright still gets EC46 rather than a blank column.
        medium_keys = {(r["spot"], r["date"]) for r in medium_records}
        ec46_fill = [r for r in ec46_records if (r["spot"], r["date"]) not in medium_keys]
        wind_records = medium_records + ec46_fill
        wind_source_label = f"Medium-range consensus ({medium_label}); EC46 where medium-range hasn't reached"
    elif medium_records:
        wind_records, wind_source_label = medium_records, f"Medium-range consensus ({medium_label})"
    elif ec46_records:
        wind_records, wind_source_label = ec46_records, "EC46 ensemble mean"
    else:
        wind_records, wind_source_label = None, None

    tiers = [
        {"name": "EC46 extended range", "state": "live" if ec46_records else "pending",
         "note": "51-member ensemble mean" if ec46_records else f"opens ~{ec46_available}"},
        {"name": "Medium-range consensus", "state": "live" if medium_records else "pending",
         "note": medium_label if medium_records else f"opens ~{medium_available}"},
        {"name": "Sea state", "state": "live" if sea_records else "pending",
         "note": "Open-Meteo Marine" if sea_records else f"opens ~{medium_available}"},
        {"name": "ECMWF synoptic charts", "state": "live" if chart_tier_live else "pending",
         "note": "MSLP + 850 hPa wind, per day" if chart_tier_live else "opens ~9-10 days out"},
    ]
    if POSEIDON_ENABLED:
        tiers.append({"name": "Poseidon regional (unofficial)", "state": "live" if poseidon_records else "pending",
                       "note": "HCMR wind + wave" if poseidon_records else "horizon ~5-6 days — rerun closer to the trip"})

    print()
    upper = None
    convection = None
    if wind_records:
        print("Fetching 500 hPa upper-atmosphere data (GFS)...")
        upper = fetch_500hpa(all_dates())
        if upper:
            print(f"  Got 500 hPa data for {len(upper)} days: z500 range "
                  f"{min(v['z500'] for v in upper.values())}–{max(v['z500'] for v in upper.values())} m")
        else:
            print("  (no 500 hPa data for trip dates yet)")

        print("Fetching convection indicators (CAPE, T850, SST)...")
        convection = fetch_convection(all_dates())
        if convection:
            flagged = [d for d, c in convection.items()
                       if (c["cape"] or 0) > 500 or (c["delta"] or 0) > 13]
            print(f"  Got convection data for {len(convection)} days"
                  + (f"; elevated risk days: {', '.join(flagged)}" if flagged else ""))
        else:
            print("  (no convection data)")

    print("Generating per-card summaries...")
    card_summaries = generate_card_summaries(wind_records, wind_source_label, sea_records, upper, convection)
    if card_summaries:
        print(f"  Got summaries for: {', '.join(card_summaries.keys())}")

    sailing_summary = generate_sailing_summary(wind_records, wind_source_label, sea_records,
                                               previous_run_csv, upper, convection)
    if sailing_summary:
        print(f"##### Sailing summary ({SAILING_SUMMARY_MODEL}, read the numbers above too) #####")
        print(sailing_summary)

    payload = build_dashboard_payload(
        run_stamp=run_stamp,
        wind_records=wind_records, wind_source_label=wind_source_label,
        wind_opens_note=f"Opens ~{ec46_available} (EC46 extended range)",
        sea_records=sea_records,
        sea_opens_note=f"Sea state opens ~{medium_available} — rerun the forecast script closer to the trip",
        poseidon_records=poseidon_records,
        poseidon_opens_note="HCMR Poseidon (unofficial) — horizon is ~5-6 days; rerun closer to the trip",
        tiers=tiers, sailing_summary=sailing_summary, upper=upper, convection=convection,
        card_summaries=card_summaries,
    )
    write_dashboard(payload)
    print(f"\nDashboard written to {DASHBOARD_OUT}")
    deploy_dashboard()


if __name__ == "__main__":
    main()
