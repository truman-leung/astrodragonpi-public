# Toolkit guide

Analysis software for FITS tracking, plate-solve polar alignment and floor-line geometry. It never
controls a mount and certifies no fabrication or geometry. The supported entrypoint for a new session
is `analysis/tracking_session.py`; the `vega_*` drivers are historical.

Read the one reference the task needs. All are in `docs/agents/toolkit/` at the repo root; paths and
commands inside them are relative to this folder, `toolkit/stars/2026-10-06/`.

| Task | Reference |
|---|---|
| Advise during a night, judge drift, decide if deeper analysis is allowed | `docs/agents/toolkit/observing.md` |
| Write a session JSON, inspect or run QUICK | `docs/agents/toolkit/tracking-sessions.md` |
| STANDARD, DEEP, CAMPAIGN, controls, interventions, reviewing a recommendation | `docs/agents/toolkit/tracking-modes.md` |
| Drift arithmetic, Vogel/VNS models, C4 sector travel | `docs/agents/toolkit/mathematics.md` |
| Two- or three-frame plate-solve alignment | `docs/agents/toolkit/platesolve.md` |
| Polar watch | `docs/agents/toolkit/polar-watch.md` |
| North line from a building edge | `docs/agents/toolkit/north-line.md` |
| Go/no-go night forecast | none; `python3 analysis/forecast.py --help` |
| Edit any module here | `docs/agents/toolkit/code.md`, then `docs/agents/toolkit/testing.md` |
| Reproduce an October 2026 result (`vega_*`, `verify_*`, `compare_*`) | `docs/agents/toolkit/historical.md` |

## Always true

1. **Never modify source FITS or capture logs.** They stay on the DragonSSD under
   `/Volumes/DragonSSD/Astrophotography/`; relative data paths in the references and in the historical
   drivers mean that tree, so pass explicit `--root` or paths.
2. **Every output folder is new.** There is no overwrite or force mode.
3. **QUICK is the default.** Ask before running a more expensive mode than requested. A failed
   prerequisite is not permission to escalate.
4. **Label results** measured, computed or assumed, and preliminary or verified. Record unknown setup
   details as unknown. Keep user confirmations separate from measurements and inferred causes.
5. **Withhold rather than guess.** No controller number, compass turn or tilt angle is inferred from
   image axes.
6. **Never claim work continues in the background** unless a job is running.
7. **Pinned, isolated runs only:** `uv run --offline --no-project --with …`, with
   `MPLBACKEND=Agg` for plots. Do not load the roughly 174 GB capture set into memory.

## Downstream: AstroDragonPi

The Pi runs a pinned copy of `analysis/*.py` (not `test_*.py`), refreshed only when the user runs
`bash mac/dragon-sync.sh`, which switches only after a self-test passes. `TOOLKIT_CONTRACT.md` lists
everything it depends on; read it before changing `tracking_platesolve.py`, `tracking_polarwatch.py`,
`platesolve_alignment.py` or `polar_watch.py`.

- **Layout:** `GEOMETRY_PATH` is `parents[3] / "platform_controller" / "platform_geometry.json"` and must
  keep resolving. Move no files and add no other path-relative lookups.
- **API:** additive changes are fine. A breaking change updates `pi/`, `pi/toolkit_selftest.py` and
  `TOOLKIT_CONTRACT.md` in the same commit.
- **Dependencies:** a new one or a pin change must be warmed by `pi/provision.sh` step 15 before it works
  offline.

## Data on record

October 6: 10,341 frames in 11 runs. October 5: 713 frames under `stars/2026-10-05` and 113 under
`nebula/2026-10-05`; both folders contain user-confirmed Vega captures.
