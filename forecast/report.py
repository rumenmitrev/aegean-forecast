"""Console output: per-day tables and trip summaries."""
from forecast.config import PLACE_WIDTH, TRIP_END, TRIP_START
from forecast.util import deg_to_compass, fmt_num, fnum, mean
from forecast.records import by_date
from forecast.sources.marine import SEA_FILL_MODEL


def print_poseidon_day_tables(records):
    header = f"{'Place':<{PLACE_WIDTH}}{'Wind':>6}{'Max':>6}  {'Dir':<4}{'Rain':>6}{'T.lo':>6}{'T.hi':>6}  {'Wave':>5}  Wave Dir"
    for date, rows in by_date(records):
        print(f"\n=== {date} ===")
        print(header)
        for r in rows:
            print(f"{r['spot']:<{PLACE_WIDTH}}{fmt_num(r['wind_mean'], 6)}{fmt_num(r['wind_max'], 6)}  "
                  f"{deg_to_compass(r['dir']):<4}{fmt_num(r['rain'], 6, 1)}{fmt_num(r['temp_lo'], 6)}"
                  f"{fmt_num(r['temp_hi'], 6)}  {fmt_num(r['wave'], 5, 1)}  {deg_to_compass(r['wave_dir'])}")
        # Hyphenated "lo-hi" range strings run wider than a single value
        # (e.g. "0.1-0.3"), so -- unlike the fixed-width single-value rows
        # above -- an explicit 2-space gap is needed between adjacent range
        # columns or they can run together with no visible separation.
        rng = (f"{'RANGE':<{PLACE_WIDTH}}{col_range(rows, 'wind_mean'):>6}{col_range(rows, 'wind_max'):>6}  "
               f"{'':<4}{col_range(rows, 'rain', 1):>6}{col_range(rows, 'temp_lo'):>6}{col_range(rows, 'temp_hi'):>6}  "
               f"{col_range(rows, 'wave', 1):>5}")
        print(rng)


def print_poseidon_trip_summary(records):
    print(f"\n>>> HCMR Poseidon regional (short-range, unofficial): {TRIP_START} to {TRIP_END} <<<")
    wind_extremes = named_extremes(records, "wind_mean")
    if wind_extremes:
        lo_v, lo_s, hi_v, hi_s = wind_extremes
        print(f"wind: {lo_s} calmest at {fnum(lo_v, 0)}kt, {hi_s} windiest at {fnum(hi_v, 0)}kt")
    wave_extremes = named_extremes(records, "wave")
    if wave_extremes:
        lo_v, lo_s, hi_v, hi_s = wave_extremes
        print(f"wave: {lo_s} calmest at {fnum(lo_v)}m, {hi_s} biggest at {fnum(hi_v)}m")


def print_wind_day_tables(records, show_flag):
    header = f"{'Place':<{PLACE_WIDTH}}{'Wind':>6}{'Max':>6}{'Gust':>6}  {'Dir':<4}{'Rain':>6}{'T.lo':>6}{'T.hi':>6}"
    if show_flag:
        header += "  Flag"
    for date, rows in by_date(records):
        print(f"\n=== {date} ===")
        print(header)
        for r in rows:
            wind_cell = fmt_num(r["wind_mean"], 6)
            # A flagged "wind" disagreement means the models didn't converge --
            # print their span instead of a mean that sits between both and
            # matches neither (e.g. mean(6, 20) = 13 misrepresents both reads).
            if show_flag and "wind" in r["flag"].split("+") and r.get("wind_span"):
                lo, hi = r["wind_span"]
                wind_cell = f"{lo:.0f}-{hi:.0f}".rjust(6)
            line = (f"{r['spot']:<{PLACE_WIDTH}}{wind_cell}{fmt_num(r['wind_max'], 6)}"
                    f"{fmt_num(r['gust'], 6)}  {deg_to_compass(r['dir']):<4}{fmt_num(r['rain'], 6, 1)}"
                    f"{fmt_num(r['temp_lo'], 6)}{fmt_num(r['temp_hi'], 6)}")
            if show_flag:
                line += "  " + ("⚠ " + r["flag"] if r["flag"] else "")
            print(line)

        # A single area-wide average buries exactly the signal that matters on
        # a route spanning sheltered and exposed spots (a 3-13kt day averages
        # to ~8, which describes nowhere on the route) -- show the spread and
        # name which spot sits at each end instead.
        rng = (f"{'RANGE':<{PLACE_WIDTH}}{col_range(rows, 'wind_mean'):>6}{col_range(rows, 'wind_max'):>6}"
               f"{col_range(rows, 'gust'):>6}  {'':<4}{col_range(rows, 'rain', 1):>6}"
               f"{col_range(rows, 'temp_lo'):>6}{col_range(rows, 'temp_hi'):>6}")
        print(rng)
        wind_extremes = named_extremes(rows, "wind_mean")
        if wind_extremes:
            lo_v, lo_s, hi_v, hi_s = wind_extremes
            print(f"  wind: {lo_s} {lo_v:.0f}kt (calmest) -- {hi_s} {hi_v:.0f}kt (windiest)")
        if show_flag:
            n_flagged = sum(1 for r in rows if r["flag"])
            if n_flagged:
                print(f"  {n_flagged}/{len(rows)} spots flagged for model disagreement")


def print_sea_state_day_tables(records):
    header = f"{'Place':<{PLACE_WIDTH}}{'Wave m':>8}{'Period s':>10}  Dir"
    for date, rows in by_date(records):
        print(f"\n=== {date} ===")
        print(header)
        for r in rows:
            fill_mark = "  *" if r.get("source") == SEA_FILL_MODEL else ""
            print(f"{r['spot']:<{PLACE_WIDTH}}{fmt_num(r['wave'], 8, 1)}{fmt_num(r['period'], 10, 1)}  "
                  f"{deg_to_compass(r['dir'])}{fill_mark}")
        print(f"{'RANGE':<{PLACE_WIDTH}}{col_range(rows, 'wave', 1):>8}{col_range(rows, 'period', 1):>10}")
        wave_extremes = named_extremes(rows, "wave")
        if wave_extremes:
            lo_v, lo_s, hi_v, hi_s = wave_extremes
            print(f"  wave: {lo_s} {lo_v:.1f}m -- {hi_s} {hi_v:.1f}m")


def print_wind_trip_summary(label, records):
    print(f"\n>>> {label}: {TRIP_START} to {TRIP_END} <<<")
    wind_extremes = named_extremes(records, "wind_mean")
    if wind_extremes:
        lo_v, lo_s, hi_v, hi_s = wind_extremes
        print(f"wind: {lo_s} calmest at {fnum(lo_v, 0)}kt, {hi_s} windiest at {fnum(hi_v, 0)}kt over the week")
    gust_extremes = named_extremes(records, "gust")
    if gust_extremes:
        _, _, hi_v, hi_s = gust_extremes
        print(f"gust: up to {fnum(hi_v, 0)}kt at {hi_s}")
    print(f"rain {fnum(mean([r['rain'] for r in records]))} mm/day area average, "
          f"temp {fnum(mean([r['temp_lo'] for r in records]), 0)}-{fnum(mean([r['temp_hi'] for r in records]), 0)}C area average")


def print_sea_state_trip_summary(records):
    print(f"\n>>> Sea state: {TRIP_START} to {TRIP_END} <<<")
    wave_extremes = named_extremes(records, "wave")
    if wave_extremes:
        lo_v, lo_s, hi_v, hi_s = wave_extremes
        print(f"wave: {lo_s} calmest at {fnum(lo_v)}m, {hi_s} biggest at {fnum(hi_v)}m over the week")
    print(f"period {fnum(mean([r['period'] for r in records]))} s area average")


def col_range(rows, key, decimals=0):
    """'lo-hi' across rows for one column -- a spread, never averaged away."""
    present = [r[key] for r in rows if r.get(key) is not None]
    return f"{min(present):.{decimals}f}-{max(present):.{decimals}f}" if present else "-"


def named_extremes(rows, key):
    """(low_value, low_spot, high_value, high_spot) across rows, or None."""
    present = [(r[key], r["spot"]) for r in rows if r.get(key) is not None]
    if not present:
        return None
    lo_v, lo_s = min(present, key=lambda p: p[0])
    hi_v, hi_s = max(present, key=lambda p: p[0])
    return lo_v, lo_s, hi_v, hi_s
