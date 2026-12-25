---
name: changing-the-toolkit
description: Use when editing anything under toolkit/ in AstroDragonPi, including plate solving, polar watch, north line, forecast or tracking sessions, or when dragon-sync's self-test or a replay number changes.
---

# Changing the toolkit

Read `TOOLKIT_CONTRACT.md` for what the Pi calls and `docs/agents/toolkit/code.md` for conventions. Then
open the one reference for the tool you are changing, from the table in
`toolkit/stars/2026-10-06/AGENTS.md`. To use a tool without editing it, see `analysing-captures`.

## Keep these

- **Paths:** `GEOMETRY_PATH` depends on the folder depth, and `tracking_capture` loads
  `toolkit/stars/2026-10-09/analysis/verification/check_oct09.py` at import. Move neither.
- **API list:** `TOOLKIT_CONTRACT.md` and `TP_ATTRS`/`PW_ATTRS` in `pi/toolkit_selftest.py` change
  together, in the same commit as any `pi/` caller.
- **Result keys** (`pole_error_deg` and the like): `git grep` the name first. `pi/`, `pi/app/app.js`, test
  stubs and the docs read them, and so do old run folders, which are never rewritten: a reader must accept
  both names.
- **Imports:** `tracking_platesolve` and `tracking_polarwatch` may use only the stdlib, numpy and
  astropy at top level. The Pi has no scipy.
- **Science:** label results measured, computed or assumed. Withhold a correction when the axis is over
  20° from the pole.
- **Data:** never write to a capture tree or load the capture set into memory.

## Verify

1. `running-adp-tests` with `toolkit`; with `all` if the Pi reads what you changed. The Pi tests use stubs
   and hand-written records, so they pass on a half-done rename: search for the old name as well.
2. The regression replay in `docs/agents/testing.md`: compare against its expected numbers and
   tolerances. It needs the DragonSSD fixture; say so if you could not run it.
3. The Pi gets the change only through `mac/dragon-sync.sh` (`deploying-to-the-pi`). For a breaking change
   the user runs `provision.sh` and then `mac/dragon-sync.sh` straight away; alignment is broken in between,
   and `dragon-sync --rollback` runs no self-test.
