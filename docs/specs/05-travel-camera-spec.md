---
title: "Travel camera spec"
status: historical
summary: "Alpha travel-camera design: ArUco markers, LED, position in mm."
read_when: "Working on travel_cam.py or dragon-travel."
---

> Historical design spec from the first ADP session (names may predate the AstroDragonPi rename: astropi -> astrodragonpi, astropi-* -> dragon-*, ASTROPI_* -> ADP_*). The code and README are authoritative.

# AstroPi travel camera — ALPHA (user-approved; hardware not yet available)

Goal: the Pi camera (v1.3 / OV5647, 2592×1944, 1.4 µm, 3.6 mm f/2.9 fixed focus, ~54°×41° FOV) watches two printed ArUco
markers — ID 0 on the FIXED base, ID 1 on the MOVING platform part — lit by a red LED on GPIO17 (physical pin 11, GND pin 14),
and reports where the platform is along its marked 130 mm travel. No ML: OpenCV ArUco (deterministic geometry).
Everything is "alpha": untested on hardware; every hardware assumption must be overridable and flagged in README.

Deliverables in /Volumes/DragonSSD/astropi/ (conventions: see existing pi/ scripts; bash rules local://astropi-impl-notes.md;
original plan local://astropi-pi4-setup-plan.md; never modify toolkit files under Astrophotography/stars/2026-10-06/analysis).

## Contract (shared)
- Python: `pi/travel_cam.py` (installed /usr/local/share/astropi/travel_cam.py, 0644); bash wrapper `pi/astropi-travel` (/usr/local/bin, 0755) runs
  `<uv> run --offline --no-project --python 3.14 --with numpy==2.5.3 --with opencv-python-headless==<PIN> --with pillow==12.3.0 python travel_cam.py "$@"`
  with PYTHONDONTWRITEBYTECODE=1. The writer picks <PIN> = a current opencv-python-headless release that has a manylinux aarch64 abi3 wheel
  (verify via https://pypi.org/pypi/opencv-python-headless/json) and works with numpy 2.5.3 on the Mac; the same pin goes in provision step 15.
  Env override ASTROPI_TRAVEL_SCRIPT for tests.
- Calibration file: `${ASTROPI_TRAVEL_CAL:-$HOME/.config/astropi/travel_calibration.json}`.
- Subcommands (exit 0 ok, 1 runtime failure, 2 usage, 3 = position outside the safe range for `where`):
  - `led on|off|blink [--count N]` — GPIO17 via the libgpiod CLI: detect v2 (`gpioset -c gpiochip0 17=1` holds the line until killed → run it as a
    background process for the "on" duration) vs v1 (`gpioset gpiochip0 17=1`); after use always drive 0. `--gpio-chip`, `--gpio-line` overrides
    (env ASTROPI_LED_CHIP/ASTROPI_LED_LINE). `--no-led` on capture commands skips it.
  - `snap [--out PATH]` — LED on, capture one frame, LED off, save (default /tmp/astropi-travel-<utc>.png); prints the path.
  - `check-camera [--frames 20]` — capture N frames in a row; report timeouts/failed/garbled (all-zero/uniform) frames; exit 1 on any failure.
  - `calibrate start|end [--image PATH]` — detect both markers, store the moving-minus-fixed centre vector (px) for that end + marker
    sizes/corners, image size, capture settings, time. `calibrate show` prints it. Refuse if either marker is missing.
  - `where [--image PATH] [--json] [--margin-mm 10]` — position_mm = travel_mm × ((v − v_start)·u)/|v_end − v_start| with u the unit
    start→end vector; also off_axis_mm (perpendicular, scaled the same) as a quality check (> 3 mm → warn "camera or a marker moved:
    recalibrate"). JSON keys: position_mm, percent, remaining_mm, travel_mm, off_axis_mm, status ("ok"|"near_start"|"near_end"|
    "before_start"|"past_end"), time_utc, image (path or null), markers_px. Exit 3 when status is before_start/past_end.
  - `watch [--interval 60] [--warn-mm 10]` — repeated `where`; prints one line per reading; when near/past the end sends a desktop
    notification (`notify-send`, if present, with DISPLAY=:0 fallback) once per state change. Ctrl-C stops (LED off).
  - `markers [--out PATH] [--size-mm 30]` — writes a printable A4 PDF (Pillow, exact physical size at 300 dpi) with ID 0 and ID 1
    (DICT_4X4_50), labels "0 FIXED base" / "1 MOVING platform", a 50 mm scale bar to verify print scaling, and a white quiet zone.
- Capture: prefer `rpicam-still`, else `libcamera-still` (`-n --immediate -e png --width 1296 --height 972 --shutter <µs> --gain <g> -o file`),
  with --width/--height/--shutter-us/--gain flags and env ASTROPI_CAPTURE_CMD to replace the whole command (template with {out}).
  Default 1296×972 (half res: easier over the 1 m ribbon). Fail with a clear message when neither tool exists.
- travel_mm default 130 (`--travel-mm`, stored in the calibration). Pinned degree conversion is NOT done here.
- Also generate the markers PDF now into the repo as `pi/travel_markers.pdf` so the user can print it before the hardware arrives.

## Integration (separate agent)
- `pi/99-astropi.rules`: add `SUBSYSTEM=="gpio", KERNEL=="gpiochip*", GROUP="uucp", MODE="0660"` (astronaut is in uucp; camera devices are
  group video, astronaut is in video on AstroArch).
- `pi/provision.sh`: step 4 packages add `libgpiod`; camera tools: check in an Arch Linux ARM container (`docker run --platform linux/arm64
  menci/archlinuxarm` + DisableSandbox in pacman.conf, then `pacman -Sy; pacman -Si rpicam-apps libcamera libcamera-tools libgpiod`)
  which package names exist and use them; if rpicam-apps is not in the repos, do NOT fail provisioning: WARN "travel camera (alpha):
  install rpicam-apps (paru -S rpicam-apps)". Step 9 install travel_cam.py + astropi-travel + REQUIRED_FILES. Step 15 warm the cache
  for the opencv pin too (separate uv run, failure = WARN not die, since the travel camera is alpha).
- `pi/astropi-preflight`: new `travel` check only when the calibration file exists: run `astropi-travel where --json` (timeout 30 s);
  PASS "at X mm (Y %), Z mm left"; WARN near ends / off-axis / camera error; FAIL never (alpha).
- `pi/align_slew.py`: OPTIONAL hook (flag `--travel-cam`, default on when the calibration file exists): before each slew read
  `astropi-travel where --json`; refuse the slew if the platform is before_start/past_end or if remaining room in the slew direction
  < slew_deg × mm_per_deg + margin (mm_per_deg from `--mm-per-deg`, default 7.0, labelled an inference from the C4 lever notes); after
  the slew read again and record measured mm before/after and the observed mm/deg in cycles.ndjson. Camera failure → print a warning
  and fall back to the existing position estimate (never block alignment on the alpha camera).
- README: new section "Travel camera (alpha)" in §7 or as a subsection after plate-solve alignment: parts list (below), wiring (LED + to
  pin 11, − to pin 14; camera ribbon contacts toward the HDMI ports on Pi 4, only with power off; route away from USB 3 cables, no sharp
  folds), mounting (camera on the FIXED base; markers 0 fixed / 1 moving; v1.3 is focused ~1 m–∞: mount 50–80 cm away or refocus with
  the lens tool), printing `pi/travel_markers.pdf` at 100 % (check the 50 mm bar), commands, calibration, bench checks V20
  (LED blink; check-camera 20 frames incl. the creased ribbon; calibrate start/end; move to a ruler-measured position and compare within
  ±2 mm; watch notification), troubleshooting. Add `travel` to the preflight description and the align-slew section.
- Parts list for README (user is ordering on AliExpress): red LED module with resistor 3.3–5 V ×2; dupont F-F jumpers 30 cm; 2-pin
  dupont extension ~1 m; male pin header strip; spare 15-pin 1.0 mm "same side" Pi camera cable 1 m (user's has shallow creases);
  v1.3 camera holder; mini ball head/tripod 1/4"; adhesive cable clips; optional: lens focus tool, retroreflective tape, matte sticker
  paper, CSI-to-HDMI extender (only if the long ribbon is unreliable).
