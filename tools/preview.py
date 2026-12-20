#!/usr/bin/env python3
"""Local preview of the dashboard on REAL short-term forecasts.

  python3 tools/preview.py                    # build, then serve + open Edge
  python3 tools/preview.py build [--start-in-days 2] [--days 8] [--ai off|on|auto] [--fresh]
  python3 tools/preview.py render             # re-render the last build with the current template/router/stops/boat
  python3 tools/preview.py serve [--port 8800] [--no-open]

The real trip is months away, so `build` runs the real pipeline in a COPY of the
working tree (preview/tree/) with trip_start/trip_end moved to the next days.
Your runs.csv, history/, charts/, cache/, site/ and area.json are never touched.
Preview state (runs.csv, history/, charts/, cache/) persists in preview/state/,
together with the chosen preview trip window (trip.json). Later builds reuse that
window until the trip is over, so building again on later days behaves like the
real run-up to a trip: history accumulates and the trend card fills in. Pass
--start-in-days/--days or --fresh to pick a new window.
"""
import argparse
import json
import datetime as dt
import functools
import http.server
import os
import pathlib
import re
import shutil
import socketserver
import subprocess
import sys
import threading
from collections import deque

REPO = pathlib.Path(__file__).resolve().parent.parent
PREVIEW = REPO / "preview"
TREE = PREVIEW / "tree"
STATE = PREVIEW / "state"
STATE_ITEMS = ("runs.csv", "history", "charts", "cache")
EXCLUDE_TOP = {".git", "site", "dashboard.html", "runs.csv", "anthropic_api_key.txt", "tests",
               ".github", ".playwright-mcp", "preview", ".claude", "history", "charts", "cache",
               ".pytest_cache", ".mypy_cache", ".ruff_cache", ".venv", "venv", "cron.log"}
CMD_EXE = "/mnt/c/WINDOWS/system32/cmd.exe"


# ---- pure helpers -----------------------------------------------------------
def trip_dates(today, start_in_days, days):
    """`days` trip days, both ends inclusive (like the real 16-23 Apr = 8 days)."""
    start = today + dt.timedelta(days=start_in_days)
    return start, start + dt.timedelta(days=days - 1)


def choose_trip(state, today, start_in_days=None, days=None, fresh=False):
    """Reuse the stored preview window while the trip is not over, unless a new
    one is asked for; otherwise pick today + start_in_days for `days` days and
    store it. Returns (start, end, reused)."""
    path = pathlib.Path(state) / "trip.json"
    if not fresh and start_in_days is None and days is None and path.exists():
        try:
            d = json.loads(path.read_text(encoding="utf-8"))
            start, end = dt.date.fromisoformat(d["start"]), dt.date.fromisoformat(d["end"])
            if end >= today:
                return start, end, True
        except (ValueError, KeyError):
            pass
    start, end = trip_dates(today, 2 if start_in_days is None else start_in_days,
                            8 if days is None else days)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"start": start.isoformat(), "end": end.isoformat()}) + "\n", encoding="utf-8")
    return start, end, False


def shift_trip(text, start, end):
    """Replace ONLY the trip_start / trip_end string values, and move every route stop's
    "depart" date by the same number of days (so the flotilla's day-by-day schedule moves
    with the trip as a block); every other byte stays."""
    m = re.search(r'"trip_start"\s*:\s*"(\d{4}-\d\d-\d\d)"', text)
    if m:
        delta = start - dt.date.fromisoformat(m.group(1))
        text = re.sub(r'("depart"\s*:\s*")(\d{4}-\d\d-\d\d)',
                      lambda d: d.group(1) + (dt.date.fromisoformat(d.group(2)) + delta).isoformat(), text)
    for key, val in (("trip_start", start), ("trip_end", end)):
        text, n = re.subn(rf'("{key}"\s*:\s*)"[^"]*"', lambda m: f'{m.group(1)}"{val.isoformat()}"', text, count=1)
        if n != 1:
            raise SystemExit(f"area.json: key {key!r} not found")
    return text


def make_ignore(repo):
    repo = pathlib.Path(repo).resolve()

    def _ignore(directory, names):
        ignored = {n for n in names if n == "__pycache__" or n.endswith(".pyc")}
        if pathlib.Path(directory).resolve() == repo:
            ignored |= {n for n in names if n in EXCLUDE_TOP}
        return ignored
    return _ignore


def is_wsl(environ=None, which=None, exists=os.path.exists):
    which = which or shutil.which
    environ = os.environ if environ is None else environ
    return bool(environ.get("WSL_DISTRO_NAME")) and bool(which("cmd.exe") or exists(CMD_EXE))


def edge_command(url, which=None):
    which = which or shutil.which
    return [which("cmd.exe") or CMD_EXE, "/c", "start", "msedge", url]


def open_browser(url, environ=None):
    if is_wsl(environ):
        subprocess.Popen(edge_command(url), cwd="/mnt/c", stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        import webbrowser
        webbrowser.open(url)


def setup_ai_key(repo, tree, ai, environ=None):
    """For --ai on: pass ANTHROPIC_API_KEY through if set, else symlink the repo's
    key file into the tree. The key is never read or copied. Returns env additions."""
    environ = os.environ if environ is None else environ
    link = pathlib.Path(tree) / "anthropic_api_key.txt"
    if link.is_symlink() or link.exists():
        link.unlink()
    if ai != "on":
        return {}
    if environ.get("ANTHROPIC_API_KEY"):
        return {"ANTHROPIC_API_KEY": environ["ANTHROPIC_API_KEY"]}
    key = pathlib.Path(repo) / "anthropic_api_key.txt"
    if not key.exists():
        raise SystemExit("--ai on needs ANTHROPIC_API_KEY or anthropic_api_key.txt in the repo")
    link.symlink_to(key.resolve())
    return {}


def _copy(src, dst):
    if src.is_dir():
        shutil.copytree(src, dst, dirs_exist_ok=True)
    else:
        shutil.copy2(src, dst)


# ---- build ------------------------------------------------------------------
def build(args, repo=REPO, today=None):
    repo = pathlib.Path(repo)
    preview, tree, state = repo / "preview", repo / "preview" / "tree", repo / "preview" / "state"
    today = today or dt.date.today()
    if args.fresh and state.exists():
        shutil.rmtree(state)
    state.mkdir(parents=True, exist_ok=True)
    start, end, reused = choose_trip(state, today, args.start_in_days, args.days)
    if tree.exists():
        shutil.rmtree(tree)
    shutil.copytree(repo, tree, ignore=make_ignore(repo))
    for name in STATE_ITEMS:
        if (state / name).exists():
            _copy(state / name, tree / name)
    text = (repo / "area.json").read_text(encoding="utf-8")
    (tree / "area.json").write_text(shift_trip(text, start, end), encoding="utf-8")

    n_days = (end - start).days + 1
    print(f"PREVIEW on shifted dates: trip {start} -> {end} ({n_days} days)"
          + (" -- same preview trip as the previous build, so history/trend carry on." if reused
             else " -- new preview trip window (history from other windows is not used)."))
    print("The real trip dates in area.json are untouched; this is not the real April trip.")
    print("Preview state lives in preview/state/; history only matches runs with the same trip window.")

    env = dict(os.environ, AI_MODE=args.ai, PYTHONIOENCODING="utf-8")
    env.update(setup_ai_key(repo, tree, args.ai))
    if args.ai == "on":
        print("Claude: on — this run spends API credits")
    t0 = dt.datetime.now()
    tail = deque(maxlen=25)
    proc = subprocess.Popen([sys.executable, "aegean_forecast.py"], cwd=tree, env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
    for line in proc.stdout:
        sys.stdout.write(line)
        tail.append(line)
    rc = proc.wait()
    if rc != 0:
        print(f"\nPipeline FAILED (exit {rc}). Last lines:\n" + "".join(tail), file=sys.stderr)
        raise SystemExit(rc or 1)
    link = tree / "anthropic_api_key.txt"
    if link.is_symlink():
        link.unlink()
    for name in STATE_ITEMS:
        if (tree / name).exists():
            if (state / name).is_dir():
                shutil.rmtree(state / name)
            _copy(tree / name, state / name)
    print(f"\nPreview built in {(dt.datetime.now() - t0).total_seconds():.0f}s -> {tree / 'site'}")
    return tree / "site"


# ---- render (no rebuild) ----------------------------------------------------
RENDER_ITEMS = ("dashboard_template.html", "router/router.js", "forecast", "coastline.json")
_DATA_RE = re.compile(r'(<script id="dashboard-data" type="application/json">\s*)(.*?)(\s*</script>)', re.S)
# Runs inside preview/tree (cwd), so forecast.config reads the tree's shifted area.json.
_RENDER_SNIPPET = """
import json, sys
from forecast import config, render, routing_data
payload = json.load(open(sys.argv[1], encoding="utf-8"))
old = payload.get("routing") or {}
payload["routing"] = routing_data.build_routing_payload(
    config.ROUTING, config.SPOTS, config.TRIP_START, old.get("grid"), old.get("gridNote"))
render.write_dashboard(payload)
print(json.dumps({"stops": len(payload["routing"]["stops"]), "boat": (payload["routing"].get("boat") or {}).get("name")}))
"""


def read_payload(index_html):
    m = _DATA_RE.search(pathlib.Path(index_html).read_text(encoding="utf-8"))
    if not m:
        raise SystemExit("preview/tree/site/index.html has no dashboard-data block")
    return json.loads(m.group(2))


def render(args=None, repo=REPO):
    repo = pathlib.Path(repo)
    tree = repo / "preview" / "tree"
    index = tree / "site" / "index.html"
    if not index.is_file() or not (tree / "area.json").is_file():
        raise SystemExit("No previous preview build -- run: python3 tools/preview.py build")
    payload = read_payload(index)
    old = payload.get("routing") or {}
    tree_area = (tree / "area.json").read_text(encoding="utf-8")
    ms, me = (re.search(rf'"{k}"\s*:\s*"(\d{{4}}-\d\d-\d\d)"', tree_area) for k in ("trip_start", "trip_end"))
    if not ms or not me:
        raise SystemExit("preview/tree/area.json has no trip_start/trip_end")
    start, end = dt.date.fromisoformat(ms.group(1)), dt.date.fromisoformat(me.group(1))
    for name in RENDER_ITEMS:
        src = repo / name
        if src.exists():
            (tree / name).parent.mkdir(parents=True, exist_ok=True)
            if src.is_dir():
                shutil.rmtree(tree / name, ignore_errors=True)
                shutil.copytree(src, tree / name, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            else:
                shutil.copy2(src, tree / name)
    (tree / "area.json").write_text(
        shift_trip((repo / "area.json").read_text(encoding="utf-8"), start, end), encoding="utf-8")
    tmp = tree / "_render_payload.json"
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    try:
        r = subprocess.run([sys.executable, "-c", _RENDER_SNIPPET, tmp.name], cwd=tree,
                           capture_output=True, text=True, errors="replace",
                           env=dict(os.environ, PYTHONIOENCODING="utf-8"))
    finally:
        tmp.unlink(missing_ok=True)
    if r.returncode != 0:
        print(r.stdout + r.stderr, file=sys.stderr)
        raise SystemExit(f"Render FAILED (exit {r.returncode})")
    info = json.loads(r.stdout.strip().splitlines()[-1])
    print(f"Rendered {index}")
    print(f"  stops: {len(old.get('stops') or [])} -> {info['stops']}; "
          f"boat: {(old.get('boat') or {}).get('name')} -> {info['boat']}")
    print("Forecast data and AI texts are from the last build (`build` refreshes them); "
          "reload the page to see the change.")
    return index


# ---- serve ------------------------------------------------------------------
class _Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


class _Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def serve(args, repo=REPO):
    site = pathlib.Path(repo) / "preview" / "tree" / "site"
    if not site.is_dir():
        raise SystemExit("No preview/tree/site/ yet — run: python3 tools/preview.py build")
    handler = functools.partial(_Quiet, directory=str(site))
    try:
        httpd = _Server(("127.0.0.1", args.port), handler)
    except OSError as e:
        raise SystemExit(f"Cannot bind 127.0.0.1:{args.port} ({e.strerror}). Try --port <other>.")
    url = f"http://localhost:{args.port}/"
    print(f"Serving {site}\n{url}   (Ctrl-C to stop)")
    if not args.no_open:
        threading.Timer(0.3, open_browser, (url,)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")
    finally:
        httpd.server_close()


# ---- cli --------------------------------------------------------------------
def parser():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd")

    def add_build(q):
        q.add_argument("--start-in-days", type=int, default=None,
                       help="new preview trip starting this many days from today (default 2)")
        q.add_argument("--days", type=int, default=None, help="trip length in days, inclusive (default 8)")
        q.add_argument("--ai", choices=["off", "on", "auto"], default="off")
        q.add_argument("--fresh", action="store_true", help="wipe preview/state first")

    def add_serve(q):
        q.add_argument("--port", type=int, default=8800)
        q.add_argument("--no-open", action="store_true")
    add_build(sub.add_parser("build", help="run the pipeline on shifted dates"))
    sub.add_parser("render", help="re-render the last build with the current template/router/stops/boat")
    add_serve(sub.add_parser("serve", help="serve preview/tree/site/"))
    add_build(p)
    add_serve(p)
    return p


def main(argv=None):
    args = parser().parse_args(argv)
    if args.cmd == "build":
        build(args)
    elif args.cmd == "render":
        render(args)
    elif args.cmd == "serve":
        serve(args)
    else:
        build(args)
        serve(args)


if __name__ == "__main__":
    main()
