# Forecast grid fixtures

`grid_<date>.json.gz` is a real short-term forecast grid used by the router tests (test 9/10) and `router/demo.js`.

- Recorded with `python3 router/fetch_grid_fixture.py` (Open-Meteo, 2026-12-20 ~01:40 local; file date = UTC date of the
  forecast start, 2026-12-19T23:00Z, 73 hourly steps = 72 h).
- Wind: `ecmwf_ifs025`, `wind_speed_10m`/`wind_direction_10m`/`wind_gusts_10m` in knots, `cell_selection=sea`.
  Waves: marine API `wave_height` (m, null over land / unresolved coastal cells).
- Grid: coastline bbox [23.75, 35.95, 28.67, 38.2] at 0.2 deg (13 x 26 points), values rounded to 0.1.
- Format: `{meta, lats[asc], lons[asc], times[ISO UTC], tws[t][i][j], twd[t][i][j] (deg FROM), gust, hs}`.
- It is a snapshot: re-run the script to refresh, then delete older fixtures (tests use the newest `grid_*.json.gz`).
  The tests depart at the first fixture hour + 6 h, so they stay valid whatever the recording date.
