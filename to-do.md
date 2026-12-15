# To-do / future improvements

## Turn on the daily schedule around 1 March 2027

The workflow is manual-only (`workflow_dispatch`). EC46 starts covering the
16-23 Apr trip on ~1 Mar, the medium-range consensus on ~1 Apr (Claude's
"auto" mode switches on then too). Add a `schedule:` cron then -- not before:
GitHub disables scheduled workflows after 60 days with no repo activity, and
until EC46 opens a run produces no new runs.csv data, so no commits. (Or add a
keep-alive step if it ever needs to run through a long quiet stretch.) Cron is
UTC: 07:00 UTC = 10:00 Athens in winter, 08:00 UTC = 11:00 after the
28 Mar 2027 DST change -- pick one and note the drift.

## Code health: split aegean_forecast.py and add tests

`aegean_forecast.py` is one ~2,300-line file. Split along the seams it
already has, without behaviour changes:

- `config.py` -- area.json loading/validation (strip_json_comments,
  load_area_config, the derived constants)
- `sources/` -- one module per data source: EC46, medium-range consensus,
  marine, ECMWF opencharts, Poseidon, 500 hPa / convection; plus the shared
  `fetch()` retry helper
- `records.py` -- kernel combining, model-disagreement flags, circular means
- `ai.py` -- the four Claude prompts, the on/off/auto switch and key gate
- `render.py` -- dashboard payload + write_dashboard
- `aegean_forecast.py` -- just `main()` orchestration

Tests worth having first (pure functions, no network): circular_mean_deg /
VAR cases, disagreement flag thresholds, kernel max-vs-mean combining,
trip_dates / days-out gating, the AI mode switch, strip_json_comments, and
fetch_coastline's land/sea classification on a tiny synthetic coastline.
Then a smoke test that renders the dashboard from a saved payload and checks
the HTML has no "undefined"/"NaN". Run them in the workflow before the
forecast step.

## Map ideas (keep generic -- data/area.json-driven only)

- Wind arrows per spot with a day selector (from the existing series)
- Tap a pin for that day's wind / gust / wave

## Chart tier (tier 4) is single-model (ECMWF) by design, not a gap to close

`chart_for_date()` pulls a real rendered synoptic chart (MSLP + 850hPa wind)
from `charts.ecmwf.int` -- ECMWF's own public chart-rendering service, IFS
only. Asked whether GFS/ICON charts could be added the same way medium-range
combines all three models (tier 2): **checked live, they can't be, cheaply**:

- No equivalent documented, stable, region-selectable chart API exists for
  the other two models. `charts.ecmwf.int`'s opencharts API (structured
  JSON, per-date lookup, named region codes) is the unusual one here, not
  the norm.
- NOAA/WPC publishes surface analysis charts, but only via an archive
  *webpage* (https://www.wpc.ncep.noaa.gov/archives/web_pages/sfc/sfc_archive_zoom.php),
  not a documented API -- would mean reverse-engineering URLs from a
  human-facing page with no stability guarantee. Worse: WPC's surface
  analysis is North-America-focused and may not even cover the North
  Aegean at all.
- DWD has no rendered-chart endpoint in its public offerings at all --
  Bright Sky (brightsky.dev) and Open-Meteo's DWD API give numeric/JSON
  data (already what tiers 1-3 use), and DWD's own Open Data Server
  (opendata.dwd.de) serves raw GRIB model data, not pre-rendered images.

Real alternative, if this is ever revisited: not "add 2 more chart sources"
but either (a) scrape the undocumented NOAA archive page and accept the
region-coverage risk, or (b) build an actual chart-rendering pipeline from
raw gridded data (matplotlib/cartopy, contouring, projection handling) for
GFS/ICON -- a real standalone project, not a small addition. Also note:
even with all three, "averaging" rendered chart images the way tier 2
averages numbers isn't well-defined -- overlaying three models' pressure
contours doesn't produce a readable consensus front; a true multi-model
chart consensus would mean averaging raw gridded MSLP fields *before*
contouring, not blending finished images. Decided not worth the risk of
touching the working single-chart tier for this -- leaving as ECMWF-only.
