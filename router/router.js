/*
 * Sailing weather router -- plain script, no imports, no dependencies.
 * Defines one global `Router` (also module.exports under Node).
 *
 * API
 * ---
 * Router.pointOfSail(twa)            -> "Close-hauled" (<40) | "Close reach" (<70) | "Beam reach" (<110)
 *                                       | "Broad reach" (<150) | "Run"   (same thresholds/labels as the dashboard)
 * Router.polarSpeed(boat, twa, tws)  -> knots. Bilinear in the polar table, twa symmetric 0-180, 0 below the
 *                                       first twa row (no-go zone), tws below the first column scaled linearly
 *                                       to 0 kn at 0 kn, above the last column clamped; x boat.polar_efficiency.
 * Router.makeGridField(grid)         -> field(lat, lon, tMs) -> {tws, twd, gust, hs} | null (outside the time
 *                                       range). grid = {lats:[asc], lons:[asc], times:[ISO UTC], tws:[t][i][j] kn,
 *                                       twd:[t][i][j] deg FROM, gust?, hs? (m)}. Bilinear space, linear time,
 *                                       direction via u/v components, clamped at the spatial edges, null cells are
 *                                       skipped (hs/gust null when all four corners are null).
 *                                       field.tStartMs / field.tEndMs give the covered time range.
 * Router.makeUniformField(fn)        -> field from fn(lat, lon, tMs) -> {tws, twd, gust?, hs?} (tests).
 * Router.makeLandMask(coast, clearanceNm, cellDeg=0.005)
 *                                    -> {isSea(lat,lon), isClear(lat,lon), segmentClear(a, b, {allowNear:[pts],
 *                                       radiusNm}), ...}. coast = {bbox:[minLon,minLat,maxLon,maxLat],
 *                                       land:[polygon=[ring=[[lon,lat],...],...],...]}. Points outside the bbox
 *                                       (+0.02 deg) count as land: routes stay on the map. Points are {lat, lon} (or [lat, lon] for allowNear).
 *                                       Land never passes. Clearance-band cells pass only within radiusNm
 *                                       (default 2 nm) of an allowNear point (the harbours).
 * Router.route({from, to, departMs, field, boat, settings, land, mode})
 *     from/to {lat, lon}; mode "sail" | "motor" (motor = sail, engine on when sail < motor_when_sail_below_kn);
 *     boat = routing.boat; settings = routing (limits, land_clearance_nm, waypoint_radius_nm, time_step_min,
 *     heading_step_deg; optional max_hours=72, sectors=180); land may be null (open sea).
 *     -> {ok, reason?, mode, durationMin, distanceNm, motorMin, tacks, departMs, arriveMs,
 *         track:[{tMs, lat, lon, heading, tws, twd, gust, hs, twa, side, pointOfSail, speed, mode, overLimits}],
 *         overLimits:[{kind:"wind"|"gust"|"waves", limit, max, minutes, firstTMs}],
 *         isochrones:[{tMs, points:[[lat, lon], ...]}]}
 *     A track point carries the conditions at the point and the heading/speed/mode of the segment LEAVING it.
 *     isochrones = the pruned fronts every `isochroneEveryH` hours (option, default 3; 0 = none), each ordered
 *     by bearing around the start so it draws as a polyline, thinned to <= `isochroneMaxPoints` (default 90)
 *     points and rounded to 1e-4 deg (~10 m). Typical size: ~10 fronts x ~60 points per leg and mode.
 * Router.routeStops({stops, field, boat, settings, land, mode, departHours:[6,8,10,12], tz, startMs})
 *     stops [{name, lat, lon, depart?}] (depart = "YYYY-MM-DD" local date -> every departHours hour is tried and
 *     the fastest kept; or a full ISO datetime -> exactly that). tz = hours offset or IANA name (default UTC).
 *     Legs without a date start when the previous leg arrives (first one: startMs, else field start).
 *     mode "sail"|"motor" -> {ok, mode, legs:[{index, from, to, departMs, arriveMs, tried:[...], route}], totals}
 *     mode "both" -> {mode:"both", ok, sail:<as above>, motor:<as above>}
 * Router.compareLoopDirections(opts as routeStops)
 *     when last stop == first (<0.1 nm) also routes the reversed intermediate order (dates stay positional)
 *     -> {loop, reversible, forward, reverse, comparison:{[mode]:{faster:"forward"|"reverse"|"equal",
 *         forwardMin, reverseMin, deltaMin}}}
 * Router.toGpx(result, {mode, name})
 *                                    -> GPX 1.1 string. result = a routeStops() result (single mode, or the "both"
 *                                       one: `mode` "sail"|"motor" picks the side, default "sail") or a single
 *                                       route() result. One <rte> per leg (a point at every whole hour of the leg
 *                                       plus start and end; <time> UTC, <desc> = heading/TWS/TWA/point of sail/mode)
 *                                       and one <trk> with the full track. All text is XML-escaped.
 * Router.stopsFromArea(area)         -> area.routing.stops, else first spot -> last spot.
 * Router.shiftStopDates(stops, date) -> same stops, schedule moved so stop 0 departs on `date`
 *                                       (other dated legs keep their day offsets).
 * Router.dist(aLat,aLon,bLat,bLon) (nm, local equirectangular), Router.bearing(...).
 */
var Router = (function () {
  "use strict";
  var D2R = Math.PI / 180, R2D = 180 / Math.PI;

  // ---- geometry (flat-earth, cos(mid-lat) scaling: accurate to <0.2% at these scales) ------------------
  function dist(la1, lo1, la2, lo2) {
    var dy = (la2 - la1) * 60, dx = (lo2 - lo1) * 60 * Math.cos((la1 + la2) * 0.5 * D2R);
    return Math.sqrt(dx * dx + dy * dy);
  }
  function bearing(la1, lo1, la2, lo2) {
    var dy = la2 - la1, dx = (lo2 - lo1) * Math.cos((la1 + la2) * 0.5 * D2R);
    return (Math.atan2(dx, dy) * R2D + 360) % 360;
  }
  function moveTo(lat, lon, hdg, dNm) {
    var h = hdg * D2R, dlat = dNm * Math.cos(h) / 60;
    var lat2 = lat + dlat;
    return { lat: lat2, lon: lon + dNm * Math.sin(h) / (60 * Math.cos((lat + lat2) * 0.5 * D2R)) };
  }
  function angDiff(a, b) { var d = Math.abs(((a - b) % 360 + 360) % 360); return d > 180 ? 360 - d : d; }

  function pointOfSail(a) {
    if (a < 40) return "Close-hauled";
    if (a < 70) return "Close reach";
    if (a < 110) return "Beam reach";
    if (a < 150) return "Broad reach";
    return "Run";
  }

  // ---- polar --------------------------------------------------------------------------------------------
  function bracket(arr, x) { // -> [i0, i1, frac]
    var n = arr.length;
    if (x <= arr[0]) return [0, 0, 0];
    if (x >= arr[n - 1]) return [n - 1, n - 1, 0];
    var i = 0;
    while (arr[i + 1] < x) i++;
    return [i, i + 1, (x - arr[i]) / (arr[i + 1] - arr[i])];
  }
  function polarSpeed(boat, twa, tws) {
    var p = boat.polar, eff = boat.polar_efficiency == null ? 1 : boat.polar_efficiency;
    twa = Math.abs(twa) % 360; if (twa > 180) twa = 360 - twa;
    if (!(tws > 0) || twa < p.twa[0]) return 0;
    var a = bracket(p.twa, twa), w = bracket(p.tws, tws), S = p.speed;
    var v = (S[a[0]][w[0]] * (1 - w[2]) + S[a[0]][w[1]] * w[2]) * (1 - a[2]) +
            (S[a[1]][w[0]] * (1 - w[2]) + S[a[1]][w[1]] * w[2]) * a[2];
    if (tws < p.tws[0]) v = v * tws / p.tws[0]; // bracket clamped to col 0 -> scale down to 0 kn
    return v * eff;
  }

  // ---- wind/sea fields ----------------------------------------------------------------------------------
  function parseUtc(s) {
    if (typeof s === "number") return s;
    return Date.parse(/(Z|[+-]\d\d:?\d\d)$/.test(s) ? s : s + "Z");
  }
  function makeUniformField(fn) {
    var f = function (lat, lon, t) {
      var c = fn(lat, lon, t); if (!c) return null;
      return { tws: c.tws, twd: c.twd, gust: c.gust == null ? c.tws : c.gust, hs: c.hs == null ? 0 : c.hs };
    };
    f.tStartMs = -Infinity; f.tEndMs = Infinity;
    return f;
  }
  function makeGridField(g) {
    var times = g.times.map(parseUtc), nt = times.length, lats = g.lats, lons = g.lons;
    var f = function (lat, lon, t) {
      if (t < times[0] || t > times[nt - 1]) return null;
      var k0 = 0, k1 = 0, ft = 0;
      if (nt > 1) {
        var lo = 0, hi = nt - 1;
        while (hi - lo > 1) { var m = (lo + hi) >> 1; if (times[m] <= t) lo = m; else hi = m; }
        k0 = lo; k1 = hi; ft = (t - times[lo]) / (times[hi] - times[lo]);
      }
      var ib = bracket(lats, lat), jb = bracket(lons, lon);
      var sw = 0, ss = 0, fx = 0, fy = 0, gs = 0, gw = 0, hh = 0, hw = 0;
      for (var a = 0; a < 2; a++) {
        var wt = a ? ft : 1 - ft; if (wt <= 0) continue;
        var k = a ? k1 : k0;
        for (var b = 0; b < 2; b++) {
          var wi = b ? ib[2] : 1 - ib[2]; if (wi <= 0) continue;
          var i = b ? ib[1] : ib[0];
          for (var c = 0; c < 2; c++) {
            var wj = c ? jb[2] : 1 - jb[2]; if (wj <= 0) continue;
            var j = c ? jb[1] : jb[0], w = wt * wi * wj;
            var s = g.tws[k][i][j], d = g.twd[k][i][j];
            if (s != null && d != null) {
              sw += w; ss += w * s;
              fx += w * s * Math.sin(d * D2R); fy += w * s * Math.cos(d * D2R);
            }
            if (g.gust) { var gv = g.gust[k][i][j]; if (gv != null) { gw += w; gs += w * gv; } }
            if (g.hs) { var hv = g.hs[k][i][j]; if (hv != null) { hw += w; hh += w * hv; } }
          }
        }
      }
      if (sw <= 0) return null;
      var tws = ss / sw;
      var twd = (Math.atan2(fx, fy) * R2D + 360) % 360;
      return { tws: tws, twd: twd, gust: gw > 0 ? gs / gw : tws, hs: hw > 0 ? hh / hw : null };
    };
    f.tStartMs = times[0]; f.tEndMs = times[nt - 1];
    return f;
  }

  // ---- land mask ----------------------------------------------------------------------------------------
  // cell values: 0 clear sea, 1 sea inside the clearance band, 2 land.
  function makeLandMask(coast, clearanceNm, cellDeg) {
    cellDeg = cellDeg || 0.005; clearanceNm = clearanceNm || 0;
    var b = coast.bbox, pad = 0.02;
    var minLon = b[0] - pad, minLat = b[1] - pad;
    var nx = Math.ceil((b[2] + pad - minLon) / cellDeg), ny = Math.ceil((b[3] + pad - minLat) / cellDeg);
    var m = new Uint8Array(nx * ny);
    function mark(x, y) {
      var ix = Math.floor((x - minLon) / cellDeg), iy = Math.floor((y - minLat) / cellDeg);
      if (ix >= 0 && ix < nx && iy >= 0 && iy < ny) m[iy * nx + ix] = 2;
    }
    (coast.land || []).forEach(function (poly) {
      var rows = {};
      poly.forEach(function (ring) {
        var n = ring.length;
        for (var e = 0; e < n; e++) {
          var p = ring[e], q = ring[(e + 1) % n];
          var x0 = p[0], y0 = p[1], x1 = q[0], y1 = q[1];
          var st = Math.ceil(Math.max(Math.abs(x1 - x0), Math.abs(y1 - y0)) / (cellDeg * 0.5));
          if (st < 1) st = 1;
          for (var s = 0; s <= st; s++) mark(x0 + (x1 - x0) * s / st, y0 + (y1 - y0) * s / st);
          if (y0 === y1) continue;
          var ya = Math.min(y0, y1), yb = Math.max(y0, y1);
          var r0 = Math.ceil((ya - minLat) / cellDeg - 0.5), r1 = Math.ceil((yb - minLat) / cellDeg - 0.5) - 1;
          for (var r = r0; r <= r1; r++) {
            if (r < 0 || r >= ny) continue;
            var yc = minLat + (r + 0.5) * cellDeg;
            var x = x0 + (x1 - x0) * (yc - y0) / (y1 - y0);
            (rows[r] || (rows[r] = [])).push(x);
          }
        }
      });
      for (var key in rows) {
        var xs = rows[key].sort(function (u, v) { return u - v; }), r = +key;
        for (var k = 0; k + 1 < xs.length; k += 2) {
          var c0 = Math.max(0, Math.ceil((xs[k] - minLon) / cellDeg - 0.5));
          var c1 = Math.min(nx - 1, Math.ceil((xs[k + 1] - minLon) / cellDeg - 0.5) - 1);
          for (var c = c0; c <= c1; c++) m[r * nx + c] = 2;
        }
      }
    });
    if (clearanceNm > 0) {
      var midLat = (b[1] + b[3]) / 2;
      var ry = clearanceNm / 60 / cellDeg + 0.5, rx = clearanceNm / (60 * Math.cos(midLat * D2R)) / cellDeg + 0.5;
      var ryi = Math.ceil(ry), rxi = Math.ceil(rx);
      for (var y = 0; y < ny; y++) for (var x = 0; x < nx; x++) {
        if (m[y * nx + x] !== 2) continue;
        var edge = x === 0 || y === 0 || x === nx - 1 || y === ny - 1 ||
          m[y * nx + x - 1] !== 2 || m[y * nx + x + 1] !== 2 || m[(y - 1) * nx + x] !== 2 || m[(y + 1) * nx + x] !== 2;
        if (!edge) continue;
        for (var dy = -ryi; dy <= ryi; dy++) {
          var yy = y + dy; if (yy < 0 || yy >= ny) continue;
          for (var dx = -rxi; dx <= rxi; dx++) {
            var xx = x + dx; if (xx < 0 || xx >= nx) continue;
            if ((dx / rx) * (dx / rx) + (dy / ry) * (dy / ry) <= 1 && m[yy * nx + xx] === 0) m[yy * nx + xx] = 1;
          }
        }
      }
    }
    function val(lat, lon) {
      var ix = Math.floor((lon - minLon) / cellDeg), iy = Math.floor((lat - minLat) / cellDeg);
      // Outside the coastline's bbox nothing is known (no coastline, and the wind grid covers the
      // same box): treat it as land, so a route or an isochrone front never leaves the map -- the
      // real coast beyond it (e.g. the Turkish mainland) would otherwise count as open sea.
      if (ix < 0 || ix >= nx || iy < 0 || iy >= ny) return 2;
      return m[iy * nx + ix];
    }
    function pt(p) { return Array.isArray(p) ? { lat: p[0], lon: p[1] } : p; }
    function segmentClear(a, b2, opts) {
      var dlat = b2.lat - a.lat, dlon = b2.lon - a.lon;
      var n = Math.ceil(Math.max(Math.abs(dlat), Math.abs(dlon)) / (cellDeg * 0.5));
      if (n < 1) n = 1;
      var allow = opts && opts.allowNear ? opts.allowNear.map(pt) : null;
      var rad = opts && opts.radiusNm != null ? opts.radiusNm : 2;
      for (var i = 0; i <= n; i++) {
        var lat = a.lat + dlat * i / n, lon = a.lon + dlon * i / n, v = val(lat, lon);
        if (v === 0) continue;
        if (v === 2 || !allow) return false;
        var ok = false;
        for (var k = 0; k < allow.length; k++) if (dist(lat, lon, allow[k].lat, allow[k].lon) <= rad) { ok = true; break; }
        if (!ok) return false;
      }
      return true;
    }
    return {
      cellDeg: cellDeg, clearanceNm: clearanceNm, nx: nx, ny: ny, cells: m,
      isSea: function (lat, lon) { return val(lat, lon) !== 2; },
      isClear: function (lat, lon) { return val(lat, lon) === 0; },
      segmentClear: segmentClear
    };
  }

  // ---- single-leg isochrone router ----------------------------------------------------------------------
  function route(o) {
    var boat = o.boat, S = o.settings || {}, land = o.land, field = o.field, mode = o.mode || "sail";
    var step = S.time_step_min || 30, hstep = S.heading_step_deg || 5, rad = S.waypoint_radius_nm || 1;
    var pen = boat.manoeuvre_penalty_min || 0, limits = S.limits || {};
    var maxSteps = Math.ceil((S.max_hours || 72) * 60 / step), nsec = S.sectors || 180;
    var motorKn = boat.motor_speed_kn || 0, motorBelow = boat.motor_when_sail_below_kn || 0;
    var wp = boat.wave_penalty || { upwind_twa_max: 0, per_m_hs: 0 };
    var from = { lat: o.from.lat, lon: o.from.lon }, to = { lat: o.to.lat, lon: o.to.lon };
    var departMs = o.departMs, stepMs = step * 60000;
    function fail(reason) { return { ok: false, reason: reason, mode: mode, track: [], overLimits: [] }; }
    if (land && !land.isSea(from.lat, from.lon)) return fail("start point is on land");
    if (land && !land.isSea(to.lat, to.lon)) return fail("destination is on land");
    var allow = { allowNear: [from, to] };
    var clear = land ? function (a, b) { return land.segmentClear(a, b, allow); } : function () { return true; };

    var vmax = 0;
    boat.polar.speed.forEach(function (r) { r.forEach(function (v) { if (v > vmax) vmax = v; }); });
    vmax = Math.max(vmax * (boat.polar_efficiency == null ? 1 : boat.polar_efficiency), motorKn);
    var reach = vmax * step / 60;

    function boatSpeed(c, hdg) {
      var twa = angDiff(c.twd, hdg);
      var side = ((c.twd - hdg + 360) % 360) < 180 ? "P" : "S";
      var wf = twa < wp.upwind_twa_max ? Math.max(0, 1 - wp.per_m_hs * (c.hs || 0)) : 1;
      var s = polarSpeed(boat, twa, c.tws) * wf, md = "sail";
      if (mode === "motor" && s < motorBelow) {
        var ms = motorKn * wf;
        if (ms > s) { s = ms; md = "motor"; }
      }
      return { speed: s, mode: md, twa: twa, side: side };
    }

    var root = { lat: from.lat, lon: from.lon, t: departMs, parent: null, side: null, tackMin: 0 };
    // Pruning: per angular sector around the start->destination bearing keep the point FURTHEST FROM THE START.
    // (Measured alternative -- keep the point closest to the destination -- was slower on 4 of 14 real routes,
    // up to +5 % at 180 sectors, and broke the "island in the way" test; see README/commit notes.) Because the
    // front can overshoot the destination this way, nodes within 3x reach also try a direct final run.
    var isoEvery = o.isochroneEveryH == null ? 3 : o.isochroneEveryH, isoMax = o.isochroneMaxPoints || 90, isochrones = [];
    var front = [root], baseBrg = bearing(from.lat, from.lon, to.lat, to.lon), secW = 360 / nsec;
    var done = null, sawField = false, bestFin = null;
    function direct(n0, c0, d0) {
      var hd = bearing(n0.lat, n0.lon, to.lat, to.lon), cur = n0, c = c0, rem = d0, nodes = [], guard = 0;
      while (guard++ < 12) {
        var bs = boatSpeed(c, hd);
        if (bs.speed <= 0) return null;
        var pm = bs.mode === "sail" && cur.side && bs.side !== cur.side ? pen : 0;
        var chunk = bs.speed * Math.max(0, step - pm) / 60, side = bs.mode === "sail" ? bs.side : cur.side;
        if (chunk >= rem) {
          var tmin = rem / bs.speed * 60 + pm;
          nodes.push({ lat: to.lat, lon: to.lon, t: cur.t + tmin * 60000, hdg: hd, speed: bs.speed, mode: bs.mode, side: side, pm: pm, tmin: tmin });
          return { arr: cur.t + tmin * 60000, nodes: nodes, from: n0 };
        }
        var q = moveTo(cur.lat, cur.lon, hd, chunk);
        cur = { lat: q.lat, lon: q.lon, t: cur.t + stepMs, hdg: hd, speed: bs.speed, mode: bs.mode, side: side, pm: pm, tmin: step };
        nodes.push(cur);
        rem -= chunk;
        c = field(cur.lat, cur.lon, cur.t);
        if (!c) return null;
      }
      return null;
    }

    for (var k = 0; k < maxSteps && !done; k++) {
      var best = new Array(nsec), cnt = 0;
      for (var fi = 0; fi < front.length; fi++) {
        var n = front[fi], c = field(n.lat, n.lon, n.t);
        if (!c) continue;
        sawField = true;
        var d = dist(n.lat, n.lon, to.lat, to.lon);
        // finish: direct final run to the destination (integrated in step-sized chunks, field re-read per chunk)
        if (d <= reach * 3 || d <= rad) {
          var fin = null;
          if (d < 1e-6) fin = { arr: n.t, nodes: [], from: n };
          else if (clear(n, to)) fin = direct(n, c, d);
          if (!fin && d <= rad) fin = { arr: n.t, nodes: [], from: n };
          if (fin && (!bestFin || fin.arr < bestFin.arr)) bestFin = fin;
        }
        var any = false;
        for (var h = 0; h < 360; h += hstep) {
          var b = boatSpeed(c, h);
          if (b.speed <= 0) continue;
          any = true;
          var p2 = b.mode === "sail" && n.side && b.side !== n.side ? pen : 0;
          var dnm = b.speed * Math.max(0, step - p2) / 60;
          if (dnm <= 0) continue;
          var q = moveTo(n.lat, n.lon, h, dnm);
          if (!clear(n, q)) continue;
          var sec = Math.floor((((bearing(from.lat, from.lon, q.lat, q.lon) - baseBrg) % 360 + 540) % 360) / secW) % nsec;
          var dd = dist(from.lat, from.lon, q.lat, q.lon);
          var cur = best[sec];
          if (!cur || dd > cur.dd) {
            if (!cur) cnt++;
            best[sec] = { lat: q.lat, lon: q.lon, t: n.t + stepMs, parent: n, hdg: h, speed: b.speed, mode: b.mode,
              side: b.mode === "sail" ? b.side : n.side, pm: p2, tmin: step, dd: dd };
          }
        }
        if (!any) { // calm / no-go everywhere: drift in place for one step
          var sec0 = Math.floor((((bearing(from.lat, from.lon, n.lat, n.lon) - baseBrg) % 360 + 540) % 360) / secW) % nsec;
          var dd0 = dist(from.lat, from.lon, n.lat, n.lon);
          if (!best[sec0] || dd0 > best[sec0].dd) best[sec0] = { lat: n.lat, lon: n.lon, t: n.t + stepMs, parent: n,
            hdg: n.hdg == null ? 0 : n.hdg, speed: 0, mode: "drift", side: n.side, pm: 0, tmin: step, dd: dd0 };
        }
      }
      if (bestFin && bestFin.arr <= root.t + (k + 1) * stepMs) { done = bestFin; break; }
      front = best.filter(Boolean);
      if (isoEvery > 0 && front.length && ((k + 1) * step) % (isoEvery * 60) === 0) {
        var keepEvery = Math.ceil(front.length / isoMax), ip = [];
        for (var q2 = 0; q2 < front.length; q2 += keepEvery) ip.push([Math.round(front[q2].lat * 1e4) / 1e4, Math.round(front[q2].lon * 1e4) / 1e4]);
        isochrones.push({ tMs: root.t + (k + 1) * stepMs, points: ip });
      }
      if (!front.length) return fail(sawField ? "no feasible route (blocked by land, or no usable wind with sail-only)"
        : "departure/route is outside the forecast time range");
    }
    if (!done) return fail(sawField ? "no arrival within " + (S.max_hours || 72) + " h" : "outside the forecast time range");

    // ---- back-trace ----
    var chain = [], nd = done.from;
    while (nd) { chain.unshift(nd); nd = nd.parent; }
    var prevN = done.from;
    done.nodes.forEach(function (x) { x.parent = prevN; prevN = x; });
    var pts = chain.concat(done.nodes);
    // leaving-segment info for point i comes from point i+1
    function seg(i) {
      var nx = pts[i + 1];
      if (!nx) return null;
      return { hdg: nx.hdg, speed: nx.speed, mode: nx.mode, pm: nx.pm, tmin: nx.tmin, d: dist(pts[i].lat, pts[i].lon, nx.lat, nx.lon) };
    }
    var track = [], distNm = 0, motorMin = 0, tacks = 0, ol = {};
    function addOver(kind, limit, val, mins, t) {
      var o2 = ol[kind] || (ol[kind] = { kind: kind, limit: limit, max: 0, minutes: 0, firstTMs: t });
      if (val > o2.max) o2.max = val; o2.minutes += mins;
    }
    for (var i = 0; i < pts.length; i++) {
      var pnt = pts[i], sg = seg(i), c2 = field(pnt.lat, pnt.lon, pnt.t) || { tws: 0, twd: 0, gust: 0, hs: null };
      var hdg = sg ? sg.hdg : (i > 0 ? seg(i - 1).hdg : bearing(from.lat, from.lon, to.lat, to.lon));
      var twa = angDiff(c2.twd, hdg), side = ((c2.twd - hdg + 360) % 360) < 180 ? "P" : "S";
      var over = [];
      var mins = sg ? sg.tmin : 0;
      if (limits.max_wind_kn && c2.tws > limits.max_wind_kn) { over.push("wind"); addOver("wind", limits.max_wind_kn, c2.tws, mins, pnt.t); }
      if (limits.max_gust_kn && c2.gust > limits.max_gust_kn) { over.push("gust"); addOver("gust", limits.max_gust_kn, c2.gust, mins, pnt.t); }
      if (limits.max_hs_m && c2.hs != null && c2.hs > limits.max_hs_m) { over.push("waves"); addOver("waves", limits.max_hs_m, c2.hs, mins, pnt.t); }
      if (sg) {
        distNm += sg.d;
        if (sg.mode === "motor") motorMin += sg.tmin;
        if (sg.pm > 0) tacks++;
      }
      track.push({ tMs: pnt.t, lat: pnt.lat, lon: pnt.lon, heading: hdg, tws: c2.tws, twd: c2.twd, gust: c2.gust, hs: c2.hs,
        twa: twa, side: side, pointOfSail: pointOfSail(twa), speed: sg ? sg.speed : 0, mode: sg ? sg.mode : "arrived",
        overLimits: over });
    }
    return { ok: true, mode: mode, durationMin: (done.arr - departMs) / 60000, distanceNm: distNm, motorMin: motorMin,
      tacks: tacks, departMs: departMs, arriveMs: done.arr, track: track, isochrones: isochrones,
      overLimits: Object.keys(ol).map(function (kk) { return ol[kk]; }) };
  }

  // ---- stops / multi-leg --------------------------------------------------------------------------------
  function tzOffsetMin(tz, ms) { // minutes east of UTC
    if (typeof tz === "number") return tz * 60;
    if (!tz || tz === "UTC") return 0;
    var f = new Intl.DateTimeFormat("en-US", { timeZone: tz, hourCycle: "h23", year: "numeric", month: "numeric",
      day: "numeric", hour: "numeric", minute: "numeric", second: "numeric" });
    var p = {}; f.formatToParts(new Date(ms)).forEach(function (x) { p[x.type] = +x.value; });
    return (Date.UTC(p.year, p.month - 1, p.day, p.hour, p.minute, p.second) - Math.floor(ms / 1000) * 1000) / 60000;
  }
  function localToMs(date, hour, tz) {
    var m = /^(\d{4})-(\d\d)-(\d\d)/.exec(date);
    var local = Date.UTC(+m[1], +m[2] - 1, +m[3], 0, 0, 0) + hour * 3600000, ms = local;
    for (var i = 0; i < 3; i++) ms = local - tzOffsetMin(tz, ms) * 60000;
    return ms;
  }
  function sumTotals(legs, firstDep) {
    var t = { durationMin: 0, distanceNm: 0, motorMin: 0, tacks: 0, elapsedMin: 0, ok: legs.length > 0 };
    legs.forEach(function (l) {
      if (!l.route || !l.route.ok) { t.ok = false; return; }
      t.durationMin += l.route.durationMin; t.distanceNm += l.route.distanceNm;
      t.motorMin += l.route.motorMin; t.tacks += l.route.tacks;
    });
    var last = legs[legs.length - 1];
    if (t.ok && last) t.elapsedMin = (last.arriveMs - firstDep) / 60000;
    return t;
  }
  function routeStopsMode(o, mode) {
    var stops = o.stops, hours = o.departHours || [6, 8, 10, 12], legs = [], prev = o.startMs;
    if (prev == null) prev = o.field.tStartMs;
    var firstDep = null;
    for (var i = 0; i + 1 < stops.length; i++) {
      var a = stops[i], b = stops[i + 1], tried = [], best = null, cands = [];
      var base = { from: a, to: b, field: o.field, boat: o.boat, settings: o.settings, land: o.land, mode: mode };
      if (a.depart && /^\d{4}-\d\d-\d\d$/.test(a.depart)) {
        hours.forEach(function (h) { cands.push({ ms: localToMs(a.depart, h, o.tz), label: h }); });
        var later = cands.filter(function (c) { return c.ms >= prev; });
        if (later.length) cands = later; else cands = [{ ms: prev, label: "after previous leg" }];
      } else if (a.depart) cands = [{ ms: parseUtc(a.depart) - (/(Z|[+-]\d\d:?\d\d)$/.test(a.depart) ? 0 : tzOffsetMin(o.tz, parseUtc(a.depart)) * 60000), label: "fixed" }];
      else cands = [{ ms: prev, label: "on arrival" }];
      cands.forEach(function (c) {
        var r = route(Object.assign({}, base, { departMs: c.ms }));
        tried.push({ departHour: c.label, departMs: c.ms, ok: r.ok, durationMin: r.ok ? r.durationMin : null, reason: r.reason });
        if (r.ok && (!best || r.durationMin < best.durationMin)) best = r;
      });
      var leg = { index: i, from: a, to: b, tried: tried, route: best || { ok: false, reason: (tried[0] && tried[0].reason) || "no route", track: [], overLimits: [] } };
      if (best) { leg.departMs = best.departMs; leg.arriveMs = best.arriveMs; prev = best.arriveMs; if (firstDep == null) firstDep = best.departMs; }
      legs.push(leg);
      if (!best) break;
    }
    var out = { mode: mode, legs: legs, totals: sumTotals(legs, firstDep) };
    out.ok = out.totals.ok && legs.length === stops.length - 1;
    return out;
  }
  function routeStops(o) {
    if (!o.stops || o.stops.length < 2) throw new Error("routeStops needs at least 2 stops");
    if ((o.mode || "sail") === "both") {
      var s = routeStopsMode(o, "sail"), m = routeStopsMode(o, "motor");
      return { mode: "both", ok: s.ok && m.ok, sail: s, motor: m };
    }
    return routeStopsMode(o, o.mode || "sail");
  }
  function compareLoopDirections(o) {
    var st = o.stops, n = st.length;
    var loop = n >= 3 && dist(st[0].lat, st[0].lon, st[n - 1].lat, st[n - 1].lon) < 0.1;
    var fwd = routeStops(o);
    if (!loop) return { loop: false, reversible: false, forward: fwd };
    var mid = st.slice(1, n - 1).reverse();
    var rev = [st[0]].concat(mid, [st[n - 1]]).map(function (s, i) { // dates stay positional
      return Object.assign({}, s, { depart: st[i].depart });
    });
    if (n - 2 < 2) return { loop: true, reversible: false, forward: fwd };
    var rv = routeStops(Object.assign({}, o, { stops: rev }));
    var cmp = {};
    (o.mode === "both" ? ["sail", "motor"] : [o.mode || "sail"]).forEach(function (md) {
      var f = o.mode === "both" ? fwd[md] : fwd, r = o.mode === "both" ? rv[md] : rv;
      if (!f.ok || !r.ok) { cmp[md] = { faster: null, reason: "one direction has no route" }; return; }
      var fm = f.totals.durationMin, rm = r.totals.durationMin;
      cmp[md] = { faster: Math.abs(fm - rm) < 1 ? "equal" : fm < rm ? "forward" : "reverse", forwardMin: fm, reverseMin: rm, deltaMin: rm - fm };
    });
    return { loop: true, reversible: true, forward: fwd, reverse: rv, reverseStops: rev, comparison: cmp };
  }
  // ---- GPX export ---------------------------------------------------------------------------------------
  function xmlEsc(v) {
    return String(v == null ? "" : v).replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f]/g, "")
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&apos;");
  }
  function toGpx(result, opts) {
    opts = opts || {};
    var mode = opts.mode || "sail", r = result;
    if (r && r.mode === "both") r = r[mode];
    var legs = r && r.legs ? r.legs : (r && r.track ? [{ from: opts.from, to: opts.to, route: r }] : []);
    legs = legs.filter(function (l) { return l.route && l.route.ok && l.route.track && l.route.track.length; });
    var iso = function (ms) { return new Date(ms).toISOString(); };
    var fx = function (v) { return v.toFixed(5); };
    var pt = function (tag, p, inner) { return "<" + tag + " lat=\"" + fx(p.lat) + "\" lon=\"" + fx(p.lon) + "\">" + inner + "</" + tag + ">"; };
    var out = ["<?xml version=\"1.0\" encoding=\"UTF-8\"?>",
      "<gpx version=\"1.1\" creator=\"Aegean sailing forecast weather router\" xmlns=\"http://www.topografix.com/GPX/1/1\">"];
    var name = opts.name || "Route", firstMs = legs.length ? legs[0].route.track[0].tMs : null;
    out.push("<metadata><name>" + xmlEsc(name) + "</name>" + (firstMs != null ? "<time>" + iso(firstMs) + "</time>" : "") + "</metadata>");
    var all = [];
    legs.forEach(function (l, li) {
      var tr = l.route.track, t0 = tr[0].tMs, last = tr.length - 1;
      var lname = (legs.length > 1 ? "Leg " + (li + 1) + ": " : "") + (l.from && l.from.name ? l.from.name : "Start") + " -> " + (l.to && l.to.name ? l.to.name : "End");
      out.push("<rte><name>" + xmlEsc(lname) + "</name><desc>" + xmlEsc(name + " (" + mode + (l.route.mode === "motor" ? ", engine when sailing is slow" : "") + ")") + "</desc>");
      tr.forEach(function (p, i) {
        var h = (p.tMs - t0) / 3600000;
        if (i !== 0 && i !== last && Math.abs(h - Math.round(h)) > 1e-6) return;
        var nm = i === 0 ? (l.from && l.from.name ? l.from.name : "Start") : i === last ? (l.to && l.to.name ? l.to.name : "End") : "+" + Math.round(h) + " h";
        var desc = i === last ? "Arrival" :
          "HDG " + String(Math.round(p.heading) % 360).padStart(3, "0") + "\u00b0, TWS " + Math.round(p.tws) + " kn, TWA " + Math.round(p.twa) +
          "\u00b0 " + (p.side === "P" ? "port" : "stbd") + ", " + (p.mode === "motor" ? "Motoring" : p.pointOfSail) + ", " + p.speed.toFixed(1) + " kn, " + (p.mode === "motor" ? "motor" : "sail");
        out.push(pt("rtept", p, "<time>" + iso(p.tMs) + "</time><name>" + xmlEsc(nm) + "</name><desc>" + xmlEsc(desc) + "</desc>"));
      });
      out.push("</rte>");
      tr.forEach(function (p, i) { if (i > 0 || !all.length) all.push(p); });
    });
    if (all.length) {
      out.push("<trk><name>" + xmlEsc(name + " (track)") + "</name><trkseg>");
      all.forEach(function (p) { out.push(pt("trkpt", p, "<time>" + iso(p.tMs) + "</time>")); });
      out.push("</trkseg></trk>");
    }
    out.push("</gpx>");
    return out.join("\n") + "\n";
  }

  function stopsFromArea(area) {
    var r = area.routing || {};
    if (r.stops && r.stops.length >= 2) return r.stops;
    var sp = area.spots;
    return [{ name: sp[0].name, lat: sp[0].lat, lon: sp[0].lon }, { name: sp[sp.length - 1].name, lat: sp[sp.length - 1].lat, lon: sp[sp.length - 1].lon }];
  }

  // Move a dated schedule as a block: the first stop departs on `firstDate` (YYYY-MM-DD) and
  // every other dated stop keeps its day offset from the original first date. Stops without a
  // date stay undated (they leave when the previous leg arrives). Returns new stop objects.
  function shiftStopDates(stops, firstDate) {
    var day = function (s) { return /^\d{4}-\d\d-\d\d/.test(s || "") ? Date.UTC(+s.slice(0, 4), +s.slice(5, 7) - 1, +s.slice(8, 10)) : null; };
    var out = stops.map(function (s) { return Object.assign({}, s); });
    if (!out.length || day(firstDate) === null) return out;
    var base = day(out[0].depart), shift = base === null ? 0 : day(firstDate) - base;
    out.forEach(function (s, i) {
      var d = day(s.depart);
      if (i === 0) s.depart = firstDate.slice(0, 10);
      else if (d !== null && base !== null) s.depart = new Date(d + shift).toISOString().slice(0, 10) + s.depart.slice(10);
    });
    return out;
  }

  return { pointOfSail: pointOfSail, polarSpeed: polarSpeed, makeGridField: makeGridField, makeUniformField: makeUniformField,
    makeLandMask: makeLandMask, route: route, routeStops: routeStops, compareLoopDirections: compareLoopDirections,
    toGpx: toGpx, stopsFromArea: stopsFromArea, shiftStopDates: shiftStopDates, dist: dist, bearing: bearing, moveTo: moveTo,
    parseUtc: parseUtc, localToMs: localToMs };
})();
if (typeof module !== "undefined") module.exports = Router;
