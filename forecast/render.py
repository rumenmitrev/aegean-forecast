"""Dashboard rendering: payload building and HTML writing."""
import json
import pathlib

from forecast.config import (
    CHARTS_DIR, CHART_PRODUCTS, COASTLINE_JSON, ROOT, DASHBOARD_OUT, DASHBOARD_TEMPLATE,
    DIR_FLAG_MIN_WIND_KT, EYEBROW, HEADING, MEDIUM_MODELS_LABEL, MEDIUM_MODEL_LABELS,
    OFFICIAL_SOURCES, PAGE_TITLE, POSEIDON_ENABLED, SITE_DIR, SITE_URL, SPOTS,
    SPOT_LABELS, SPREAD_DIR_DEG, SPREAD_WIND_KT, TRIP_END, TRIP_START, TRIP_TZ,
)
from forecast.util import TRIP_OVER_NOTE, all_dates, circular_mean_deg, deg_to_compass
from forecast.sources.marine import SEA_FILL_LABEL, SEA_FILL_MODEL
from forecast.ai import generate_chart_summaries, generate_disagreement_notes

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


TREND_FIELDS = ("wind_mean", "wind_max", "gust", "dir", "wave", "rain")
TREND_HIST_MAX = 8


def _trend_num(v, field):
    if v is None:
        return None
    return int(round(v)) % 360 if field == "dir" else round(v, 1)


def _trend_delta(v, field):
    if v is None:
        return None
    return int(round(v)) if field == "dir" else round(v, 1)


def _trend_cell(t, field):
    if t is None:
        return None
    value = "VAR" if t.get("variable") else _trend_num(t["value"], field)
    return {"value": value, "stability": t["stability"], "confidence": t["confidence"],
            "spread": round(t["spread"], 1), "deltaLast": _trend_delta(t["delta_last"], field),
            "nRuns": t["n_runs"],
            "hist": [_trend_num(o["value"], field) for o in t["series"]][-TREND_HIST_MAX:]}


def build_trend_block(trends, dates, run_stamps=(), spots=None):
    """JSON-friendly payload["trend"]: {runs, runStamps, fields: {field: {spot:
    [cell or None per trip date]}}}. `trends` is trend.compute_trends' result."""
    spots = list(SPOTS.keys()) if spots is None else list(spots)
    fields = {}
    for f in TREND_FIELDS:
        fields[f] = {sp: [_trend_cell(trends.get((sp, str(d), f)), f) for d in dates] for sp in spots}
    return {"runs": len(run_stamps), "runStamps": list(run_stamps), "fields": fields}


def build_dashboard_payload(run_stamp, wind_records, wind_source_label, wind_opens_note,
                             sea_records, sea_opens_note, poseidon_records, poseidon_opens_note,
                             tiers, sailing_summary, upper=None, convection=None, card_summaries=None,
                             trend=None, routing=None, trip_over=False):
    dates = all_dates()
    def nd(note):  # "no data yet -- rerun closer" placeholders, reworded once the trip is over
        return TRIP_OVER_NOTE if trip_over else note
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
                                      nd("No data for these trip dates yet -- rerun closer to the trip"))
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
                                          nd("No data for these trip dates yet -- rerun closer to the trip"))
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
                                             nd("Marine model doesn't reach these trip dates yet -- rerun closer to the trip"))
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
                                                    nd("Marine model doesn't reach these trip dates yet -- rerun closer to the trip"))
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
                                                       nd("No data for these trip dates yet -- rerun closer to the trip"))
            else:
                params[param_key] = placeholder_block(label, unit, poseidon_opens_note)

        if poseidon_records:
            params["poseidon_wind_dir"] = build_direction_block(
                poseidon_records, dates, "dir", "Wind direction", "HCMR Poseidon (unofficial)",
                nd("No data for these trip dates yet -- rerun closer to the trip"))
            params["poseidon_wave_dir"] = build_direction_block(
                poseidon_records, dates, "wave_dir", "Wave direction", "HCMR Poseidon (unofficial)",
                nd("No data for these trip dates yet -- rerun closer to the trip"))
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

    payload = {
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
    if trend is not None and trend["run_stamps"]:
        payload["trend"] = build_trend_block(trend["trends"], dates, trend["run_stamps"])
    if routing is not None:
        payload["routing"] = routing
    return payload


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
    router_js = ROOT / "router" / "router.js"
    html = html.replace("/*__ROUTER_JS__*/", router_js.read_text(encoding="utf-8") if router_js.exists() else "")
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

