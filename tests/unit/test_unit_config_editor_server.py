"""End-to-end test of tools/config_editor.py against a TEMP COPY of area.json."""
import json
import os
import shutil
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import config_editor as ce  # noqa: E402
import area_config_text as act  # noqa: E402


def call(base, path, body=None, raw=None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(base + path, data=data, method="POST" if data is not None or path.startswith("/api/rebuild") else "GET",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_server_roundtrip(tmp_path, no_sleep_no_net):
    for f in ("area.json", "coastline.json"):
        shutil.copy(os.path.join(ROOT, f), tmp_path / f)
    (tmp_path / "fetch_coastline.py").write_text("print('fake rebuild')\n")
    orig = (tmp_path / "area.json").read_text(encoding="utf-8")
    ed = ce.Editor(tmp_path / "area.json")
    srv = ThreadingHTTPServer(("127.0.0.1", 0), ce.make_handler(ed))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = "http://127.0.0.1:%d" % srv.server_address[1]
    try:
        with urllib.request.urlopen(base + "/") as r:
            assert b"leaflet" in r.read().lower()
        st, cfg = call(base, "/api/config")
        # whatever the real area.json holds (copied above) comes back unchanged
        file_spots, file_stops = act.extract_points(orig)
        assert st == 200 and cfg["spots"] == file_spots and cfg["stops"] == file_stops and cfg["coastline"]["bbox"]
        # unchanged save: no write, no backup
        st, res = call(base, "/api/save", {"spots": cfg["spots"], "stops": cfg["stops"]})
        assert res["changed"] is False and not (tmp_path / "area.json.bak").exists()
        # invalid -> 400, file untouched
        bad = cfg["spots"] + [dict(cfg["spots"][0])]
        st, res = call(base, "/api/save", {"spots": bad, "stops": []})
        assert st == 400 and not res["ok"] and (tmp_path / "area.json").read_text(encoding="utf-8") == orig
        # real save: a stop + a changed spot
        spots = json.loads(json.dumps(cfg["spots"]))
        spots[0]["lat"] = 37.7
        stops = [{"name": "A", "lat": 37.7, "lon": 24.05, "depart": "2027-04-16"}, {"name": "A", "lat": 37.7, "lon": 24.05}]
        st, res = call(base, "/api/save", {"spots": spots, "stops": stops})
        assert st == 200 and res["changed"] and res["spots_changed"]
        new = (tmp_path / "area.json").read_text(encoding="utf-8")
        assert (tmp_path / "area.json.bak").read_text(encoding="utf-8") == orig
        d = act.parse(new)
        assert d["routing"]["stops"] == stops and d["spots"][0]["lat"] == 37.7
        for l in orig.split("\n"):
            if l.strip().startswith("//"):
                assert l in new.split("\n")
        assert not list(tmp_path.glob(".area.*"))
        # rebuild (fake script in the temp project dir)
        st, res = call(base, "/api/rebuild-coastline", {})
        assert st == 200 and res["ok"] and "fake rebuild" in res["output"]
        # bad host header is refused on POST
        req = urllib.request.Request(base + "/api/save", data=b"{}", method="POST",
                                     headers={"Content-Type": "application/json", "Host": "evil.example"})
        try:
            urllib.request.urlopen(req)
            assert False
        except urllib.error.HTTPError as e:
            assert e.code == 403
    finally:
        srv.shutdown()
