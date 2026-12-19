"""Replay every golden scenario offline and compare with tests/golden/expected/."""
import pathlib
import sys

import pytest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import harness  # noqa: E402
from scenarios import SCENARIOS  # noqa: E402


@pytest.mark.parametrize("scenario", list(SCENARIOS))
def test_scenario_matches_golden(scenario, tmp_path):
    expected = harness.EXPECTED / scenario
    assert expected.is_dir(), f"no blessed output for {scenario}; run `harness.py bless`"
    harness.replay_one(scenario, tmp_path)
    problems = harness.compare(tmp_path / scenario, expected)
    assert not problems, f"{scenario}: {len(problems)} problem(s)\n\n" + "\n\n".join(problems)
