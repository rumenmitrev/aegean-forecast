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

Package layout (this file is the entry point: re-exports + main()):
    forecast/config.py   area.json loading and every config-derived constant
    forecast/util.py     small helpers: angles, formatting, dates, kernel grid, fetch()
    forecast/sources/    data pulls: ec46, medium, marine, upper_air, charts, poseidon
    forecast/records.py  turns source output into records and runs.csv rows
    forecast/runlog.py   appends rows to runs.csv
    forecast/report.py   console tables and trip-wide summaries
    forecast/history.py  saves each run's forecast to history/ (one small file per run)
    forecast/gridblend.py blend of the last runs' hourly wind grids (most probable)
    forecast/routing_data.py wind grid fetch/cache/publish + payload["routing"]
    forecast/trend.py    most-probable value + stability/confidence from the saved runs
    forecast/ai.py       Claude calls (card/sailing/chart summaries, disagreement notes)
    forecast/render.py   dashboard payload building and HTML writing
"""
import csv
import json
import pathlib
import datetime as dt
import sys
import time

# Configuration constants (area.json)
from forecast.config import (
    ROOT, strip_json_comments, load_area_config, _area,
    TRIP_START, TRIP_END, TRIP_TZ, CHART_PROJECTION, SITE_URL, SPOTS,
    EXTENDED_RANGE_DAYS, MEDIUM_RANGE_DAYS,
    CHART_PRODUCTS, CHARTS_DIR, RUNS_CSV, HISTORY_DIR, TREND_AREA, DASHBOARD_OUT, SITE_DIR,
    SAILING_SUMMARY_MODEL, ROUTING, GRID_CACHE_DIR, GRID_STEP_DEG, GRID_PAD_HOURS, GRID_KEEP_RUNS,
    COASTLINE_JSON,
    SPREAD_WIND_KT, SPREAD_DIR_DEG, DIR_FLAG_MIN_WIND_KT,
    MEDIUM_MODELS, MEDIUM_MODEL_LABELS, MEDIUM_MODELS_LABEL,
    KERNEL_STEP_DEG,
    POSEIDON_ENABLED, POSEIDON_WIND_MODEL, POSEIDON_WIND_FIELDS,
    POSEIDON_WAVE_FIELDS, POSEIDON_MS_TO_KT,
)
# Helpers
from forecast.util import (
    deg_to_compass, angular_diff, circular_mean_deg, mean, fmt_num, fnum,
    now_athens_date, trip_dates, all_dates, kernel_points, kernel_span_km, fetch, trip_phase, TRIP_OVER_NOTE,
)
# Data sources
from forecast.sources.ec46 import ec46
from forecast.sources.medium import medium_range
from forecast.sources.upper_air import fetch_500hpa, fetch_convection
from forecast.sources.marine import sea_state, fill_sea_state_gaps, SEA_FILL_MODEL, SEA_FILL_LABEL
from forecast.sources.charts import (
    opencharts_product, chart_link, long_range_base_time, chart_for_date, save_chart,
)
from forecast.sources.poseidon import poseidon_forecast, parse_poseidon_series, poseidon_wave_forecast
# runs.csv logging
from forecast.runlog import log_rows
# Console reports
from forecast.report import (
    print_poseidon_day_tables, print_poseidon_trip_summary, print_wind_day_tables,
    print_sea_state_day_tables, print_wind_trip_summary, print_sea_state_trip_summary,
)
# Claude summaries
import forecast.ai as ai
from forecast.ai import (
    resolve_ai_mode, AI_MODE, AI_MODE_SOURCE, claude_api_key,
    generate_card_summaries, generate_sailing_summary,
)
# Records
from forecast.records import (
    extract_ec46_records, extract_medium_records, extract_sea_state_records,
    extract_poseidon_records, ec46_run_rows, medium_run_rows, sea_state_run_rows,
    poseidon_run_rows,
)
# Forecast history and trend
from forecast import history, trend, routing_data
# Dashboard rendering
from forecast.render import (
    FILL_NOTES, cell_notes, build_param_block, build_direction_block, placeholder_block,
    build_dashboard_payload, write_dashboard,
)


def save_history_and_trend(run_stamp, wind_records, sea_records, wind_source_label):
    """Store this run in history/, reload the runs for this trip and compute
    the most-probable trend. -> {"runs", "run_stamps", "trends"}."""
    settings = trend.settings_from_area(TREND_AREA)
    saved = history.save_run(HISTORY_DIR, run_stamp, TRIP_START, TRIP_END, SPOTS,
                             wind_records, sea_records, wind_source_label)
    print(f"History: saved {pathlib.Path(saved).name}" if saved
          else "History: nothing to save this run (no wind or sea data yet).")
    runs = history.load_runs(HISTORY_DIR, TRIP_START, TRIP_END, SPOTS,
                             max_age_days=settings["max_age_days"], now=run_stamp)
    trends = trend.compute_trends(runs, run_stamp, settings)
    conf = [t["confidence"] for t in trends.values()]
    print(f"Trend: {len(runs)} run(s) used; confidence high {conf.count('high')}, "
          f"medium {conf.count('medium')}, low {conf.count('low')}.")
    return {"runs": len(runs), "run_stamps": [r["run_stamp"] for r in runs], "trends": trends}


def main():
    today = now_athens_date()
    # Minute-resolution, distinct from `today` -- shown as the dashboard's
    # "data captured" timestamp.
    run_stamp = dt.datetime.now(TRIP_TZ).isoformat(timespec="minutes")
    days_out = (TRIP_START - today).days
    phase = trip_phase(today)
    over = phase == "after"
    def pend(note):  # "opens ~..." notes make no sense once the trip is over
        return TRIP_OVER_NOTE if over else note
    if phase == "before":
        print(f"Today {today}, trip starts in {days_out} days.")
    elif phase == "during":
        print(f"Today {today}, trip in progress (day {-days_out + 1} of {(TRIP_END - TRIP_START).days + 1}).")
    else:
        print(f"Today {today}, trip ended {(today - TRIP_END).days} days ago -- nothing left to forecast.")

    if AI_MODE == "off":
        ai._ai_off_reason = f"Claude switched off ({AI_MODE_SOURCE} = off)"
    elif AI_MODE == "auto" and over:
        ai._ai_off_reason = "Claude on auto, off: the trip is over"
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
                if date < today:
                    print(f"    {date}: past date -- no chart")
                    date += dt.timedelta(days=1)
                    continue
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
            print("(Trip is over -- no charts for past dates.)" if over else
                  "(None of the trip dates are inside the chart horizon yet -- rerun closer to the trip.)")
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
            print("(Trip is over -- no regional forecast for past dates.)" if over else
                  "(Trip dates are beyond HCMR's actual short horizon yet -- rerun closer to the trip.)")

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
         "note": "51-member ensemble mean" if ec46_records else pend(f"opens ~{ec46_available}")},
        {"name": "Medium-range consensus", "state": "live" if medium_records else "pending",
         "note": medium_label if medium_records else pend(f"opens ~{medium_available}")},
        {"name": "Sea state", "state": "live" if sea_records else "pending",
         "note": "Open-Meteo Marine" if sea_records else pend(f"opens ~{medium_available}")},
        {"name": "ECMWF synoptic charts", "state": "live" if chart_tier_live else "pending",
         "note": "MSLP + 850 hPa wind, per day" if chart_tier_live else pend("opens ~9-10 days out")},
    ]
    if POSEIDON_ENABLED:
        tiers.append({"name": "Poseidon regional (unofficial)", "state": "live" if poseidon_records else "pending",
                       "note": "HCMR wind + wave" if poseidon_records else pend("horizon ~5-6 days — rerun closer to the trip")})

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

    trend_info = save_history_and_trend(run_stamp, wind_records, sea_records, wind_source_label)

    grid_info = None
    try:
        bbox = json.loads(COASTLINE_JSON.read_text(encoding="utf-8"))["bbox"]
        grid_info = routing_data.update_wind_grid(
            dt.datetime.now(dt.timezone.utc), run_stamp, TRIP_START, TRIP_END, TRIP_TZ, bbox,
            MEDIUM_MODELS, TREND_AREA, GRID_STEP_DEG, GRID_PAD_HOURS, GRID_KEEP_RUNS,
            GRID_CACHE_DIR, SITE_DIR)
    except Exception as e:
        print(f"Wind grid: skipped ({e})", file=sys.stderr)
    routing_payload = routing_data.build_routing_payload(
        ROUTING, SPOTS, TRIP_START, grid_info,
        routing_data.grid_note(days_out, MEDIUM_RANGE_DAYS, TRIP_START, trip_over=over))

    print("Generating per-card summaries...")
    card_summaries = generate_card_summaries(wind_records, wind_source_label, sea_records, upper, convection)
    if card_summaries:
        print(f"  Got summaries for: {', '.join(card_summaries.keys())}")

    sailing_summary = generate_sailing_summary(wind_records, wind_source_label, sea_records,
                                               previous_run_csv, upper, convection, trend=trend_info)
    if sailing_summary:
        print(f"##### Sailing summary ({SAILING_SUMMARY_MODEL}, read the numbers above too) #####")
        print(sailing_summary)

    payload = build_dashboard_payload(
        run_stamp=run_stamp,
        wind_records=wind_records, wind_source_label=wind_source_label,
        wind_opens_note=pend(f"Opens ~{ec46_available} (EC46 extended range)"),
        sea_records=sea_records,
        sea_opens_note=pend(f"Sea state opens ~{medium_available} — rerun the forecast script closer to the trip"),
        poseidon_records=poseidon_records,
        poseidon_opens_note=pend("HCMR Poseidon (unofficial) — horizon is ~5-6 days; rerun closer to the trip"),
        tiers=tiers, sailing_summary=sailing_summary, upper=upper, convection=convection,
        card_summaries=card_summaries, trend=trend_info, routing=routing_payload, trip_over=over,
    )
    write_dashboard(payload)
    print(f"\nDashboard written to {DASHBOARD_OUT} (publish dir: {SITE_DIR}/)")
    if SITE_URL:
        print(f"Published by the GitHub Actions 'pages' job to: {SITE_URL}")


if __name__ == "__main__":
    main()
