"""Per-run forecast history: one small gzipped JSON file per pipeline run, so
the forecast for each trip day can be tracked across runs (see trend.py).

File layout: <history_dir>/<run_stamp, filesystem-safe>.json.gz
Output is deterministic (sorted keys, gzip mtime=0, rounded numbers) so the
same input always yields the same bytes.

Size: 15 spots x 8 days = 120 wind + 120 sea compact records per run
(~30 kB JSON, a few kB gzipped; measured in test_unit_history.py)."""
import datetime as dt
import gzip
import hashlib
import json
import os
import sys

SCHEMA = 1

WIND_FIELDS = ("wind_mean", "wind_max", "gust", "dir", "rain", "temp_lo", "temp_hi", "wave")
SEA_FIELDS = ("wave", "period", "wave_dir")


def spots_fingerprint(spots):
    """Stable hash of sorted spot names + coordinates (12 hex chars)."""
    items = sorted((name, round(float(lat), 4), round(float(lon), 4))
                   for name, (lat, lon) in spots.items())
    return hashlib.sha256(json.dumps(items, sort_keys=True).encode()).hexdigest()[:12]


def _safe_stamp(run_stamp):
    return run_stamp.replace(":", "").replace("+", "p")


def _r(v):
    if isinstance(v, bool) or v is None:
        return v
    if isinstance(v, (int, float)):
        return round(float(v), 1)
    return v


def _compact_wind(rec, source_label):
    out = {"spot": rec["spot"], "date": str(rec["date"]),
           "source": rec.get("source") or source_label or "",
           "flag": rec.get("flag") or ""}
    for k in WIND_FIELDS:
        if rec.get(k) is not None:
            out[k] = _r(rec[k])
    if rec.get("dir_var"):
        out["dir_var"] = True
    return out


def _compact_sea(rec):
    out = {"spot": rec["spot"], "date": str(rec["date"]),
           "source": rec.get("source") or "sea"}
    for k in SEA_FIELDS:
        v = rec.get(k)
        if k == "wave_dir" and v is None:
            v = rec.get("dir")  # extract_sea_state_records names it "dir"
        if v is not None:
            out[k] = _r(v)
    return out


def save_run(history_dir, run_stamp, trip_start, trip_end, spots,
             wind_records, sea_records, wind_source_label=None):
    """Write one run file; return its path, or None when there is nothing to save."""
    if not wind_records and not sea_records:
        return None
    doc = {
        "schema": SCHEMA,
        "run_stamp": run_stamp,
        "trip_start": str(trip_start),
        "trip_end": str(trip_end),
        "spots_fingerprint": spots_fingerprint(spots),
        "wind_source": wind_source_label,
        "wind": [_compact_wind(r, wind_source_label) for r in (wind_records or [])],
        "sea": [_compact_sea(r) for r in (sea_records or [])],
    }
    doc["wind"].sort(key=lambda r: (r["spot"], r["date"], r["source"]))
    doc["sea"].sort(key=lambda r: (r["spot"], r["date"], r["source"]))
    raw = json.dumps(doc, sort_keys=True, separators=(",", ":")).encode()
    os.makedirs(str(history_dir), exist_ok=True)
    path = os.path.join(str(history_dir), _safe_stamp(run_stamp) + ".json.gz")
    with open(path, "wb") as fh:
        with gzip.GzipFile(fileobj=fh, mode="wb", mtime=0, filename="") as gz:
            gz.write(raw)
    return path


def parse_stamp(stamp):
    """ISO stamp -> aware datetime (naive stamps are taken as UTC)."""
    d = stamp if isinstance(stamp, dt.datetime) else dt.datetime.fromisoformat(stamp)
    return d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)


def load_runs(history_dir, trip_start, trip_end, spots, max_age_days=None, now=None):
    """Runs for the SAME trip window and spots, oldest -> newest. Unreadable or
    foreign-schema files are skipped with a warning on stderr."""
    if not os.path.isdir(str(history_dir)):
        return []
    fp = spots_fingerprint(spots)
    now_dt = parse_stamp(now) if now is not None else None
    runs = []
    for fn in sorted(os.listdir(str(history_dir))):
        if not fn.endswith(".json.gz"):
            continue
        path = os.path.join(str(history_dir), fn)
        try:
            with gzip.open(path, "rb") as fh:
                doc = json.loads(fh.read().decode())
            if doc.get("schema") != SCHEMA:
                raise ValueError(f"schema {doc.get('schema')!r} != {SCHEMA}")
            when = parse_stamp(doc["run_stamp"])
        except Exception as e:
            print(f"  history: skipping {fn}: {e}", file=sys.stderr)
            continue
        if (doc.get("trip_start") != str(trip_start) or doc.get("trip_end") != str(trip_end)
                or doc.get("spots_fingerprint") != fp):
            continue
        if max_age_days is not None and now_dt is not None \
                and (now_dt - when).total_seconds() > max_age_days * 86400:
            continue
        runs.append((when, doc))
    runs.sort(key=lambda t: t[0])
    return [d for _, d in runs]
