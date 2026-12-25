---
title: "True-north floor line from a building edge"
status: current
summary: "north_line.py: inputs, bearing, offset direction, uncertainty and the site regression numbers."
read_when: "Running or changing north_line.py or tracking_northline.py."
---

# True-north floor line from a building edge

Paths and commands are relative to `toolkit/stars/2026-10-06/`.

## True-North Floor Line From a Building Edge

`analysis/tracking_northline.py` (library) and `analysis/north_line.py` (CLI) turn two Google Maps satellite-view clicks along a long straight building edge that is parallel to the balcony wall/railing into a true north–south (or east–west) floor line — a coarse platform heading (about 1–2°) that plate-solve alignment refines afterwards. It reads no captures and writes only to a new output directory.

```sh
PYTHONDONTWRITEBYTECODE=1 uv run --offline --no-project --with numpy==2.5.3 \
  python analysis/north_line.py \
  "45.39410276815561,-75.71519727195536" "45.39416182904141,-75.71518486061980" \
  --balcony-side W --confirm-parallel \
  --baseline-mm 1000 --output /path/to/new-output
```

- Inputs: one or more `lat,lon` pairs (supplied in pairs), the balcony side of the wall (N/E/S/W; the CLI refuses clearly without it), `--confirm-parallel` (recorded as a user assertion; warned if absent), `--click-error-m` (default 0.5 m), repeatable `--baseline-mm` (default 1000) and `--offset-error-mm` (default 3 mm).
- Bearing: the prompt's flat-earth metres-per-degree formulas give ΔN/ΔE, L and θ (0–180° east of north; `θ−90°` reported when the wall is closer to east–west). Multiple pairs combine with L² (inverse-variance-equivalent) weights, and the spread is flagged when it exceeds the combined uncertainty. Each pair is checked against an independent geodesic — `pyproj.Geod` when importable, else a stdlib Vincenty inverse (pyproj is not cached offline) — warning above 0.01°.
- Direction: α is the wall's angle to the closer true axis (N–S or E–W); the offset is `s = D·tan α` perpendicular to the wall, always the perpendicular that points away from the wall onto the balcony floor. A→B runs toward whichever wall end puts A→C exactly on the true axis, so A→C points true north/south/east/west for any wall quadrant (east or west of north) and any balcony side. Plain-language steps and an ASCII sketch (N up, E right) are printed for every requested D.
- Uncertainty: the prompt's stated worst case `atan(√2·e/L)` and the `atan(e/L)` convention behind the prompt's quoted ±4°/±1.8° figures are both reported (the prompt's own regression figures use `e/L`); the offset-measuring error is `atan(δ/D)` and the two combine in RSS.
- Assumptions are labelled, never silently dropped: the wall being parallel to the edge (user assertion), the Google-satellite georeferencing/orthorectification offset and building lean (a common offset cancels in the bearing, a rotation would not), and the design-latitude note (site 45.394° vs build 45.27889° → axis about 0.115° low, absorbed by the base tilt).
- `--record-wall-bearing` merges the measured bearing into `../../platform_controller/platform_geometry.json` as a `fields.wall_bearing` entry, preserving all existing keys and never touching the plate-solve base-geometry fields; it refuses to refresh an existing value without `--wall-bearing-update`.
- Outputs: `results.json` (measured / computed / assumptions labelled) and `report.md` (bearing table, per-D steps, sketch, error budget, assumptions, warnings); `--output` must be new or empty. 2026-10-12 site regression: pairs 8.422°/6.64 m and 8.322°/16.04 m → combined **8.34° east of north** (spread 0.09°), `s ≈ 146.5 mm` at D = 1000 mm (the prompt's ≈146 mm uses its rounded 8.3°); balcony west → A→B toward the wall's north end, offset west, A→C points true north.
