#!/usr/bin/env python3
"""
Sailing forecast pull, config-driven via area.json.

New area or dates: edit area.json -- trip_start/trip_end/timezone,
chart_projection, site_url, page_title/eyebrow/heading, the
spots list (name/lat/lon/short/short_mobile), medium_models (which models
feed the medium-range consensus), and optional kernel_step_deg,
map_pad_lon/map_pad_lat, spread_wind_kt/spread_dir_deg/dir_flag_min_wind_kt,
local_knowledge, upper_air (seasonal 500 hPa thresholds for the AI prompts)
and ai (Claude on/off/auto switch). No code edit needed for any of that. What still needs a
manual step (documented in README.md): rerun fetch_coastline.py after
changing spots, and set up a fresh GitHub repo (Actions + Pages) if this is
meant to run as a second, independent area alongside this one -- that's
about *where*/*when* it publishes, not what data it shows.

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
import os
import pathlib
import re
import sys
import time

import requests

from forecast.config import (
    AREA_CONFIG_FILE, ROOT, strip_json_comments, load_area_config, _area,
    TRIP_START, TRIP_END, TRIP_TZ, CHART_PROJECTION, SITE_URL,
    PAGE_TITLE, EYEBROW, HEADING, SPOTS, SPOT_LABELS, LOCAL_KNOWLEDGE, OFFICIAL_SOURCES,
    EXTENDED_RANGE_DAYS, MEDIUM_RANGE_DAYS,
    CHART_PRODUCTS, CHART_PRODUCT, CHARTS_DIR, RUNS_CSV, COASTLINE_JSON,
    DASHBOARD_TEMPLATE, DASHBOARD_OUT, SITE_DIR,
    SAILING_SUMMARY_MODEL, SAILING_SUMMARY_EFFORT, ANTHROPIC_WORKSPACE_ID, RUN_FIELDS,
    SPREAD_WIND_KT, SPREAD_DIR_DEG, DIR_FLAG_MIN_WIND_KT,
    Z500_RIDGE_M, Z500_TROUGH_M, T500_COLD_POOL_C, T500_NORMAL_C, TRIP_SEASON,
    PLACE_WIDTH, DAILY_VARS, DAILY, SEA_DAILY,
    MEDIUM_MODELS, MEDIUM_MODEL_LABELS, MEDIUM_MODELS_LABEL, CELL_SELECTION,
    KERNEL_STEP_DEG, KERNEL_OFFSETS,
    POSEIDON_ENABLED, POSEIDON_BASE, POSEIDON_WIND_MODEL, POSEIDON_WIND_FIELDS,
    POSEIDON_WAVE_MODEL, POSEIDON_WAVE_FIELDS, POSEIDON_MS_TO_KT,
    POSEIDON_WAVE_FALLBACK_OFFSETS_DEG,
)
from forecast.util import (
    deg_to_compass, angular_diff, circular_mean_deg, mean, fmt_num, fnum,
    now_athens_date, trip_dates, all_dates, kernel_points, kernel_span_km, fetch,
)

from forecast.sources.ec46 import ec46
from forecast.sources.medium import medium_range
from forecast.sources.upper_air import fetch_500hpa, fetch_convection
from forecast.sources.marine import sea_state, fill_sea_state_gaps, SEA_FILL_MODEL, SEA_FILL_LABEL
from forecast.sources.charts import (
    opencharts_product, chart_link, _OPENCHARTS_TS, long_range_base_time,
    _chart_from_base, chart_for_date, save_chart,
)
from forecast.sources.poseidon import poseidon_forecast, parse_poseidon_series, poseidon_wave_forecast
from forecast.runlog import log_rows
from forecast.report import (
    print_poseidon_day_tables, print_poseidon_trip_summary, print_wind_day_tables,
    print_sea_state_day_tables, print_wind_trip_summary, print_sea_state_trip_summary,
    col_range, named_extremes,
)
import forecast.ai as ai
from forecast.ai import (
    AI_MODES, resolve_ai_mode, AI_MODE, AI_MODE_SOURCE,
    claude_api_key, summary_data_table, build_methodology_text, generate_card_summaries,
    generate_sailing_summary, generate_disagreement_notes, generate_chart_summaries,
)
from forecast.records import (
    extract_ec46_records, extract_medium_records, extract_sea_state_records,
    extract_poseidon_records, ec46_run_rows, medium_run_rows, sea_state_run_rows,
    poseidon_run_rows, by_date,
)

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


# --------------------------------------------------- dashboard.html output --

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
    # Head tags are baked in server-side (not only set by JS) so link previews
    # in chat apps / search engines -- which don't run JS -- show the real
    # title and route instead of the template's placeholder.
    from html import escape
    description = f"{EYEBROW} -- {HEADING}. Wind, sea state and model-consensus forecast " \
                  f"for {TRIP_START:%-d %b} - {TRIP_END:%-d %b %Y}."
    head_tags = (f'<title>{escape(PAGE_TITLE)}</title>\n'
                 f'<meta name="description" content="{escape(description)}">\n'
                 f'<meta property="og:type" content="website">\n'
                 f'<meta property="og:title" content="{escape(PAGE_TITLE)}">\n'
                 f'<meta property="og:description" content="{escape(description)}">')
    if SITE_URL:
        head_tags += f'\n<meta property="og:url" content="{escape(SITE_URL)}">'
    html = template.replace("<title>Sailing Forecast</title>", head_tags)
    html = html.replace("__DASHBOARD_DATA_JSON__", json.dumps(payload, ensure_ascii=False))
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


def main():
    today = now_athens_date()
    # Minute-resolution, distinct from `today` -- shown as the dashboard's
    # "data captured" timestamp.
    run_stamp = dt.datetime.now(TRIP_TZ).isoformat(timespec="minutes")
    days_out = (TRIP_START - today).days
    print(f"Today {today}, trip starts in {days_out} days.")

    if AI_MODE == "off":
        ai._ai_off_reason = f"Claude switched off ({AI_MODE_SOURCE} = off)"
    elif AI_MODE == "auto" and days_out > MEDIUM_RANGE_DAYS:
        ai._ai_off_reason = (f"Claude on auto, waits for the medium-range forecast "
                             f"(<= {MEDIUM_RANGE_DAYS} days out; trip is {days_out} days out)")
    print(f"AI summaries: {ai._ai_off_reason or f'enabled ({AI_MODE_SOURCE} = {AI_MODE})'}.")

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
    print(f"\nDashboard written to {DASHBOARD_OUT} (publish dir: {SITE_DIR}/)")
    if SITE_URL:
        print(f"Published by the GitHub Actions 'pages' job to: {SITE_URL}")


if __name__ == "__main__":
    main()
