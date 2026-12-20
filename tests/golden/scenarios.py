"""Scenario definitions (data only). See README.md.

Fields
  instant      frozen clock (ISO with offset)
  area         overrides applied to the real area.json text; "today+N" or "today-N" is
               resolved against the instant's calendar date; numeric values
               (e.g. grid_step_deg) replace the number after the key
  ai_mode_env  value for the AI_MODE env var (None = unset)
  claude_key   True -> ANTHROPIC_API_KEY=fake-test-key in the subprocess
  cassette     name of tests/golden/cassettes/<name>.json.gz (None = empty)
  record       True -> `record` captures this cassette from the live network
  seed         name of tests/golden/seeds/<name>/ holding runs.csv / charts/ /
               history/ to pre-populate (None = start empty)
  inject       failure injection (replay only): http500_spot (spot name from
               area.json; its coordinates -> HTTP 500) and
               connection_error_hosts
  make_seed    (bless only) store this scenario's final runs.csv/charts/ as
               seeds/<make_seed>/
"""
INSTANT = "2026-12-20T09:30:00+02:00"
# 0.5 deg keeps the recorded wind-grid responses small (production default 0.2).

SCENARIOS = {
    "full_first": dict(
        instant=INSTANT, area={"trip_start": "today+3", "trip_end": "today+10", "ai": "on", "grid_step_deg": 0.5},
        ai_mode_env=None, claude_key=True, cassette="full_first", record=True,
        seed=None, make_seed="full_first_state"),
    "full_second": dict(
        instant=INSTANT, area={"trip_start": "today+3", "trip_end": "today+10", "ai": "on", "grid_step_deg": 0.5},
        ai_mode_env=None, claude_key=True, cassette="full_first", record=False,
        seed="full_first_state"),
    # Three synthetic earlier runs (24/48/72 h before INSTANT; built by
    # seeds/make_history_seed.py) -> exercises the trend prompt section + payload.
    "full_with_history": dict(
        instant=INSTANT, area={"trip_start": "today+3", "trip_end": "today+10", "ai": "on", "grid_step_deg": 0.5},
        ai_mode_env=None, claude_key=True, cassette="full_first", record=False,
        seed="full_with_history"),
    "full_ai_off": dict(
        instant=INSTANT, area={"trip_start": "today+3", "trip_end": "today+10", "ai": "on", "grid_step_deg": 0.5},
        ai_mode_env="off", claude_key=False, cassette="full_first", record=False, seed=None),
    "ec46_only": dict(
        instant=INSTANT, area={"trip_start": "today+25", "trip_end": "today+32", "ai": "auto"},
        ai_mode_env=None, claude_key=True, cassette="ec46_only", record=True, seed=None),
    "far": dict(
        instant=INSTANT, area={},
        ai_mode_env=None, claude_key=True, cassette=None, record=False, seed=None),
    "degraded": dict(
        instant=INSTANT, area={"trip_start": "today+3", "trip_end": "today+10", "ai": "on", "grid_step_deg": 0.5},
        ai_mode_env=None, claude_key=True, cassette="full_first", record=False, seed=None,
        inject={"http500_spot": "Kos W (off Kefalos)",
                "connection_error_hosts": ["charts.ecmwf.int"]}),
    # Trip already under way (started 2 days ago): window partly in the past, AI must be on.
    "during_trip": dict(
        instant=INSTANT, area={"trip_start": "today-2", "trip_end": "today+5", "ai": "auto", "grid_step_deg": 0.5},
        ai_mode_env=None, claude_key=True, cassette="during_trip", record=True, seed=None),
    # Trip fully over: must finish cleanly, publish a page, no history saved.
    "after_trip": dict(
        instant=INSTANT, area={"trip_start": "today-12", "trip_end": "today-5", "ai": "auto", "grid_step_deg": 0.5},
        ai_mode_env=None, claude_key=True, cassette="after_trip", record=True, seed=None),
}
