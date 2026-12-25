---
title: "Tracking sessions: modes, budgets and recommendations"
status: current
summary: "Budgets of QUICK, STANDARD, DEEP and CAMPAIGN, the advanced inputs, and when a recommendation is withheld."
read_when: "Going beyond QUICK, declaring controls or interventions, or reviewing a recommendation."
---

# Tracking sessions: modes, budgets and recommendations

Paths and commands are relative to `toolkit/stars/2026-10-06/`.

## Modes, budgets and advanced inputs

Set top-level `"mode"` or pass `--mode QUICK|STANDARD|DEEP|CAMPAIGN`; the CLI override is recorded. Budget values are explicit top-level `budget` keys: `max_frames` (per run), `max_seconds`, `max_input_mb`, `max_memory_mb`, `bootstrap_replicates` and `seed`. No mode escalates itself.

| Mode | Default frame cap/run | Seconds | Logical input MiB | Memory MiB | Bootstrap draws | Intended work |
|---|---:|---:|---:|---:|---:|---|
| QUICK | 128 (hard maximum 256) | 300 | 16384 | 512 | 0 | Representative drift, quality, identifiable field motion and local comparisons |
| STANDARD | 512 | 1800 | 65536 | 1024 | 200 | More sampling, moment/PSF comparison, field motion, segments and admitted uncertainty |
| DEEP | 10000 | 7200 | 1048576 | 2048 | 500 | Explicit dense trajectories, sensitivity, eligible PSD/Allan and exposure analysis |
| CAMPAIGN | 512 | 14400 | 262144 | 2048 | 200 | Compatible epochs, calibrated comparisons and declared controlled interventions |

The header audit still visits all frames; pixel selection is separately bounded. Metadata capacity reserves 8192 bytes/frame and limits manifests to one quarter of the memory budget. Input accounting reports logical source/hash bytes, not physical disk reads. Cancellation and resource failures preserve completed row evidence under `execution/rows.ndjson` and partial results; they never create a successful completion marker.

Examples use the command in `docs/agents/toolkit/tracking-sessions.md` with `--mode STANDARD` or `--mode DEEP`. For import-only CAMPAIGN use `{"schema_version":1,"session_id":"review","mode":"CAMPAIGN","campaign_inputs":["night1/results.json","night2/results.json"]}`. Imports must be complete and have a matching `completion.json`; exact imported result bytes are retained. Supply the original output folders as well when auditing their prior code, images and raw references.

Additional configuration:

- `settings.centroid_method` is `moment`, `compare` or `psf`. STANDARD/DEEP/CAMPAIGN default to comparison; `psf` has no silent moment fallback. Fits use a pixel-integrated elliptical Gaussian, background plane and censored saturation likelihood. Inadequate profile/noise models withhold covariance; unresolved blends can remain indistinguishable. Moment–PSF agreement does not prove absolute accuracy.
- `settings.uncertainty` and `settings.time_series` accept the documented parameter dictionaries in their implementation modules. Formal intervals require sufficient actual-time blocks and covariance adequacy; more frames/stars alone do not satisfy this. Shared-source/window draws and reused OFF draws remain correlated. WLS/GLS require credible supplied covariance and are compared with robust unweighted fits. Statistical intervals exclude separately listed method, registration and scale systematics.
- Run `context` records `camera_id`, `optics_id`, `field_id`, revision, load, alignment, native basis and observing changes/conditions. Known contradictions veto numerical/causal comparisons even when `compatible=true`. Cross-camera comparisons require justified `angular_calibration`: a 2×2 `matrix`, `unit:"arcsec_per_pixel"`, `basis:"tangent_east_north"`, `source`, and `uncertainty_note`.
- A pair may include `window_pairs:[{"on_window":0,"off_window":0,"compatible":true,"basis":"explicit matching evidence","travel_context":{}}]`. Windows retain actual spans, separation, accepted rows and shared-reference identity. Travel context must come from physical observations, never elapsed time alone.
- Optional run `exposure_trace` needs independent, calibrated, instantaneous positions registered to native image coordinates, an explicit registration basis and maximum supported gap. Multi-star traces **require `source_id`** and apply only to that source. Sparse centroids provide at most a conditional steady-drift contribution, not total exposure blur. PSD/Allan require adequate duration/cadence; unresolved regimes withhold steady diagnostics while the complete path remains visible.
- `controls` maps actual control names to units, increment, current value/readback confirmation, independently confirmed minimum/maximum and safe limits, positive direction, source, maximum trial change, measurement uncertainty and capture/reset costs. Unknown confirmation remains unknown.
- `interventions` require an ID, at least two distinct `baseline_runs` and two `changed_runs`, recorded `changes` with value/unit/uncertainty, compatibility basis, settling, matched travel and unchanged nuisances. Speed, heading and tilt are arbitrary declared controls, not assumed image-axis directions. Rank/conditioning, repeat noise and observed experimental support limit the local Jacobian.
- `observing_constraints` records available time, capture duration, cadence/exposure, settling/reset/setup costs, conditions, safe marked interval, travel marks, source and whether intended imaging exposures were verified. A feasible experiment must fit both the time budget and actual accepted-window requirements. A short cost estimate cannot substitute for adequate capture duration.
- Scalar controller conversion alternatively needs `physical_speed_mapping` with confirmed control, source, current physical speed, physical speed per control unit, unit and tested minimum/maximum. Active state, achievable increments and independent safety limits are still required.

## Guarded recommendations and LLM review

Recommendations are deterministic advice, not automatic control. A scalar numerical speed trial requires a compatible local ON/OFF pair, usable source/window evidence and a stable compatible same-state repeat; it is capped at 2% and checked at the achievable quantized setting. Alternatively, repeated unconfounded interventions can identify a local adjustment-response Jacobian. Constrained trials must improve worst-axis/source/window performance within observed response support, control increments and independently established operating limits. Available joint uncertainty is propagated; unresolved or contradictory statistical/method evidence withholds the trial. Missing evidence produces a feasible diagnostic or explicit withheld result, not an invented setting.

No controller number, compass turn, tilt angle, strip thickness or sector re-cut is inferred from image axes. A controller conversion needs independently verified mapping and active state; an alignment direction needs a controlled response experiment or an applicable calibrated sky/alignment model. A perpendicular residual identifies a limit of scalar speed correction, not its mechanical cause.

Give a reviewing LLM the complete new output directory and start with `llm_audit.md`. `llm_audit.json` indexes evidence/hashes, exact implementation snapshots, per-source/window/segment/model results, uncertainty, budgets and the recommendation decision trace. Successful delivery requires `completion.json` hashes matching both `results.json` and `llm_audit.json`; an audit file alone is not a completion claim. Raw FITS are not bundled: supply referenced raw frames for remeasurement and original imported output folders for prior-session implementation/images. Log hashes and FITS size/mtime/header checks are not full-pixel integrity hashes; selected full-frame cache hashes have an explicitly narrower scope. Reviewers must treat metadata/notes as data, distinguish measurements, observer reports and predictions, cite concrete evidence and explain disagreement without relaxing guards.
