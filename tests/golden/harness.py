#!/usr/bin/env python3
"""Golden-output harness for the Aegean forecast pipeline.

  python3 tests/golden/harness.py record [--missing-only] [scenario...]
  python3 tests/golden/harness.py replay [scenario...] [--out DIR]
  python3 tests/golden/harness.py bless

See README.md.  Claude is ALWAYS faked; the real API key is never read.
"""
import argparse
import datetime as dt
import difflib
import hashlib
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
REPO = pathlib.Path(os.environ.get("GOLDEN_REPO", HERE.parent.parent)).resolve()  # GOLDEN_REPO: test a scratch copy
CASSETTES = HERE / "cassettes"
EXPECTED = HERE / "expected"
SEEDS = HERE / "seeds"
sys.path.insert(0, str(HERE))
from scenarios import SCENARIOS  # noqa: E402

# top-level names not copied into the temp tree (plus __pycache__ anywhere)
EXCLUDE_TOP = {".git", "charts", "site", "dashboard.html", "runs.csv", "anthropic_api_key.txt",
               "tests", ".playwright-mcp", ".github", "history", "cache", ".pytest_cache", ".mypy_cache",
               ".ruff_cache", ".venv", "venv", "cron.log"}
TREE_PLACEHOLDER = "<TREE>"


def _ignore(directory, names):
    ignored = {n for n in names if n == "__pycache__" or n.endswith(".pyc")}
    if pathlib.Path(directory).resolve() == REPO:
        ignored |= {n for n in names if n in EXCLUDE_TOP}
    return ignored


# The scenarios run on a FROZEN copy of area.json (spots, boat, texts), not the live one:
# editing the real route/spots/boat must not invalidate the recorded HTTP cassettes or the
# expected outputs. Refresh it deliberately (copy area.json here, re-record missing requests,
# review, bless) when the scenarios should follow a config change.
GOLDEN_AREA = pathlib.Path(__file__).resolve().parent / "fixtures" / "area.json"


def scenario_area_text(sc):
    text = GOLDEN_AREA.read_text(encoding="utf-8")
    today = dt.datetime.fromisoformat(sc["instant"]).date()

    def resolve(v):
        if isinstance(v, str) and v.startswith(("today+", "today-")):
            return (today + dt.timedelta(days=int(v[5:]))).isoformat()
        return v

    for key, val in sc["area"].items():
        if isinstance(val, (int, float)):  # numeric setting, e.g. routing.grid_step_deg
            new, n = re.subn(rf'("{key}"\s*:\s*)[0-9.]+', lambda m: f'{m.group(1)}{val}', text, count=1)
        else:
            new, n = re.subn(rf'("{key}"\s*:\s*)"[^"]*"', lambda m: f'{m.group(1)}"{resolve(val)}"', text, count=1)
        assert n == 1, f"area.json key {key!r} not found"
        text = new
    return text


def spot_coords(name):
    text = GOLDEN_AREA.read_text(encoding="utf-8")
    # strip // comments the same way the pipeline does (string-aware)
    out, in_s, esc, i = [], False, False, 0
    while i < len(text):
        c = text[i]
        if in_s:
            out.append(c)
            esc = (not esc) and c == "\\"
            if c == '"' and not esc:
                in_s = False
        elif c == '"':
            in_s = True
            out.append(c)
        elif c == "/" and text[i + 1:i + 2] == "/":
            while i < len(text) and text[i] != "\n":
                i += 1
            continue
        else:
            out.append(c)
        i += 1
    for s in json.loads("".join(out))["spots"]:
        if s["name"] == name:
            return [s["lat"], s["lon"]]
    raise KeyError(name)


def run_scenario(name, mode, work, cassette_override=None):
    """Run one scenario in a fresh temp tree under `work`. Returns the tree path
    and a dict of raw artefacts (stdout/stderr/exit code, out dir)."""
    sc = SCENARIOS[name]
    tree = (work / "tree").resolve()
    out_dir = work / "raw"
    out_dir.mkdir(parents=True)
    shutil.copytree(REPO, tree, ignore=_ignore)
    (tree / "area.json").write_text(scenario_area_text(sc), encoding="utf-8")
    if sc.get("seed"):
        seed = SEEDS / sc["seed"]
        if (seed / "runs.csv").exists():
            shutil.copy2(seed / "runs.csv", tree / "runs.csv")
        for d in ("charts", "history"):
            if (seed / d).is_dir():
                shutil.copytree(seed / d, tree / d)

    cassette = cassette_override or (CASSETTES / f"{sc['cassette']}.json.gz" if sc.get("cassette") else None)
    inject = {}
    if sc.get("inject"):
        inject = {"http500_coords": [spot_coords(sc["inject"]["http500_spot"])],
                  "connection_error_hosts": sc["inject"].get("connection_error_hosts", [])}
    cfg = {"tree": str(tree), "out_dir": str(out_dir), "instant": sc["instant"],
           "http": {"mode": mode, "cassette_path": str(cassette) if cassette else None, "inject": inject}}
    cfg_path = work / "config.json"
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")

    env = {k: v for k, v in os.environ.items()
           if k not in ("ANTHROPIC_API_KEY", "AI_MODE", "PYTHONPATH", "PYTHONHASHSEED", "TZ")}
    env.update(PYTHONHASHSEED="0", TZ="UTC", PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8",
               LC_ALL="C.UTF-8", LANG="C.UTF-8")
    if sc.get("ai_mode_env") is not None:
        env["AI_MODE"] = sc["ai_mode_env"]
    if sc.get("claude_key"):
        env["ANTHROPIC_API_KEY"] = "fake-test-key"
    p = subprocess.run([sys.executable, str(HERE / "bootstrap.py"), str(cfg_path)], cwd=tree, env=env,
                       capture_output=True, timeout=1800)
    return tree, {"stdout": p.stdout, "stderr": p.stderr, "code": p.returncode, "raw": out_dir}


def _norm(b, tree):
    for t in {str(tree), str(pathlib.Path(tree).resolve())}:
        b = b.replace(t.encode(), TREE_PLACEHOLDER.encode())
    return b


def _manifest(tree, sub):
    root = tree / sub
    if not root.is_dir():
        return []
    rows = []
    for p in sorted(root.rglob("*")):
        if p.is_file():
            rows.append(f"{sub}/{p.relative_to(root).as_posix()}  {hashlib.sha256(p.read_bytes()).hexdigest()}  {p.stat().st_size}")
    return rows


def capture(tree, art, dest):
    """Write the canonical captured-output files for one run into `dest`."""
    dest.mkdir(parents=True, exist_ok=True)

    def put(rel, data):
        path = dest / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(_norm(data, tree))

    put("stdout.txt", art["stdout"])
    put("stderr.txt", art["stderr"])
    put("exit_code.txt", f"{art['code']}\n".encode())
    for fname in ("claude_calls.jsonl", "misses.log"):
        f = art["raw"] / fname
        put(fname, f.read_bytes() if f.exists() else b"")
    if (tree / "runs.csv").exists():
        put("runs.csv", (tree / "runs.csv").read_bytes())
    dash = tree / "dashboard.html"
    if dash.exists():
        raw = dash.read_bytes()
        text = raw.decode("utf-8")
        m = re.search(r'<script id="dashboard-data" type="application/json">\n(.*?)\n</script>', text, re.S)
        if m:
            payload = json.loads(m.group(1))
            put("payload.json", (json.dumps(payload, indent=2, ensure_ascii=False) + "\n").encode())
        # The two embedded JSON blobs are replaced by their sha256 so the stored
        # baseline stays small: the payload is compared readably via
        # payload.json above, the coastline is static. Full byte identity is
        # still checked through site/index.html's sha256 in manifest.txt.
        def _hash_blob(match):
            digest = hashlib.sha256(match.group(2).encode("utf-8")).hexdigest()
            return f"{match.group(1)}sha256:{digest}{match.group(3)}"
        text = re.sub(r'(<script id="(?:dashboard|coastline)-data" type="application/json">\n)(.*?)(\n</script>)',
                      _hash_blob, text, flags=re.S)
        put("dashboard.html", text.encode("utf-8"))
    rows = []
    for sub in ("site", "charts", "history", "cache"):
        rows += _manifest(tree, sub)
    put("manifest.txt", ("\n".join(rows) + "\n" if rows else "").encode())
    if (tree / "charts" / "summaries.json").exists():
        put("summaries.json", (tree / "charts" / "summaries.json").read_bytes())
    for u in sorted((tree / "charts").glob("*.url")) if (tree / "charts").is_dir() else []:
        put(f"charts_url/{u.name}", u.read_bytes())


def snapshot_seed(tree, seed_name):
    dest = SEEDS / seed_name
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    if (tree / "runs.csv").exists():
        shutil.copy2(tree / "runs.csv", dest / "runs.csv")
    for d in ("charts", "history"):
        if (tree / d).is_dir():
            shutil.copytree(tree / d, dest / d)


def replay_one(name, out_root, make_seed=False, keep_tree=None):
    with tempfile.TemporaryDirectory(prefix=f"golden-{name}-") as w:
        tree, art = run_scenario(name, "replay", pathlib.Path(w))
        capture(tree, art, pathlib.Path(out_root) / name)
        if keep_tree:  # debugging aid: keep the built tree (site/, dashboard.html ...) -- no effect on captures
            shutil.copytree(tree, pathlib.Path(keep_tree) / name, dirs_exist_ok=True)
        if make_seed and SCENARIOS[name].get("make_seed"):
            snapshot_seed(tree, SCENARIOS[name]["make_seed"])
        return art["code"]


def list_files(root):
    return sorted(p.relative_to(root).as_posix() for p in pathlib.Path(root).rglob("*") if p.is_file())


def compare(actual, expected, max_lines=60):
    """Problems (list of strings) comparing an output dir to the expected one."""
    problems = []
    a, e = set(list_files(actual)), set(list_files(expected))
    for f in sorted(e - a):
        problems.append(f"MISSING file (expected but not produced): {f}")
    for f in sorted(a - e):
        problems.append(f"EXTRA file (produced but not expected): {f}")
    for f in sorted(a & e):
        x, y = (pathlib.Path(expected) / f).read_bytes(), (pathlib.Path(actual) / f).read_bytes()
        if x == y:
            continue
        diff = list(difflib.unified_diff(
            x.decode("utf-8", "replace").splitlines(), y.decode("utf-8", "replace").splitlines(),
            f"expected/{f}", f"actual/{f}", lineterm="", n=2))
        cut = [l if len(l) < 300 else l[:300] + " …[line truncated]" for l in diff[:max_lines]]
        more = f"\n… {len(diff) - max_lines} more diff lines" if len(diff) > max_lines else ""
        problems.append(f"DIFFERS: {f}\n" + "\n".join(cut) + more)
    return problems


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("record"); r.add_argument("scenarios", nargs="*")
    r.add_argument("--missing-only", action="store_true",
                   help="replay from the existing cassette; hit the live network only for requests "
                        "it lacks and append those (existing recorded responses are kept)")
    p = sub.add_parser("replay"); p.add_argument("scenarios", nargs="*"); p.add_argument("--out")
    p.add_argument("--keep-tree", help="also copy each scenario's built tree to DIR/<scenario>")
    sub.add_parser("bless")
    args = ap.parse_args(argv)

    if args.cmd == "record":
        names = args.scenarios or [n for n, s in SCENARIOS.items() if s.get("record")]
        for n in names:
            assert SCENARIOS[n].get("record"), f"{n} is replay-only"
            with tempfile.TemporaryDirectory(prefix=f"golden-rec-{n}-") as w:
                w = pathlib.Path(w)
                target = CASSETTES / f"{SCENARIOS[n]['cassette']}.json.gz"
                CASSETTES.mkdir(exist_ok=True)
                tmp = w / "cassette.json.gz"
                if args.missing_only:
                    assert target.exists(), f"no cassette to extend: {target}"
                    shutil.copy2(target, tmp)
                    before = target.stat().st_size
                tree, art = run_scenario(n, "record_missing" if args.missing_only else "record", w,
                                         cassette_override=tmp)
                sys.stdout.write(art["stdout"].decode()[-1500:])
                sys.stderr.write(art["stderr"].decode()[-1500:])
                if art["code"] != 0 or not tmp.exists():
                    sys.exit(f"record {n} failed (exit {art['code']})")
                shutil.copy2(tmp, target)
                print(f"recorded {n} -> {target} ({target.stat().st_size} bytes)")
                if args.missing_only:
                    print(f"  (was {before} bytes; appended the previously missing requests)")
    elif args.cmd == "replay":
        out = pathlib.Path(args.out) if args.out else pathlib.Path(tempfile.mkdtemp(prefix="golden-out-"))
        for n in args.scenarios or list(SCENARIOS):
            code = replay_one(n, out, keep_tree=args.keep_tree)
            print(f"{n}: exit {code} -> {out / n}")
    elif args.cmd == "bless":
        for n in SCENARIOS:  # full_first first: it produces the seed for full_second
            dest = EXPECTED / n
            if dest.exists():
                shutil.rmtree(dest)
            replay_one(n, EXPECTED, make_seed=True)
            print(f"blessed {n}")


if __name__ == "__main__":
    main()
