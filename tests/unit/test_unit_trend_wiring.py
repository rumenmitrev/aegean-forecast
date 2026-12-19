"""Config overlay for area.json's "trend" block, payload trend block, AI prompt section."""
from forecast import config, trend
from forecast.ai import trend_prompt_section
from forecast.render import build_trend_block

DAY = "2027-04-14"


def test_settings_overlay_partial_block_keeps_defaults():
    s = trend.settings_from_area({"max_runs": 3, "thresholds": {"gust": 9},
                                  "source_weights": {"ec46": 0.1}})
    d = trend.default_settings()
    assert s["max_runs"] == 3 and s["max_age_days"] == d["max_age_days"]
    assert s["thresholds"]["gust"] == 9 and s["thresholds"]["wave"] == d["thresholds"]["wave"]
    assert s["source_weights"] == {"medium": 1.0, "ec46": 0.1}


def test_settings_missing_block_is_defaults():
    assert trend.settings_from_area(None) == trend.default_settings()
    assert trend.settings_from_area({}) == trend.default_settings()


def test_area_json_trend_block_matches_defaults():
    assert config.HISTORY_DIR == config.ROOT / "history"
    assert trend.settings_from_area(config.TREND_AREA) == trend.default_settings()


def _tr(value=7.26, variable=False, **kw):
    t = {"value": value, "variable": variable, "n_runs": 3, "spread": 1.234, "delta_last": -0.449,
         "drift": 0.0, "stability": "steady", "confidence": "high",
         "series": [{"run_stamp": f"s{i}", "value": 5 + i + 0.04, "source": "medium", "lead_days": 4}
                    for i in range(10)]}
    t.update(kw)
    return t


def test_trend_block_shape_and_rounding():
    trends = {("A", DAY, "wind_mean"): _tr(), ("A", DAY, "dir"): _tr(value=359.6, delta_last=-12.4)}
    b = build_trend_block(trends, [DAY, "2027-04-15"], ["r1", "r2", "r3"], spots=["A", "B"])
    assert b["runs"] == 3 and b["runStamps"] == ["r1", "r2", "r3"]
    assert set(b["fields"]) == {"wind_mean", "wind_max", "gust", "dir", "wave", "rain"}
    cell = b["fields"]["wind_mean"]["A"][0]
    assert cell == {"value": 7.3, "stability": "steady", "confidence": "high", "spread": 1.2,
                    "deltaLast": -0.4, "nRuns": 3, "hist": [round(5 + i + 0.04, 1) for i in range(2, 10)]}
    assert len(cell["hist"]) == 8
    assert b["fields"]["wind_mean"]["A"][1] is None and b["fields"]["wind_mean"]["B"] == [None, None]
    d = b["fields"]["dir"]["A"][0]
    assert d["value"] == 0 and d["deltaLast"] == -12


def test_trend_block_variable_direction_and_json():
    import json
    b = build_trend_block({("A", DAY, "dir"): _tr(value=None, variable=True, delta_last=None)},
                          [DAY], ["r1"], spots=["A"])
    c = b["fields"]["dir"]["A"][0]
    assert c["value"] == "VAR" and c["deltaLast"] is None
    json.dumps(b)


def test_prompt_section_only_with_two_runs():
    trends = {("Kea Channel (Lavrion side)", DAY, "wind_mean"): _tr()}
    assert trend_prompt_section(None) == ""
    assert trend_prompt_section({"runs": 1, "trends": trends}) == ""
    assert trend_prompt_section({"runs": 3, "trends": {}}) == ""
