---
title: "Architecture and data flow"
status: current
summary: "How code reaches the Pi, how the wrappers call the tools and toolkit, and the layout invariant."
read_when: "Changing a wrapper, a Pi tool, a path, or how the toolkit is found."
---

# Architecture and data flow

## Project Overview
AstroDragonPi (ADP): a Raspberry Pi 4 (Rev 1.1 `c03111`, 4 GB, AstroArch 2.0.10, hostname `astrodragonpi`) that runs the whole field night — INDI/Ekos, PHD2, AstroDMx and **plate-solve polar alignment** — for an equatorial-platform Dob (FYSETC E4 / OnStepX, SV705C main camera, ASI120MM guide).

This repo is the **single source of truth** (since 2026-10-26; git, branch `main`). It holds:
- the Pi provisioning script, the `dragon-*` field commands, the Pi Python tools and the web app,
  plus the Mac helpers;
- the user guide;
- the analysis **toolkit** (`toolkit/`), imported from the DragonSSD. The separate toolkit chat (`Astrophotography`) is decommissioned.

The DragonSSD now holds only **data**: captures, validation outputs and the self-test fixture.

The repo lives on the Mac at `~/Documents/astrodragonpi/`. It is deployed to `~/astrodragonpi/` on the Pi and installed by `provision.sh`; the toolkit reaches the Pi separately via `mac/dragon-sync.sh`.

**Web app (built 2026-11-08):** `pi/adp_app.py` (stdlib server, `astrodragonpi-app.service` as
`astronaut`, `10.42.0.1:80` + `127.0.0.1:80`) plus the vanilla front end in `pi/app/` run the night
from an iPhone on the hotspot. Every command stays drivable by a program; see the patterns below and
the "Long-term goal" section of `HANDOFF.md`.

## Architecture & Data Flow
```
Mac repo pi/ --rsync--> Pi ~/astrodragonpi/ --provision.sh--> /usr/local/bin/dragon-*  (0755)
                                                               /usr/local/share/astrodragonpi/*.py (0644)
Mac repo toolkit/ --mac/dragon-sync.sh (code only + geometry; fixture from the SSD if the Pi lacks it)--> Pi ~/astrodragonpi-toolkit/incoming/
                  --pi/dragon-sync--> versions/<UTC>/stars/2026-10-06/analysis/ + MANIFEST.sha256
                                      self-test passes -> `current` symlink switches (--rollback, --keep 3)
dragon-<cmd> (bash wrapper) --> uv run (pinned, offline) --> pi/*.py --import--> toolkit tp/pw
                                                          --> astap_cli + D80 (/usr/local/opt/astap), INDI CLI (indi_getprop/setprop), libcamera `cam`
iPhone Safari --HTTP/SSE--> adp-app (astrodragonpi-app.service, astronaut, 10.42.0.1:80 + 127.0.0.1:80)
                            --> pi/app/ static, job runner -> dragon-*, adp_indi.py -> INDI, liveview.py (numpy+pillow)
outputs --> /Volumes/DragonSSD/Astrophotography/validation/<date>_{field,slew,polarwatch}_<label>/  (never overwritten);
            without the SSD: ~/adp-buffer/Astrophotography/validation/<same> (dragon-offload moves the buffer to the SSD)
```
- **Wrappers are thin:** they parse args, expand `--site-gps` via `dragon-gps`, take the date and label from the AstroDMx folder (`<YYYY-MM-DD>/<object>/<HHhMMmSSs>/`; `<object>` may contain spaces) and choose the validation root. That is the SSD when it is an exfat mount with a writable tree; otherwise the SD-card buffer, with a one-line notice on stderr. Each wrapper also:
  - refuses an existing output dir (exit 2);
  - runs Python under `uv` and `tee`s to `console.txt`;
  - exits with `PIPESTATUS[0]`;
  - deletes a fresh output dir if Python exited 2 before solving.
- **Pi tools reuse toolkit functions; they never reimplement them:**
  - `solve_timelapse.py`: burst-pair timelapse → `tp.rotation_and_axis` + `tp.physical_correction`.
  - `align_slew.py`: interactive A-frames → INDI W/E press → B-frames → `pw.latest_reading(slew_marks_unix=…)`.
  - `travel_cam.py`: ArUco markers → platform position (alpha).
  - `burst_capture.py` (`dragon-capture`): headless INDI BLOB burst capture into the AstroDMx layout, each frame checked with `tp.frame_metadata`; JSON ledger `capture.ndjson` (no AstroDMx log, so the tracking-session ingest still needs AstroDMx).
  - `iers_expiry.py`: offline UT1 table probe.
  - `toolkit_selftest.py`: API attribute check + fixture replay, used by `dragon-sync`.
  - `dragon-solve` and `dragon-watch` instead shell the toolkit CLIs `platesolve_alignment.py` and `polar_watch.py`.
- **Toolkit (`toolkit/stars/2026-10-06/analysis/`, ~60 modules):**
  - `tracking_platesolve` (`tp`): ASTAP solve-on-copy (`solve_frame` sha256-verifies the copy and re-verifies the raw file + directory listing), WCS parse, HADec attitude maths, geometry store, mm corrections.
  - `tracking_polarwatch` (`pw`): burst discovery (≤3 frames/burst; frame time = DATE-OBS + EXPTIME/2), pairing, segments, `advise` (`aligned`/`no_move`/`move`/`withheld`/`unavailable`). `tp` never imports `pw`.
  - CLIs: `platesolve_alignment.py`, `polar_watch.py`, `north_line.py`, `forecast.py`.
  - Session workflow: `tracking_session.py` + `tracking_*` modules (scipy).
  - Historical: `vega_*`/`verify_*`.
  - `tracking_capture` loads `toolkit/stars/2026-10-09/analysis/verification/check_oct09.py` at import time (via `parents[2]`), so keep that file and its path.
- **Layout invariant:** `tp.GEOMETRY_PATH = Path(__file__).resolve().parents[3]/"platform_controller"/"platform_geometry.json"`, which resolves to `toolkit/platform_controller/` in the repo. The Pi mirrors `<root>/stars/2026-10-06/analysis` + `<root>/platform_controller/`; `.resolve()` follows `current` into `versions/<stamp>/`, so `dragon-sync` gives every version a `platform_controller` symlink. Pi toolkit path: env `ADP_ANALYSIS`, default `/home/astronaut/astrodragonpi-toolkit/current/stars/2026-10-06/analysis`.
