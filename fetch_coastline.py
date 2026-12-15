#!/usr/bin/env python3
"""
Fetch, stitch, simplify, and clip real OpenStreetMap coastline data for the
dashboard's map card -- run this ONCE per area (not per forecast run; unlike
runs.csv/dashboard.html, coastline.json only changes when SPOTS changes).

New area: after updating the spots list in area.json, rerun this script to
regenerate coastline.json. It reads SPOTS from aegean_forecast.py (which
itself loads from area.json), so there's nothing separate to keep in sync.
Needs `pip install shapely` (not a runtime dependency of aegean_forecast.py
itself, only of this one-off tool).

Usage:
    python3 fetch_coastline.py [--pad-lon 0.55] [--pad-lat 0.45]

--pad-lon/--pad-lat default to area.json's map_pad_lon/map_pad_lat (0.55/0.45
if that area.json omits them) -- pass either flag explicitly to override
just for this run without editing the config.
"""
import argparse
import json
import pathlib

import requests
from shapely.geometry import LineString, MultiLineString, Point, box
from shapely.ops import linemerge, polygonize, unary_union
from shapely.strtree import STRtree

from aegean_forecast import SPOTS, load_area_config

OUT_PATH = pathlib.Path(__file__).resolve().parent / "coastline.json"
# Public Overpass instances serving the same OSM data, tried in order: the
# main one regularly answers 502/504 when busy (seen repeatedly), so fall
# back to the mirrors instead of failing the whole fetch.
OVERPASS_URLS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
]
# Points closer together than this (in degrees) collapse to one -- ~150m at
# this latitude. Fine for a schematic reference map, not for navigation.
SIMPLIFY_TOLERANCE_DEG = 0.0015
# Fragments shorter than this are Overpass noise (single rocks/skerries) at
# our zoom level -- illegible specks, not worth the bytes.
MIN_FRAGMENT_POINTS = 6
# Land pieces smaller than this (~0.2 km^2) aren't filled -- rocks/islets
# that would be invisible specks at map scale but double the file size.
MIN_LAND_AREA_DEG2 = 2e-5


def query_bbox():
    lats = [lat for lat, lon in SPOTS.values()]
    lons = [lon for lat, lon in SPOTS.values()]
    return min(lats), min(lons), max(lats), max(lons)


def fetch_coastline_ways(south, west, north, east):
    query = f"""
    [out:json][timeout:60];
    (
      way["natural"="coastline"]({south},{west},{north},{east});
    );
    out body;
    >;
    out skel qt;
    """
    # Overpass 406s requests' default User-Agent (confirmed) -- needs any
    # descriptive one.
    headers = {"User-Agent": "aegean-forecast-coastline-fetch/1.0 (personal project)"}
    last_err = None
    for url in OVERPASS_URLS:
        try:
            r = requests.post(url, data={"data": query}, headers=headers, timeout=120)
            r.raise_for_status()
            return r.json()["elements"]
        except (requests.RequestException, ValueError, KeyError) as e:
            print(f"  {url.split('/')[2]} failed ({e}); trying next mirror...")
            last_err = e
    raise RuntimeError(f"All Overpass mirrors failed; last error: {last_err}")


def raw_ways(elements):
    """The coastline ways exactly as OSM draws them: node order is kept, and
    OSM's coastline convention is LAND ON THE LEFT of that direction -- which
    is what build_land() uses to tell land from sea."""
    nodes = {e["id"]: (e["lon"], e["lat"]) for e in elements if e["type"] == "node"}
    lines = []
    for w in (e for e in elements if e["type"] == "way"):
        coords = [nodes[n] for n in w["nodes"] if n in nodes]
        if len(coords) >= 2:
            lines.append(LineString(coords))
    return lines


def stitch_and_simplify(lines):
    merged = linemerge(MultiLineString(lines))
    parts = [merged] if merged.geom_type == "LineString" else list(merged.geoms)
    return [p.simplify(SIMPLIFY_TOLERANCE_DEG, preserve_topology=False) for p in parts]


def clip_to_view(parts, minlon, minlat, maxlon, maxlat):
    """Returns (all clipped pieces, pieces long enough to draw). The full set
    is what build_land() splits the view with -- dropping a short piece there
    could leave a land outline open and spill the fill into the sea."""
    clip_box = box(minlon, minlat, maxlon, maxlat)
    clipped = []
    for p in parts:
        inter = p.intersection(clip_box)
        if inter.is_empty:
            continue
        clipped.extend([inter] if inter.geom_type == "LineString" else
                       [g for g in inter.geoms if g.geom_type == "LineString"])
    return clipped, [g for g in clipped if len(list(g.coords)) >= MIN_FRAGMENT_POINTS]


def _is_land(pt, ways, tree):
    """Side of the nearest raw OSM coastline the point is on: left = land."""
    way = ways[tree.nearest(pt)]
    d = way.project(pt)
    eps = min(1e-5, way.length / 4)
    a, b = way.interpolate(max(d - eps, 0)), way.interpolate(min(d + eps, way.length))
    on = way.interpolate(d)
    cross = (b.x - a.x) * (pt.y - on.y) - (b.y - a.y) * (pt.x - on.x)
    return cross > 0


def build_land(all_clipped, ways, view_box, pins):
    """Land polygons for the map fill, area-agnostic: split the view along
    the coastlines and its own edge, then classify each piece by which side
    of the nearest OSM coastline it lies (several interior samples, majority
    vote). Returns [] -- map stays outline-only -- if any forecast spot would
    end up on land, since that means the classification went wrong."""
    faces = list(polygonize(unary_union(all_clipped + [view_box.boundary])))
    tree = STRtree(ways)
    land = []
    for f in faces:
        if f.area < MIN_LAND_AREA_DEG2:                       # slivers, rocks, islets
            continue
        samples = [f.representative_point()]
        minx, miny, maxx, maxy = f.bounds
        for i in range(1, 7):                                 # deterministic extra samples
            p = Point(minx + (maxx - minx) * i / 7, miny + (maxy - miny) * ((i * 3) % 7) / 7)
            if f.contains(p):
                samples.append(p)
        votes = sum(_is_land(p, ways, tree) for p in samples)
        if votes * 2 > len(samples):
            land.append(f)
    wet = [n for n, (lat, lon) in pins.items() if any(f.contains(Point(lon, lat)) for f in land)]
    if wet:
        print(f"  Land fill SKIPPED: spot(s) {', '.join(wet)} would be on land -- map keeps outlines only.")
        return []
    share = sum(f.area for f in land) / view_box.area
    print(f"  Land fill: {len(land)} polygons, {share * 100:.0f}% of the view")
    out = []
    for f in land:
        g = f.simplify(SIMPLIFY_TOLERANCE_DEG, preserve_topology=True)
        rings = [g.exterior] + list(g.interiors)
        out.append([[[round(x, 4), round(y, 4)] for x, y in r.coords] for r in rings])
    return out


def main():
    area = load_area_config()
    ap = argparse.ArgumentParser()
    ap.add_argument("--pad-lon", type=float, default=area.get("map_pad_lon", 0.55))
    ap.add_argument("--pad-lat", type=float, default=area.get("map_pad_lat", 0.45))
    args = ap.parse_args()

    south, west, north, east = query_bbox()
    view_minlon, view_maxlon = west - args.pad_lon, east + args.pad_lon
    view_minlat, view_maxlat = south - args.pad_lat, north + args.pad_lat

    # Query Overpass over the PADDED view bbox, not the tight SPOTS bbox --
    # otherwise context beyond the pins themselves (e.g. the far side of an
    # island whose center is a pin but whose coastline extends past it) never
    # gets fetched in the first place, no matter how the clip step pads it.
    print(f"Querying Overpass for coastline in ({view_minlat},{view_minlon},{view_maxlat},{view_maxlon})...")
    elements = fetch_coastline_ways(view_minlat, view_minlon, view_maxlat, view_maxlon)
    print(f"  {sum(1 for e in elements if e['type'] == 'way')} raw ways, "
          f"{sum(1 for e in elements if e['type'] == 'node')} nodes")

    ways = raw_ways(elements)
    parts = stitch_and_simplify(ways)
    print(f"  {len(parts)} stitched/simplified lines")

    all_clipped, clipped = clip_to_view(parts, view_minlon, view_minlat, view_maxlon, view_maxlat)
    total_pts = sum(len(list(p.coords)) for p in clipped)
    print(f"  {len(clipped)} lines kept after clip+noise-drop, {total_pts} points total")

    land = build_land(all_clipped, ways, box(view_minlon, view_minlat, view_maxlon, view_maxlat), SPOTS)

    payload = {
        "bbox": [view_minlon, view_minlat, view_maxlon, view_maxlat],
        "lines": [list(p.coords) for p in clipped],
        # [[ring, ...], ...] per land polygon (first ring outer, rest holes);
        # empty = outline-only map (older coastline.json files lack it too).
        "land": land,
        "pins": {name: [lat, lon] for name, (lat, lon) in SPOTS.items()},
    }
    OUT_PATH.write_text(json.dumps(payload), encoding="utf-8")
    print(f"Wrote {OUT_PATH} ({OUT_PATH.stat().st_size} bytes)")
    print("Rerun aegean_forecast.py (or just write_dashboard) to embed it in the page.")


if __name__ == "__main__":
    main()
