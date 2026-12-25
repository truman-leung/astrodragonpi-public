---
title: "Toolkit tests and verification"
status: current
summary: "The toolkit test commands, when checks are needed and what a scientific change must exercise."
read_when: "Verifying a toolkit change."
---

# Toolkit tests and verification

Paths and commands are relative to `toolkit/stars/2026-10-06/`.

## Testing & QA

Run the reusable behavioral suite from `toolkit/stars/2026-10-06/` with `PYTHONDONTWRITEBYTECODE=1 uv run --offline --no-project --with numpy==2.5.3 --with pillow==12.3.0 --with scipy==1.18.1 python -m unittest discover -s analysis -p 'test_tracking*.py'`, and `python -m unittest discover -s analysis -p 'test_platform_context.py'` in the same pinned environment; add `--with astropy==8.0.1` to also run `test_tracking_platesolve.py`'s attitude regressions (they skip cleanly without it). Tests use temporary synthetic captures, not writable historical fixtures. They cover numerical recovery, conditional uncertainty coverage, source loss/identity (radius preflight, fragment merging, guarded continuation), field rotation, motion regimes, exposure integration, incompatible comparisons, resource/cache/cancellation boundaries, saturation-sensitivity evidence and capture guidance, recommendation guards and audit preservation.

**When to run checks:** only when code logic changes, or when a value that feeds a calculation changes (scale, focal length, controller values used by the analysis, `operating_travel_limit` in `analysis/observing_setup.json`). Notes, inventory, status and provenance edits need no tests. When in doubt, grep the analysis code for the edited key first.

Historical `verify_vega.py` checks dated dataset invariants, independently refits one initial and one post-adjustment ON run, recomputes pair quantities, checks `dot(R, P) ≈ 0`, and validates bootstrap arrays. It expects completed outputs under `analysis/results/` and writes `verification.json`; it is not the generic workflow's verifier.

For scientific changes, exercise affected actual-data paths and inspect representative source/trajectory PNGs. Keep independent checks bounded so they do not delay preliminary conclusions. Report executed checks, exclusions and uncertainty honestly; do not claim statistical precision establishes repeatability. Confirmed unchanged camera orientation permits conditional vector comparisons, not invented registration accuracy, celestial directions, polar-axis angles or firmware settings.
