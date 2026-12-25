---
title: "Web app implementation"
status: historical
summary: "Build summary of 2026-11-08 and deviations from spec 09."
read_when: "Tracing why the build differs from spec 09."
---

# 10 — ADP web app: what was built (2026-11-08)

For future agents. The design contract is `09-webapp-design.md`; this file says what exists, where,
how it is tested, and what is still unverified. Code, `README.md` and `AGENTS.md` win over both.
User guide: `docs/webapp-guide.md` (the same text is in the app under More → Help).

## Status

- **Built** from the spec (F1–F13, T1–T5, T7–T11) on 2026-11-08 by parallel agents; every slice
  committed separately (see `git log --oneline` from `56f306f`).
- **Verification done headlessly:** 271 tests in `tests/pi` (27 skips on macOS, they run in the
  container), 538 toolkit tests, 52/52 Playwright checks and a 16/16 WebKit screenshot comparison
  against `docs/design/ui-mockups/png/` (both against the fake API in `tests/webapp_ui/mock_server.py`),
  container runs against the INDI simulators and PHD2 2.6.14 under Xvfb (`adp-test`), and real-Pi
  scratch runs of the Where am I hint ladder and `dragon-whereami` over the north-align fixture.
  Nothing in the app has moved the real mount or exposed the real camera.
- **Not installed on the Pi.** It goes live at the user's next `sudo bash ~/astrodragonpi/provision.sh`
  (step 20 `app`), after `rsync … pi/ astronaut@astrodragonpi.local:astrodragonpi/` and
  `bash mac/dragon-sync.sh` (the toolkit gained T5/T11; the Pi's self-test now requires T11).
- **Verified only against fakes and INDI/PHD2 simulators** (Mac + the `adp-test` Arch ARM container),
  plus read-only probes and fixture solves on the real Pi. Nothing in the app has moved the real mount
  or exposed the real camera. Bench checks B1–B14 (spec §9.2, BENCH_SESSION appendix B) are the
  user's.

## Layout

| File | Role |
|---|---|
| `pi/adp_app.py` | Server core (stdlib): `ThreadingHTTPServer` on `10.42.0.1` + `127.0.0.1` (port 80; retries an address that is not up yet), routing, error envelope (§5.1), Origin check (403), clock gate, SSE with `Last-Event-ID` replay, job runner (process groups, exit-code mapping §5.2, cancel SIGINT→SIGTERM→SIGKILL), locks `camera`/`motion`/`solver`, status providers, alerts, travel estimator (CLOCK_BOOTTIME), STOP, INDI monitor, static files. **The plugin API is the module docstring.** |
| `pi/adp_indi.py` | Stdlib INDI XML client + `Camera` (T7), shared by `burst_capture.py`, the core and live view. |
| `pi/adp_mount.py` | §5.6: arm (120 s), hold (1 s heartbeat, 1.6 s timeout, 9 s cap), steps 15″/60″ (timed guide pulses) and 300″ (closed loop on RA), `pulse_ready` heuristic. |
| `pi/liveview.py` | Live-view worker (numpy + pillow, child process): ROI/binning via INDI with full restore, 2×2 superpixel, HFR/FWHM, JPEG; 0.2–4 fps (default 2); `--software-roi` fallback (R2). |
| `pi/adp_liveview_api.py` | §5.7 glue: start/settings/frame long-poll/stop, camera lock, auto-stop, `pause()/resume()` for Where am I. |
| `pi/adp_ekos.py` | §5.8/§5.12: KStars D-Bus (signatures measured on 3.8.4, overridable `ADP_EKOS_METHOD_*`), `.esq` quick sequences (never overwrite), progress (D-Bus or directory watch), PHD2 JSON-RPC + events (state derived from events; RMS over 60 steps), Ekos MCP client (allowlist, one connection per call, token file), `mount_sync_verify`. |
| `pi/adp_whereami.py` | §3.7/§4.4/§5.11: Where am I job (camera-holder table, 10° hint ladder + one 30° attempt, blind only on request), Sync Ekos with MCP + INDI read-back within 0.1°, target setting, status provider `whereami`. |
| `pi/adp_catalog.json` | Offline catalog for "nearest": 110 Messier, 109 Caldwell, 140 named stars ≤ mag 3 (sources inside). |
| `pi/adp_align.py` | §5.5 job kinds `capture`, `slew`, `watch`, `align`; presets, label proposal, pole-error trend, Where am I hint. |
| `pi/app/` | Front end (vanilla HTML/CSS/JS, no build, offline). |
| `pi/where_am_i.py` + `pi/dragon-whereami` | T10 CLI. |
| `pi/provision.sh` step 20 | Installs modules, mirrors `app/`, writes `astrodragonpi-app.service`, offline import checks. |
| `tests/pi/` | Stdlib unittest suite + fakes (`fakes/`), simulator checks (`liveview_sim_check.py`, `ekos_phd2_simulator.py`). |
| `tests/webapp_ui/` | `mock_server.py` (fake API for UI work) + Playwright e2e. |

Tool changes: T1 `dragon-preflight --json/--only` + `hotspot` line; T3 `dragon-shutdown --check/--json`
(exit 3 documented); T4 `dragon-slew --app --control --events`; T5 `polar_watch.py --marks-file`
(toolkit); T9 provision step-12 marker `hotspot_psk_set`; T11 `tp.solve_frame(search_radius_deg=,
name_check="ekos")` (toolkit). T2 (`--json` on settime/offload/gps) and T6 (travel camera) are not done:
the server computes the clock offset itself; the travel camera is "later".

## API (all under `/api`)

GET `status`, `events` (SSE), `alerts`, `jobs`, `jobs/{id}`, `jobs/{id}/log`, `mount`, `preflight/last`,
`shutdown/check`, `liveview/frame`, `ekos/sequences`, `ekos/last_frame`,
`align/presets|labels|trend|hint|folders` (`folders`: recent capture object dirs for the Timelapse picker,
`{folders:[{path,date,object,bursts,newest_at}]}`, newest first, ≤14 date dirs scanned; added 2026-11-08).
POST `clock`, `preflight`, `shutdown`, `stop`, `travel/reset`, `jobs`, `jobs/{id}/input|cancel`,
`mount/arm|hold|step|sync`, `liveview/start|settings|stop`, `ekos/start|stop|sequence|sequence/stop`,
`phd2/start|connect|loop|find_star|guide|stop`, `whereami`, `whereami/target`.

## Decisions and deviations from spec 09 (made while building)

- Clock gate covers every acting POST except clock, preflight, shutdown, stop, job cancel, and every
  release/stop route (hold `off`, disarm, live view stop, Ekos/sequence/PHD2 stop).
- Every request's `Host` must be in `Config.hosts` (`ADP_APP_HOSTS`; default 10.42.0.1, 127.0.0.1,
  localhost, astrodragonpi(.local), astroarch.local) → else 421 `bad_host`; a POST's `Origin` must be in the
  same allowlist → else 403 `forbidden_origin`. Responses carry `X-Frame-Options: DENY`, a CSP
  (`default-src 'self'; img-src 'self' blob: data:; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'`)
  and `nosniff`. (Review 2026-11-08, B5: the first version compared Origin to Host, which DNS rebinding beats.)
- Shutdown runs as a job; T3's JSON keys are normalised to `ssd_mounted`/`comm`.
- `GET /api/alerts` added (alert list); `POST /api/whereami/target` added (the ladder's target rung).
- Live view default 2 fps, max 4 (user change; spec §4.5/§5.7/B6 amended); `X-Interval-Ms` header.
- `POST /api/stop` stops motion only; it does not stop live view, Ekos or PHD2.
- Blind solve and Sync Ekos accept the request itself as the confirmation (the UI asks first); an
  explicit `"confirm": false` is refused.
- `adp_align` keeps slew/watch control files under `<state>/align/<token>/` (argv is fixed before the
  job dir exists).
- Real KStars 3.8.4 D-Bus differs from the spec: `loadSequenceQueue(fileURL, train, isLead, target)`
  appends (the app clears first), `Capture.start(train)`. MCP `image_last_thumbnail` errors on the
  Pi ("Failed to render FITS to image"), so the app never calls it: the old `/api/ekos/thumbnail`
  passthrough was removed (item 4) and the Image screen's preview comes from `/api/preview/*` (F12).
- PHD2 2.6.14 rarely sends `AppState`; the client derives state from the other events.
- GUI launches go through the user manager: `systemd-run --user --unit=adp-<app>` (2026-11-09). This was
  the real fix: as a plain `Popen` child, PHD2 inherited `astrodragonpi-app`'s ambient
  `CAP_NET_BIND_SERVICE` (needed for port 80) and aborted inside libgtk-3 ~8 s after launch; the unit
  runs in the user session, so it also gets the session's environment, survives an app restart (review
  C5) and is reaped by systemd. Launches are single-flight and observed: a second Start while the unit
  is active gets 409 `<app>_starting`; an app that dies during start gets 503 naming how it ended (e.g.
  `PHD2 exited during start (SIGABRT); check the PHD2 window and profile`) instead of waiting out the
  timeout. Without `systemd-run` (`ADP_SYSTEMD_RUN` overrides it) the app falls back to a plain child
  with the desktop session's environment (`systemctl --user show-environment`) layered over `os.environ`.
  `POST /api/phd2/guide` is single-flight too: its settle wait can run ~70 s, so a second request gets
  409 `busy` and issues no call (loop/find_star/stop stay idempotent).
- Server-side idempotency for watch marks: a repeated `mark_id` (<=64 chars `[A-Za-z0-9_-]`, else 400)
  or the same kind within 2 s appends nothing and answers the job object plus `"duplicate": true` (the
  per-job memory keeps 64 ids; input handlers may return extra response fields).
- `POST /api/mount/sync` is single-flight: a second request while the MCP call + read-back run gets
  409 `busy` "a sync is already running".

## Safety fixes after the 2026-11-08 review

Review: `docs/design/webapp-review-2026-11-08.md` (blockers B1–B6). Fixed with regression tests:

- **B1** run labels: `adp_align` allowlists labels (`^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$`, no `..`), and every
  wrapper (`dragon-slew/-align/-watch/-whereami`) rejects `/`, `..`, leading `-`/`.` and control characters,
  creates its output with plain `mkdir` under the real validation root, and deletes only a directory it created.
- **B2** hold: one client-generated `press_id` per press, pending registration before the INDI link opens,
  `off` cancels a starting press, a stale heartbeat gets 409 `press_ended` and never starts a press; the
  client starts its timers before the first request and listens for release on `window`.
- **B3/B4** motion interlocks in the core: `app.stop_seq`, `app.closing`, `app.motion_op()`,
  `app.motion_allowed(seq)` (checked before every On/pulse and every poll); `close()` waits for in-flight
  motion and sends a final Off; jobs started with `motion=True` (slew cycles) are cancelled by STOP at any
  stage; `align_slew.py` handles SIGTERM/SIGHUP like SIGINT and aborts if it sees MOTION Off while pressing.
- **B5** Host/Origin allowlist (above).
- Also: nudges refused during a slew cycle (409 `slew_running`); locks released and `on_exit` run before a
  job's terminal state is published (`job.cancelled` for on_exit); NaN/Infinity rejected; travel unknown
  after a reboot (`boot_id`); STOP's readback waits for a real MOTION update; RA 0h wrap; travel sign
  (positive = west, toward END) and holds recorded; `TELESCOPE_ABORT_MOTION` sent on a pulse stop when the
  driver has it (unverified on the E4, B7).
- Container smoke (`adp-test`, `indi_simulator_telescope`, real HTTP): foreign Host 421; hold on/off and
  stale heartbeat 409 `press_ended`; STOP during a hold; heartbeat loss ends a press; SIGTERM during a hold
  leaves both MOTION Off.

## Design pass (brief `docs/design/design-brief-2026-11-08.md`, items 1–13)

- **Missing values (1):** one helper `na(reason)` → `— reason` (`.na`); `shown(value, reason, fmt)` and
  `sparkline()` use it. No example numbers remain. Charts only plot real samples kept in the page
  (CPU temperature, guide RMS, HFR); fewer than two samples shows the `—` marker. Align result and watch show
  the toolkit's `pw.advise` status verbatim: `move` lists mm first with degrees for reference;
  `aligned`/`no_move`/`withheld`/`unavailable` show the toolkit's reason. Image·Running shows only
  frame/of/percent/exposure_s/elapsed_s/remaining_s. End step 1 maps `ekos.capture.state` to
  running/paused/stopped/unknown. "Camera free" comes from `locks.camera`.
- **STOP (3, 4):** confirm and sheet are **non-modal** `<dialog>.show()` at z-index 16 under a custom backdrop
  (15); STOP is z-index 20, so it stays topmost (a modal dialog's top layer would cover it). STOP calls
  `closeOverlays()`, which closes them with `returnValue "cancel"`. Visibility comes from server state:
  an active slew job in `queued`/`running` (frames, slewing, settling, solving), `locks.motion`,
  `nudge.holding`, or a local hold/step in flight. It is hidden while the slew waits for the next cycle,
  and on idle AlignResult.
- **Preflight (5):** not run when `/api/preflight/last` has no checks → hollow marker, "Not run yet · Run preflight".
- **Hold (6):** ends on window pointerup/pointercancel/lostpointercapture, slide-off (pointermove outside
  the button under pointer capture), `visibilitychange` hidden and window blur; `render()` skips while held.
- **Guide (7):** only a Start PHD2 button while `phd2.running` is false.
- **In-flight guard:** every action that waits on the server (Start Ekos/PHD2, Guide, Loop, Auto-select,
  Start/Stop live view, the watch marks, sequence start, Sync Ekos, preflight, timelapse solve, Start
  capture, slew start/cycle, watch start, align-again, travel reset) keeps the request in `state.pending`
  (keyed per button; `applyPendingButtons` re-applies it after every render) so the tapped button — and
  its twin on the other screen — disable with `aria-busy` and a short label (`Guiding…`, `Starting live
  view…`, `Syncing…`, `Running preflight…`). A repeat tap sends no second request; a confirm dialog the
  action owns runs first and the guard starts only after it is accepted. A failure shows the server's
  message through the ordinary error box and re-enables the button.
- **Watch marks:** each tap sends a fresh client `mark_id` with `{action, mark_id}`; a 200
  `{"duplicate": true}` (a repeated id, or a same-kind mark inside 2 s) is success, never an error. The
  client also ignores a same-mark re-tap for ~2 s. STOP, hold and step keep their own paths and are never
  routed through the guard.
- **Pressed feedback (CU):** `-webkit-tap-highlight-color: transparent` plus a short-lived `.pressed`
  class added on pointerdown/click (and `:active`) gives an immediate press flash on every button — a
  brightness drop in the night-red theme, never a white highlight.
- **Touch (8):** zoom, −/+ steppers, list rows and `summary` ≥ 44 px.
- **Where am I (9):** "Target <name> · Change" row; sheet (name, RA/Dec, Clear) → `POST /api/whereami/target`.
  The offset line comes from `target_offset` (`d_ra_deg<0` = W, `d_dec_deg<0` = S, `cost_min`).
- **Sequences (10):** rows `name · target · exposure × count` from `job`; Copy as quick takes
  target/exposure/count and the quick gain/offset defaults; Start posts `{file: path}`.
- **Timelapse (11):** picker from `GET /api/align/folders`; Solve stays disabled until a folder is picked
  and starts `align` with `raw_dir` = the folder path.
- Mock server speaks the real shapes (sequences, folders, slew `last_cycle`, `ekos.capture`, target, watch
  marks with `mark_id` de-duplication), with scenarios `nodata`, `nophd2`, `nopreflight`, `startfail`
  (503 from `/api/*/start`) and the test-only `POST /api/_test/slew_phase`, `GET /api/_test/start_counts`,
  `GET /api/_test/calls`; `ADP_MOCK_START_MS` delays the server-waiting endpoints and counts the calls.

## Testing

```sh
# server + tools (Mac; ~3 min)
uv run --offline --no-project --python 3.14 --managed-python python -m unittest discover -s tests/pi -t .
# toolkit (from toolkit/stars/2026-10-06)
PYTHONDONTWRITEBYTECODE=1 MPLBACKEND=Agg uv run --offline --no-project --with numpy==2.5.3 --with pillow==12.3.0 \
  --with scipy==1.18.1 --with astropy==8.0.1 python -m unittest discover -s analysis -p 'test_*.py'
# UI against the fake API
python3 tests/webapp_ui/mock_server.py --port 8099      # open http://127.0.0.1:8099
```

Simulator image used for container checks (not in the repo): Arch Linux ARM + `libindi` (simulators),
`phd2` from the `[astromatto]` repo, `xorg-server-xvfb`, numpy, pillow. Recipe: `FROM
menci/archlinuxarm`, add `DisableSandbox` under `[options]` in `pacman.conf`, add the `[astromatto]`
repo (`Server = http://astroarch.astromatto.com:9000/$arch`, `SigLevel = Optional TrustAll`).
The core accepts simulator device names only through `Config` overrides (no env var).

## Open items

- Bench B1–B14; sky S1–S5.
- R1 D-Bus start path (B3) and sequence path (B5); R2 SV705C ROI/binning (B6); R5 MCP read-only token
  refusal, 60-request limit, `mount_sync` epoch; R6 pulse guides after a sync.
- `pulse_ready` heuristic (TIME_UTC year ≥ 2020 + plausible site) unverified (B7).
