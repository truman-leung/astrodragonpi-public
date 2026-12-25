# Web UI end-to-end tests

`test_ui_e2e.py` drives `pi/app/` against the local development API in
`mock_server.py` with Playwright, using the **iPhone 13** device profile
(390×844, WebKit).

## Run

```sh
uv run --with playwright python3 tests/webapp_ui/test_ui_e2e.py
```

The script starts `mock_server.py` on `127.0.0.1:8099`, launches WebKit from
the local Playwright cache (`~/Library/Caches/ms-playwright/webkit-2388`),
runs the checks and prints a PASS/FAIL line per assertion plus a final count.
Screenshots for failures are written to `/tmp/adp-ui-e2e/`.

Exit code is `0` only when every check passes. `ADP_UI_PORT` overrides the
default port 8099, so two runs can be kept apart on a shared workstation
(e.g. `ADP_UI_PORT=8098 uv run --with playwright python3 tests/webapp_ui/test_ui_e2e.py`).

## What it checks

* **Where am I? button** — present on Align·Slew / Watch / Timelapse, Focus and
  Mount; absent on AlignResult; disabled during a fake slew motion with the
  "Available after the slew: the field is moving" reason; enabled after the
  fake releases it; "uses burst N" caption on Watch with no capture request
  issued; RA/Dec hint fill plus "filled from Where am I · …" caption on
  Timelapse that typing hides; pause/resume on Focus including a forced solve
  failure; the button never intersects STOP (8 px ring) on any screen that
  shows both.
* **Night checklist (Tonight)** — the `night` scenario walks a whole night through the checklist:
  the rows in Part 1 order with their state badges, the clock automatic (no "Set from phone" while
  OK), `Next: <step>` moving as each step lands (Run preflight → Start Ekos → Start live view →
  Open Align → Platform is at START → Where am I + Sync Ekos → Start PHD2/Guide → Open Image) and
  `Ready to image` when every row is done; the 390×844 layout of the new rows.
* **Usability pass 2026-11-19** (`docs/design/usability-review-2026-11-19.md`) — on the `night`
  walk: one row says **Next** (later ones **To do**), the next row is outlined with the only filled
  button, tapping the Next line scrolls to its row, a clean preflight folds its WARN list, no
  Restart KStars before Ekos runs, Start live view on the Focus row starts the stream, and a Sync
  Ekos started from Tonight returns there. `run_night_open_checks`: New sequence lists the steps not
  done; the precondition sheet titles items in words (code in `data-code`) and **Fix on Tonight**
  opens Tonight. `run_focus_exposure_checks`: exposure −/+ walks the ladder and presets set it in
  one tap, a run of taps sends one `/api/liveview/settings`, gain −/+ repeats while held, the
  below-255 note and the 260/10 reset. The touch-target check skips controls inside a closed
  `<details>`.
* **Sequence preconditions** — a Light run that needs about 59 min with 44 min left answers 409
  `preconditions`; the sheet lists the item (`exceeds_travel`) with the travel numbers and offers
  **Start anyway** (re-posts the same body with `accept_warnings: true`) and **Cancel** (starts
  nothing); info-only items (`no_alignment_tonight`) come back under **Notes** on the Image screen;
  a Dark sequence skips every check and starts straight away. The framing-target mismatch line
  ("Framing target is M42, the sequence target is M57" + **Use M57**) posts the name and clears.
* **Mount tracking / Reset mount position** — On/Off with the read-back, the Off confirm, the
  disabled-with-reason states while PHD2 guides or a sequence runs (plus the server's 409s), On
  with a mount error passing the error through, and Reset mount position behind the trade-off
  confirm clearing the Under Pole Limit Exceeded fault without counting as a position sync.
* **Guide settle** — the settle line shows the server's sentence ("settled (0.6 px)", "settling…",
  "settle failed: star lost") and **Recalibrate** posts `{recalibrate: true}` behind its confirm.
* **Help offline** — the rewritten guide renders with every API call blocked: section 3 is the
  ordered start-of-night steps with the clock automatic, and sections 7/8/12 carry Reset mount
  position, Recalibrate/settled and every new warning code.
* **Flows** — every tab and the More hub; clock pill and clock gate; preflight;
  step nudge; refused slew-loop job shown on Jobs with the tool's own wording;
  live view start/stop; Where am I → Sync Ekos; End of night refused while the
  SSD is in use; SSE reconnect after the mock server restarts; Help offline
  rendering.
* **Alerts and the Pi clock** — the alert list is checked against the real `alerts.ndjson` that
  exposed the ordering bug (ids and CLOCK_BOOTTIME values from the Pi, stamps built relative to the
  fake's clock): this boot's alerts first, newest first within it by `mono_s`, then an earlier boot's
  by their stamps. #36 (27.5 s into this boot, September-stamped) must not sit below #35 (an
  82-minute-old boot, November-stamped). Every row is stamped with the local date and time
  (`Nov 12 22:14:05`) in the fake Pi's fixed zone and marked "earlier" when its stamp is not
  tonight's; a live SSE alert merges to the top; an alert whose `mono_s` is past the current uptime
  sorts below this boot's. The strip's clock pill must show the server's own time and date (with the
  year), keep ticking on its own between status updates (the fake freezes its clock 10 s before a
  minute rolls over), stay on one row with the other three chips inside 390 px, and turn
  red/dashed — with the screen's controls locked — while the clock is not set.
* **Hold (mount nudge)** — the mock speaks the real `/api/mount/hold` protocol
  (press_id tokens, arm required, 1.6 s heartbeat timeout, 9 s cap,
  `press_ended` for an id that ended, `slew_running` while a slew cycle runs)
  and the suite checks it over plain HTTP: a quick tap against a slow first
  `on` leaves no heartbeat after release and keeps the arm; the 9 s cap clears
  the client timers and still sends `off`; a status event mid-press does not
  rebuild the Mount screen and the release still sends `off`; STOP clears the
  hold token and timers; a STOP-aborted press/step (`409 stopped`) clears
  without an error box and an arm during a slew cycle shows `slew_running`
  verbatim.
* **CSP** — the app is loaded with the server's `Content-Security-Policy`
  injected: the policy must be enforced (a deliberately blocked image is
  refused) and the app must render with no violation.
* **Layout** — 390×844 viewport with no horizontal scroll; touch targets at
  least 44 px.

## Notes

* The fake Pi's clock is controllable from the suite: `POST /api/_test/clock`
  with `{"ok": false}` unsyncs it (the pill is flagged and the screen's controls
  lock), and with `{"at": "<ISO>"}` freezes it, so the local tick between status
  updates is observable — the pill must cross a minute with no new status event.
* The mock's SSE events have the real server's shapes; `tests/pi/test_sse_contract.py` compares them.
  `POST /api/_test/job` changes a job and sends its flat event, `GET /api/_test/calls` and
  `POST /api/_test/calls_reset` count requests, and `GET /api/_test/where_bodies` returns the bodies
  POSTed to `/api/whereami`. `window.adpHideGraceMs` shortens the 25 s background grace of live view.
* `POST /api/_test/alert` raises a live alert mid-session, for the
  history-plus-live ordering check. `POST /api/_test/rig` also sets the night
  state (`night_focus`, `night_alignment`, `settle`, `mount_tracking`,
  `position_sync`, `mount_error`); the `night` scenario starts a fresh night
  (nothing done) and the test-only GETs `/api/_test/sequence_bodies`,
  `/api/_test/mount_bodies` and `/api/_test/guide_bodies` expose the request
  bodies the checks pin down.
* No hardware is touched. Results are fake-server/simulator results only.
* `ADP_MOCK_HOLD_OPEN_MS` (default 150) is the fake INDI link-open delay of the
  first hold press; an `off` landing during it cancels the press before `On`.
  The suite starts the mock with 800 ms so the quick-tap race is deterministic.
* The tests never modify `pi/app/*`; a failure is reported as a bug.
