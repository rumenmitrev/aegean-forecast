import datetime as dt
import json
import os
import pathlib
import re
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT))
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


# ---- render (rebuild index.html without re-running the pipeline) ------------
def _fake_repo(tmp_path, stops, boat="Test 1"):
    """A minimal repo + a preview/tree as `build` would leave it, with an old payload."""
    repo = tmp_path / "repo"
    shutil_copy = __import__("shutil").copytree
    shutil_copy(ROOT / "forecast", repo / "forecast", ignore=lambda d, n: [x for x in n if x == "__pycache__"])
    (repo / "router").mkdir()
    (repo / "router" / "router.js").write_text("/*router*/", encoding="utf-8")
    (repo / "dashboard_template.html").write_text(
        '<html><title>Sailing Forecast</title><script id="dashboard-data" type="application/json">\n'
        '__DASHBOARD_DATA_JSON__\n</script><script>/*__ROUTER_JS__*/</script>'
        '<script id="coastline-data" type="application/json">__COASTLINE_DATA_JSON__</script></html>',
        encoding="utf-8")
    area = (ROOT / "area.json").read_text(encoding="utf-8")
    area = _set_routing(area, stops, boat)
    (repo / "area.json").write_text(area, encoding="utf-8")
    tree = repo / "preview" / "tree"
    shutil_copy(repo / "forecast", tree / "forecast")
    (tree / "site").mkdir()
    (tree / "area.json").write_text(
        preview.shift_trip(area, dt.date(2026, 12, 22), dt.date(2026, 12, 29)), encoding="utf-8")
    old = {"routing": {"boat": {"name": "OLD"}, "stops": [{"name": "x"}], "grid": {"url": "wind_grid.json"},
                       "gridNote": None}, "keep": "me"}
    (tree / "site" / "index.html").write_text(
        '<script id="dashboard-data" type="application/json">\n' + json.dumps(old) + "\n</script>",
        encoding="utf-8")
    return repo, tree


def _set_routing(area_text, stops, boat):
    from forecast.config import strip_json_comments
    d = json.loads(strip_json_comments(area_text))
    d["routing"]["stops"] = stops
    d["routing"]["boat"]["name"] = boat
    return json.dumps(d)


STOPS = [{"name": "A", "lat": 37.0, "lon": 24.0, "depart": "2027-04-16"},
         {"name": "B", "lat": 37.2, "lon": 24.3, "depart": "2027-04-18"},
         {"name": "C", "lat": 37.4, "lon": 24.6}]


def test_render_applies_new_stops_boat_and_shifts_dates(tmp_path, capsys):
    repo, tree = _fake_repo(tmp_path, STOPS, boat="Sun Odyssey X")
    preview.render(repo=repo)
    payload = preview.read_payload(tree / "site" / "index.html")
    r = payload["routing"]
    assert payload["keep"] == "me"                          # rest of the payload untouched
    assert [s["name"] for s in r["stops"]] == ["A", "B", "C"]
    assert r["boat"]["name"] == "Sun Odyssey X"
    assert r["stops"][0]["depart"] == "2026-12-22" and r["stops"][1]["depart"] == "2026-12-24"
    assert r["grid"] == {"url": "wind_grid.json"}           # old grid info kept
    html = (tree / "site" / "index.html").read_text(encoding="utf-8")
    assert "/*router*/" in html
    out = capsys.readouterr().out
    assert "stops: 1 -> 3" in out and "boat: OLD -> Sun Odyssey X" in out and "last build" in out
    assert not (tree / "_render_payload.json").exists()
    # the real area.json is untouched
    assert json.loads((repo / "area.json").read_text())["routing"]["stops"][0]["depart"] == "2027-04-16"


def test_render_without_previous_build_is_a_clear_error(tmp_path):
    with pytest.raises(SystemExit) as e:
        preview.render(repo=tmp_path)
    assert "preview.py build" in str(e.value)


def test_read_payload_requires_data_block(tmp_path):
    f = tmp_path / "i.html"
    f.write_text("<html></html>", encoding="utf-8")
    with pytest.raises(SystemExit):
        preview.read_payload(f)
