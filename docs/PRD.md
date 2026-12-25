---
title: "Product requirements"
status: current
summary: "User, problem, hardware, journeys, FR-*/NF-* requirements and acceptance status."
read_when: "You need to know what ADP must do, or a requirement ID."
---

# AstroDragonPi (ADP) — Product Requirements

Status: current at 2026-11-12. Grounded in `AGENTS.md`, `README.md`, `HANDOFF.md`, the code under
`pi/` and `mac/`, and the historical specs in `docs/specs/`. Where a spec disagrees with the code,
the code and `README.md` win; the per-document status is tabulated in `docs/README.md`.

## 1. What ADP is

ADP is the field computer for a single amateur astrophotographer: a Raspberry Pi 4 (4 GB, AstroArch
2.0.10, hostname `astrodragonpi`) that runs the whole night — INDI, KStars/Ekos, PHD2, AstroDMx and
a plate-solve polar-alignment toolchain — for an equatorial-platform Dobsonian. The operator drives
it from an iPhone over the Pi's own Wi-Fi hotspot, through an on-Pi web app, with VNC, SSH and
`dragon-*` commands as fallbacks. The Mac is kept for processing, E4 firmware flashing and the
toolkit's source of truth. This repo is the single source of truth for everything deployed.

## 2. The user and the problem

- **User:** one person, using the rig on a home balcony (default site 45.394 / −75.715,
  `SITE_DEFAULTS` in `toolkit/stars/2026-10-06/analysis/tracking_platesolve.py`) and at a nearby
  park. Field nights have not happened yet; the work so far is
  bench bring-up (see `HANDOFF.md`).
- **Problem before ADP:** the alignment analysis ran on the Mac; the Pi was driven by VNC and
  hand-typed commands; the field clock had to be pushed from a phone by hand-written Shortcuts;
  interactive prompts and text-only output blocked automation; the toolkit was edited on a
  removable SSD while the Pi ran it live.
- **What "done" gives the user:** a night that starts at the bench and continues in the field with
  no Mac needed, no internet, and no typing; a phone screen that walks the whole workflow; and
  machine-drivable commands so both the app and future scripts can run every step.

## 3. Goals and non-goals

**Goals**

1. The Pi runs a complete field night offline: capture, guiding, polar alignment, mount nudges,
   status and shutdown, all controlled from the iPhone over the hotspot.
2. Plate-solve polar alignment of the platform on the Pi (ASTAP CLI + D80 + pinned `uv` Python),
   reusing the toolkit's scientific code unchanged.
3. Raw data is never modified, outputs are never overwritten, and a lost connection never leaves
   the motor running.
4. Every capability is drivable by a program: stable exit codes, stable text vocabularies, JSON
   beside human text, and no interactive prompt without a non-interactive flag.
5. One source of truth (`~/Documents/astrodragonpi` on the Mac) deployed predictably to the Pi.

**Non-goals**

- Image processing (stacking/processing stays on the Mac; Siril work is on the SSD, not ADP).
- Flashing E4 (OnStepX) firmware — Arduino IDE on the Mac.
- Full-resolution, high-frame-rate planetary video on the Pi — deferred until bench check V15
  compares Pi AstroDMx SER capture with the Mac; until then Pi planetary is ROI-only.
- A native iOS app — a web app served by the Pi was chosen (2026-11-08) after the brief in
  `docs/specs/08-webapp-brief.md` and the design in `docs/specs/09-webapp-design.md`.
- Editing Ekos profiles, KStars settings, PHD2 profiles or AstroDMx configuration from the app —
  that stays on VNC (documented in `README.md` §6).
- Internet-dependent features in the field. The only online operations are bench operations at
  home: provisioning, toolkit sync, IERS refresh.

## 4. Hardware context

| Element | Detail (as measured / documented in the repo) |
|---|---|
| Computer | Raspberry Pi 4 Model B Rev 1.1 (`c03111`), 4 GB, AstroArch 2.0.10, kernel 6.18.52; SanDisk High Endurance 128 GB microSD; runs 71-80 °C, no heatsink yet; Rev 1.1 cannot take power over e-marked USB-C cables |
| Mount | Equatorial platform under a 200P Dob; FYSETC E4 running OnStepX 10.28w, fork mount, tracking autostart, `AXIS1_REVERSE ON`; serial `/dev/onstep` @115200 via CH340 `1a86:7523`; 12 V TalentCell |
| Main camera | SVBONY SV705C, `f266:9a0a`, 3856x2180, 16 bit, 2.9 µm, RAW16, BAYERPAT GRBG; one 1 s frame = 16 816 320 bytes (16.8 MB) |
| Guide camera | ZWO ASI120MM Mini, `03c3:120c`, 1280x960, 3.75 µm; PHD2 drives it through the native ZWO SDK (no INDI needed) |
| Optics | 200P 203 mm / 1196 mm (ASTAP-measured); main scale 0.5001″/px; guide scope 190 mm → 4.071″/px |
| Storage | DragonSSD (Lexar E300 NVMe, exFAT, label `DragonSSD`) on the powered hub, mounted at `/Volumes/DragonSSD` (same path as on the Mac); SD-card buffer `~/adp-buffer/Astrophotography` when the SSD is absent |
| Travel camera (alpha) | Pi camera v1.3 / OV5647 on the CSI port, reading two printed ArUco markers; red LED on GPIO17; `pi/travel_markers.pdf` (committed sheet verified 30 mm marks, 2026-11-07) |
| Phone | iPhone on hotspot SSID `AstroDragonPi` (Pi `10.42.0.1`); Safari, Add to Home Screen; RealVNC and the Shortcuts `ADP Time Sync` / `ADP Shutdown` as fallback |
| At home | **Ethernet only**: `end0` on the home LAN (`astrodragonpi.local`), or a direct USB-Ethernet cable to the Mac with Internet Sharing (clock + IERS). The Pi does not join home Wi-Fi (owner decision 2026-11-11), so `wlan0` always runs the `AstroDragonPi` hotspot and the phone works at home exactly as in the field |
| Phase 2 (not installed) | DS3231 RTC (time at boot) and G72 USB GNSS dongle (`/dev/gps0`, gpsd → chrony, `--site-gps`); inert until `provision.sh --clock-gps` |

## 5. User journeys

### 5.1 Bench / provisioning (at home, Mac + Pi online)

1. `rsync … pi/ astronaut@astrodragonpi.local:astrodragonpi/`, `bash mac/dragon-sync.sh` (toolkit
   push, self-tested), `ssh -t … 'sudo bash ~/astrodragonpi/provision.sh'` (first run on a tty for
   the VNC/hotspot password prompts), reboot.
2. `dragon-sync --check` → `same`, `dragon-refresh`, `dragon-preflight` → exit 0.
3. Real-data replays `dragon-align` on the two archived nights; camera/E4/USB verification; the
   numbered steps and pass criteria are in `BENCH_SESSION.md`, the checklist in `README.md` §5
   (`V1`–`V22`) and Appendix B (`B1`–`B30`).

### 5.2 A field night (as designed; no field night has happened yet)

1. **Power on** Pi bank, then powered hub (its own supply!), then the E4's 12 V.
2. **Phone joins `AstroDragonPi`** → Safari → home-screen app.
3. **Clock**: `Set Pi clock from this phone` (no RTC in phase 1); until then every acting request is
   refused with "set the Pi clock first".
4. **Preflight**: run the gate; FAILs must be fixed, WARNs understood (heat, default hotspot
   password, SD-buffer route).
5. **Start Ekos** (KStars `ADP Platform`: LX200 OnStep + SV705C; pushes time and site to the mount)
   and **Start PHD2** (ASI120MM loop).
6. **Polar align** with a choice of methods: Slew (fast) loop, Watch (manual slews), or Timelapse
   (solve a finished burst folder); `dragon-capture` can produce the bursts headlessly without
   AstroDMx. Each cycle prints the mm correction (halved above 2°; withheld beyond 20° from the
   pole); aim for < 0.5° with the toolkit's own advice shown verbatim.
7. **Focus/frame**: live view (512 px ROI around a star, HFR trend), Where am I to learn the
   pointing, Ekos Align for framing; Where am I can Sync Ekos so KStars matches the real sky.
8. **Guide**: PHD2 loop → guide; nudges are refused while guiding.
9. **Sequence**: pick a saved `.esq` or build a quick sequence; progress and stop in the app; watch
   the 71-minute platform travel estimate (a warning at 60 min, then at 5 min a **Keep going** /
   **Stop now** prompt; no answer = the server stops the sequence and guiding at zero, FR-M6).
10. **Shutdown/offload**: More → End → check SSD holders → Shut down Pi (refused with holders);
    buffer captures are moved to the SSD by `dragon-offload` with sha256 verification.

### 5.3 Between sessions (Mac)

Process the captures (Siril/external), review `validation/` outputs, update the toolkit in
`toolkit/`, re-run `mac/dragon-sync.sh` and the bench replays.

## 6. Functional requirements

Grouped by area; IDs are stable references used by `docs/SOLUTION.md`. "must" unless stated.

### Provisioning and installation (FR-P)

- **FR-P1** One idempotent script, `pi/provision.sh`, provisions a freshly flashed AstroArch card:
  identity, groups, packages, udev, SSD mount, swap, compositor, tool install, sudoers, VNC,
  hotspot + direct-Ethernet fallback, AstroDMx check, ASTAP + D80, Python pins, (phase 2 RTC/GPS),
  app install. Every step prints `[NN label] ok|changed|skipped <reason>`; re-runs print `ok`.
- **FR-P2** All deployed files come from `pi/`; `REQUIRED_FILES`, `BIN_SCRIPTS`, `SHARE_PY` and
  `APP_MODULES` must list every file so a missing deploy aborts before touching the system.
- **FR-P3** Phase-2 (DS3231 + G72) steps run only with `--clock-gps`, and stay inert otherwise.
- **FR-P4** Provisioning must never run `update-astroarch`/`pacman -Syu` (a pending Plasma update
  breaks the X11 session VNC relies on); it refuses to proceed on a non-AstroArch OS or without
  user `astronaut`.
- **FR-P5** The web app is installed and restarted by provision step 20, including an offline
  `import adp_app` check and the live-view numpy/pillow pin check.

### Nightly health gate and clock (FR-H)

- **FR-H1** `dragon-preflight` is the nightly gate: `PASS|WARN|FAIL  <check>: <detail>`, exit 1
  only on FAIL, 2 on a bad argument; `--json` prints one `{"checks":[…],"exit_code"}` object and
  `--only CHECK[,…]` runs a subset, both with identical text/exit semantics.
- **FR-H2** Hardware-optional and alpha checks never FAIL; `hotspot` WARNs until the hotspot
  password has been changed (marker `/var/lib/astrodragonpi/hotspot_psk_set`); IERS age WARNs
  above 60 days and never FAILs.
- **FR-H3** Time can be set offline from the Mac (`mac/dragon-timesync.sh`), from the iPhone
  (Shortcut or `POST /api/clock`), or by NTP over the shared cable; `dragon-settime` refuses
  unparsable or pre-2026 values with exit 2. The app gates all acting requests on a good clock.
- **FR-H4** `dragon-refresh` keeps the offline IERS table current at home; the field accepts
  predictions of any age (`iers.conf.auto_max_age = None`) and records the UT1 basis in results.

### Polar alignment, pointing and capture (FR-A)

- **FR-A1** `dragon-align <raw_object_dir>` solves a finished AstroDMx burst folder on the Pi and
  writes `<date>_field_<label>` under the validation root, never overwriting (exit 2), with
  `summary.json`, `solves.json`, `solves/`, `console.txt`; hints or `--blind` are required.
- **FR-A2** `dragon-solve` is a pass-through to the toolkit CLI (`platesolve_alignment.py`),
  including `--site-gps` expansion via `dragon-gps`.
- **FR-A3** `dragon-watch` wraps the toolkit's `polar_watch.py` for manual base moves; the app
  marks "slewed"/"moved" through a marks file (`--marks-file`) instead of stdin.
- **FR-A4** `dragon-slew` runs the semi-automated loop: AstroDMx (or `dragon-capture`) keeps
  capturing; the script slews between A and B frames and prints one full-move correction per
  cycle; app mode `--app --control --events` removes the y/N and Enter/q prompts.
- **FR-A5** `dragon-capture` captures alignment bursts headlessly through INDI into the exact
  AstroDMx layout (`<object>__NNNNNN__HH-MM-SS__data.fits`), validated per frame with
  `tp.frame_metadata`, with a JSON ledger `capture.ndjson`.
- **FR-A6** `dragon-whereami` (and the app's Where am I) solves one frame — given, captured, or
  reused from the newest burst/Ekos frame — with a 10° hint ladder and a confirmed blind solve.
- **FR-A7** Corrections use the toolkit's mm-based `physical_correction` (halved above 2°) for
  timelapse solves and `polar_watch`'s one-full-move advice for slew/watch; advice text is shown
  verbatim; corrections are withheld when the axis is beyond `AXIS_FROM_POLE_LIMIT_DEG` (20°).

### Mount motion and safety (FR-M)

- **FR-M1** Only INDI motion (`MOTION_WEST/EAST`, timed guide pulses) moves the platform; every
  motion path ends with both elements `Off` in `finally`, including on STOP, SIGTERM and app exit.
- **FR-M2** In the app, nudging requires an explicit arm (2 min), a hold press requires a 1 s
  heartbeat (stops within 2 s of loss, 9 s cap) and steps are 15″, 1′ (timed pulses) or **≈5′**
  (closed-loop press; the result carries `measured_arcsec`, and a 300″ command measures about ±210″
  on this rig). STOP cancels any in-flight move or slew cycle in under 1 s.
- **FR-M3** Nudges are refused while PHD2 guides, during a slew cycle, or while the mount is not
  tracking; a new OnStep error or a tracking drop mid-move ends the move with 409 `mount_error`.
- **FR-M4** The E4 cuts any single press after 10 s (`GUIDE_TIME_LIMIT`); the parked platform sat
  near `AXIS1_LIMIT_MIN` and tracking alone could trip `Under Pole Limit Exceeded` within ~1 min —
  a sync cleared it. Both limits were widened and the bench passed: `AXIS1_LIMIT_MIN -360` (2026-11-11)
  and `AXIS1_LIMIT_MAX 360` (2026-11-13), with **719 of 719 samples over 6 h 29 min showing tracking
  On** (B24; before the second reflash it stopped at about 5.9 h). A blipped mount session is
  recovered by `POST /api/mount/reconnect` (FR-E4), and after any mount or camera unplug or power blip
  the field rule is **Restart KStars**.
- **FR-M5** The travel estimate (71 min, START reset, warnings at 60/5 min) is an estimate; a
  reboot makes it unknown until the next reset.
- **FR-M6** At 5 min left, if a sequence or guiding is active, the server opens a travel prompt
  (`status.travel.prompt`, SSE) that the app shows with **Keep going** / **Stop now**; **Keep going**
  (`POST /api/travel/continue {"confirm": true}`) covers the current run. If nobody answers, the
  server stops the Ekos sequence and then PHD2 at zero, records `travel.auto_stopped_at` /
  `travel.auto_stopped`, raises the `travel_end` error alert, and leaves tracking and the motor alone.
  The decision lives on the server, survives an app restart, is idempotent, and is never taken from
  an unknown or stale travel record; a plain `travel_5` alert is raised when nothing is running.

### Live view and focus (FR-L)

- **FR-L1** Live view streams JPEG frames from the main camera through INDI with a 512×512 ROI
  (hardware ROI, software fallback), full settings restore, and the camera left `Idle`/`Ok`.
- **FR-L2** The pipeline debayers (2×2 superpixel), measures HFR/FWHM and peak/saturation, applies
  a robust auto stretch (night red or grey), and exposes `X-Seq`/`X-HFR-Px`/`X-Color` headers.
- **FR-L3** Live view holds the camera lock; Where am I pauses and resumes it; sequences/captures
  refuse while it runs ("camera busy"). Measured ≈ 0.6 fps at 0.5 s (the driver adds ≈ 1.1 s per
  frame) — the pass mark is ≥ 0.5 fps at 512×512.
- **FR-L4** Colour live view is opt-in (`"color": true` on start/settings, `liveview.color` in
  status, `X-Color` on frames): a white-balanced RGB superpixel of the same frames. Night red stays
  the default and is restored on every start; HFR/star finding always use the grey frame and
  captures are untouched.

### Ekos, PHD2 and imaging (FR-E)

- **FR-E1** The app starts/stops KStars+Ekos and PHD2 as systemd user units (`adp-kstars`,
  `adp-phd2`), reports their state, and never inherits its port-80 capability into the GUIs.
- **FR-E2** Sequences: the 12 ready-made files live in the repo (`pi/sequences/`) and provision step 20
  installs them conffile-style into `~/adp-sequences/` (a file edited in Ekos is never overwritten);
  the app lists the `.esq` files directly in `~/adp-sequences/` (never the `quick/` subfolder),
  start/stop via KStars D-Bus, build quick sequences that are new files in `quick/` (never overwrite;
  newest 10 kept), progress with frame n/N. Frames are named
  `<target>_<Type>_<exposure>_<date>T<time>_<n>.fits` under `ekos/<target>/<Type>/` (pattern
  `/%t/%T/%t_%T_%e_%D`).
- **FR-E3** Guiding: PHD2 start/connect/loop/find star/guide/stop; RMS and SNR on the Guide
  screen; STOP does not stop guiding or imaging (motion only). The Guide screen shows the settle
  state (`status.phd2.settle`: settling/settled/failed) and offers **Recalibrate**
  (`POST /api/phd2/guide {"recalibrate": true}`) after the Dob was moved a lot (2026-11-18).
- **FR-E4** `POST /api/mount/reconnect` recovers a dead mount session without VNC: INDI
  `CONNECTION` off (1.5 s) then on (≤ 20 s), both `MOTION_*` confirmed Off by value, then PHD2's own
  reconnect; it reports `pulse_ready`, `tracking`, `mount_error`, `phd2` and a UI sentence, and is
  refused while the platform moves, a slew runs or PHD2 guides.
- **FR-E5** Sequence-frame preview: `GET /api/preview/frames` lists the newest capture-tree frames
  (Ekos and AstroDMx/`dragon-capture`) and `GET /api/preview/frame` renders one as a JPEG (whole
  frame binned 8×, registry of the capture roots, cached); it is read-only, never takes the camera
  lock, and refuses paths outside the capture roots. The response carries the sky's green level and
  the share of saturated pixels as `X-Frame-Sky-ADU`/`X-Frame-Sky-Pct`/`X-Frame-Saturated-Pct`
  headers, shown under the Last frames picture.
- **FR-E6** Start Ekos treats an empty KStars profile list as "still loading" and keeps retrying
  inside the launch budget; only a list that is still empty at the deadline returns 503
  `kstars_unavailable`, and a non-empty list without the profile still returns 409 `profile_missing`.
  A started sequence with no frame by exposure + 15 s raises one `sequence_no_frame` warn alert.
- **FR-E7** Start-of-night (added 2026-11-18, `docs/design/night-start-2026-11-18.md`): the Tonight
  screen is the ordered checklist of the night (`status.night`, one row per step with state/detail
  and a **Ready to image** / **Next: …** line); the Mount screen has **Tracking On/Off**
  (`POST /api/mount/tracking`) and **Reset mount position** (`POST /api/mount/reset_position`, the
  cure for OnStepX's passed pole limit without a power cycle); a Light sequence is refused 409
  `preconditions` with every unmet condition (mount, tracking, position, travel, and the travel fit)
  as warnings plus guiding/alignment as information, overridable with **Start anyway**
  (`accept_warnings: true`); calibration-only sequences are exempt; the travel estimate is the
  platform's own hour angle when readable (`travel.basis: "mount"`). The app guides and warns, it
  does not block beyond the existing camera lock and clock gate.

### Web app platform (FR-W)

- **FR-W1** A stdlib-only HTTP server (`pi/adp_app.py`) binds `10.42.0.1:80` + `127.0.0.1:80` on
  the hotspot (CAP_NET_BIND_SERVICE), serves the static front end, and runs `dragon-*` as
  supervised jobs in their own process groups (cancel SIGINT → SIGTERM → SIGKILL).
- **FR-W2** JSON API with SSE (`/api/events`) and the feature-module surface enumerated in
  `docs/ARCHITECTURE.md` §9; feature modules register through `register(app)`.
- **FR-W3** Screens: Tonight (clock, dated preflight card, START, travel prompt, Ekos/PHD2), Align
  (Slew/Watch/Timelapse, results, Where am I), Focus (live view with Night red/Colour), Image
  (sequences, last run, Last frames preview), More (Mount incl. Reconnect mount, Guide, Monitor with
  the alert history, Jobs, End, Help). Red night theme; 44 px targets; alerts in-app only.
- **FR-W4** Locks (`camera`/`motion`/`solver`), a clock gate on every acting request, single-flight
  starts, and server-authoritative duplicate handling (watch marks, mount sync).
- **FR-W5** Request security: `Host` allowlist (421 `bad_host`), `Origin` allowlist (403), CSP,
  `X-Frame-Options: DENY`, `nosniff`; plain HTTP; the WPA2 hotspot password is the only lock, so
  the default `<AstroArch default>` must be changed.
- **FR-W6** The app runs with `Nice=5` and `CPUQuota=200%` (the old `MemoryMax=300M` was removed
  2026-11-11: the kernel boots `cgroup_disable=memory`, so it was never enforced, and the 50 % quota
  throttled the app's own solves/workers) and reaches root only via
  `sudo -n dragon-settime` / `sudo -n dragon-shutdown`; no new sudoers or polkit rules.
- **FR-W7** The page holds a `navigator.wakeLock` while a job, a sequence, live view or the travel
  prompt is active (re-acquired on `visibilitychange`), loads past alerts from `/api/alerts` on open
  and on return to the foreground (unread dot on More, "No alerts tonight" when empty), and shows the
  preflight card's age ("run N min ago") with "Not run yet tonight · last run <date>" when the stored
  result predates this boot and no "all clear" while any WARN/FAIL exists.

### Storage and data safety (FR-S)

- **FR-S1** Captures land on the SSD when mounted (`/Volumes/DragonSSD/Astrophotography`), else in
  the SD buffer; validation outputs follow the same routing (`ADP_SSD_ROOT`/`ADP_BUFFER` used in
  tests); preflight reports which route is live.
- **FR-S2** Raw captures are only read; outputs never overwrite (wrappers refuse existing output
  dirs with exit 2; toolkit opens completion files with mode `"x"`); a frame's directory listing
  must stay unchanged while it is solved.
- **FR-S3** `dragon-offload` moves buffer files to the SSD by copy + sha256 verify + manifest
  (`<buffer>/.offloaded/<UTC>.sha256`), deletes only verified copies, supports `--dry-run`/`--keep`
  and refuses conflicts (both copies kept, exit 1).
- **FR-S4** `dragon-shutdown` unmounts the SSD cleanly, refreshes the RTC when available, and
  powers off; it refuses (exit 2) while files are open on the SSD and never powers off if the
  unmount fails (exit 3). `--check` lists holders as JSON without root. `dragon-snapshot` takes a
  pre-update config/state snapshot (newest 5 kept).

### Travel camera (FR-T, alpha)

- **FR-T1** `dragon-travel` reports the platform's position along the ~130 mm marked travel from
  the Pi camera and two printed ArUco markers, with `where --json`, `calibrate`, `watch`, `led`
  and `check-camera`; the LED is driven off in `finally`/`atexit`.
- **FR-T2** `dragon-preflight` gains a `travel` line only once calibrated; `dragon-slew` can use
  the camera per cycle and refuses a cycle that would run off the marks.

### Phase 2 clock and GPS (FR-G)

- **FR-G1** DS3231: system time from the RTC at boot; preflight `rtc` line once enabled.
- **FR-G2** G72: `/dev/gps0`, gpsd (with chrony NMEA refclock) disciplines time offline, and
  `dragon-gps` supplies `--site-gps` for the solve tools; KStars/INDI get the site from the GPS.
  The web app reads gpsd itself (2026-11-17): the first **good** fix of the boot is **adopted as
  the night's site automatically, once** (Align Site row "GPS (auto) …", one `info` alert), and
  every slew/watch/align job started from the app then passes the matching `--site-*` flags; the
  CLI wrappers keep `--site-gps` explicit (V7/V18 replays depend on the toolkit default).

## 7. Non-functional requirements

- **NF-1 Offline field operation.** Everything in the field runs from pinned `uv` wheels, a local
  `astap_cli` + D80 database and local IERS predictions. No field feature may need the internet,
  the Mac or an account. (`uv run --offline --no-project --python 3.14 --managed-python`.)
- **NF-2 Safety invariants** (must not regress): raw files read-only; never overwrite; MOTION Off
  in every `finally`; OnStep's 10 s press cut; LED off on every exit; corrections withheld beyond
  20° from the pole; STOP always visible while motion is possible.
- **NF-3 Thermal.** The Pi runs 71–80 °C without a heatsink; the app warns (alerts ≥ 78 °C, new
  throttle bits) and refuses nothing for temperature. Budget: server `Nice=5` and `CPUQuota=200%`
  (no memory limit: the kernel boots `cgroup_disable=memory`); the app itself must stay under 10 %
  CPU. A heatsink is required before field nights (bench check V12).
- **NF-4 Stable output vocabularies.** `PASS|WARN|FAIL  <check>: <detail>`; `[NN label]
  ok|changed|skipped`; exit codes 0 ok, 1 runtime failure, 2 usage/refusal, 3 shutdown-unmount
  failure, 10/11 `dragon-sync --check`, 130 Ctrl-C. Changes to these are breaking changes.
- **NF-5 Machine-readable results.** Every tool writes JSON beside its human text (`summary.json`,
  `solves.json`, `results.json`, `run.json`, `latest.json`, `readings.ndjson`, `cycles.ndjson`,
  `capture.ndjson`; `--json` on `dragon-preflight`/`dragon-travel where`/`dragon-shutdown`). New
  tools must write JSON too.
- **NF-6 Program-drivability.** No interactive prompt without a non-interactive flag; the known
  app-mode flags are `dragon-slew --app --control --events`, `polar_watch.py --marks-file`,
  `dragon-capture` (headless), the app's clock/preflight/shutdown endpoints.
- **NF-7 Data safety of the SSD.** exFAT: no Unix modes (copies normalised), no `._*` files
  (`--exclude '._*'`), unmount cleanly before removing power (V9/V22/B10).
- **NF-8 Security posture.** Hotspot-only binding; Host/Origin allowlists; MCP tokens in a 0600
  file; no new privileged paths for the app beyond the two NOPASSWD commands. This is a personal
  instrument on a private hotspot, not a multi-user service.
- **NF-9 Idempotency.** Provisioning and syncing compare before writing; a re-run prints only
  `ok`/expected WARNs; `dragon-sync` switches versions only after the self-test passes.

## 8. Acceptance: bench checks with current status

The V checks are defined in `README.md` §5 (step-by-step in `BENCH_SESSION.md`); the B checks in
`BENCH_SESSION.md` Appendix B and `docs/specs/09-webapp-design.md` §9.2. Status below is taken from
`HANDOFF.md` and the 2026-11-12 bench review (`docs/design/repo-review-2026-11-11.md` §6); "not run"
means neither records it. A blank checkbox in `README.md` §5 is not proof of "unrun" — some checks
were passed and recorded only in HANDOFF.

### V1–V22 (hardware / field)

| Check | What it proves | Status from HANDOFF |
|---|---|---|
| V1 image sha256 | Flashed image is the published AstroArch image | Not run (open work item 8) |
| V2 preflight | The gate runs green on this Pi | Passed 2026-11-07/08: exit 0, all PASS except WARN `power` (heat, `0x80000`) and WARN `hotspot` |
| V3 mount + pulse test | Ekos→INDI→OnStep pulses agree with PHD2 | Passed 2026-11-08 (2×East +5.00 s (+75.0″), 2×West −5.00 s (−75.0″), net 0.00 s) |
| V4 guide camera | ASI120MM frames in PHD2 | Passed 2026-11-08 (PHD2 2.6.14 `Looping`, 1280x960) |
| V5 Ekos capture | Ekos writes a 16.8 MB FITS to the SSD | Passed 2026-11-08 (`ekos/Light/Light_001.fits`, 16 819 200 B) |
| V6 AstroDMx hand-off | AstroDMx on the Pi writes the expected tree | Passed 2026-11-08 (5×1 s, `bench/21h26m09s/`, `Platform = Linux (ARM64)`) |
| V7 Pi replay (offline) | Pi solves the archived night exactly like the Mac | Replay passed 2026-10-26 (10/10, pole 9.0088°, θ 1.2068°, Mac match; 13/15 on 2026-10-18). Offline precondition closed by decision 2026-11-08 (not re-run); confirm on the first field night |
| V8 Pi CLI | `dragon-solve` works end to end | Not run |
| V9 toolkit ingest + safe shutdown | Manifest ingest, shutdown refusal, clean file system | Partly: `diskutil verifyVolume` OK and `dragon-shutdown --check` lists a holder 2026-11-08; real shutdown POST refusal with a holder not exercised; `capture_manifest` ingest not recorded |
| V10 manual time sync | Mac helper, iPhone Shortcut, NTP path | Passed: Mac helper 2026-11-08 (A), iPhone 2026-11-08 (B), NTP 2026-10-26 (C) |
| V11 bad time argument | `dragon-settime` refuses garbage | Passed 2026-10-26 (test D; also from the phone 2026-11-08) |
| V12 power (30 min bench) | Runs on batteries without power faults | Not recorded in full; 5-min field-load test passed 2026-11-08 (92/92 SV705C frames, 0 USB disconnects, `throttled 0x80000` heat-only) |
| V13 first field-night loop | Full alignment loop with the Mac off | Not run (no field nights yet) |
| V14 VNC-off sequence | Sequence + guiding survive losing the viewer | Not run |
| V15 Mac planetary decision | Is Pi SER capture fast enough for full-res planetary? | Not run |
| V16 RTC holds time | DS3231 time across a power cut | **Passed 2026-11-17** (13.5 min powered off, GPS and Ethernet unplugged) |
| V17 GPS time + location | G72 fix disciplines time and site | Not complete (hardware fitted 2026-11-17; see `HANDOFF.md`) |
| V18 `--site-gps` | Solve tools take the GPS site | Not complete (hardware fitted 2026-11-17; see `HANDOFF.md`) |
| V19 slew direction + dry cycle | Direction correct; loop clean indoors | Partial: direction measured + user decision 2026-11-08; dry cycle ran cycle 1 cleanly, cycle 2 blocked by starless indoor frames (deferred to the mounted rig) |
| V20 travel camera | ArUco position within ±2 mm | Partial: camera 20/20 frames 2026-10-26, committed marker sheet verified 30 mm 2026-11-07; LED/calibration/`where`/`watch` pending (AliExpress LEDs) |
| V21 direct Ethernet | Cable without/with Internet Sharing | V21.1 passed 2026-10-26; V21.2/.3 passed 2026-10-26; V21.4/.5 never exercised |
| V22 SD-buffer + offload | Buffer route and verified offload | Partial: buffer route exercised on hardware 2026-11-08; offload `--dry-run`/`--keep`/conflict/sha256 pending (needs the SSD unplugged) |

### B1–B30 (web app)

Status below is from `HANDOFF.md` and the 2026-11-12/13/14 bench sessions. B20–B24 are the
2026-11-13 fault-recovery checks; B28–B30 (2026-11-18) are the start-of-night checklist, the
Reset mount position on the real E4 and the HA-based travel check.

| Check | What it proves | Status from HANDOFF |
|---|---|---|
| B1 install and launch | Home-screen app, status strip | Passed 2026-11-08 (user, iPhone); open nit: brief white flash on launch |
| B2 unit environment | Service env + GUI launches as `astronaut` | Passed (scratch app 2026-11-08; launch fixes installed and verified 2026-11-09: PHD2 first tap 7.6 s, Start Ekos one tap) |
| B3 Ekos start via D-Bus | Profile connects mount + camera, time/site pushed | Passed 2026-11-08 |
| B4 PHD2 start/loop/guide | PHD2 states and RMS | Loop passed 2026-11-08; guiding needs a real star (sky checks) |
| B5 Ekos sequence | Sequence start/stop, frames land | **Passed 2026-11-12** (review hands-on): second start wrote 8 frames of 16 819 200 B in the SSD `ekos/` tree about 4.9 s apart, progress `frame n of 60` correct, Stop in 0.3–0.9 s; caveat F21 — the first start after a live-view stop wrote nothing, now covered by the no-frame watchdog (FR-E6) and the B18 repeat |
| B6 live view and focus | ROI stream, settings restore, idle camera | Passed with amendment 2026-11-08: pass mark ≥ 0.5 fps (measured ≈ 0.6 fps); verified live 2026-11-09 after the stretch fix; open nit: star finder reports 6 "stars" on a noise field |
| B7 nudges, STOP, heartbeat | Timings and the under-pole limit behaviour | Passed 2026-11-08 with the fixed code re-verified on the mount |
| B8 slew loop end to end | App-driven slew cycles and results | Partial: cycle 1 clean 2026-11-08; cycle 2 needs a star field (deferred to the mounted rig) |
| B9 clock sync from the phone | `POST /api/clock` sets the clock | Passed 2026-11-09 (user, iPhone; within 1 s) |
| B10 shutdown check + refusal | Holder list, refusal, clean power-off | Passed 2026-11-09 (real shutdown; `--check` refusal 2026-11-08; real POST refusal with a holder not exercised) |
| B11 thermal and CPU | Temps/throttle under load, app CPU, alerts | Passed 2026-11-08 (76.4–79.8 °C; app ≈ 9 % CPU; heat alerts fired) |
| B12 reconnect | SSE resumes; nothing stuck On | Not run as such; **now testable 2026-11-11**: the E4-side reconnect is `POST /api/mount/reconnect` and its bench acceptance is B16 (pull the E4's USB, plug back, tap **Reconnect mount** once) |
| B13 MCP setup, tokens, Sync Ekos | Token file, tool exposure, sync accuracy | Partial 2026-11-08: MCP answers (`initialize`, 20 tools); token setup decided (keep full token; read-only mode off; untick controls except `mount_sync`); Sync Ekos unverified (needs sky) |
| B14 Where am I | Ladder, reuse, locks, timing | Not run as an app check; fixture-level: ladder + `dragon-whereami` exercised on the real Pi, timing measured 2026-11-08 (2.3 s with a good hint, 183 s blind) |
| B15 travel prompt + auto-stop (F6) | Prompt at 5 min left, then the server stops the sequence and guiding at zero | **Passed 2026-11-12** (prompt 00:41:43 with a sequence running, unanswered → auto-stop 00:46:44, `travel_end` alert, `travel/continue` afterwards 409 `travel_stopped`); B15 also passed on the old code in an earlier run |
| B16 Reconnect mount (F7) | Pull the E4's USB/12 V, plug back, one tap recovers the mount and PHD2 | **Passed 2026-11-12** (after the E4's power returned: 200 in 11.7 s, driver connected, "tap Start Ekos again" detail). On 2026-11-14 the two refusal paths were passed too (503 `reconnect_failed` "the E4 is not on USB" when unplugged; 503 `indi_hung` while INDI was deaf) and Restart KStars cured it in 17.2 s |
| B17 colour live view (item 11) | Night red ↔ Colour toggle, `X-Color`, reset on start, grey HFR | Not re-tested on the Pi (server tests + JPEG budget tests green; the red-tint fix `75767c7` is installed) |
| B18 Last frames preview (item 12) | Frame list, JPEG preview, Night red/Colour, auto-refresh, read-only | **Passed 2026-11-12** (owner, on the Pi) |
| B19 one-tap Start Ekos + hands-off hotspot (F17, F2) | After a cold boot: hotspot and app up untouched, one Start Ekos tap succeeds, app solve within 20 % of direct | Partial: the cold boot (hotspot + app hands-off) passed 2026-11-12 (owner); one-tap Start Ekos passed 2026-11-12/13 (200 in 16.4 s, 17.5 s after a KStars crash); the app-vs-direct solve timing was not re-measured |
| B20 Restart KStars (H5) | `POST /api/ekos/restart` gives fresh KStars/indiserver, mount and camera connected | **Passed on the installed app 2026-11-14** (`19258eb`): 200 in 17.2 s after the E4's USB pull, mount tracking with `Error=None`; the phone button and refusal paths still owed |
| B21 STOP not confirmed with INDI stopped (H3) | `confirmed:false`, null motion, plain-words `detail`, `indi_hung` alert | Partial: the driver-disconnected case was seen 2026-11-13 from a scratch copy; the `indi_hung` alert and its "tap Restart KStars" wording were verified on the installed app 2026-11-14 (23 s after the E4's USB pull); a really hung server was not reproduced |
| B22 mount "not connected" + the Reconnect message (H2, H4) | `reachable:false`, null values, `detail`; 503 "the E4 is not on USB" | **Passed on the installed app 2026-11-14**: nulls and the reason in `detail`, 503 `reconnect_failed` in 4 ms, and 503 `indi_hung` after the replug while INDI was deaf; the phone screens still owed |
| B23 sequence longer than the travel left (N2) | 409 `preconditions` with the `exceeds_travel` item, phone **Start anyway** / **Cancel** (server 2026-11-18: `accept_warnings` replaces the old travel override) | Server side passed 2026-11-13 from a scratch copy (60 s × 100 with 71 min left → refusal); the phone dialog still owed |
| B24 tracking still On after more than 6 hours (H10) | After the E4 reflash, `tracking` On in every sample past 6 h | **Passed 2026-11-13/14**: 719 of 719 samples (6 h 29 min) showed OnStep `Tracking` with no error; the old firmware failed at about 5.9 h |
| B27 GPS and the night site (phase 2, added 2026-11-17) | A 3D fix read by the app, adopted as the site automatically, pushed into the mount; a lost fix never moves it | Not run (unit + UI tests only); V17 proves the GPS itself |
| B28 a real start of night following the Tonight checklist (added 2026-11-18) | The ordered steps 1–11 render as one checklist whose badge/detail matches `status.night`, with the **Ready to image** / **Next: …** line | Not run |
| B29 Reset mount position on the real E4 (added 2026-11-18) | The meridian sync clears `Under Pole Limit Exceeded` without a power cycle, tracking back on, no `tracking_lost`; the Tonight position row goes unsynced and Sync Ekos restores it | Not run |
| B30 HA-based travel vs a stopwatch (added 2026-11-18) | `travel.basis: "mount"` follows the platform (tracking off = no travel, nudges counted) and falls back to `"time"` without `TIME_LST` | Not run |

## 9. Open items and future work

From `HANDOFF.md` open work, in the order the user chose:

1. **E4 reflash — done (2026-11-11 and 2026-11-13, user).** The E4 powered up believing HA ≈ −90° =
   `AXIS1_LIMIT_MIN`, so `TRACK_AUTOSTART` could trip `Under Pole Limit Exceeded` in ~1 min; a sync
   cleared it. `AXIS1_LIMIT_MIN -360` was flashed on 2026-11-11 and `AXIS1_LIMIT_MAX 360` on
   2026-11-13 (both sha256s in `toolkit/platform_controller/HISTORY.md`). **The power-cycle test passed
   (2026-11-13: tracking On in 69 of 69 samples over 36 min) and the six-hour acceptance passed**
   (719 of 719 samples, 6 h 29 min, `Error=None`; B24). Where am I → Sync Ekos is no longer required
   as a workaround.
2. **Colour live view (implemented 2026-11-11; B17 not re-tested).** Focus-screen **Night red** /
   **Colour** toggle: RGB superpixel + auto white balance, same stretch; live view only; HFR/star
   finding stay on the grey image; captures stay raw FITS; Night red is the default and is restored
   on every start (`color` on start/settings, `liveview.color`, `X-Color`). The red-tint bug
   (`75767c7`) is installed; the Pi re-test (B17) is owed.
3. **Sequence-frame preview (implemented 2026-11-11, B18 passed 2026-11-12 by the owner).** `GET
   /api/preview/frames` + `GET /api/preview/frame` render the newest capture-tree FITS (Ekos or
   AstroDMx/`dragon-capture`) server-side into a whole-frame 8×-binned JPEG (reusing the live-view
   debayer + stretch, LRU cached), shown in Image → **Last frames** with name/exposure, tap to view,
   Night red/Colour and Refresh; read-only, no camera lock.

Plus the open bench items listed in §8 (V1, V8, V9 step 3, V12 full 30 min, V13–V18, the V19/V20/
V22 remainders, V21.4/.5, B5, B8 cycle 2, B12, B13 sync, B14 app pass, B17, and the phone screens and
refusal paths of B20–B22 and the B23 dialog), `BENCH_SESSION.md` step 5.5 (the installed sequences'
first real capture with the new file pattern), and the known nits: the
white launch flash (B1), the false stars on noise (B6), no heatsink yet (V12/B11), no PHD2 dark library, and BENCH_SESSION's step list still
omitting V8/V9/V13–V15 (its header does list V1–V22).
