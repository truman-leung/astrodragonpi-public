---
title: "Web app review 1"
status: historical
summary: "First review: blockers B1-B6, all fixed."
read_when: "Only for history."
---

# Web app review — final (2026-11-08)

Sources: agent://Review2Motion, agent://ReviewSecurity (resumed), agent://Review2Core, agent://Review2Features,
agent://Review2Frontend (+ first-round agent://Review* reports). Every item below was confirmed by code
trace; items marked (R) were reproduced against fakes/simulators. Verdict: **not ready to install.**

## Blockers
| # | Area | Finding | File |
|---|---|---|---|
| B1 | Data | One POST /api/jobs with label `x/../../../Astrophotography` makes the dragon-slew / dragon-align wrapper `rm -rf` the whole capture tree (refusal check passes, `mkdir -p` creates the intermediate, exit 2 → rm). Reachable by anyone on the hotspot and, via B5, by a web page. | adp_align.py:217-226; dragon-slew:136-157; dragon-align:131-150 |
| B2 | Motion | Quick tap on Hold leaks the heartbeat → back-to-back 9 s presses until the arm expires, resumes on re-arm (R) | app.js:1040-1055; adp_mount.py:580-618 |
| B3 | Motion | SIGTERM during a step's link open: close() sends Off, then the step sends On, server exits 0 (no restart) → motor left On (R) | adp_app.py:2284-2327, 2679-2705; adp_mount.py:680-708 |
| B4 | Motion | STOP doesn't cancel a slew job outside the `slewing` window; it slews afterwards while the UI says "Motion stopped" (R) | adp_app.py:2176-2181; adp_align.py:392-427 |
| B5 | Security | DNS rebinding passes the Origin check (Origin compared to Host); no Host allowlist; page can be framed | adp_app.py:2192-2202, 1904-1918 |
| B6 | UI | Slew and Watch can't be started from the app (UI requires a finished capture, tools need a running one); Saved sequences always 409 and show `undefined` | app.js:988-1015, 549-561; adp_align.py:527-545 |

## Major
- Motion: STOP during a hold's start or before a step presses still lets On through (R); nudges allowed during a slew cycle and a lock clash makes the slew uncancellable (R); align_slew.py has no SIGTERM handler, dead motion jobs get no Off; hold release lost when the Mount screen redraws every 5 s (iOS); clock gate blocks hold "off", disarm and the stop routes; motion_off can report a stale "On" readback (R).
- UI shows mockup values as live (Align result "move the base" card, Watch readings, slew progress, Image counts, Mount/Guide/Monitor fallbacks, End "stopped 00:58"); UI drops every real job SSE event (shutdown refusal never shown); mock server diverges from the real API almost everywhere → the 52/52 e2e and screenshots don't validate the real server.
- Where am I / Sync: Ekos idle treated as "sequence running" (sync always refused; auto solves old Light frames); J2000 vs JNow read-back (0.25–0.5°, 8.8° RA at Polaris); "wait for next burst" solves the previous frame.
- Live view restores CCD_EXPOSURE (starts an exposure on stop/pause).
- Travel estimate resets after a reboot; nudge moves recorded with inverted sign; holds never recorded.
- KStars/PHD2 started inside the app's cgroup (300 MB / 50 % CPU, killed on app restart, zombies); every solve job also capped at 50 % CPU.
- Touch targets < 44 px on Focus, Align Slew, disclosure rows.

## Minor (selection)
Locks released after the job reports done (flaky tests 3/3 + 1/20); NaN/Infinity accepted in JSON; camera lock leak on non-ApiError in sequence start; RA 0h wrap in steps; MCP token can reach the journal via CR/LF; relative frame paths in Where am I; preflight clock hint names dragon-sync.sh; no-preflight shown as passed; `|| default` treats 0 as missing; Last-Event-ID always 0; Escape counts as Continue; form input wiped by the 5 s render; SlewController thread leak; close() re-entrancy deadlock; SVG apple-touch-icon (iOS needs PNG); help.md vs UI mismatches; e2e/shots harness asserts too little.

## Clean
Static file serving, route params, SSE encoding, no-shell argv, sudo scope, MCP allowlist + token handling (except CR/LF), dbus-send args, .esq writer/never-overwrite, front-end XSS (esc() everywhere that matters), INDI XML quoting, T7 move, T11 defaults + solve-on-copy, T10 never-overwrite, provision step 20 paths, IndiMonitor lock fairness (measured).

## Unknown without hardware
Whether libindi/OnStepX both-Off and MOTION Off stop an in-flight timed guide pulse; driver swallowing a repeated On after OnStep's 10 s cut; iOS touch delivery after node detach; KStars memory vs 300 MB.
Out of scope but noted: VNC/noVNC (8080, no password), INDI 7624 and PHD2 4400 are likely reachable from the hotspot too.
