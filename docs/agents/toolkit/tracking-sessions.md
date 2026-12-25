---
title: "Tracking sessions: running tracking_session.py"
status: current
summary: "The session JSON, commands, seeds, saturation rules, pairs and outputs of analysis/tracking_session.py."
read_when: "Writing a session JSON, running an inspection or QUICK analysis, or changing how sessions are read."
---

# Tracking sessions: running tracking_session.py

Paths and commands are relative to `toolkit/stars/2026-10-06/`.

## Reusable Future-Session Workflow

Commands below are relative to this dated directory; the implementation locates its shared helper relative to its own file. Capture/log paths inside JSON are relative to the JSON file, not the working directory. `--output` is relative to the invoking working directory; use an absolute output path when moving between directories.

```sh
PYTHONDONTWRITEBYTECODE=1 uv run --offline --no-project \
  --with numpy==2.5.3 --with pillow==12.3.0 --with scipy==1.18.1 \
  python analysis/tracking_session.py --session /path/to/session.json \
  --output /path/to/new-inspection --inspect

PYTHONDONTWRITEBYTECODE=1 uv run --offline --no-project \
  --with numpy==2.5.3 --with pillow==12.3.0 --with scipy==1.18.1 \
  python analysis/tracking_session.py --session /path/to/session.json \
  --output /path/to/new-analysis --mode QUICK
```

Each output must be new and separate from captures. No overwrite/force mode. Raw FITS/logs and historical outputs remain unchanged. Inspection saves metadata and the first eligible frame under `runs/<id>/first.png`; source seeds may be omitted only for inspection. Optional `cache_dir` must be a dedicated cache outside capture/historical-output trees; cached measurements require matching selected full-FITS hashes, metadata, settings, source coordinates, implementation dependencies and environment. Cached measurements do not bypass current recommendation/safety guards.

Minimal single-star configuration shape (the path and native-pixel seed below are illustrative, not observations or defaults):

```json
{
  "schema_version": 1,
  "session_id": "next_session",
  "runs": [{
    "id": "on1",
    "path": "captures/on1",
    "state": "ON",
    "state_source": "Recorded drive switch state",
    "epoch": "unchanged_camera_alignment_and_setup",
    "completed": true,
    "seed_xy": [200, 220],
    "operating_state": {
      "drive_setting": "record the actual setting and units",
      "alignment_mark": "A",
      "travel_start_mark": "centre"
    }
  }]
}
```

- `state` is explicitly `ON`, `OFF` or `UNKNOWN`; it is never inferred from the folder name. Record unknown provenance honestly. `completed=true` does not bypass completed-log/count validation.
- For multiple stars replace `seed_xy` with `sources: [{"id":"primary","seed_xy":[200,220]},{"id":"secondary","seed_xy":[500,400]}]`. These coordinates are examples. The same source IDs in compared runs must identify the same stars; matching names alone do not prove identity.
- Seeds refer to the first timing-eligible frame, in zero-based native X-right/Y-down pixels. `source_radius_px` defaults to 40 and sets the aperture, acquisition offset and predictive association bound; `search_radius_px` defaults to 160. Multi-star apertures must not overlap: initial source separation must exceed twice the aperture radius. Choose radii for the actual image scale/PSF; no radius is ever chosen automatically.
- Radius preflight, fragment merging and guarded continuation (user-approved). On the first selected frame, before any row is measured or further frame read, the seed profile is measured in a fixed 40 px reference aperture, independent of the `source_radius_px` it is sizing; a profile clipping at least 20 pixels there (the cloud-faded B_off speck clips 13) whose larger moment FWHM axis there exceeds `source_radius_px`/2.5 fails fast: the error names the run/source, the pinned FWHM, the clipped-pixel extent and a suggested `source_radius_px` (2026-10-12 validation: the previously splitting oct05_on, E1_off2, E0_on2, A_on, B_on and Aret_off require 42–70 px at 40 px while 80 px passes every reviewed October 5–11 seed including B_off; the pinned requirement is monotone in radius and the suggestion always passes, and a typical unsaturated ~8 px still passes at 40 px). Candidates whose centres lie within 1.5x the tracked width (recent five-row median, seed-frame width before history) of a stronger candidate are merged into it as fragments of one bloated/saturated profile and stay in diagnostics rather than competing as similar sources; genuine separate stars beyond that distance still trigger the ambiguity guard. An isolated ambiguous frame excludes only that frame: the next two selected frames must each be unambiguous, within aperture/4 of the prediction (excluding the ambiguous frame) and within 0.8–1.25x the recent history-median flux, else the source is permanently lost as before. Metadata-only inspection does not run the preflight. Larger radii are sized per run, not per session: the memory plan charges each run's own transient ROI/frame work (plus retained rows/previews/manifests) against `max_memory_mb`, so the reviewed October 5–11 runs at 80 px need no manual memory override.
- Saturated rows still flag possible moment bias, but the guard is now evidence-based. Option B (`tracking_saturation.assess_saturation`) re-centroids the same frames at 0.75x/1.25x the source aperture and fits position on time with and without the saturated-pixel count and log flux; each route must move the drift by no more than target/2 (the same threshold as centroid-method motion disagreement). Saturated rows stop vetoing numerical adjustments only when that evidence passes; they always veto when it fails, and candidate-detected blends still veto regardless. Missing rows, an inadequate aperture variant/span, or saturation change collinear with time (correlation >0.9) leaves the evidence unavailable and withholds advice exactly as before. A PSF-vs-moment comparison vetoes only when it is comparable: an available fit covering at least half the primary usable rows and half their span. PSF fits are refused on clipped saturated cores, so a brightness-selected minority is never treated as method disagreement.
- Option A — capturing for calibration (`--inspect`). Inspection writes `inspection.json` and the first eligible frame's `first.png` with the frame-wide brightest-pixel saturation status; each run's report also has a per-source **Capture saturation** section. Procedure: shorten exposure or lower gain in steps until the peak stays below about 70% of saturation (the report gives a reduction factor for a measured near-saturated peak and direction only for an already-clipped core), or seed a fainter star, then re-inspect before relying on numerical advice.
- Supported image input is uncompressed, single-primary-HDU 2-D `BITPIX=16` FITS, with standard padding, finite positive scaling, supported Bayer pattern or mono, positive binning, and explicit `ROWORDER=TOP-DOWN`. A completed AstroDMx log is required. Other FITS layouts/acquisition formats fail explicitly; platform independence does not imply every FITS format is supported.
- A unique non-AppleDouble `*_log.txt` is selected automatically; supply `log_path` when ambiguous. `DATE-OBS` with no zone is UTC; an explicit zone is converted to UTC. Each timestamp is its own exposure midpoint. No fixed local-time offset, inherited gain override or unconditional first-frame deletion. An isolated anomalous first interval is recorded/excluded without repairing the timestamp.
- QUICK defaults: `samples_per_window=16`, `window_s=30`, `max_samples=128`, `min_samples=8`, `min_window_span_s=25`, `target_px_s=0.5`. Uniform time-window selection also includes up to four initialization frames spanning at most one second. All selected frames count toward the cap, regardless of star count. When neither `max_samples` nor `budget.max_frames` is supplied, QUICK derives the sampled-read cap from the recording's populated windows plus initialization, bounded by the hard maximum of 256; a larger requirement errors with no truncation, and any explicit value is honoured unchanged.
- Every mode refuses insufficient budgets instead of silently dropping later windows. STANDARD/CAMPAIGN use 64 representative samples/window by default; DEEP measures every eligible frame. `settings.dense=true` explicitly requests dense STANDARD processing. Requested density does not override budgets.
- Cloud/edge/ambiguity/identity failures remain explicit unusable rows, with no automatic brightest-star replacement. Other declared stars continue independently. Multi-star common translation uses fixed membership and fixed reference positions; incomplete membership cannot manufacture a centroid jump.
- Proper rigid translation/rotation preserves individual trajectories and evaluates observed field locations and windows. Single-star fallback never reports zero rotation as a measurement. Two stars identify rotation algebraically but offer no redundant outlier check. Opposing source/window motions cannot be hidden by a passing aggregate. Observed-location success is not a guarantee across an unobserved field or travel range.
- Add explicit `pairs: [{"on":"on1","off":"off1","compatible":true,"basis":"document same field, pixel basis, optics, setup and local travel conditions"}]`. Add explicit `repeats: [{"a":"on1","b":"on2","compatible":true,"basis":"same marked travel interval and operating state"}]`. Neither is discovered automatically. Cross-epoch/platform/mode/source-set comparisons are withheld. Repeats require exactly matching explicit `operating_state`; this is controller-agnostic, not a fixed steps/degree schema.
- `platforms` optionally maps IDs to `{design, source, parameters, notes}`; runs then require `platform_id`. Each parameter has `{name, value, unit, basis, source}` and optional same-unit nonnegative `uncertainty`; `basis` is `measured`, `design`, or `reported`. Arbitrary design names and supplied units are preserved without guessing an effective radius, latitude, angle convention or controller mapping. Omission means no mechanical geometry is assumed.
- `operating_state` accepts scalar snapshots or provenance-bearing quantities `{value, unit, basis, source, uncertainty?}`. Use explicit units and distinguish reported values from runtime readback. `provenance` remains available for additional session/run notes.

**Is the drive speed right?** Use one ON and one OFF run plus a `pairs` entry, and read `pairs[0].projection` in `results.json`: `f_opt` is the physical-speed multiplier (1.00 is right, 1.01 means 1 % faster) and `R_opt` is the drift that no speed change removes. A recommendation also needs a repeated ON run over the same marks, declared in `repeats`.

Outputs include `session.json`, `manifest.json`, `results.json`, `report.md`, isolated `runs/<id>/run.json` and source/trajectory PNGs, plus individual diagnostics under `runs/<id>/stars/<source-id>/`. Run/source IDs are case-insensitively unique to protect evidence on macOS filesystems.
