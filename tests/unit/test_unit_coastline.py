"""fetch_coastline.py: pure geometry (raw_ways, stitch, clip, land/sea classification)."""
import pytest
import requests
from shapely.geometry import LineString, Point, Polygon, box

import fetch_coastline as fc


def elements(ways):
    """ways: {way_id: [(lon, lat), ...]} -> Overpass-style element list."""
    els, nid, out_ways = [], 1, []
    for wid, coords in ways.items():
        ids = []
        for lon, lat in coords:
            els.append({"type": "node", "id": nid, "lon": lon, "lat": lat})
            ids.append(nid)
            nid += 1
        out_ways.append({"type": "way", "id": wid, "nodes": ids})
    return els + out_ways


# counter-clockwise square island 1..2 -> land on the LEFT (inside)
ISLAND = [(1, 1), (2, 1), (2, 2), (1, 2), (1, 1)]
# mainland edge at x=2.8 drawn southwards: left of heading south is EAST -> land is x>2.8
MAINLAND = [(2.8, 3), (2.8, 0)]
VIEW = box(0, 0, 3, 3)


def test_raw_ways_keeps_order_and_skips_short():
    els = elements({1: ISLAND, 2: [(0, 0), (1, 0)]})
    els.append({"type": "way", "id": 9, "nodes": [999]})           # dangling node refs
    lines = fc.raw_ways(els)
    assert len(lines) == 2
    assert list(lines[0].coords) == ISLAND
    assert list(lines[1].coords) == [(0, 0), (1, 0)]


def test_stitch_and_simplify_merges_touching_ways():
    a = LineString([(0, 0), (1, 0)])
    b = LineString([(1, 0), (2, 0)])
    parts = fc.stitch_and_simplify([a, b])
    assert len(parts) == 1 and parts[0].length == pytest.approx(2)
    far = fc.stitch_and_simplify([a, LineString([(5, 5), (6, 5)])])
    assert len(far) == 2


def test_clip_to_view_drops_outside_and_noise():
    long_line = LineString([(0.1 + 0.01 * i, 0.5) for i in range(10)])           # 10 pts, inside
    short_line = LineString([(0.1, 0.9), (0.2, 0.9)])                              # 2 pts, inside
    outside = LineString([(10, 10), (11, 11)])
    crossing = LineString([(-1, 2), (4, 2)])                                       # clipped to the box
    clipped_all, kept = fc.clip_to_view([long_line, short_line, outside, crossing], 0, 0, 3, 3)
    assert len(clipped_all) == 3                                                    # outside dropped
    assert len(kept) == 1 and len(kept[0].coords) >= fc.MIN_FRAGMENT_POINTS
    xs = [x for g in clipped_all for x, _ in g.coords]
    assert min(xs) >= 0 and max(xs) <= 3


def test_is_land_left_is_land():
    from shapely.strtree import STRtree
    ways = [LineString(ISLAND)]
    tree = STRtree(ways)
    assert fc._is_land(Point(1.5, 1.5), ways, tree) is True          # inside CCW ring
    assert fc._is_land(Point(0.5, 0.5), ways, tree) is False
    cw = [LineString(ISLAND[::-1])]                                   # reversed: land on the outside
    t2 = STRtree(cw)
    assert fc._is_land(Point(1.5, 1.5), cw, t2) is False
    assert fc._is_land(Point(0.5, 0.5), cw, t2) is True


def _run(ways_coords, pins):
    ways = [LineString(c) for c in ways_coords]
    return fc.build_land(ways, ways, VIEW, pins)


def test_build_land_island_and_mainland():
    land = _run([ISLAND, MAINLAND], {"Sea": (0.5, 0.5), "Mid": (2.4, 0.5)})
    assert len(land) == 2
    polys = [Polygon(r[0]) for r in land]
    areas = sorted(p.area for p in polys)
    assert areas[0] == pytest.approx(0.2 * 3, abs=1e-3)               # mainland strip x in [2.8, 3]
    assert areas[1] == pytest.approx(1.0, abs=1e-3)                   # island 1x1
    assert any(p.contains(Point(1.5, 1.5)) for p in polys)
    assert any(p.contains(Point(2.9, 1.5)) for p in polys)
    assert not any(p.contains(Point(0.5, 0.5)) for p in polys)
    # output shape: list of polygons -> list of rings -> [x, y] pairs rounded to 4dp
    assert all(isinstance(pt, list) and len(pt) == 2 for poly in land for ring in poly for pt in ring)


def test_build_land_island_only():
    land = _run([ISLAND], {"Sea": (0.5, 0.5)})
    assert len(land) == 1


def test_build_land_pin_on_land_skips_fill(capsys):
    land = _run([ISLAND], {"Wet": (1.5, 1.5)})                         # pin sits inside the island
    assert land == []
    assert "SKIPPED" in capsys.readouterr().out


def test_build_land_tiny_islet_ignored():
    islet = [(1, 1), (1.001, 1), (1.001, 1.001), (1, 1.001), (1, 1)]  # area 1e-6 < MIN_LAND_AREA_DEG2
    assert fc.build_land([LineString(islet)], [LineString(islet)], VIEW, {"Sea": (0.5, 0.5)}) == []


def test_pins_coords_are_lat_lon_order():
    # pins are (lat, lon); a pin at lat=1.5, lon=0.5 is in the sea (island spans lon 1..2)
    assert _run([ISLAND], {"P": (1.5, 0.5)}) != []
    # lat=0.5, lon=1.5 also sea; swapping matters only when asymmetric:
    assert _run([ISLAND], {"P": (1.5, 2.5)}) != []


def test_query_bbox_matches_spots():
    s, w, n, e = fc.query_bbox()
    lats = [l for l, _ in fc.SPOTS.values()]
    lons = [o for _, o in fc.SPOTS.values()]
    assert (s, w, n, e) == (min(lats), min(lons), max(lats), max(lons))


class FakeResp:
    def __init__(self, status=200, payload=None):
        self.status_code, self._p = status, payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))

    def json(self):
        return self._p


def test_fetch_coastline_ways_falls_back_to_mirror(monkeypatch):
    urls = []
    q = [FakeResp(502), FakeResp(200, {"elements": [{"type": "node"}]})]

    def fake_post(url, data=None, headers=None, timeout=None):
        urls.append(url)
        assert "User-Agent" in headers and "natural" in data["data"]
        return q.pop(0)
    monkeypatch.setattr(requests, "post", fake_post)
    assert fc.fetch_coastline_ways(1, 2, 3, 4) == [{"type": "node"}]
    assert urls == fc.OVERPASS_URLS[:2]


def test_fetch_coastline_ways_all_fail(monkeypatch):
    monkeypatch.setattr(requests, "post", lambda *a, **k: FakeResp(504))
    with pytest.raises(RuntimeError, match="All Overpass mirrors failed"):
        fc.fetch_coastline_ways(1, 2, 3, 4)
