# Golden-output harness

Behaviour-preserving safety net for `aegean_forecast.py`. Each scenario runs the
whole pipeline in a subprocess inside a fresh temp copy of the repo (everything
except `.git`, `charts/`, `site/`, `history/`, `dashboard.html`, `runs.csv`,
`anthropic_api_key.txt`, `tests/`, `.github/`, `__pycache__`, …, so new modules
or packages are picked up automatically) with a frozen clock, a recorded HTTP
cassette and a fake Claude (never a real call; the real key is never read).
Outputs are compared byte-for-byte with `expected/<scenario>/`.

```
python3 -m pytest tests/golden -q                    # offline, compares to expected/
python3 tests/golden/harness.py replay [scenario...] [--out DIR]
python3 tests/golden/harness.py record [scenario...] # LIVE network, one-off; refreshes cassettes
python3 tests/golden/harness.py record --missing-only [scenario...]
                                                     # replay the existing cassette, live network ONLY for
                                                     # requests it lacks, appended (keeps all recorded responses)
python3 tests/golden/harness.py bless                # replay all, overwrite expected/ and seeds/
```

Captured per scenario: `stdout.txt stderr.txt exit_code.txt runs.csv dashboard.html
payload.json manifest.txt` (sha256 of `site/`, `charts/`, `history/`, `cache/`), `summaries.json`,
`charts_url/*.url`, `claude_calls.jsonl` (every Claude call + client construction),
`misses.log` (requests not in the cassette). The temp-tree path in text is replaced
by `<TREE>`.

## Adding a scenario
Add an entry to `scenarios.py` (instant, area overrides, env, cassette, optional
`seed`/`inject`). Reuse an existing cassette, or set `record: True` and run `record <name>`.
Then `bless` and review `git diff tests/golden/expected`.
`seeds/<name>/` holds pre-populated `runs.csv`, `charts/`, `history/` (written by
`bless` for scenarios with `make_seed`, or add by hand).

When code starts making new HTTP requests, use `record --missing-only` instead of a full
`record`: every earlier response stays, so the other outputs remain comparable. The scenarios that
have the wind-grid window open set `grid_step_deg` to 0.5 in their `area` overrides to keep the
recorded responses small.

## Rule
**Bless only from code whose behaviour you intend to be the new baseline.**
A diff in `expected/` after a refactor is a regression until proven otherwise.
