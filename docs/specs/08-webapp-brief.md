---
title: "Web app brief"
status: historical
summary: "Constraints and deliverables that led to spec 09."
read_when: "Only for history."
---

# 08 — ADP web app: design brief (2026-11-08)

Status: **brief for a design agent. Nothing here is built yet.** The design must be confirmed with the
user before any implementation. Code and `README.md` win over this file where they differ.

## 1. Goal

Run a field night of AstroDragonPi (ADP) from the iPhone. The phone talks to the Pi over the Pi's own
Wi-Fi hotspot (no internet). The Pi serves a web app, which the user adds to the iPhone home screen.
It replaces the VNC desktop for the routine steps. VNC stays as the fallback for Ekos/PHD2/KStars GUI
work. The user chose a **web app served by the Pi**, not a native iOS app (2026-11-08). The same Pi API
should later be usable by a native app or by scripts.

## 2. Read first (in the repo `~/Documents/astrodragonpi`)

- `AGENTS.md`: binding rules, architecture, conventions, exit codes, safety invariants.
- `HANDOFF.md`: current Pi state, the bench log (what is verified on hardware), open work item 9
  ("App blockers to design out").
- `README.md`: §1 What runs where, §6 Ekos/PHD2/AstroDMx, §7 the alignment tools (`dragon-capture`,
  `dragon-slew`, `dragon-watch`, `dragon-align`, `dragon-solve`, travel camera), §8 Phone control
  (Shortcuts today), §9 Night workflow, §11 Troubleshooting.
- `docs/specs/01-original-plan.md`: the user's original intent.
- `pi/`: every command the app would drive.

## 3. Environment and hard constraints

| Item | Fact |
|---|---|
| Hardware | Raspberry Pi 4, 4 GB (3.6 GB visible), AstroArch 2.0.10 (Arch Linux ARM, aarch64), KDE X11 desktop |
| Network in the field | Pi hotspot SSID `AstroDragonPi`, Pi at `10.42.0.1`, **no internet**. At home also Ethernet / home Wi-Fi (`astrodragonpi.local`) |
| Clock | **No RTC or GPS yet**: every boot starts near 2026-09-11. Time must be pushed from the phone before anything else (`dragon-settime`, today via the iPhone Shortcut "ADP Time Sync"). The app must make this the first thing it checks and offers |
| Thermals | No heatsink yet. KStars + PHD2 looping + VNC reached **80–83 °C and throttled** on 2026-11-08. The app's server and pages must be light; the app must surface temperature/throttling |
| Python | Pi tools run under `uv run --offline --no-project --python 3.14 --managed-python` with pinned wheels (numpy 2.5.3, astropy 8.0.1). Any new dependency must be pinned and warmed online by `pi/provision.sh` step 15, or it fails offline. Prefer stdlib |
| Install | Everything is installed by `pi/provision.sh` (idempotent, `[NN label] ok|changed|skipped`); services are systemd units. The user runs provisioning with sudo; agents have no sudo on the Pi |
| Privileges | The `astronaut` user has NOPASSWD sudo only for `/usr/local/bin/dragon-settime` and `/usr/local/bin/dragon-shutdown`. Anything else needing root needs a design answer (sudoers entry via provision.sh, polkit, or not supported) |
| Never | Run `update-astroarch` / `pacman -Syu` (breaks the X11/VNC session). Offer no button for it |
| Data safety | Raw captures are read-only; outputs never overwrite (`exit 2` refusals); the SSD must be unmounted cleanly (a USB power loss on 2026-11-07 left the exFAT volume dirty) |
| Motion safety | Every INDI motion path ends with `MOTION_WEST=Off` + `MOTION_EAST=Off` in `finally`; OnStep cuts a press after 10 s. Any motion control in the app needs an explicit confirm and a visible always-available STOP |

## 4. What exists to drive (verified on the Pi unless noted)

| Capability | Interface today | Machine-readable? |
|---|---|---|
| Health gate | `dragon-preflight`: lines `PASS|WARN|FAIL  <check>: <detail>`, exit 1 only on FAIL; checks clock, power/throttle + temp, e4, guide_cam, main_cam, main_cam_link, ssd (or SD-buffer hours), swap, rootfs, platesolve, toolkit (+ travel when calibrated) | Line-oriented text (stable vocabulary), no JSON |
| Time sync | `sudo -n dragon-settime <epoch or ISO 8601>` → `before:`/`after:` lines; refuses unparsable or pre-2026 times (exit 2) | Text |
| Headless capture | `dragon-capture <object> [--exposure --gain --offset --frames --interval --bursts --json]`: INDI bursts in the AstroDMx layout; ledger `<object>/capture.ndjson` | `--json` NDJSON per burst + summary |
| Slew alignment | `dragon-slew <watch_dir> --label …`: **interactive** (y/N confirm + Enter/q per cycle); writes `cycles.ndjson`, `run.json`, `latest.json` | JSON files; interaction is a blocker |
| Polar watch | `dragon-watch <watch_dir> --label …`: **stdin marks** (`s`+Enter = slewed, Enter = base moved); writes `readings.ndjson`, `latest.json`, `summary.md` | JSON files; stdin marks are a blocker |
| Timelapse alignment | `dragon-align <raw_object_dir> --hint-ra/--hint-dec …` → `summary.json`, `solves.json`; correction line with mm | JSON |
| Mount | INDI `LX200 OnStep` on `localhost:7624` (`indi_getprop`/`indi_setprop`, or the XML protocol): RA/Dec, tracking, W/E motion, timed guide pulses. Pulses need the mount to have date/time/site (Ekos pushes them on connect) | INDI |
| Cameras | INDI `SVBONY CCD SV705C` (main), PHD2 owns the ASI120MM through its native ZWO driver | INDI / PHD2 |
| Guiding | PHD2 JSON-RPC on `localhost:4400` (`get_app_state`, `get_current_equipment`, `set_connected`, `loop`, `guide`, `stop_capture`, `guide_pulse`, events) | JSON-RPC (used successfully 2026-11-08) |
| Storage | SSD at `/Volumes/DragonSSD/Astrophotography` (exFAT, automount); SD-card buffer `~/adp-buffer/Astrophotography`; `dragon-offload` moves the buffer to the SSD | Text (+ sha256 manifests) |
| Shutdown | `sudo -n dragon-shutdown` (refuses with exit 2 while SSD files are open) | Text |
| Toolkit sync | `dragon-sync` / `--check` (exit 10 = differs, 11 = none) | Exit codes |
| Travel camera (alpha) | `dragon-travel where --json` (platform position in mm), `led`, `calibrate`, `watch` | JSON (where) |
| Ekos / KStars | GUI. Ekos owns the INDI server when running; the app must coexist with it | — |

Open blockers from `HANDOFF.md` item 9 that an app design must solve (or explicitly leave to VNC):
the `dragon-slew` y/N + Enter/q prompts; the `dragon-watch` stdin marks; `dragon-travel watch` desktop
notifications; no JSON from `dragon-preflight`, `provision.sh`, `dragon-sync`, `dragon-offload`,
`dragon-settime`, `dragon-shutdown`, `dragon-gps`; `dragon-snapshot` needs a sudo password; the
Shortcuts hardcode `10.42.0.1`.

## 5. The field night the app must support (from README §9, condensed)

1. Power on (Pi bank, powered USB hub bank **with its own supply connected**, TalentCell 12 V for the E4).
2. Phone joins `AstroDragonPi`; **sync the Pi's clock**; run preflight (all PASS, or understood WARNs).
3. Start Ekos (mount + SV705C) and PHD2 (VNC today).
4. Polar-align the platform: capture bursts (`dragon-capture` or AstroDMx), run `dragon-slew` cycles,
   or `dragon-watch`, or `dragon-align`; apply the mm corrections at the base; repeat until < 0.5°.
5. Frame (Ekos Align), guide (PHD2), image (Ekos sequence, ≤ 60 min blocks: the platform travel is
   ~71 min between resets).
6. Watch status through the night: temperature, SSD space, guiding, platform travel remaining.
7. End: stop sequences, shut down cleanly (`dragon-shutdown`), power off E4 → hub → Pi.

## 6. What the design agent must deliver (design only, no build)

1. **Feature list**, prioritised (must / should / later), mapped to the capabilities in §4 and the
   night in §5, stating which steps stay in VNC.
2. **Screens / flows** for iPhone Safari (portrait, one hand, dark red-light-friendly theme for night
   vision), including the first-run "time sync + preflight" flow and the alignment loop.
3. **Pi API**: endpoints, request/response JSON, long-running job model (start/status/stop/stream),
   how the interactive blockers become API calls (e.g. a non-interactive dragon-slew mode with a cycle
   endpoint), error and refusal mapping to the existing exit codes.
4. **Architecture**: server process (language, framework or stdlib, offline install via provision.sh,
   systemd unit, port), how it calls the `dragon-*` commands/INDI/PHD2, concurrency with Ekos/PHD2,
   CPU/thermal budget, logging.
5. **Security** on an open-air hotspot: authentication (the hotspot already has a WPA2 password;
   decide whether the app needs its own), privilege handling (sudoers vs polkit), and which actions
   need confirmation.
6. **Safety**: motion confirm + STOP semantics, never-overwrite and raw-read-only kept, shutdown
   refusal surfaced, clock-not-synced gating.
7. **Changes to existing tools** the app requires (non-interactive flags, `--json` outputs), each as a
   small, separately testable change that keeps the current CLI behaviour.
8. **Verification plan**: what can be tested headlessly (INDI simulator, `ADP_*` overrides, the
   `selftest/north-align` fixture) and what needs the bench or the sky.
9. **Open questions** for the user.

## 7. Process requirement

The design agent must **confirm the feature list and the screen flows with the user before writing
the API/architecture in detail**, and must not start implementing. The user decides scope. Record the
agreed design as `docs/specs/09-webapp-design.md`, and log the decision in `HANDOFF.md`'s bench log.
