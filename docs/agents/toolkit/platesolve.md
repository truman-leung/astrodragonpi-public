---
title: "Two- and three-frame plate-solve alignment"
status: current
summary: "platesolve_alignment.py: commands, hard failures, slew safety, outputs and the three-frame consistency check."
read_when: "Running or changing platesolve_alignment.py or tracking_platesolve.py."
---

# Two- and three-frame plate-solve alignment

Paths and commands are relative to `toolkit/stars/2026-10-06/`.

## Two-Frame Plate-Solve Alignment

`analysis/platesolve_alignment.py` (library `analysis/tracking_platesolve.py`) measures the platform's polar-axis error — and, for a tracking pair, a local drive-rate ratio — from two plate-solved original frames. An optional third frame (`--frame-c`) adds a consistency verdict, a joint axis fit and a roll-independent centre-only cross-check (Three-Frame Mode below); two-frame behaviour is unchanged. It is analysis-only: it never commands the controller, never edits `Config.h` or `~/.config/astap/astap.cfg`, and every ASTAP run happens on a byte-identical copy inside the new output directory, with the raw frame's size/mtime/sha256 and its directory listing re-verified around each solve.

Slew pair (preferred; the commanded slew and the within-the-marks confirmation are mandatory):

```sh
PYTHONDONTWRITEBYTECODE=1 uv run --offline --no-project \
  --with numpy==2.5.3 --with astropy==8.0.1 \
  python analysis/platesolve_alignment.py --mode slew \
  --frame-a "<A original>.fits" --frame-b "<B original>.fits" \
  --commanded-slew 6 --confirm-within-marks \
  --hint-ra 18.8953 --hint-dec 33.1678 --solve \
  --output /path/to/new-output
```

Only the platform may move between the two frames. Touching the telescope or camera, even to put the target back in view, adds an unknown rotation and makes the pair useless, whatever the checks say.

Away from the home balcony add `--site-lat`, `--site-lon` and `--site-height`; without them the balcony is used.

**Known defect (found by reading the code 2026-12-25, not fixed):** this slew command fails its own "WCS sign check" when the two frames do not overlap, and a fast slew of several degrees moves the field by many frame widths. With both frames supplied, `_wcs_sign_check` fails before it looks at `--sign-attested`. A pair whose frames share stars is not affected, nor is `dragon-slew`, which does not use this check. A possible way round, not tested: solve once, then rerun without `--frame-a`, `--frame-b` and `--solve`, with `--wcs-a`/`--wcs-b` from the first output's `astap/` folder plus `--sign-attested`, only when the sign was already verified for this camera and orientation.

Tracking pair from the ASTAP GUI log lines already pasted (times are DATE-OBS + EXPTIME/2, UTC; without pixels the one-per-camera/orientation sign check needs the attestation):

```sh
PYTHONDONTWRITEBYTECODE=1 uv run --offline --no-project \
  --with numpy==2.5.3 --with astropy==8.0.1 \
  python analysis/platesolve_alignment.py --mode tracking \
  --frame-a "<A original>.fits" --frame-b "<B original>.fits" \
  --log-a "<two log lines, or a file>" --log-b "<two log lines, or a file>" \
  --time-a 2026-09-17T04:56:17.216 --time-b 2026-09-17T05:11:19.553 \
  --sign-attested "verified 2026-09-17 M57 pair" --output /path/to/new-output
```

Ask for the exact commands instead of solving (`--plan`) prints the copy+solve lines and writes `plan.md`/`plan.json`; always solve the copy, never the raw path.

- Solver auto-detection prefers `astap_cli` when it actually launches (probed with `-h`), else `/Applications/ASTAP.app/Contents/MacOS/astap`; the binary and its version are recorded. `-d /usr/local/opt/astap` (D80) and `-z 2` are always passed; `-fov 0.30` is the image height (per the ASTAP docs; the astap_cli help calls it a diameter); hint solves add `-ra/-spd -r 30`, `--blind` uses `-r 180`.
- Original captures only (`name__NNNNNN__HH-MM-SS__data.fits`); `r_*` registered frames and AppleDouble files are refused, so a solve cannot silently use shifted/rotated data.
- Hard failures (stop, no correction): scale outside 0.5 % of 0.5001″/px or the two frames differing by >0.5 %; axis more than 20° from the pole; any ASTAP WARNING/ERROR or `PLTSOLVD != T`; a WCS-sign mismatch between the predicted star shift and the measured overlap cross-correlation (tolerance max(15 px, 2 %)); fewer than 19 stars selected by the solver (11–24-star solves returned bogus 3.03″/px and 0.449″/px solutions on 2026-10-12, flagged only by an “inexact scale!” warning); a tracking-pair position step above max(6 px, 3× the interval-to-interval scatter) from the ~30 s fixed-pattern-subtracted jump check.
- Slew safety: refuses without `--commanded-slew` plus `--confirm-within-marks`; refuses a commanded slew beyond the marked travel (default 17.8° = the 130 mm end marks; `--observing-setup` derives it from the minutes figure) and advises 6–8° net slews starting near one end.
- The steps/degree note is printed only when `--active-steps-per-degree` and `--active-source` confirm the active value and its source (Config.h vs NV); it is labelled local to the pair's travel position because the C4 drive rate varies about ±2.2 %.
- Base geometry (`--l-az-mm`, `--l-alt-mm`, `--feet-adjustable`) is stored once in `../../platform_controller/platform_geometry.json` (`--geometry-update` replaces it); without it only angular errors are reported. Corrections over 2° are halved and re-measured; target total error under 0.5°. Rotating the base for azimuth means swinging its north end east for an axis pointing west — state directions in plain words.
- Outputs: `results.json` (measured/computed/assumptions labelled), `report.md` (the prompt's table plus check list), and the ASTAP copies and solver log records. The 2026-09-17 regression reproduces θ ≈ 4.300°, rate ratio ≈ 1.1406, axis HA ≈ +3.18 h / Dec ≈ 82.31°, total ≈ 7.69°, altitude ≈ +5.17° (too high), azimuth ≈ 8.10° west, and a predicted shift ≈ (−774, +1812) px against the measured (−763, +1819) px.

### Three-Frame Mode (Optional Third Frame)

Add a third original capture (`--frame-c`, or `--wcs-c`/`--log-c`/`--time-c`) for one continuous slew or tracking triplet (typical slew geometry: 0°, +3–4°, +6–8°, all inside the 130 mm marks). In slew mode `--commanded-slew` is the FULL A→C span and the travel check covers that span; `--solve` (bare) solves every supplied frame on a copy.

```sh
PYTHONDONTWRITEBYTECODE=1 uv run --offline --no-project \
  --with numpy==2.5.3 --with astropy==8.0.1 \
  python analysis/platesolve_alignment.py --mode tracking \
  --frame-a "<A>.fits" --frame-b "<mid>.fits" --frame-c "<C>.fits" \
  --hint-ra 18.8953 --hint-dec 33.1678 --solve \
  --site-lat 45.45570000000000 --site-lon -71.15000000000000 --site-height 400 \
  --output /path/to/new-output
```

- Reports every pair (A→B, B→C, A→C: θ, rate ratio, axis HA/Dec, pole error, 1′/θ uncertainty), a joint axis fit (θ²-weighted average of the three pair rotation vectors, documented in `results.json`) and a roll-independent cross-check: the small-circle fit through the three HADec frame-centre unit vectors (least-squares plane normal — it contains no camera-roll information, so an in-plane WCS/roll error that corrupts the attitude axis cannot corrupt it).
- Consistency verdict: each pair of estimates (three pair axes, joint, circle) must agree within a per-direction bound = 2·√(σᵢ²+σⱼ²), with σ = 1′/θ(rad) for the pair/joint axes and the plane-fit propagation (along-track/across-arc) for the circle; the ratio separation/bound is reported per comparison and the worst one decides. Failure reads “non-platform motion or bad solve suspected”. A three-point circle fit is intrinsically weak across the arc (its across-arc σ can be degrees at a few-degree span) and sharp along track — by geometry, not by a modelling choice; inspect the per-comparison track/radial ratios.
- Tracking mode reports the three per-pair rate ratios and their spread. The C4 drive rate varies about ±2.2 % across the marked interval, so a spread beyond ~5 % gets a warn; the report says to state it, not over-interpret a tracking triplet.
- 2026-09-17 M57 validation (`../../validation/2026-10-12_platesolve_ring3/`; dark site 45.45571 N, 71.15000 W): triplets 00:53:37/01:02:48/01:12:00 and 00:54:37/01:01:18/01:07:59 — both `ok`, consistency ratios 0.67/0.40, joint pole errors 8.16°/7.91°, per-pair rate-ratio spreads 5.6 %/4.0 %, both jump-free by the tool's own ~30 s check. Re-running the prompt's original pair (000400/001300) with the dark site vs the home balcony (identical log inputs) leaves θ and the pole error unchanged and rotates the axis HA by the longitude difference.
