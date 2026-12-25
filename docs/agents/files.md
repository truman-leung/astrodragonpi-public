---
title: "Important files"
status: current
summary: "What the key scripts and documents do and the constraints on each."
read_when: "Before editing provision.sh, preflight, shutdown, udev rules, sync or the main Pi tools."
---

# Important files

## Important Files
- `HANDOFF.md`: current Pi state, installed-vs-deployed, open work, the **bench log** and the app goal. Search it, then read "Pi state right now" and the newest bench-log entries; append every result or decision to it.
- `docs/README.md`: the doc index — reading order plus the status (current/historical/superseded) of every document in the repo, including `docs/PRD.md`, `docs/ARCHITECTURE.md` and `docs/SOLUTION.md`.
- `pi/provision.sh`: the single setup entry point. It pins `TRAVEL_OPENCV_PIN`; `REQUIRED_FILES`, `BIN_SCRIPTS` and `SHARE_PY` must list every new file (the app modules are `APP_MODULES`, also in `SHARE_PY`, so step 9 installs them and step 20 restarts the service when one changed). It also hardcodes `SSD_PARTUUID`. Step 6 (DragonSSD) WARNs by case — a mount point that cannot be made while the SSD device is present ("the mount point … is unusable (stale autofs mount?) … the SSD device … is attached") vs an absent SSD ("SSD not attached") vs both (N5) — and writes the fstab entry either way; the block carries `# >>> dragonssd step` markers so `tests/pi/test_provision_lists.py` runs it verbatim in a harness. Step 15 warms the live-view and preview pins (numpy + pillow) in a run of their own, apart from the travel camera's opencv set. Step 20 (`app`) mirrors `pi/app/`, **installs the 12 `pi/sequences/*.esq` conffile-style** into `/home/astronaut/adp-sequences/` (`SEQUENCE_FILES` + the `install_sequences`/`seq_manifest_set` helpers, manifest `/var/lib/astrodragonpi/adp-sequences.sha256`; a file whose Pi sha equals the recorded sha is updated, one that differs — edited on the Pi — is kept; `quick/` is created 0755 and no extra line is printed, the install shows up as `[20 app] changed`), writes the unit only when the text changed (never the `/etc/systemd/system/astrodragonpi-app.service.d/` drop-ins, so an `ADP_LIVEVIEW_STREAM_16BIT` override survives a re-run), `enable --now`/restarts the service and runs the offline `import adp_app` + live-view pin checks.
- `pi/dragon-preflight`: the nightly gate.
  - Hardware match strings are **verified on this Pi (2026-11-07)**: SV705C `f266:9a0a` (product string `SVBONY SV705C`), ASI120MM Mini `03c3:120c`. `SVBONY_USB_MATCH='svbony|f266:9a0a'` matches either form, so a port change cannot break the check.
  - `SUB_MB=16.8` drives the buffer-hours estimate.
  - The `toolkit` line compares `current` with the last push from the Mac.
  - `CHECK_LIST` is the run order (and so the line order, and the `checks[]` order under `--json`); `emit` collects instead of printing when `--json` is set. `--only` picks from those names, and naming `rtc`/`gps` runs them on a phase-1 Pi too.
- `pi/dragon-shutdown`: unmount + RTC + poweroff. `--check` (any user) lists the SSD's holders as JSON and never powers off; `--json` prints `{mount,mounted,fstype,holders,rtc,umount,poweroff,exit_code}` instead of the progress lines. Only a real exfat mount is searched for holders: `fuser -m` on anything else lists whoever holds the filesystem that *contains* it.
- `pi/99-astrodragonpi.rules`: E4 `1a86:7523` → `/dev/onstep` (**verified 2026-11-07**), G72 → `/dev/gps0` (`1546:01a7` u-blox 7, **verified on this Pi 2026-11-17**), plus the `dma_heap` and `gpiochip` rules. `provision.sh` step 17 writes `/etc/default/gpsd` with `USBAUTO="true"` and empty `DEVICES`, so the stock `25-gpsd-usb.rules` → `gpsdctl@ttyACMn` hotplug owns the receiver in every plug order (`USBAUTO="false"`/`DEVICES="/dev/gps0"` left a late-plugged dongle dead until a manual restart; measured 2026-11-17).
- `mac/dragon-sync.sh` + `pi/dragon-sync` + `pi/toolkit_selftest.py`: toolkit push, pinning, geometry persistence (`--geometry-from-source`) and rollback.
- `pi/align_slew.py`, `pi/solve_timelapse.py`, `pi/travel_cam.py`: the main Pi tools.
- `pi/burst_capture.py` + `pi/dragon-capture`: headless INDI burst capture into the AstroDMx tree (JSON ledger `capture.ndjson`), so `dragon-slew`/`dragon-watch`/`dragon-align` run without AstroDMx. `provision.sh` installs both.
- `toolkit/stars/2026-10-06/analysis/tracking_platesolve.py:74-114`: `SITE_DEFAULTS` (home balcony 45.394/−75.715), `CAMERA_DEFAULTS` (0.5001″/px), limits, `GEOMETRY_PATH`.
- `toolkit/stars/2026-10-06/analysis/observing_setup.json`: equipment provenance; only `operating_travel_limit` feeds code.
- `README.md`: user guide, 11 sections.
  - §5 covers provisioning + bench checks **V1–V22** and points at the web app pass **B1–B30**
    (spec `09-webapp-design.md` §9.2).
  - §7 covers the alignment tools; §8 the web app (Shortcuts are the fallback); §11 is
    troubleshooting.
  - Update it with every behaviour change.
- `BENCH_SESSION.md`: numbered bench runbook (steps 0–10 + phase-2/AliExpress appendix + web app
  **B1–B30** in Appendix B). Its header lists V1–V22; it still omits V8/V9/V13–V15. Keep it in step
  with README.
- `TOOLKIT_CONTRACT.md`: the API and layout the Pi needs from the toolkit.
