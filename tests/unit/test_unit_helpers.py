"""Pure helpers: JSON comments, compass/angles, mean, kernel, trip_dates, config."""
import datetime as dt
import json
import math

import pytest

import aegean_forecast as af


# ------------------------------------------------------------ json comments
def test_strip_comments_line_and_inline():
    text = '// head\n{"a": 1, // trailing\n "b": 2}\n'
    assert json.loads(af.strip_json_comments(text)) == {"a": 1, "b": 2}


def test_strip_comments_preserves_slashes_in_strings():
    text = '{"url": "https://x.org/a//b", "n": 1} // done'
    assert json.loads(af.strip_json_comments(text)) == {"url": "https://x.org/a//b", "n": 1}


def test_strip_comments_escaped_quote_in_string():
    text = '{"s": "say \\"hi\\" // not a comment"} // real comment'
    assert json.loads(af.strip_json_comments(text)) == {"s": 'say "hi" // not a comment'}


def test_strip_comments_no_comments_identity():
    text = '{"a": [1, 2, 3]}'
    assert af.strip_json_comments(text) == text


def test_strip_comments_keeps_newline_after_comment():
    assert af.strip_json_comments("1 // c\n2") == "1 \n2"


def test_load_area_config_roundtrips_real_file():
    cfg = af.load_area_config()
    assert isinstance(cfg, dict)
    for key in ("trip_start", "trip_end", "timezone", "spots", "medium_models"):
        assert key in cfg
    assert dt.date.fromisoformat(cfg["trip_start"]) <= dt.date.fromisoformat(cfg["trip_end"])
    assert {s["name"] for s in cfg["spots"]} == set(af.SPOTS)
    assert [m["code"] for m in cfg["medium_models"]] == af.MEDIUM_MODELS


# ------------------------------------------------------------------ compass
@pytest.mark.parametrize("deg,exp", [
    (0, "N"), (11.24, "N"), (11.25, "NNE"), (90, "E"), (180, "S"),
    (270, "W"), (348.75, "N"), (348.74, "NNW"), (359.9, "N"), (360, "N"),
    (45, "NE"), (225, "SW"),
])
def test_deg_to_compass(deg, exp):
    assert af.deg_to_compass(deg) == exp


def test_deg_to_compass_none():
    assert af.deg_to_compass(None) == "-"


def test_angular_diff():
    assert af.angular_diff(350, 10) == 20
    assert af.angular_diff(10, 350) == 20
    assert af.angular_diff(0, 180) == 180
    assert af.angular_diff(90, 90) == 0
    assert af.angular_diff(None, 5) is None
    assert af.angular_diff(5, None) is None


def test_circular_mean_wraparound():
    m = af.circular_mean_deg([350, 10])
    assert m == pytest.approx(0, abs=1e-6) or m == pytest.approx(360, abs=1e-6)


def test_circular_mean_simple():
    assert af.circular_mean_deg([80, 100]) == pytest.approx(90)
    assert af.circular_mean_deg([200]) == pytest.approx(200)


def test_circular_mean_opposite_is_none():
    assert af.circular_mean_deg([0, 180]) is None
    assert af.circular_mean_deg([45, 225]) is None


def test_circular_mean_min_r_threshold():
    # 0 and 120 deg: r = |cos60| = 0.5 -> exactly the boundary region.
    # 0 and 140: r = cos70 ~ 0.342  -> ok at 0.15, None at 0.5
    vals = [0, 140]
    assert af.circular_mean_deg(vals) == pytest.approx(70)
    assert af.circular_mean_deg(vals, min_r=0.5) is None
    # 0 and 100: r = cos50 ~ 0.643 -> ok at both
    assert af.circular_mean_deg([0, 100], min_r=0.5) == pytest.approx(50)
    # 0 and 170: r = cos85 ~ 0.087 -> None even at the default 0.15
    assert af.circular_mean_deg([0, 170]) is None


def test_circular_mean_none_and_empty():
    assert af.circular_mean_deg([]) is None
    assert af.circular_mean_deg([None, None]) is None
    assert af.circular_mean_deg([None, 90, None]) == pytest.approx(90)


def test_mean():
    assert af.mean([1, 2, 3]) == 2
    assert af.mean([None, 4, None, 6]) == 5
    assert af.mean([None, None]) is None
    assert af.mean([]) is None
    assert af.mean([0, 0]) == 0


def test_fmt_helpers():
    assert af.fnum(None) == "-"
    assert af.fnum(1.26) == "1.3"
    assert af.fnum(2, 0) == "2"
    assert af.fmt_num(None, 4) == "   -"
    assert af.fmt_num(3.7, 5, 1) == "  3.7"


# ------------------------------------------------------------------- kernel
def test_kernel_points_shape_and_order():
    pts = af.kernel_points(37.0, 25.0)
    assert len(pts) == 9
    assert pts[4] == (37.0, 25.0)
    s = af.KERNEL_STEP_DEG
    assert pts[0] == (round(37.0 - s, 4), round(25.0 - s, 4))
    assert pts[1] == (round(37.0 - s, 4), 25.0)          # dlon is the inner loop
    assert pts[3] == (37.0, round(25.0 - s, 4))
    assert pts[8] == (round(37.0 + s, 4), round(25.0 + s, 4))
    assert len(set(pts)) == 9


def test_kernel_points_rounded_to_4dp():
    for lat, lon in af.kernel_points(37.123456, 25.654321):
        assert lat == round(lat, 4) and lon == round(lon, 4)


def test_kernel_span_km():
    ns, ew = af.kernel_span_km()
    assert ns == pytest.approx(af.KERNEL_STEP_DEG * 2 * 111.0)
    avg_lat = sum(l for l, _ in af.SPOTS.values()) / len(af.SPOTS)
    assert ew == pytest.approx(ns * math.cos(math.radians(avg_lat)))
    assert 0 < ew < ns


# -------------------------------------------------------------- trip_dates
def test_trip_dates_selects_window_only():
    s, e = af.TRIP_START, af.TRIP_END
    one = dt.timedelta(days=1)
    times = [(s - 2 * one).isoformat(), (s - one).isoformat(), s.isoformat(),
             (s + one).isoformat(), e.isoformat(), (e + one).isoformat()]
    got = list(af.trip_dates(times))
    assert got == [(2, s.isoformat()), (3, (s + one).isoformat()), (4, e.isoformat())]


def test_trip_dates_empty_and_outside():
    assert list(af.trip_dates([])) == []
    assert list(af.trip_dates(["1999-01-01"])) == []


def test_all_dates_covers_trip_inclusive():
    d = af.all_dates()
    assert d[0] == af.TRIP_START.isoformat() and d[-1] == af.TRIP_END.isoformat()
    assert len(d) == (af.TRIP_END - af.TRIP_START).days + 1


# --------------------------------------------------- AI mode / API key
def test_resolve_ai_mode_env_overrides(monkeypatch):
    monkeypatch.setenv("AI_MODE", " ON ")
    assert af.resolve_ai_mode() == ("on", "AI_MODE env")
    monkeypatch.setenv("AI_MODE", "off")
    assert af.resolve_ai_mode() == ("off", "AI_MODE env")


def test_resolve_ai_mode_config_when_env_empty_or_config(monkeypatch):
    monkeypatch.setitem(af._area, "ai", "off")
    for v in ("", "config", "  "):
        monkeypatch.setenv("AI_MODE", v)
        assert af.resolve_ai_mode() == ("off", 'area.json "ai"')
    monkeypatch.delenv("AI_MODE")
    assert af.resolve_ai_mode() == ("off", 'area.json "ai"')


def test_resolve_ai_mode_bools_and_default(monkeypatch):
    monkeypatch.delenv("AI_MODE", raising=False)
    monkeypatch.setitem(af._area, "ai", True)
    assert af.resolve_ai_mode()[0] == "on"
    monkeypatch.setitem(af._area, "ai", False)
    assert af.resolve_ai_mode()[0] == "off"
    monkeypatch.delitem(af._area, "ai")
    assert af.resolve_ai_mode()[0] == "auto"


def test_resolve_ai_mode_invalid_exits(monkeypatch):
    monkeypatch.setenv("AI_MODE", "maybe")
    with pytest.raises(SystemExit) as ei:
        af.resolve_ai_mode()
    assert "Invalid AI mode" in str(ei.value) and "'maybe'" in str(ei.value)
    monkeypatch.delenv("AI_MODE")
    monkeypatch.setitem(af._area, "ai", "sometimes")
    with pytest.raises(SystemExit):
        af.resolve_ai_mode()


def test_claude_api_key_env_and_file(monkeypatch, tmp_path):
    keyfile = tmp_path / "key.txt"
    monkeypatch.setattr(af.ai, "ANTHROPIC_API_KEY_FILE", keyfile)
    monkeypatch.setattr(af.ai, "_ai_off_reason", None)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert af.claude_api_key() is None                      # no env, no file
    keyfile.write_text("  file-key\n")
    assert af.claude_api_key() == "file-key"
    monkeypatch.setenv("ANTHROPIC_API_KEY", "env-key")
    assert af.claude_api_key() == "env-key"                 # env wins over file
    keyfile.write_text("")
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    assert af.claude_api_key() is None                      # empty file -> None


def test_claude_api_key_gated_off(monkeypatch, tmp_path):
    monkeypatch.setattr(af.ai, "ANTHROPIC_API_KEY_FILE", tmp_path / "none.txt")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "env-key")
    monkeypatch.setattr(af.ai, "_ai_off_reason", "AI off for this run")
    assert af.claude_api_key() is None


def test_trip_phase_before_during_after():
    import datetime as dt
    s, e = af.TRIP_START, af.TRIP_END
    assert af.trip_phase(s - dt.timedelta(days=1)) == "before"
    assert af.trip_phase(s) == "during" and af.trip_phase(e) == "during"
    assert af.trip_phase(e + dt.timedelta(days=1)) == "after"


def test_grid_note_trip_over_and_future():
    import datetime as dt
    from forecast import routing_data
    assert routing_data.grid_note(-10, 15, dt.date(2027, 4, 16), trip_over=True) == "Routing closed -- the trip is over"
    assert "opens ~2027-04-01" in routing_data.grid_note(30, 15, dt.date(2027, 4, 16))
