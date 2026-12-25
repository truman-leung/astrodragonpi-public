---
title: "Directories and runtime paths"
status: current
summary: "What each repo folder, Pi runtime path and DragonSSD folder holds."
read_when: "Looking for where a file, state record, log or output lives."
---

# Directories and runtime paths

## Key Directories
- `pi/`: everything deployed to the Pi — `provision.sh`, the `dragon-*` commands, `*.py`,
  `adp_catalog.json`, the web front end `app/` (`index.html`, `app.js`, `app.css`,
  `manifest.webmanifest`, icons), the 12 Ekos sequences `sequences/*.esq`, `99-astrodragonpi.rules`,
  `travel_markers.pdf`.
  - `sequences/*.esq`: the installed Ekos sequence set (data, single `<Job>` each, gain 260/offset 10,
    pattern `/%t/%T/%t_%T_%e_%D`). `provision.sh` step 20 installs them conffile-style into
    `~/adp-sequences/`; `tests/pi/test_sequences.py` pins the target/type/exposure/count contract, so
    a change here is a change to what every future night captures.
- `mac/`: Mac-side helpers (bash 3.2).
  - `lib-host.sh`: `dragon_host` tries `ADP_HOST` → `astrodragonpi.local` → `astroarch.local` → `10.42.0.1`.
  - `dragon-timesync.sh`, `dragon-shutdown.sh`, `dragon-sync.sh`.
- `toolkit/stars/2026-10-06/`: analysis code + its 18 `test_*.py` (`analysis/`), its own guide `AGENTS.md` (a router to `docs/agents/toolkit/`) and `autoresearch.sh` (historical pins).
  - `analysis/results/`, `analysis/verification/` data and `toolkit/platform_controller/forecast_cache/` are gitignored outputs.
  - `verification/` keeps only its `.py` scripts.
- `toolkit/platform_controller/`:
  - OnStepX `Config.h` (source, not runtime readback) + `HISTORY.md` (sha256 ledger);
  - `ONSTEPX_REFERENCE.md`;
  - `platform_geometry.json` (`l_az_mm`/`l_alt_mm` 390, `feet_adjustable`);
  - the origin prompts of the alignment/north-line tools.
- `docs/specs/01–07`: historical design specs (`01-original-plan.md` is the user's original intent). Code and README win over them.
- Pi runtime paths:
  - `/var/lib/astrodragonpi/`: state files (`timesync`, `rtc_written`, `clock_gps_enabled`, `hotspot_psk_set`) and the installed-sequence manifest `adp-sequences.sha256` (sha256 per basename, `0644`, written by provision step 20).
  - `~/adp-sequences/`: the 12 installed `.esq` files (the app's Saved list) plus `quick/` for the app-written quick sequences (`quick-<target>-<stamp>.esq`, newest 10 kept, never listed).
  - `~/.local/state/astrodragonpi-app/`: web app state (`state.json`, `jobs/<id>/`, `alerts.ndjson`); `/etc/systemd/system/astrodragonpi-app.service` is the unit.
  - `~/.config/astrodragonpi/travel_calibration.json`, `~/.config/astrodragonpi/ekos-mcp.json` (0600, MCP tokens)
  - `~/astrodragonpi-toolkit/`: `versions/`, `current`, `incoming/`, the `selftest/north-align` fixture, `platform_controller/`.
  - `~/adp-buffer/Astrophotography/`: SD-card capture buffer — AstroDMx tree, `ekos/`, `validation/`, sha256 manifests under `.offloaded/`.
  - `~/adp-snapshots/<UTC>_<label>/`: snapshots (newest 5, `0750 root:astronaut`).
- DragonSSD (`/Volumes/DragonSSD/Astrophotography`, exFAT, data only):
  - dated capture folders;
  - `validation/` (e.g. the reference `2026-10-24_field_northalign/`);
  - the fixture `2026-10-24/north-align`;
  - Siril work (`combine-sep-oct/`, `Ring_*/`, `PROCESSING_AGENT.md`, not ADP).

  Its `stars/2026-10-06/analysis/` is the pre-import copy and must not be edited or synced from any more.
