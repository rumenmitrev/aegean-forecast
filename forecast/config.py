"""Area/trip configuration layer: loads area.json and derives every
module-level constant the pipeline reads (trip window, chart projection,
page text, spots, models, thresholds, Poseidon settings, file paths).
Pure data -- no behaviour; import-time side effect is reading area.json."""
import datetime as dt
import json
import pathlib
from zoneinfo import ZoneInfo

# Repo root: every path below is built from it (this file lives in forecast/).
ROOT = pathlib.Path(__file__).resolve().parent.parent

# ---------------------------------------------------------- area config --

# Everything specific to *this* area/trip lives in area.json, not here --
# see the module docstring. Loaded once at import time; every area-specific
# "constant" below is derived from this dict, not hand-edited in this file.
AREA_CONFIG_FILE = ROOT / "area.json"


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

# Public URL of the published dashboard (GitHub Pages) -- optional; used for
# the page's share-preview tags and printed at the end of a run.
SITE_URL = _area.get("site_url", "")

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

CHART_PRODUCTS = [
    ("medium-mslp-wind850",  "MSLP + 850 hPa wind"),
    ("medium-z500-t850",     "500 hPa geopotential + 850 hPa temperature"),
]
CHART_PRODUCT = CHART_PRODUCTS[0][0]  # kept for the tier label / legacy paths
CHARTS_DIR = ROOT / "charts"
RUNS_CSV = ROOT / "runs.csv"
# One small file per run (committed by the workflow); see forecast/history.py.
HISTORY_DIR = ROOT / "history"
# area.json's optional "trend" block (overrides only; forecast.trend merges it
# over its defaults -- config can't import trend, which imports util -> config).
TREND_AREA = _area.get("trend", {})
# Hourly wind grid for the weather router (forecast/routing_data.py): each
# run's grid is cached here and the latest few are blended.
GRID_CACHE_DIR = ROOT / "cache" / "grids"
# area.json's "routing" block (boat, limits, settings, stops, grid_*).
ROUTING = _area.get("routing", {})
GRID_STEP_DEG = ROUTING.get("grid_step_deg", 0.2)
GRID_PAD_HOURS = ROUTING.get("grid_pad_hours", 12)
GRID_KEEP_RUNS = ROUTING.get("grid_keep_runs", 3)
# Real OSM coastline for the map card -- built once per area by
# fetch_coastline.py, not regenerated on every forecast run (unlike
# everything else write_dashboard embeds).
COASTLINE_JSON = ROOT / "coastline.json"
DASHBOARD_TEMPLATE = ROOT / "dashboard_template.html"
DASHBOARD_OUT = ROOT / "dashboard.html"
# GitHub Pages publish: the workflow uploads this dedicated site/ dir
# (index.html + charts/ only, never the repo root) as the Pages artifact.
SITE_DIR = ROOT / "site"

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
