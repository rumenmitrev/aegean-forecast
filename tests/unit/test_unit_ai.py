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
