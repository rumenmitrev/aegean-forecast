import sys
import types

import pytest

import aegean_forecast as af
import forecast.ai as ai


def _fake_anthropic(monkeypatch, create):
    mod = types.ModuleType("anthropic")

    class APIStatusError(Exception):
        pass

    class APIConnectionError(Exception):
        pass

    class _Messages:
        def create(self, **kw):
            return create(**kw)

    class Anthropic:
        def __init__(self, **kw):
            self.messages = _Messages()

    mod.APIStatusError, mod.APIConnectionError, mod.Anthropic = APIStatusError, APIConnectionError, Anthropic
    monkeypatch.setitem(sys.modules, "anthropic", mod)


def _records():
    spot = next(iter(af.SPOTS))
    return [{"spot": spot, "date": af.TRIP_START.isoformat(), "source": "medium",
             "wind_mean": 10, "wind_max": 12, "gust": 15, "dir": 270, "rain": 0,
             "temp_lo": 15, "temp_hi": 22}]


def test_sailing_summary_unexpected_error_degrades(monkeypatch, capsys):
    monkeypatch.setattr(ai, "_ai_off_reason", None)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fake-key")

    def boom(**kw):
        raise ValueError("odd failure")
    _fake_anthropic(monkeypatch, boom)
    out = ai.generate_sailing_summary(_records(), "Medium-range consensus", [], None)
    assert out is None
    assert "Sailing summary skipped: odd failure" in capsys.readouterr().err


def test_sailing_summary_bad_reply_degrades(monkeypatch, capsys):
    monkeypatch.setattr(ai, "_ai_off_reason", None)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fake-key")
    _fake_anthropic(monkeypatch, lambda **kw: types.SimpleNamespace(content=None))
    assert ai.generate_sailing_summary(_records(), "Medium-range consensus", [], None) is None
    assert "Sailing summary skipped:" in capsys.readouterr().err


def test_switch_off_reason_disables_key(monkeypatch, tmp_path):
    monkeypatch.setattr(ai, "ANTHROPIC_API_KEY_FILE", tmp_path / "none.txt")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "env-key")
    monkeypatch.setattr(ai, "_ai_off_reason", None)
    assert ai.claude_api_key() == "env-key"
    # the mechanism main() uses: assign on the ai module
    af.ai._ai_off_reason = "off for this run"
    assert ai.claude_api_key() is None


# ---- structured outputs (card summaries, disagreement notes) -----------------
import json  # noqa: E402


def _reply(text, stop="end_turn"):
    return types.SimpleNamespace(content=[types.SimpleNamespace(type="text", text=text)], stop_reason=stop)


def _prime(monkeypatch, reply, seen=None):
    monkeypatch.setattr(ai, "_ai_off_reason", None)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fake-key")

    def create(**kw):
        if seen is not None:
            seen.append(kw)
        return reply
    _fake_anthropic(monkeypatch, create)


def _flagged():
    recs = _records()
    recs[0].update(flag="AMBER", per_model={}, wind_span=[8, 14], gust_span=[12, 20], dir_spread=30)
    return recs


def _spot_date():
    r = _flagged()[0]
    return r["spot"], r["date"]


CARDS = {k: f"{k} text" for k in ("wind_mean", "wind_max", "gust", "wave", "convection")}


def test_card_summaries_request_carries_schema_and_uses_json(monkeypatch):
    seen = []
    _prime(monkeypatch, _reply(json.dumps(CARDS)), seen)
    assert ai.generate_card_summaries(_records(), "Medium-range consensus", [], None, None) == CARDS
    fmt = seen[0]["output_config"]["format"]
    assert fmt["type"] == "json_schema"
    sch = fmt["schema"]
    assert sch["additionalProperties"] is False
    assert set(sch["properties"]) == set(sch["required"]) == set(CARDS)
    assert all(p == {"type": "string"} for p in sch["properties"].values())
    assert "effort" in seen[0]["output_config"]


def test_card_summaries_malformed_text_falls_back(monkeypatch):
    _prime(monkeypatch, _reply('Here: {"wind_mean": "a"}\n{"gust": "b"} trailing'))
    assert ai.generate_card_summaries(_records(), "x", [], None, None) == {"wind_mean": "a", "gust": "b"}


def test_card_summaries_max_tokens_logged_and_refusal_skipped(monkeypatch, capsys):
    _prime(monkeypatch, _reply('{"wind_mean": "a", "gust": "cut', stop="max_tokens"))
    assert ai.generate_card_summaries(_records(), "x", [], None, None) == {}
    err = capsys.readouterr().err
    assert "stop_reason=max_tokens" in err and "Card summaries skipped" in err
    _prime(monkeypatch, _reply("", stop="refusal"))
    assert ai.generate_card_summaries(_records(), "x", [], None, None) == {}
    assert "Card summaries skipped: the model refused" in capsys.readouterr().err


def test_disagreement_notes_request_carries_schema_and_converts_array(monkeypatch):
    spot, date = _spot_date()
    seen = []
    text = json.dumps({"notes": [{"spot": spot, "date": date, "note": "Models split."}]})
    _prime(monkeypatch, _reply(text), seen)
    assert ai.generate_disagreement_notes(_flagged()) == {f"{spot}|||{date}": "Models split."}
    sch = seen[0]["output_config"]["format"]["schema"]
    assert sch["additionalProperties"] is False and sch["required"] == ["notes"]
    item = sch["properties"]["notes"]["items"]
    assert item["additionalProperties"] is False and item["required"] == ["spot", "date", "note"]


def test_disagreement_notes_unknown_spot_or_date_dropped(monkeypatch, capsys):
    spot, date = _spot_date()
    text = json.dumps({"notes": [{"spot": spot, "date": date, "note": "ok"},
                                 {"spot": "Nowhere", "date": date, "note": "bad spot"},
                                 {"spot": spot, "date": "1999-01-01", "note": "bad date"}]})
    _prime(monkeypatch, _reply(text))
    assert ai.generate_disagreement_notes(_flagged()) == {f"{spot}|||{date}": "ok"}
    assert "dropped 2 entries" in capsys.readouterr().err


def test_disagreement_notes_malformed_falls_back_to_partial(monkeypatch, capsys):
    spot, date = _spot_date()
    cut = ('{"notes": [{"spot": "%s", "date": "%s", "note": "first"}, '
           '{"spot": "%s", "date": "2027-01-01", "note": "second' % (spot, date, spot))
    _prime(monkeypatch, _reply(cut, stop="max_tokens"))
    out = ai.generate_disagreement_notes(_flagged())
    assert out == {f"{spot}|||{date}": "first"}
    err = capsys.readouterr().err
    assert "stop_reason=max_tokens" in err and "partial parse recovered 1 entries" in err


def test_disagreement_notes_refusal_and_error_skip(monkeypatch, capsys):
    _prime(monkeypatch, _reply("", stop="refusal"))
    assert ai.generate_disagreement_notes(_flagged()) == {}
    assert "Disagreement notes skipped: the model refused" in capsys.readouterr().err
    _prime(monkeypatch, types.SimpleNamespace(content=None, stop_reason="end_turn"))
    assert ai.generate_disagreement_notes(_flagged()) == {}
    assert "Disagreement notes skipped" in capsys.readouterr().err
