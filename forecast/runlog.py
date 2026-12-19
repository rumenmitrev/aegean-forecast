"""runs.csv log of the latest run."""
import csv

from forecast.config import RUNS_CSV, RUN_FIELDS

# runs.csv holds only the latest run, not history -- the first log_rows()
# call in a process overwrites the file (dropping whatever an earlier run
# left behind); later calls in the *same* run (one tier's rows apiece)
# append, so a run with several tiers active still lands together in one
# file. This trades away any before/after diffing across runs -- if that's
# ever wanted again, git history on runs.csv still has every past run's
# committed snapshot, just not accumulated in one file anymore.
_csv_reset_this_run = False


def log_rows(rows):
    if not rows:
        return
    global _csv_reset_this_run
    mode = "a" if _csv_reset_this_run else "w"
    with open(RUNS_CSV, mode, newline="") as f:
        w = csv.DictWriter(f, fieldnames=RUN_FIELDS, restval="")
        if not _csv_reset_this_run:
            w.writeheader()
            _csv_reset_this_run = True
        w.writerows(rows)
