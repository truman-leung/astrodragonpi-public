---
title: "Web app design"
status: current
summary: "Contract for the app: features, screens, API, security, safety and bench checks B1-B30."
read_when: "Changing an endpoint, a screen, a refusal rule or a bench check."
---

# 09 — ADP web app: design (2026-11-08)

Status: **design agreed with the user on 2026-11-08; nothing is built.** Implementation
needs a separate go-ahead. Brief: `08-webapp-brief.md`. Code, `README.md` and `AGENTS.md` win over
this file where they differ; every "unverified" item below must be checked on the bench before it is
relied on in the field.

**Amended 2026-11-11** (server side implemented, front end in the same wave; the API additions are
marked "added 2026-11-11"): §4.2 unit (`CPUQuota=200%`, no `MemoryMax`), §5.3 status fields, §5.4
`/api/preflight/last`, §5.6 `POST /api/mount/reconnect`, §5.7 live-view `color`, §5.9 travel
prompt/auto-stop + `POST /api/travel/continue`, §5.13 the sequence-frame preview routes, §9.2
B15–B19.

**Amended 2026-11-13** (code `51951ef` + `0ffa137`, from the bench session in
`docs/design/repo-review-2026-11-12.md` §7–§8; installed on the Pi on 2026-11-13): §5.3 `status.mount.detail` and a
`reachable` that means "driver connected"; the `indi_hung` alert (§3.6); §5.6 `POST /api/stop` returns
`confirmed`/`detail` and `POST /api/mount/reconnect` skips the Disconnect and names a missing E4; §5.8
`POST /api/ekos/restart` (Restart KStars) and the `sequence_exceeds_travel` refusal; §9.2 B20–B24.

**Amended 2026-11-14** (code `19258eb` + `0601c13`, installed on the Pi 2026-11-14): the INDI liveness
check needs the mount's own `CONNECTION` answer, so a server that broadcasts other traffic while the
mount driver is deaf no longer looks reachable; both deaf cases say "tap Restart KStars" (§5.6, §3.6),
Reconnect mount answers 503 `indi_hung` in that state, and `tracking_lost` was confirmed on the
hardware. Also: the 12 sequences now live in the repo (`pi/sequences/`) and are installed conffile-style
by provision step 20 (I3), and quick sequences go to `~/adp-sequences/quick/` (newest 10, never listed; H8)
— §3.4, §5.8.

**Amended 2026-11-15** (H12, not yet installed or exercised on the Pi): a dead USB controller
(`xhci_hcd … HC died`: every USB device gone at once, only a reboot helps) has its own state and alert —
`status.usb`, the `usb_dead` error alert, reboot wording instead of "tap Restart KStars", Restart KStars
409 `usb_dead` and Reconnect 503 `usb_dead` (§3.6, §5.3, §5.6, §5.8); `status.storage.stale`/`age_s`, and
the SSD probes (free space, the Where am I frame plan) run off the status path so a hung SSD cannot stall
`GET /api/status` (§5.3); the preflight `usb` line (T1 list); §9.2 B25.

UI mockups (15 iPhone screens, night-red theme, design tokens): `docs/design/ui-mockups/` —
`png/` to look at, `html/` for markup and styles; see its README.

## 1. Decisions (agreed 2026-11-08)

| # | Question | Decision |
|---|---|---|
| 1 | App login | **Hotspot WPA2 password only**, no app PIN. Consequence: the default AstroArch password `<AstroArch default>` must be changed (§6); preflight WARNs while it is unchanged. |
| 2 | Interactive prompts | **App mode on the tools**: small non-interactive flags on `dragon-slew` and the toolkit's `polar_watch.py` (§8 T4/T5). Terminal behaviour stays as today. |
| 3 | Ekos/PHD2 start-up | **Buttons in v1**: start KStars with the `ADP Platform` profile and drive PHD2 from the app (bench verification first, §9 B3/B4). |
| 4 | Manual W/E nudge | **In v1**, both a hold (≤ 10 s press) and **stepped** nudges. |
| 5 | Reachability | **Hotspot only** (`10.42.0.1`), plus `127.0.0.1` for SSH-tunnelled bench tests. Not on the home LAN. |
| 6 | Transport | **Plain HTTP for now.** HTTPS (home-made certificate) stays a later option. |
| 7 | Travel timer | **71 min**, warnings at **60 min** and **5 min left**. |
| 8 | Heat | **Warn only**; the app never refuses an action for temperature. |
| 9 | Alerts | **In-app only** (banner + sound while the app is open). Web push cannot work offline (it needs Apple's servers); lock-screen alerts are out of scope. |
| 10 | Live view | **In v1**, for focusing (user request). |
| 11 | Imaging | **In v1**: start/stop Ekos capture sequences from the app (user request). |
| 12 | Where am I? | **In v1** (F13; user, 2026-11-08 review). Always hint-first (§5.11); blind only after a confirm. |
| 13 | Ekos MCP | Used where it overlaps D-Bus: Ekos state, last frame, target names, sync (§5.12). D-Bus stays for launching KStars, starting/connecting the profile and capture sequences (MCP has no tools for them). Mount RA/Dec and STOP stay direct INDI. |
| 14 | Sync Ekos path | **MCP `mount_sync` with the full token** (user). Direct INDI sync with MCP in Read-only mode was offered and declined. Read-only mode stays **off**; every control tool except `mount_sync` is unticked (O8 decided 2026-11-08: option a). |
| 15 | Where am I during an Ekos sequence | **Solve Ekos's newest frame in v1** (user): toolkit change T11; the camera is never touched. |
| 16 | Assistant access (§12) | **Existing SSH key** (user). "Read-only token only" is then a working rule, not an enforced limit. |

## 2. Feature list

### v1 (must)

| ID | Feature | Drives |
|---|---|---|
| F1 | Status strip on every screen: clock ✓/✗, CPU °C + throttle flags, SSD free (or buffer hours), travel time left, active job, PHD2 state; **STOP** whenever motion is possible | sysfs, `vcgencmd`, `findmnt`/`df`, INDI, PHD2 events, Ekos MCP `ekos_status` (§5.3) |
| F2 | Start-of-night gate: **Set Pi clock from this phone** (browser time → `sudo -n dragon-settime <epoch>`), then **preflight** grouped FAIL/WARN/PASS. Alignment, motion, live view and imaging are locked until the clock check passes | `dragon-settime`, `dragon-preflight --json` (T1) |
| F3 | Start Ekos (KStars + profile `ADP Platform`, connect devices) and PHD2 (launch, connect, loop, auto-select star, guide, stop) | KStars D-Bus to launch KStars and start/connect the profile; Ekos MCP `ekos_status` to confirm the connection (INDI/D-Bus fallback); PHD2 JSON-RPC :4400 (unverified: B3/B4; MCP measured: B13) |
| F4 | **Live view / focus**: main camera ROI stream, tap-to-place ROI, exposure/gain/offset, stretch, zoom, HFR/FWHM readout with trend, "best so far" marker, Bahtinov use (just a stretched 1:1 ROI) | INDI SV705C (`adp_indi.py`, T7); worker `liveview.py` |
| F5 | Alignment, fast path: `dragon-capture` + `dragon-slew` as one guided loop (confirm sheet → Run cycle → progress → result card with the mm move and degrees, verbatim advice → "I moved the base, measure again" → Done), pole-error trend | `dragon-capture --json`, `dragon-slew --app` (T4) |
| F6 | Alignment, fallbacks: `dragon-watch` with **I slewed** / **I moved the base** buttons; `dragon-align` on a folder with hints | `dragon-watch` + `polar_watch.py --marks-file` (T5), `dragon-align` |
| F7 | Mount: RA/Dec, tracking state; **nudge** W/E: hold (≤ 10 s) and stepped (15″, 1′, 5′; §5.6) | INDI `LX200 OnStep` |
| F8 | **Imaging**: start an Ekos sequence (a saved `.esq`, or a quick form → generated `.esq`), progress (frame n/N, current exposure), stop; warns when the sequence outlasts the travel left | KStars D-Bus `Ekos/Capture` to load/start/stop and for progress (MCP has no capture tools); MCP `image_last_info` for HFR and stars, and `/api/preview/*` for the frame preview (F12) — `image_last_thumbnail` errors on this KStars, is not called, and its passthrough route was removed 2026-11-18 (unverified: B5) |
| F9 | Travel: **Platform at START** starts a 71 min countdown; slews and nudges update a position estimate; warnings at 60 min and 5 min left | app state |
| F10 | Monitor: temperature/throttle history, storage, mount, guiding RMS (from PHD2 `GuideStep` events), capture progress | as above |
| F11 | End of night: **Check SSD in use** (lists blocking processes), **Shut down Pi**, then the power-off order (ACT LED → Pi → hub → E4) | `sudo -n dragon-shutdown --check`/`dragon-shutdown` (T3) |
| F12 | Jobs and logs: live tail of any job's console, exit status in words (§5.2) | job runner |
| F13 | **Where am I?** One tap: one full frame → plate solve → RA/Dec, field rotation, the nearest named object and the offset from tonight's target; optional **Sync Ekos** so the KStars map shows the real pointing (§3.7, §5.11) | `dragon-whereami --json` (T10), toolkit `tp.solve_frame` with T11, Ekos MCP (§5.12). **v1** (§1 #12) |

### v1.x (should)

- Latest alignment-frame preview (small stretched JPEG on request).
- Past runs: pole error per alignment run from `validation/*/latest.json|summary.json`.
- `dragon-offload` with dry-run preview (needs the SSD; useful at home over the hotspot).
- Guide-camera snapshot (PHD2 `save_image`).
- HTTPS with a home-made certificate (screen wake lock while the app is open).

### Later

- Travel camera (alpha): `where`, LED, calibrate; replaces the time-based position estimate.
- GPS/RTC status (phase 2), Ekos Scheduler, framing solves (Ekos Align), native app on the same API.

### Stays in VNC

Ekos profile/optical-train/sequence **editing** beyond the quick form, Ekos Align framing, PHD2
calibration troubleshooting and brain settings, AstroDMx (planetary, drift tests, tracking-session
captures), KStars target selection, anything not listed above.

### Never in the app

`update-astroarch` / `pacman -Syu`, `provision.sh`, `dragon-snapshot` (password sudo by design),
the toolkit push (Mac only), deleting or renaming capture/validation data.

## 3. Screens and flows (iPhone Safari, portrait, one hand)

- **Install**: Safari → `http://10.42.0.1` → Share → Add to Home Screen. Standalone display
  (`apple-mobile-web-app-capable`, black status bar, `viewport-fit=cover`, safe-area insets).
- **Theme**: night red. Background `#000`, text/controls deep red (`#b3001b`-ish, ≥ 4.5:1 on black
  for body text), no white anywhere (images are rendered in red: the live view maps grey → red),
  no dim mode (dropped 2026-11-08: no toggle). Touch targets ≥ 44 px everywhere (zoom, steppers,
  disclosure rows included), large targets (≥ 48 px) for primary actions, primary actions in the bottom
  third, no hover-dependent UI.
- **Layout**: status strip on top (F1); bottom tab bar **Tonight · Align · Focus · Image · More**
  (More = Mount, Guide, Monitor, Jobs, End). **STOP** floats bottom-right whenever motion is possible
  (any motion job, nudge armed, or a slew cycle running).
- **Missing values (2026-11-08)**: when a value is absent or not yet known, show "—" plus a short reason
  ("— INDI not connected", "— no reading yet", "— waiting for frame"), never an example or stale-looking
  number. The align result card shows the toolkit's own text (statuses aligned / no_move / move /
  withheld / unavailable), mm first, degrees for reference; withheld/unavailable show the toolkit's reason.
  Image · Running shows only what the server sends (frame/of, percent, exposure, elapsed, remaining).
- **Icon**: `apple-touch-icon.png` 180×180, Astro Dragon Pi dragon coiled around a star
  (`docs/design/ui-mockups/icon/`).

### 3.1 Tonight (first run each night)

1. Banner if the page cannot reach the API ("not on the AstroDragonPi Wi-Fi?").
2. **Set Pi clock from this phone** (big button). Shows before/after and the offset. Repeatable.
   The one-line **GPS** status (added 2026-11-17, §5.14) shows the dongle: `status.gps.detail`, e.g.
   "GPS 3D fix (7 satellites used)" or "No GPS fix yet (3 satellites seen): needs open sky".
3. **Preflight**: until one has run this session, the step shows a hollow marker and "Not run yet ·
   Run preflight" (never a done state). FAIL lines first, each expandable to its README §11 fix text; re-run button.
   `platesolve`/`travel`/`ssd` WARN texts are shown verbatim with the §9 step-3 interpretation.
4. **Start Ekos** → state: KStars up → profile started → mount ✓ camera ✓.
   **Start PHD2** → connected → looping.
5. **Platform at START** (confirm) → starts the travel countdown.

**Amended 2026-11-18 (night-start 3.1/3.6):** The cards above become the ordered **Tonight
checklist** — one row per start-of-night step 1–11, rendered from `status.night` with a
`Done`/`Next`/`Attention`/`Optional` badge, the server's one-line `detail` and one action (Run
preflight, Start Ekos, Reset mount position, Start live view, Open Align, Platform is at START,
Where am I, Start PHD2/Guide, Open Image). A top line says **Ready to image** when `night.ready` is
`done`, else **Next: <first todo>**. The existing cards (clock, preflight detail, Ekos & PHD2,
Platform at START, auto-stop, restart/tracking faults) keep their content inside their rows. The
clock row is automatic (DS3231 at boot, GPS/NTP later); **Set from this phone** stays as a fallback
and the GPS line is unchanged.

**Amended 2026-11-19 (usability pass, `docs/design/usability-review-2026-11-19.md`, front end
only):** only the first open step (`night.ready.missing[0]`) is badged **Next**; later open steps
read **To do**, the Image row **Waiting**/**Ready**. The badge sits on the detail line under the
title. The next row has a full-ink border and the only filled button; other row buttons are
outlined. The top line is a button carrying the next step's detail that scrolls to its row
(`night-next`). A preflight with no FAIL folds its list; Restart KStars appears in the Ekos row
only once Ekos runs; the Focus row's button opens Focus **and** starts live view (`focus-live`);
the Position row shows Where am I's disabled reason as text; a Sync Ekos started from Tonight
returns to Tonight.

### 3.2 Focus (live view)

- Full-frame overview (binned; slow) → tap a star → ROI view (default 512×512 px, 1:1).
- Controls: exposure stepper (0.01–5 s), gain, offset (*2026-11-19:* exposure presets .1/.2/.5/1/2/5 s
  plus −/+ along the ladder 0.01…0.5, 0.7, 1, 1.5, 2, 3, 4, 5 s; gain/offset −/+ repeat while held;
  values show at once and one `POST /api/liveview/settings` goes 0.7 s after the last change; a
  note over 2 s (single exposures) and below gain 255 with a 260/10 reset), stretch (auto / manual black-white), zoom 1×/2×,
  crosshair. Readout: HFR and FWHM (arcsec, from 0.5001″/px) of the brightest unsaturated star,
  trend sparkline (last 30 frames), best-so-far marker, saturation warning. The readout is `—` when
  no source clears the noise (capped, starless or saturated frame) — see the worker method below.
- Start/Stop. The stream stops when the page is still hidden after 25 s (2026-12-24; at once before) or after 3 min without a touch (lifecycle,
  not a heat block). Refused while the camera is busy (§4.6).

### 3.3 Align

- Choose: **Slew (fast)** · **Watch** · **Timelapse**.
- **Site** (added 2026-11-17, §5.14): one row on all three methods. Shows **Balcony (default)**, a
  stored GPS site ("GPS 46.12° N, 74.90° W, 250 m · set 21:40") or an automatic one ("GPS (auto)
  46.12° N, 74.90° W, 250 m · set 21:40"; adopted without a tap, §5.14) with **Use current
  location** (enabled only with a `status.gps.state == "3d"` fix; otherwise the row shows
  `gps.detail`, e.g. "No GPS fix yet (3 satellites seen): needs open sky") and **Use default**
  (back to the balcony, and stops automatic adoption for this boot).
- Capture settings (all three methods): the preset's exposure, gain, offset, frames per burst and interval are shown and editable before **Start capture**; the last-used values are remembered per preset.
- **Slew loop**: object name (default `north-1`, next free suffix suggested) → **Start capture** (bursts
  arrive, count shown) → automatic checks (tracking on, mount reachable, travel room) → confirm sheet
  "Platform at START end, tracking on. This slews the platform ~6° west/east." → **Run cycle N** →
  progress A frames → slewing (STOP large) → settle → B frames → solving → **result card**: pole
  error, the mm move ("RAISE north end 4 mm · swing north end EAST 12 mm [0.9°]"), toolkit advice
  verbatim → **Measure again after moving the base** / **Done**. Cycle history with pole-error trend.
- **Watch**: start capture at the watch preset → start watch → readings list → buttons **I slewed**,
  **I moved the base** → Stop.
- **Timelapse**: pick a capture folder from the server's list of recent capture folders (never guessed) → hints → Run → correction card.

### 3.4 Image

- Pick a saved sequence — `~/adp-sequences/*.esq` (the 12 files provision step 20 installs from
  `pi/sequences/`, conffile-managed; a file you edit in Ekos is never overwritten) plus any extra
  folder the user adds; each row: name · target ·
  exposure × count, from the server; gain/offset are not parsed, so not shown — or
  **Quick sequence**: target name, exposure, count, gain, offset → the app writes an `.esq`. A saved sequence runs with its own values; the app shows them and offers **Copy as quick sequence** (pre-fills target, exposure, count; gain/offset from the quick defaults) to change exposure/gain/offset without editing the original
  (§5.8) and shows the total time.
- Before start: checks clock, Ekos connected, camera free, PHD2 guiding (warn if not), and the
  travel left vs the sequence time (warn: "sequence is 64 min, 41 min of travel left").
- **Amended 2026-11-18 (night-start 3.3/3.6):** the pre-start checks become the server's
  precondition list (§5.8): a Light sequence with any unmet warning is refused 409 `preconditions`
  and the phone shows a sheet — every item (warning or information) with its plain sentence, the
  estimate, and **Start anyway** (re-posts the same body with `"accept_warnings"` = the warn codes
  the sheet listed, 2026-11-19 review F6) / **Cancel**
  — in place of the old single travel dialog. *2026-11-19 usability pass:* items are titled in
  plain words (code in `data-code`), **Fix on Tonight** (`preconditions-tonight`) is the filled
  button and Start anyway is outlined; New sequence shows "Not done tonight: …" with Open Tonight
  before Start (Light only). A Dark/Flat/Bias-only sequence lists no
  mount/travel/position/guiding items. When the selected sequence's target differs from the Where am
  I target, the screen also shows "Framing target is X, the sequence target is Y" with **Use Y**.
- Running: frame n/N, exposure progress, last frame time, PHD2 RMS; **Stop sequence**.

### 3.5 Mount / Guide / Monitor / End

- **Mount**: RA/Dec, tracking. **Arm nudge** (confirm once, armed 2 min) → W/E **hold** buttons
  (press-and-hold, released = Off, max 10 s) and **step** buttons 15″ · 1′ · 5′. STOP always shown.
  **Amended 2026-11-18 (night-start 3.6):** a **Tracking** row — the state plus **On** / **Off**
  (`POST /api/mount/tracking`; Off asks first and is greyed while PHD2 guides or a sequence runs,
  with the reason) — and **Reset mount position** (`POST /api/mount/reset_position`; behind a
  confirm; the cure for OnStepX's passed pole limit without a power cycle).
- **Guide**: **Start PHD2** replaces the guide buttons while PHD2 is not running; once running, the
  normal view. PHD2 state, connect, loop, auto-select, guide (settle 1.5 px / 10 s / 60 s timeout),
  stop; RMS RA (Dec is off), star SNR, last alert. **Amended 2026-11-18:** a **Settle** line shows
  `status.phd2.settle` verbatim ("settling…", "settled (0.6 px)", "settle failed: <reason>") and a
  **Recalibrate** button re-guides with `{"recalibrate": true}` behind a confirm.
- **Monitor**: temperature/throttle chart (last hour), storage, travel, capture progress.
- **End**: stop the sequence → stop guiding → **Check SSD in use** → **Shut down Pi** (confirm) →
  "Wait for the green ACT LED to stop, then remove power: Pi → hub → E4."

### 3.6 Alerts (in-app only)

Banner + short tone (Web Audio, after the first tap unlocks audio) for: travel 60 min / 5 min left,
CPU ≥ 78 °C or new throttle bits, PHD2 `StarLost`/guiding stopped, a job failed, SSD < 20 GB or
buffer < 2 h, clock not synced, Ekos sequence ended or aborted, and (2026-11-13) `tracking_lost` (error: "The mount stopped tracking: <error>. Stars will trail. …", one per incident; confirmed on the Pi 2026-11-14) and `indi_hung` ("INDI is not
answering: tap Restart KStars", error level, with a **Restart KStars** button; `19258eb` — the driver-deaf variant reads "the mount driver is not answering: tap Restart KStars"), and (2026-11-15, H12) `usb_dead` (error, one per incident: "Every USB device has dropped off the Pi: the cameras, the mount and the SSD are gone. The Pi's USB controller has stopped and only a reboot brings it back (Restart KStars cannot). Tap Shut down (pull the power if the Pi does not switch off), check that the USB hub has its own power, then power on and start again."). While `status.usb.dead` is true the app shows a filled red **USB stopped: reboot the Pi** box first on every screen with **Shut down the Pi** (opens End of night), hides every Restart KStars button and hint and the Reconnect mount button, and an `indi_hung` alert opened in that state reads "INDI is not answering because every USB device is gone: reboot the Pi (Restart KStars cannot fix this)". Each alert is also kept in an alert
list. Nothing reaches the lock screen.

### 3.7 Where am I?

- A **Where am I?** button on the Align, Mount and Focus screens. (The original text also put it on "the status strip's mount chip"; the strip has no mount chip in §3 or the UI canvas, so it stays off the strip: §13 N6.)
- When another job owns the camera it reuses that job's newest frame, pauses live view, or waits for the next burst (§4.4 "Where am I and the camera"); it is refused only during a slew/nudge or when no fresh frame exists, with the holder named.
- Flow: tap → "capturing" (1 s frame) → "solving (hint: <source>)" with elapsed seconds → result card: RA/Dec, field rotation, scale, solve time, hint source, nearest named objects with separation, and — when a target is set — "target is 1.8° W, 0.4° N" plus the platform time that offset costs. Buttons: **Again**, **Sync Ekos** (confirm; full MCP token; §5.12), **Use as alignment hint** (pre-fills the slew/align hint fields).
- **Target** row on the result card: "Target M57 · Change" (name resolved via MCP/offline catalog, or
  RA/Dec, or Clear → `POST /api/whereami/target`); the offset line uses the server's real direction and
  `target_offset.cost_min`, never a fixed nudge.
- The result card says how long it stays valid: the solve (and a sync made from it) describes the pointing until the Dob is **moved by hand** on the platform. Platform motion (tracking, slews, nudges, moves from Ekos or the OnStep app) is followed through the mount's RA. After a hand move, tap again.
- When only a blind solve is left, the button asks first: "No usable hint — a blind solve takes ~3 min on the Pi. Pick a rough area instead?" with a short list: the target the user set (off when none is), the Polaris area, the zenith and the bright stars more than 25° up now, from the night site and the Pi's clock (2026-12-24; fixed summer stars before).
- Measured on the Pi 2026-11-08 (north-align fixture, 00h25m41s frame 1, Pi at 84 °C without a heatsink, so throttled): good hint **2.3 s**, hint 10° off **7.8 s**, hint 25° off **33.7 s**, blind **183.4 s**; all four gave the same answer (RA 5.2917 h, Dec +45.943°). Earlier cool hinted solves: 0.7–1.6 s/frame. The hint is what makes the button fast.

## 4. Architecture

### 4.1 Processes

```
iPhone Safari ──HTTP/SSE──> adp-app (systemd, user astronaut, 10.42.0.1:80 + 127.0.0.1:80)
                              ├─ static files  /usr/local/share/astrodragonpi/app/
                              ├─ job runner ──> dragon-* commands (subprocess, own process group)
                              ├─ INDI monitor client ──> localhost:7624 (BLOBs off)
                              ├─ PHD2 client ──> localhost:4400 (JSON-RPC + event stream)
                              ├─ KStars/Ekos ──> D-Bus session bus of the desktop (dbus-send)
                              ├─ Ekos MCP client ──> 127.0.0.1:8765/mcp (JSON-RPC, bearer token; §5.12)
                              └─ live-view worker (child process, numpy+pillow) ──> INDI BLOBs (ROI)
```

- **Server**: `pi/adp_app.py`, Python **stdlib only** (`http.server.ThreadingHTTPServer`,
  `json`, `subprocess`, `threading`, `socket`), run under the project's pinned interpreter
  `uv run --offline --no-project --python 3.14 --managed-python python adp_app.py`. No framework: no
  new wheel to warm, nothing to break offline.
- **Live-view worker**: `pi/liveview.py`, `uv run … --with numpy==2.5.3 --with pillow==12.3.0`
  (both already warmed by provision step 15 for the travel camera). Started on demand, one at a time,
  killed when the stream stops.
- **INDI**: reuse `burst_capture.py`'s stdlib XML client, moved to `pi/adp_indi.py` (T7) and
  imported by `burst_capture.py`, `adp_app.py` and `liveview.py`. The monitor connection sends
  `enableBLOB Never`; the live-view connection enables BLOBs for the camera only.
- **Front end**: `pi/app/` — `index.html`, `app.js`, `app.css`, `manifest.webmanifest`, icons.
  Vanilla JS, no build step, no CDN (offline), target < 200 KB total.
- **Port**: 80 (8080 is the noVNC page). The unit grants `AmbientCapabilities=CAP_NET_BIND_SERVICE`.

### 4.2 Install (`pi/provision.sh`)

- New files in `REQUIRED_FILES`/`SHARE_PY`: `adp_app.py`, `adp_indi.py`, `liveview.py`, `app/*`,
  plus every feature module (`adp_mount.py`, `adp_liveview_api.py`, `adp_ekos.py`, `adp_whereami.py`,
  `adp_align.py`, `adp_preview.py`, `adp_gps.py`); the provision lists must name each one.
- New step **20 app** (prints `[20 app] ok|changed|skipped`; the AGENTS.md line count of the
  vocabulary becomes 21): installs `/etc/systemd/system/astrodragonpi-app.service` (text compare for
  idempotency), `systemctl enable --now`, and checks the uv cache can run the server offline
  (`uv run --offline … python -c 'import adp_app'`).
- Unit essentials: `User=astronaut`, `WorkingDirectory=/home/astronaut`,
  `Environment=DISPLAY=:0 XDG_RUNTIME_DIR=/run/user/1000 DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus`
  (B2, 2026-11-08: no fixed `XAUTHORITY` — SDDM's file is random per login, the app reads it from
  `systemctl --user show-environment`), `Restart=on-failure`, `Nice=5`, `CPUQuota=200%` — **no `MemoryMax`** (added 2026-11-11, F3/F9: the
  kernel boots `cgroup_disable=memory`, so the old 300 MB limit was never enforced, and jobs and the
  workers inherit this cgroup, so 50 % throttled solves and live view as well).
- Step 12 records `/var/lib/astrodragonpi/hotspot_psk_set` when it changes the hotspot password (T9).

### 4.3 State and logs

- App state: `~/.local/state/astrodragonpi-app/` — `state.json` (travel reset in `CLOCK_BOOTTIME`
  seconds, so a clock sync cannot shift it; position estimate; nudge totals), `jobs/<id>/` (`job.json`,
  `console.txt`, `events.ndjson`), `alerts.ndjson`. Jobs older than 14 days are pruned (app files
  only; tool outputs are never touched).
- Server log: journald (`journalctl -u astrodragonpi-app`), one line per request and per job state.

### 4.4 Locks and coexistence

| Lock | Held by | Refusal shown |
|---|---|---|
| `camera` (SV705C) | live view, `dragon-capture`, Ekos sequence started by the app; also checked against Ekos D-Bus capture status and an AstroDMx process | "camera busy: <holder>" |
| `motion` | `dragon-slew` cycle, nudge, STOP | "platform moving" |
| `solver` | `dragon-align` (batch solve of every frame) and `whereami` (its own solve, seconds). `dragon-slew`/`dragon-watch` solve a few frames per cycle or burst and do **not** hold it, otherwise Where am I would be refused for a whole watch session (§13 N5) | "a batch solve is running" |
| `clock` gate | everything except status, clock, preflight, shutdown | "set the Pi clock first" |

- Nudges are refused while PHD2 is `Guiding` ("stop guiding first") and while a slew cycle runs.
- Live view restores the camera's `CCD_FRAME`, `CCD_BINNING`, `UPLOAD_MODE` and exposure settings it
  changed, so Ekos's next capture is unaffected.
- `dragon-capture`'s documented rule (no Ekos sequence at the same time) is enforced by the camera lock.

#### Where am I and the camera (reviewed 2026-11-08)

| Camera holder when Where am I is tapped | What Where am I does |
|---|---|
| nobody | takes `camera` for one 1 s capture (`dragon-capture`), releases it, then solves |
| live view (this app) | pauses the stream, captures as above, resumes (about a 5 s gap) |
| a `dragon-capture` job | reuses its newest complete frame (`capture.ndjson`) if < 60 s old; else waits for the next burst when it is due within 60 s; else refuses with the next-burst time. Never sends its own exposure (the driver drops overlapping exposures) |
| an Ekos sequence | solves Ekos's newest complete frame from the Ekos capture directory (T11, decided §1 #15); never sends an exposure |
| AstroDMx | reuses the newest `*__data.fits` in today's AstroDMx tree if < 60 s old; else refuses ("AstroDMx has the camera") |
| a slew cycle or nudge (`motion`) | refuses until it ends: the field is moving |

- "Fresh" is checked from file times, and MCP `image_last_info` (which sees frames from any INDI client) is used to know a new frame arrived. The file solved is always the **original** frame, never KStars's cache `/tmp/mcp_cache_<camera>.fits` (overwritten by the next frame, outside the capture tree, and refused by the toolkit's name check).
- `whereami` waits up to 60 s for the `solver` lock if `dragon-align` holds it, then refuses.

### 4.5 CPU / thermal budget

- Idle server < 2 % CPU: status sampled every 5 s from sysfs (`thermal_zone0`, throttled flags via
  `/sys/devices/platform/soc/soc:firmware/get_throttled` or `vcgencmd` every 10 s), `df` every 30 s,
  INDI/PHD2 values pushed by their own events. One SSE stream per open page.
- Live view, single exposures (the fallback): request cap (`fps_max`) default 4 frames/s, up to 6
  (167 ms) — a request cap, not a promise: never faster than exposure + readout allows (exposures are
  sequential, never queued; achieved `interval_ms` reported). Measured 2026-11-08 on the SV705C, the
  driver adds ≈ 1.1 s per frame, so the single-exposure ceiling is ≈ 0.9 fps however short the
  exposure (0.64 fps at 0.5 s, ≈ 0.6 fps through the app; B6) — the "250 ms interval" of the original
  spec is **not reachable through `CCD_EXPOSURE`** and is only met by the video stream below.
  ROI 512² → 256² grey after 2×2 Bayer superpixels → JPEG ~30 KB.
- Live view, video stream (**added 2026-11-15**, `docs/design/liveview-stream-2026-11-15.md`): the
  camera's own `CCD_VIDEO_STREAM`, RAW frames, `LIMITS_PREVIEW_FPS` = round(`fps_max`) + 1 clamped
  1..6 (one fps of headroom over the worker's own pacing: a throttle equal to the exposure-bound
  rate halved the delivered rate, measured 2026-11-19, review F4). Region
  view: unbinned, default 4 fps (measured 5.5–5.7 fps at 0.1 s). Overview: the full frame binned 2×2
  at the camera (1928 × 1090), default 2 fps (3 until 2026-11-18), then 4× software binning, so the JPEG and the
  `overview` metadata stay as before. `capture` says which path is live and `stream_note` says why it
  is not (exposure above 2 s, no driver support, `ADP_LIVEVIEW_STREAM=0`, a refused 2×2 binning, or a
  fallback after 5 s without a frame or five malformed frames). B26.
- Full-frame overview, single exposures: 8× binned in software, ≤ 1 frame every 3 s.
- Heat is surfaced (strip colour, alerts at ≥ 78 °C and on new throttle bits) but never blocks (§1 #8).
  The design still assumes the heatsink goes on before the first field night (HANDOFF).

## 5. API (JSON over HTTP; SSE for streams)

### 5.1 Conventions

- Base `/api`. Request/response `application/json; charset=utf-8`. Times ISO 8601 UTC plus
  `mono_s` (server `CLOCK_BOOTTIME`) where ordering matters across a clock sync.
- POSTs must carry `Origin` equal to the app's own origin (cheap cross-site guard; §6).
- Errors: `{"error": {"code": "<slug>", "message": "<human text>", "exit_code": <int|null>, "detail": {...}}}`
  with HTTP 400 (bad request), 409 (refused: lock, gate, existing output, shutdown refusal),
  422 (tool usage error), 500 (runtime failure), 503 (INDI/PHD2/KStars unreachable).

### 5.2 Exit-code mapping (from AGENTS.md + code)

| Exit | Meaning (tool) | Job state | UI wording |
|---|---|---|---|
| 0 | ok | `succeeded` | done |
| 1 | runtime failure / preconditions; toolkit `status != ok` | `failed` | "failed: <last stderr line>" |
| 2 | usage or **refusal** (existing output, `--site-gps`+`--site-*`, no GPS fix, bad time, SSD files open) | `refused` | the tool's own refusal line verbatim |
| 3 | `dragon-travel`: outside travel. **`dragon-shutdown`: SSD unmount failed, not powering off** (in code, missing from AGENTS.md: T3 documents it) | `failed` | per tool |
| 10/11 | `dragon-sync --check` differs / no toolkit | — (status only) | |
| 130 / SIGINT | cancelled | `cancelled` | "stopped" |

### 5.3 Status and events

- `GET /api/status` → `{clock:{ok,detail}, cpu:{temp_c,throttled_hex,flags[]}, storage:{root,
  free_gb (GiB — `df -BG`'s unit, the number `dragon-preflight` prints as "GB"), buffer_files,
  buffer_hours}, travel:{reset_at, elapsed_min, left_min, position_deg,
  estimate:true}, mount:{reachable, ra_h, dec_deg, tracking, motion:{west,east}, detail}, ekos:{running,
  connected, capture:{state, frame, of}}, phd2:{running, state, rms_ra_arcsec}, jobs:[{id,kind,state}],
  locks:{camera,motion,solver}, alerts_unread}`. **Added 2026-11-13:** `mount.error` (OnStep's own error text or null; when set `detail` reads "the mount reports: <error> — tracking is off") and `mount.detail` (why `reachable` is false; null otherwise; the other mount values are `null` then, see §5.6). **Added 2026-11-11:** `liveview.color` (bool),
  `ekos.sequence_last` (`null`, or the last ended run: `{name, target, frames, frames_planned,
  started_at, ended_at, ended_state}`, persisted across restarts) and three travel fields present in
  every state: `travel.prompt` (`null`, or `{opened_at, deadline, deadline_at, answered,
  answered_at?, auto_stopped?}`), `travel.auto_stopped_at` (ISO UTC or `null`) and
  `travel.auto_stopped` (`[{name, stopped, detail}]`).
  **Added 2026-11-15 (H12):** `usb:{devices, root_hubs, dead, since, detail}` — the counts of
  `/sys/bus/usb/devices` (`ADP_USB_SYSFS`; `usbN` root hubs, `N-P[.P]` devices, interfaces ignored; both
  `null` when unreadable). `dead` = root hubs present, no device on two consecutive status ticks, and
  devices seen earlier this boot (this run, or an earlier run under the same boot id: `state.json`
  `usb_seen_boot`), so a Pi that never had anything plugged in never alerts; `detail` is "every USB
  device is gone (the Pi's USB controller stopped): reboot the Pi" while dead, else `null`. It ends when
  any device returns. While dead, every unreachable `mount.detail` is that sentence. `storage` gains
  `stale` (a free-space probe has been running 5 s or more: a hung SSD; the values are the last measured)
  and `age_s`. The free-space probe and the Where am I frame plan (which walks the capture folders on the
  SSD) run on their own threads, one at a time; a status call waits at most 0.5 s for a probe it started
  and never for one already running. Before this, every `/api/status` re-ran the frame plan on the
  request thread and stalled for about six minutes behind the dead SSD (2026-11-15). A stuck plan makes
  `whereami.available` false with "the capture folders are not answering (is the SSD hung or gone?):
  Where am I has to wait".
  **Added 2026-11-17 (phase 2):** `gps:{state, lat, lon, height_m, satellites_used, satellites_seen,
  age_s, detail}` (gpsd read off the request path) and `site:{source, lat, lon, height_m, set_at}`
  (the night's observing site) — §5.14.
  **Added 2026-11-18 (night-start):** `night` (the Tonight checklist, §5.3a below), `mount.position`
  (`{synced, synced_at, reason}`, §5.6) and `travel.basis` (`"mount"|"time"|null`, §5.9); the plain
  `travel` object above also carries `basis` now.

#### 5.3a `status.night` (the Tonight checklist, added 2026-11-18)

`{clock, preflight, ekos, site, focus, alignment, travel, position, guiding, ready}`. Every step but
`ready` is `{state: "done"|"todo"|"attention"|"skip", detail: "<one plain sentence>", at: "<ISO or
null>"}`; `ready` is `{state, missing: [<step keys>]}`. Built by `adp_app.night_status` from the
status providers plus the boot-keyed records (`night.focus`/`night.alignment`, §3.2 of the design) —
cheap, no disk I/O on the request path. `missing` lists the non-done, non-skip step keys in the
Part-1 order (clock, preflight, ekos, site, focus, alignment, travel, position, guiding). The rules:
preflight `done` only for a run made **by the app** this boot, under 6 h, with no FAIL; travel
`attention` once 5 min or less are left; position `attention` when a sync existed but the platform
was rewound or the mount position reset underneath it; guiding `skip` when PHD2 is not started.
- Sources (reviewed 2026-11-08): mount RA/Dec, tracking and motion from **INDI** (push; also works without Ekos); Ekos/INDI connection, profile and devices from MCP `ekos_status` when MCP answers (every 15 s while a page is open), else D-Bus and process checks; last frame from MCP `image_last_info` (on a new frame); Alt/Az/HA/pier side from MCP `mount_coords` only on the Mount screen; PHD2 from its event stream. MCP is never polled at the 5 s status rate.
- `GET /api/events` (SSE): `status` (every 5 s or on change), `job` (state changes, log lines),
  `alert`, `liveview` (frame metadata). Clients reconnect with `Last-Event-ID`. **Settled 2026-12-24:** a
  `job` event is flat, `{id, kind, state, exit_code, waiting_for}` plus `line` for a console line; it
  never carries the `result`, which the phone reads from `GET /api/jobs/<id>`.
  `tests/pi/test_sse_contract.py` checks that the server, the phone and the UI mock agree.

### 5.4 Clock and preflight

- `POST /api/clock {"epoch_ms": <browser Date.now()>}` → runs `sudo -n /usr/local/bin/dragon-settime
  <round(epoch_ms/1000)>` → `{before, after, offset_s}`; 422 on exit 2 with the tool's message.
- `POST /api/preflight` → job `preflight` → result `{checks:[{status,check,detail}], exit_code}` from
  `dragon-preflight --json` (T1). `GET /api/preflight/last` → `{checks, exit_code, at, job_id,
  boot_id, stale, fresh, age_s}`; **2026-11-11:** `boot_id` is the boot the result was made under and `stale` is
  true when that differs from the running boot (nothing stored: `checks:[]`, `exit_code:null`,
  `at:null`, `boot_id:null`, `stale:false`). **2026-11-18 (night-start 3.1):** `fresh` is true only
  when the result was made this boot **and** under 6 h ago (`PREFLIGHT_FRESH_S`) — the Tonight
  checklist's rule — and `age_s` is its age in seconds (`null` without a stored `at`). Only the
  app's own preflight runs are recorded, so a shell `dragon-preflight` does not make the step done.

### 5.5 Jobs

- `POST /api/jobs {"kind": <kind>, "params": {...}}` → `202 {"job_id"}`; 409 on lock/gate/refusal.
- `GET /api/jobs[?active=1]`, `GET /api/jobs/<id>` → `{id, kind, params, state: queued|running|
  waiting_input|succeeded|failed|refused|cancelled, exit_code, started_at, ended_at, output_dir,
  result, waiting_for}`.
- `GET /api/jobs/<id>/log?from=<byte>` → `{text, next}`; live lines also arrive on `/api/events`.
- `POST /api/jobs/<id>/input {"action": ...}` — only when `state == waiting_input`.
- `POST /api/jobs/<id>/cancel` → SIGINT to the process group; SIGTERM after 10 s; SIGKILL after 20 s
  (motion jobs also get an immediate STOP, §7.1).

| Kind | Command | Params | Inputs | Result |
|---|---|---|---|---|
| `capture` | `dragon-capture <object> --json [...]` | object, exposure, gain, offset, frames, interval, bursts, preset `slew|watch|align` | — | per-burst records from stdout, `summary` |
| `slew` | `dragon-slew <watch_dir> --app --label L [...]` (T4) | watch_dir (or capture job id), label, hint_ra/dec, slew_deg, first, site | `cycle`, `quit` | `latest.json` per cycle; `cycles.ndjson` |
| `watch` | `dragon-watch <watch_dir> --label L --marks-file <job>/marks [...]` (T5) | watch_dir, label, hints, site | `mark_slew`, `mark_move`, `quit` | `latest.json`, `readings.ndjson` |
| `align` | `dragon-align <raw_dir> --label L --hint-ra --hint-dec \| --blind [...]` | raw_dir, label, hints, site | — | `summary.json`, the `correction` lines |
| `whereami` | `dragon-whereami [<fits>] [--hint-ra H --hint-dec D [--radius-deg R] \| --blind] --json` (T10), once per ladder attempt | frame source, hint (§5.11) | — | `whereami.json` |
| `preflight` | `dragon-preflight --json` | — | — | checks |
| `shutdown` | `sudo -n dragon-shutdown` | — | — | text; exit 2 → `refused` with the process list |

- Labels: the app proposes `<object>`, `<object>-2`, … by checking the validation root first; a
  remaining exit 2 "refused: … exists" is shown verbatim with a "use <next>" button.
- The `slew` job's state comes from `events.ndjson` written by `align_slew.py --events` (T4):
  `waiting_cycle`, `waiting_frames(A|B)`, `slewing{direction,deg}`, `settling`, `solving`,
  `cycle_result{...}`, `abort{reason}`. `waiting_input` = the tool is waiting for `cycle`.

### 5.6 Mount and motion

- `GET /api/mount` → as in status, plus `slew_rate_element`, `pulse_ready` (time/site pushed).
- `POST /api/mount/arm {"armed": true}` → nudges allowed for 120 s (re-arm resets the timer). `armed:false`
  (disarm) is never clock-gated. Arm, hold-on and step are refused with 409 `slew_running` while a slew cycle runs.
- `POST /api/mount/hold {"dir":"west|east","state":"on|off","press_id":"<client id>"}` → `MOTION_<DIR>=On/Off`
  (implemented 2026-11-08 after the review; B2). One client-generated `press_id` per press:
  - `on` with a new id starts a press; the server registers it as pending **before** opening the INDI link,
    so an `off` that arrives while it is starting cancels it before On is sent;
  - `on` with the id of the active press is the 1 s heartbeat (refresh only);
  - `on` with the id of an ended or cancelled press → 409 `press_ended`; it never starts a new press;
  - `off` (any id or none) stops whatever is pending or active, is idempotent and is never clock-gated.
  The server enforces a hard **9 s** cap (OnStep cuts at 10 s) and ends the press after 1.6 s without a
  heartbeat (a lost phone connection stops it within ~2 s). Every press and step re-checks STOP and server
  shutdown immediately before On and on every poll (`app.stop_seq`/`app.closing`); a step aborted that way
  returns 409 `stopped`. Holds and steps feed the travel estimate (positive = west, toward END).
- `POST /api/mount/step {"dir":"west|east","arcsec": 15|60|300}` → **closed loop on the mount's RA**:
  - 15″ and 60″: a timed guide pulse (`TELESCOPE_TIMED_GUIDE_WE`, 0.5× sidereal ≈ 7.5″/s, so 2 s
    and 8 s), when `pulse_ready` (Ekos pushed time/site) *and the mount is tracking*; otherwise
    409 "start Ekos first" / `mount_error` (with tracking off the RA readback drifts +15″/s, so a
    pulse could not be measured — B7);
  - 300″: a motion press at the current slew-rate element, stopped predictively — the driver's RA
    readback lags and the drive coasts ~1 s after MOTION Off (B7 2026-11-08), so the stop fires
    while `measured + rate × 1.1 s` still lands on the target, the settled readback is what is
    reported, and one more press covers a shortfall; a press that has not moved after 2 s is a 409
    `mount_stalled`/`mount_error` instead of a 9 s spin;
  - result `{commanded_arcsec, measured_arcsec, method, …, tracking, mount_error}`; the measured
    value feeds the travel estimate.  When the mount's own error appears mid-move (B7: "Under Pole
    Limit Exceeded" stops tracking and the RA readback drifts +15″/s) the step refuses with 409
    `mount_error` instead of reporting the drift; the east nudge that clears the limit still runs
    and flags `tracking`/`mount_error` in its result.
  The step sizes are defaults (open question O1); pulses measured exactly ±15″/±60″ at 0.5× and
  presses 120–340″/s at slew element 6 (B7 2026-11-08; theoretical 20× guide rate ≈ 300″/s).
- `POST /api/mount/reconnect` (**added 2026-11-11**, F7; no body, registered under the `motion` lock,
  clock-gated): INDI `CONNECTION` `{CONNECT: Off, DISCONNECT: On}`, 1.5 s pause, then
  `{CONNECT: On, DISCONNECT: Off}` (≤ 20 s) so the driver reopens the udev symlink `/dev/onstep`
  (a re-enumerated `ttyUSB` is picked up); then fresh properties, `MOTION_WEST/EAST=Off` confirmed
  **by value**, the monitor given up to 3 s to see the device again, then `adp_ekos.phd2_reconnect`
  when PHD2 runs. 200 → `{device, pulse_ready, tracking, mount_error, phd2: {reconnected, detail}|
  null, detail}` where `detail` is the UI sentence ("mount reconnected", or "mount reconnected, but
  Ekos has not pushed time and site: tap Start Ekos again"). 409 `motion_busy` / `slew_running` /
  `phd2_guiding` / `indi_refused`, 503 `reconnect_failed` / `indi_unreachable`, 409 `clock_not_set`.
- `POST /api/mount/tracking {"on": true|false}` (**added 2026-11-18**, owner request; `motion` lock,
  clock-gated): writes `TELESCOPE_TRACK_STATE.TRACK_ON` `On`/`Off` and confirms it by the driver's
  own value read-back (≤ `TRACKING_READBACK_S`, 4 s). 200 → `{tracking, error, detail}`; an `on`
  the controller refuses because its own error is set ("Under Pole Limit Exceeded") is a 200 with
  `tracking:false` and the error passed through, `detail` naming **Reset mount position**;
  `tracking:true` answers `detail:null`. `on:false` is refused 409 `phd2_guiding` ("stop guiding
  first") / 409 `sequence_running` ("stop the sequence first"); both forms 409 `slew_running` while
  a slew cycle runs. `phd2_guiding` covers PHD2's Guiding, Calibrating and LostLock states here and in
  every other refusal (`adp_app.PHD2_GUIDING_STATES`, 2026-12-24). 503 `indi_unreachable`/`tracking_failed` when the driver is missing, deaf or
  refuses the write. The write runs inside `tracking_change_expected()`: the app's own change never
  raises `tracking_lost`, an unexpected stop afterwards still does. Already-On/Off writes nothing.
- `POST /api/mount/reset_position` (**added 2026-11-18**; `motion` lock, clock-gated): the cure for
  OnStepX's "Under Pole Limit Exceeded" without power-cycling the E4 (HANDOFF 2026-11-09). Reads
  `TIME_LST` (else computes LST from the mount's `GEOGRAPHIC_COORD`, else the app's stored GPS night
  site, plus the clock), reads the current Dec, then `ON_COORD_SET.SYNC=On` + `EQUATORIAL_EOD_COORD`
  (RA = LST, Dec as read) and confirms the RA read-back within ~1 min of LST; then tracking on.
  200 → `{synced, ra_h, dec_deg, tracking, error, detail}` with the fixed detail "position reset to
  the meridian; Where Am I -> Sync Ekos to restore accurate pointing". It is a position *reset*, not
  a pointing *sync*: the record `mount.position_reset` makes `status.mount.position` /
  `status.night.position` unsynced again. Same 409 refusals as tracking Off; 503 `indi_unreachable`
  / `time_unavailable`; 500 `reset_failed` when the read-back never reaches LST. **Amended 2026-12-24:**
  at Dec 90 the E4 settles 12 h from LST after the echo (B29), so the route waits 2–4 s for the settled
  RA, records it as `settled_ra_h` and moves the last Where am I solve to it.
- `POST /api/stop` (always allowed, no lock): `MOTION_WEST=Off`, `MOTION_EAST=Off` directly over INDI,
  cancels nudge/step/slew jobs (their own `finally` also stops), clears the armed state. Returns the
  INDI readback of both elements. **Does not** stop tracking, PHD2 or Ekos. **Amended 2026-11-13:** the
  answer is `{motion, reachable, readback, confirmed, detail, cancelled_jobs}`. `confirmed` is true only
  when the mount driver is connected, a MOTION update followed the Off and both read Off. Otherwise
  `motion.west`/`motion.east` are `null` (the cached values are stale), `detail` says "STOP was sent but
  the mount did not confirm it (<why>). Check that the platform has stopped.", and the phone keeps a red
  "STOP not confirmed" box until a later STOP is confirmed or it is dismissed. Still 200 (the jobs were
  cancelled and the Off sent); 503 `indi_unreachable` only when there is no INDI server at all.
- **Mount status and Reconnect (amended 2026-11-13/14, 2026-11-18).** `status.mount` / `GET /api/mount` is
  `{reachable, ra_h, dec_deg, tracking, motion, detail, error, position}`; `position` (night-start 3.2)
  is the Sync Ekos validity `{synced, synced_at, reason}` — a sync counts only when made this boot,
  after the mount last became reachable, after the START reset and after a Reset mount position.
  `reachable` is true only while the mount
  driver is connected to the E4. When false, RA, Dec, tracking and motion are `null` and `detail` is one of "INDI is
  not running: tap Start Ekos", "INDI has no mount driver loaded: tap Start Ekos", "mount driver is not
  connected: tap Reconnect mount", "INDI is not answering: tap Restart KStars" (the server is deaf) or
  "the mount driver is not answering: tap Restart KStars" (the driver is deaf while the server still
  broadcasts); with `CONNECT` On but no tracking state yet, `detail` is "the mount is connected but not
  reporting its state yet" (`MOUNT_STATE_GRACE_S`, 15 s). The monitor pings INDI every 10 s
  (`INDI_PING_INTERVAL_S`) and requires the mount device's own `CONNECTION` back within
  `INDI_PING_TIMEOUT_S` (5 s; `INDI_FIRST_DATA_S` 30 s for a brand-new connection); **two** misses
  (`INDI_PING_MISSES`) — about 15 s — open one error alert `indi_hung` per incident and make the mount
  unreachable with nulls. `19258eb`: counting any bytes as an answer was wrong — a deaf `indiserver` kept
  broadcasting ~774 bytes per 10 s while answering nothing, and the old code showed a healthy mount for
  four minutes (bench 2026-11-13, H11).
  `POST /api/mount/reconnect` skips the Disconnect when the driver is already disconnected, answers 503
  `reconnect_failed` "the E4 is not on USB (/dev/onstep is missing): check its 12 V power and the USB cable,
  then tap Reconnect mount again" when the device path (`ADP_MOUNT_PORT`, default `/dev/onstep`) does not
  exist, and 503 `indi_hung` (the monitor's own detail) while the server or the driver is deaf; a looping
  PHD2 is paused and resumed around it. Verified on the installed app 2026-11-14 (B20–B22). **2026-11-15:**
  while `status.usb.dead` it answers 503 `usb_dead` ("every USB device is gone (the Pi's USB controller
  stopped): Reconnect mount cannot reach the E4; reboot the Pi") before any other check.

### 5.7 Live view

- `POST /api/liveview/start {"exposure_s":0.5,"gain":260,"offset":10,"roi":{"cx":1928,"cy":1090,"size":512}|null,
  "fps_max":4, "color": false}` (0.2–6) → takes the `camera` lock, starts `liveview.py`.
  **`color` (added 2026-11-11):** optional bool, default `false`; a non-bool is 400 `bad_request`
  "color must be true or false". Night red/grey stays the default and every start resets to it.
  **Stream (added 2026-11-15):** the response, and `status.liveview`, carry `capture`
  (`"stream"`/`"exposure"`), `stream_note`, `depth_bits` and `interval_ms`; `fps_max` up to 6 is the
  stream's target rate and sets the driver's `LIMITS_PREVIEW_FPS` to round(`fps_max`) + 1 (clamped
  1..6; review F4). The app asks 4 fps for the ROI and 2 for the overview.
- `POST /api/liveview/settings {...}` (same fields; ROI by tap position in overview coordinates).
  A body that does not change the merged settings changes nothing (N1: no new generation, so the
  worker is not woken).  A change restarts the stream only when it is **camera-facing** — the
  view/ROI, `exposure_s`, gain, offset, `fps_max` when it changes the driver's `LIMITS_PREVIEW_FPS`,
  and `color` when it flips the capture path (the colour overview uses single exposures, N1); the
  stretch, the zoom and the box view's colour are applied by the render path alone and never touch
  the camera.
  Colour returns a white-balanced RGB superpixel of the same frames (`white_balance` metadata in
  `latest.json` and the SSE `liveview` event); HFR/star finding keep using the grey frame, captures
  are untouched. The colour overview keeps single exposures (the binned mosaic is not known to be
  GRBG, design decision 7).
- `GET /api/liveview/frame?after=<seq>` → long-poll ≤ 5 s → `image/jpeg` with headers `X-Seq`,
  `X-HFR-Px`, `X-FWHM-Arcsec`, `X-Peak-ADU`, `X-Saturated`, `X-Exposure-S` and, added 2026-11-11,
  `X-Color: 1|0` from the session settings, plus, added 2026-11-15, `X-Capture` (`stream`/`exposure`)
  and `X-Depth-Bits` (`8`/`16`). (Long-poll rather than
  MJPEG: iOS standalone mode handles it more predictably.)
- `POST /api/liveview/stop` → restores camera settings, releases the lock. Auto-stop on page hidden
  for 25 s (client) and after 180 s without a client poll (server). A worker that could not restore the camera
  exits non-zero and the app raises a `liveview` error alert (or the monitor's `indi_hung` /
  "tap Restart KStars" advice when the INDI server is gone, R3). The same path is exposed to other
  feature modules as `adp_liveview_api.stop(app, reason)`; **`POST /api/ekos/stop` calls it first**
  (N3), so Stop Ekos ends a running live view cleanly before INDI goes down and raises no false
  `indi_hung` advice.
- Worker method, single exposures: `adp_indi` client → set `CCD_FRAME` (ROI) and, if supported,
  `CCD_BINNING` (verified on `indi_svbony_ccd`, B6) → expose → BLOB (FITS, BITPIX 16, `BZERO 32768`)
  → numpy 2×2 GRBG superpixel → HFR/FWHM on the brightest unsaturated star → stretch → JPEG (pillow).
  A source is a star only when it clears the noise: peak ≥ 8 robust sigmas over the sky, ≥ 4
  connected pixels above the noise (a hot pixel is 1–2), and half-flux radius ≤ 3 display pixels;
  otherwise the frame reports 0 stars and a null HFR (bench 2026-11-09, README §11).
- Worker method, stream (`CCD_VIDEO_STREAM`, decision 1 of the 2026-11-15 design): region = binning
  1×1 + `CCD_STREAM_FRAME` at the ROI (even, inside the driver's own limits); overview = binning 2×2
  **first**, then the full binned frame; both set `STREAMING_EXPOSURE`, encoder RAW,
  `LIMITS_PREVIEW_FPS` and ask for 8-bit depth (`FULL_DEPTH_8BIT`; `ADP_LIVEVIEW_STREAM_16BIT=1`
  asks for `FULL_DEPTH_16BIT`, R3; the bench route is a service drop-in, README §11) — 8-bit frames
  are scaled by **64** into 16-bit-equivalent ADU and clip at 255 × 64 = 16 320 (N2, 2026-11-16
  review: the driver's 8-bit value is its 16-bit level / 64, measured on a dark flat scene only;
  the app calls that an **8-bit clip**, and the 16-bit path stays unscaled). Only
  the newest BLOB is taken (`max_blobs`). A frame that is not exactly
  `WIDTH × HEIGHT` bytes (or not `.stream`) counts towards five malformed frames in a row; no frame
  within 5 s of `STREAM_ON`, five malformed frames, or a 10 s stall switch the stream off and keep
  single exposures for the session. `STREAM_OFF` + `CCD_BINNING` 1×1 are safety invariants: every
  exit path (stop, error, SIGTERM, settings change, fallback) switches the stream off, waits for the
  driver, drains the late frame, and restores `CCD_BINNING` first (**always to 1×1**, never the
  snapshot, R5), then `CCD_FRAME`/`CCD_STREAM_FRAME`, then `STREAMING_EXPOSURE`, `LIMITS`,
  `CCD_STREAM_ENCODER` and `STREAM_FULL_DEPTH`. A settings or view change stops the stream *before*
  binning and frames are applied (decision 9/R2), an exposure overview re-applies binning 1×1 (R1)
  and the depth is never written under a running stream (R6). `ADP_LIVEVIEW_STREAM=0` disables the
  stream mode. Bench: B26.

### 5.8 Ekos, PHD2 and imaging

- KStars/Ekos (D-Bus `org.kde.kstars`, object `/KStars/Ekos`, via `dbus-send` on the desktop session
  bus; **all names unverified on KStars 3.8.4**, B3/B5):
  - `POST /api/ekos/start` → launch `kstars` if not running (detached, `DISPLAY=:0`), wait for the bus
    name, `setProfile("ADP Platform")`, `start()`, `connectDevices()`, then wait for INDI mount +
    camera. Returns `{kstars, ekos, mount, camera}`.
  - `POST /api/ekos/stop` → stops a running live view first (`adp_liveview_api.stop`, so no false
    `indi_hung` advice, N3) → `stop()` on Ekos (KStars stays open); the answer carries
    `liveview` (the stop result, or null).
  - `POST /api/ekos/restart {"confirm": true[, "force": true]}` (**added 2026-11-13**, Restart KStars):
    stops Ekos, the app's own KStars (unit `adp-kstars`, or the plain child) and an indiserver it started,
    then runs the Start Ekos path; answers the Start Ekos object plus `restarted: true` and `stopped: {...}`
    (about 17 s: 17.2 s measured on the installed app 2026-11-14, 17.1 s from a scratch copy 2026-11-13). 409 `usb_dead` first while `status.usb.dead` (2026-11-15: a fresh
    KStars finds no camera or mount; the cure is a reboot; `force` overrides it in case the USB reading is
    wrong, and the phone offers that as **Restart anyway**); 409 `sequence_running` / `phd2_guiding` unless `force`;
    409 `motion_busy` / `camera_busy` / `kstars_foreign` (a KStars started outside the app) /
    `kstars_starting` never overridden; 503 `systemd_unavailable`. `POST /api/ekos/start` is 409
    `kstars_restarting` while it runs. Used after a power or USB fault, because a damaged KStars/INDI
    session cannot be trusted (review §7.2 H5).
  - `GET /api/ekos/sequences` → the `.esq` files **directly** in `~/adp-sequences/` (the 12 installed
    by provision step 20 plus anything the user saves there; the listing is one level, `iterdir`, so
    the `quick/` subfolder never appears) plus any extra folder the user adds. **Amended
    2026-11-18:** each entry carries `jobs: [...]` — **every** `<Job>` of the file, in order (an .esq
    may hold several; Ekos appends them), each with `exposure_s`, `count`, `target`, `type` and
    `directory`. The old single `job` object (the first job only) was dropped and every caller
    migrated to `jobs`.
  - `POST /api/ekos/sequence {"file": "...esq"}` or `{"quick": {"target":"M57","exposure_s":60,
    "count":50,"gain":260,"offset":10}}` → the quick form writes a new `.esq` (from a template saved
    once in Ekos during B5, never overwriting an existing file) → `Ekos/Capture.loadSequenceQueue(path)`
    → `start()`. Capture directory stays the one set in Ekos (SSD `ekos/` or the buffer, README §6).
  - **Amended 2026-12-24:** two 409s come before the `preconditions` list, for every frame type, and
    `accept_warnings` never overrides them: `ssd_unmounted` (a job saves to the SSD and
    `app.storage.ssd_state()` is `absent` or `stale`; detail `{"items": [...], "ssd": ...}`; never
    redirected to the SD card) and `sequence_running` (Ekos itself is asked, so a sequence started in VNC
    counts). The frame count and the "no frame has arrived" check read `<target>/<Type>/` below the
    capture folder, where the installed sequences save.
  - **Amended 2026-11-14 (H8):** a quick sequence is written to `~/adp-sequences/quick/quick-<target>-<stamp>.esq`
    (`QUICK_SEQUENCES_SUBDIR`), and only the newest `QUICK_SEQUENCES_KEEP` (10) are kept, pruned by
    mtime (`prune_quick_sequences`, the file just written protected). A prune failure only logs; it
    never fails the start. No API change.
  - **Amended 2026-11-13:** the answer carries `sequence.estimate_min` = count x (exposure_s + 3.2 s)
    **summed over every job in the file**, plus `sequence.jobs` and `frames_planned` (the sum of the
    job counts). A light sequence whose estimate exceeds a known `travel.left_min` was refused with 409
    `sequence_exceeds_travel` (both numbers in the message) unless the body carried the old
    single-purpose travel override (removed 2026-11-18, below); unknown or stale travel never refuses. **Amended 2026-11-18:** a sequence is exempt only
    when **every** job is Dark/Flat/Bias; a file with any light job is checked, and the check runs
    to the end of the last light job (a dark job after it does not extend the platform time).
  - **Amended 2026-11-18 (night-start 3.3):** for a sequence with any Light job the server collects
    every unmet condition of the start of night as `{"code", "message", "severity"}` items:
    `mount_unreachable`, `not_tracking`, `mount_error`, `position_not_synced`, `travel_not_reset`,
    `exceeds_travel` (the rule above, folded in) as warnings and `not_guiding` /
    `no_alignment_tonight` as info. Any warning refuses the start with 409 **`preconditions`**
    (`error.detail` = `{"items", "estimate_min", "left_min", "unaccepted"}`) unless the body's
    `"accept_warnings"` covers every warn code — `true`, or the list of codes the user reviewed
    (the phone sends the list; amended 2026-11-19, review F6; anything else is 400); info items
    never refuse and come back in the 200 answer as
    top-level `notes`. The old travel-override body flag is **removed** (clean cutover). A
    Dark/Flat/Bias-only sequence skips the
    mount, travel, position and guiding checks entirely. A start whose target resolves sets the
    Where am I target when none was set this boot or the current one predates the last START reset
    (3.5; `status.whereami.target_source` says who set it; otherwise the Image screen shows
    "Framing target is X, the sequence target is Y" with **Use Y**).
  - `POST /api/ekos/sequence/stop` → `Ekos/Capture.stop()`.
  - Progress from Capture D-Bus properties/signals (status, job progress) or, if unavailable, by
    watching the capture directory for new files.
- PHD2 (JSON-RPC on `localhost:4400`; methods used by the bench on 2026-11-08):
  - `POST /api/phd2/start` → launch `phd2` if not running (`DISPLAY=:0`), `set_profile` (`asi120mm`),
    `set_connected true`, `loop`.
  - `POST /api/phd2/guide` → `find_star` then `guide {settle:{pixels:1.5,time:10,timeout:60},
    recalibrate:false}`; the body may carry `"recalibrate": true` (the Guide screen's
    **Recalibrate** behind a confirm, added 2026-11-18); `POST /api/phd2/stop` → `stop_capture`;
    `POST /api/phd2/loop`.
  - Events (`GuideStep`, `StarLost`, `SettleDone`, `Alert`, `AppState`) feed status and alerts;
    RMS over the last 60 steps. **Amended 2026-11-18:** `status.phd2.settle` carries a derived
    `{"state": "settling"|"settled"|"failed"|null, "detail", "rms_px"}` beside the raw SettleDone
    record, and the Guide screen and Tonight checklist render `detail` verbatim.

### 5.9 Travel

- `POST /api/travel/reset` (confirm) → reset time now; position 0°; also clears an open prompt and
  the auto-stop record.
- `POST /api/travel/continue {"confirm": true}` (**added 2026-11-11**, F6) → answers the open prompt;
  200 is the full travel status with `prompt.answered=true` (+`answered_at`), idempotent. 400
  `confirm_required` "confirm that travel continues", 409 `no_prompt` "no travel prompt is open",
  409 `travel_stopped` "the travel auto-stop already ran".
- **Travel prompt and auto-stop (2026-11-11).** At 5 min left, when an activity probe (Ekos
  sequence, PHD2 guiding) is true, the server stores `prompt {opened_at, deadline (CLOCK_BOOTTIME),
  deadline_at (ISO UTC), answered}` in the travel record and publishes it in `/api/status` and as a
  `status` SSE event. If it is still unanswered at the deadline it calls the registered stop hooks
  once (sequence first, then guiding), writes `auto_stopped_at`/`auto_stopped`, and raises an
  `error` alert `travel_end` ("Stopped at end of travel: …; …. Rewind the platform, then tap
  Platform is at START."). Tracking and the motor are not touched. Nothing opens or fires from an
  unknown or stale record; a plain `travel_5` alert is raised when nothing is running.
- Position estimate = sidereal drift since reset + Σ measured slew/nudge moves (the `slew` job reports
  its own `pos_before_deg/pos_after_deg`). `left_min = (17.8° − pos) / sidereal rate`.
  71 min at a fresh reset; warnings at 60 min elapsed and 5 min left. Labelled "estimate" until the
  travel camera exists.
- **Amended 2026-11-18 (night-start 3.2):** with the mount's hour angle readable the estimate is the
  platform's own motion instead of the clock. The reset record gains `ha_at_reset` (`TIME_LST.LST −
  RA`, wrapped) and, while the driver keeps publishing it, `position_deg = HA_now − HA_at_reset`
  (so tracking off uses no travel and the mount counts its own nudges); the status gains
  `basis: "mount"|"time"|null` (`null` before a reset, `"mount"` on the HA path, `"time"` on the
  clock fallback when the mount is unreachable or the driver lacks `TIME_LST`). The 60/5 min
  warnings, prompt and auto-stop run off whichever basis is current. **Amended 2026-11-19 (review
  F1):** an HA change the platform cannot make between two samples (outside [−0.25°, sidereal × dt
  + 0.25°] with no W/E press and no app move) is a readback jump — Sync Ekos, Reset mount position,
  a site or clock change, an E4 power cycle — and re-bases `ha_at_reset` to keep the position (the
  gap counted as tracking); the tick writes it with a `rebases` entry. Sync and reset take a sample
  right before acting.

### 5.10 Shutdown

- `GET /api/shutdown/check` → `sudo -n dragon-shutdown --check` (T3) →
  `{ssd_mounted, holders:[{pid,comm}]}`; nothing is powered off.
- `POST /api/shutdown {"confirm": true}` → refused (409) while jobs, live view or a sequence run;
  otherwise `sudo -n dragon-shutdown`. Exit 2 → `refused` with the holder list; exit 3 → "unmount
  failed, Pi not powered off"; exit 0 → the page shows the ACT-LED / power-off order (the server
  disappears seconds later).

### 5.11 Where am I?

- `POST /api/whereami {"hint": "auto"|{"ra_h":..,"dec_deg":..}|"blind", "frame": "auto"|"new"|"<fits path>"}` → job `whereami` → `202 {"job_id"}`. It takes `camera` only for a new capture and `solver` only for its own solve (§4.4).
- Frame: `"auto"` follows §4.4 "Where am I and the camera". A new frame is `dragon-capture whereami --frames 1 --bursts 1 --json` (1 s; gain and offset from the alignment preset; AstroDMx layout, kept like any capture). A path is accepted only if it is an original FITS frame under the capture roots (AstroDMx tree or the Ekos capture directory); reused frames must be < 60 s old (O4).
- Hint ladder for `"auto"` (reviewed 2026-11-08, §13 N1–N3). Every attempt searches a **10° radius** (T11 `search_radius_deg`), so a wrong hint fails in about the time a 10°-off solve takes (7.8 s hot, measured) instead of a 30° search. The source of each attempt is reported.
  1. **the target**, when one is set (Image form or Align object, resolved by MCP `catalog_search`, else the offline list) and it was set or chosen again after the last solve: the usual case after pushing the Dob to a new target;
  2. **the last solve** (Where am I, alignment, or a reused frame's), if < 30 min old, moved on by the mount's RA change since then (INDI `EQUATORIAL_EOD_COORD` deltas cover tracking, slews, nudges, and moves made from Ekos or the OnStep app). It is wrong after a hand move of the Dob, which nothing measures; rung 1 covers the common hand-move case;
  3. **the target**, if it was skipped in 1;
  4. one 30° attempt around the best of the above;
  5. otherwise ask the user (§3.7); blind (~3 min hot) only after an explicit confirm.

  The original rung "MCP `mount_coords`, only if synced this boot" is dropped: on this rig OnStep follows only the platform, so after a sync it carries the same information as rung 2, and it is just as wrong after a hand move; before a sync it is meaningless (§13 N2).
- Solver: `tp.solve_frame` (toolkit reuse, no new solver code) with T11's two keyword arguments: `search_radius_deg` and, for Ekos frames, `name_check="ekos"`. If every hinted attempt fails, one blind retry only when the user allowed it.
- Result: `{ra_h, dec_deg, rotation_deg, scale_arcsec_px, solve_s, hint_source, attempts:[{source, radius_deg, solved, solve_s}], frame, frame_source, solved_at, nearest:[{name,type,mag,sep_deg}], target_offset:{name, d_ra_deg, d_dec_deg, sep_deg}|null}`; also written by T10 (output layout: O6).
- Nearest objects: MCP `catalog_search` is **name-only** (no cone search), so the app ships a small offline list (Messier, Caldwell, named stars ≤ mag 3; a few KB) for "nearest"; `catalog_search` resolves the target name.
- **Sync Ekos:** `POST /api/mount/sync {"job_id": <whereami job>}` (confirm) → MCP `mount_sync` with the solved RA/Dec (decided §1 #14; epoch JNow/J2000 open, R5).
  - Preconditions: the solve is < 2 min old and the user confirms the Dob was not moved by hand since. Refused (409) while PHD2 guides, an Ekos sequence runs or any motion job runs (R6).
  - **Read-back is the success test.** After the call the app reads `mount_coords` and INDI `EQUATORIAL_EOD_COORD` again. The sync counts only if both moved to within 0.1° of the solve; `{"success":true}` with unchanged coordinates is reported as a failure ("the mount did not take the sync"). Measured 2026-11-08 05:20 UTC: a test `mount_sync` to RA 12 h / Dec +45° from the home position (RA 11.606 h, Dec +90°) returned `{"success":true}` and `mount_coords` did not change (cause open, R5).
  - On success it records `synced_at`; the card says "KStars map right until you move the Dob by hand".
  - Needs `full_token`; Read-only mode stays off with only `mount_sync` enabled among the control tools (O8 decided: a).
- **Amended 2026-11-18 (night-start 3.2/3.5):** `status.whereami.target_source` reports who set the
  current Where am I target — `"user"` (the Target row: `POST /api/whereami/target`) or `"sequence"`
  (adopted from a started sequence whose first job's target resolved, via MCP `catalog_search` then
  the offline list) — or `null` when none is set this boot. A start adopts the sequence target only
  when no target was set this boot or the user's predates the last START reset; otherwise the Image
  screen offers **Use <sequence target>** (`POST /api/whereami/target`, which sets `target_source` to
  `"user"`).

### 5.12 Ekos MCP (KStars' built-in server)

KStars 3.8.4 on the Pi contains the Ekos MCP server. **Enabled and answering since 2026-11-08 05:20 UTC** (HANDOFF bench log, commit cd0cbb1; B13 partly done). Handbook: <https://kstars-docs.kde.org/en/user_manual/ekos-mcp.html>.

**Measured on the Pi (2026-11-08):**
- `initialize` → `serverInfo` `kstars-mcp` 1.0.0, `protocolVersion` `2025-03-26`.
- `tools/list` → 20 tools, each with an MCP `readOnlyHint` annotation; names match the handbook.
  - Read: `ekos_status`, `catalog_search`, `mount_coords`, `mount_get_slew_rates`, `focuser_status`, `image_last_info`, `image_last_thumbnail`.
  - Control: `mount_goto`, `mount_goto_target`, `mount_sync`, `mount_park`, `mount_unpark`, `mount_abort`, `mount_set_meridian_flip`, `mount_set_tracking`, `mount_set_track_mode`, `mount_set_slew_rate`, `focuser_move_absolute`, `focuser_move_relative`, `focuser_abort_move`.
- `ekos_status` → `{profile: "ADP Platform", indi: "Connected", ekos: "Success", devices: ["LX200 OnStep", "SVBONY CCD SV705C"]}`.
- `mount_coords` → `{ra, dec, alt, az, ha, pierSide, parkStatus, status}`; `ra` in hours, `dec` in degrees, `status` e.g. `"Tracking"`.
- `image_last_info` reports the last frame from **any INDI client** (dragon-capture's too, not only Ekos's), caches it at `/tmp/mcp_cache_<camera>.fits` (KStars's file, not the capture tree) and gives `hfr` / `starCount` (−1 / 0 on an indoor frame).
- `mount_sync` returned `{"success":true}` but `mount_coords` did not change (§5.11): a success reply proves nothing; read back.

**Protocol (handbook):** `http://127.0.0.1:8765/mcp`, JSON-RPC 2.0 over POST (`initialize`, `tools/list`, `tools/call`), `Authorization: Bearer <token>`. Binds 127.0.0.1 only. An SSE stream exists at `/mcp/stream` (content undocumented; not used). **60 requests per connection** (unverified, R5): the client opens a new HTTP connection per call, so the limit does not bite. Starts with Ekos when enabled; while Ekos is not running the app uses INDI and process checks.

**Setup (B13), in Ekos → Options → MCP, in this order:**
1. Token: the existing full token is kept (user decision 2026-11-08, accepting that it was pasted into a chat once). Regenerate it only if it is exposed again or the risk is reconsidered.
2. In **Available tools**, untick **every control tool except `mount_sync`**: `mount_goto`, `mount_goto_target`, `mount_park`, `mount_unpark`, `mount_abort`, `mount_set_meridian_flip`, `mount_set_tracking`, `mount_set_track_mode`, `mount_set_slew_rate` and the three focuser tools.
3. Leave **Read-only mode unticked** (it would refuse `mount_sync` for every client; O8 decided 2026-11-08: option a).
4. Copy both tokens into `~/.config/astrodragonpi/ekos-mcp.json`: `{"read_only_token": "…", "full_token": "…"}`, mode 0600, owner `astronaut`, never in the repo or the browser. A 401 is shown as "Ekos MCP token changed — copy it again".
5. Check: `tools/list` with the full token shows the seven read tools plus `mount_sync` only.

**What the app uses** (a client-side allowlist in the server: any other tool name is a programming error, because a full token can call every enabled tool):
- `ekos_status` → Ekos/INDI state and device names for F1/F3 (every 15 s while a page is open, and on demand);
- `image_last_info` → the last frame from any INDI client: HFR and stars on Image, Monitor and Focus
  without touching the camera, and "is there a fresh frame?" for Where am I (the file solved is
  always the original, §4.4). `image_last_thumbnail` errors on this KStars ("Failed to render FITS
  to image"), so the app never calls it and its `/api/ekos/thumbnail` passthrough was removed
  2026-11-18; the Image screen's frame preview comes from `/api/preview/*` (F12);
- `catalog_search` → target names (argument names unverified, R5); the offline list is the fallback;
- `mount_coords` → Alt/Az, HA, pier side and park status for the Mount screen; RA/Dec and tracking come from INDI (§5.3);
- `mount_sync` → Sync Ekos (full token; read-back).

`mount_abort` is **not** the app's STOP: STOP stays direct INDI (§5.6, §7.1) so it works without Ekos. The read-only token is used for everything except `mount_sync`.

### 5.13 Sequence-frame preview (added 2026-11-11, item 12)

Two read-only routes served by `pi/adp_preview.py` and rendered by `pi/adp_preview_worker.py`
(numpy==2.5.3 + pillow==12.3.0 under the pinned uv command, `os.nice(10)`, 15 s timeout). No camera
lock, no INDI, no writes into the capture tree.

- `GET /api/preview/frames?limit=10` (1..50, clamped) → 200
  `{"frames":[{"name","path","object","exposure","gain","date_obs","frame_type","size","mtime"}],"roots":[...]}`
  — newest first by mtime, from both the Ekos tree and the AstroDMx/`dragon-capture` tree under the
  same capture roots as Where am I (`capture_root` + `ekos_capture_dirs`), `r_*`/`._*` skipped. 400
  `bad_request` "limit must be an integer".
- `GET /api/preview/frame?path=<abs>&color=0|1` → 200 `image/jpeg` with headers `X-Frame-Name`,
  `X-Frame-Object`, `X-Frame-Exposure`, `X-Frame-Gain`, `X-Frame-Date-Obs`, `X-Frame-Type`,
  `X-Frame-Size`, `X-Preview-Color`, `X-Preview-Ms`, `X-Preview-Cache`. Whole frame binned 8×
  (3856×2180 → 482×272), colour or night-red, JPEG capped at 200 000 B with a quality fallback
  84→70→55→40. Errors: 400 `bad_request` "path is required", 400 `bad_path` "path is not inside the
  capture roots", 404 `not_found`, 503 `render_failed`, 504 `timeout`. The path is resolved and
  confined to the capture roots; a thread-safe LRU(20) keyed by `path:mtime:size` makes a repeat view
  report `X-Preview-Cache: 1`.

### 5.14 GPS and the night site (added 2026-11-17, phase 2)

Served by `pi/adp_gps.py` (stdlib only). **Not yet exercised on the Pi**: V17 proves the GPS itself;
the app routes are unit- and mock-tested only.

- One gpsd client: a stdlib socket to `ADP_GPSD_HOST`:`ADP_GPSD_PORT` (default 127.0.0.1:2947; gpsd
  runs with `GPSD_OPTIONS="-n"`), `?WATCH={"enable":true,"json":true}`, then TPV + SKY read for a
  bounded time (`GPS_READ_S`, 2 s). Every read runs in a `BackgroundProbe`, one at a time, so a dead
  or silent gpsd never stalls `GET /api/status` (the H12 pattern).
- `status.gps` / `GET /api/gps` → 200 `{"state": "absent"|"no_fix"|"2d"|"3d", "lat", "lon",
  "height_m", "satellites_used", "satellites_seen", "age_s", "detail"}`. `absent` = gpsd is not
  answering (or connected and silent); `3d` uses the same test as `dragon-gps` (TPV `mode==3` with
  numeric `lat`/`lon`; height from `altMSL` else `alt`, null when neither). `GET /api/gps` starts a
  read when none is running and waits at most `GPS_FRESH_WAIT_S` (3 s); `status.gps` returns the
  cached reading (a status build refreshes it when it is older than 5 s). Detail texts: "GPS 3D fix
  (7 satellites used)", "GPS 2D fix (5 satellites used): needs open sky for a 3D fix", "No GPS fix
  yet (3 satellites seen): needs open sky", "gpsd is not answering on 127.0.0.1:2947".
- `POST /api/site {"source": "gps"|"default"}` (`gate=False`: choosing a site is a preference, not
  an operation — the Site row works before the clock sync) → 200 `{"site": {...}}`. `gps` stores the
  current 3D fix as a manual night site in `state.json`
  (`night_site`: source/lat/lon/height_m/set_at/boot_id, `auto:false`); 409 `no_gps_fix` (message =
  the `gps.detail`) without a 3D fix. `default` stores an explicit `source:"default"` record for
  this boot (which is what blocks automatic adoption) and answers the balcony site. `status.site` →
  `{"source": "default"|"gps", "auto", "lat", "lon", "height_m", "set_at"}`; `default` carries the
  balcony `SITE_DEFAULTS` (45.394, −75.715, 100 m) and `set_at` null. A record whose `boot_id` is
  not the current boot is **stale**: not reported and not used (exactly like `preflight_last`).
- **Automatic adoption (owner request, 2026-11-17).**  When nothing was chosen this boot, the first
  **good** fix a background read sees is adopted once: `source:"gps"`, `auto:true`, one `info` alert
  "site set from GPS: 46.12° N, 74.90° W, 250 m" (the Align row's formatting), on the
  `BackgroundProbe` thread (no request needed). Good = `state=="3d"` with `satellites_used >= 4`,
  finite `lat`/`lon`, not exactly (0, 0), `|lat| <= 90` (`|lon| <= 180`), and a height, when
  present, in −500..9000 m. Later readings never move the site (a stable site for the night; a lost
  fix keeps it). "Use current location" overwrites it (`auto:false`); "Use default" blocks automatic
  adoption for the rest of the boot. A fresh boot adopts again.
- **Mount/KStars site push (added 2026-11-17).**  The INDI `GPSD` driver is **not** in the Ekos
  profile: libindi's GPS interface disables NTP on every connect before loading its saved config
  (measured on the Pi 2026-11-17), so the mount's site comes from the app.  Whenever the night site
  is GPS and the mount is reachable, `adp_gps.push_mount_site` writes `GEOGRAPHIC_COORD` (LAT/LONG/
  ELEV, LONG 0–360 east) and waits for the readback — on adoption, on "Use current location", and
  after Start Ekos / Restart KStars / Reconnect mount (`adp_ekos`/`adp_mount` hooks, after Ekos'
  own KStars site push).  `status.site.pushed_at`/`mount_match` report it; (0,0) and non-good fixes
  are never pushed.  KStars' own location is not pushed: the app's `dbus-send` path cannot
  introspect `setGPSLocation`.
- Job integration (`adp_align`): slew/watch/align (timelapse) jobs started without explicit
  `site_lat`/`site_lon` get the night site as `--site-lat/--site-lon`, plus `--site-height` for the
  tools that take one (watch passes no height, as today). A fix with no height is skipped entirely
  for the height-taking kinds (the tools refuse a partial `--site-*` set) and the toolkit default
  applies. Explicit request params always win. Where am I takes no site (its tools have no
  `--site-*` flags).

## 6. Security (hotspot only, decided §1)

- **The only lock is the hotspot's WPA2 password.** It must not be AstroArch's published default
  `<AstroArch default>`: set it in provision step 12 (prompt) or `nmcli con modify <ap> wifi-sec.psk …`.
  Preflight gets a `hotspot` line: WARN "default hotspot password" until
  `/var/lib/astrodragonpi/hotspot_psk_set` exists (T9). The app shows that WARN on the Tonight screen.
- Bind only `10.42.0.1` and `127.0.0.1`; never the Ethernet or home Wi-Fi addresses.
- `Origin` check on every POST; no CORS headers; JSON-only bodies. No secrets in the app or repo.
- Privileges: unchanged. The server runs as `astronaut`; root is only reached through the existing
  NOPASSWD entries (`dragon-settime`, `dragon-shutdown`, any arguments). No new sudoers lines, no
  polkit rules. `dragon-snapshot`, provisioning and updates stay out of the app.
- Confirmations: clock sync (none; harmless), travel reset, slew-loop start, nudge arming, Ekos
  sequence start, shutdown. STOP never asks.
- The Ekos MCP tokens (§5.12) are secrets: `~/.config/astrodragonpi/ekos-mcp.json` (`read_only_token`, `full_token`), 0600, read by the server only, never sent to the browser. MCP itself listens on 127.0.0.1 only.
- Copying a token out of the keychain (the handbook stores it under the service `kstars`) lowers its protection to the `astronaut` account: anything that can log in as `astronaut`, including an assistant using the existing SSH key (§1 #16, §12), can read the file. Sync Ekos uses `full_token` (O8: a). The existing full token was pasted into a chat once; the user chose to keep it (2026-11-08).

## 7. Safety

### 7.1 Motion

- Every app motion path (hold, step, slew job, STOP) ends with `MOTION_WEST=Off` + `MOTION_EAST=Off` in
  `finally`; the server also sends them on process exit (`atexit`) and when it starts (recovering from a
  crash mid-press).
- Hold presses need a 1 s client heartbeat and are capped at 9 s by the server (OnStep cuts at 10 s).
- Nudge arming expires after 120 s; a slew job's travel checks (`dragon-slew`'s own working range)
  stay authoritative.
- STOP is reachable from every screen while motion is possible and is never behind a lock.
- STOP is shown for the whole slew cycle (waiting for frames, slewing, settling, solving) and during any
  hold or step, and hidden when nothing can move (e.g. AlignResult when idle).
- STOP stays above any confirm or sheet and tappable; tapping it stops motion and closes the open
  dialog as cancelled.
- Mount controls are not redrawn during a press (values update in place); the press ends on release
  anywhere: pointerup/pointercancel, finger sliding off, page hidden, or window blur.

### 7.2 Data

- The app writes only its own state directory and app-generated `.esq` files (new names only). It
  never deletes, renames or overwrites capture or validation data; all outputs come from the tools,
  which keep their never-overwrite rules (exit 2) and read-only raw captures.
- Shutdown goes only through `dragon-shutdown` (clean SSD unmount); the app never powers off otherwise.

### 7.3 Clock gate

- Until the clock check passes, only status, clock sync, preflight and shutdown are available, so no
  output can carry a 2026-09-11 timestamp.

### 7.4 Heat

- Visible always; alerts at ≥ 78 °C and on new throttle bits; nothing refused (decision §1 #8).

### 7.5 Ekos MCP and sync

- The server calls only the allowlisted MCP tools (§5.12). STOP never depends on MCP or Ekos.
- Sync Ekos needs a confirm, is refused while guiding, imaging or moving, and counts only after a read-back (§5.11). The KStars map is labelled valid only until the next hand move of the Dob.
- A sync can put OnStep outside its own limits, after which it refuses pulse guides (R6); B13 checks this before Sync Ekos is used in the field.

## 8. Changes to existing tools (each small, separately testable, CLI behaviour unchanged)

| ID | Tool | Change | Test |
|---|---|---|---|
| T1 | `dragon-preflight` | `--json`: one JSON object `{checks:[{status,check,detail}], exit_code}` instead of the text lines; `--only a,b` runs a subset. Text output and exit codes unchanged. **2026-11-15:** a `usb` check after `power` (H12): FAIL only when nothing but root hubs is left under `/sys/bus/usb/devices` and this boot's kernel log (`journalctl -k`, else `dmesg`) shows `HC died`; WARN for the same state without that confirmation, for `error -71` enumeration errors this boot and for an earlier `HC died`; test overrides `ADP_USB_SYSFS`, `ADP_USB_KERNEL_LOG` | run both modes from a scratch copy with `ADP_SSD_ROOT`/`ADP_BUFFER` overrides; compare line by line |
| T2 | `dragon-settime`, `dragon-offload`, `dragon-gps` | `--json` (settime: `{before,after,offset_s}`; offload: plan/results/manifest; gps: `{lat,lon,height}`) | scratch copies; settime in the Arch ARM container with a stubbed `date` |
| T3 | `dragon-shutdown` | `--check` (list SSD holders as JSON, exit 0 none / 2 holders, never powers off); `--json`; document **exit 3** in AGENTS.md/README | container with a fake mount; then bench |
| T4 | `align_slew.py` + `dragon-slew` | `--app` = `--yes` (skip y/N; the app confirms) + `--control <file>` (ndjson `{"cmd":"cycle"|"quit"}` replaces Enter/q) + `--events <file>` (ndjson state events). The wrapper passes them through; stdin is not read in app mode | unit-style run with a fake INDI (`indi_simulator_telescope`) and the north-align fixture as frames |
| T5 | toolkit `polar_watch.py` + `dragon-watch` | `--marks-file <file>`: lines `slew`/`move` (optional ISO time) are tailed like the stdin keys; stdin keeps working. **Toolkit change**: update `TOOLKIT_CONTRACT.md`, `toolkit_selftest.py` if it checks flags, add a test beside `test_tracking_polarwatch.py` | toolkit suite + a fixture replay |
| T6 | `travel_cam.py` (`dragon-travel watch`) | `--no-notify` + `--json` events (later, with the travel camera) | — |
| T7 | `burst_capture.py` | move its INDI client into `adp_indi.py`; `burst_capture.py` imports it; behaviour identical | the 2026-11-08 bench capture repeated; `py_compile` |
| T8 | `provision.sh` | step 20 `app` (unit, files, offline import check); new files listed | Arch ARM container with stubbed `systemctl`; then provisioning on the Pi by the user |
| T9 | `provision.sh` step 12 + `dragon-preflight` | marker `hotspot_psk_set`; preflight `hotspot` line (WARN default password, never FAIL) | container + Pi |
| T10 | new `dragon-whereami` + `pi/where_am_i.py` | `dragon-whereami [<fits>] [--hint-ra H --hint-dec D [--radius-deg R] \| --blind] [--json]`: capture one frame via `dragon-capture` when no file is given, solve with `tp.solve_frame` (toolkit reuse, no new solver code), print RA/Dec/rotation/solve time, write `whereami.json` to `validation/<date>_whereami_<label>/` (never overwritten; exit codes 0/1/2/130 as the other tools). Added to `provision.sh` lists, `TOOLKIT_CONTRACT.md` | north-align fixture with good/10°/25° hints and blind (expected RA 5.2917 h, Dec +45.943°); a wrong hint must fail cleanly (exit 1) |
| T11 | toolkit `tracking_platesolve.solve_frame` | two keyword arguments, defaults unchanged: `search_radius_deg` (default `ASTAP_RADIUS_HINT_DEG`, 30°) and `name_check` (`"astrodmx"` default; `"ekos"` accepts Ekos frame names, still rejecting `r_*` and `._*`, still solving a copy with raw-file and directory verification). **Toolkit contract change** (decided §1 #15): `TOOLKIT_CONTRACT.md`, `pi/toolkit_selftest.py` attributes if needed, tests beside `test_tracking_platesolve.py` | toolkit suite and the fixture replay unchanged; an Ekos-named copy of the fixture frame solves with `name_check="ekos"` and is refused without it; a 10° radius around a 25°-off hint fails fast |

## 9. Verification plan

### 9.1 Headless (Mac / Arch ARM container / Pi scratch copies)

- Static checks from AGENTS.md for every bash/python file; `node --check`-free JS (no build) linted
  with a quick `deno lint` or skipped; HTML validated.
- Server unit tests (stdlib `unittest`): preflight text → JSON parser (T1 parity), exit-code mapping,
  job state machine with fake commands via `ADP_*` overrides, locks/gate, Origin check, hold heartbeat
  timeout and 9 s cap (fake INDI), travel estimate maths across a simulated clock jump.
- INDI simulators in the container: `indi_simulator_telescope` (mount status, hold, step closed loop,
  STOP readback), `indi_simulator_ccd` (live view ROI/binning/restore, BLOB parsing, HFR on synthetic
  stars from `tracking_synthetic.py`).
- PHD2 under Xvfb in the container with its simulator camera/mount: start, connect, loop, guide, stop,
  events.
- T4/T5 against the `selftest/north-align` fixture (the frames exist; the slew is simulated).
- Toolkit suite (538 tests OK at `19258eb`) for T5.
- **Recorded 2026-11-18 (night-start build):** `tests/pi` **769 OK, 5 skipped** at `5cb948a`
  (stdlib `unittest` + fakes, no hardware) and the UI e2e **354/354** at `f3aebd6` (Playwright
  against `tests/webapp_ui/mock_server.py`: the Tonight checklist, the precondition sheet, the
  tracking/reset rows and the settle line).

### 9.2 Bench (Pi, user present)

| ID | Check | Pass |
|---|---|---|
| B1 | iPhone on the hotspot → `http://10.42.0.1` → Add to Home Screen → standalone launch | app opens full-screen, red theme, status strip live |
| B2 | Unit env: `DISPLAY`, `XAUTHORITY`, session bus path for `astronaut` | `kstars`/`phd2` launched by the service appear in VNC |
| B3 | Ekos start via D-Bus (method names on KStars 3.8.4) | profile `ADP Platform` started, mount + camera connected, time/site pushed (pulse guides accepted) |
| B4 | PHD2 start + guide via JSON-RPC from the service | `AppState` Guiding; events arrive |
| B5 | Ekos sequence via D-Bus: save a template `.esq` in Ekos, load + start + progress + stop from the app | frames land in the configured directory; progress shown; stop works |
| B6 | Live view: `CCD_FRAME` ROI and `CCD_BINNING` on `indi_svbony_ccd`; intervals at 0.1/0.25/0.5 s exposures with fps_max 4; settings restored; camera ends `Idle`/`Ok` | **amended 2026-11-08:** ≥ 0.5 fps at a 512² ROI and 0.5 s — the INDI single-exposure path limits the rate (measured on the SV705C: 1.57 s/frame = 0.64 fps at 0.5 s, ≈ 1.1 s fixed driver/readout overhead, ≈ 0.6 fps through the app); Ekos capture afterwards is full-frame |
| B7 | Nudge: hold and 15″/1′/5′ steps vs INDI RA | measured within ±20 % of commanded; STOP < 1 s; heartbeat loss stops a hold < 2 s |
| B8 | Slew loop end to end (bench frames) | cycles, inputs and the result card match `cycles.ndjson` |
| B9 | Clock sync from the app after `date -u -s 2020-01-01` | preflight `clock` PASS; offset ≤ 2 s |
| B10 | Shutdown check + refusal (Konsole cd'd into the SSD) + clean shutdown | holders listed; exit 2 shown; then ACT-LED page and a clean exFAT on the Mac |
| B11 | Thermal: KStars + PHD2 looping + live view 10 min, phone screen on | temperature and throttle recorded; app CPU < 10 % (heatsink expected) |
| B12 | Reconnect: lock/unlock the phone and walk out of Wi-Fi range for 30 s | SSE resumes; no stuck motion. **2026-11-11:** the mount-side reconnect is `POST /api/mount/reconnect`, whose bench acceptance is B16 |
| B13 | Ekos MCP — **partially done 2026-11-08** (server enabled; `initialize`, `tools/list`, `ekos_status`, `mount_coords`, `image_last_info` answered, using the full token). Remaining: §5.12 setup steps 1–5 (keep the existing full token (user), untick every control tool except `mount_sync`, Read-only mode off, copy both tokens); the read-only token refused for `mount_sync`; `catalog_search` argument names; > 60 calls on one connection; O8 settled, then `mount_sync` from a solved field away from the pole, read back through `mount_coords` and INDI, epoch JNow/J2000; after that sync, PHD2 pulse guides and INDI W/E still work (R6) | the read-only token works and is refused for `mount_sync`; `tools/list` shows only the read tools plus `mount_sync`; a sync counts only when the read-back is within 0.1° of the solve; the KStars map shows the solved position |
| B14 | Where am I on bench frames, Pi cool (heatsink) and hot | hinted solve ≤ 3 s after the capture (end-to-end time incl. capture also recorded, O7); a wrong first hint falls through the 10° ladder; reuse of a `dragon-capture` frame and of an Ekos frame (T11) during a running sequence; live view pauses and resumes; blind confirm shown; locks respected |
| B15 | Travel prompt and auto-stop (F6, added 2026-11-11): age `state.json`'s `travel.reset_boottime_s` by 67 min, restart the app, leave the prompt unanswered | prompt at 5 min left with **Keep going** / **Stop now**; no answer → sequence and guiding stopped once at zero, `auto_stopped_at`/`auto_stopped` recorded, `travel_end` error alert, "Stopped at end of travel" card until **OK**, tracking and motor untouched; **Keep going** → `prompt.answered:true` and no stop; both idempotent |
| B16 | Reconnect mount (F7, added 2026-11-11): pull the E4's USB (or cut 12 V), plug it back, tap **Reconnect mount** once | 200 with `pulse_ready`, `tracking` and a UI `detail`; `/dev/onstep` follows the new `ttyUSB`; a 1′ step moves ~±60″; nothing stuck On; PHD2 reconnected when running; 409 while moving or guiding |
| B17 | Colour live view (item 11, added 2026-11-11) | Night red default, **Colour** gives a white-balanced RGB frame with `X-Color: 1` and `liveview.color:true`; HFR/star finding unchanged; reset to Night red on every start; captures untouched |
| B18 | Last frames preview (item 12, added 2026-11-11) | newest-first list mixing Ekos and AstroDMx frames; tap → JPEG with `X-Frame-*`/`X-Preview-*`; `X-Preview-Cache: 1` on the repeat; `bad_path` outside the roots; self-refresh ≤ every 10 s during a sequence; no camera lock |
| B19 | One-tap Start Ekos and a hands-off hotspot after a reboot (F17/F2, added 2026-11-11) | after a cold boot the hotspot and app come up untouched and the first Start Ekos tap returns 200 (no `profile_missing`); an app Where am I is within 20 % of a direct run and `nr_throttled` does not rise |
| B20 | Restart KStars after the camera or E4 lost USB (added 2026-11-13) | `POST /api/ekos/restart {"confirm":true}` → 200, new KStars and indiserver PIDs, mount and camera connected, next sequence writes frames; refusals as §5.8. **Passed on the installed app 2026-11-14:** 200 in 17.2 s after the E4's USB pull, mount tracking with `Error=None` (17.1 s from a scratch copy 2026-11-13); the phone button and the refusal paths still owed |
| B21 | STOP not confirmed with INDI stopped (added 2026-11-13) | `confirmed:false`, null motion, "STOP was sent but the mount did not confirm it", red phone box; `indi_hung` alert within about 25 s. Driver-disconnected case run on the Pi; the `indi_hung` alert and its "tap Restart KStars" wording verified on the installed app 2026-11-14 (23 s after the E4's USB pull); a really hung server not reproduced |
| B22 | Mount "not connected" with the E4 unpowered; Reconnect message (added 2026-11-13) | `reachable:false`, null values, `detail` reason; Reconnect 503 "the E4 is not on USB…" at once; 200 after the E4 returns. **Passed on the installed app 2026-11-14:** the E4's USB pull gave `reachable:false` with nulls, 503 `reconnect_failed` in 4 ms, and 503 `indi_hung` after the replug while INDI was deaf; the phone screens still owed |
| B23 | Sequence longer than the travel left (added 2026-11-13) | 409 `preconditions` with the `exceeds_travel` item, phone **Start anyway** / **Cancel**; **Start anyway** re-posts with `accept_warnings` (the old travel override was removed 2026-11-18). Server side run on the Pi; the phone dialog still owed |
| B24 | Tracking still On after more than 6 hours (H10 acceptance, added 2026-11-13) | after the E4 is reflashed with `AXIS1_LIMIT_MAX 360`, `tracking` On in every 10-minute sample past 6 h. **Passed 2026-11-13/14:** 719 of 719 samples (`Tracking`, `error: null`, no alert) from 19:07:14 to 01:35:58 UTC, 6 h 29 min; the old firmware stopped at about 5.9 h. The `tracking_lost` alert was proved separately on the installed app 2026-11-14 |
| B25 | Every USB device gone, and status while the SSD hangs (H12, added 2026-11-15) | preflight `usb` FAIL only for root hubs alone plus `HC died` this boot, WARN without kernel confirmation; on a scratch copy with a fake `ADP_USB_SYSFS`, `status.usb.dead` after two empty ticks, one `usb_dead` error alert, `mount.detail` "… reboot the Pi", Restart KStars 409 `usb_dead` (force overrides), Reconnect 503 `usb_dead`; the phone's red **USB stopped: reboot the Pi** box with **Shut down the Pi** and no Restart KStars/Reconnect; `/api/status` under 1 s with the SSD absent. **Not yet run** (unit + UI tests only) |
| B26 | Live view on the video stream (added 2026-11-15; design `docs/design/liveview-stream-2026-11-15.md`): region 512 px 0.1 s ≥ 3 fps and 0.5 s ≈ 2 fps, overview 0.1 s ≥ 2.5 fps with the 482 × 272 JPEG and correct taps, `capture: "stream"`; Stop and SIGTERM leave `CCD_VIDEO_STREAM` Off, `CCD_BINNING` 1×1, both frames full and `LIMITS`/`STREAM_FULL_DEPTH` restored; a sequence afterwards is full-frame; 20 cycles without `error -71`/`HC died`; `ADP_LIVEVIEW_STREAM=0` gives today's behaviour; KStars ≤ ~15 % (region 4 fps) and ≤ ~45 % (overview 3 fps); the HFR responds to the focuser at 8 bits. **Not yet run** — the full step list is `BENCH_SESSION.md` B26. On the bench 2026-11-15: 16-bit is little-endian, 2 B/px, values ×16; the binned mosaic was not determined (dark scene); a bench probe saw the driver wedge (`SVB_ERROR_INVALID_ID`, USB re-enumeration) after stream starts, recovered by Restart KStars |
| B27 | GPS and the night site (added 2026-11-17, phase 2; §5.14) | with the dongle at a window/outdoors, V17 gives a 3D fix; `GET /api/gps` / `status.gps` report it and `/api/status` stays fast with gpsd stopped (or a silent socket); within ~5 s the app **adopts the site automatically** (row "GPS (auto) …", one `info` alert "site set from GPS: …", no tap) and a slew/watch job's console shows the matching `--site-*` flags; later readings and a lost fix never move it; **Use current location** replaces it (manual, `auto:false`), **Use default** blocks the automatic choice for the rest of the boot; after a reboot `status.site` is `default` again (stale) and the new boot adopts again. **Not yet run** (unit + UI tests only) |
| B28 | A real start of night following the Tonight checklist (night-start 3.1/3.6, added 2026-11-18) | the ordered steps 1–11 done one at a time on the balcony: each row's badge/detail matches `status.night`, the **Ready to image** / **Next: …** line tracks the first todo, the preflight row turns todo again 6 h after a run, and a full night walks forward. **Not yet run** |
| B29 | Reset mount position on the real E4 (70bb46d, added 2026-11-18) | driving into `Under Pole Limit Exceeded` then tapping **Reset mount position** gives `{synced:true, tracking:true, error:null}` with RA read back within ~1 min of LST; the limit stays cleared and a small west step moves it; tracking Off/On is refused 409 `phd2_guiding`/`sequence_running` while guiding/imaging and raises no `tracking_lost` (an unexpected stop still does); afterwards the Tonight position row reads "not synced … position was reset" and Sync Ekos turns it done. **Not yet run** |
| B30 | HA-based travel vs a stopwatch (7023141, added 2026-11-18) | `travel.basis` is `"mount"` with `left_min` ~71 at START; 10 min of tracking costs ~10 min; **tracking off for 5 min costs no travel** (RA drifts, HA stands still) and the count resumes; a west nudge drops the row by the pressed amount (no double count); with `TIME_LST` gone (E4 power cycle / Restart KStars) the basis falls back to `"time"` and the 5-min prompt/auto-stop still fire. **Not yet run** |

### 9.3 Sky (first field night)

- S1: focus with live view on a bright star (Bahtinov); HFR trend agrees with the eye.
- S2: full slew alignment loop from the phone only, to < 0.5° (V13 equivalent).
- S3: an Ekos sequence started from the app, VNC closed for 10 min (V14 equivalent), frames advance,
  PHD2 guiding throughout.
- S4: end of night through the app; SSD clean on the Mac.
- S5: Where am I with each hint source (last solve, target, synced mount), then **Sync Ekos**; the KStars map and the eyepiece agree.

## 10. Open questions and risks

- **O1** Step sizes for the stepped nudge (default 15″ / 1′ / 5′).
- **O2** Quick-sequence defaults (exposure, gain 260 / offset 10 as in AstroDMx?) and where saved
  `.esq` files live.
- **O3** Live-view defaults (0.5 s, gain 260, 512² ROI) — tune at B6.
- **R1** KStars D-Bus is still needed to launch KStars, start/connect the profile and run capture
  sequences (the MCP handbook and the Pi's `tools/list` have no capture, sequence, scheduler or profile
  tools). Its method names and Capture progress signals on 3.8.4 are unverified (B3/B5). Status and the
  last frame now come from MCP (measured, B13). Fallbacks: INDI for connection state, directory watching
  for progress, VNC for start.
- **R2** `indi_svbony_ccd` may lack hardware binning/fast ROI; fallback: software binning on a
  full frame (slow, ~2 s/frame) for the overview, ROI only if `CCD_FRAME` works.
- **R3** iOS may drop the Wi-Fi association or throttle a backgrounded page; alerts only work while the
  app is open (decision §1 #9).
- **R4** Heat without a heatsink: live view + KStars + PHD2 reached 80–83 °C on 2026-11-08.
- **O4** Where am I hint-ladder thresholds (30 min last-solve age, 60 s frame reuse).
- **R5** Ekos MCP, still unverified on this Pi: the 60-requests-per-connection limit, refusal behaviour with the read-only token, `catalog_search` argument names, and why `mount_sync` reported success without changing the coordinates (test RA 12 h / Dec +45° from the home position RA 11.606 h / Dec +90°): OnStep refusing a sync at or from home/park, a JNow/J2000 frame difference, or Ekos not passing it on. Measured facts are in §5.12.
- **R6** A sync can leave OnStep believing it is outside its limits (elevation limit 80°, horizon). OnStepX then refuses pulse guides (error 20, the mechanism measured 2026-11-07), so PHD2 calibration and guiding fail. Ekos may also react to a coordinate jump during a sequence (hence the refusal while imaging).
- **O5** Per-attempt search radius for the hint ladder (10°; T11).
- **O6** T10 output: one `validation/<date>_whereami_<label>/` per tap (as amended) can mean dozens of folders a night. Alternative: one folder per night with an append-only `whereami.ndjson` and `solves/<HHMMSS>/` (§13 N12). Not changed; your call.
- **O7** B14's "≤ 3 s" excludes the capture (uv start, 1 s exposure, 16.8 MB transfer: roughly 3–5 s more). Is ≤ 10 s from tap to answer, hot, the right target for the button?
- **O8** *Decided 2026-11-08: (a).* Read-only mode off; every control tool except `mount_sync` unticked; existing full token kept (user) and stored 0600; sync verified by read-back. (b) INDI sync and (c) no sync were declined.

## 11. Implementation order (after the go-ahead; reviewed 2026-11-08)

1. T7 (`adp_indi.py`), T1, T3, T9 — tool changes with their tests.
2. Server skeleton: status, SSE, clock, preflight, shutdown, STOP, static shell, theme; B1/B2/B9/B10.
3. Mount + nudge + travel; B7.
4. Live view; B6.
5. Ekos/PHD2 start (D-Bus, JSON-RPC) + imaging; the Ekos MCP client for status and the last frame (finish B13 first); B3/B4/B5/B13.
6. T11 (toolkit) + T10 + Where am I (F13) + Sync Ekos; B14. Moved before the alignment flows because Where am I supplies their hints (§13 N14).
7. T4/T5 + the alignment flows, pre-filled with Where am I hints; B8.
8. Provision step 20; full bench pass B1–B30 (B15–B19 added 2026-11-11, B20–B24 on 2026-11-13, B25 on 2026-11-15, B26/B27 on 2026-11-15/17, B28–B30 on 2026-11-18); README §8 rewritten for the app (Shortcuts stay as fallback).

## 12. Assistant access to Ekos (not part of the phone app)

The same MCP server lets the coding/ops assistant on the Mac read the rig during a session:
`ssh -i ~/.ssh/id_ed25519_astrodragonpi -N -L 8765:127.0.0.1:8765 astronaut@astrodragonpi.local`, then an MCP client (e.g. `npx -y mcp-remote http://127.0.0.1:8765/mcp --header "Authorization: Bearer <read-only token>"`) registered in the assistant's MCP config. **Read-only token only**; the full token is never given to an assistant. The tunnel is opened by the user per session and closed afterwards (the handbook warns that a tunnel exposes the server). Uses: check Ekos/INDI state, mount position and the last frame's HFR/star count without VNC screenshots.

Decided 2026-11-08 (§1 #16): the **existing** SSH key is used. That key also opens a shell as `astronaut`, which can read `~/.config/astrodragonpi/ekos-mcp.json` (and the full token, if one is stored), so "read-only token only" is a working rule, not an enforced limit. The enforcing option stays on file: a second key in `authorized_keys` restricted with `restrict,port-forwarding,permitopen="127.0.0.1:8765"`.

## 13. Review notes on the 2026-11-08 amendments

Review of commits 5079744 / 3f884cf (Where am I, Ekos MCP, assistant access) plus the MCP measurements of 05:20 UTC. "Applied" = changed above with this note as the reason; "open" = left as amended, question in §10.

- **N1 Hint order (applied, §5.11).** The amendment tried the last solve first. On this rig the Dob is re-pointed **by hand** on the platform (14° shifts between runs in the 2026-10-18 audit), which nothing measures, so after a hand move the last solve is the wrong hint and costs 8–34 s (or fails beyond 30°). The target goes first when it was set after the last solve.
- **N2 `mount_coords` rung (applied, §5.11).** OnStep follows only the platform, not the Dob on it, so after a sync it adds nothing beyond the propagated last solve and is equally wrong after a hand move; before a sync it is meaningless. Replaced by propagating the last solve with INDI RA deltas, which also covers moves made outside the app.
- **N3 Per-attempt radius (applied, needs T11).** `tp.solve_frame` always searches 30° (`ASTAP_RADIUS_HINT_DEG`). A 10° radius per rung makes a wrong hint fail fast; a final 30° attempt keeps the old reach (O5).
- **N4 Ekos frames (applied, T11, §1 #15).** `tp.solve_frame` calls `validate_original_frame_name` and accepts only AstroDMx names (`…__NNNNNN__HH-MM-SS__data.fits`), so the amendment's "a FITS file under the capture roots" would fail for Ekos frames and for KStars's MCP cache.
- **N5 Solver lock (applied, §4.4).** With the old definition, `dragon-watch` held `solver` for its whole session and Where am I would always be refused during it.
- **N6 Mount chip (applied, §3.7).** The status strip has no mount chip in §3 or the UI canvas; the button lives on Align, Mount and Focus.
- **N7 MCP rate (applied, §5.3).** With 60 requests per connection (handbook), polling `mount_coords` at the 5 s status rate was a poor fit; mount state comes from INDI (push, also without Ekos), MCP at 15 s or on change, one connection per call.
- **N8 Tokens (documented, §6, §12).** Copying from the keychain to a file lowers protection to the `astronaut` account; with the existing SSH key (§1 #16) an assistant can read the full token. User accepted; keep `full_token` empty unless needed.
- **N9 Sync risks (applied, §5.11, §7.5, R6).** The handbook calls a sync hard to undo; the measured success-without-change shows the reply is not proof; a sync can trip OnStep's limits and break pulse guiding; and it is valid only until the next hand move. Hence the preconditions, read-back and B13 checks.
- **N10 Tool disable list (applied as a recommendation, §5.12).** The amended list left `mount_set_tracking`, `mount_set_track_mode` and `mount_set_slew_rate` enabled; the app never uses them.
- **N11 Read-only mode vs Sync Ekos (decided, O8 = a).** Read-only mode would refuse `mount_sync`; the user chose to leave it off and untick every other control tool.
- **N12 T10 output layout (open, O6).** One validation folder per tap.
- **N13 B14 timing (open, O7).** "≤ 3 s" leaves out the capture; the button's real wait is longer.
- **N14 Order (applied, §11).** Where am I feeds the alignment hints, so it moves ahead of T4/T5.
