# AstroDragonPi (ADP) — how the Pi uses the analysis toolkit

For anyone changing `toolkit/stars/2026-10-06/analysis/` in this repo. Since 2026-10-26 the toolkit
lives here (imported from the DragonSSD; the separate toolkit chat is decommissioned), so `pi/` and
the toolkit change together in one commit. This file is the list of what the Pi needs from it; keep it
in sync with `pi/toolkit_selftest.py` (`TP_ATTRS`/`PW_ATTRS`).

## What ADP is
A Raspberry Pi 4 (AstroArch 2.0.10, hostname `astrodragonpi`) that runs the whole field night:
INDI/Ekos, PHD2, AstroDMx, and **plate-solve polar alignment using this toolkit** (`README.md`, `pi/`,
`mac/`).

## How the toolkit reaches the Pi
- The Pi does **not** run the repo copy. It keeps a **pinned local copy** at
  `/home/astronaut/astrodragonpi-toolkit/current/stars/2026-10-06/analysis/` (older copies under
  `versions/<UTC stamp>/`).
- The copy changes only when the user runs `bash mac/dragon-sync.sh` on the Mac. It rsyncs
  `toolkit/stars/2026-10-06/analysis/` (code only: no `test_*.py`, `results/`, `verification/`) and
  `toolkit/platform_controller/platform_geometry.json` to the Pi's `incoming/`, then the Pi's
  `dragon-sync` copies the flat `*.py` **except `test_*.py`**, writes a sha256 manifest, and **switches
  only if a self-test passes**; otherwise the previous version stays active. `dragon-sync --rollback`
  goes back one version.
- Folder layout is mirrored on purpose: `GEOMETRY_PATH = Path(__file__).resolve().parents[3] /
  "platform_controller" / "platform_geometry.json"` resolves to `toolkit/platform_controller/` in the
  repo and is meant to resolve to `<root>/platform_controller/` on the Pi. Changing that `parents[...]`
  depth or adding other path-relative lookups breaks the Pi. On the Pi `.resolve()` follows `current`
  into `versions/<stamp>/`, so `dragon-sync` gives every version a `platform_controller` symlink to the
  persisted `<root>/platform_controller/`.
- `dragon-preflight` shows a `toolkit` line; it WARNs when the last push from the Mac did not install.
- So: **toolkit changes reach the Pi only after `mac/dragon-sync.sh`**, and only if they pass the
  self-test.

## Runtime environment (same pins as `docs/agents/toolkit/`)
`uv run --offline --no-project --python 3.14 --managed-python --with numpy==2.5.3 --with astropy==8.0.1`,
with `PYTHONDONTWRITEBYTECODE=1 MPLBACKEND=Agg`. Offline in the field. ASTAP is `/usr/local/bin/astap_cli`
(CLI-2026.09.01, aarch64) with the D80 database at `/usr/local/opt/astap` (the toolkit defaults).
`--managed-python` matters: AstroArch's system Python carries its own astropy/numpy that would shadow
the pins. A new dependency or pin change must be cached on the Pi before it can work offline; tell the
user so `provision.sh` step 15 can be updated.

## API the Pi depends on (the self-test checks that these names exist and replays one timelapse; it does not check result keys)
Pi scripts: `pi/solve_timelapse.py` (`dragon-align`), `pi/align_slew.py` (`dragon-slew`),
`pi/burst_capture.py` (`dragon-capture`), `pi/where_am_i.py` (`dragon-whereami`), wrappers
`dragon-solve` (→ `platesolve_alignment.py` CLI) and `dragon-watch` (→ `polar_watch.py` CLI).

`tracking_platesolve` (imported as `tp`):
- functions: `solve_frame`, `frame_metadata`, `rotation_and_axis`, `physical_correction`,
  `geometry_from_file`, `store_geometry`, `travel_check`, `axis_uncertainty_deg`, `iso_utc`,
  `parse_iso_utc`, `is_original_frame_name`, `file_sha256`, `ut1_basis`
- `solve_frame(…, search_radius_deg=ASTAP_RADIUS_HINT_DEG, name_check="astrodmx")` (T11, 2026-11-08,
  additive; defaults unchanged): `search_radius_deg` is the ASTAP `-r` hint-search radius (a blind
  solve keeps its own 180 and refuses a non-default radius); `name_check="ekos"` accepts an Ekos
  capture name (`Light_001.fits`, as KStars 3.8.4 writes under `ekos/<job>/`) while still refusing
  `r_*` and `._*` and still solving a byte-verified copy. `frame_metadata(path, name_check=…)` and
  `is_original_frame_name(name, name_check=…)` take the same keyword, and the solve record adds
  `name_check`/`search_radius_deg`. `pi/where_am_i.py` (`dragon-whereami`) passes both.
- `_astropy()` (private, called by `pi/iers_expiry.py` to apply the toolkit's own `iers.conf`).
- constants: `SITE_DEFAULTS`, `GEOMETRY_PATH`, `SIDEREAL_RATE_ARCSEC_S`, `MARKED_TRAVEL_DEG_DEFAULT`,
  `AXIS_FROM_POLE_LIMIT_DEG`, `_APPLEDOUBLE_PREFIX`
- result keys read: `solve_frame` → `wcs` (`crval`, `cd`, `astap_warning`), `detected_stars`,
  `raw_directory_verified_unchanged`, `elapsed_s`; `rotation_and_axis` → `theta_deg`, `interval_s`,
  `pole_error_deg`, `alt_error_deg`, `az_error_sky_deg_west`, `az_error_angle_deg_west`,
  `axis_ha_hours`, `axis_dec_deg`, `ut1`; `physical_correction` → `altitude`/`azimuth` with
  `direction`, `half_applied`, `apply_mm`, `full_mm`, `error_deg_positive_too_high` (altitude),
  `angle_error_deg_west` (azimuth), `feet_note` (altitude).
- `ut1` (added 2026-10-26, additive): `basis` (`measured`/`predicted`), `prediction_age_days`
  (0 when measured), `iers_last_measured_utc`, `iers_data_version`, `note`. Recorded in every solve
  result so the UT1 basis of a measurement is auditable.

`tracking_polarwatch` (imported as `pw`):
- `latest_reading(solved_bursts, *, site, slew_marks_unix=..., geometry=...)` — the `slew_marks_unix`
  keyword and `reading["includes_slew"]` are required by the slew tool.
- `solve_burst`, `frame_ready`, `discover_bursts`, `MAX_FRAMES_PER_BURST`, `BURST_QUIET_S`.
- reading keys: `theta_deg`, `pole_error_deg`, `pole_sigma_deg`, `alt_error_deg`,
  `az_error_angle_deg_west`, `rate_ratio`, `ut1`, plus `consistency_problems` (added 2026-10-26): a
  list of strings, one per consecutive burst pair of the newest segment whose axis disagrees with the
  longest-baseline axis (empty unless the segment has 3+ bursts). Non-empty forces advice `withheld`
  with those strings in `reason` — the platform is still settling after a move or a rewind.
- advice: `status` (`move`/`aligned`/`no_move`/`withheld`/`unavailable`), `reason`,
  `move.heading`/`move.tilt` with `deg` (added 2026-10-26), `mm`, `text` and `direction`
  (`EAST`/`WEST`, `LOWER`/`RAISE`, or `None`). For a component already within its uncertainty `deg` and
  `mm` are `0.0` and `direction` is `None`. The `text` now carries the degree figure itself ("a X deg
  clockwise turn seen from above", "LOWER the north end by X deg (inclinometer, north-south; about
  Y mm)"), so the Pi no longer appends its own `[turn: …]` suffix (`pi/align_slew.py`).
- `withheld` cases: (a) a shaky measurement — `consistency_problems` non-empty, an uncertainty large
  for the error, or a non-slew pair at an implausible rate; (b) the error is above the move threshold
  but neither component exceeds twice its own uncertainty ("re-measure").
- Printed advice texts are shown to the user verbatim; wording changes are fine.

CLIs: `platesolve_alignment.py` and `polar_watch.py` flags are passed through unchanged; new flags work
without Pi changes. `polar_watch.py --watch DIR --output DIR` is supplied by the wrapper.

- `polar_watch.py --marks-file FILE` (added 2026-11-08, T5): the file is tailed for the same marks as
  the stdin keys — a line `slew` (`s`) is "I slewed with Ekos", `move` (`m`) is "I moved the base",
  each optionally followed by an ISO UTC time (else the line is marked when read). Only complete
  lines are consumed, stdin keeps working, and without the flag nothing changes. `--once` reads the
  file once instead of tailing it. `pi/dragon-watch` passes the flag through; the web app's `watch`
  job writes the file.

## Behaviour the Pi relies on
- Raw safety: `solve_frame` solves a copy and verifies the raw file **and its directory listing**
  unchanged. Note: a frame fails if its folder gains an entry during the solve, so the Pi only uses
  frames from finished AstroDMx burst folders.
- Original-name rule (`name__NNNNNN__HH-MM-SS__data.fits`) and AppleDouble refusal. This format is now
  a contract the Pi **produces** as well as consumes: `pi/burst_capture.py` (`dragon-capture`) writes
  frames in exactly that form, validates each one with `tp.frame_metadata`, skips
  `tp._APPLEDOUBLE_PREFIX` files, and finds the next six-digit index by matching the same pattern as
  `tp._ORIGINAL_NAME_RE` / `is_original_frame_name`. Renaming the format breaks dragon-capture, not just
  the readers.
- Offline UT1 / IERS: `_astropy()` sets `iers.conf.auto_download = False` **and (since 2026-10-26)
  `iers.conf.auto_max_age = None`**, so predictions past the cached `astropy-iers-data` table's last
  measured day are accepted instead of raising "interpolating from IERS_Auto using predictive values
  that are more than 30.0 days old". **Offline plate solving has no hard deadline any more.** The
  table's last measured day is 2026-10-08 (`astropy-iers-data 0.2026.10.19`, 18 days old on
  2026-10-26), i.e. every field solve now runs on predictions; UT1 prediction drift is milliseconds
  (~0.01-0.1 arcsec), far below the ~1 arcmin attitude noise of these measurements, and each result
  records it in `ut1` (`prediction_age_days`). Refreshing is still recommended — it restores measured
  values and keeps the table current — so the Mac cache can be refreshed with
  `uv run --no-project --with numpy==2.5.3 --with astropy==8.0.1 --upgrade-package astropy-iers-data python -c "import astropy_iers_data as d; print(d.__version__)"`;
  the Pi does it itself (`dragon-refresh`, timer). Pi side (adapted 2026-10-26): `pi/iers_expiry.py`
  imports the synced toolkit, calls `_astropy()`, and prints `<version> stale-ok <last measured date>
  <age days>` (falling back to the old `<version> until|expired <date>` 30-day line when the toolkit is
  missing or still enforces the deadline); `dragon-preflight` PASSes with an info note under 60 days and
  only WARNs ("IERS predictions are N days old: run dragon-refresh at home (accuracy impact
  negligible)") above it — never FAIL; `dragon-refresh` reports the predictions and drops the old
  "works until <date>" wording.
- `AXIS_FROM_POLE_LIMIT_DEG` (20°): the Pi withholds mm corrections above it. The platesolve CLI and
  `pw.segments`' slew-pair check gate on it too, but `pw.advise` does not, so `pi/solve_timelapse.py`
  enforces it itself.
- Correction policy: `dragon-align`/`dragon-solve` use `physical_correction` (halved above 2°);
  `dragon-slew`/`dragon-watch` use polar_watch's one-full-move advice. `polar_watch`'s texts now carry
  the degrees themselves, so `dragon-slew` prints them verbatim (its `[turn: …]` suffix was removed
  2026-10-26); `dragon-align` still adds `[inclinometer: …]` and `[turn: …]` because
  `physical_correction`'s texts have no degree figures.

## Shared files
- `platform_controller/platform_geometry.json`: the Pi keeps its own persistent copy in
  `~/astrodragonpi-toolkit/platform_controller/`. `dragon-sync` copies the repo's only when the Pi has
  none; if they differ it keeps the Pi's, prints both, and replaces it only with `--geometry-from-source`.
- Output naming in `Astrophotography/validation/`: `<date>_field_<label>` (dragon-align),
  `<date>_slew_<label>` (dragon-slew), `<date>_polarwatch_<label>` (dragon-watch), plus
  `dragon-solve --output` paths. Outputs are never overwritten.
- Self-test fixture on the Pi: a copy of `2026-10-24/north-align` (10 frames). Expected replay:
  pair `00h25m41s->00h30m46s` θ 1.2068° (±0.005), pole error 9.009° (±0.05), 10/10 solved.

## If you make a breaking change
Breaking = renaming/removing anything listed above, changing return keys or units, moving files, or
changing `GEOMETRY_PATH`'s depth. Update `pi/` and `pi/toolkit_selftest.py` in the same commit and
this list with them; otherwise the self-test refuses the sync and the Pi stays on its previous
version. Additive changes (new functions, keys, flags) need nothing.
