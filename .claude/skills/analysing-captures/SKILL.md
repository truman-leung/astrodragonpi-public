---
name: analysing-captures
description: Use when analysing FITS captures on the Mac for AstroDragonPi, such as measuring drift or tracking rate, comparing ON and OFF runs, computing polar error from plate-solved frames, reading a polar-watch result, laying out a north line, or advising during an observing night.
---

# Analysing captures

This uses the toolkit; to edit it, use `changing-the-toolkit`.

1. Read `toolkit/stars/2026-10-06/AGENTS.md`: the rules that always apply and a table of references.
2. Open the one reference in `docs/agents/toolkit/` for the question. For advice during a night, that is
   `docs/agents/toolkit/observing.md`.
3. Run in QUICK mode, into a new output folder. Ask before STANDARD, DEEP or CAMPAIGN.
4. Report the drift or error with its uncertainty, whether repeats agree, and one next action. Label it
   preliminary or verified.

The captures are on the DragonSSD. If `/Volumes/DragonSSD` is not mounted, say so and give the commands
instead of running them.

## Ask before computing

- **Slew pair:** was the camera left alone, and only the platform moved? Re-aiming between frames makes the
  pair useless. Did the slew stay inside the 130 mm marks? For a new pair prefer
  `dragon-slew` on the Pi: the Mac command has a known defect (`docs/agents/toolkit/platesolve.md`).
- **Site:** the default is the home balcony. Anywhere else needs the site options.
- **ON/OFF pair:** same star, camera, setup and travel marks? Set `compatible` only if so.
- **File names:** originals only (`name__NNNNNN__HH-MM-SS__data.fits`), never `r_*`.
