---
title: "Architecture"
status: current
summary: "Components, services, storage, data flows, privilege model, interfaces and key decisions."
read_when: "Changing how parts connect, or adding a service, endpoint or state file."
---

# AstroDragonPi (ADP) — Architecture

Status: current at 2026-11-12. Sources: the code (`pi/`, `mac/`, `toolkit/`), `AGENTS.md`,
`README.md`, `HANDOFF.md`, `TOOLKIT_CONTRACT.md`, `docs/specs/09-webapp-design.md` (the web app
design contract) and `docs/specs/10-webapp-implementation.md` (a point-in-time build summary).
Where they disagree, the code wins. Requirements referenced as `FR-*` are in `docs/PRD.md`.

## 1. Scope

This document describes how ADP is structured and deployed: the Mac/Pi/phone split, the components
that run on the Pi, the external software they integrate with, where state lives, the interfaces
between the parts, the privilege model, and the decisions that shaped them. It does not restate
user instructions (see `README.md`) or per-feature detail (see `docs/SOLUTION.md`).

## 2. System context

```mermaid
flowchart LR
  Mac["Mac: repo ~/Documents/astrodragonpi<br>processing, E4 flashing"]
  Phone["iPhone: home-screen web app<br>(VNC/SSH/Shortcuts fallback)"]
  subgraph PI["Raspberry Pi 4 — AstroArch 'astrodragonpi'"]
    App["adp_app.py + feature modules<br>(astrodragonpi-app.service)"]
    Tools["dragon-* commands + pi/*.py"]
    TK["pinned toolkit copy<br>~/astrodragonpi-toolkit/current"]
    Ekos["KStars/Ekos + INDI server"]
    PHD2["PHD2"]
    ADM["AstroDMx (GUI)"]
  end
  E4["FYSETC E4 / OnStepX"]
  Cams["SV705C + ASI120MM + Pi camera"]
  SSD["DragonSSD (exFAT)"]
  GPS["DS3231 RTC + G72 GNSS<br>(phase 2, fitted 2026-11-17)"]
  Mac -- "rsync pi/ ; mac/dragon-sync.sh ; mac/dragon-*.sh" --> PI
  Phone -- "HTTP + SSE 10.42.0.1:80 (hotspot)" --> App
  App -- "jobs, status" --> Tools
  App -- "D-Bus, MCP, PHD2 JSON-RPC" --> Ekos
  App -- "JSON-RPC :4400" --> PHD2
  Tools -- "import" --> TK
  Tools -- "INDI XML :7624" --> Ekos
  Tools -- "AstroDMx tree (read) / dragon-capture (write)" --> SSD
  Ekos <--> E4
  Ekos <--> Cams
  PHD2 <--> Cams
  PI --- SSD
  GPS -.-> PI
  ADM <--> Cams
```

- **Mac** is the single source of truth (this repo) and does the work that needs a desktop:
  processing, E4 firmware flashing, developing and testing the toolkit. It reaches the Pi by rsync
  and SSH (home Ethernet/home Wi-Fi, the hotspot, or a direct cable).
- **iPhone** is the field UI: Safari against the Pi's own web app over the `AstroDragonPi` hotspot
  (`10.42.0.1`). VNC, SSH and the Shortcuts remain fallbacks (`README.md` §8).
- **Pi** runs the night: the web app plus the `dragon-*` commands and Python tools, the pinned
  toolkit copy, KStars/Ekos with its INDI server, PHD2, and AstroDMx for the GUI capture paths.
- **E4/OnStepX** is the mount: serial `/dev/onstep` @115200, CH340 `1a86:7523`; it also cuts any
  manual press after 10 s.
- **Cameras**: SV705C (main, INDI `indi_svbony_ccd`), ASI120MM (guide, PHD2 native ZWO SDK), Pi
  camera v1.3/OV5647 (travel camera, libcamera `cam`).
- **DragonSSD** is the capture medium and long-term store; the SD-card buffer is the fallback.

## 3. Deployment pipeline

Code moves in exactly two lanes: `pi/` deploys as files + services via provisioning; `toolkit/`
reaches the Pi only through the self-tested sync.

```mermaid
flowchart LR
  subgraph Repo["Mac repo"]
    pi["pi/ (scripts, app, front end)"]
    tk["toolkit/ (analysis code + platform_controller)"]
  end
  pi -- "rsync -a --delete" --> stage["Pi: ~/astrodragonpi/"]
  stage -- "sudo bash provision.sh (steps 1-20)" --> bin["/usr/local/bin/dragon-* (0755)"]
  stage --> share["/usr/local/share/astrodragonpi/ (0644)<br>+ app/ static front end"]
  stage --> unit["/etc/systemd/system/astrodragonpi-app.service"]
  tk -- "bash mac/dragon-sync.sh" --> inc["Pi: ~/astrodragonpi-toolkit/incoming/"]
  inc -- "pi/dragon-sync + toolkit_selftest.py" --> ver["versions/<UTC>/stars/2026-10-06/analysis<br>+ MANIFEST.sha256 + current symlink"]
```

### 3.1 `pi/provision.sh` (the single setup entry point)

Run as root on the Pi; refuses a non-AstroArch OS or a missing `astronaut` user; idempotent
(prints `[NN label] ok|changed|skipped <reason>`; a re-run prints only `ok` and expected WARNs).
20 steps; step 12 prints twice (`hotspot`, `ethernet`), step 19 is the finish marker, step 20 is
the last action and the reboot advice follows it.

| Step | Does |
|---|---|
| 1 identity | timezone `America/Toronto`, hostname `astrodragonpi` |
| 2 groups | `astronaut` → `uucp` |
| 3 modemmanager | disables ModemManager (serial stability) |
| 4 packages | `exfatprogs psmisc usbutils unzip file jq i2c-tools gpsd chrony uv diffutils libgpiod raspberrypi-utils` (+ libcamera/libcamera-tools when packaged); needs internet |
| 5 udev | `99-astrodragonpi.rules` → `/etc/udev/rules.d/` (E4 → `/dev/onstep`, G72 → `/dev/gps0`, dma_heap, gpiochip) |
| 6 dragonssd | `/Volumes/DragonSSD` fstab entry (hard-coded PARTUUID, exfat, `nofail`, automount) behind markers |
| 7 swap | 2 GB swapfile + `vm.swappiness=10` (1 GB on a small card); WARNs if `/` is not ext4 |
| 8 compositor | disables KWin compositing (VNC/CPU budget) |
| 9 install | `BIN_SCRIPTS` → `/usr/local/bin` (0755); `SHARE_PY` → `/usr/local/share/astrodragonpi` (0644); `/var/lib/astrodragonpi` |
| 10 sudoers | `/etc/sudoers.d/astrodragonpi` NOPASSWD: `dragon-settime`, `dragon-shutdown` only |
| 11 vnc | sets the VNC password (tty only; `vncpasswd`, 8-char limit) + auth drop-in |
| 12 hotspot | renames the stock AP to SSID `AstroDragonPi`, optional new password (tty); writes `/var/lib/astrodragonpi/hotspot_psk_set` when changed |
| 12 ethernet | `ADP-direct` link-local fallback profile on `end0`, DHCP priority/`may-fail` settings |
| 13 astrodmx | checks AstroDMx is present |
| 14 astap | installs `astap_cli` if missing; moves the D80 database into `/usr/local/opt/astap` (1476 files) |
| 15 python | warms the pinned `uv` caches offline (numpy/astropy, numpy/pillow, numpy/opencv/pillow) |
| 16-18 phase 2 | `--clock-gps` only: DS3231 overlay, gpsd on `/dev/gps0`, chrony NMEA refclock |
| 19 finish | prints "Reboot now: sudo reboot" |
| 20 app | installs `APP_MODULES` + `adp_catalog.json`, mirrors `pi/app/` to `/usr/local/share/astrodragonpi/app/`, installs the 12 `pi/sequences/*.esq` conffile-style into `~/adp-sequences/` (manifest `adp-sequences.sha256`; a file edited on the Pi is kept), writes the unit only when its text changed, `enable --now`/restarts, checks `import adp_app` and the live-view pins offline |

`REQUIRED_FILES`, `BIN_SCRIPTS`, `SHARE_PY` and `APP_MODULES` must list every deployed file; a
missing file aborts before the system is touched (`FR-P2`).

### 3.2 Services and units

| Unit | Where | What |
|---|---|---|
| `astrodragonpi-app.service` | `/etc/systemd/system/` (generated by step 20, not in the repo) | the web app: `User=astronaut`, `Nice=5`, `CPUQuota=200%` (jobs, solves and the workers are children of this unit, so 50 % throttled them too), **no `MemoryMax`** (the kernel boots `cgroup_disable=memory`), `AmbientCapabilities=CAP_NET_BIND_SERVICE`, `Restart=on-failure`, ordered after `NetworkManager-wait-online` only (not `network-online.target`, which `systemd-networkd-wait-online` holds for end0 up to 2 min on this Pi — the app also retries a failed bind; 2026-11-17) |
| `adp-kstars`, `adp-phd2` | user-manager transient units | GUI launches by `adp_ekos` via `systemd-run --user --unit=adp-kstars|adp-phd2 --property=CollectMode=inactive`; the unit inherits no capabilities and survives an app restart |
| `astrodragonpi-iers-refresh.timer` | `/etc/systemd/system/` | daily + after boot: refreshes the IERS table via `dragon-refresh` (needs internet; no-op offline) |
| `x0vncserver.service` (+ drop-in) | stock AstroArch | VNC `:0` with password auth (`-rfbauth /root/.vnc/passwd`) |
| `Volumes-DragonSSD.automount` | fstab-generated | mounts the exFAT SSD on access at `/Volumes/DragonSSD` |
| `indiserver` | started by Ekos (or by `dragon-capture` if none is running) | INDI on `localhost:7624`; the app attaches as a client |

### 3.3 Installed layout on the Pi

- `/usr/local/bin/dragon-*` — the 15 CLI entry points (0755, root): `dragon-settime`,
  `dragon-preflight`, `dragon-shutdown`, `dragon-solve`, `dragon-align`, `dragon-slew`,
  `dragon-watch`, `dragon-capture`, `dragon-whereami`, `dragon-gps`, `dragon-travel`,
  `dragon-refresh`, `dragon-sync`, `dragon-snapshot`, `dragon-offload`.
- `/usr/local/share/astrodragonpi/*.py` — the Python tools (0644): `solve_timelapse.py`,
  `align_slew.py`, `travel_cam.py`, `iers_expiry.py`, `burst_capture.py`, `where_am_i.py`,
  `toolkit_selftest.py`, and the app modules `adp_app.py`, `adp_indi.py`, `liveview.py`,
  `adp_mount.py`, `adp_liveview_api.py`, `adp_ekos.py`, `adp_whereami.py`, `adp_align.py`,
  `adp_preview.py`, `adp_gps.py`, `adp_preview_worker.py`.
- `/usr/local/share/astrodragonpi/app/` — the static front end (`pi/app/`).
- `/usr/local/opt/astap` — the D80 database; `/usr/local/bin/astap_cli`.
- `~/astrodragonpi/` — the rsynced copy of `pi/` (the source for `provision.sh` runs).

## 4. Runtime components on the Pi

**CLI tools (`pi/dragon-*` + `pi/*.py`).** Thin bash wrappers that parse args, expand `--site-gps`
via `dragon-gps`, pick the validation root (SSD when mounted/writable, else the SD buffer, with a
stderr notice), refuse existing outputs (exit 2), run Python under `uv --offline` while `tee`ing
`console.txt`, and exit with `PIPESTATUS[0]`. The Python tools import the pinned toolkit; they
never reimplement it (`FR-A5`, `TOOLKIT_CONTRACT.md`).

**Pinned toolkit copy.** `~/astrodragonpi-toolkit/`: `versions/<UTC>/stars/2026-10-06/analysis/`
(+ the 2026-10-09 verification script that `tracking_capture` imports), `<stamp>/platform_controller/`
symlinked to the persistent geometry, `incoming/` for pushes, `selftest/north-align` fixture, and
the `current` symlink the tools read via `ADP_ANALYSIS` (default
`/home/astronaut/astrodragonpi-toolkit/current/stars/2026-10-06/analysis`). `tp` and `pw` are the
two imported modules (`tracking_platesolve`, `tracking_polarwatch`).

**Web app.** `pi/adp_app.py` is a stdlib-only `ThreadingHTTPServer` core (plugin API documented in
its module docstring). Feature modules — `adp_mount`, `adp_liveview_api`, `adp_ekos`,
`adp_whereami`, `adp_align`, `adp_preview` (the `FEATURE_MODULES` list) — import `adp_indi` for INDI
access and register routes via `register(app)`; a module that fails to import/register is logged and
skipped. Worker children: `liveview.py` (numpy+pillow; since 2026-11-15 the camera's video stream —
an unbinned ROI and a 2×2 camera-binned overview — with single exposures as the fallback, and
`capture`/`stream_note`/`depth_bits` in the spool metadata) and `adp_preview_worker.py`
(numpy+pillow whole-frame JPEG for the Image screen's Last frames, binned 8×, `os.nice(10)`, 15 s
timeout, LRU(20) cache in the parent). The core additionally owns the travel prompt/auto-stop (open
at 5 min left when a sequence or guiding probe is true, hooks at zero, `travel_end` alert,
`POST /api/travel/continue`), `GET /api/preflight/last`'s `boot_id`/`stale`/`fresh`/`age_s` (fresh
= this boot and under 6 h), `status.night` (the Tonight checklist of night-start 3.1: every step
`{state, detail, at}` plus `ready {state, missing}`; the `night.focus`/`night.alignment` records
are written by the feature modules, keyed by boot id), and the
`travel.prompt`/`travel.auto_stopped`/`ekos.sequence_last`/`liveview.color` (and, since 2026-11-15,
`liveview.capture`/`stream_note`/`depth_bits`/`interval_ms`) status fields. **2026-11-18:** `status.liveview` also carries `best_hfr_tonight_px`/`best_hfr_tonight_at` (tonight's best HFR, the focus record), `status.phd2.settle` carries a derived `{state, detail, rms_px}` view (night-start 3.4) beside the raw `SettleDone` record, and `status.whereami.target_source` (`user`|`sequence`|null, night-start 3.5) says who set the framing target. Since
2026-11-13 (`51951ef`) the INDI monitor also runs a liveness ping (every 10 s; two unanswered pings, about
15 s, mean hung: one error alert `indi_hung`, mount unreachable; `19258eb`: the ping requires the mount's own `CONNECTION` answer, and both deaf cases say "tap Restart KStars") and `status.mount` is
`{reachable, ra_h, dec_deg, tracking, motion, detail, error, position}` (`error` = OnStep's own error; tracking dropping unasked raises the error alert `tracking_lost`, confirmed on the Pi 2026-11-14; `position` = the Sync Ekos validity `{synced, synced_at, reason}`, invalidated by a reconnect / START reset / Reset mount position) where `reachable` means the mount driver is
connected (all values `null` and `detail` giving the reason otherwise). The travel estimate is
CLOCK_BOOTTIME based, or the mount's own hour angle when the driver publishes `TIME_LST`
(`travel.basis`: `mount`|`time`; since 2026-11-18). `pi/app/` is the vanilla JS front end
(no build step, offline). The core owns: routing, the JSON error envelope, the clock gate, locks
(`camera`/`motion`/`solver`), the job runner (own process groups; cancel SIGINT→SIGTERM→SIGKILL;
exit-code mapping), SSE with `Last-Event-ID` replay, status providers (sampled every 5 s),
alerts, the travel estimator (CLOCK_BOOTTIME), STOP, an INDI monitor, and static file serving
from `ADP_APP_STATIC`.

**External software integrated on the Pi.**

| Piece | Interface used | Notes |
|---|---|---|
| INDI server + drivers | XML protocol `localhost:7624` | started by Ekos; `LX200 OnStep` on `/dev/onstep`, `indi_svbony_ccd`, `indi_asi_ccd`; used for mount motion/state, camera capture, live view |
| KStars/Ekos 3.8.4 | D-Bus (`org.kde.kstars`, `/KStars/Ekos`) | launch (as `adp-kstars`), profile/connect, sequences (`.esq`), capture progress; the app also reads its capture tree |
| Ekos MCP server | HTTP `127.0.0.1:8765/mcp` | read tools + `mount_sync`; tokens in `~/.config/astrodragonpi/ekos-mcp.json` (0600); used by Where am I → Sync Ekos and last-frame info |
| PHD2 2.6.14 | JSON-RPC `localhost:4400` | start/connect/loop/find star/guide/stop, events, RMS; owns the ASI120MM through the ZWO SDK |
| AstroDMx 2.18.2 | none (GUI only) | still the reference author of the AstroDMx `<date>/<object>/<HHhMMmSSs>/` tree; `dragon-capture` reproduces the layout headlessly |
| ASTAP | `/usr/local/bin/astap_cli` + `/usr/local/opt/astap` | invoked by the toolkit; local and offline |
| libcamera | `cam` CLI | the travel camera's capture backend; the Pi camera is OV5647 |
| chrony/gpsd | system services | clock discipline: NTP when available, NMEA refclock in phase 2 |
| KWin / x0vncserver | X11 :0 | desktop for GUI work; compositor off, VNC password auth |

## 5. Storage and data layout

- **DragonSSD** (`/Volumes/DragonSSD/Astrophotography`, exFAT, PARTUUID-pinned automount): capture
  folders, the `ekos/` directory for Ekos subs, `validation/` outputs, the self-test fixture
  (`2026-10-24/north-align`), and Siril work (not ADP). ~8x the needed write bandwidth (135 MB/s
  measured vs 16.8 MB/s for one 1 s SV705C frame per second).
- **SD buffer** (`~/adp-buffer/Astrophotography`): the same tree when the SSD is absent; the
  wrappers and the app route captures there; `dragon-offload` moves them to the SSD (copy →
  sha256 → manifest in `.offloaded/` → delete verified copies).
- **Validation outputs**: `<date>_field_<label>`, `<date>_slew_<label>`, `<date>_polarwatch_<label>`,
  `<date>_whereami_<label>`; never overwritten.
- **Capture naming contract**: AstroDMx originals are
  `<object>__NNNNNN__HH-MM-SS__data.fits`; `dragon-capture` produces the same names (plus
  `capture.ndjson`), and the toolkit refuses AppleDouble `._*` files. The format is a contract both
  read and written (`TOOLKIT_CONTRACT.md`).
- **Snapshots**: `~/adp-snapshots/<UTC>_<label>/` (config/state only, newest 5, `0750
  root:astronaut`).

## 6. Data flows

### 6.1 Field night (app-driven)

```mermaid
sequenceDiagram
  participant P as iPhone app
  participant S as adp_app (astronaut)
  participant J as dragon job
  participant K as Ekos / INDI
  participant T as toolkit (tp/pw)
  P->>S: POST /api/clock (first) ; POST /api/preflight
  P->>S: POST /api/ekos/start, /api/phd2/start
  S->>K: D-Bus launch + connect
  P->>S: POST /api/jobs {kind:"slew"}
  S->>J: spawn in its own process group
  J->>K: INDI MOTION_WEST press, both Off in finally
  J->>T: solve A/B bursts, polar_watch advice
  T-->>J: pole error, mm move (full move, halved above 2 deg)
  J-->>S: run.json / latest.json / cycles.ndjson
  S-->>P: SSE job + status events
  P->>S: POST /api/mount/hold (1 s heartbeat) or /api/stop
```

### 6.2 Toolkit sync (Mac → Pi, self-tested)

`bash mac/dragon-sync.sh` rsyncs `toolkit/stars/2026-10-06/analysis/` (code only: no `test_*.py`,
`results/`, `verification/`, `._*`) and `toolkit/platform_controller/platform_geometry.json` into
`~/astrodragonpi-toolkit/incoming/`, copying the self-test fixture from the SSD only if the Pi
lacks it. The Pi's `dragon-sync` copies the flat `*.py`, writes `MANIFEST.sha256`, runs
`toolkit_selftest.py` (fixture replay: 10/10 solved; pair `00h25m41s→00h30m46s` θ 1.2068° ±0.005,
pole error 9.009° ±0.05), and switches `current` only on success; `--rollback` moves back one
version; `--check` compares with the last push (exit 10 differs / 11 none). Geometry is persisted
before the "already current" exit and per-version `platform_controller` symlinks keep
`tp.GEOMETRY_PATH` resolving.

### 6.3 Solve-on-read and where-am-I

The toolkit solves a byte-verified copy and re-verifies the raw file and its directory listing;
a frame fails if its folder gains an entry mid-solve, so the tools only use finished burst folders.
`dragon-whereami`/the Where am I job tries hints in a 10° ladder (one 30° rung, blind only with
confirmation), reusing a fresh `dragon-capture` or Ekos frame when available, and Sync Ekos calls
MCP `mount_sync` then verifies INDI coordinates within 0.1°.

## 7. Process and privilege model

| Actor | Privileges | Notes |
|---|---|---|
| `astronaut` | normal user; `uucp` group | owns the app, toolkit copy, buffer, snapshots (read/list), PHD2/KStars sessions; drives INDI/PHD2/AstroDMx without root |
| root (via the user) | full | provisioning, installs, VNC/hotspot setup, `dragon-snapshot`, phase 2 |
| `astronaut` via `sudo -n` | exactly two commands | `/usr/local/bin/dragon-settime`, `/usr/local/bin/dragon-shutdown` (`/etc/sudoers.d/astrodragonpi`) — the only root path the app has |
| `astrodragonpi-app` | `CAP_NET_BIND_SERVICE` (ambient) | for port 80; GUIs are deliberately launched through `systemd-run --user` so they do not inherit it |
| Agents in this repo | no sudo on the Pi | installs go through the user's interactive `provision.sh` run; tests use scratch copies + `ADP_*` overrides |

`dragon-settime` and `dragon-shutdown` are the root-only scripts (they check `EUID`); everything
else runs as the invoking user. Reboots are done via logind (no sudo), SSD unmount without root is
possible via `udisksctl` (polkit), and no new sudoers lines or polkit rules may be added (`FR-W6`).

## 8. State and file locations

| Path | Contents |
|---|---|
| `/var/lib/astrodragonpi/` | markers: `timesync`, `rtc_written`, `clock_gps_enabled`, `hotspot_psk_set`; the installed-sequence manifest `adp-sequences.sha256` (written by provision step 20) |
| `~/.local/state/astrodragonpi-app/` | app state: `state.json` (travel, align presets/labels), `jobs/<id>/` (dir, control/events files, log), `alerts.ndjson` |
| `~/.config/astrodragonpi/` | `travel_calibration.json`; `ekos-mcp.json` (0600, MCP tokens) |
| `~/astrodragonpi-toolkit/` | `versions/`, `current`, `incoming/`, `selftest/north-align`, `platform_controller/platform_geometry.json` |
| `~/adp-buffer/Astrophotography/` | SD capture buffer (AstroDMx tree, `ekos/`, `validation/`, `.offloaded/` manifests) |
| `~/adp-snapshots/` | pre-update snapshots, newest 5 |
| `~/adp-sequences/` | Ekos `.esq` files the app lists/starts: the 12 installed from `pi/sequences/` by provision step 20 (`template.esq` for quick sequences) plus anything saved there; `quick/` holds the app-written quick sequences (newest 10, never listed) |
| `/Volumes/DragonSSD/Astrophotography/` | captures, `validation/`, `ekos/`, fixture |
| `/usr/local/share/astrodragonpi/` | installed Python tools + `app/` front end |
| `/usr/local/opt/astap/` | D80 database |

## 9. Interfaces

### 9.1 CLI contract

- **Exit codes**: 0 ok; 1 runtime failure/preconditions (offload: SSD absent/unwritable, conflicts,
  copy failures); 2 usage or refusal (unknown args, existing output, `--site-gps` mixed with
  `--site-*`, no GPS fix, unparsable/pre-2026 time, shutdown with SSD files open); 3
  `dragon-travel` off-travel and `dragon-shutdown` unmount failure (it does not power off); 10/11
  `dragon-sync --check` (differs / no toolkit); 130 Ctrl-C. Toolkit CLIs also use 2 for refusals
  and 1 for `status != ok`.
- **Output vocabularies**: `PASS|WARN|FAIL  <check>: <detail>` (preflight; `--json`/`--only` keep
  text and exit status identical); `[NN label] ok|changed|skipped <reason>` / `WARN …` /
  `ERROR: …` (provisioning); one-line refusal texts that name the fix.
- **Machine-readable results**: JSON beside the text — `summary.json`, `solves.json`,
  `results.json`, `run.json`, `latest.json`, `readings.ndjson`, `cycles.ndjson`, `capture.ndjson`,
  `whereami-result.json`; `--json` on `dragon-preflight`, `dragon-travel where`,
  `dragon-shutdown`, `dragon-sync`/`dragon-capture` where noted.
- **Non-interactive flags**: `dragon-slew --app --control FILE [--events FILE]`;
  `polar_watch.py --marks-file FILE` (passed through by `dragon-watch`); `dragon-capture`
  headless; app endpoints for clock/preflight/shutdown.
- **Env overrides** (tests/scratch runs): `ADP_ANALYSIS`, `ADP_VALIDATION`, `ADP_SSD_ROOT`,
  `ADP_BUFFER`, `ADP_STATE_DIR`, `ADP_TEMPLATE`, `ADP_SLEW_SCRIPT`, `ADP_TRAVEL_SCRIPT`,
  `ADP_IERS_PROBE`, `ADP_HOST`; app-specific: `ADP_APP_BIND`, `ADP_APP_PORT`, `ADP_APP_STATIC`,
  `ADP_APP_STATE`, `ADP_BIN_DIR`, `ADP_INDI_HOST`, `ADP_INDI_PORT`, `ADP_APP_FEATURES`,
  `ADP_APP_HOSTS`, `ADP_SUDO`, `ADP_MOUNT_PORT` (the E4's device path, default `/dev/onstep`), `ADP_FIELD_STATE`, `ADP_THERMAL`, `ADP_THROTTLED`, `ADP_VCGENCMD`,
  `ADP_CHRONYC`, `ADP_SYSTEMD_RUN`, `ADP_SEQUENCE_TEMPLATE`, `ADP_EKOS_METHOD_*`.

### 9.2 HTTP/SSE API (`pi/adp_app.py` + feature modules; port 80 on `10.42.0.1` and `127.0.0.1`)

Core routes:

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/status` | full status object (clock, preflight, cpu, storage, travel, mount, ekos, phd2, liveview, whereami, night, locks), plus `at` (server UTC time), `mono_s` (CLOCK_BOOTTIME) and `clock.tz` = `{"name", "offset_s"}` (the Pi's own zone); `mount.position` = the Sync Ekos validity and `night` = the Tonight checklist (both since 2026-11-18, night-start 3.1/3.2) |
| GET | `/api/events` | SSE stream (`status`, `job`, feature events; `Last-Event-ID` replay) |
| GET | `/api/alerts?limit=N` | recent alerts, oldest first, each `{"id", "kind", "message", "level", "at", "mono_s"}` (marks them read) |
| GET | `/api/jobs` | job list |
| GET | `/api/jobs/{id}` | one job (state, result, timings) |
| GET | `/api/jobs/{id}/log` | log bytes with offset |
| GET | `/api/preflight/last` | last preflight result: `checks`, `exit_code`, `at`, `job_id`, `boot_id`, `stale`, `fresh` (this boot and under 6 h), `age_s` |
| GET | `/api/shutdown/check` | SSD holders as JSON |
| GET | `/api/mount` | mount state (re-registered by `adp_mount`); `reachable` = driver connected, `null` values and a `detail` reason when not (since 2026-11-13) |
| POST | `/api/clock` | set the clock from the phone (`epoch_ms`); reports offset |
| POST | `/api/preflight` | start a preflight job |
| POST | `/api/shutdown` | shutdown job (refused with holders/busy) |
| POST | `/api/stop` | motion STOP (cancels motion jobs, sends MOTION Off, reads back); answers `{motion, reachable, readback, confirmed, detail, cancelled_jobs}`: without a read-back `confirmed` is false, the motion values are `null` and `detail` says STOP was not confirmed (since 2026-11-13) |
| POST | `/api/travel/reset` | START the travel timer (clears any travel prompt/auto-stop) |
| POST | `/api/travel/continue` | answer the travel prompt (`{"confirm": true}`); 409 `no_prompt`/`travel_stopped` |
| POST | `/api/jobs` | start a job (`kind` + `params`) |
| POST | `/api/jobs/{id}/input` | job input action (app-mode prompts, marks, cycles) |
| POST | `/api/jobs/{id}/cancel` | cancel (SIGINT→SIGTERM→SIGKILL) |

Module routes:

| Module | Routes |
|---|---|
| `adp_mount.py` | POST `/api/mount/arm`, `/api/mount/hold`, `/api/mount/step`, `/api/mount/reconnect` (INDI `CONNECTION` off/on + PHD2 reconnect, 200 with `pulse_ready`/`tracking`/`mount_error`/`phd2`/`detail`; skips the Disconnect from a disconnected driver; 503 `reconnect_failed` "the E4 is not on USB" when `/dev/onstep` is missing; 503 `indi_hung`), `/api/mount/tracking` (`{"on": true|false}`: `TELESCOPE_TRACK_STATE` `TRACK_ON` with read-back, 200 `{tracking, error, detail}`, 409 `phd2_guiding`/`sequence_running` for off, no spurious `tracking_lost`; since 2026-11-18), `/api/mount/reset_position` (sync to RA = LST, current Dec, then tracking on; 200 `{synced, ra_h, dec_deg, tracking, error, detail}`, records `mount.position_reset` so the app's Sync Ekos goes stale; same refusals; 2026-11-18); `/api/mount/step` sends both `MOTION_EAST` and `MOTION_WEST` explicitly so a stale pulse cannot be replayed as the other direction, and below 2′ reports `measured: false` / `measured_arcsec: null` with `measured_reason: "too small to measure"` (the readback is 15″ quantized and lags up to ~1 s), while a 300″ press still measures; GET `/api/mount` |
| `adp_liveview_api.py` | POST `/api/liveview/start`, `/api/liveview/settings` (both take `color` and `fps_max` 0.2–6), `/api/liveview/stop`; GET `/api/liveview/frame` (long-poll JPEG, `X-Color: 1\|0`, `X-Capture`, `X-Depth-Bits`); `capture`/`stream_note` in the summary and `status.liveview` |
| `adp_ekos.py` | POST `/api/ekos/start` (409 `kstars_restarting` during a restart), `/api/ekos/stop` (stops a running live view through its own stop path first, N3), `/api/ekos/restart` (`{"confirm": true[, "force": true]}`: fresh KStars + indiserver, then the Start Ekos path; 409 `sequence_running`/`phd2_guiding` unless `force`, 409 `motion_busy`/`camera_busy`/`kstars_foreign`/`kstars_starting`, 503 `systemd_unavailable`), `/api/ekos/sequence` (`accept_warnings: true` overrides the 409 `preconditions` list of night-start 3.3: `sequence_exceeds_travel` folded in plus mount/tracking/position/travel warnings and info-only notes; the answer carries `sequence.estimate_min` and `notes`; a quick sequence is written to `~/adp-sequences/quick/` and the folder is pruned to the newest 10; the start also adopts the Where am I target under 3.5), `/api/ekos/sequence/stop`; GET `/api/ekos/sequences` (one level, so `quick/` is never listed; every entry carries `jobs: [...]`, one per `<Job>`), `/api/ekos/last_frame`; POST `/api/phd2/start`, `/api/phd2/connect`, `/api/phd2/loop`, `/api/phd2/find_star`, `/api/phd2/guide` (`{"recalibrate": bool}`, night-start 3.4), `/api/phd2/stop` |
| `adp_whereami.py` | POST `/api/whereami`, `/api/whereami/target`, `/api/mount/sync` |
| `adp_align.py` | GET `/api/align/presets`, `/api/align/labels`, `/api/align/trend`, `/api/align/folders`, `/api/align/hint`; POST `/api/align/presets` |
| `adp_preview.py` | GET `/api/preview/frames?limit=N` (newest capture-tree frames, Ekos + AstroDMx), GET `/api/preview/frame?path=<abs>&color=0\|1` (JPEG, `X-Frame-Sky-ADU`/`X-Frame-Sky-Pct`/`X-Frame-Saturated-Pct`/`X-Preview-*` headers; read-only, no camera lock) |
| `adp_gps.py` | GET `/api/gps` (a fresh, bounded gpsd read: `{state, lat, lon, height_m, satellites_used, satellites_seen, age_s, detail}`), POST `/api/site` (`{"source": "gps"\|"default"}`; 409 `no_gps_fix`); `status.gps`/`status.site` (`auto:true` when the first good fix of the boot was adopted automatically, once, with one info alert; "Use default" stores an explicit choice that blocks adoption for the boot); fills the night site into slew/watch/align job params |
| any other path | static front end from `ADP_APP_STATIC` |

Job kinds: `preflight`, `shutdown` (core); `capture`, `slew`, `watch`, `align` (`adp_align`);
`whereami` (`adp_whereami`).

Cross-cutting rules: JSON error envelope; clock gate on every acting POST (except clock, preflight,
shutdown, stop, job cancel, site selection and the release/stop routes) → 409 `clock_not_set`; a travel prompt is
opened by the core's status tick and answered by `POST /api/travel/continue`, and it survives an app
restart (`state.json`); locks `camera` /
`motion` / `solver` → 409 with the section 4.4 wording; `Host` allowlist → 421 `bad_host`;
`Origin` allowlist → 403; CSP + `X-Frame-Options: DENY` + `nosniff`; single-flight for
starts/sync/guide; server-side duplicate handling for watch marks and idempotent release routes.

## 10. Toolkit ↔ Pi boundary

`TOOLKIT_CONTRACT.md` lists exactly what the Pi needs; `pi/toolkit_selftest.py`'s `TP_ATTRS` /
`PW_ATTRS` check it. Highlights:

- `tp` (`tracking_platesolve`): `solve_frame` (with `search_radius_deg` and `name_check`),
  `frame_metadata`, `rotation_and_axis`, `physical_correction`, geometry store/load, `travel_check`,
  `file_sha256`, `_astropy()`, and constants including `SITE_DEFAULTS`, `GEOMETRY_PATH`,
  `AXIS_FROM_POLE_LIMIT_DEG` (20°), `MARKED_TRAVEL_DEG_DEFAULT`.
- `pw` (`tracking_polarwatch`): `latest_reading(slew_marks_unix=…)`, `solve_burst`, `frame_ready`,
  `discover_bursts`, advice statuses `move`/`aligned`/`no_move`/`withheld`/`unavailable`.
- Layout invariant: `tp.GEOMETRY_PATH = Path(__file__).resolve().parents[3] /
  "platform_controller" / "platform_geometry.json"` must resolve on the Pi, which is why each
  synced version gets a `platform_controller` symlink.
- Breaking changes (rename/remove, return keys or units, file moves, the `parents[3]` depth) must
  update `pi/` and the self-test in the same commit; additive changes are free. The Pi's numpy
  2.5.3 + astropy 8.0.1 pins gate new top-level imports.

## 11. Key decisions (ADR-style)

- **A1 — The Pi runs the night; the Mac is processing + tooling.** Rationale: the user's original
  intent (`docs/specs/01-original-plan.md`); less dependence on the Mac in the field. Consequence:
  offline capability is a hard requirement (`NF-1`).
- **A2 — AstroArch.** Chosen for AstroDMx availability and pre-wired astronomy packages; the
  trade-off is the Plasma/X11 VNC dependence and the standing "never `pacman -Syu`" rule.
- **A3 — Hybrid capture.** Ekos writes deep-sky subs; AstroDMx (GUI) or `dragon-capture` (headless
  INDI) writes alignment bursts in the AstroDMx tree the toolkit reads. Consequence: the filename
  format is a contract (`FR-A5`).
- **A4 — Pinned, self-tested toolkit copy on the Pi.** The Pi never runs the repo or SSD copy
  live; `mac/dragon-sync.sh` + `pi/dragon-sync` + `toolkit_selftest.py` switch `current` only after
  the fixture replay passes (`FR-S1`/`NF-9`). Rollback is one flag.
- **A5 — Same SSD mount path as the Mac** (`/Volumes/DragonSSD`): every existing hard-coded path
  works on both machines. The fstab entry is PARTUUID-pinned and `nofail`.
- **A6 — Web app, stdlib only, port 80, hotspot-only.** No build step, no login; the WPA2 hotspot
  password is the lock, so the default must change. KStars/PHD2/AstroDMx GUI configuration stays
  on VNC (`FR-W1`, `FR-W5`).
- **A7 — Motion safety by construction.** STOP is server-side state (`stop_seq`, `motion_op`,
  motion jobs cancelled by STOP); every path ends with MOTION Off; holds need a heartbeat; presses
  are capped; nudges are refused while guiding/slewing/not tracking (`FR-M1`–`FR-M3`).
- **A8 — Machine-drivable CLIs.** Stable exit codes, vocabularies, JSON files, non-interactive
  flags; the app is only the first program to use them (`NF-4`–`NF-6`).
- **A9 — Data safety.** Raw read-only, never overwrite, sha256-verified offload, clean SSD
  unmount, snapshots before updates (`FR-S2`–`FR-S4`, `NF-7`).
- **A10 — Phase 2 stays inert.** DS3231/G72 code ships but only runs with `--clock-gps`; the manual
  sync remains the fallback in phase 2 (`FR-P3`, `FR-G1/G2`).
- **A11 — GUIs are launched as user units.** Because the app carries `CAP_NET_BIND_SERVICE`,
  KStars/PHD2 are started via `systemd-run --user` to avoid inheriting it (a real PHD2 SIGABRT
  cause, 2026-11-09) and to survive app restarts.
