---
title: "Start-of-night sequence"
status: current
summary: "Checklist, travel, sync validity and sequence preconditions contract."
read_when: "Changing status.night, travel, Sync Ekos or sequence refusals."
---

# Start of night: the ordered sequence, its gaps, and the fixes (2026-11-18)

Status: **built 2026-11-18** (commits 7023141 core `status.night`/HA travel, 70bb46d mount
tracking/reset, 04a734f sequence preconditions/recalibrate/framing, 5cb948a focus/alignment records,
c1404d5 + f3aebd6 phone/help/e2e); bench B28-B30 owed (owner, `BENCH_SESSION.md` Appendix B). Owner
request 2026-11-18: "walk through the sequence of events to ensure everything is synced, including
positioning, tracking etc, before imaging starts; include these instructions in the webapp; note any
gaps in the webapp and APIs, and fix them; document all of this".

Evidence for every "today" statement: the read-only code map of 2026-11-18 (NightStartScout; file:line
references below) and the bench log in `HANDOFF.md`. Code and README win over this file once built.

## As built (2026-11-18)

The contract above is what shipped, with these deviations:

- **`travel` step goes `attention` at low travel.** Beyond the state table, the travel step reads
  `attention` (not `done`) once 5 min or less are left (or none), so the checklist itself says
  "rewind the platform soon".
- **`status.liveview` also carries `best_hfr_tonight_at`** beside `best_hfr_tonight_px` (the time of
  tonight's best HFR, null until a frame counts tonight) — the Focus row needs the time.
- **Preflight counts only the app's own runs.** The preflight step is `done` only for a run made by
  the app this boot (a shell `dragon-preflight` is not recorded); `/api/preflight/last` gained
  `fresh` (this boot and under 6 h) and `age_s` to match.
- **`POST /api/phd2/guide` requires a strict boolean.** `{"recalibrate": …}` must be exactly `true`
  or `false` (the default is `false`); a non-boolean is 400 `bad_request`.

**Review fixes (2026-11-19, `docs/design/repo-review-2026-11-18.md`):** the HA-basis travel re-bases on
readback jumps, so the Sync of step 8 (after the START reset of step 7) no longer moves the count
(F1); Reset mount position waits for the driver's late definitions, falls back to the night site and
puts `ON_COORD_SET` back to TRACK (F2); **Start anyway** sends the warn codes the sheet listed
(`accept_warnings: [codes]`, F6); a Sync/Reset moves Where am I's last-solve reference with the
readback (F7); the app's own confirmed tracking On arms `tracking_lost` at once (F8).

`status.mount.position.reason` names the invalidation in plain words (a reconnect, a START reset, a
Reset mount position, or a reboot), and `travel.basis` is `null` until the platform is set at START.

## Part 1. The sequence

The rig: an equatorial platform (71 min of travel, east end = START) under a Dob, driven by the
FYSETC E4 (OnStepX). The E4 has no position sensor: at power-on it believes the scope sits at its
stored attitude (HA about -90 deg, Dec +90), and every later count is relative to that. The SV705C is
the main camera, the ASI120MM the guide camera, PHD2 guides through the INDI mount driver that Ekos
starts. The Pi's clock comes from the DS3231 at boot and from GPS/NTP once one locks.

The order below is the order of dependencies, not of habit. Each step names what it needs and what
proves it is done.

| # | Step | Needs | Done when (what the app checks) |
|---|---|---|---|
| 0 | **Hardware**: platform level and on its north marks, Dob on it, caps off. Rewind the platform to START (east end). Power on **Pi -> hub -> E4** (a fresh E4 power-on also restarts its 24 h tracking count). | - | the app loads on the phone (hotspot `AstroDragonPi`, `http://10.42.0.1`) |
| 1 | **Clock** | DS3231 (automatic) | `status.clock.ok`. Nothing to tap unless it is red; "Set from phone" stays as a fallback. |
| 2 | **Preflight** | clock | run tonight, no FAIL (WARN is information) |
| 3 | **Start Ekos** (KStars, mount + camera connected, time and site pushed; OnStepX starts tracking on connect). Start PHD2 here too if you guide. | clock | Ekos connected, mount reachable, **tracking on, no mount error**. A limit error ("Under Pole Limit Exceeded") -> **Reset mount position** (Mount screen), not a power cycle. |
| 4 | **Site**: GPS fix adopted automatically (or Balcony default). The app pushes a GPS site to the mount after every Start Ekos/Restart/Reconnect. | Ekos | `status.site` source; for a GPS site `mount_match` |
| 5 | **Rough focus** on a bright star (Focus, Star 1:1). Plate solving needs round stars. | Ekos, camera | live view showed an HFR this night |
| 6 | **Polar alignment** (Align: Slew, Watch or Timelapse) until the advice says aligned or the error is small. The base moves, so anything synced before this is stale. | tracking, focus, site | an alignment result tonight (pole error) |
| 7 | **Rewind the platform to START and tap "Platform is at START"** (alignment cycles use travel). From here the 71 min count is the imaging window. | - | travel reset this boot, `left_min` known |
| 8 | **Frame the target**: set the target by name (Where am I -> Target), Where am I, move the Dob until "x deg away" is small, then **Sync Ekos** so the mount and KStars know where the scope points. | focus, tracking, target | position synced **since the mount last (re)connected** |
| 9 | **Final focus** on a star near the target (temperature and the alignment moves shift focus). | camera | best HFR tonight close to the earlier best |
| 10 | **Guiding**: Start PHD2, Loop, Find star, Guide (calibrates the first time; **Recalibrate** after the Dob was moved a lot or the guide camera rotated). Wait for **settled**. | Ekos (mount via INDI), PHD2 | PHD2 Guiding and the last settle succeeded |
| 11 | **Image**: pick a sequence (or Quick). The app checks steps 3, 7, 8 and 10 again and lists anything missing before it starts. | everything above | sequence running, first frame on disk |

During the night: the travel prompt at 5 min left; at the end, rewind and repeat from step 7 (step 8's
sync and step 10's guiding are redone after a rewind: the Dob moved). After any mount/camera power or
USB blip: Restart KStars, then steps 3, 8, 10. End of night: More -> End.

## Part 2. Gaps found (today's code)

1. **No position-sync state.** Sync Ekos writes `whereami.sync.synced_at` (`adp_whereami.py:1123-1129`)
   but nothing shows it (`app.js` reads only `whereami.target`) and nothing invalidates it when the
   mount reconnects, Restart KStars runs or the E4 power-cycles (`IndiMonitor._connected_since`,
   `adp_app.py:1705,2190`, is unused for it). The app cannot say "position not synced".
2. **Clock step still presented as mandatory**; the docs claimed the Pi had no RTC battery yet
   (`help.md:48`, `docs/webapp-guide.md:48`, `README.md:1581` — all three now say the DS3231 sets it
   automatically). (The scout's suspicion that the
   DS3231 check only passes near boot is wrong: `/sys/class/rtc/rtc0/since_epoch` is live, measured
   2026-11-18.)
3. **No tracking control, no tracking precondition** (no `TRACK_ON` write anywhere in `pi/`;
   sequence start does not check tracking). Being fixed by the TrackingSwitch work (tracking On/Off,
   Reset mount position).
4. **Travel is wall-clock time, not platform motion** (`adp_app.py:1421-1422`): tracking off still
   burns travel, and travel used before the reset is forgotten.
5. **A sequence starts silently with travel not reset this boot** (`_check_travel_fit` returns when
   `left_min is None`, `adp_ekos.py:2736-2737`).
6. **Polar alignment results are invisible downstream** (only in job results; `adp_align.py`).
7. **The focus result dies with the live-view session** (`adp_liveview_api.py:325-341`).
8. **Guiding: no settled indicator** (`status.phd2.settle` exists, `guideHtml` ignores it) and **no
   way to recalibrate** (`guide` always sends `recalibrate: False`, `adp_ekos.py:2907`).
9. **Tonight is four independent cards** (`app.js:857-874`) covering steps 1-3 and 7 only; nothing
   shows steps 4-6 and 8-10 or their order. Preflight counts as fresh for the whole boot.
10. **The framing target is decoupled from the imaging target**: "distance from your target" can be
    an old object, and a stale target is also the first solve hint (`adp_whereami.py:837-853`).
11. **Sequence start checks only the camera lock and the travel fit** (`adp_ekos.py:2654-2710`):
    nothing about mount reachable/tracking/position/guiding; "frames will trail" appears only after
    the start.

## Part 3. Fixes (contract)

Rule: the app **guides and warns; it does not block** a sequence for a missing step, except where it
already refuses for safety (camera lock, clock gate). Every warning before a Light sequence can be
overridden with one confirm; calibration-only sequences (every job Dark/Flat/Bias) skip the mount,
travel, position and guiding checks.

### 3.1 `status.night` (new, server, `adp_app.py` core + feature modules)

One object the phone renders as the Tonight checklist. Every step: `{"state": "done"|"todo"|"attention"|"skip", "detail": "<one plain sentence>", "at": "<ISO or null>"}`.

```
status.night = {
  "clock":     {...},   # done = status.clock.ok
  "preflight": {...},   # done = run this boot AND within 6 h AND no FAIL; attention = FAIL; todo = not run
  "ekos":      {...},   # done = ekos connected + mount reachable + tracking + no mount error;
                        # attention = mount error / tracking off / unreachable (detail = the mount detail)
  "site":      {...},   # done = GPS site adopted (and mount_match true when pushed) or default chosen;
                        # todo with "Balcony default (no GPS fix)" is fine -> state "done" with that detail
  "focus":     {...},   # done = a best HFR recorded this boot (detail "best 2.4 px at 21:40")
  "alignment": {...},   # done = an alignment result this boot (detail "pole error 0.12 deg at 21:52")
  "travel":    {...},   # done = travel reset this boot (detail "43 min left"); todo otherwise
  "position":  {...},   # done = synced since the mount last (re)connected; todo "not synced since the
                        # mount connected at 21:30"; attention when a sync exists but is older than the
                        # last travel reset (the Dob was rewound since)
  "guiding":   {...},   # done = PHD2 Guiding and last settle ok; attention = settle failed / star lost;
                        # skip = PHD2 not started (guiding is optional)
  "ready":     {"state": ..., "missing": ["position", ...]}  # done when every non-skip step is done
}
```
Built from data the server already has plus the new records below; cheap (no disk I/O on the
request path, as for every status provider).

### 3.2 New records (state.json, keyed by boot_id; stale after a reboot)

- `night.focus` = `{best_hfr_px, at, seq}`: updated by `adp_liveview_api` whenever a session's best
  improves on tonight's; also returned in `status.liveview.best_hfr_tonight_px` while idle.
- `night.alignment` = `{pole_error_deg, advice, at, job_id}`: written by `adp_align` when a cycle
  result arrives.
- Position sync: `adp_whereami` keeps `whereami.sync` and adds `mount_connected_since` comparison:
  the sync counts only when `synced_at >= IndiMonitor` mount-connected time and `>= travel reset`;
  expose `status.mount.position = {"synced": bool, "synced_at", "reason"}`.
- Travel from the mount: `Travel` records the mount's **hour angle** (LST - RA) at reset and, while
  the mount is reachable, estimates `position_deg = HA_now - HA_at_reset` (tracking off -> no travel
  used; nudges counted by the mount itself); falls back to the time estimate when the mount is
  unreachable, and says which (`travel.basis: "mount"|"time"`). The 60/5 min warnings, prompt and
  auto-stop keep working on whichever basis is current. *As built (2026-11-18, `9585722`):* this E4's
  driver publishes no `TIME_LST`, so the LST is the driver's when present, else computed from the
  night site's longitude and the clock (`lst_source: "driver"|"computed"`).

### 3.3 Sequence-start preconditions (`POST /api/ekos/sequence`)

For a sequence with any Light job, the server collects every unmet condition:
`mount_unreachable`, `not_tracking`, `mount_error`, `position_not_synced`, `travel_not_reset`,
`exceeds_travel` (the existing check, folded in), `not_guiding` (info: guiding optional),
`no_alignment_tonight` (info). If any non-info item is present and the body lacks
`"accept_warnings": true`, it answers **409 `preconditions`** with
`{"items": [{"code", "message", "severity": "warn"|"info"}], "estimate_min", "left_min"}`.
The old single-purpose travel-override body flag is removed (clean cutover: `accept_warnings`
replaces it; every caller migrated).
Info-only items never refuse; they come back in the 200 answer as `notes`.

### 3.4 Guiding

- `POST /api/phd2/guide {"recalibrate": true|false}` (default false); the Guide screen offers
  **Recalibrate** behind a confirm ("after moving the Dob a lot or turning the guide camera").
- Guide screen and the checklist show the settle state: "settling…", "settled (0.6 px)", or "settle
  failed: <PHD2 reason>" from `status.phd2.settle`.

### 3.5 Framing target

- Starting a sequence whose target resolves (offline catalog or MCP) sets the Where am I target when
  none was set this boot, or when the user's target is older than the last travel reset; otherwise
  the Image screen shows "Framing target is M57, the sequence target is M42" with **Use M42**.

### 3.6 Phone

- **Tonight** becomes the ordered checklist of Part 1 (steps 1-11 as compact rows: state badge,
  one-line detail, the one button that does the next thing: Run preflight, Start Ekos, Reset mount
  position, Start live view, Open Align, Platform is at START, Where am I, Start PHD2/Guide, Open
  Image). The existing cards (clock, preflight detail, Ekos & PHD2, Platform at START, auto-stop,
  restart/tracking faults) keep their content inside or under their rows; nothing that works today
  is lost. A "Ready to image" line at the top when `night.ready` is done, else "Next: <first todo>".
- **Image**: before Start, the precondition list (3.3) as a sheet with **Start anyway / Cancel**;
  the existing travel refusal card folds into it.
- **Guide**: settle line and Recalibrate.
- **Help**: section 3 becomes "Start of night, step by step" = Part 1's table in plain words (why
  each step, what done looks like, what to do when it is not); the clock text updated (automatic);
  section 12 entries for the new warnings.

## Part 4. Verification

- Unit tests for every status.night state transition, the sync invalidation (reconnect / Restart
  KStars / travel reset after the sync), the HA-based travel (tracking off -> no travel; nudge ->
  counted; fallback when TIME_LST is absent), the 409 `preconditions` list (each code; calibration
  sequences exempt; `accept_warnings`), recalibrate passthrough, focus/alignment records across a
  reboot (stale).
- E2E: the Tonight checklist in the mock through a full night (each step done in order, "Next:" line,
  buttons), the Image precondition sheet, the Guide settle line.
- Bench (owner, new rows B28-B30 in BENCH_SESSION Appendix B): a real start of night on the balcony
  following the checklist; Reset mount position on the real E4 (TrackingSwitch); the HA-based travel
  against a stopwatch with tracking toggled off for 5 min.
