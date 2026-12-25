---
title: "Historical October analyses (vega_*, verify_*, compare_*)"
status: current
summary: "Pipeline, folders and reproduction commands of the dated Vega experiments; deep processing, never the default."
read_when: "Only to reproduce or explain an October 2026 result."
---

# Historical October analyses (vega_*, verify_*, compare_*)

Paths and commands are relative to `toolkit/stars/2026-10-06/`.

## Architecture & Data Flow

The historical October 6 `vega_tracking.py` validates logs/headers and freezes its dated manifest, then calls:

1. `vega_measure.measure(root, output, manifest, settings)` → centroid rows and source diagnostics.
2. `vega_stats.analyse(rows, output)` → run/stable-segment fits, residuals, bootstrap draws and plots.
3. `vega_report.deliver(...)` → calls `vega_performance` for timestamp pairing/vector arithmetic, then writes `results.json` and `report.md`.

Measurement imports the statistics module's long-move detector. Keep that interface lightweight and avoid circular imports. `verify_vega.py` deliberately does not import fitting/performance implementations: its numerical checks must remain independent.

The existing full-analysis entrypoint disables exhaustive coadds, faint-star registration and spectra, but still performs deep processing. Even a session driver's `--stage on` is not necessarily a bounded preliminary pass. Do not run these entrypoints automatically for each experiment or re-enable extra diagnostics merely for completeness.

`vega_oct05.py --field stars|nebula` reuses this engine with explicit session metadata and separate output roots. `vega_oct05_report.py` renders each pair; `compare_oct05_oct06.py` combines completed results without treating between-night differences as a controlled levelling intervention. Never transfer October 6 confirmations or gain/timestamp exceptions to another session implicitly.

## Key Directories

- `tracking-*/*/`: immutable FITS captures and final capture logs; ignored by Git.
- `analysis/`: implementation and observing provenance.
- `analysis/results/`: generated CSV/JSON, report, bootstrap arrays and plots; ignored.
- `analysis/results/measure/cache/`: per-run measurement cache; settings/schema/frame signatures and source sizes are checked. Change cache version/signature when measurement semantics change.
- `analysis/verification/`: isolated, generated independent checks; ignored, not a test framework.

## Development Commands

The following are historical/deep-analysis reproduction commands, subject to the approval gate in `docs/agents/toolkit/observing.md`—not automatic steps for a new experiment. Run from the repository root; the canonical driver resolves its own directory:

```sh
bash autoresearch.sh
```

It runs analysis, independent numerical verification, and `METRIC name=value` export. A first run needs the complete source dataset; cached measurement reruns avoid most pixel reads.

For an October 6 historical manifest reproduction only (not a future-session audit):

```sh
MPLBACKEND=Agg uv run --offline \
  --with numpy==2.5.3 --with scipy==1.18.1 \
  --with astropy==8.0.1 --with matplotlib==3.11.2 \
  python analysis/vega_tracking.py --root . --output analysis/results --manifest-only
```

Replace `--manifest-only` with `--measure-only` or `--motion-only` to stop after that stage; omit it for the report. After a complete analysis:

```sh
uv run --offline --with numpy==2.5.3 python analysis/verify_vega.py
```

For October 5, use the same pinned analysis environment with `python analysis/vega_oct05.py --field stars`, then `--field nebula`. Defaults select the corresponding capture/output roots. Verify and compare completed outputs:

```sh
uv run --offline --with numpy==2.5.3 python analysis/verify_oct05.py
uv run --offline --with numpy==2.5.3 python analysis/vega_alignment_trial.py
uv run --offline --with numpy==2.5.3 --with astropy==8.0.1 python analysis/compare_oct05_oct06.py
```

`verify_oct05_field.py` independently checks unsaturated companions in the 500 ms captures. Raw-source checks and figures live under each October 5 session's `analysis/verification/`; main numerical checks do not require rerunning them.

`vega_alignment_trial.py` estimates a conditional finite-difference heading response from the October 6 intervention. Its correction is in original-turn units, not degrees; bootstrap precision does not validate linearity, causal attribution or a physical adjustment.

For the October 8 baseline, use the pinned scientific environment above with `python analysis/vega_oct08.py`. The October 9 heading experiment uses `analysis/vega_oct09.py`; `--stage on` produces the initial A–B–A ON comparison, and `--reuse-manifest` preserves the audited scope while new captures arrive. Check `--help` for later explicit extension stages; never silently ingest a running capture. Session outputs live in the corresponding sibling date directory.

October 9 headings are nearest-degree iOS compass indications, not calibrated azimuths or exact one-degree interventions. Treat physical marks as experiment states. Exclude specifically `../2026-10-09/tracking-on-long/00h03m48s` from measurements; this does not exclude the separately requested restored-speed five-minute run. The aborted A1 OFF label conflicts with its ON-like motion and is not an OFF reference. Independent raw-image checks live under that session's `analysis/verification/`.

The completed pre-reset endpoint is reproduced with `python analysis/vega_oct09.py --reuse-manifest --stage d2` in the pinned environment. Subsequent speed-trial captures follow a physical travel reset and camera reconnection: keep them in a separate output epoch, use a fresh within-epoch OFF reference, and do not attribute the entire before/after change to speed.

Reproduce the separate post-reset pair and ON repeat with `python analysis/vega_speed_trial.py --stage full` in that same environment. It writes `../2026-10-09/analysis/speed_trial/` and leaves the pre-reset results untouched.

Reproduce the restored-speed ON/OFF/ON sequence with `python analysis/vega_original_speed.py --stage full`; outputs go to `../2026-10-09/analysis/original_speed/`. Its `--stage long` separately processes the later five-minute ON and fresh OFF into `../2026-10-09/analysis/original_speed_long/`. Retain shared-OFF covariance, report time-window drift, and do not label unconfirmed pointing changes as deliberate recentering.

There is no configured build, lint, formatter or packaged test command. Do not invent one or substitute compilation for exercising the analysis.
