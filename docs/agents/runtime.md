---
title: "Runtime and tooling"
status: current
summary: "Pinned Python, offline UT1, packages, shells, sudo limits."
read_when: "Adding a dependency, running Python on the Pi, or writing a remote or Mac script."
---

# Runtime and tooling

## Runtime/Tooling Preferences
- **Pi Python** is always `uv run --offline --no-project --python 3.14 --managed-python --with numpy==2.5.3 --with astropy==8.0.1`.
  - The **web app server** is stdlib-only: `uv run --offline --no-project --python 3.14 --managed-python /usr/local/share/astrodragonpi/adp_app.py`; the live-view worker adds `--with numpy==2.5.3 --with pillow==12.3.0`. Port 80 comes from `AmbientCapabilities=CAP_NET_BIND_SERVICE` in the unit.
  - App overrides (tests): `ADP_APP_BIND`, `ADP_APP_PORT`, `ADP_APP_STATIC`, `ADP_APP_STATE`, `ADP_BIN_DIR`, `ADP_INDI_HOST`, `ADP_INDI_PORT`, `ADP_APP_FEATURES`, `ADP_SUDO`, `ADP_SSD_ROOT`, `ADP_BUFFER`, `ADP_USB_SYSFS`, `ADP_GPSD_HOST`, `ADP_GPSD_PORT` (see `Config.from_env`; the gpsd pair is read by `adp_gps`).
  - The travel camera uses `--with numpy==2.5.3 --with opencv-python-headless==5.0.0.93 --with pillow==12.3.0` instead.
  - `--managed-python` is required: AstroArch's system Python carries astrometry.net's astropy and a stale IERS table.
  - New dependencies must be warmed by `provision.sh` step 15 (online) or they fail offline.
- **Toolkit on the Mac:** Python 3.14.3 through isolated `uv run --no-project` with pins numpy 2.5.3, pillow 12.3.0, scipy 1.18.1, astropy 8.0.1, matplotlib 3.11.2, plus `PYTHONDONTWRITEBYTECODE=1 MPLBACKEND=Agg`. There is no pyproject or lockfile. Never load the ~174 GB capture set into memory; never add live-network dependencies (except `forecast.py`, cached).
- **Offline UT1:**
  - `tp._astropy()` sets `iers.conf.auto_download = False`, `auto_max_age = None`, so cached predictions of any age are accepted.
  - Results carry `ut1{basis, prediction_age_days, …}`.
  - `dragon-preflight` reports the table's age: PASS with an info note under 60 days, WARN above, never FAIL.
  - `dragon-refresh` and `astrodragonpi-iers-refresh.timer` refresh the table at home.
- **Packages:**
  - AstroArch packages install via `pacman --needed`.
  - Arch ARM has no `rpicam-apps`; capture uses libcamera `cam` (`--capture=N`, `--file=…`, `--script=`; optional values attached with `=`).
  - `cam` ignores `--shutter-us`/`--gain` in practice.
  - `/dev/dma_heap` needs the udev rule for non-root capture.
- **Do not run `update-astroarch` / `pacman -Syu`**: the pending Plasma 6.8 update drops the X11 session VNC relies on. README §4 step 6 now says the same (pointer to the §9 hold); never re-add an update instruction.
- **Pi login shell is zsh:** send multi-line remote scripts as `ssh … 'bash -s' <<'EOF'`; use `find /dev -maxdepth 1 -name 'ttyUSB*'`, not bare globs.
- **Mac scripts:**
  - They must run on macOS bash 3.2 (no `mapfile`, `${x,,}`, or empty-array expansion under `set -u`).
  - The DragonSSD is exFAT: no Unix modes (copies come in 0755; normalise them), AppleDouble `._*` files; always `--exclude '._*'`.
  - Directory walks on the SSD are slow; target paths.
- **Sudo and the mesh:**
  - No sudo for agents on the Pi unless the user grants it temporarily; installs go through the user's `provision.sh` run.
  - The web app runs as `astronaut` and reaches root only through the existing NOPASSWD entries (`dragon-settime`, `dragon-shutdown`), via `sudo -n`. No new sudoers lines or polkit rules.
  - remote-pi mesh: this folder joins as `ADP`. In omp the `list_peers`/`agent_send` tools have not reached the model (2026-10-26).
