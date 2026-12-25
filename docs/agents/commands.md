---
title: "Development commands and ADP_* overrides"
status: current
summary: "Static checks, test suites, deploy commands and the environment overrides for testing without installing."
read_when: "Running checks, deploying, or testing a script against scratch paths."
---

# Development commands and ADP_* overrides

## Development Commands
```sh
# static checks (Mac; run on every bash/python change)
for f in pi/provision.sh pi/dragon-* mac/*.sh; do bash -n "$f"; done
uvx --from shellcheck-py shellcheck -s bash -x -S warning pi/provision.sh pi/dragon-* mac/*.sh
python3 -m py_compile pi/*.py && rm -rf pi/__pycache__

# app/tool tests (tests/pi, stdlib unittest, no hardware; run on any pi/ change)
#   the quick way, one process per module: bash tools/test-parallel.sh [pi|toolkit|all] [jobs]
#   numpy/pillow are required: without them the live-view worker and preview classes skip
#   (skipped=127 and still "OK", review 2026-11-18 F12); 1 skipped is normal on the Mac
PYTHONDONTWRITEBYTECODE=1 uv run --offline --no-project --python 3.14 --managed-python \
  --with numpy==2.5.3 --with pillow==12.3.0 python -m unittest discover -s tests/pi -t .

# toolkit suite (from toolkit/stars/2026-10-06; ~70 s; run on any toolkit logic change)
#   1 skipped is normal
PYTHONDONTWRITEBYTECODE=1 MPLBACKEND=Agg uv run --offline --no-project --with numpy==2.5.3 --with pillow==12.3.0 \
  --with scipy==1.18.1 --with astropy==8.0.1 python -m unittest discover -s analysis -p 'test_*.py'

# deploy (agent may do this) + install (user only: sudo + VNC/hotspot password prompts on a tty)
rsync -a --delete --exclude '._*' pi/ astronaut@astrodragonpi.local:astrodragonpi/
ssh -t astronaut@astrodragonpi.local 'sudo bash ~/astrodragonpi/provision.sh'   # add --clock-gps for phase 2

# toolkit to the Pi (self-tested; "already current (<stamp>)" when unchanged), then health + IERS table
bash mac/dragon-sync.sh            # ADP_FIXTURE=<dir> if the Pi lacks its fixture and the SSD is not on the Mac
ssh astronaut@astrodragonpi.local 'dragon-sync --check; dragon-preflight; dragon-refresh'
```
**Test a changed script without installing it (no sudo):** copy it to `/tmp` on the Pi, or run `~/astrodragonpi/<cmd>`, with the `ADP_*` overrides:
- `ADP_ANALYSIS`
- `ADP_VALIDATION=/tmp/…`
- `ADP_TEMPLATE`, `ADP_SLEW_SCRIPT`, `ADP_TRAVEL_SCRIPT`, `ADP_IERS_PROBE`
- `ADP_SSD_ROOT` and `ADP_BUFFER`, which point the SSD and the buffer at scratch dirs (used by `dragon-preflight`, `dragon-shutdown`, the three alignment wrappers and `dragon-offload`)
- `ADP_STATE_DIR`, which points `dragon-preflight`'s state directory (default `/var/lib/astrodragonpi`) at a scratch dir, so the `hotspot`, `clock` and phase-2 markers can be staged in a test
- `ADP_USB_SYSFS` (default `/sys/bus/usb/devices`) and `ADP_USB_KERNEL_LOG` (a file instead of `journalctl -k`/`dmesg`), which stage the preflight `usb` and `main_cam_link` checks; the app reads `ADP_USB_SYSFS` too
- `ADP_THERMAL` (default `/sys/class/thermal/thermal_zone0/temp`), the CPU temperature the app reads
- `ADP_RTC_DEV`, which stages the preflight `rtc` check's device path
- `ADP_LIVEVIEW_STREAM=0`, read by the live-view worker, which turns the camera's video-stream mode off (single exposures, as before the 2026-11-15 change); `ADP_LIVEVIEW_STREAM_16BIT=1` asks the stream for 16-bit frames instead of the default 8-bit (R3: 8-bit is the default until bench B26 step 5 passes at 16-bit; the first frame still decides, 2 B/px = 16-bit; for the app it needs the unit drop-in — README §11); the test-only `ADP_LIVEVIEW_SPOOL`, `ADP_LIVEVIEW_CMD`, `ADP_LIVEVIEW_WORKER` and `ADP_UV` move the worker's spool and command

The Mac lacks GNU `df -BG`/`findmnt`, so run `dragon-preflight` logic on the Pi or in a container. Commit each finished change, then `git push` (remote `origin` = your own GitHub repo, branch `main`, since 2026-11-12).
