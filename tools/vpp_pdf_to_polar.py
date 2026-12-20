#!/usr/bin/env python3
"""Turn a builder's VPP polar PDF (vector drawing) into polar tables.

    pip install pymupdf          # only needed for this tool
    python3 tools/vpp_pdf_to_polar.py VPP.pdf --boat "Jeanneau Sun Odyssey 455" \
        --source "URL of the PDF" --out polars/jeanneau_so455_vpp.json

Made for Jeanneau's "Polaires et vitesse VPP" PDFs: one page per configuration
(keel x mast), a half-polar with TWA 40-180 deg, one coloured curve per true
wind speed (legend top-left), speed rings labelled along the 90 deg axis. The
curves are real vector paths, so the numbers are read exactly from the drawing,
not eyeballed:

- the plot centre is the least-squares intersection of the black radial lines;
- the speed scale is fitted to the ring labels on the 90 deg axis (Jeanneau's
  plots start the radial axis at 2 kn, which the fit picks up);
- each legend colour is one wind speed; two curves can share a colour (4 and
  16 kn are both red), they are told apart by distance from the centre;
- every curve is sampled at the TWA rows below by linear interpolation.

Check the result against the PDF before trusting it (e.g. a few points on the
90 deg axis), and against a sister ship if one has an ORC certificate. Copy one
configuration's `speed` table into area.json -> routing.boat.polar.
"""
import argparse
import collections
import datetime as dt
import json
import math
import sys

TWA_ROWS = [40, 45, 52, 60, 70, 80, 90, 100, 110, 120, 135, 150, 165, 180]


def _center(drawings):
    """Least-squares intersection of the long black radial lines."""
    a11 = a12 = a22 = b1 = b2 = 0.0
    for d in drawings:
        if d.get("color") != (0.0, 0.0, 0.0) or len(d["items"]) != 1 or d["items"][0][0] != "l":
            continue
        p, q = d["items"][0][1], d["items"][0][2]
        if math.dist(p, q) < 150:
            continue
        nx, ny = q.y - p.y, p.x - q.x
        n = math.hypot(nx, ny)
        nx, ny = nx / n, ny / n
        c = nx * p.x + ny * p.y
        a11 += nx * nx; a12 += nx * ny; a22 += ny * ny; b1 += nx * c; b2 += ny * c
    det = a11 * a22 - a12 * a12
    return (b1 * a22 - a12 * b2) / det, (a11 * b2 - a12 * b1) / det


def _spans(page):
    for b in page.get_text("dict")["blocks"]:
        for line in b.get("lines", []):
            for s in line["spans"]:
                if s["text"].strip():
                    yield s


def _scale(page, cx, cy):
    """speed = a + b * radius, fitted to the numeric ring labels on the 90 deg axis."""
    labs = [(float(s["text"]), (s["bbox"][0] + s["bbox"][2]) / 2) for s in _spans(page)
            # the ring labels sit just BELOW the 90 deg axis line; the "90" angle
            # label and the vertical axis labels are on/left of it
            if s["text"].strip().isdigit() and 3 < (s["bbox"][1] + s["bbox"][3]) / 2 - cy < 15
            and s["bbox"][0] > cx - 5]
    if len(labs) < 3:
        raise ValueError("could not find the speed labels on the 90 deg axis")
    n = len(labs)
    xs = [x - cx for _, x in labs]
    ys = [v for v, _ in labs]
    sx, sy = sum(xs), sum(ys)
    sxx = sum(x * x for x in xs)
    sxy = sum(x * y for x, y in zip(xs, ys))
    b = (n * sxy - sx * sy) / (n * sxx - sx * sx)
    return (sy - b * sx) / n, b


def _legend_tws(page):
    """Wind speeds listed in the legend ('4 kts', '6 kts', ...), top to bottom."""
    ent = sorted((s["bbox"][1], float(s["text"].split()[0])) for s in _spans(page)
                 if s["text"].strip().endswith("kts") and s["text"].split()[0].replace(".", "").isdigit())
    return [v for _, v in ent]


def extract_page(page):
    drawings = page.get_drawings()
    cx, cy = _center(drawings)
    a, b = _scale(page, cx, cy)
    tws_list = _legend_tws(page)
    by_colour, legend = collections.defaultdict(list), {}
    for d in drawings:
        col = d.get("color")
        if not col or (d.get("width") or 0) < 0.5 or col == (0.0, 0.0, 0.0) or len(d["items"]) != 1:
            continue
        p, q = d["items"][0][1], d["items"][0][2]
        if p.x < cx + 20 and p.y < 200:      # legend swatches sit in the box top-left
            legend[round(p.y, 1)] = col
            continue
        by_colour[col].extend((p, q))
    order = [legend[k] for k in sorted(legend)]
    if len(order) != len(tws_list):
        raise ValueError(f"{len(order)} legend colours for {len(tws_list)} wind speeds")
    curves, used = {}, collections.Counter()
    for tws, col in zip(tws_list, order):
        pts = [(math.degrees(math.atan2(r.x - cx, cy - r.y)), math.hypot(r.x - cx, cy - r.y)) for r in by_colour[col]]
        share = order.count(col)
        if share > 1:   # same colour used twice: split by radius, inner curve = lower wind
            pts.sort(key=lambda t: t[1])
            k = used[col]
            used[col] += 1
            size = len(pts) // share
            pts = pts[k * size:(k + 1) * size]
        curves[tws] = sorted(set((round(t, 3), round(a + b * r, 4)) for t, r in pts))
    return curves, (round(cx, 2), round(cy, 2), round(a, 4), round(b, 5))


def sample(pts, twa):
    if twa <= pts[0][0]:
        return pts[0][1]
    for (a1, s1), (a2, s2) in zip(pts, pts[1:]):
        if a1 <= twa <= a2:
            return s1 if a2 == a1 else s1 + (s2 - s1) * (twa - a1) / (a2 - a1)
    return pts[-1][1]


def page_label(page):
    """The configuration line under the title, e.g. 'GTE - Mât ENR'."""
    texts = [s["text"].strip() for s in _spans(page)]
    for i, t in enumerate(texts):
        if t.startswith("VPP") and i + 1 < len(texts):
            return texts[i + 1]
    return f"page {page.number + 1}"


def convert(pdf_path, boat, source):
    import pymupdf  # noqa: PLC0415 -- optional dependency of this tool only
    doc = pymupdf.open(pdf_path)
    out = {"boat": boat, "source": source, "retrieved": dt.date.today().isoformat(),
           "method": "vector curves extracted from the VPP PDF by tools/vpp_pdf_to_polar.py",
           "units": "boat speed kn; twa deg off the bow; tws kn", "twa": TWA_ROWS, "tws": None,
           "configurations": {}}
    for page in doc:
        curves, calib = extract_page(page)
        tws = sorted(curves)
        out["tws"] = out["tws"] or tws
        if tws != out["tws"]:
            raise ValueError(f"{page_label(page)}: wind speeds differ from the first page")
        out["configurations"][page_label(page)] = {
            "calibration": {"center": calib[:2], "speed_at_center": calib[2], "kn_per_pt": calib[3]},
            "speed": [[round(sample(curves[t], a), 2) for t in tws] for a in TWA_ROWS]}
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("pdf")
    ap.add_argument("--boat", required=True)
    ap.add_argument("--source", default="")
    ap.add_argument("--out", required=True)
    args = ap.parse_args(argv)
    out = convert(args.pdf, args.boat, args.source)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=1, ensure_ascii=False)
        f.write("\n")
    for name, cfg in out["configurations"].items():
        r = cfg["speed"]
        i90, i12 = TWA_ROWS.index(90), out["tws"].index(12) if 12 in out["tws"] else 0
        print(f"{name:20} 90 deg @ {out['tws'][i12]} kn = {r[i90][i12]} kn   (centre speed {cfg['calibration']['speed_at_center']})")
    print(f"wrote {args.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
