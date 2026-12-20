# Aegean Forecast

A config-driven sailing-forecast pipeline for a Greek sailing route. Currently
set up (`area.json`) for a flotilla passage on a Jeanneau Sun Odyssey 455, Lavrion -> Ermoupoli
(Syros) -> Naxos -> Astypalaia -> Tilos -> Symi -> Rhodes, 16-23 April 2027: 13 forecast points
on the channels, straits and open crossings the legs pass through, and the seven harbours as
weather-routing stops.
Every run:

1. Pulls ECMWF EC46 extended-range, medium-range consensus (ECMWF IFS / NOAA
   GFS / DWD ICON), and Open-Meteo Marine sea-state data -- whichever tiers
   are close enough to the trip dates to have real skill. The medium-range
   consensus samples each model over a 3x3 grid kernel around every spot
   (not one point) -- see "How the numbers are calculated" below. EC46 fills
   in dates beyond the medium-range horizon so the back half of the trip
   isn't blank.
2. Fetches ECMWF official synoptic charts (two products per trip day: MSLP +
   850 hPa wind, and 500 hPa geopotential + 850 hPa temperature) from
   `charts.ecmwf.int` via the OpenCharts API (~9-10 days out). Saved to
   `charts/` and deployed alongside the dashboard in `site/charts/`. Chart
   URLs are cached in `.url` sidecar files; downloads are skipped when the
   URL hasn't changed. The newest ECMWF run is tried first; dates it doesn't reach fall
   back to the newest 00Z/12Z run (06Z/18Z runs only go to +144h, 00Z/12Z to +240h).
3. Fetches GFS 500 hPa upper-atmosphere data (geopotential height, temperature,
   wind) and convection indicators (max CAPE across all spots, min 850 hPa
   temperature, SST from the marine model) for synoptic context.
4. Prints console tables and writes a row per place/day/tier to `runs.csv`
   -- overwritten fresh each run, so it always reflects only the latest
   run's data (past runs' snapshots still exist in git history, just not
   accumulated in the file itself).
5. Asks Claude (`claude-opus-5-5`) for four types of AI analysis -- all
   skipped cleanly if `ANTHROPIC_API_KEY` isn't set, and gated by
   `area.json`'s `"ai"` switch (default `"auto"`: only once the medium-range
   forecast covers the trip, so far-out runs don't spend API credits; see
   "Claude on/off" below). Each gets `area.json`'s `local_knowledge` (funnels,
   lee gusts, season) as context:
   - **Sailing briefing** -- narrative comparing this run to the previous one,
     covering regime, per-spot roughness/calm, disagreement days, convection
     and squall risk, 500 hPa synoptic context, and routing/timing advice.
   - **Synoptic chart summaries** -- for each downloaded chart image, a 2-4
     sentence plain-English interpretation (multimodal: Claude reads the PNG).
     Summaries are cached by chart URL in `charts/summaries.json`.
   - **Disagreement notes** -- for each flagged place/day, a 1-3 sentence note
     explaining what the models are split on, informed by 500 hPa and
     convection data where available.
   - **Card summaries** -- a 2-3 sentence read of each main dashboard card
     (wind, wind max, gust, wave, convection).
6. Writes `dashboard.html` with:
   - Real-coastline map card: land filled in its own colour (land/sea told apart from
     OSM's coastline direction), labels placed automatically to avoid overlaps, an nm
     scale bar, and a click-to-measure distance tool (nm + bearing, snaps to spots)
   - Official-sources bar (before the AI summary) with links from `area.json`
   - AI sailing summary (clearly labelled as interpretation only)
   - Wind, wind direction, wind max, gust, rain, temperature cards (medium-range
     consensus or EC46 fill); ⚠ cells open a popup with per-model table + AI note
   - Wave height (Hs), wave direction, wave period cards; steep-sea cells amber
   - **Passage planner** -- pick any two spots, departure time and boat speed;
     browser fetches ECMWF IFS hourly wind live and shows per-hour wind, angle to
     heading, point of sail, and gust along the route
   - **Convection / squall risk** card -- daily CAPE (worst across spots),
     min T850, SST, SST-T850 delta; flags CAPE > 500 J/kg and delta > 13°C
   - **Synoptic charts** card -- date tabs and MSLP/500hPa toggle with AI
     synoptic interpretation per chart
   - Status strip showing which tiers are live
7. Writes the publishable site to `site/` (`index.html` + `charts/`), with the
   page title, description and link-preview (Open Graph) tags baked in.

**Dashboard: https://rumenmitrev.github.io/aegean-forecast/** (GitHub Pages)

Automated via a GitHub Actions workflow (`.github/workflows/forecast.yml`), **manual for now**:
**Actions -> Aegean forecast -> Run workflow**, or `gh workflow run forecast.yml -f ai=config`.
A daily schedule is prepared but switched off -- to turn it on, add the commented `schedule:`
block back at the top of the workflow (07:00 UTC = 09:00 Athens in winter, 10:00 from 28 Mar
2027). Ready for that: scheduled runs stop by themselves three days after `trip_end`, and since a
run with no new data commits nothing, the workflow commits a one-line `.github/keepalive`
timestamp whenever the last commit is more than 45 days old (GitHub switches off scheduled
workflows after 60 days without repository activity).

- **`run` job** -- first runs the tests (a failing test stops the run before anything is fetched or
  published), then the script, commits `runs.csv` and `history/` back to the repo (the next run
  compares against them), and uploads `site/` as the Pages artifact. `charts/` (chart PNGs, their URL cache and
  the cached Claude chart descriptions) is carried between runs with the Actions cache, so unchanged
  charts aren't re-downloaded or re-described (no repeat API spend).
- **`pages` job** -- publishes that artifact to GitHub Pages (repo Settings -> Pages -> Source:
  "GitHub Actions") and puts the link on the run's summary page.

The generated `dashboard.html` / `site/` are not kept in git -- Pages serves them straight from the
run. Runs are serialized (one at a time) so two runs can't race on the commit or the deployment,
and a run's commit is rebased onto anything pushed meanwhile before it is pushed.

### Claude on/off

`area.json`'s `"ai"` decides whether a run calls Claude at all (every call uses API credits):

| Value | Claude is called |
|---|---|
| `"auto"` (default) | only when the trip is <= 15 days out (medium-range consensus live) and during the trip |
| `"on"` | every run |
| `"off"` | never |

Override a single run with the workflow's **ai** dropdown (`config` = use `area.json`) or
`AI_MODE=on|off|auto python3 aegean_forecast.py` locally. Each run prints its decision
(`AI summaries: ...`); an unknown value stops the run instead of silently guessing. Check the
remaining credit balance at https://platform.claude.com/settings/billing -- there's no API for it.

## How the numbers are calculated

The medium-range consensus (`area.json`'s `medium_models`, three global models by default -- the
tier that's live from ~15 days out) doesn't read a single point per spot. Each model is sampled
over a **3x3 grid kernel** (`area.json`'s `kernel_step_deg`, default `0.15` -> ~30x25 km at these
latitudes) around every spot -- a boat sailing a spot moves through that whole patch of sea, not
one exact GPS pin. Open-Meteo batches all 9 points into one HTTP call per model set, so the wider
kernel costs nothing extra in requests.

- **Wind speed, temperature, rain, direction**: each model's **mean** across the 9 kernel points --
  smooths single-cell grid noise for values that vary smoothly in space.
- **Gust**: each model's **max** across the 9 kernel points instead of the mean -- gust is already
  a worst-case figure, so averaging it away would blunt a real local peak (e.g. a gap-wind gust one
  grid cell over) instead of surfacing it.
- Each model's kernel-combined values are then **combined the same way across models**: mean
  for wind/temp/rain/direction, max for gust. So the gust shown is deliberately the strongest
  plausible gust anywhere in that ~30x25 km patch, across every configured model -- a safety
  margin, not a literal single-point prediction.
- **Wind (max)**: the daily highest hourly mean wind. Shown alongside gust so you can compute
  the gust/wind-max ratio (1.3–1.5 is normal open-sea; well above that is worth noting). Gust
  is the single worst 3-second moment from the worst kernel cell across all models; wind-max is
  a more meaningful comparator than wind-mean (which averages 24 hours including calm nights).
- **Model disagreement**: a place/day is flagged when the models' wind speeds spread by more
  than `area.json`'s `spread_wind_kt` (default 6kt), or their directions by more than
  `spread_dir_deg` (default 45deg) while wind is at least `dir_flag_min_wind_kt` (default 5kt).
  Only models blowing above the wind threshold are compared for direction. Flagged wind cells
  show the actual min–max span instead of a blended mean; flagged direction cells show the
  per-model bearings (e.g. `NE / SW`); when the model directions cancel completely the cell
  shows **VAR**. The circular mean is computed with `min_r=0.5` for the model consensus (VAR
  when resultant < 50%, i.e. spread > 120°) and `min_r=0.15` elsewhere (per-model kernel
  average, Poseidon daily mean, 500 hPa flow, week's predominant direction). Clicking a ⚠ cell
  opens a popup with the per-model table, numeric spreads, and an AI note for that day.
- **EC46 gap-fill**: when medium-range and EC46 are both live, dates beyond the medium-range
  horizon are filled from EC46. Each record carries a `source` field (`"medium"` or `"ec46"`)
  passed to the AI prompt so it doesn't misread EC46's smoothed late-week values as a consensus
  calm forecast.
- **Poseidon directions**: HCMR's `wangle` field is the direction the wind/waves blow **toward**
  (TO convention), confirmed by cross-check against Open-Meteo GFS. Both wind and wave wangle
  are converted to FROM convention (`+180° mod 360`) before use.

Sea state (wave height, period, direction; Open-Meteo Marine) uses the same 3x3 kernel and the
same max-vs-mean split: **wave height is the kernel max** (a boat crossing this patch of sea can
meet its roughest cell, not just the exact point -- the same reasoning as gust), **period and
direction are the kernel mean**. Marine is a single model, so unlike wind there's no further
multi-model combine on top -- the kernel is the only combining step for sea state.
Open-Meteo's default (`best_match`) wave model in the Aegean is Meteo-France MFWAM, which stops
~9-10 days out; trip dates it leaves blank are filled from ECMWF WAM (`ecmwf_wam025`, 15 days),
tagged in `runs.csv`'s model column and marked `*` on the dashboard.

EC46 (the coarser, farther-out tier) is the one tier still read at a single point with no kernel
or per-model combining at all -- it's already ECMWF's own finished 51-member ensemble mean, so
there's nothing to kernel-combine. The dashboard's footer explains all of this in plain language
for a reader, and the Claude prompt in `generate_sailing_summary()` gets its own methodology
paragraph (branched by tier, plus a sea-state note) so the AI summary reasons about
`model_flag`/gust/wave correctly instead of assuming a plain point forecast.

## Forecast history & trend

Every run saves its forecast to `history/<run time>.json.gz`: the wind, gust, direction, rain,
temperature and wave values for every spot and trip day, plus the source and model-disagreement
flag. A file is about 4 kB and `history/` is committed by the workflow, so it builds up run by run.
Only runs for the same trip dates and spots are used; changing either starts a fresh series.
Nothing is saved when no data is available yet.

From those runs the script works out a **most probable** value for each spot, day and field
(wind, max wind, gust, direction, waves, rain): a weighted average of up to the last 8 runs no
older than 5 days. A run's weight halves every 24 hours of age, so newer forecasts count more, and
the medium-range model consensus counts fully while the extended-range (EC46) mean counts 0.3.
Direction is averaged as an angle, and shown as "VAR" when the runs point every which way.

How to read it:
- **Stability** -- *steady* (runs agree), *drifting up/down* (each run moved the same way),
  *flip-flopping* (runs keep swinging back and forth), or *single run* (nothing to compare yet).
- **Confidence** -- *high*: steady, runs close together, at least 3 runs and no model disagreement
  in the latest; *low*: flip-flopping, runs far apart, extended-range data only, or variable
  direction; *medium*: everything else.

Use: from the second run on, the AI sailing summary gets the table and adds a "Most probable
forecast" paragraph per trip day (how confident, why, which days are drifting or flip-flopping),
and the dashboard shows the **Most probable forecast** card right below the AI summary. The console
prints one `History:` and one `Trend:` line.

**Most probable forecast card.** Pick Wind, Wind max, Gust, Direction or Waves. Each cell shows the
blended value and a stability sign: `=` steady, `↗` drifting up (for direction: veering), `↘`
drifting down (backing), `⇅` flip-flopping, nothing for a single run. Confidence is shown by the
type: **bold** = high, plain = medium, grey italic with a dotted underline = low. Hover or tap a
cell for a small chart of how that value moved across the runs, plus spread, change since the
last run and how many runs it rests on; the (i) button explains the method. Until there is
history the card says it builds up from the second run onward.

Tune it in `area.json`'s optional `"trend"` block (every key has a default):

| Key | Default | Meaning |
|---|---|---|
| `max_runs` | 8 | Use at most this many of the latest runs |
| `max_age_days` | 5 | Ignore runs older than this |
| `half_life_hours` | 24 | A run's weight halves every this many hours |
| `source_weights` | `medium` 1.0, `ec46` 0.3 | How much each source counts |
| `thresholds` | wind 3 kn, gust 4 kn, wave 0.3 m, direction 30 deg, rain 2 mm | Run-to-run change that counts as "moved"; also the spread that separates high from medium and low confidence |

## Files

| File | What it is |
|---|---|
| `aegean_forecast.py` | Entry point (`python3 aegean_forecast.py`): `main()` runs the pipeline in order -- fetch each tier, log, AI, render. The work itself lives in the `forecast/` package; this file re-exports those names, so older imports keep working |
| `forecast/config.py` | Loads `area.json` and derives every setting the pipeline reads (trip window, spots, models, thresholds, file paths) |
| `forecast/util.py` | Shared helpers: compass/angle maths, number formatting, trip dates, the 3x3 kernel, the HTTP `fetch()` retry helper |
| `forecast/sources/` | One module per data source: `ec46`, `medium` (3-model consensus), `marine` (sea state + ECMWF WAM gap fill), `poseidon`, `charts` (ECMWF opencharts), `upper_air` (500 hPa + convection) |
| `forecast/records.py` | Turns raw API responses into per-spot daily records (kernel combining, model-disagreement flags) and `runs.csv` rows |
| `forecast/runlog.py` / `forecast/report.py` | Writes `runs.csv`; prints the console tables and trip summaries |
| `forecast/ai.py` | Everything Claude: the on/off/auto switch, API key lookup, and the four prompts (sailing briefing, card summaries, disagreement notes, chart summaries). Any Claude failure skips that summary instead of stopping the run |
| `forecast/history.py` | Saves each run's forecast as one small file in `history/` and reads the earlier runs back |
| `forecast/trend.py` | Blends the saved runs into a most-probable value per trip day, with a stability and confidence read-out |
| `forecast/render.py` | Builds the dashboard payload and writes `dashboard.html` / `site/` |
| `tools/vpp_pdf_to_polar.py` / `polars/` | Turns a builder's VPP polar PDF into polar tables (needs `pip install pymupdf`); `polars/jeanneau_so455_vpp.json` holds all five Sun Odyssey 455 configurations -- see "Boat polar" |
| `tools/preview.py` | Local preview of the dashboard on the next days' real forecast, opened in Edge -- see "Local preview" |
| `tools/config_editor.py` | Local map editor for `area.json`'s forecast spots and route stops -- see "Editing spots and route stops on a map" |
| `router/` | Weather router (JavaScript, runs in the browser and in Node) -- see "Weather routing" |
| `tests/` | Unit tests and the golden-master replay suite -- see "Tests" |
| `area.json` | Everything specific to this area/trip: dates, timezone, spots, header text, chart region, published URL -- see "Setting up a new area" below |
| `dashboard_template.html` | Static HTML/CSS/JS shell; `aegean_forecast.py` fills in the data (including header text and place labels, sourced from `area.json`) |
| `fetch_coastline.py` | One-off tool: fetches real OSM coastline for the map card (rerun when spots move outside the current map area; the map draws spots from their current coordinates, so adding, renaming or moving spots inside the map needs no rerun) |
| `runs.csv` | Latest run's data, one row per place/day/tier (committed; the next run diffs against it) |
| `history/` | One small gzipped file per run (~4 kB), committed -- see "Forecast history & trend" |
| `forecast/gridblend.py` | Blends the last runs' hourly wind grids into the most-probable grid (see "Weather routing") |
| `forecast/routing_data.py` | Downloads and caches the wind grid, writes `site/wind_grid.json`, builds the dashboard's routing block |
| `cache/` | `cache/grids/`: the last few hourly wind grids (gzipped JSON). Gitignored; kept between CI runs by the Actions cache, like `charts/` |
| `site/wind_grid.json` | The blended hourly wind grid the router reads; published next to `index.html` |
| `charts/` | Downloaded ECMWF synoptic chart PNGs (both products, per trip day) + URL/summary cache; copied to `site/charts/` at write time. Gitignored; kept between CI runs by the Actions cache |
| `dashboard.html` / `site/index.html` | Generated output, gitignored (`site/` is what GitHub Pages publishes) |
| `site/charts/` | Chart PNGs published alongside `index.html` |
| `coastline.json` | Generated by `fetch_coastline.py` (coastlines + land polygons); embedded into the dashboard |
| `anthropic_api_key.txt` | Claude API key for sailing summary + chart summaries + disagreement notes (gitignored, never commit) |

## Editing spots and route stops on a map

`area.json` holds two different kinds of points:

- **Forecast spots** (`"spots"`) -- where the weather is sampled. They drive the forecast cards,
  the map pins and the AI briefing. They are not waypoints.
- **Route stops** (`"routing"` -> `"stops"`) -- the harbours you sail between, in order; each
  consecutive pair is one leg. A stop can carry `"depart": "YYYY-MM-DD"` (the day the leg from it
  starts). If the last stop is the first one again, the route is circular. With no stops the
  router uses the first spot -> the last spot.

Instead of typing coordinates, pick them on a map:

```
python3 tools/config_editor.py            # opens http://localhost:8765/ in Edge (under WSL); Ctrl-C stops it
python3 tools/config_editor.py --port 9000 --config /path/to/other/area.json
```

- It opens in **Select** mode (clicks don't add anything). Choose **Add forecast spot** or **Add route stop** and click the map; drag
  markers to move them. The side panel edits names, `short`/`short_mobile` labels and depart
  dates, reorders and deletes; **Close loop** appends a copy of the first stop.
- Checks before saving: required fields, unique spot names/labels, valid non-decreasing dates; a
  forecast spot on land is an error, a stop on land only a warning (harbours sit on the coast),
  points outside the current coastline get a "coastline must be rebuilt" warning.
- **Save** rewrites only the `spots` array and `routing.stops` in `area.json`. Every comment and
  every other setting stays exactly as it was; the previous file is kept as `area.json.bak`.
  (Comments placed *inside* those two arrays are not kept.)
- After the spots change, **Rebuild coastline** runs `fetch_coastline.py` (needs `shapely` and
  the network; takes a while).

It runs only on your machine (bound to 127.0.0.1) and needs internet for the map tiles.

## Weather routing

Goal: draw the fastest sea-only course for the boat between the route stops (or two points you
click), on the most-probable forecast, as a **sail-only** route and a **motor-sailing** route
side by side. Advisory only -- not a navigation tool.

**Configure the boat** in `area.json` -> `"routing"` (every field is commented there):

| Key | Meaning |
|---|---|
| `boat.polar` | Boat speed (kn) by true wind angle (rows, `twa`) and true wind speed (columns, `tws`). Set to the trip's charter boat, a **Jeanneau Sun Odyssey 455** (deep keel, in-mast furling), from Jeanneau's own VPP -- see "Boat polar" below. Angles below the first row are the no-go zone |
| `boat.polar_efficiency` | Multiplier for real cruising trim (0.85 = 85 % of the polar) |
| `boat.manoeuvre_penalty_min` | Minutes lost per tack or gybe |
| `boat.motor_speed_kn`, `boat.motor_when_sail_below_kn` | Motor-sailing route: engine on at this speed whenever sailing would be slower than the threshold |
| `boat.wave_penalty` | Upwind slowdown: speed x (1 - `per_m_hs` x Hs) when the wind angle is under `upwind_twa_max` |
| `limits` | Wind / gust / wave height above which a leg is marked "wait or reconsider" |
| `land_clearance_nm`, `waypoint_radius_nm`, `time_step_min`, `heading_step_deg` | Router settings: distance to stay off any coast, when a stop counts as reached, isochrone step and heading resolution |
| `stops` | Optional list of harbours to sail between (see "Editing spots and route stops on a map"); without it the router uses the first spot -> the last spot |
| `grid_step_deg` | Spacing of the hourly wind grid in degrees (default 0.2, about 12 nm). Smaller = finer but more downloads and a bigger file |
| `grid_pad_hours` | The grid runs this many hours past the end of the trip so the last legs still have wind (default 12) |
| `grid_keep_runs` | How many runs' grids are kept and blended (default 3) |

**Boat polar.** The router sails a **Jeanneau Sun Odyssey 455** (the chartered boat), using
Jeanneau's own VPP: the "Polaires et vitesse VPP" PDF linked from the Sun Odyssey 455 page on
jeanneau.com. That PDF holds five configurations: deep keel (GTE, 2.30 m) or shoal keel (PTE,
1.65 m), each with an in-mast furling (ENR) or standard (STD) mast, plus a performance mast (PERF)
for the deep keel. They differ by only 1-2 %; `area.json` uses **deep keel + in-mast furling**,
the usual charter spec, and all five tables are in `polars/jeanneau_so455_vpp.json`. The curves
were read from the PDF's vector drawing (not by eye) with `tools/vpp_pdf_to_polar.py`, and
checked against the ORC certificates of its predecessor, the Sun Odyssey 440: the 455 comes out
5-15 % faster, as expected for a longer, newer hull and a builder's prediction. A VPP is the ideal
(clean hull, new sails, expert trim), so `polar_efficiency` (0.85) scales it down for a loaded
charter boat; tune it once you see real log speeds. Another boat: run the tool on its builder's
VPP PDF, or paste its table from a `.pol` file into `boat.polar`.

**How it routes** (`router/router.js`): the isochrone method -- from the start, every
`time_step_min` it tries every heading, moves the boat at its polar speed for the wind at that
place and hour, discards anything that touches land or the clearance band (harbour starts/ends
excepted), keeps the point furthest from the start in each direction (angular sector around the
start-to-stop bearing; keeping the point closest to the stop instead was tried and was slower on
some real routes), and repeats until the stop is reached;
then it traces the fastest path back. For each leg it also tries several departure hours on the
stop's `depart` day and keeps the fastest. For a circular route it also sails the loop the other
way round and reports which direction is faster with this forecast.

**Wind grid.** From 15 days before the trip, every run downloads an hourly wind grid over the
whole sailing area (the coastline's bounding box, every `grid_step_deg`) from the same models as
the medium-range forecast, plus wave height. At each point and hour the models are combined:
wind speed = mean of the models, direction = mean of the wind vectors (so north and south never
average to "calm"), gust = the highest model, and the models' disagreement is kept alongside. The
grid covers the trip and `grid_pad_hours` more, as far as the forecast reaches. Each run's grid is
kept in `cache/grids/` (the last `grid_keep_runs`, for this trip only) and those runs are blended
into one **most-probable grid**: a newer run counts more, with the same half-life as the forecast
trend (`trend.half_life_hours`), and a run only counts for the hours it covers. The result is
written to `site/wind_grid.json` and published with the dashboard (about 400 KB compressed for 8
days at 0.2 degrees; the page loads it only when needed). The run prints one line about it (points,
hours, models, runs blended, size). If the download fails the run carries on with the cached grids,
or without a grid; it never stops the forecast. Before the window opens the dashboard data says
when routing opens (about 15 days before the trip).

**Using it on the dashboard.** Under the map there is a **Weather routing** panel (the `i`
button explains it). It appears once the wind grid is published (from about 15 days before the
trip; before that it says when routing opens). Step by step:

1. Choose the route: **Planned stops** (the harbours from `area.json`, in order; a circular
   route is also sailed the other way round and the two are compared) or **Two points** (the map
   switches to *Route* mode: click the start, then the end; points snap to a spot or stop within
   about 1 nm; pick sea, not land). The **Measure | Route** switch under the map decides what a
   map click does; the distance tool is unchanged in *Measure* mode.
2. Pick the departure **date** (limited to the days the wind grid covers) and the **hour**, or
   **Best of 06/08/10/12** to try those hours and keep the fastest. For planned stops the date is
   the first leg's: a dated schedule moves with it as a block (each later leg keeps its day offset
   from the first, e.g. one leg a day), and undated legs leave when the previous one arrives.
3. Press **Plan route**. The first time, the page downloads the wind grid (a progress count is
   shown) and builds the land mask; this is kept for further plans. The calculation runs in a
   background worker, so the page stays responsive.
4. Read the map: solid line = **sail-only**, dashed line = **motor-sailing** (engine on whenever
   sailing would be slower than `motor_when_sail_below_kn`), small ticks = hours on the water,
   green **S** / red **E** = start / end. Hover (or tap) a line for time, position, heading,
   speed, true wind speed/direction, true wind angle and point of sail, sail or motor, gust
   and wave height. Planned stops and the start/end of a two-point route carry their names on the
   map (labels move out of the way of each other and of the spot labels). **Clear route** removes
   everything.
   Tick **Show isochrones** (off by default) to see how far the boat could get: thin blue lines,
   one per 3 hours of the passage, labelled "+6 h", "+12 h"... after departure. Where an isochrone
   is cut by land the line has a gap.
5. Read the table (one block per leg, sail-only and motor-sailing side by side, plus totals
   for several legs): departure, ETA, duration, distance, tacks/gybes, motor hours, maximum
   wind/gust and wave height. **Limits** shows *within limits* or lines such as
   *wait or reconsider: gusts up to 36 kt for 5 h from 20:00 (limit 33)* -- the route is still
   drawn, but the numbers say the conditions exceed the limits in `area.json`; consider another
   day or hour. **Hourly table** lists heading, wind, wind angle, point of sail, speed and
   sail/motor hour by hour.
6. For a circular route a sentence compares clockwise and anticlockwise for each mode, and two
   buttons switch the drawn direction.
7. **Download GPX** (appears after a successful plan; with both routes complete, pick *Sail-only*
   or *Motor-sailing* next to it) saves the shown route as `route-<departure date>-sail.gpx` (or
   `-motor`): one GPX route per leg, with a point for every hour plus the start and end (each with
   its time in UTC and a note: heading, wind speed, wind angle, point of sail, sail/motor), and the
   full track. GPX 1.1 is the standard exchange format, so chart plotters and navigation apps
   (Navionics, OpenCPN, Orca, iSailor and others) can import it with their own GPX import or by
   opening/sharing the `.gpx` file to the app; menu names differ between apps and versions. Hourly points are a guide, not safe waypoints: check them against
   your chart before use.

Times are local to the area's timezone. The page must be served over http(s) (GitHub Pages is
fine); opened as a plain file it cannot load the wind grid and says so.

Command-line check on a recorded real 72-hour forecast (first spot -> last spot):

```
node --test router/                  # 19 tests: synthetic winds, isochrones, GPX, real coastline, real forecast
node router/demo.js                  # writes router/out/demo_route.geojson (both routes)
python3 router/fetch_grid_fixture.py # record a fresh forecast grid for the next days
```

Known limitations: advisory only; no currents or tides; islets smaller than the coastline's resolution (~0.3 nm)
are unknown to it; the route can only be as good as the forecast.

## Local preview (open it in Edge)

The real trip is months beyond any forecast, so to see the whole dashboard working on real
numbers, preview it on the next days' forecast:

```
python3 tools/preview.py                     # build on the next days' real forecast, then open it in Edge
python3 tools/preview.py build --ai on       # same with Claude switched on (spends API credits)
python3 tools/preview.py render              # re-render the last build with your current edits (seconds, no forecast refetch)
python3 tools/preview.py serve               # reopen the last preview (http://localhost:8800/)
python3 tools/preview.py build --fresh       # start over: new preview trip, no history
```

- It runs the real pipeline in a throwaway copy of the project (`preview/`, not committed) with
  only `trip_start`/`trip_end` moved to the next days (default: starting in 2 days, 8 days long;
  change with `--start-in-days` / `--days`). Your `area.json`, `runs.csv`, `history/`, `charts/`,
  `cache/` and `site/` are never touched.
- The preview remembers its trip window and its own history, so building again on later days
  behaves like the real run-up to the trip: the trend card fills in and the AI summary compares
  runs. A new window starts once that preview trip is over, or with `--fresh`.
- It is served at `http://localhost:8800/` from WSL; when run under WSL it opens Microsoft Edge on
  Windows (`--no-open` to skip, `--port` to change the port).
- `render` is the fast loop after editing `dashboard_template.html`, `router/router.js`, the
  route stops or the boat in `area.json`: it rebuilds `preview/tree/site/index.html` from the data
  embedded in the last build, using your current files (stop dates are shifted onto the preview
  trip like `build` does), then you reload the page. Forecast numbers and AI texts stay those of
  the last `build`; it errors if there is no previous build.
- A build takes a few minutes (longer when ECMWF rate-limits). Claude is off unless `--ai on`; your
  key is used in place, never copied.

## Tests

```
pip install pytest freezegun
python3 -m pytest tests -q           # unit tests + golden replay, offline, a few seconds
node --test router/                  # router tests (Node 20)
```

- `tests/unit/` -- the pure logic: config parsing, angle maths, kernel combining, disagreement
  flags, the record extractors, dashboard blocks, fetch retries, `fetch_coastline` geometry, the
  config editor.
- `tests/golden/` -- runs the **whole pipeline** offline in seven scenarios (all tiers live, a
  second steady-state run, one seeded with three earlier history runs so the trend section is
  exercised, Claude off, EC46 only, trip far out, failing sources) from recorded
  HTTP responses, with a frozen clock and a fake Claude client, and compares every output byte
  for byte: console, `runs.csv`, dashboard, payload and every request that would go to Claude.
  No network, no API credits. A refactor must leave it green; a deliberate change of behaviour
  is re-baselined with `python3 tests/golden/harness.py bless` -- see `tests/golden/README.md`.
- **In CI** the workflow runs both test suites before every forecast; a failing test stops the run
  before anything is committed or published.

## Setting up a new area

Steps to point this whole pipeline at a different sailing area and/or
different trip dates.

Decide first: **new repo, or reuse this one?** Everything below assumes a
fresh copy of the project (new directory, new git repo) for a second area --
running two areas' automation against the same files means each one's
scheduled run overwrites the other's `runs.csv`/`dashboard.html`/deploy with
its own latest snapshot instead of the two coexisting. If you're just
changing dates for the *same* area, you can edit this repo in place and skip
the repo/automation step (7).

### 1. Copy the project

```
cp -r aegean-forecast new-area-forecast
cd new-area-forecast
rm -rf .git __pycache__ site charts
rm -f runs.csv dashboard.html coastline.json cron.log
rm -f anthropic_api_key.txt   # never copy secrets
```

You'll regenerate everything else (steps 4-8) fresh.

### 2. Edit `area.json`

Tip: forecast spots and route stops are easiest to place with the map editor
(`python3 tools/config_editor.py`, see "Editing spots and route stops on a map"); the rest of the
fields below are edited by hand.

This is the only file that needs new-area content -- no code edits, no
HTML edits. It supports plain `//` line comments despite the `.json`
extension (`aegean_forecast.py` strips them before parsing -- see
`strip_json_comments()`), so the shipped file documents every field inline;
a strict JSON linter will flag those comments as invalid even though the
pipeline reads the file fine. Fields:

```json
{
  "trip_start": "2026-10-03",
  "trip_end": "2026-10-10",
  "timezone": "Europe/Athens",
  "chart_projection": "opencharts_south_east_europe",
  "site_url": "https://<user>.github.io/<new-repo>/",
  "page_title": "Aegean Forecast",
  "eyebrow": "North Aegean · sailing forecast",
  "heading": "Thassos · Samothrace · Lemnos",
  "medium_models": [
    {"code": "ecmwf_ifs", "label": "ECMWF IFS"},
    {"code": "gfs_seamless", "label": "NOAA GFS"},
    {"code": "icon_seamless", "label": "DWD ICON"}
  ],
  "spread_wind_kt": 6,
  "spread_dir_deg": 45,
  "dir_flag_min_wind_kt": 5,
  "kernel_step_deg": 0.15,
  "map_pad_lon": 0.55,
  "map_pad_lat": 0.45,
  "local_knowledge": "...",
  "spots": [
    {"name": "Keramoti / Thassos", "lat": 40.85, "lon": 24.70,
     "short": "Keramoti", "short_mobile": "Ker"}
  ]
}
```

- **`trip_start` / `trip_end` / `timezone`** -- ISO dates and an IANA
  timezone name for the new area (e.g. `"America/Nassau"` for the Bahamas).
  `timezone` alone drives every date computation *and* is passed to
  Open-Meteo, so this one field is the only place to change it.
- **`chart_projection`** -- the ECMWF opencharts region code covering the
  new area. To find the valid list: temporarily call
  `opencharts_product(CHART_PRODUCT, "2099-01-01T00:00:00Z")` (an
  obviously-invalid date) from a `python3 -i` shell -- the error message
  lists every valid projection code. Pick the one that covers the new area.
- **`site_url`** (optional) -- the new repo's GitHub Pages URL
  (`https://<user>.github.io/<repo>/`). Only used for the page's link-preview
  tags and the end-of-run message; publishing doesn't depend on it.
- **`page_title` / `eyebrow` / `heading`** -- the dashboard's tab title,
  small caps label, and big `<h1>`. The route line under them (dates + place
  list) is generated automatically from `trip_start`/`trip_end` and each
  spot's `short` label -- nothing to write by hand for that part.
- **`medium_models`** -- which independent models feed the medium-range
  consensus tier. Each entry's `code` is the exact Open-Meteo model
  identifier (fed to the API call and written to `runs.csv`'s `model`
  column); `label` is the human-readable name shown in console output, the
  dashboard, and the Claude prompt. A different area might have
  better-skilled regional models worth using instead of these three global
  ones -- console output, the dashboard footer, and the Claude prompt all
  read this list, not a hardcoded name, so changing it needs no other edit.
- **`spread_wind_kt` / `spread_dir_deg` / `dir_flag_min_wind_kt`** (optional,
  defaults `6`/`45`/`5`) -- the model-disagreement flag thresholds (see "How
  the numbers are calculated" above). A calmer/steadier cruising ground
  might reasonably want tighter thresholds than this route's mix of open
  channel and sheltered coast.
- **`spots`** -- the new places, each with `lat`/`lon` plus explicit
  `short`/`short_mobile` labels (table headers, legend, map pins, and phone-
  width columns respectively). Labels are never auto-abbreviated --
  collision-prone and silently wrong for odd names (nothing would catch two
  spots both landing on the same 3 letters) -- so write both by hand.
  Up to 21 spots need no other change; see step 3 for more than that.
  Keep neighbouring spots at least ~25 km apart: each one is read as a
  ~30x25 km kernel, so closer pins mostly sample the same sea and just
  duplicate each other's numbers.
- **`kernel_step_deg`** (optional, default `0.15`) -- the medium-range/sea-
  state kernel size in degrees (see "How the numbers are calculated" above).
  Only worth changing if the new area's geography is much tighter or looser
  than this route's mix of open water and coast.
- **`map_pad_lon` / `map_pad_lat`** (optional, default `0.55`/`0.45`) --
  how far past the spots (in degrees) `fetch_coastline.py` extends the map
  view. A tightly clustered set of spots wants less padding than a
  spread-out route; see step 4's sanity-check note if a pin ends up too
  close to the map's edge or a landmass gets cut off.
- **`local_knowledge`** (optional, default empty) -- a paragraph of
  area-specific sailing effects (channel funneling, gap winds, which spots
  are sheltered) fed to the AI sailing summary, the per-card summaries and
  the disagreement-popup notes. Leave it out entirely for a new area until
  you've written a real one -- an empty/missing field just skips that
  paragraph, rather than feeding the model another area's effects for a
  place they don't exist in.
- **`ai`** (optional, default `"auto"`) -- Claude on/off switch, to save API
  credits. `"auto"` calls Claude only once the medium-range forecast covers
  the trip (<= 15 days out); `"on"` every run; `"off"` never. Override one
  run with the `AI_MODE` env var, or the "Run workflow" dropdown in GitHub
  Actions (`config` = use this setting).
- **`upper_air`** (optional) -- seasonal 500 hPa thresholds the AI prompts
  use to read the upper-air table (`z500_ridge_m`, `z500_trough_m`,
  `t500_cold_pool_c`, `t500_normal_c`). Defaults are early-October values;
  spring upper air is much colder and lower, so set these for the trip month.

### 3. Edit `dashboard_template.html` (usually nothing to do here)

Only touch this file if:
- **More than 21 spots** -- `PALETTE_LIGHT`/`PALETTE_DARK` in the `<script>`
  (search for `applyPlacePalette`) have 21 hand-tuned colors; add a matching
  pair of hex values to both arrays for each spot beyond that, or extra
  spots cycle color reuse instead of erroring.
- **Renaming the script file** away from `aegean_forecast.py`, or **changing
  the kernel/flag constants** (`area.json`'s `kernel_step_deg`, or
  `aegean_forecast.py`'s `SPREAD_WIND_KT`/`SPREAD_DIR_DEG`/
  `DIR_FLAG_MIN_WIND_KT`) -- the footer's explanatory numbers are
  hand-written to match those, not templated in.

Everything else (title, header text, route line, `SHORT`/`SHORT_MOBILE`
labels, place colors) is already sourced from `area.json` at render time.

### 4. Regenerate the coastline map

(If you placed the spots with `tools/config_editor.py`, its **Rebuild coastline** button does this
step for you.)

```
pip install shapely
python3 fetch_coastline.py
```

This queries OpenStreetMap's Overpass API for real coastline in a box
around `area.json`'s spots, simplifies it, and writes `coastline.json`. It
reads the spots from `aegean_forecast.py` (which itself loads `area.json`),
so there's nothing separate to configure -- just rerun it whenever the
spots change. `shapely` is only needed for this one-off tool, not for
`aegean_forecast.py` itself.

Sanity-check the result before trusting it: open `dashboard.html` (after
step 8) and look at the map card -- coastlines should actually resemble the
real area, pins should land on/near their real locations. If a pin sits in
open water or a big landmass is missing, adjust `area.json`'s
`map_pad_lon`/`map_pad_lat` (default 0.55/0.45 degrees if omitted) for the
new area's geography -- or pass `--pad-lon`/`--pad-lat` to override just
for one run without editing the config.

### 5. Get a Claude API key (for the AI sailing summary)

Only needed if you want that card -- the rest of the pipeline runs fine
without it (the summary card just stays hidden). Generate a key at
**console.anthropic.com** -> **API Keys** -> **Create Key** (this is the
separate developer console, not claude.ai). If the key is identity-linked
with access to multiple workspaces, API calls will 400 asking for a
workspace id -- either scope the key to one workspace in the console, or
set `ANTHROPIC_WORKSPACE_ID` in `aegean_forecast.py` to the workspace id
(from the console URL when that workspace is selected) and pass it via
`default_headers={"anthropic-workspace-id": ANTHROPIC_WORKSPACE_ID}` on the
client, same as the current code does.

Save it locally for testing:
```
echo -n "YOUR_KEY" > anthropic_api_key.txt
chmod 600 anthropic_api_key.txt
```

### 6. Test locally before automating anything

```
python3 aegean_forecast.py
```

Check the console output looks right for the new area/dates, open
`dashboard.html` in a browser, and confirm the map, AI summary, and all cards
render correctly. Nothing is published from a local run -- publishing is the
workflow's job (step 7).

### 7. Set up GitHub + automation + Pages (optional, mirrors the original area)

```
git init
git branch -m main
git add -A                    # review with `git status` -- confirm no
                               # secrets are staged (anthropic_api_key.txt,
                               # any credentials file) before committing
git commit -m "Initial commit: <new area> forecast pipeline"
gh repo create <new-repo-name> --public --source=. --remote=origin --push
gh secret set ANTHROPIC_API_KEY < anthropic_api_key.txt   # skip if not using the AI summary
# Turn on GitHub Pages with "GitHub Actions" as the source (the workflow's
# pages job publishes site/ there):
gh api -X POST repos/<user>/<new-repo-name>/pages -f build_type=workflow
```

GitHub Pages on a free account needs a **public** repo (private repos need a
paid plan). Nothing secret is in the repo -- keys live in Actions secrets.

Then edit `.github/workflows/forecast.yml`'s cron schedule for the new
area's timezone. GitHub Actions cron is always UTC with no DST awareness --
convert the desired local run time to UTC using the new area's *current*
offset, and leave a comment noting when it'll drift (next DST changeover)
same as the original file does.

Trigger it once manually before trusting the schedule:
```
gh workflow run forecast.yml
gh run watch $(gh run list --workflow=forecast.yml --limit 1 --json databaseId -q '.[0].databaseId') --exit-status
```

### 8. Retire (or keep) the old automation

If this is meant to replace the original area's automation rather than run
alongside it, remove the old crontab entry / disable the old repo's
workflow so the two don't both fire.

### Quick checklist

- [ ] `area.json`: dates, timezone, chart projection, `site_url`,
      page title/eyebrow/heading, `medium_models`, spots (with explicit
      `short`/`short_mobile` per spot), optional `spread_wind_kt`/
      `spread_dir_deg`/`dir_flag_min_wind_kt`/`kernel_step_deg`/
      `map_pad_lon`/`map_pad_lat`/`local_knowledge`/`upper_air`/`ai`
- [ ] `dashboard_template.html`: only if more than 21 spots (extend the
      palette arrays) -- everything else is already `area.json`-driven
- [ ] `pip install shapely && python3 fetch_coastline.py` -- verify the map
      visually
- [ ] (Optional) new Claude API key saved to `anthropic_api_key.txt` for the
      AI summary card, per-chart synoptic summaries, and disagreement notes
- [ ] Local test run looks right, dashboard renders
- [ ] (Optional) new GitHub repo, `ANTHROPIC_API_KEY` secret, Pages enabled
      (source: GitHub Actions), workflow triggered once, run green and the
      Pages URL loads
- [ ] Old automation (cron or Actions) disabled if this replaces it
