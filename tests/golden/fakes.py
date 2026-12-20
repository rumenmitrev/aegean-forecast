"""Fakes installed into the pipeline subprocess BEFORE the pipeline is imported.

Clock (freezegun), time.sleep, HTTP (cassette transport on
requests.sessions.Session.request) and Claude (fake anthropic.Anthropic).
Nothing here ever talks to Anthropic, in any mode.
"""
import base64
import gzip
import hashlib
import json
import pathlib
import re
import time
import types
from urllib.parse import urlparse

# One fixed, valid 1x1 PNG. Every image response is replaced with it, both at
# record time and in replay, so fixtures stay tiny and the chart-summary
# prompts (which embed the image hash) are deterministic.
PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==")


# ---------------------------------------------------------------- helpers --

def _canon_params(params, data=None):
    items = []
    for src in (params, data):
        if not src:
            continue
        if isinstance(src, (str, bytes)):
            items.append(("_raw", src.decode() if isinstance(src, bytes) else src))
            continue
        pairs = src.items() if hasattr(src, "items") else src
        for k, v in pairs:
            if isinstance(v, (list, tuple)):
                for x in v:
                    items.append((str(k), str(x)))
            else:
                items.append((str(k), str(v)))
    return "&".join(f"{k}={v}" for k, v in sorted(items))


def request_key(method, url, params, data=None):
    return f"{method.upper()} {url} {_canon_params(params, data)}".rstrip()


def write_gz_json(path, obj):
    raw = json.dumps(obj, sort_keys=True, indent=0, ensure_ascii=False).encode("utf-8")
    with open(path, "wb") as f:
        with gzip.GzipFile(filename="", mode="wb", fileobj=f, mtime=0, compresslevel=9) as g:
            g.write(raw)


def read_gz_json(path):
    with gzip.open(path, "rb") as g:
        return json.loads(g.read().decode("utf-8"))


# ------------------------------------------------------------------ clock --

def install_clock(instant):
    import freezegun
    freezer = freezegun.freeze_time(instant, tick=False)
    freezer.start()
    return freezer


def install_sleep(real):
    if not real:
        time.sleep = lambda *_a, **_k: None


# -------------------------------------------------------------------- http --

def _make_response(entry, url):
    import requests
    r = requests.Response()
    r.status_code = entry["status"]
    r.reason = entry.get("reason")
    r.headers = requests.structures.CaseInsensitiveDict(entry.get("headers", {}))
    if "body_b64" in entry:
        r._content = base64.b64decode(entry["body_b64"])
    else:
        r._content = entry["text"].encode("utf-8")
    r.encoding = entry.get("encoding")
    r.url = entry.get("url") or url
    return r


def _exc(kind, msg):
    import requests
    cls = {"ConnectionError": requests.ConnectionError, "Timeout": requests.Timeout,
           "ConnectTimeout": requests.ConnectTimeout, "ReadTimeout": requests.ReadTimeout
           }.get(kind, requests.ConnectionError)
    return cls(msg)


def install_http(cfg, out_dir):
    import requests
    from requests import sessions

    mode = cfg["mode"]                      # "record" | "replay" | "record_missing"
    # record_missing: replay what the cassette has, go live ONLY for misses and
    # append them (cassette_path is read at start and rewritten at the end).
    cassette_path = cfg.get("cassette_path")
    inject = cfg.get("inject") or {}
    out_dir = pathlib.Path(out_dir)
    misses_log = out_dir / "misses.log"
    misses_log.write_text("", encoding="utf-8")
    original = sessions.Session.request

    store = {}      # key -> list of entries (recorded order)
    counters = {}
    if mode in ("replay", "record_missing") and cassette_path and pathlib.Path(cassette_path).exists():
        store = read_gz_json(cassette_path)["entries"]

    def injected(method, url, params):
        for spot in inject.get("http500_coords", []):
            lat, lon = spot
            hit = f"/{lat:.4f}/{lon:.4f}" in url
            if not hit and params:
                try:
                    lats = [float(x) for x in str(params.get("latitude", "")).split(",") if x]
                    lons = [float(x) for x in str(params.get("longitude", "")).split(",") if x]
                    hit = any(abs(a - lat) < 1e-9 and abs(b - lon) < 1e-9 for a, b in zip(lats, lons))
                except ValueError:
                    hit = False
            if hit:
                return _make_response({"status": 500, "reason": "Internal Server Error",
                                       "text": "injected failure"}, url)
        host = urlparse(url).netloc
        if host in inject.get("connection_error_hosts", []):
            raise requests.ConnectionError(f"injected connection error for {host}")
        return None

    def fake_request(self, method, url, params=None, data=None, **kw):
        if mode == "replay":
            got = injected(method, url, params)
            if got is not None:
                return got
        key = request_key(method, url, params, data)
        if mode == "record" or (mode == "record_missing" and key not in store):
            try:
                r = original(self, method, url, params=params, data=data, **kw)
            except (requests.ConnectionError, requests.Timeout) as e:
                store.setdefault(key, []).append({"raise": type(e).__name__, "msg": str(e)[:200]})
                raise
            ctype = r.headers.get("content-type", "")
            entry = {"status": r.status_code, "reason": r.reason, "url": r.url,
                     "encoding": r.encoding,
                     "headers": {k: v for k, v in r.headers.items()
                                 if k.lower() in ("content-type", "retry-after")}}
            if ctype.startswith("image/"):
                entry["headers"]["content-type"] = "image/png"
                entry["body_b64"] = base64.b64encode(PNG_BYTES).decode()
                entry["encoding"] = None
            else:
                try:
                    entry["text"] = r.content.decode("utf-8")
                except UnicodeDecodeError:
                    entry["body_b64"] = base64.b64encode(r.content).decode()
            store.setdefault(key, []).append(entry)
            # hand back what a replay would hand back
            return _make_response(entry, url)
        # replay (also record_missing for requests the cassette already has)
        entries = store.get(key)
        if not entries:
            with open(misses_log, "a", encoding="utf-8") as f:
                f.write(f"CASSETTE MISS {method.upper()} {url} {_canon_params(params, data)}\n")
            raise requests.ConnectionError(f"cassette miss: {key}")
        i = counters.get(key, 0)
        counters[key] = i + 1
        entry = entries[min(i, len(entries) - 1)]
        if "raise" in entry:
            raise _exc(entry["raise"], entry.get("msg", ""))
        return _make_response(entry, url)

    sessions.Session.request = fake_request

    def finish():
        if mode in ("record", "record_missing"):
            write_gz_json(cassette_path, {"version": 1, "entries": store})
    return finish


# ------------------------------------------------------------------ claude --

def _scrub(obj):
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if k == "data" and isinstance(v, str) and "media_type" in obj:
                out[k] = "sha256:" + hashlib.sha256(v.encode()).hexdigest()
            else:
                out[k] = _scrub(v)
        return out
    if isinstance(obj, (list, tuple)):
        return [_scrub(x) for x in obj]
    return obj


def _canned(kwargs):
    msgs = kwargs.get("messages") or []
    content = msgs[0]["content"] if msgs else ""
    if isinstance(content, list):
        text = " ".join(b.get("text", "") for b in content if b.get("type") == "text")
        if any(b.get("type") == "image" for b in content):
            m = re.search(r"weather chart: (.*?), valid (\d{4}-\d{2}-\d{2})", text)
            label, date = (m.group(1), m.group(2)) if m else ("?", "?")
            return (f"Canned chart summary for {label} valid {date}: a ridge to the west and a "
                    f"modest gradient over the Aegean, settled conditions.")
        content = text
    fmt = (kwargs.get("output_config") or {}).get("format") or {}
    props = (fmt.get("schema") or {}).get("properties") or {}
    if "wind_mean" in props:  # structured output: card summaries
        return json.dumps({k: f"Canned {k} card summary." for k in props})
    if "notes" in props or "mapping \"spot|||date\" keys" in content:
        tail = content.split("\nData:\n", 1)[-1]
        rows = tail.split("\n\n", 1)[0].split("\n")[1:]
        notes = []
        for line in rows:
            m = re.match(r"^(.*?),(\d{4}-\d{2}-\d{2}),", line)
            if m:
                notes.append({"spot": m.group(1), "date": m.group(2),
                              "note": f"Canned disagreement note for {m.group(1)} on {m.group(2)}."})
        return json.dumps({"notes": notes}, ensure_ascii=False)
    if "sailing briefing" in content:
        return "Canned sailing briefing.\n\nSecond paragraph of the canned briefing."
    return "Canned unrecognised-prompt reply."


def install_claude(out_dir):
    import anthropic
    out_dir = pathlib.Path(out_dir)
    log = out_dir / "claude_calls.jsonl"
    log.write_text("", encoding="utf-8")

    def emit(obj):
        with open(log, "a", encoding="utf-8") as f:
            f.write(json.dumps(_scrub(obj), sort_keys=True, ensure_ascii=False) + "\n")

    class _Messages:
        def create(self, **kwargs):
            emit({"call": kwargs})
            text = _canned(kwargs)
            return types.SimpleNamespace(
                id="msg_fake", type="message", role="assistant", model=kwargs.get("model"),
                content=[types.SimpleNamespace(type="text", text=text)],
                stop_reason="end_turn", stop_sequence=None,
                usage=types.SimpleNamespace(input_tokens=1, output_tokens=1))

    class FakeAnthropic:
        def __init__(self, **kwargs):
            masked = dict(kwargs)
            if "api_key" in masked:
                masked["api_key"] = "***masked***"
            emit({"constructor": masked})
            self.messages = _Messages()

    anthropic.Anthropic = FakeAnthropic
