const test = require("node:test");
const assert = require("node:assert/strict");
const { Router, loadArea, loadCoast, latestFixture } = require("./common.js");

const area = loadArea(), R = area.routing, settings = R;
// Router-logic tests use a FIXED test boat (the original generic 45 ft table), so they keep
// testing the algorithm when area.json's real boat polar changes. The real-coastline and
// real-forecast tests (8, 9, 10) use area.json's actual boat (`realBoat`).
const realBoat = R.boat;
const boat = {
  name: "test boat (generic 45 ft table)", polar_efficiency: 0.85, manoeuvre_penalty_min: 2,
  motor_speed_kn: 6.5, motor_when_sail_below_kn: 4.5, wave_penalty: { upwind_twa_max: 70, per_m_hs: 0.08 },
  polar: {
    twa: [40, 52, 60, 75, 90, 110, 120, 135, 150, 165, 180],
    tws: [4, 6, 8, 10, 12, 14, 16, 20, 25],
    speed: [
      [2.4, 4.0, 5.0, 5.7, 6.1, 6.3, 6.4, 6.5, 6.3], [3.2, 5.0, 6.1, 6.8, 7.1, 7.3, 7.4, 7.5, 7.4],
      [3.5, 5.3, 6.4, 7.1, 7.4, 7.6, 7.7, 7.8, 7.8], [3.8, 5.6, 6.7, 7.4, 7.7, 7.9, 8.0, 8.2, 8.3],
      [3.9, 5.7, 6.8, 7.5, 7.9, 8.1, 8.3, 8.6, 8.8], [3.8, 5.6, 6.8, 7.5, 7.9, 8.3, 8.6, 9.0, 9.4],
      [3.5, 5.3, 6.6, 7.4, 7.9, 8.3, 8.6, 9.2, 9.7], [3.0, 4.7, 6.0, 7.0, 7.6, 8.0, 8.4, 9.0, 9.8],
      [2.6, 4.0, 5.2, 6.3, 7.0, 7.6, 8.0, 8.7, 9.4], [2.3, 3.5, 4.6, 5.7, 6.5, 7.1, 7.6, 8.4, 9.0],
      [2.2, 3.3, 4.3, 5.4, 6.3, 6.9, 7.4, 8.2, 8.8],
    ],
  },
};
const near = (a, b, tol, msg) => assert.ok(Math.abs(a - b) <= tol, `${msg || ""} ${a} vs ${b} (tol ${tol})`);
const T0 = Date.UTC(2026, 3, 20, 6, 0);
const uniform = (tws, twd) => Router.makeUniformField(() => ({ tws, twd }));
const ps = (twa, tws) => Router.polarSpeed(boat, twa, tws);
const eff = boat.polar_efficiency, P = boat.polar;

// ---- 1 polar -----------------------------------------------------------------------------------------------
test("1 polar interpolation", () => {
  near(ps(90, 12), 7.9 * eff, 1e-9, "table point");
  near(ps(60, 8), 6.4 * eff, 1e-9);
  near(ps(270, 12), ps(90, 12), 1e-9, "symmetry");
  near(ps(-90, 12), ps(90, 12), 1e-9);
  near(ps(90, 11), (7.5 + 7.9) / 2 * eff, 1e-9, "tws midpoint");
  near(ps(100, 12), (7.9 + 7.9) / 2 * eff, 1e-9, "twa midpoint 90..110 @12");
  near(ps(67.5, 12), (7.4 + 7.7) / 2 * eff, 1e-9, "twa midpoint 60..75 @12");
  assert.equal(ps(30, 12), 0, "no-go");
  assert.equal(ps(39.9, 12), 0);
  near(ps(90, 2), 3.9 * eff * 0.5, 1e-9, "below table scales to 0");
  assert.equal(ps(90, 0), 0);
  near(ps(90, 40), 8.8 * eff, 1e-9, "above table clamps");
  assert.equal(ps(90, 12) / ps(90, 12), 1);
  assert.equal(Router.polarSpeed(Object.assign({}, boat, { polar_efficiency: 1 }), 90, 12), 7.9);
});
test("pointOfSail thresholds", () => {
  const e = [[0, "Close-hauled"], [39, "Close-hauled"], [40, "Close reach"], [69, "Close reach"], [70, "Beam reach"],
    [109, "Beam reach"], [110, "Broad reach"], [149, "Broad reach"], [150, "Run"], [180, "Run"]];
  e.forEach(([a, l]) => assert.equal(Router.pointOfSail(a), l, String(a)));
});

// ---- grid field --------------------------------------------------------------------------------------------
test("grid field interpolation", () => {
  const g = { lats: [37, 38], lons: [24, 25], times: ["2026-04-20T00:00:00Z", "2026-04-20T02:00:00Z"],
    tws: [[[10, 10], [10, 10]], [[20, 20], [20, 20]]], twd: [[[350, 350], [10, 10]], [[350, 350], [10, 10]]],
    hs: [[[1, null], [1, null]], [[1, null], [1, null]]] };
  const f = Router.makeGridField(g), t = Date.UTC(2026, 3, 20, 1);
  const c = f(37.5, 24.5, t);
  near(c.tws, 15, 1e-9); near(c.hs, 1, 1e-9); // null corners skipped
  assert.ok(c.twd < 1 || c.twd > 359, "direction through north, got " + c.twd);
  assert.equal(f(37.5, 24.5, t + 3 * 3600e3), null);
  near(f(50, 40, t).tws, 15, 1e-9, "clamped at edges");
});

// ---- land mask ---------------------------------------------------------------------------------------------
const square = (lat0, lon0, lat1, lon1) => [[[lon0, lat0], [lon1, lat0], [lon1, lat1], [lon0, lat1], [lon0, lat0]]];
test("land mask basics", () => {
  const land = Router.makeLandMask({ bbox: [24, 37, 26, 38], land: [square(37.4, 24.9, 37.6, 25.1)] }, 0.5, 0.005);
  assert.ok(!land.isSea(37.5, 25.0));
  assert.ok(land.isSea(37.7, 25.0) && land.isClear(37.7, 25.0));
  assert.ok(land.isSea(37.61, 25.0) && !land.isClear(37.61, 25.0), "inside clearance band");
  assert.ok(land.isClear(37.65, 25.0));
  assert.ok(!land.segmentClear({ lat: 37.5, lon: 24.5 }, { lat: 37.5, lon: 25.5 }));
  assert.ok(land.segmentClear({ lat: 37.8, lon: 24.5 }, { lat: 37.8, lon: 25.5 }));
  const tiny = Router.makeLandMask({ bbox: [24, 37, 26, 38], land: [square(37.5, 25.0, 37.5025, 25.0025)] }, 0, 0.005);
  assert.ok(!tiny.segmentClear({ lat: 37.5, lon: 24.5 }, { lat: 37.5012, lon: 25.5 }), "0.15 nm islet not skipped");
  const harbour = { lat: 37.605, lon: 25.0 };
  assert.ok(!land.segmentClear(harbour, { lat: 37.9, lon: 25.0 }));
  assert.ok(land.segmentClear(harbour, { lat: 37.9, lon: 25.0 }, { allowNear: [harbour] }));
});
test("land mask build time (real coastline)", () => {
  const c = loadCoast(), t = Date.now();
  Router.makeLandMask(c, 0.5, 0.005);
  const ms = Date.now() - t; console.log(`# land mask build ${ms} ms`);
  assert.ok(ms < 1500, ms + " ms");
});

// ---- 2 beam wind, open sea ---------------------------------------------------------------------------------
test("2 uniform beam wind: straight line", () => {
  const from = { lat: 37, lon: 25 }, to = { lat: 37.4, lon: 25 }; // northbound, wind from E (090)
  const r = Router.route({ from, to, departMs: T0, field: uniform(12, 90), boat, settings, land: null, mode: "sail" });
  assert.ok(r.ok, r.reason);
  const d = Router.dist(from.lat, from.lon, to.lat, to.lon);
  near(r.durationMin, d / ps(90, 12) * 60, d / ps(90, 12) * 60 * 0.04, "duration");
  near(r.distanceNm, d, d * 0.03, "distance");
  assert.equal(r.tacks, 0);
  const last = r.track[r.track.length - 1];
  near(last.lat, to.lat, 0.02); near(last.lon, to.lon, 0.02);
});

// ---- 3 upwind ------------------------------------------------------------------------------------------------
test("3 dead upwind: tacks near best VMG angle", () => {
  const from = { lat: 37, lon: 25 }, to = { lat: 37.8, lon: 25 };
  let bestV = 0, bestA = 0;
  for (let a = 40; a <= 90; a += 0.5) { const v = ps(a, 12) * Math.cos(a * Math.PI / 180); if (v > bestV) { bestV = v; bestA = a; } }
  const r = Router.route({ from, to, departMs: T0, field: uniform(12, 0), boat, settings, land: null, mode: "sail" });
  assert.ok(r.ok, r.reason);
  const d = Router.dist(from.lat, from.lon, to.lat, to.lon), ideal = d / bestV * 60;
  console.log(`# upwind: ${r.durationMin.toFixed(0)} min vs ideal ${ideal.toFixed(0)}, bestVMG twa ${bestA}, tacks ${r.tacks}`);
  assert.ok(r.tacks > 0);
  assert.ok(r.durationMin >= ideal * 0.95 && r.durationMin <= ideal * 1.10, `${r.durationMin} vs ${ideal}`);
  const twas = r.track.slice(0, -1).map(p => p.twa).sort((a, b) => a - b);
  const med = twas[twas.length >> 1];
  near(med, bestA, 8, "median TWA");
  // penalty applied: a leg with a tack covers less than a steady leg
  const noPen = Router.route({ from, to, departMs: T0, field: uniform(12, 0), settings, land: null,
    boat: Object.assign({}, boat, { manoeuvre_penalty_min: 0 }) });
  assert.ok(r.durationMin > noPen.durationMin, "penalty makes it slower");
});

// ---- 4 island ----------------------------------------------------------------------------------------------
test("4 island in the way: goes around, shorter side", () => {
  const coast = { bbox: [24, 36.5, 26, 38], land: [square(36.9, 24.9, 37.4, 25.1)] }; // centred on lon 25
  const land = Router.makeLandMask(coast, 0.5, 0.005);
  const from = { lat: 36.6, lon: 25.03 }, to = { lat: 37.7, lon: 25.03 }; // slightly east of centre -> east side shorter
  const r = Router.route({ from, to, departMs: T0, field: uniform(12, 90), boat, settings, land, mode: "sail" });
  assert.ok(r.ok, r.reason);
  for (let i = 0; i + 1 < r.track.length; i++)
    assert.ok(land.segmentClear(r.track[i], r.track[i + 1], { allowNear: [from, to] }), "segment " + i);
  const maxLon = Math.max(...r.track.map(p => p.lon)), minLon = Math.min(...r.track.map(p => p.lon));
  assert.ok(maxLon > 25.12, "passes east of island");
  assert.ok(minLon > 24.95, "does not go round the west");
  const d = Router.dist(from.lat, from.lon, to.lat, to.lon);
  assert.ok(r.distanceNm > d && r.distanceNm < d * 1.25, r.distanceNm + " vs " + d);
  // mirror: start west of centre -> west side
  const r2 = Router.route({ from: { lat: 36.6, lon: 24.97 }, to: { lat: 37.7, lon: 24.97 }, departMs: T0, field: uniform(12, 90), boat, settings, land });
  assert.ok(r2.ok && Math.min(...r2.track.map(p => p.lon)) < 24.88);
});
test("4b start on land -> ok:false with reason", () => {
  const land = Router.makeLandMask({ bbox: [24, 36, 26, 38], land: [square(36.5, 24.0, 38, 26)] }, 0, 0.01);
  const r = Router.route({ from: { lat: 36.2, lon: 25 }, to: { lat: 37.5, lon: 25 }, departMs: T0, field: uniform(12, 90), boat, settings, land });
  assert.equal(r.ok, false); assert.ok(r.reason);
});

// ---- 5 light air -----------------------------------------------------------------------------------------------
test("5 light air: motor beats sail-only", () => {
  const from = { lat: 37, lon: 25 }, to = { lat: 37.4, lon: 25 };
  const f = uniform(3, 90);
  const s = Router.route({ from, to, departMs: T0, field: f, boat, settings, land: null, mode: "sail" });
  const m = Router.route({ from, to, departMs: T0, field: f, boat, settings, land: null, mode: "motor" });
  assert.ok(s.ok && m.ok);
  assert.ok(s.durationMin > m.durationMin * 1.25, `${s.durationMin} vs ${m.durationMin}`);
  const d = Router.dist(from.lat, from.lon, to.lat, to.lon);
  near(m.durationMin, d / boat.motor_speed_kn * 60, d / boat.motor_speed_kn * 60 * 0.05);
  assert.ok(m.motorMin > m.durationMin * 0.9 && s.motorMin === 0);
  assert.ok(m.track.some(p => p.mode === "motor"));
  // zero wind, sail only: cannot arrive
  const z = Router.route({ from, to, departMs: T0, field: uniform(0, 0), boat, settings, land: null, mode: "sail", });
  assert.equal(z.ok, false);
});

// ---- 6 time-varying ----------------------------------------------------------------------------------------------
test("6 wind shift changes the route", () => {
  const from = { lat: 37, lon: 25 }, to = { lat: 37.9, lon: 25 };
  const stat = uniform(12, 60);
  const shift = Router.makeUniformField((la, lo, t) => ({ tws: 12, twd: t < T0 + 2 * 3600e3 ? 60 : 300 }));
  const a = Router.route({ from, to, departMs: T0, field: stat, boat, settings, land: null });
  const b = Router.route({ from, to, departMs: T0, field: shift, boat, settings, land: null });
  assert.ok(a.ok && b.ok);
  const lonA = a.track.map(p => p.lon), lonB = b.track.map(p => p.lon);
  assert.notDeepEqual(lonA.map(x => x.toFixed(3)), lonB.map(x => x.toFixed(3)));
  assert.ok(Math.abs(a.durationMin - b.durationMin) > 0.5 || a.tacks !== b.tacks || Math.abs(a.distanceNm - b.distanceNm) > 0.2);
  // heading must follow the shifted wind side after the shift
  const late = b.track.find(p => p.tMs > T0 + 3 * 3600e3);
  assert.ok(late && Math.abs(late.twd - 300) < 1);
});

// ---- 7 loop --------------------------------------------------------------------------------------------------------
test("7 loop: picks the faster direction", () => {
  // Wind from the south-west, strong in the east, 12 kn. A=(37,25) B=(37.0,25.5) C=(37.4,25.25).
  const stops = [{ name: "A", lat: 37.0, lon: 25.0 }, { name: "B", lat: 37.0, lon: 25.5 },
    { name: "C", lat: 37.4, lon: 25.25 }, { name: "A", lat: 37.0, lon: 25.0 }];
  const field = uniform(12, 225);
  const cmp = Router.compareLoopDirections({ stops, field, boat, settings, land: null, mode: "sail", startMs: T0 });
  assert.ok(cmp.loop && cmp.reversible);
  // independent oracle: ideal leg time from the polar (direct or best-VMG tacking)
  const idealLeg = (a, b) => {
    const d = Router.dist(a.lat, a.lon, b.lat, b.lon), brg = Router.bearing(a.lat, a.lon, b.lat, b.lon);
    const twa = Math.abs(((225 - brg + 540) % 360) - 180);
    // two-board: maximise VMG towards target over polar angles
    let vmg = 0;
    for (let w = 40; w <= 180; w += 0.5) { const c = Math.cos((w - twa) * Math.PI / 180); const s = ps(w, 12); if (c > 0) vmg = Math.max(vmg, s * c); }
    return d / Math.max(vmg, 1e-9) * 60;
  };
  const sum = s => [0, 1, 2].reduce((t, i) => t + idealLeg(s[i], s[i + 1]), 0);
  const fw = sum(stops), rv = sum([stops[0], stops[2], stops[1], stops[3]]);
  const expected = fw < rv ? "forward" : "reverse";
  console.log(`# loop: ideal fwd ${fw.toFixed(0)} rev ${rv.toFixed(0)} min; router: ${JSON.stringify(cmp.comparison.sail)}`);
  assert.ok(Math.abs(fw - rv) / Math.min(fw, rv) > 0.02, "scenario must discriminate");
  assert.equal(cmp.comparison.sail.faster, expected);
  // non-loop is reported as such
  assert.equal(Router.compareLoopDirections({ stops: stops.slice(0, 3), field, boat, settings, land: null, startMs: T0 }).loop, false);
});

test("routeStops: dated legs try departure hours; both modes", () => {
  const stops = [{ name: "A", lat: 37, lon: 25, depart: "2026-04-20" }, { name: "B", lat: 37.3, lon: 25.3 }, { name: "C", lat: 37.6, lon: 25.0 }];
  const f = Router.makeUniformField((la, lo, t) => ({ tws: 6 + 6 * Math.max(0, Math.sin(((t - Date.UTC(2026, 3, 20)) / 3600e3 - 6) / 24 * 2 * Math.PI)), twd: 300 }));
  const r = Router.routeStops({ stops, field: f, boat, settings, land: null, mode: "both", tz: "Europe/Athens", departHours: [6, 8, 10, 12], startMs: Date.UTC(2026, 3, 19) });
  assert.ok(r.ok);
  assert.equal(r.sail.legs[0].tried.length, 4);
  assert.equal(r.sail.legs[1].tried.length, 1);
  assert.equal(r.sail.legs[0].tried[0].departMs, Date.UTC(2026, 3, 20, 3, 0), "06:00 EEST = 03:00 UTC");
  const bestMin = Math.min(...r.sail.legs[0].tried.map(t => t.durationMin));
  assert.equal(r.sail.legs[0].route.durationMin, bestMin);
  assert.equal(r.sail.legs[1].departMs, r.sail.legs[0].arriveMs);
  assert.ok(r.motor.totals.durationMin <= r.sail.totals.durationMin + 1e-6);
});

// ---- 8 real coastline, uniform N 15 -------------------------------------------------------------------------------
const spots = area.spots, A = spots[0], B = spots[spots.length - 1];
const coast = loadCoast();
const land = Router.makeLandMask(coast, R.land_clearance_nm, 0.005);
function assertSeaClear(track, from, to) {
  const allow = { allowNear: [from, to] };
  for (let i = 0; i + 1 < track.length; i++)
    assert.ok(land.segmentClear(track[i], track[i + 1], allow), `segment ${i} crosses land/clearance at ${track[i].lat},${track[i].lon}`);
  track.forEach(p => assert.ok(land.isSea(p.lat, p.lon)));
}
test("8 real coastline, uniform N 15 kn: first spot -> last spot", () => {
  const from = { lat: A.lat, lon: A.lon }, to = { lat: B.lat, lon: B.lon };
  const t = Date.now();
  const r = Router.route({ from, to, departMs: T0, field: uniform(15, 0), boat: realBoat, settings, land, mode: "sail" });
  const ms = Date.now() - t;
  assert.ok(r.ok, r.reason);
  assertSeaClear(r.track, from, to);
  assert.ok(r.durationMin / 60 > 15 && r.durationMin / 60 < 45, "hours " + r.durationMin / 60);
  assert.ok(ms < 5000, ms + " ms");
  console.log(`# TEST8 ${A.short}->${B.short}: ${(r.durationMin / 60).toFixed(1)} h, ${r.distanceNm.toFixed(0)} nm, ${r.tacks} tacks, motor ${(r.motorMin / 60).toFixed(1)} h, ${ms} ms`);
});

// ---- 9/10 real forecast fixture ---------------------------------------------------------------------------------
const grid = latestFixture();
test("9+10 real short-term forecast: first spot -> last spot, both modes", { skip: !grid && "no fixture" }, () => {
  const field = Router.makeGridField(grid);
  const from = { lat: A.lat, lon: A.lon }, to = { lat: B.lat, lon: B.lon };
  const dep = field.tStartMs + 6 * 3600e3;
  ["sail", "motor"].forEach(mode => {
    const t = Date.now();
    const r = Router.route({ from, to, departMs: dep, field, boat: realBoat, settings, land, mode });
    const ms = Date.now() - t;
    assert.ok(r.ok, mode + ": " + r.reason);
    assertSeaClear(r.track, from, to);
    r.track.forEach(p => {
      const c = field(p.lat, p.lon, p.tMs);
      near(p.tws, c.tws, 1e-9, "tws"); near(p.twd, c.twd, 1e-9, "twd");
    });
    assert.ok(ms < 5000, mode + " took " + ms + " ms");
    console.log(`# TEST9 ${mode}: ${(r.durationMin / 60).toFixed(1)} h, ${r.distanceNm.toFixed(0)} nm, ${r.tacks} tacks, motor ${(r.motorMin / 60).toFixed(1)} h, overLimits ${r.overLimits.map(o => o.kind + ">" + o.limit).join(",") || "none"}, ${ms} ms (depart ${new Date(dep).toISOString()})`);
  });
});

test("shiftStopDates moves a dated schedule as a block", () => {
  const st = [{ name: "A", depart: "2027-04-16" }, { name: "B", depart: "2027-04-17" }, { name: "C" }, { name: "D", depart: "2027-04-20" }, { name: "E" }];
  const s = Router.shiftStopDates(st, "2026-12-22");
  assert.deepEqual(s.map(x => x.depart), ["2026-12-22", "2026-12-23", undefined, "2026-12-26", undefined]);
  assert.equal(st[0].depart, "2027-04-16", "input not mutated");
  // undated first stop: only the first stop gets the date
  assert.deepEqual(Router.shiftStopDates([{ name: "A" }, { name: "B", depart: "2027-04-17" }], "2026-12-22").map(x => x.depart), ["2026-12-22", "2027-04-17"]);
  // across a month end
  assert.deepEqual(Router.shiftStopDates([{ depart: "2027-04-16" }, { depart: "2027-04-18" }], "2026-12-30").map(x => x.depart), ["2026-12-30", "2027-01-01"]);
});

// ---- isochrones + GPX ----------------------------------------------------------------------------------------
test("isochrones: every 3 h by default, ordered by bearing, thinned, option respected", () => {
  const from = { lat: 37, lon: 25 }, to = { lat: 37.8, lon: 25.4 };
  const run = extra => Router.route(Object.assign({ from, to, departMs: T0, field: uniform(12, 300), boat, settings, land: null, mode: "sail" }, extra));
  const r = run({});
  assert.ok(r.ok, r.reason);
  assert.ok(r.isochrones.length >= 2, "has fronts");
  r.isochrones.forEach((f, i) => {
    near((f.tMs - T0) / 3600000, 3 * (i + 1), 1e-9, "front time");
    assert.ok(f.points.length >= 2 && f.points.length <= 90, "points " + f.points.length);
    f.points.forEach(p => { assert.equal(p.length, 2); assert.ok(Number.isFinite(p[0]) && Number.isFinite(p[1])); });
    // ordered by bearing around the start: signed bearing offset from the start->destination line is monotone
    const base = Router.bearing(from.lat, from.lon, to.lat, to.lon);
    const off = f.points.map(p => (((Router.bearing(from.lat, from.lon, p[0], p[1]) - base) % 360) + 540) % 360);
    for (let k = 1; k < off.length; k++) assert.ok(off[k] >= off[k - 1] - 1e-6, "bearing order");
  });
  assert.ok(r.isochrones.every(f => f.tMs < r.arriveMs));
  assert.equal(run({ isochroneEveryH: 0 }).isochrones.length, 0);
  const h1 = run({ isochroneEveryH: 1 });
  assert.ok(h1.isochrones.length > r.isochrones.length);
  assert.ok(run({ isochroneMaxPoints: 5 }).isochrones.every(f => f.points.length <= 5));
});

// minimal well-formedness check: balanced tags, quoted attributes, no raw '&' / '<' in text
function assertWellFormed(xml) {
  const body = xml.replace(/^<\?xml[^>]*\?>\s*/, "");
  const re = /<(\/?)([A-Za-z][\w:-]*)((?:\s+[\w:-]+="[^"<&]*")*)\s*(\/?)>|([^<]+)/g;
  const stack = []; let m, pos = 0, roots = 0;
  while ((m = re.exec(body))) {
    assert.equal(m.index, pos, "unparsable markup at " + pos + ": " + body.slice(pos, pos + 40));
    pos = re.lastIndex;
    if (m[5] != null) { assert.ok(!/&(?!(amp|lt|gt|quot|apos);)/.test(m[5]), "raw & in text: " + m[5]); assert.ok(stack.length || !m[5].trim(), "text outside root"); continue; }
    if (m[1]) { assert.equal(stack.pop(), m[2], "closing tag " + m[2]); } else if (!m[4]) { if (!stack.length) roots++; stack.push(m[2]); }
  }
  assert.equal(pos, body.length); assert.equal(stack.length, 0, "unclosed"); assert.equal(roots, 1);
}
const count = (s, re) => (s.match(re) || []).length;

test("toGpx: well-formed GPX 1.1, one rte per leg, hourly points, track, times", () => {
  const stops = [{ name: "A", lat: 37, lon: 25 }, { name: "B", lat: 37.4, lon: 25.3 }, { name: "C", lat: 37.9, lon: 25.2 }];
  const rs = Router.routeStops({ stops, field: uniform(12, 300), boat, settings, land: null, mode: "both", departHours: [6], startMs: T0 });
  assert.ok(rs.ok);
  ["sail", "motor"].forEach(mode => {
    const g = Router.toGpx(rs, { mode, name: "Test trip" });
    assertWellFormed(g);
    assert.match(g, /^<\?xml version="1.0" encoding="UTF-8"\?>\n<gpx version="1.1" /);
    assert.ok(g.includes('xmlns="http://www.topografix.com/GPX/1/1"'));
    const legs = rs[mode].legs;
    assert.equal(count(g, /<rte>/g), 2);
    assert.equal(count(g, /<trk>/g), 1);
    const expectRte = legs.reduce((n, l) => { const tr = l.route.track, t0 = tr[0].tMs; return n + tr.filter((p, i) => i === 0 || i === tr.length - 1 || (p.tMs - t0) % 3600000 === 0).length; }, 0);
    assert.equal(count(g, /<rtept /g), expectRte);
    const trkN = legs.reduce((n, l) => n + l.route.track.length, 0) - (legs.length - 1);
    assert.equal(count(g, /<trkpt /g), trkN, "track joins legs without a duplicate point");
    assert.ok(g.includes("<name>Leg 1: A -&gt; B</name>") && g.includes("<name>Leg 2: B -&gt; C</name>"));
    assert.ok(g.includes("<time>" + new Date(legs[0].route.track[0].tMs).toISOString() + "</time>"));
    const times = [...g.matchAll(/<rtept [^>]*><time>([^<]+)<\/time>/g)].map(x => x[1]);
    times.forEach(t => assert.match(t, /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z$/));
    assert.match(g, /<desc>HDG \d{3}\u00b0, TWS 12 kn, TWA \d+\u00b0 (port|stbd), [A-Za-z -]+, [\d.]+ kn, (sail|motor)<\/desc>/);
    assert.ok(g.includes("<desc>Arrival</desc>"));
  });
  // single-mode result and a bare route() result also work
  assert.ok(Router.toGpx(rs.sail, {}).includes("<rte>"));
  const one = Router.route({ from: stops[0], to: stops[1], departMs: T0, field: uniform(12, 300), boat, settings, land: null });
  const g1 = Router.toGpx(one, { name: "x", from: stops[0], to: stops[1] });
  assertWellFormed(g1); assert.equal(count(g1, /<rte>/g), 1);
});

test("toGpx escapes & < > \" ' in names; failed legs are skipped", () => {
  const nasty = `Tom & Jerry's <"Bay">`;
  const stops = [{ name: nasty, lat: 37, lon: 25 }, { name: "B</name><x>", lat: 37.3, lon: 25.2 }];
  const rs = Router.routeStops({ stops, field: uniform(12, 300), boat, settings, land: null, mode: "sail", departHours: [6], startMs: T0 });
  const g = Router.toGpx(rs, { name: nasty });
  assertWellFormed(g);
  assert.ok(g.includes("Tom &amp; Jerry&apos;s &lt;&quot;Bay&quot;&gt;"));
  assert.ok(!g.includes("<x>"));
  const bad = { mode: "sail", legs: [{ from: stops[0], to: stops[1], route: { ok: false, track: [] } }] };
  const gb = Router.toGpx(bad, {});
  assertWellFormed(gb); assert.equal(count(gb, /<rte>/g), 0); assert.equal(count(gb, /<trk>/g), 0);
});

test("land mask: outside the coastline bbox counts as land (routes stay on the map)", () => {
  const coast = { bbox: [24.0, 36.0, 25.0, 37.0], land: [] };
  const lm = Router.makeLandMask(coast, 0.5);
  assert.equal(lm.isSea(36.5, 24.5), true, "inside, no land");
  assert.equal(lm.isSea(37.5, 24.5), false, "north of the bbox");
  assert.equal(lm.isSea(36.5, 26.0), false, "east of the bbox");
  assert.equal(lm.segmentClear({ lat: 36.5, lon: 24.5 }, { lat: 36.5, lon: 25.5 }), false, "segment leaving the map");
});
