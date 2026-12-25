---
title: "Toolkit code: files, conventions and runtime"
status: current
summary: "What each analysis module does, the data and coordinate conventions, pins and the offline IERS setting."
read_when: "Before editing any module in toolkit/stars/2026-10-06/analysis/."
---

# Toolkit code: files, conventions and runtime

Paths and commands are relative to `toolkit/stars/2026-10-06/`.

## Important Files

- `autoresearch.sh`: pinned, offline analysis/verification/metric entrypoint.
- `analysis/vega_tracking.py`: CLI, frozen-manifest validation and orchestration.
- `analysis/tracking_session.py`: supported QUICK/STANDARD/DEEP/CAMPAIGN CLI, safe output namespaces and orchestration.
- `analysis/tracking_capture.py`, `tracking_inference.py`: seed-locked measurement, single-/multi-star summaries and conditional vector inference; reuse only stateless historical centroid/fit helpers.
- `analysis/tracking_saturation.py`: evidence-based saturation-sensitivity assessment (option B) and per-source/frame saturation capture guidance (option A).
- `analysis/platform_context.py`: arbitrary platform/measurement/operating-state provenance, without geometry or controller assumptions.
- `analysis/tracking_recommendations.py`, `tracking_audit.py`: guarded deterministic advice and self-contained review evidence export.
- `analysis/tracking_math.py`, `tracking_field.py`, `tracking_uncertainty.py`: bounded robust math, rigid observed-field motion and admitted joint correlated uncertainty.
- `analysis/tracking_psf.py`, `tracking_timeseries.py`: conditional image-profile fits, preserved motion regimes, exposure and spectral diagnostics.
- `../../platform_controller/Config.h`, `HISTORY.md`, `ONSTEPX_REFERENCE.md`: current user-supplied OnStepX configuration, its dated change log (source values, not runtime readback), and reviewed OnStepX behaviour (steps/degree, NV vs Config.h, TMC2209/E4 microstepping). Replace and log each new user-supplied version.
- `analysis/tracking_campaign.py`, `tracking_controls.py`, `tracking_mechanics.py`: compatible comparisons, experimentally identified achievable trials and optional explicit design models.
- `analysis/tracking_platesolve.py`, `analysis/platesolve_alignment.py`: two-frame plate-solve polar-axis/rate check (library and CLI); `../../platform_controller/platform_geometry.json` stores user-supplied L_az/L_alt when first provided.
- `analysis/tracking_northline.py`, `analysis/north_line.py`: building-edge bearing to true-north floor line (library and CLI), for a coarse platform heading before plate-solve refinement.
- `analysis/tracking_execution.py`, `tracking_synthetic.py`: budgets/cache/progress and realistic temporary injection fixtures.
- `analysis/vega_measure.py`, `vega_stats.py`: image measurement and correlated-motion inference.
- `analysis/vega_performance.py`, `vega_report.py`: pairing, conditional physical-speed arithmetic and recommendation/report rendering.
- `analysis/observing_setup.json`: user-confirmed setup, supplied configuration provenance and the `equipment_status` inventory. Source OnStepX values are **not verified runtime settings**. Only `platform.installed_sector_design.operating_travel_limit` feeds code (`platesolve_alignment.py --observing-setup`); every other field is reference material.
- `analysis/verify_vega.py`, `vega_metrics.py`: independent checks and deterministic endpoint export.

## Code Conventions & Common Patterns

- Python functions/modules use `snake_case`; settings classes use `CamelCase`; fixed scientific constants use uppercase. Follow existing four-space indentation without unrelated reformatting.
- Interfaces exchange lists of row dictionaries and JSON-compatible dictionaries. Preserve documented field names, units, source paths and accepted-row indices; fitted units expose `vx`, while displacement-only units omit it.
- Processing is synchronous and streamed by frame/cutout. Keep state in explicit settings, per-run processors and seeded generators; there is no async application or dependency-injection framework.
- Abort on manifest/count/timing invariant failures. Record measurement failures as unusable observations with reasons; never hide them or reject real motion merely because residuals are large.
- Native coordinates are zero-based, X right/Y down. Decode FITS storage with `stored * BSCALE + BZERO`; map Bayer-cell centres using `2 * cell + 0.5`.
- Test zero-residual compatibility using the signed component perpendicular to `P = T - O`, not a percentile interval on nonnegative `norm(R)`. Preserve shared OFF draws when references are reused.
- Fit actual UTC `DATE-OBS + EXPTIME/2`, not frame number or exposure cadence. Keep the first OFF timestamp anomaly unrepaired and excluded from primary timed fits.
- Separate manual recentering from stable long-run segments. Reuse each OFF bootstrap draw across its ON comparisons. `ci_env_*` includes block-duration sensitivity; centroid-method and registration systematics remain separate.
- Cached centroid rows are authoritative. Rebuild derived method/segment summaries through `vega_measure._derived_summary` after row repairs; do not reuse stale cached counts or slopes.
- Reports use `method_sensitivity.adjusted_speed_spread_px_per_s` for the paired-row method spread. Exclude hidden `._*` AppleDouble sidecars from image links on external volumes.
- Use float64 for integral-image/cumulative-sum source detection. `check_oct09.box_sum` now explicitly accumulates in float64; float32 accumulation created false faint-source peaks. Historical generated measurements remain archived, not silently regenerated.
- Do not equate sampled inter-frame centroid displacement with within-exposure blur, or use saturated Vega profile width as an optical-resolution benchmark.
- For travel/framing questions, require marked mechanical positions and logged drive/reset events; clock time is not travel position. Optimise the measured path envelope with target extent and edge padding, not just endpoint displacement. Preserve the October 10 starting-reset clarification and treat the midnight crossing as one observing session.

## Runtime/Tooling Preferences

Use isolated `uv run`, not global package installs. Recorded runtime is Python 3.14.3; dependency pins are in `autoresearch.sh`, not a `pyproject.toml` or lockfile. Offline commands require those packages already cached. Use `MPLBACKEND=Agg` for headless PNGs; the harness also disables bytecode writes. Do not load the roughly 174 GB capture set into memory or add live-network dependencies.

**Offline IERS (2026-10-26, approved by the user and ADP):** `tracking_platesolve._astropy()` sets `iers.conf.auto_download = False` and `iers.conf.auto_max_age = None`, so frames more than 30 days past the cached `astropy-iers-data` table's last measured day still solve (UT1 predictions drift by milliseconds, ~0.015″ per ms, far below the ~1′ attitude noise). Every `rotation_and_axis` result, two-frame `computed`, three-frame pair and polar-watch reading carries `ut1` = {`basis` measured/predicted, `prediction_age_days`, `iers_last_measured_utc`, `iers_data_version`}; reports show it. Refreshing the table is still worthwhile: `uv run --no-project --with numpy==2.5.3 --with astropy==8.0.1 --upgrade-package astropy-iers-data python -c "import astropy_iers_data as d; print(d.__version__)"` (online; 0.2026.10.19 = last measured 2026-10-08).
