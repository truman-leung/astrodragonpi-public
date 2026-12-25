# ADP web app — UI mockups (2026-11-08)

The approved iPhone mockups for `docs/specs/09-webapp-design.md`, copied from the "ADP Field App UI" design canvas. They are **reference designs, not app code**: example numbers are illustrative.

- `png/` — each screen rendered at 390×844 CSS px (2× pixels). The quickest way to see them. Rendered on Linux with fallback fonts; on an iPhone the SF fonts are slightly narrower, so a few screens (e.g. Tonight) overflow by a few pixels here and fit on the device. In the app, the content area scrolls.
- `html/` — the same screens as plain static HTML (open in a browser; tabs and links work between files). Use these for markup, sizes and styles.
- `source/` — the original canvas files (`*.dc.html` + `canvas.json`). They need the canvas runtime (`support.js`) to render; kept for round-trips to the canvas.

## Screens

| File | Screen | Spec |
|---|---|---|
| Main | Tonight: clock, preflight, Ekos & PHD2, platform at START | §3.1 |
| Focus | Live view for focusing | §3.2, §5.7 |
| AlignRunning | Slew loop, cycle running (STOP shown) | §3.3 |
| AlignResult | Slew loop, cycle result | §3.3 |
| AlignWatch | Watch method with "I slewed" / "I moved the base" | §3.3 |
| AlignTimelapse | Timelapse method, folder + hint | §3.3 |
| Mount | Mount, nudge (arm, step, hold), Where am I | §3.5, §5.6 |
| WhereAmI | Where am I result, Sync Ekos | §3.7, §5.11 |
| ImageSetup | Quick sequence form | §3.4 |
| ImageSaved | Saved sequences | §3.4 |
| ImageRunning | Sequence running | §3.4 |
| Guide | PHD2 | §3.5, §5.8 |
| Monitor | More: alert banner, CPU, storage, alerts | §3.5, §3.6 |
| Jobs | Jobs and logs (a refusal example) | F12 |
| EndOfNight | End of night with the SSD-in-use refusal | §3.5, §5.10 |

## Where am I? button (added 2026-11-08)

Same outline button with a crosshair icon on every screen that has it; it opens the WhereAmI result flow.

| Screen | Placement | State shown |
|---|---|---|
| AlignRunning (Slew) | below "Last result", left of STOP (258 px wide so it never overlaps the STOP ring) | **disabled** with the reason "Available after the slew: the field is moving" (§4.4: refused while `motion` is held) |
| AlignWatch | below "Stop watching" | enabled; caption "uses burst 6": it reuses the watch's newest burst and never sends its own exposure (§4.4) |
| AlignTimelapse | right side of the HINT label row; "filled from Where am I · 3 min ago" under the fields | enabled; the result pre-fills the RA/Dec hint fields |
| Focus | shares the last row with "Stop live view" | enabled; pauses live view for about 5 s and resumes (§4.4) |
| Mount | below the hold buttons | enabled |

AlignResult (a sub-screen of Align) has no button: after "I moved the base" the next cycle measures again anyway.

## Design tokens

- Background `#000`; surfaces `#120304`, `#1f0709`; lines `#3d0c10`, `#4a1015`, strong `#6b161c`.
- Ink (primary text, controls) `#ff5a4f` (6.8:1 on black); secondary text `#ee2a22` (≥ 4.8:1); text on filled red `#000`. Disabled `#2a0709` / `#7a1c20`.
- No white anywhere; images render in red. States differ by fill (failure, primary action), dashed outline (warning) and icons, never by hue alone.
- Fonts: system only — `-apple-system, "SF Pro Text", system-ui` and `ui-monospace, "SF Mono", Menlo` for numbers (tabular). No web fonts or CDN (the app runs offline).
- Layout: 16 px side gutter, 50 px top safe area, status strip (clock, CPU °C, SSD, travel), 84 px tab bar (Tonight · Align · Focus · Image · More), cards 14 px radius, buttons 54 px (primary) / 44–48 px, touch targets ≥ 44 px.
- STOP: 80 px red circle with a black ring, bottom-right above the tab bar, shown whenever motion is possible.
