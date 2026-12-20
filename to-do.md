# To-do / future improvements

## Release (in progress, paused 2026-12-20) -- branch `refactor/architecture`

Everything below is committed on the branch, not yet merged or pushed:
module split (forecast/), tests (unit + golden replay + router), history/trend,
wind grid + weather routing, Sun Odyssey 455 polar, flotilla route, config
editor, local preview.

Before merging to `main` and pushing:
1. CI: the workflow's test step must also `pip install shapely` (the coastline
   unit tests import fetch_coastline).
2. Keep-alive + trip-window steps (done); schedule stays off until the user decides.
3. Small improvements: router pruning (closest-to-destination per sector),
   isochrone overlay, GPX export of a planned route, stop names on the map,
   `tools/preview.py render` (re-render the page from the last data in
   seconds), structured outputs for the JSON-returning Claude prompts.
4. Extra golden scenarios: trip in progress, trip over.
5. Full regression, merge, push, one manual workflow run, check the live page.

When data and Claude start (trip 16-23 Apr 2027, `"ai": "auto"`):
- 2027-03-01 (46 days out): EC46 extended range, 500 hPa/convection,
  history + trend start.
- 2027-04-01 (15 days out): 3-model consensus, sea state, wind grid and
  weather routing -- and Claude switches on automatically.
- ~2027-04-06/07: ECMWF synoptic charts; ~2027-04-10/11: HCMR Poseidon.

## Daily schedule (user decides later; workflow is manual-only for now)

The workflow is manual-only (`workflow_dispatch`). To automate, add a daily `schedule:` cron
(the commented block at the top of the workflow), e.g. 07:00 UTC (09:00 Athens in winter, UTC+2; 10:00 after the 28 Mar
2027 DST change, UTC+3 -- after the 00Z model runs are out), with a
keep-alive step: GitHub disables scheduled workflows after 60 days without
repository activity, and before EC46 opens (2027-03-01) a run produces no
data and so no commits. The step commits a tiny `.github/keepalive` timestamp
whenever the last commit is older than ~45 days. Runs before 2027-03-01 are
cheap (no fetches, Claude off) and just republish the "opens ~date" page.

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
