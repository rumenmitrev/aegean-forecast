"""Claude layer: the on/off switch, API key lookup, prompt data tables and the
four AI features (card summaries, sailing briefing, disagreement notes, chart
summaries). Moved out of aegean_forecast.py unchanged.

`_ai_off_reason` is live module state: main() sets it via set_ai_off_reason()
and every reader in here (and in the facade) goes through this module, never a
copied name."""
import json
import os
import pathlib
import re
import sys

from forecast.config import (
    ROOT, _area, SPOTS, HEADING, LOCAL_KNOWLEDGE, TRIP_START, TRIP_END,
    CHARTS_DIR, SAILING_SUMMARY_MODEL, SAILING_SUMMARY_EFFORT, ANTHROPIC_WORKSPACE_ID,
    RUN_FIELDS, SPREAD_WIND_KT, SPREAD_DIR_DEG, Z500_RIDGE_M, Z500_TROUGH_M,
    T500_COLD_POOL_C, T500_NORMAL_C, TRIP_SEASON, MEDIUM_MODELS, MEDIUM_MODEL_LABELS,
    MEDIUM_MODELS_LABEL,
)
from forecast.util import deg_to_compass, kernel_span_km, all_dates
from forecast.trend import trend_table_text
from forecast.sources.marine import SEA_FILL_MODEL, SEA_FILL_LABEL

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

# LLM sailing summary: Claude API. Tried a local no-auth model
# (deepseek-r1:1.5b via Ollama) first -- confirmed live that it hallucinates
# ungrounded output (wrong units, fabricated place names, wrong dates) on
# this exact task, so that approach was abandoned in favor of a real model.
# Skips gracefully (the AI cards just stay hidden) if the key is missing.
ANTHROPIC_API_KEY_FILE = ROOT / "anthropic_api_key.txt"


def _claude_client(api_key):
    """One place that builds the Anthropic client (imports the SDK lazily, so a
    missing package surfaces as ImportError at the call site, as before)."""
    import anthropic
    return anthropic.Anthropic(
        api_key=api_key,
        default_headers={"anthropic-workspace-id": ANTHROPIC_WORKSPACE_ID},
    )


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


CARD_KEYS = ("wind_mean", "wind_max", "gust", "wave", "convection")
CARD_SUMMARY_SCHEMA = {
    "type": "object",
    "properties": {k: {"type": "string"} for k in CARD_KEYS},
    "required": list(CARD_KEYS),
    "additionalProperties": False,
}
DISAGREEMENT_NOTES_SCHEMA = {
    "type": "object",
    "properties": {
        "notes": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"spot": {"type": "string"}, "date": {"type": "string"},
                               "note": {"type": "string"}},
                "required": ["spot", "date", "note"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["notes"],
    "additionalProperties": False,
}


def _structured_output_config(schema):
    return {"effort": SAILING_SUMMARY_EFFORT, "format": {"type": "json_schema", "schema": schema}}


def _structured_reply(response, what):
    """-> (parsed JSON or None, raw text). A refusal raises (callers skip like any
    error); a max_tokens cut is logged and parses to None when the JSON is incomplete."""
    stop = getattr(response, "stop_reason", None)
    if stop == "refusal":
        raise ValueError("the model refused the request (stop_reason=refusal)")
    if stop == "max_tokens":
        print(f"  {what}: reply cut off at max_tokens (stop_reason=max_tokens)", file=sys.stderr)
    raw = next((b.text for b in response.content if b.type == "text"), "")
    try:
        return json.loads(raw), raw
    except json.JSONDecodeError:
        return None, raw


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

Respond ONLY with valid JSON: an object with one summary string per card key. Example:
{{"wind_mean": "...", "gust": "...", "wave": "...", "convection": "...", "wind_max": "..."}}"""

    try:
        client = _claude_client(api_key)
        response = client.messages.create(
            model=SAILING_SUMMARY_MODEL,
            output_config=_structured_output_config(CARD_SUMMARY_SCHEMA),
            # Same headroom as the other calls: at 2048 the JSON was cut off
            # mid-string (runs of 24-26 Sep), leaving every card blank.
            max_tokens=16000,
            messages=[{"role": "user", "content": prompt}],
        )
        data, raw = _structured_reply(response, "Card summaries")
        if isinstance(data, dict):
            merged = {k: v for k, v in data.items() if isinstance(v, str)}
            if merged:
                return merged
        # Fallback (e.g. cut off at max_tokens): the model has returned one object
        # per card on separate lines, or prose around the JSON (runs of 24-26 Sep
        # all failed a strict json.loads). Merge every JSON object in the text.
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


def trend_prompt_section(trend):
    """Prompt text for the multi-run trend table; "" unless >= 2 runs, so a
    first run's prompt is unchanged. trend = {"runs": n, "trends": {...}}."""
    if not trend or trend.get("runs", 0) < 2 or not trend.get("trends"):
        return ""
    table = trend_table_text(trend["trends"], list(SPOTS.keys()), all_dates())
    return f"""

MOST PROBABLE VALUES ACROSS THE LAST {trend['runs']} FORECAST RUNS (same trip and spots). Each \
value is a weighted blend of the runs, newer runs and the better source counting more; wind and \
gust in kt, wave in m. 'wind stability' says how the mean-wind forecast moved between runs (steady, drifting \
up/down, flip-flopping); 'wind conf' is the confidence in the blended wind value; 'runs' is how many runs \
it rests on.
{table}

In addition to the paragraph topics below, include a paragraph headed by the words "Most probable \
forecast" (plain text, no markdown) that gives, per trip day, the most probable wind, gust, \
direction and waves from this table, says how confident that forecast is and why (stability across \
runs, disagreement between models), and calls out days whose forecast is drifting or flip-flopping."""


def generate_sailing_summary(wind_records, wind_source_label, sea_records, previous_run_csv, upper=None, convection=None,
                             trend=None):
    """Ask Claude (SAILING_SUMMARY_MODEL) to turn this run's data into a
    sailing-focused narrative. Returns None (never raises) if the API key
    isn't set up or the call fails, so the rest of the pipeline is
    unaffected either way.

    previous_run_csv (raw runs.csv text from before this run overwrote it,
    or None on the very first run) lets the model call out what changed
    since last time instead of only describing a single snapshot.

    trend = {"runs": n, "trends": compute_trends(...) result} (optional): with
    n >= 2 runs, a trend table and a "Most probable forecast" instruction are
    appended to the prompt; with fewer, the prompt is unchanged."""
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

    trend_section = trend_prompt_section(trend)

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
{previous_section}{trend_section}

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
        client = _claude_client(api_key)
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
    except Exception as e:
        print(f"Sailing summary skipped: {e}", file=sys.stderr)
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
anything. Respond ONLY with valid JSON: an object with a "notes" array holding one \
{{"spot": ..., "date": ..., "note": ...}} object per row (spot and date copied exactly from the row).
Example entry: {{"spot": "{next(iter(SPOTS))}", "date": "{TRIP_START}", "note": "..."}}
{local_knowledge_section}
Data:
{table}{upper_section}{conv_section}"""

    try:
        client = _claude_client(api_key)
        response = client.messages.create(
            model=SAILING_SUMMARY_MODEL,
            output_config=_structured_output_config(DISAGREEMENT_NOTES_SCHEMA),
            max_tokens=16000,
            messages=[{"role": "user", "content": prompt}],
        )
        data, raw = _structured_reply(response, "Disagreement notes")
        if isinstance(data, dict) and isinstance(data.get("notes"), list):
            wanted = {(r["spot"], str(r["date"])) for r in flagged}
            result, dropped = {}, 0
            for n in data["notes"]:
                if (isinstance(n, dict) and isinstance(n.get("note"), str)
                        and (n.get("spot"), n.get("date")) in wanted):
                    result[f"{n['spot']}|||{n['date']}"] = n["note"]
                else:
                    dropped += 1
            if dropped:
                print(f"  Disagreement notes: dropped {dropped} entries not matching a flagged spot/date",
                      file=sys.stderr)
            return result
        # Fallback only when the JSON did not parse (e.g. cut off at max_tokens):
        # extract all complete entries we can find, in either shape.
        raw = raw.strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip()
        result = {}
        for m in re.finditer(r'"([^"]+\|\|\|[^"]+)"\s*:\s*"((?:[^"\\]|\\.)*)"', raw):
            result[m.group(1)] = m.group(2)
        for m in re.finditer(r'\{\s*"spot"\s*:\s*"((?:[^"\\]|\\.)*)"\s*,\s*"date"\s*:\s*"((?:[^"\\]|\\.)*)"'
                             r'\s*,\s*"note"\s*:\s*"((?:[^"\\]|\\.)*)"\s*\}', raw):
            result[f"{m.group(1)}|||{m.group(2)}"] = m.group(3)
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
        client = _claude_client(api_key)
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
            if LOCAL_KNOWLEDGE:
                # Lets the chart reading name area patterns it can see on the chart
                # (e.g. a low to the west driving a southerly), per area.json.
                prompt += ("\n\nLocal context for this route (mention a pattern from it only if this chart "
                           f"actually shows it):\n{LOCAL_KNOWLEDGE}")
            response = client.messages.create(
                model=SAILING_SUMMARY_MODEL,
                output_config={"effort": SAILING_SUMMARY_EFFORT},
                # Opus 5.5 always thinks, and thinking spends from max_tokens: at
                # 512 some charts came back with no text at all (all budget used
                # thinking). Only tokens actually used are billed.
                max_tokens=8000,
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
            else:
                print(f"  Chart summary {c['date']} {c['product']} empty (stop_reason={response.stop_reason})",
                      file=sys.stderr)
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
