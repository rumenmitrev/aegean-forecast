"""Runs inside the scenario subprocess: installs fakes, then runs the pipeline
exactly like `python3 aegean_forecast.py` (cwd = temp tree)."""
import json
import os
import pathlib
import runpy
import sys

HERE = pathlib.Path(__file__).resolve().parent
cfg = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
sys.path.insert(0, str(HERE))
import fakes  # noqa: E402

tree = pathlib.Path(cfg["tree"])
out = pathlib.Path(cfg["out_dir"])
import anthropic  # noqa: E402,F401  (import before the clock freezes)
import requests  # noqa: E402,F401

freezer = fakes.install_clock(cfg["instant"])
fakes.install_sleep(real=cfg["http"]["mode"] in ("record", "record_missing"))
finish = fakes.install_http(cfg["http"], out)
fakes.install_claude(out)

# Mirror `python3 aegean_forecast.py`: script dir first on sys.path, not tests/golden.
sys.path[:] = [str(tree)] + [p for p in sys.path if pathlib.Path(p or ".").resolve() != HERE]
sys.argv = [str(tree / "aegean_forecast.py")]
code = 0
try:
    runpy.run_path(str(tree / "aegean_forecast.py"), run_name="__main__")
except SystemExit as e:
    code = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
    if isinstance(e.code, str):
        print(e.code, file=sys.stderr)
finally:
    sys.stdout.flush()
    finish()
sys.exit(code)
