---
title: "Usability review 2026-11-19"
status: current
summary: "Findings U1-U22 as built, and open items O1, O4, O5."
read_when: "Changing the phone UI."
---

# Usability review of the web app (2026-11-19)

Status: **review written and the clear wins built (2026-11-19)**; front end only (`pi/app/`), no
server field or API change. Owner request (via the coordinating session): "a usability pass now,
not more backend work", with the Tonight checklist first and, added mid-review, "check the rest of
the app too".

How it was reviewed: the app was walked against `tests/webapp_ui/mock_server.py` at iPhone width
(375×812, dark) the way it is used in the field — power-on to "Ready to image" on the `night`
scenario, then every other screen (Align Slew/Watch/Timelapse/result, Focus, Image running/Quick/
Saved, the precondition sheet, More, Mount, Guide, Where am I, Jobs, End). Screens were captured
full-length with Playwright WebKit and in the desktop app's browser pane. The bench facts from
`HANDOFF.md` (first overview frame ~5 s after a region→overview switch; the E4's RA readback is the
synced RA − 12 h after Reset mount position; the travel count arms at Platform is at START) were
checked against what the screens say. Nothing here was exercised on the Pi or the iPhone.

The owner then asked (same day) for a better touch control for the live-view exposure and to
implement the remaining fixes: U21, U22 and the O-row decisions below.

Ranking: **impact on a dark, one-handed start of night** first (wrong next action, missed
feedback), then legibility, then polish. "Built" = changed in this pass; "Open" = left for later
with the reason.

## Findings

| # | Severity | Screen | Problem | Fix | State |
|---|---|---|---|---|---|
| U1 | High | Tonight | **Every open row said "Next"**: Preflight, Ekos, Focus, Alignment, Travel, Position and Image all carried the same "Next" badge, so the badge said nothing about which step is next. | Only the first open step (the server's `night.ready.missing[0]`) says **Next**; later open steps say **To do**; the Image row says **Waiting** / **Ready**. | Built |
| U2 | High | Tonight | **The loudest control was the wrong one.** "Platform is at START" was the only filled button on the screen, from the first second of the night — step 7, drawing the eye (and a stray thumb) before steps 2–6. | The next row gets a full-ink border and the only filled button; every other row's button is outlined (attention rows also get a filled button). | Built |
| U3 | High | Tonight | The 72 px badge column squeezed every title beside its button at 375 px: "Ekos & / PHD2", "Focus / rough and / final", "Polar / alignment" wrapped to two or three lines and the rows were tall. | The state badge moved onto the detail line under the title; titles stay on one line. Rows are ~25 % shorter. | Built |
| U4 | High | Tonight | "Next: <step>" was a static label at the top; the row it names could be a screen and a half down, so every step meant a hunt. | The line is a 52 px button that also shows the step's own sentence ("not run yet", "Ekos is not connected: tap Start Ekos"); a tap scrolls to the row and flashes it. | Built |
| U5 | High | Tonight | A finished preflight **expanded** in place (counts, every WARN, the PASS group), pushing the next step (Ekos) off screen right after the user did the right thing. | A run with no FAIL folds its list under "2 WARN to read · show"; a FAIL keeps it open. The age ("run just now") moved to the detail line. | Built |
| U6 | Med | Tonight | **Restart KStars** was a full-width button in the Ekos row before Ekos had even started ("not started" twice beside it). A disruptive repair looked like a normal step. | Shown only once Ekos runs, small and outlined, after "Stuck or after a USB blip:". The mount-down/hung paths keep their own primary Restart button unchanged. The duplicate "Ekos · not started" line is gone. | Built |
| U7 | Med | Tonight → Focus | The Focus row's **"Start live view" only opened the Focus screen**; the user then had to find Start live view at the bottom of Focus (a second tap and a scroll). | The button starts live view and opens Focus (`focus-live`); it reads "Open Focus" while live view already runs. | Built |
| U8 | Med | Tonight | The Position row's disabled Where am I put its reason in a `title` attribute — invisible on a phone. | The reason is shown as a line under the row. | Built |
| U9 | Med | Tonight | Site said **"Balcony default (no GPS fix)"** while the GPS line just above said "GPS 3D fix (7 satellites used)" and the row offered Use current location. The GPS line also read "GPS GPS 3D fix". | With a 3D fix and the default in use the row says "Balcony default in use. GPS has a fix: tap Use current location to use it."; the GPS line drops the repeated word. | Built |
| U10 | Med | all | **Feedback after a tap was nearly invisible**: a busy button ("Running preflight…", "Starting Ekos…") took the disabled colours (#7a1c20 on #2a0709, contrast ≈ 1.8:1). Disabled reasons on Where am I (`where-reason`) used the same ink. | Busy buttons keep full ink on a dashed outline; the disabled ink was raised to #a3262a (≈ 2.7:1, still clearly "off"); disabled reasons use the secondary ink. | Built |
| U11 | Med | Mount, Align, Guide | **"Already in effect" looked like "refused"**: Tracking On (when tracking) and Off were both greyed; the Site row's "Use default" greyed when the default is in use; Guide's Guide button carried `on` with no style. | The choice in effect is drawn selected (filled, `aria-pressed`): Tracking On/Off, "Default in use", Guide while guiding. | Built |
| U12 | Med | Image | The **precondition sheet** listed raw codes (`mount_unreachable`, `position_not_synced`) in monospace with loud filled "warn" badges, and its only filled button was **Start anyway** — the override was the primary action, the fix had no route. | Each item has a plain title ("Position not synced") and the server's sentence; the code stays in `data-code`. **Fix on Tonight** is the filled button (closes the sheet, opens Tonight at the first related row); Cancel and Start anyway are outlined. The 409 contract and `accept_warnings` are unchanged. | Built |
| U13 | Med | Image | New sequence showed only Ekos/camera/PHD2/SSD ticks, so the sheet's list (position, travel, tracking) came as a surprise after two taps. | A "Not done tonight: …" card (from `status.night.ready.missing`) with **Open Tonight** sits above Start for Light sequences; calibration sequences skip it. | Built |
| U14 | Med | Where am I | Step 8 needs Sync Ekos, but it sat below Nearby and the two outlined buttons, under the tab bar at 375 px; after a sync the user stayed on Where am I, and the toast said only "request sent". | Sync Ekos sits right under the target offset; a sync started from Tonight returns to Tonight; the toast says the mount read the position back (a 200 already means that). | Built |
| U15 | Low | Focus, Image | The colour toggle used the same words with opposite meanings: Focus showed the **current** state ("Night red" while red), the preview showed the **action** ("Colour" while red). Focus also paired the toggle with the "Frame rate" label. | Both say the action: "Show colour" / "Show night red". On Focus the toggle sits with the zoom control, the rate text under its own label. | Built |
| U16 | Low | Focus | After a region → overview switch the old crop stayed on screen labelled "Full frame" for ~5 s (bench fact). | A "switching view · first frame in about 5 s" pill until the new view's first frame. | Built |
| U17 | Low | Mount | RA/Dec were shown with no hint that they are the mount's own count until Sync Ekos; after Reset mount position the RA reads 12 h off near the pole (bench fact) and looks like a fault. | Unsynced: a line under RA/Dec says so, with the server's reason, and that a 12 h RA near the pole after a reset is the same point. | Built |
| U18 | Low | Image | "Use 49 frames (about 52 min)" with "51 min of travel left": the estimate is rounded and the travel floored, so the fix looked like it did not fit. | "Use 49 frames (fits the 51 min left)". | Built |
| U19 | Low | End | Steps 1 and 2 said "running" / "PHD2 guiding" with no way to act there. | A Stop button on each while the sequence runs / PHD2 guides. | Built |
| U20 | Low | Tonight | Row title "Platform at START" beside the button "Platform is at START" wrapped and said the same thing twice. | Row title "Travel" (the Next line keeps "Platform at START"). | Built |
| U21 | High | Focus | **Exposure on a touch screen** (owner request, added mid-review): −/+ moved it 0.01 s per tap (0.5 → 2 s = 150 taps), the value was 17 px in a third-width tile, and **every tap restarted the camera stream** (a camera-facing change), so five taps meant five stream cycles. Gain −/+ had no hold, and nothing warned below gain 255 (the HCG rule, B7). | A full-width Exposure card: −/+ (52 px) step along a ladder of useful values (… 0.3, 0.5, 0.7, 1, 1.5, 2, 3, 4, 5 s) around a 26 px value, plus six presets (.1 · .2 · .5 · 1 s · 2 s · 5 s). Gain/offset −/+ repeat while held. Values show at once with "applying…" and **one** `POST /api/liveview/settings` goes 0.7 s after the last change. A note over 2 s (single exposures) and below gain 255, with a one-tap "Gain 260 · offset 10". | Built |
| U22 | Low | More | Repeated alerts (e.g. "PHD2: star lost, guiding resumed" ×N) filled the list one per row. | Neighbouring identical alerts (same kind, message and boot) merge into one row with a ×N flag and the newest time. | Built |
| O1 | Med | Image | Starting a Light sequence that is not ready costs three taps: the start confirm, then the sheet's Start anyway. | Left: the start confirm also carries the estimate, and U13 now shows the open steps before Start, so the sheet is expected. Folding the two dialogs needs the client to predict the server's list; not worth the drift risk. | Open |
| O2 | — | Tonight | In the mock, Position sync said "not synced since the mount connected at 08:51" while the mount was not connected. | Not an app fault: the mock's own sentence. The real `_position_check` says "not synced yet" when no mount connection is known. Note: a sync made before the mount dropped still reads as synced until the mount reconnects (then it goes stale); the Ekos row is already Attention meanwhile. | No change |
| O4 | Low | Tonight | Rows still render every button when done (Run again, Open Align, Where am I); harmless now they are outlined, but a done row could fold to one line. | Left for owner feedback after a real night. | Open |
| O5 | Low | all | A few non-checklist cards still say "Ekos & PHD2"/"ADP Platform" profile names that only matter to VNC users. | Cosmetic. | Open |

## What did not change

- No server field, endpoint or state record changed; `status.night`, the 409 `preconditions` body,
  `accept_warnings` and every `data-action` used by programs or tests keep their contracts. New
  client actions: `night-next` (scroll), `focus-live` (open Focus + start), `preconditions-tonight`,
  `live-exposure` (preset), `live-defaults` (gain 260 / offset 10); `live-setting` now carries
  `data-dir` for exposure (ladder) and keeps `data-delta` for gain/offset.
- The night-red theme, vanilla JS, 44 px targets and STOP placement are unchanged.

## Verification

- `node --check pi/app/app.js`; UI e2e (`tests/webapp_ui/test_ui_e2e.py`, WebKit 390×844) with new
  checks for U1, U2, U4, U5, U6, U7, U12, U13, U14, U15, U21; `tests/pi` with the numpy/pillow pins.
  The touch-target check now skips controls inside a closed `<details>` (they are not on screen),
  as `layout_faults` already did.
- Not verified: the iPhone itself (B1), real frame timing for U16, the E4's −12 h readback text (U17)
  against a real reset. Bench B28 (a real start of night with the checklist) should be run on this
  version.
