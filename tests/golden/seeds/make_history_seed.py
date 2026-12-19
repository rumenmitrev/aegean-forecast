#!/usr/bin/env python3
"""Deterministically build the three prior history files for the
`full_with_history` golden scenario from one real run file.

  python3 tests/golden/seeds/make_history_seed.py <run.json.gz from full_first's history/>

Writes seeds/full_with_history/history/ with runs 72 h, 48 h and 24 h before
the frozen instant (2026-12-20T09:30+02:00). The output is committed; rerun
only if the history schema or the full_first records change.

Perturbations (fixed, no randomness), run order oldest -> newest, before the
real run:
  first spot  wind_mean/wind_max   -6, -4, -2 kt  -> drifting up toward the real run
  second spot wind_mean/wind_max   +5, -5, +5 kt  -> flip-flopping
  every spot  gust                 +3, +2, +1 kt; wave +0.2, +0.1, 0.0 m; dir +20, +10, 0 deg
"""
import datetime as dt
import gzip
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "full_with_history", "history")
INSTANT = dt.datetime.fromisoformat("2026-12-20T09:30:00+02:00")
HOURS_BEFORE = (72, 48, 24)
DRIFT = (-6, -4, -2)
FLIP = (5, -5, 5)
GUST = (3, 2, 1)
WAVE = (0.2, 0.1, 0.0)
DIR = (20, 10, 0)


def perturb(doc, k):
    spots = sorted({r["spot"] for r in doc["wind"]})
    for r in doc["wind"]:
        off = DRIFT[k] if r["spot"] == spots[0] else FLIP[k] if r["spot"] == spots[1] else 0
        for f in ("wind_mean", "wind_max"):
            if f in r:
                r[f] = round(max(r[f] + off, 0), 1)
        if "gust" in r:
            r["gust"] = round(r["gust"] + GUST[k], 1)
        if "wave" in r:
            r["wave"] = round(max(r["wave"] + WAVE[k], 0), 1)
        if "dir" in r:
            r["dir"] = round((r["dir"] + DIR[k]) % 360, 1)
    for r in doc["sea"]:
        if "wave" in r:
            r["wave"] = round(max(r["wave"] + WAVE[k], 0), 1)
    return doc


def main(src):
    with gzip.open(src, "rb") as fh:
        base = json.loads(fh.read().decode())
    os.makedirs(OUT, exist_ok=True)
    for k, hours in enumerate(HOURS_BEFORE):
        doc = perturb(json.loads(json.dumps(base)), k)
        stamp = (INSTANT - dt.timedelta(hours=hours)).isoformat(timespec="minutes")
        doc["run_stamp"] = stamp
        raw = json.dumps(doc, sort_keys=True, separators=(",", ":")).encode()
        path = os.path.join(OUT, stamp.replace(":", "").replace("+", "p") + ".json.gz")
        with open(path, "wb") as fh:
            with gzip.GzipFile(fileobj=fh, mode="wb", mtime=0, filename="") as gz:
                gz.write(raw)
        print("wrote", path)


if __name__ == "__main__":
    main(sys.argv[1])
