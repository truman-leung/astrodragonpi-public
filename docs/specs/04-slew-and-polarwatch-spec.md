---
title: "Slew and polar watch spec"
status: historical
summary: "Design of dragon-slew and dragon-watch with one-full-move corrections."
read_when: "Understanding why slew and watch correct the way they do."
---

> Historical design spec from the first ADP session (names may predate the AstroDragonPi rename: astropi -> astrodragonpi, astropi-* -> dragon-*, ASTROPI_* -> ADP_*). The code and README are authoritative.

# AstroPi semi-automated slew alignment + polar_watch wrapper (user-approved design)

User choices: (1) AstroDMx keeps capturing, the script slews; (2) also add an `astropi-polar-watch` wrapper; (3) corrections = ONE FULL move, polar_watch policy (not the halving rule).

Context: deliverables in /Volumes/DragonSSD/astropi/{pi,mac,README.md}. Existing conventions: see pi/astropi-align-timelapse (arg parsing, --site-gps expansion via astropi-gps-site, OUT naming/refusal, env vars ASTROPI_ANALYSIS / ASTROPI_VALIDATION / ASTROPI_TEMPLATE for tests, uv env `<uv> run --offline --no-project --python 3.14 --with numpy==2.5.3 --with astropy==8.0.1`, PYTHONDONTWRITEBYTECODE=1 MPLBACKEND=Agg PYTHONUNBUFFERED=1, tee console.txt, PIPESTATUS). Bash rules: local://astropi-impl-notes.md. NEVER modify toolkit files under /Volumes/DragonSSD/Astrophotography/stars/2026-10-06/analysis. NEVER write /Volumes/DragonSSD/Astrophotography/platform_controller/platform_geometry.json (it exists: L_az 390, L_alt 390, feet adjustable — read-only use is fine).

## Verified facts
- Toolkit libs: `tracking_platesolve as tp`, `tracking_polarwatch as pw` (read pw fully: frame_ready, solve_burst, pair_reading, advise, constants; and analysis/polar_watch.py make_solver for the solver(meta, hint) closure pattern).
- Why not platesolve_alignment --mode slew: with frame files present it always measures the WCS sign by overlap cross-correlation (`tp._wcs_sign_check` → `correlate_anchored` needs ≥5 % overlap); a 6° slew on a 0.30°×~0.54° field has no overlap → check fails → correction withheld. So the slew tool uses the timelapse-style analysis (same as solve_timelapse / polar_watch): `pw.solve_burst` on A and B frame sets, `pw.pair_reading(A, B, site)`, `pw.advise(...)`.
- `pw.advise` contains a tracking-rate check (RATE_SHAKY 0.9–1.1) that is meaningless for a slew pair (rotation = slew + tracking). Call it as `pw.advise({**reading, "rate_ratio": 1.0}, geometry)` with a comment, and record the true `rate_ratio` separately as `rotation_vs_sidereal` (not used for advice). Everything else (aligned ≤0.5°, no_move <2°, shaky σ rule, full L·tan move, 2σ component rule) is polar_watch's policy unchanged.
- Travel safety: `tp.travel_check(commanded_deg, confirmed_within_marks=True)` (refuses > 17.8° marked travel; warns above the advisory). Marked travel default `tp.MARKED_TRAVEL_DEG_DEFAULT`.
- INDI (libindi source, indilib/indi master, drivers/telescope/lx200_OnStep.cpp + libs/indibase/inditelescope.cpp):
  - device `LX200 OnStep`; `TELESCOPE_MOTION_WE` elements `MOTION_WEST`/`MOTION_EAST` → OnStep `:Mw#`/`:Me#`, switching Off → `:Qw#`/`:Qe#`.
  - `TELESCOPE_SLEW_RATE` elements named "0".."9" (labels 0.25x,0.5x,1x,2x,4x,8x,20x,48x,Half-Max,Max); setting "6" sends `:R6#` = 20x (OnStepX boot default guide rate).
  - `EQUATORIAL_EOD_COORD` elements `RA` (hours), `DEC`; `TELESCOPE_TRACK_STATE` elements `TRACK_ON`/`TRACK_OFF`.
  - CLI tools from libindi: `indi_getprop [-h host] [-p port] [-t secs] [-1] "dev.prop.elem"` (prints `dev.prop.elem=value`; `-1` prints value only), `indi_setprop "dev.prop.elem=On"`. indiserver port 7624 (Ekos starts it).
- OnStepX (platform_controller/ONSTEPX_REFERENCE.md "Manual moves"): every :Mw/:Me move is cut by the controller after GUIDE_TIME_LIMIT = 10 s (runaway safety); 20x moves keep tracking microsteps; one full 10 s press ≈ 1.1° of platform rotation [inference]; a stale INDI session after an E4 power cycle silently drops moves (reconnect fixes).
- [INFERENCE, must be bench-confirmed] MOTION_WEST = same direction as tracking = forward along the platform travel; MOTION_EAST = back toward the start end.

## A. `pi/align_slew.py` (installed to /usr/local/share/astropi/align_slew.py) + `pi/astropi-align-slew` (bash wrapper)

Wrapper synopsis:
`astropi-align-slew <watch_dir> [--label NAME] [--hint-ra H --hint-dec D] [--slew-deg 6] [--first west|east] [--frames 3] [--settle-s 5] [--site-gps | --site-lat X --site-lon Y --site-height Z] [--mount "LX200 OnStep"] [--rate-element 6] [--geometry-file PATH] [--travel-deg 17.8]`
- watch_dir = the AstroDMx object folder AstroDMx is writing into (any layout; frames found by rglob of original names, `._` ignored). Must exist.
- Same --site-gps expansion/conflict rules, label default basename(watch_dir), date from parent like align-timelapse (resolve with realpath), OUT=$VALIDATION_ROOT/<date>_slew_<label>, refuse if exists (exit 2), template path env ASTROPI_SLEW_SCRIPT (default /usr/local/share/astropi/align_slew.py), runs python with `--output "$OUT"` and the passthrough args, tee console.txt, exit with python rc; B5-style cleanup if rc 2 and no $OUT/solves.
- Python must be interactive (stdin from the terminal while stdout is tee'd): use PYTHONUNBUFFERED and plain input().

Python behaviour:
1. argparse (exit 2 on usage). Validate: slew-deg in (0, travel-deg]; tp.travel_check(slew_deg, marked_travel_deg=travel_deg, confirmed_within_marks=True) status refused → exit 2; frames ≥ 2; site all-or-none; hints both-or-neither. Geometry: tp.geometry_from_file(path) (None → angles only, advise reports it). Output dir: create (must not exist unless the wrapper made it empty; allow existing empty dir); write run.json (args, site, geometry, tool sha256, start time).
2. Preconditions (exit 1 with clear message): indi_getprop/indi_setprop on PATH; mount reachable (`indi_getprop -t 3 -1 "<mount>.EQUATORIAL_EOD_COORD.RA"` parses); `TELESCOPE_TRACK_STATE.TRACK_ON` is On (else "turn tracking on").
3. Safety prompt once: "Platform reset near the START (east) end of its marks, AstroDMx timelapse running into <watch_dir> (1 s frames, one every ~5 s), tracking on? [y/N]" → anything but y/yes → exit 2. This is the user's within-marks confirmation (record it in run.json).
4. Position estimate (controller degrees from the session start): pos=0. Each cycle d = west(+)/east(−) alternating starting with --first (default west). Before slewing, refuse (print, skip to prompt) if pos + signed slew would leave [0, travel_deg − 1.0] — tell the user to reset the platform to the start end and restart. Tracking adds forward drift: pos += elapsed_s × 15.0411/3600 between cycles (sidereal deg/s) — document as estimate.
5. Cycle (Enter starts it; 'q' quits):
   a. t0 = now + settle_s. Wait until `frames` complete frames (pw.frame_ready) with DATE-OBS start ≥ t0 exist (timeout 120 s → message "no fresh AstroDMx frames: is the timelapse running into <watch_dir>?" and back to prompt). These = A (newest `frames`).
   b. Slew: set `<mount>.TELESCOPE_SLEW_RATE.<rate-element>=On`; ra0 = RA. Loop presses: set MOTION_<DIR>=On, poll RA every 0.5 s for up to 9.0 s or until |ΔRA|·15 ≥ slew_deg (handle 24 h wrap), then MOTION_<DIR>=Off; sleep 1 s. After the first press, if |ΔRA|·15 < 0.1 → abort cycle: "the mount did not move: reconnect LX200 OnStep in the INDI panel (stale session after an E4 power cycle?)". Max presses = ceil(slew_deg / 0.5) + 2 → if exceeded, stop and report. try/finally ALWAYS sends MOTION_WEST=Off and MOTION_EAST=Off (also on Ctrl-C). commanded_deg = |ΔRA|·15 from the controller. t_stop = time after final Off + 1 s.
   c. B = first `frames` complete frames with DATE-OBS start ≥ t_stop + settle_s (timeout 120 s).
   d. Solve A then B with pw.solve_burst (max_frames=frames) using a solver closure like polar_watch.make_solver writing copies to OUT/solves/cycle-NN-A|B; hint chain: --hint or None (blind first solve) for A; B starts from A's last hint (RA shifted by the slew is within the 30° hint radius).
   e. reading = pw.pair_reading(A, B, site); advice as above. Print: `cycle N (<dir> <commanded>°, θ <theta>°): pole error X +/- σ deg (alt a, heading h)` then `MOVE: <heading text>; <tilt text>` or `<STATUS>: reason` (reuse advice texts verbatim). If reading None (fewer than 1 good frame in A or B) → say so.
   f. Append the cycle record (times, frames, commanded_deg, direction, pos estimate, solved/failed lists, reading, advice) to OUT/cycles.ndjson and write OUT/latest.json.
   g. Prompt: "Adjust the base as above (or not), then press Enter to measure again; q to quit". Next cycle direction flips.
6. Exit 0 after q/EOF if at least one reading, else 1. Ctrl-C: stop motion, exit 130.

## B. `pi/astropi-polar-watch` (bash)
`astropi-polar-watch <watch_dir> [--label NAME] [--site-gps | --site-lat X --site-lon Y] [any other polar_watch.py flag]` → OUT=$VALIDATION_ROOT/<date>_polarwatch_<label> (refuse if exists), runs `$ANALYSIS/polar_watch.py --watch <watch_dir> --output $OUT <rest>` in the uv env, tee console.txt (interactive Enter must still work). polar_watch.py has --site-lat/--site-lon but NO --site-height: the --site-gps expansion drops the height; a user --site-height → error "polar_watch takes no --site-height". Missing toolkit/polar_watch.py → exit 1 with the toolkit-not-found message.

## C. Integration
- provision.sh step 9: also install pi/astropi-align-slew, pi/astropi-polar-watch (0755) and pi/align_slew.py → /usr/local/share/astropi/ (0644); add them to the precondition file list.
- preflight: no change required.
- README: §7 add "Semi-automated alignment" sub-sections for both tools (synopses, AstroDMx timelapse settings: 1 s frames, 1 frame every 5 s for slew mode; 3 × 1 s every 3–5 min for polar_watch), what the output means, safety (10 s controller cut, Off on Ctrl-C, alternating direction, position estimate, reset to start end), Night workflow step 5 offers slew mode as the fast path with timelapse/polar_watch as fallbacks; bench check V19 (direction: INDI panel West press moves the platform the tracking way; then `astropi-align-slew` dry cycle indoors on the bench checks the move/stop) ; Troubleshooting entries. Mention Ekos Polar Alignment Assistant as an untested alternative (arcmin only, no mm).
