---
title: "Web app review 2"
status: historical
summary: "Second review: three majors, all fixed."
read_when: "Only for history."
---

# ADP web app — second review (2026-11-08)

Scope: `a5a9317..HEAD` — the safety fixes (`f6b45b8`..`d0b5dc7`) and the design pass (`acdefea`, `7dadf99`,
`4047298`, `7f25fb4`). Two read-only reviewers:
- **R1 Motion** reviewed motion/STOP/hold on the server and client together, plus the container smoke.
- **R2 Front end** compared the app with the real server and checked the design items.

Each finding gives its status after the fix pass.

## Findings (sorted by severity)

| # | Sev | Where | Failing sequence → outcome | Status |
|---|---|---|---|---|
| R1-1 | major | `pi/adp_mount.py` `_stop_hold` | `off` for a new `press_id` arrives before its delayed `on` → off 200 records nothing → late on 200 `active:true`, `MOTION_WEST=On` after release (reproduced by R1 with a Node client against `FakeMountServer`) | **Fixed**: off for an unknown id registers a `_Released` marker; the late on gets 409 `press_ended`; regression test `test_off_before_on_for_the_same_press_never_presses` |
| R2-A | major | `pi/app/app.js` `startCapture` | Timelapse: pick folder → Start capture posts the folder **path** as `object` → `dragon-capture` "bad object name", exit 2 → refused on the Pi | **Fixed**: posts `folder.object`; mock now refuses `/` in object; e2e check added |
| R2-B | minor | `app.js` `startTimelapse` | Empty hint → Solve posts no hint/blind → real server 400 "give hint_ra/hint_dec or blind=true" | **Fixed**: confirm "Blind solve", sends `blind:true`; mock enforces the 400; e2e check added |
| R2-C | minor | `app.js` `mountHtml` | Mount RA/Dec/tracking frozen at the one-shot `/api/mount` snapshot | **Fixed**: live `status.mount`, frozen only mid-press |
| R2-D | minor | `tests/webapp_ui/mock_server.py` status | mock invented `liveview.interval_ms`, lacked `best_hfr_px` | **Fixed** in the mock status (start/settings responses still carry `interval_ms`; the app ignores it there) |
| R2-E | minor | mock presets | slew/watch `bursts` 2 vs server 0 | **Fixed** (0) |
| R2-F | minor | `app.js` `jobOutcome`; mock | app preferred `job.error`/`refusal_line`, which the server never sends | **Fixed**: reads `result.error`/`result.refused`; mock drops the fake fields |
| R2-G | minor | `help.md` = `docs/webapp-guide.md` §8 | promised RMS in the status strip | **Fixed**: "RMS and star SNR are on the Guide screen" |
| R2-H | nit | `app.js` `na()` | `shown(x, "—")` rendered "— —" | **Fixed**: bare "—" for "—"/"?" reasons |

R1 also confirmed (targeted regressions, 61 tests; real-HTTP `adp-test` smoke against `indi_simulator_telescope`, container removed):
- paced heartbeats and off;
- STOP during a step's link open;
- heartbeat-loss timeout;
- SIGTERM mid-hold.

All of these left both MOTION axes Off.

The B2/B3/B4 protocol checks otherwise held.

## Mismatch table (R2) after fixes

The rows 1–7 that changed behaviour or could hide bugs are fixed above. These harmless gaps remain:
- `jobs/{id}/input` and `mount/sync` responses (the app ignores the body);
- `shutdown/check.exit_code` (the app doesn't read it);
- the log offset is in bytes on the server and in characters in the mock;
- the mock never publishes the SSE `liveview {state:"frame"}`, so the app's SSE-frame branch is untested.

## Tests

- `tests/pi`: 335 OK before the fixes; **336 OK** (27 skips) after them.
- e2e: 94/94 twice before the fixes (R2); **95/95** after them, including the new Timelapse capture/blind check.
- Screenshot comparison (`shots.py`): 16/16.

## Verdict

**Ready to install.** The blocking items from both reviewers (R1-1, R2-A, R2-B) are fixed with regression tests. Hardware behaviour remains unverified until bench B1–B14.
