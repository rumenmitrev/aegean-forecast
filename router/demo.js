// node router/demo.js  -> router/out/demo_route.geojson (test-9 scenario, both modes)
const fs = require("fs"), path = require("path");
const { Router, loadArea, loadCoast, latestFixture } = require("./common.js");
const area = loadArea(), R = area.routing, grid = latestFixture();
if (!grid) throw new Error("no fixture: run python3 router/fetch_grid_fixture.py");
const field = Router.makeGridField(grid), land = Router.makeLandMask(loadCoast(), R.land_clearance_nm, 0.005);
const stops = Router.stopsFromArea(area), from = stops[0], to = stops[stops.length - 1];
const dep = field.tStartMs + 6 * 3600e3, feats = [];
["sail", "motor"].forEach(mode => {
  const r = Router.route({ from, to, departMs: dep, field, boat: R.boat, settings: R, land, mode });
  if (!r.ok) return console.log(mode, "no route:", r.reason);
  console.log(`${mode}: ${(r.durationMin / 60).toFixed(1)} h, ${r.distanceNm.toFixed(0)} nm, ${r.tacks} tacks, motor ${(r.motorMin / 60).toFixed(1)} h`);
  feats.push({ type: "Feature", properties: { mode, durationH: r.durationMin / 60, distanceNm: r.distanceNm, tacks: r.tacks, motorH: r.motorMin / 60 },
    geometry: { type: "LineString", coordinates: r.track.map(p => [p.lon, p.lat]) } });
});
[from, to].forEach((p, i) => feats.push({ type: "Feature", properties: { name: p.name, role: i ? "end" : "start" }, geometry: { type: "Point", coordinates: [p.lon, p.lat] } }));
fs.mkdirSync(path.join(__dirname, "out"), { recursive: true });
fs.writeFileSync(path.join(__dirname, "out", "demo_route.geojson"), JSON.stringify({ type: "FeatureCollection", features: feats }));
console.log("wrote router/out/demo_route.geojson");
