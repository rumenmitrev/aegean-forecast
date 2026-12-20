#!/usr/bin/env python3
"""Local map-based editor for area.json (forecast spots + route stops).

    python3 tools/config_editor.py [--port 8765] [--config PATH]

Binds to 127.0.0.1 only.  Saves splice the two arrays into the original text
(tools/area_config_text.py) so comments/formatting survive; a backup is written
to area.json.bak first, the write is atomic, and the result is re-parsed (and
rolled back on failure).  Stdlib only.

It deliberately does NOT import aegean_forecast: that module loads the repo's
area.json at import time (fails when the file is broken, and ignores --config).
area_config_text carries an identical comment stripper, unit-tested against it.
"""
import argparse
import datetime as dt
import json
import os
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import area_config_text as act  # noqa: E402

REPO = HERE.parent
REBUILD_LOCK = threading.Lock()
SAVE_LOCK = threading.Lock()
REBUILD_TIMEOUT_S = 1800


class Editor:
    def __init__(self, config_path):
        self.config = Path(config_path).resolve()
        self.project = self.config.parent  # fetch_coastline.py / coastline.json live here

    def read_text(self):
        return self.config.read_text(encoding="utf-8")

    def get_config(self):
        text = self.read_text()
        cfg = act.parse(text)
        out = {
            "spots": cfg.get("spots", []),
            "stops": (cfg.get("routing") or {}).get("stops", []),
            "trip_start": cfg.get("trip_start"),
            "trip_end": cfg.get("trip_end"),
            "timezone": cfg.get("timezone"),
            "coastline": None,
        }
        cl = self.project / "coastline.json"
        if cl.exists():
            try:
                d = json.loads(cl.read_text(encoding="utf-8"))
                out["coastline"] = {"bbox": d.get("bbox"), "land": d.get("land", [])}
            except ValueError:
                pass
        return out

    @staticmethod
    def validate(spots, stops):
        errs = []

        def point(p, where):
            if not isinstance(p, dict):
                errs.append("%s: not an object" % where)
                return
            if not str(p.get("name", "")).strip():
                errs.append("%s: name required" % where)
            for k, lo, hi in (("lat", -90, 90), ("lon", -180, 180)):
                v = p.get(k)
                if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
                    errs.append("%s: bad %s" % (where, k))

        if not isinstance(spots, list) or not isinstance(stops, list):
            return ["spots and stops must be lists"]
        for key in ("name", "short", "short_mobile"):
            vals = [str(s.get(key, "")).strip() for s in spots if isinstance(s, dict)]
            if len(set(vals)) != len(vals):
                errs.append("spot %s must be unique" % key)
        for i, s in enumerate(spots):
            point(s, "spot %d" % (i + 1))
            if isinstance(s, dict):
                for k in ("short", "short_mobile"):
                    if not str(s.get(k, "")).strip():
                        errs.append("spot %d: %s required" % (i + 1, k))
        last = None
        for i, s in enumerate(stops):
            point(s, "stop %d" % (i + 1))
            d = s.get("depart") if isinstance(s, dict) else None
            if d not in (None, ""):
                try:
                    d = dt.date.fromisoformat(d)
                except (TypeError, ValueError):
                    errs.append("stop %d: depart must be YYYY-MM-DD" % (i + 1))
                    continue
                if last and d < last:
                    errs.append("stop %d: depart earlier than previous" % (i + 1))
                last = d
        return errs

    def save(self, spots, stops):
        errs = self.validate(spots, stops)
        if errs:
            return 400, {"ok": False, "errors": errs}
        with SAVE_LOCK:
            old = self.read_text()
            old_spots, _ = act.extract_points(old)
            try:
                new = act.splice_config(old, spots, stops)
                parsed = act.parse(new)
            except ValueError as e:
                return 400, {"ok": False, "errors": ["cannot splice: %s" % e]}
            n = lambda L: [act._norm(x, act.SPOT_KEYS) for x in L]
            if n(parsed.get("spots", [])) != n(spots):
                return 500, {"ok": False, "errors": ["internal: spots did not round-trip; nothing written"]}
            if new == old:
                return 200, {"ok": True, "changed": False, "spots_changed": False}
            bak = self.config.with_name(self.config.name + ".bak")
            bak.write_text(old, encoding="utf-8")
            fd, tmp = tempfile.mkstemp(dir=str(self.config.parent), prefix=".area.", suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
                    f.write(new)
                os.replace(tmp, self.config)
                act.parse(self.read_text())  # same parser as the pipeline
            except Exception as e:  # roll back
                if os.path.exists(tmp):
                    os.unlink(tmp)
                self.config.write_text(old, encoding="utf-8")
                return 500, {"ok": False, "errors": ["write failed, rolled back: %s" % e]}
            spots_changed = [act._norm(s, act.SPOT_KEYS) for s in old_spots] != \
                            [act._norm(s, act.SPOT_KEYS) for s in spots]
            return 200, {"ok": True, "changed": True, "spots_changed": spots_changed, "backup": bak.name}

    def rebuild_coastline(self):
        script = self.project / "fetch_coastline.py"
        if not script.exists():
            return 404, {"ok": False, "output": "fetch_coastline.py not found in %s" % self.project}
        if not REBUILD_LOCK.acquire(blocking=False):
            return 409, {"ok": False, "output": "a rebuild is already running"}
        try:
            try:
                p = subprocess.run([sys.executable, str(script)], cwd=str(self.project),
                                   capture_output=True, text=True, timeout=REBUILD_TIMEOUT_S)
                return 200, {"ok": p.returncode == 0, "returncode": p.returncode,
                             "output": (p.stdout or "") + (p.stderr or "")}
            except subprocess.TimeoutExpired:
                return 200, {"ok": False, "output": "timed out after %d s" % REBUILD_TIMEOUT_S}
        finally:
            REBUILD_LOCK.release()


def make_handler(editor):
    page = HERE / "config_editor.html"

    class H(BaseHTTPRequestHandler):
        def log_message(self, fmt, *a):
            sys.stderr.write("%s\n" % (fmt % a))

        def _send(self, code, body, ctype="application/json"):
            if not isinstance(body, bytes):
                body = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype + "; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            path = self.path.split("?")[0]
            if path in ("/", "/index.html"):
                return self._send(200, page.read_bytes(), "text/html")
            if path == "/favicon.ico":
                self.send_response(204)
                self.end_headers()
                return
            if path == "/api/config":
                try:
                    return self._send(200, editor.get_config())
                except Exception as e:
                    return self._send(500, {"error": "cannot read %s: %s" % (editor.config, e)})
            self._send(404, {"error": "not found"})

        def do_POST(self):
            path = self.path.split("?")[0]
            # CSRF guard: a web page elsewhere must not be able to POST here
            host = self.headers.get("Host", "")
            if host.split(":")[0] not in ("127.0.0.1", "localhost"):
                return self._send(403, {"error": "bad host"})
            n = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(n) if n else b""
            if path == "/api/save":
                if "json" not in (self.headers.get("Content-Type") or ""):
                    return self._send(415, {"error": "application/json required"})
                try:
                    d = json.loads(raw.decode("utf-8"))
                    code, res = editor.save(d["spots"], d["stops"])
                except (ValueError, KeyError, TypeError) as e:
                    code, res = 400, {"ok": False, "errors": ["bad request: %s" % e]}
                return self._send(code, res)
            if path == "/api/rebuild-coastline":
                code, res = editor.rebuild_coastline()
                return self._send(code, res)
            self._send(404, {"error": "not found"})

    return H


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--config", default=str(REPO / "area.json"))
    ap.add_argument("--no-open", action="store_true", help="don't open the browser (Edge under WSL)")
    a = ap.parse_args(argv)
    editor = Editor(a.config)
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", a.port), make_handler(editor))
    except OSError:
        raise SystemExit(f"port {a.port} is busy -- is the editor already running? Or pick another with --port")
    url = "http://localhost:%d/" % srv.server_address[1]
    print("area.json editor: %s   (editing %s; Ctrl-C to stop)" % (url, editor.config), flush=True)
    if not a.no_open:
        from preview import open_browser  # same Edge-from-WSL logic as the dashboard preview
        open_browser(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
