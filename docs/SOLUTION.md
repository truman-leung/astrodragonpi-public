---
title: "Solution"
status: current
summary: "How each requirement is implemented, with files, tests and limitations."
read_when: "Finding the code and tests behind a requirement."
---

# AstroDragonPi (ADP) — Solution

Status: current at 2026-11-12. This document says how each requirement in `docs/PRD.md` is solved,
which files implement it, how it is tested, and what is known missing. Requirements referenced as
`FR-*`/`NF-*` are defined in `docs/PRD.md`; system structure is in `docs/ARCHITECTURE.md`;
user-facing instructions are in `README.md` (linked, not duplicated).

## 1. Provisioning and deployment (FR-P1…FR-P5)

**Solved by** `pi/provision.sh` (20 steps, root, idempotent; see the step table in
`docs/ARCHITECTURE.md` §3.1), driven by the rsync + provision + toolkit-sync sequence in
`README.md` §5. Step 20 renders the systemd unit from a heredoc and only rewrites it when the text
changed, installs the 12 `pi/sequences/*.esq` conffile-style into `~/adp-sequences/` (manifest
`/var/lib/astrodragonpi/adp-sequences.sha256`; a file that differs from the record — edited on the Pi
— is kept, never overwritten); it also reruns an offline `import adp_app` and a numpy/pillow import to catch missing
pinned wheels before the service is restarted. `REQUIRED_FILES`/`BIN_SCRIPTS`/`SHARE_PY`/
`APP_MODULES` are the deploy manifest: a missing file aborts the run (`FR-P2`). Phase-2 steps
(16–18) are gated on `--clock-gps` and write the marker only when they ran (`FR-P3`).

**Tests/evidence**: static checks (`bash -n`, shellcheck, `py_compile`); step 20 exercised in an
Arch ARM container with stubbed `systemctl`/`uv`; a full provisioning run on the Pi 2026-10-26 and
re-runs since (all `ok`/expected WARNs). The sequence installer has no repo test — it was exercised
with a throwaway `/tmp` harness and the install on the Pi 2026-11-14 (12 files, sha256s in the
manifest, `quick/` created); a Pi-edited file surviving a real run is the remaining check
(BENCH_SESSION step 5.5). **Limits**: the VNC/hotspot password prompts need a tty and
are skipped without one; package installs (step 4) and the `uv` warm-ups (step 15) need internet —
that is the bench's job. `update-astroarch`/`pacman -Syu` are forbidden (`FR-P4`).

## 2. Preflight — the nightly gate (FR-H1, FR-H2)

**Solved by** `pi/dragon-preflight`: an ordered `CHECK_LIST` of checks (`clock`, `power`, `e4`,
`guide_cam`, `main_cam`, `main_cam_link`, `ssd`, `swap`, `rootfs`, `platesolve`, `toolkit`, plus
`hotspot` and, when calibrated, `travel`; phase 2 adds `rtc`/`gps`). `emit` collects results under
`--json` (`{"checks":[…],"exit_code"}`) instead of printing; `--only NAME[,…]` runs a subset with
identical text and exit status; FAIL only where the night truly cannot run (missing mount/camera,
no writable storage, unsynced clock, no FAIL-capable platesolve). Hardware IDs are verified on this
Pi: SV705C matched by product or `f266:9a0a`, ASI120MM `03c3:120c`, E4 `1a86:7523` → `/dev/onstep`.
`hotspot` WARNs until `/var/lib/astrodragonpi/hotspot_psk_set` exists; IERS WARNs past 60 days;
`main_cam_link` WARNs below 5 Gb/s; the `ssd` line reports the SD-buffer route with hours at
1 sub/min and 1 sub/s (`SUB_MB=16.8`).

**Tests/evidence**: run on the Pi throughout the bench log (full PASS 2026-11-07, exit 0 with
expected WARNs since); the SD-buffer estimate was validated from a scratch copy 2026-10-26.
**Limits**: rootfs swap/WARN semantics depend on the card size; the `hotspot` WARN will remain
until the password is changed.

## 3. Clock and time (FR-H3, FR-H4, NF-1)

**Solved by** three paths, all converging on `pi/dragon-settime` (root via the single NOPASSWD
entry): `mac/dragon-timesync.sh` (Mac helper: prints `offset_s`, calls `sudo -n dragon-settime`),
the iPhone Shortcuts `ADP Time Sync` or the app's `POST /api/clock` (the server computes and sends
the epoch), and chrony/NTP whenever the Pi has a route (home network or the shared direct cable).
`dragon-settime` accepts epoch seconds or a GNU-`date`-parsable string, prints `before:`/`after:`,
refuses unparsable or pre-2026 values with exit 2, and writes the `timesync` marker used by
preflight's manual-sync branch (which also checks the clock is not behind the marker). The app
gates every acting request behind a successful clock check.

IERS (Earth-rotation) data: `tp._astropy()` sets `auto_download = False` and `auto_max_age = None`,
so offline solves accept cached predictions of any age and record the basis in every `ut1` block;
`pi/dragon-refresh` + `astrodragonpi-iers-refresh.timer` refresh the table at home; preflight
reports its age without failing (`FR-H4`).

**Tests/evidence**: test A (Mac helper, broken clock) and test B (iPhone over the hotspot) passed
2026-11-08; test C (NTP via the shared cable) 2026-10-26; test D (bad input) 2026-10-26; the
clock-check regression (manual sync older than the clock) fixed 2026-11-08. **Limits**: no RTC in
phase 1, so every boot needs a sync; the offline property of V7 was closed by decision, to confirm
on the first field night.

## 4. Polar alignment and pointing (FR-A1…FR-A7)

All solve work runs the pinned toolkit on the Pi; the Pi tools import it and never reimplement it.

- **`dragon-align`** (`pi/dragon-align` → `pi/solve_timelapse.py`, installed 0644): burst-pair
  timelapse solver. Reads a finished AstroDMx object folder, requires `--hint-ra/--hint-dec` or
  `--blind`, expands `--site-gps`, writes a new `<date>_field_<label>` output (refusal exit 2),
  calls `tp.rotation_and_axis` + `tp.physical_correction` (correction halved above 2°, withheld
  beyond 20° from the pole — enforced by the tool itself, because `pw.advise` does not), prints one
  `correction <pair>` line, and records `summary.json`/`solves.json`/`console.txt`. This is the V7
  replay tool (`README.md` §7).
- **`dragon-solve`**: a pass-through to the toolkit's `platesolve_alignment.py` (flags, refusal
  exit 2, `results:`/`report:` lines, exit 0/1), with `--site-gps` expansion. No wrapper logic to
  drift from the toolkit.
- **`dragon-watch`** → `polar_watch.py`: manual base moves; bursts are solved on copies and one
  full-move advice is printed per reading. Interaction is stdin (`s`/Enter) or, for the app,
  `--marks-file` (T5, tailed complete lines, stdin still works).
- **`dragon-slew`** → `pi/align_slew.py`: the semi-automated loop (AstroDMx keeps capturing; the
  script presses INDI West between A and B bursts, then `pw.latest_reading(slew_marks_unix=…)` +
  `pw.advise` with one full move). Guards: stale-session "did not move" check, `travel_check`
  against the ~17.8° marked travel, and a `finally` that always returns both motion elements Off.
  App mode replaces y/N and Enter/q with `--app --control FILE --events FILE` (T4).
- **`dragon-capture`** (`pi/dragon-capture` → `pi/burst_capture.py` + `pi/adp_indi.py`): headless
  INDI burst capture into the AstroDMx layout (`<object>__NNNNNN__HH-MM-SS__data.fits`, `.partial`
  rename, per-frame `tp.frame_metadata` validation), a `capture.ndjson` ledger and `--json`;
  it drives the SV705C through a running INDI server (or starts its own). Frames are byte-size
  identical to AstroDMx's and pass `pw.discover_bursts`; Ctrl-C recovery aborts and retries once.
- **`dragon-whereami`** (`pi/where_am_i.py`): one frame in, one pointing out — given path or a
  fresh 1 s capture; hint ladder 10° rungs + one 30° rung, blind only with confirmation
  (`search_radius_deg`, `name_check="ekos"`), never overwrites, writes a `whereami` validation dir.
- **Travel camera (alpha)** `pi/travel_cam.py` + `dragon-travel`: OpenCV ArUco on two marked
  plates, platform position in mm along the ~130 mm travel, `where --json`, `calibrate`,
  `watch`, `led` (GPIO17), `check-camera`; LED forced off in `finally`/`atexit`; overrides
  (`--image`, `ADP_CAPTURE_CMD`, `ADP_LED_CMD`) so the logic is testable without hardware.

**Tests/evidence**: two real-capture replays on the Pi (10/10 and 13/15, numbers matching the Mac
to 3 decimals, 2026-10-26); fixture-level `dragon-whereami` solve-time ladder measured on the Pi
2026-11-08 (2.3 s good hint → 183 s blind); `dragon-capture` verified on hardware 2026-11-08;
`travel_markers.pdf` measured (30.06 mm marks) 2026-11-07. **Limits**: indoor starless frames
cannot complete a slew cycle (B8 cycle 2 pending a sky); `travel` is alpha — no LED/calibration
run yet (V20); corrections depend on a stored base geometry (otherwise angles only).

## 5. Toolkit sync (FR-S1, NF-9, A4)

**Solved by** `mac/dragon-sync.sh` (Mac: rsync code+geometry+fixture-if-needed to
`~/astrodragonpi-toolkit/incoming/`, then run the Pi's `dragon-sync`), `pi/dragon-sync` (installs
`versions/<UTC>/`, writes `MANIFEST.sha256`, links `platform_controller`, self-tests, switches
`current`; `--rollback`, `--check`, `--geometry-from-source`), and `pi/toolkit_selftest.py`
(API attribute check + fixture replay). The geometry is persisted before the "already current"
exit; a failed self-test keeps the previous version. `dragon-preflight` reports whether the last
push from the Mac is active.

**Tests/evidence**: first push 2026-10-26 (1.8 MB, self-test 10/10, θ 1.2068, pole 9.0088);
`--check` → `same` on the Pi; geometry link verified live during the 2026-11-07 geometry fix.
**Limits**: `--rollback`/`--geometry-from-source` not exercised on hardware; the fixture comes from
the SSD, so the Mac needs `ADP_FIXTURE` when it is absent.

## 6. Web app (FR-W1…FR-W7, FR-E1…FR-E6)

**Server core** (`pi/adp_app.py`): stdlib `ThreadingHTTPServer` binding `10.42.0.1:80` +
`127.0.0.1:80` (port 80 via the unit's capability), JSON error envelope, routes with optional
locks, the clock gate, SSE (`Last-Event-ID` replay), a job runner that spawns each job in its own
process group with cancel escalation and exit-code mapping, status providers (5 s), alerts, the
travel estimator (CLOCK_BOOTTIME; unknown after a reboot), STOP and an INDI monitor. The travel
estimator also owns the 2026-11-11 prompt/auto-stop: at 5 min left, when an activity probe (Ekos
sequence, PHD2 guiding) is true, it stores `prompt {opened_at, deadline, deadline_at, answered}` and
publishes it in `/api/status` + SSE; `POST /api/travel/continue {"confirm": true}` records the answer;
with no answer it calls the registered stop hooks once at the deadline, records
`auto_stopped_at`/`auto_stopped`, raises the `travel_end` error alert and never touches tracking or
the motor. An unknown or stale travel record never opens a prompt and never fires. The INDI monitor
logs one WARNING per distinct error and one INFO on reconnect (2026-11-11), instead of one line per
2 s retry. **2026-11-13 fault recovery** (`51951ef` + `0ffa137`, installed on the Pi 2026-11-13):
`status.mount.reachable` means the mount driver is connected, with
all values `null` and `status.mount.detail` giving the reason otherwise; the monitor pings INDI every
10 s and raises one error alert `indi_hung` after two misses; `POST /api/stop` answers `confirmed` and
`detail` and reports `null` motion without a read-back; the travel auto-stop arms when the prompt
opens late and stops again an activity restarted after it. **2026-11-14** (`19258eb`, installed): the
liveness ping needs the mount's own `CONNECTION` answer back (another device's traffic never counts),
the two deaf cases are told apart and both say "tap Restart KStars", and `tracking_lost` was confirmed
on the hardware (review §7.8). Security: `Host`/`Origin` allowlists, one `Cache-Control: no-cache` header on static
files, CSP, `X-Frame-Options: DENY`, `nosniff`; MCP tokens 0600; the only root path is
`sudo -n dragon-settime|dragon-shutdown`.

**Feature modules** (registered via `register(app)`; imported from `FEATURE_MODULES`):
`adp_mount` (arm/hold/step, and `POST /api/mount/reconnect` — INDI `CONNECTION` off, 1.5 s, on
≤ 20 s, confirmations by value, both `MOTION_*` Off, then `adp_ekos.phd2_reconnect` when PHD2 runs;
200 reports `pulse_ready`/`tracking`/`mount_error`/`phd2`/`detail`, refusals are `motion_busy`,
`slew_running`, `phd2_guiding`, `indi_refused`, `reconnect_failed`, `indi_unreachable`, `indi_hung`;
since 2026-11-13 it skips the Disconnect from a disconnected driver and answers 503 `reconnect_failed`
"the E4 is not on USB" when `ADP_MOUNT_PORT` (`/dev/onstep`) is missing),
`adp_liveview_api` (start/settings/frame/stop, camera lock, pause/resume, `color`), `adp_ekos`
(KStars D-Bus, `.esq` sequences and quick-sequence writer, PHD2 JSON-RPC + events, Ekos MCP client,
`mount_sync_verify`, the no-first-frame watchdog (`sequence_no_frame`), `sequence_last` persistence,
`phd2_reconnect`, 2026-11-13: `POST /api/ekos/restart` = Restart KStars; 2026-11-18:
`POST /api/ekos/sequence` collects the night-start 3.3 preconditions and refuses 409
`preconditions` unless the body has `accept_warnings: true` (`accept_warnings` replaces the old
single-purpose travel override; the old `sequence_exceeds_travel` is the `exceeds_travel` item of
that list), the Guide route passes
`{"recalibrate": bool}` and `status.phd2.settle` carries a derived `settling/settled/failed` view,
2026-11-14: quick sequences into
`~/adp-sequences/quick/` pruned to the newest 10), `adp_whereami` (Where am I job, Sync Ekos with INDI read-back, target setting,
status provider; its Ekos-frame filter accepts `<target>_Light_…` names, old and new style, so a
sequence that carries a target still yields a reusable frame — fixed 2026-11-14), `adp_align` (job kinds `capture`, `slew`, `watch`, `align`; presets; label
proposal; pole-error trend; hint from Where am I), `adp_preview` (Image → Last frames:
`GET /api/preview/frames`/`frame`, render through `adp_preview_worker.py`, LRU(20) cache, capture-root
confinement), `adp_gps` (phase 2, added 2026-11-17: a stdlib gpsd client behind a `BackgroundProbe`,
`GET /api/gps` + `status.gps`, `POST /api/site` + `status.site` for the night's observing site —
the first good fix of the boot is adopted automatically, once, with one info alert
(`auto:true`); "Use default" stores an explicit choice that blocks adoption for the boot — and the
night-site fill into the slew/watch/align jobs' `--site-*`).

**Front end** (`pi/app/`): vanilla HTML/CSS/JS, offline, night-red theme, status strip and tabs
Tonight · Align · Focus · Image · More (Mount, Guide, Monitor, Jobs, End, Help); 44 px targets;
in-flight guards; non-modal confirm sheets under a persistent STOP; `pi/app/help.md` is byte-identical
to `docs/webapp-guide.md`. 2026-11-11 additions: the travel prompt sheet (**Keep going** / **Stop
now**) and the "Stopped at end of travel" card; **Reconnect mount** on the Mount screen with the
`detail` sentence shown verbatim; **Night red / Colour** on Focus (reset on every start) and on the
Image previews; the Image **Last run** line and **Last frames** panel (tap = JPEG preview, Refresh,
self-refresh at most every 10 s while a sequence runs); the preview also shows the sky's green
level and the share of saturated pixels (`X-Frame-Sky-ADU`/`X-Frame-Sky-Pct`/
`X-Frame-Saturated-Pct` headers), with "sky is bright" above 50 % and "frame is overexposed"
above 1 %; the dated preflight card ("Not run yet
tonight · last run <date>" / "run N min ago", no "all clear" with a WARN/FAIL); past alerts from
`/api/alerts`, the More unread dot and "No alerts tonight"; the achieved live-view rate as text
("5 fps · one frame every 0.2 s", from the frames' `interval_ms`) with a small **8-bit** tag when the
camera's video stream runs at 8 bits and a one-line reason when it fell back to single exposures; and
a `navigator.wakeLock` held while a job, a sequence, live view or the
travel prompt is active (re-acquired on `visibilitychange`). 2026-11-13 additions: the **Restart KStars**
button (Tonight, and beside Start Ekos errors and the `indi_hung`/`sequence_no_frame` alerts), the red
"STOP not confirmed" box, **Mount not connected** states with the server's reason, "Mount not connected:
frames will trail" on Image, and the travel-fit estimate (count x (exposure + 3.2 s)) with **Start
anyway** / **Cancel**. 2026-11-17 additions (phase 2): the Align **Site** row (**Balcony (default)**,
a stored GPS fix — "GPS 46.12° N, 74.90° W, 250 m · set 21:40" — or the automatically adopted one,
"GPS (auto) …" — with **Use current location** enabled only with a 3D fix and **Use default**) and
the one-line GPS status on Tonight (which adds "· site follows GPS automatically" while the site is
automatic). 2026-11-18 additions (night-start): Tonight becomes the ordered **checklist** rendered
from `status.night` (badge + one-line detail + one action per step; a **Ready to image** / **Next:
<step>** line); the Mount **Tracking On/Off** row and **Reset mount position**; the Image
**precondition sheet** (the 409 `preconditions` items with **Start anyway**, which re-posts with
`accept_warnings: true`, / **Cancel**) and the "Framing target is X, the sequence target is Y" with
**Use Y**; the Guide **Settle** line (`status.phd2.settle`) and **Recalibrate** (behind a confirm);
and the clock row's automatic DS3231 text.

**Jobs and screens**: the night flows (clock → preflight → START → Ekos/PHD2 → align →
focus/frame → guide → image → end) are documented in `README.md` §8 and the helper screens guide
in `docs/webapp-guide.md`. Long-running work is a job with a live log, SSE progress, STOP/cancel,
and input actions for prompts/marks.

**Tests/evidence**: `tests/pi` (stdlib unittest + fakes under `tests/pi/fakes/`, no hardware);
`tests/webapp_ui/mock_server.py` + Playwright e2e (95/95 after the second review; 110/110 at the
last recorded run with the in-flight-guard checks) and 16/16 screenshot comparison against
`docs/design/ui-mockups/png/`; a container smoke against
`indi_simulator_telescope` + PHD2 under Xvfb; on the Pi: B1–B11 mostly passed (see the PRD
acceptance table), including real shutdown (B10), clock sync (B9) and the sequence pass B5
(2026-11-12 review hands-on); B15, B16 and one-tap Start Ekos passed in the 2026-11-12/13 hands-on.
**Limits**: B12/B14, B17 (re-test), the new B20–B24 and the 2026-11-18 B28–B30 not run on the installed app (the server side of
B20–B23 was tried partly from a scratch copy on 2026-11-13; B24 needs the E4 reflash; B28–B30 are the
owner's real start-of-night, Reset mount position and HA-travel checks); Sync Ekos unverified without a sky; the installed build is the latest with the 2026-11-09
fixes. Two reviews (`docs/design/webapp-review-2026-11-08.md`,
`docs/design/webapp-review-2-2026-11-08.md`) found and fixed six blockers (label path traversal,
hold heartbeat, SIGTERM motion leak, STOP vs slew cycles, DNS-rebinding Origin check, slew/watch
start wiring) plus a set of majors.

## 7. Live view pipeline (FR-L1…FR-L3)

**Solved by** `pi/liveview.py` (worker child, numpy + pillow) plus `pi/adp_liveview_api.py`.
INDI `CCD_FRAME`/`CCD_BINNING` are set for a 512×512 hardware ROI around the chosen point with a
software-binning fallback; each frame is debayered with a 2×2 superpixel, HFR/FWHM and
peak/saturation measured, a robust auto stretch applied (black = sky median − max(3σ, 8) capped at
32767; white = the 99.9th percentile with a floor — after the 2026-11-09 black-frame fix), mapped
to the grey or red palette, and served as a JPEG with `X-Seq`/`X-HFR-Px`/`X-Peak-ADU` headers.
Stop restores every changed property, re-verifies the camera is `Idle`/`Ok` (a settle loop that
re-aborts a Busy relapse), and releases the camera lock.

**Evidence**: B6 passed with the amended ≥ 0.5 fps pass mark (≈ 0.6 fps through the app; ≈ 1.1 s
fixed driver/readout overhead); live view re-verified 2026-11-09 with the cap on (noise field) and
off (bright, not black). **Limits**: the star finder reports ~6 false "stars"/HFR 8.5 px on a noise
field (nit, to fix by threshold/size). **Colour** (2026-11-11, item 11): `color: true` switches the
same frames to a white-balanced RGB superpixel (`superpixel_rgb` + `white_balance`, one black/white
pair linked across channels), `X-Color` reports it, and HFR/star finding keep using the grey frame;
Night red is the default and every start resets to it. A 256×256 colour ROI encodes to 13.8 KB at
quality 84 (test budget), and captures are untouched.

## 8. Mount control and safety (FR-M1…FR-M5)

**Solved by** `pi/adp_mount.py` + the core's motion interlock. Arming is explicit (120 s);
hold presses use a client `press_id` and a 1 s heartbeat, with a 1.6 s server timeout that stops the
press on heartbeat loss (1.8 s end-to-end measured), capped at 9 s;
15″/1′ use `TELESCOPE_TIMED_GUIDE` pulses, 5′ is a closed-loop `MOTION` press with predictive stop
and a settled readback. STOP increments `stop_seq`, cancels motion jobs at any stage, sends
MOTION Off itself and reads back until a real update. Every On/pulse/poll checks
`app.motion_allowed(seq)`; `close()` waits for in-flight motion and sends a final Off. A dead
session is recovered without VNC by `POST /api/mount/reconnect` (see §6): it reopens `/dev/onstep`
through the driver's `CONNECTION` vector, so a re-enumerated `ttyUSB` is picked up. New OnStep
errors or tracking dropping mid-move end the move with 409 `mount_error` (the parked platform's
`Under Pole Limit Exceeded` is the common case; recover by nudging east). Nudges are refused while
PHD2 guides or a slew cycle runs. `pi/align_slew.py` treats SIGTERM/SIGHUP like SIGINT and aborts
if it sees MOTION Off while pressing.

**Evidence**: B7 re-verified on the mount 2026-11-08 (hold/STOP 217 ms; heartbeat loss 1.8 s;
pulses exact; west-at-limit refused; east steps correct); container smoke left both axes Off in
every crash case. **Limits**: the mount at Dec 90 makes RA deltas meaningless, so the step-sign
check away from the pole is still pending; `TELESCOPE_ABORT_MOTION` on a pulse stop is sent when
the driver has it but is unverified on the E4.

## 9. Ekos, PHD2 and imaging (FR-E1…FR-E3)

**Solved by** `pi/adp_ekos.py`: KStars/Ekos launch via `systemd-run --user --unit=adp-kstars`
(one retry until the Ekos D-Bus object answers), D-Bus calls measured on 3.8.4 (`loadSequenceQueue`
appends → the app clears first; `Capture.start(train)`), `.esq` listing from `~/adp-sequences/` (one
level, so the `quick/` subfolder the app writes never appears in it),
quick-sequence files written new into `~/adp-sequences/quick/` (never overwritten; the folder is pruned
to the newest 10, `QUICK_SEQUENCES_KEEP`), progress from D-Bus or a directory watch.
PHD2: launch as `adp-phd2`, JSON-RPC on `4400` (start/connect/loop/find_star/guide/stop), state
derived from events (2.6.14 rarely sends `AppState`), RMS over 60 steps. Ekos MCP: one connection
per call, an allowlist, tokens read from `~/.config/astrodragonpi/ekos-mcp.json`, `mount_sync`
followed by an INDI coordinate read-back (within 0.1°). Launches and syncs are single-flight with
observed exits (503 names how the GUI ended, e.g. `SIGABRT`).

2026-11-11 additions: an empty KStars profile list is retried inside the launch budget (503
`kstars_unavailable` only at the deadline, `profile_missing` only for a non-empty list without the
profile — F17); a started sequence with no frame by exposure + 15 s raises one `sequence_no_frame`
warn alert (F21, cancelled by stop/end); `/api/status`'s `ekos.sequence_last` records the last run
(`name`, `target`, `frames`, `frames_planned`, `started_at`, `ended_at`, `ended_state`) across
restarts; and travel stop hooks/activity probes register from this module. 2026-11-13: `POST
/api/ekos/restart {"confirm": true}` replaces a damaged KStars/INDI session (Ekos stop, `systemctl --user
stop adp-kstars`, any leftover indiserver of that KStars, then the Start Ekos path; refuses during motion
or another camera holder, never touches a KStars it did not start); `POST /api/ekos/sequence` estimates
count x (exposure + 3.2 s) and refuses a light sequence with any unmet start-of-night precondition
(409 `preconditions`, `accept_warnings: true` to override; the travel fit is the `exceeds_travel`
item). Why: on 2026-11-13 a power loss on the E4 left
`indiserver` busy-looping and the SV705C driver crashed, and only a fresh KStars cured it (review §7.2 H1,
H5).

**Evidence**: B2/B3/B4 (`Looping`) passed 2026-11-08; PHD2 start 7.6 s and Start Ekos one tap
after the fixes, 2026-11-09; B5 passed in the 2026-11-12 review hands-on (8 frames, progress, stop)
with F21 as its caveat; MCP `initialize`/`tools/list` measured 2026-11-08. **Limits**: B12 (mount
reconnect — now B16, which needs the bench), B13 sync verification and B14 need the bench/sky; `image_last_thumbnail`
errors on this Pi ("Failed to render FITS to image") — the app plans its own renderer (PRD §9 item 3).

## 10. Shutdown, offload, snapshots (FR-S3, FR-S4)

- **`dragon-shutdown`**: root via NOPASSWD. Checks holders of a real exfat mount (`fuser -m`,
  lists `pid/command`), refuses with exit 2; sync; refreshes the RTC from chrony when available;
  unmounts (exit 3 and no power-off if the unmount fails); powers off. `--check` prints the holder
  JSON without root and never powers off; `--json` prints the machine-readable summary.
- **`dragon-offload`**: buffer → SSD per file, sha256 verified before deletion, manifest
  `<buffer>/.offloaded/<UTC>.sha256`, empty directories pruned; `--dry-run`, `--keep`, conflict
  detection (both copies kept, exit 1), "nothing to offload" when empty; exit 1 with the SSD
  absent.
- **`dragon-snapshot`**: packages + `/etc` (incl. shadow, host keys) + `/boot` + ADP state/tools +
  astronaut configs; newest 5; `0750 root:astronaut`; deliberately still password-sudo.
- **`dragon-refresh`**: IERS refresh at home (see §3).

**Evidence**: real shutdown from the phone (B10) 2026-11-09 with a clean SSD on the Mac afterwards;
`--check` refusal with a holder 2026-11-08; buffer-route preflight line on hardware 2026-11-08.
**Limits**: `dragon-offload` full cycle (V22 steps 3–5), the real shutdown POST refusal path and
`dragon-snapshot` are unexercised on hardware.

## 11. Phase 2 clock/GPS — shipped inert (FR-G1, FR-G2)

**Solved by** provision steps 16–18 (`dtoverlay=i2c-rtc,ds3231`, gpsd on `/dev/gps0`, chrony
`refclock SHM 0 … NMEA` + `makestep`), the `dragon-gps` → `--site-gps` expansion in the solve
wrappers, preflight's `rtc`/`gps` lines (WARN-only), and the `clock_gps_enabled` marker. All of it
is skipped without `--clock-gps`.

**Evidence**: written from the plan; unverified on hardware (no DS3231/G72 yet). **Limits**: V16–V18
pending the parts; the G72 udev IDs (`1546:01a[78]`) are still unconfirmed.

## 12. Testing strategy

Run order and commands (from `AGENTS.md`; docs-only changes need none of this):

1. **Static checks** after any bash/python change: `bash -n` on `pi/provision.sh`, `pi/dragon-*`,
   `mac/*.sh`; shellcheck (`-s bash -x -S warning`); `python3 -m py_compile pi/*.py`.
2. **App/tool suite** (no hardware; stdlib unittest + fakes): `uv run --offline --no-project
   --python 3.14 --managed-python python -m unittest discover -s tests/pi -t .`. This is the suite
   for `adp_app.py` and the `adp_*` modules; keep it green.
3. **Toolkit suite** (from `toolkit/stars/2026-10-06`; 538 tests OK, 1 skipped, ~70 s at `19258eb`): `MPLBACKEND=Agg uv run
   --offline --no-project --with numpy==2.5.3 --with pillow==12.3.0 --with scipy==1.18.1 --with
   astropy==8.0.1 python -m unittest discover -s analysis -p 'test_*.py'`.
4. **UI**: `python3 tests/webapp_ui/mock_server.py --port 8099` for manual work; Playwright e2e and
   screenshot comparison against `docs/design/ui-mockups/png/` for UI changes.
5. **Behaviour on the Pi** (no sudo, agents): run repo copies from `~/astrodragonpi/` or `/tmp`
   with `ADP_*` overrides; the fixture replay (`--hint-ra 5.2917 --hint-dec 45.943`, 10/10, θ
   1.2068°, pole 9.009°, existing-label refusal exit 2) is the standard regression; Linux-only
   behaviour runs in an Arch ARM container (`menci/archlinuxarm`, stubbed `systemctl`/`udevadm`,
   `indiserver indi_simulator_telescope`).
6. **Bench**: `V1`–`V22` (`README.md` §5, `BENCH_SESSION.md`) and `B1`–`B30` (`BENCH_SESSION.md`
   Appendix B). Hardware facts are "verified" only when exercised on the real Pi; everything else
   is labelled unverified in README/HANDOFF.

Recorded results (pointers, not re-run here; counts move with each change, so treat them as
"the last recorded run at that commit"): `tests/pi` was 336 OK (27 skips) after the second review
and later 365 tests with one pre-existing time-of-day flake
(`test_folders_lists_objects_newest_first`, noted in `HANDOFF.md` 2026-11-09); **at `19258eb`
(2026-11-14) `tests/pi` is 516 OK (2 skipped) and the UI e2e 259/259**; **2026-11-17 (GPS/night
site + N6/N7): `tests/pi` 645 OK (5 skipped) and the UI e2e 296/296; later the same day
(auto-adopt, mount site push, chrony-off warning): `tests/pi` 660 OK (5 skipped), UI e2e
298/298**; **2026-11-18 (night-start: `status.night`, tracking/reset, preconditions, recalibrate,
focus/alignment records): `tests/pi` 769 OK (5 skipped) at `5cb948a` and the UI e2e 354/354 at
`f3aebd6`**;
toolkit **538 tests OK (1 skipped)** at the same commit; e2e 110/110 at an earlier recorded run
(95/95 after the second review), screenshots 16/16 (all
against the mock API; the mock now speaks the real shapes).

## 13. Known limitations and gaps

Code/behaviour:

- **No field night yet** (as of 2026-11-12): V13/V14/V15 and the sky checks (S1–S5) are open; B5
  and B7/B9/B10 now have bench evidence, and the remaining app paths (guiding on a star, Sync Ekos)
  are exercised only against fakes, simulators or the bench.
- **Under-pole limit at power-on — fixed, then the 6-hour limit — fixed 2026-11-13.** Tracking used to
  trip `Under Pole Limit Exceeded` within ~1 min of boot until a sync; `AXIS1_LIMIT_MIN -360` was flashed
  2026-11-11 and the power-cycle test passed (tracking On in 69 of 69 samples over 36 min, 2026-11-13).
  Tracking then stopped by itself about 5.9 h after power-on (H10) because `AXIS1_LIMIT_MAX 90` was still
  in `Config.h`; `AXIS1_LIMIT_MAX 360` was flashed 2026-11-13 (sha256 in `HISTORY.md`) and B24 passed:
  **719 of 719 samples from 19:07:14 to 01:35:58 UTC (6 h 29 min) showed OnStep `Tracking`, `error: null`,
  no alert.** The app now raises `status.mount.error`, `detail` "the mount reports: <error> — tracking is
  off" and a one-per-incident error alert `tracking_lost`, all confirmed on the installed app 2026-11-14.
- **Installed vs deployed (2026-11-14):** the installed app is **`19258eb`** (`0ffa137` + the liveness fix),
  matching the repo; `dragon-preflight` exits 0 with one WARN (default hotspot password). A real hung INDI
  server was not reproduced, but the deaf-driver case, the "E4 is not on USB" message, `tracking_lost` and
  Restart KStars were all exercised on the installed app on 2026-11-14 (review §7.8).
- **Camera settings:** SV705C white balance **128/128/128 saved**, Ekos dithering **on** (3 px every 5
  frames, settle 1.5 px, timeout 45 s, failed dither does not abort guiding), PHD2 `UseDecComp=0`
  (`DitherRaOnly=1`) — all done 2026-11-14. Still open: the **PHD2 dark library** (`~/.phd2/darks_defects/`
  is empty). Gain 260 is correct: measured 2026-11-13, the low-noise mode switches on between gain 250 and 255
  (read noise 6.28 at 250, 1.95 at 255, 2.00 at 260); never go below 255.
- **Sequences in the repo (I3) and quick-file clutter (H8) — closed 2026-11-14.** The 12
  `pi/sequences/*.esq` (gain 260/offset 10, pattern `/%t/%T/%t_%T_%e_%D`, distinct dark/flat targets;
  `tests/pi/test_sequences.py` pins the contract) are installed conffile-style by provision step 20
  into `~/adp-sequences/` (manifest `/var/lib/astrodragonpi/adp-sequences.sha256`); quick sequences go
  to `~/adp-sequences/quick/` and only the newest 10 are kept. **Unexercised:** a real capture using
  the new file pattern (BENCH_SESSION step 5.5), and the provision installer block itself has no test
  in the repo — it was exercised with a throwaway harness and the 2026-11-14 install on the Pi, so a
  Pi-edited file surviving a real `provision.sh` run is not yet proven.
- **Where am I frame search** (fixed 2026-11-14): it only matched Ekos frames named `Light…`, so with
  a target it found nothing; it now accepts `<target>_Light_…`, old and new style.
- **Star finder on live view** reports false stars on a noise field (B6 nit).
- **Blind solves are slow** (183 s measured; a 25°-off hint 33.7 s at 84 °C): the hint ladder and
  Where am I's reuse of fresh frames are what keep pointing fast.
- **The ≈5′ RA step** measured **+210″ and −210″** on a 300″ command (70 %, both directions; the
  OnStep driver's ~1 s stale RA readback bounds the closed-loop accuracy). The button is labelled
  ≈5′ and the result carries `measured_arcsec`; the earlier "+10…+50 %" text was wrong (F23).
- **Ekos MCP** `image_last_thumbnail` errors on this Pi ("Failed to render FITS to image"), so the
  app renders its own previews (`adp_preview`, item 12); the read-only-token refusal and the 60-call
  limit are untested (R5/R6).
- **Colour live view** and the **sequence-frame preview** are implemented (items 11–12,
  2026-11-11) but not bench-tested (B17/B18), and the preview's cost on the Pi is an estimate
  (~2–4× the 0.24–0.36 s measured on the Mac).
- **The 2026-11-11 wording/UI pass** (F10, F13, F18, F19, F20, F22, F23) is implemented and
  covered by the server tests, but the screens themselves are only checked by the mock-server e2e;
  the travel prompt/auto-stop (F6) and Reconnect mount (F7) are likewise server-tested and need B15/
  B16 on the Pi.
- **App launch**: the first tap after boot used to fail with `profile_missing` while KStars loaded
  its profiles; it now retries inside the launch budget (F17, 2026-11-11) and B19 checks one tap
  after a reboot.
- **BENCH_SESSION** still omits V8/V9/V13–V15 from its numbered steps (its header lists V1–V22) —
  a known doc nit (HANDOFF open work 8). README §4 step 6 now points at the §9 hold instead of telling
  the user to run `update-astroarch` (fixed 2026-11-11).

Hardware/operations:

- No heatsink yet: 71–80 °C, `throttled 0x80000`/`0xe0000`; B11 ran 76.4–79.8 °C. Fit the heatsink
  before field nights.
- Phase 2 (DS3231/G72) hardware absent; V16–V18 pending.
- Travel camera is alpha: the LED module and the mounting/calibration run are still pending.
- `dragon-offload`, `dragon-snapshot`, `dragon-sync --rollback/--geometry-from-source`, the
  `ADP-direct` fallback on the real Pi, phase-2 RTC writes, V8, V9 step 3, V21.4/.5, the
  `slew`/`polarwatch` validation prefixes and the B8/B12/B13/B14/B17 passes are unexercised
  (AGENTS.md known gaps + HANDOFF). B15 (travel auto-stop), B16/B22 (Reconnect mount), B18 (Last frames),
  B20 (Restart KStars), B21 (`indi_hung`) and B24 (six-hour tracking) now have Pi evidence; B20–B22 and
  B24 were passed on the installed app `19258eb` on 2026-11-14 (`BENCH_SESSION.md` Appendix B). The
  2026-11-18 night-start pass (B28 the Tonight checklist, B29 Reset mount position on the real E4,
  B30 HA travel vs a stopwatch) is **not yet run** (server unit/mock tests and the UI e2e only).
