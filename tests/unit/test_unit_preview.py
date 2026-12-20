import datetime as dt
import json
import os
import pathlib
import re
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
import preview  # noqa: E402


def _strip(text):
    return re.sub(r"//[^\n]*", "", text)


def test_shift_trip_changes_only_the_two_values():
    text = (ROOT / "area.json").read_text(encoding="utf-8")
    new = preview.shift_trip(text, dt.date(2026, 12, 22), dt.date(2026, 12, 30))
    assert '"trip_start": "2026-12-22"' in new and '"trip_end": "2026-12-30"' in new
    back = preview.shift_trip(new, dt.date(2027, 4, 16), dt.date(2027, 4, 23))
    assert back == text  # every other byte (comments included) intact
    assert len(new) == len(text)


def test_shift_trip_keeps_comments_and_missing_key_errors():
    t = '{\n  // note "trip_start" here\n  "trip_start": "2027-04-16", // c\n  "trip_end" : "2027-04-23"\n}'
    n = preview.shift_trip(t, dt.date(2026, 1, 1), dt.date(2026, 1, 9))
    assert "// c" in n and '"trip_end" : "2026-01-09"' in n
    with pytest.raises(SystemExit):
        preview.shift_trip('{"trip_start": "x"}', dt.date(2026, 1, 1), dt.date(2026, 1, 2))


def test_trip_dates():
    s, e = preview.trip_dates(dt.date(2026, 12, 20), 2, 8)
    assert (s, e) == (dt.date(2026, 12, 22), dt.date(2026, 12, 29))  # 8 days inclusive


def test_choose_trip_reuses_window_until_trip_is_over(tmp_path):
    d = dt.date(2026, 12, 20)
    s, e, reused = preview.choose_trip(tmp_path, d)
    assert (s, e, reused) == (dt.date(2026, 12, 22), dt.date(2026, 12, 29), False)
    # later days reuse the same window (history keeps matching) ...
    assert preview.choose_trip(tmp_path, dt.date(2026, 12, 24)) == (s, e, True)
    assert preview.choose_trip(tmp_path, e) == (s, e, True)
    # ... until the trip is over, then a new window starts
    s2, e2, reused2 = preview.choose_trip(tmp_path, e + dt.timedelta(days=1))
    assert (s2, reused2) == (e + dt.timedelta(days=3), False)
    # explicit dates or --fresh always pick a new window
    assert preview.choose_trip(tmp_path, d, start_in_days=1)[2] is False
    assert preview.choose_trip(tmp_path, d, fresh=True)[2] is False


def test_copy_exclusions(tmp_path):
    import shutil
    repo = tmp_path / "r"
    for d in ("forecast", "site", "history", "charts", "cache", "tests", "preview", "__pycache__", ".git"):
        (repo / d).mkdir(parents=True)
        (repo / d / "f").write_text("x")
    for f in ("area.json", "runs.csv", "anthropic_api_key.txt", "dashboard.html", "aegean_forecast.py"):
        (repo / f).write_text("x")
    (repo / "forecast" / "a.pyc").write_text("x")
    out = tmp_path / "o"
    shutil.copytree(repo, out, ignore=preview.make_ignore(repo))
    assert sorted(p.name for p in out.iterdir()) == ["aegean_forecast.py", "area.json", "forecast"]
    assert not (out / "forecast" / "a.pyc").exists()


def test_wsl_detection_and_edge_command():
    which = lambda n: "/mnt/c/WINDOWS/system32/cmd.exe" if n == "cmd.exe" else None
    assert preview.is_wsl({"WSL_DISTRO_NAME": "Ubuntu"}, which=which)
    assert not preview.is_wsl({}, which=which)
    assert not preview.is_wsl({"WSL_DISTRO_NAME": "U"}, which=lambda n: None, exists=lambda p: False)
    assert preview.edge_command("http://localhost:8800/", which=which) == [
        "/mnt/c/WINDOWS/system32/cmd.exe", "/c", "start", "msedge", "http://localhost:8800/"]


def test_open_browser_uses_cmd_on_wsl(monkeypatch):
    calls = []
    monkeypatch.setattr(preview.subprocess, "Popen", lambda cmd, **kw: calls.append((cmd, kw)))
    monkeypatch.setattr(preview.shutil, "which", lambda n: "/x/cmd.exe")
    preview.open_browser("http://localhost:1/", {"WSL_DISTRO_NAME": "U"})
    assert calls[0][0] == ["/x/cmd.exe", "/c", "start", "msedge", "http://localhost:1/"]
    assert calls[0][1]["cwd"] == "/mnt/c"


def test_ai_on_symlinks_key_never_copies(tmp_path):
    repo, tree = tmp_path / "repo", tmp_path / "tree"
    repo.mkdir(); tree.mkdir()
    key = repo / "anthropic_api_key.txt"
    key.write_text("sk-fake")
    assert preview.setup_ai_key(repo, tree, "on", environ={}) == {}
    link = tree / "anthropic_api_key.txt"
    assert link.is_symlink() and link.resolve() == key.resolve()
    # off removes it again
    preview.setup_ai_key(repo, tree, "off", environ={})
    assert not link.exists() and not link.is_symlink()
    assert key.read_text() == "sk-fake"


def test_ai_on_env_key_passthrough_and_missing(tmp_path):
    tree = tmp_path / "t"; tree.mkdir()
    assert preview.setup_ai_key(tmp_path, tree, "on", environ={"ANTHROPIC_API_KEY": "k"}) == {"ANTHROPIC_API_KEY": "k"}
    assert not (tree / "anthropic_api_key.txt").exists()
    with pytest.raises(SystemExit):
        preview.setup_ai_key(tmp_path, tree, "on", environ={})


def test_parser_defaults():
    a = preview.parser().parse_args(["build"])
    assert (a.start_in_days, a.days, a.ai, a.fresh) == (None, None, "off", False)
    assert preview.parser().parse_args(["serve"]).port == 8800


def test_shift_trip_moves_stop_departures_as_a_block():
    text = ('{"trip_start": "2027-04-16", "trip_end": "2027-04-23",\n'
            ' "routing": {"stops": [{"name": "A", "depart": "2027-04-16"}, {"name": "B", "depart": "2027-04-18"}, {"name": "C"}]}}')
    out = preview.shift_trip(text, dt.date(2026, 12, 22), dt.date(2026, 12, 29))
    assert '"depart": "2026-12-22"' in out and '"depart": "2026-12-24"' in out
    assert '"trip_start": "2026-12-22"' in out and '"trip_end": "2026-12-29"' in out
    assert out.count('"depart"') == 2
