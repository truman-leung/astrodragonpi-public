---
title: "UI design brief"
status: historical
summary: "The 13 items that drove the first design pass."
read_when: "Only for history."
---

You are the ADP web-app design agent. Repo: ~/Documents/astrodragonpi. Read docs/specs/09-webapp-design.md, docs/specs/10-webapp-implementation.md and docs/design/ui-mockups/README.md. The app is built (pi/app/) and a code review found UI problems. The coding agent fixes the code bugs; you decide the DESIGN questions below and update the spec (§3, §6, §7) and the mockups (png/, html/, source/) where a screen changes. Design only — do not edit pi/app/ or commit. Report what you changed and any question for the user.

## Decisions needed

1. **No-data states.** Several screens showed illustrative mockup values as if live (they will be removed). Define what each shows when the real value is absent or not yet known, for: Align · Result "Make this one move" card (no advice yet / advice withheld / unavailable — the toolkit statuses are aligned, no_move, move, withheld, unavailable; the card must show the toolkit's own text, mm first, degrees for reference), Align · Watch latest reading + readings list, Align · Slew cycle progress and platform-position bar, Image · Running (frame n/N, exposure progress — the real server gives frame, of, percent, exposure_s, elapsed_s, remaining_s; it does NOT give target, gain or offset), Mount RA/Dec when INDI is unreachable, Guide (SNR, exposure, recent events), Monitor (temperature/throttle when unknown), End step 1 (imaging state: running / paused / stopped / unknown), Image setup "Camera free" (real lock state). Use one consistent pattern (e.g. "—" plus a short reason), never a plausible number.
2. **Status strip.** The guide promises the running job and PHD2 state in the strip; the strip has 4 chips (clock, CPU, storage, travel). Add them (where, how compact at 390 px) or drop the promise.
3. **STOP above dialogs.** A modal confirm currently covers STOP. Specify that STOP stays visible and tappable above any confirm/sheet (and what happens to the open dialog when STOP is tapped).
4. **When STOP is shown.** It must be shown for the whole slew cycle (waiting for frames, slewing, settling, solving), during any hold/step, and hidden when nothing can move. Confirm this rule for every screen (AlignResult showed STOP while idle).
5. **Preflight not yet run.** Step 2 must not look done before a preflight has run; design the "not run yet" state.
6. **Hold while the screen updates.** The Mount screen redraws every 5 s; a redraw during a press loses the release on iOS. Specify that the Mount controls do not redraw during a press (values may update in place), and that releasing anywhere (finger slides off, app backgrounded) ends the press.
7. **Start PHD2 on the Guide screen** (today only on Tonight), and its state when PHD2 is already running.
8. **Touch targets ≥ 44 px** are violated on Focus (zoom 1×/2× 35–37 px, −/+ steppers 43 px), Align Slew ("Last result" row 42 px), Tonight/AlignResult disclosure rows (17–34 px). Adjust the layouts.
9. **Where am I · target.** The server supports setting a target (POST /api/whereami/target: name resolved via Ekos MCP/offline catalog, or coordinates, or clear) which drives the fast hint; the UI has no control for it. Design where the target is set/shown (Where am I card, Align, Image form?). Also: the target-offset card must use the real direction and platform-time cost (`target_offset.cost_min`), not a fixed "nudge east 1′".
10. **Saved Ekos sequences list.** Real data per sequence: name, path, exposure_s, count, target (gain/offset not parsed). Adjust the Image · Saved row and the "Copy as quick sequence" flow.
11. **Timelapse folder choice.** Align · Timelapse needs a way to pick the capture folder (today it guesses). Design the picker (recent capture folders listed by the server).
12. **Dim mode** exists in CSS with no toggle: keep (where is the toggle?) or drop.
13. **Home-screen icon.** iOS needs a PNG apple-touch-icon (180×180); provide it in the night-red style.

Keep everything else (layout, colours, tabs, Where am I placement) as approved.
