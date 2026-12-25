# ADP docs — index for agents

This is the map of the repository's documentation. AstroDragonPi (ADP) is a Raspberry Pi 4
(AstroArch) field computer that runs a whole astrophotography night — INDI/Ekos, PHD2, AstroDMx
and plate-solve polar alignment for an equatorial-platform Dob — with an on-Pi web app as the
phone UI; the Mac holds the repo, the analysis toolkit and the processing work. Code and runtime
behaviour are the source of truth; documents describe them and say which are current, historical
or superseded.

## Reading order

1. `AGENTS.md` — the short agent guide: task table, rules that always apply, and which skill in
   `.claude/skills/` or reference in `docs/agents/` to load. Read first; load the rest on demand.
2. `docs/PRD.md` — what ADP is for: user, problem, hardware, journeys, requirements, acceptance
   status.
3. `docs/ARCHITECTURE.md` — how it is built and deployed: components, services, interfaces, state,
   decisions.
4. `docs/SOLUTION.md` — how each requirement is solved, with files, tests and limitations.
5. `HANDOFF.md` — current Pi state, open work and the bench log (newest last). Check it for what
   is verified on hardware before trusting any other document.
6. `README.md` — the user guide (11 sections); how-to text lives here.

## All documents

Every document here except the served guide starts with `title`, `status`, `summary` and `read_when`
metadata. `python3 tools/check_agent_docs.py` checks that this table and the metadata are complete.

| Document | Status | What it is for |
|---|---|---|
| `AGENTS.md` | current | Agent guide: routes each task to one skill and one reference, plus the rules that always apply. `CLAUDE.md` imports it. |
| `docs/agents/architecture.md` | current | How code reaches the Pi, how the wrappers call the tools and toolkit, and the layout invariant. Read when: changing a wrapper, a Pi tool, a path, or how the toolkit is found. |
| `docs/agents/directories.md` | current | What each repo folder, Pi runtime path and DragonSSD folder holds. Read when: looking for where a file, state record, log or output lives. |
| `docs/agents/commands.md` | current | Static checks, test suites, deploy commands and the environment overrides for testing without installing. Read when: running checks, deploying, or testing a script against scratch paths. |
| `docs/agents/conventions.md` | current | Bash and Python rules, output vocabularies, exit codes, safety invariants, naming. Read when: before editing any script, tool or module. |
| `docs/agents/files.md` | current | What the key scripts and documents do and the constraints on each. Read when: before editing provision.sh, preflight, shutdown, udev rules, sync or the main Pi tools. |
| `docs/agents/webapp.md` | current | The app server, feature modules, INDI client and live-view worker, with their safety rules. Read when: before editing pi/adp_*.py, pi/liveview.py or pi/app/. |
| `docs/agents/runtime.md` | current | Pinned Python, offline UT1, packages, shells, sudo limits. Read when: adding a dependency, running Python on the Pi, or writing a remote or Mac script. |
| `docs/agents/testing.md` | current | Verification order, expected replay numbers, container testing and what was never exercised on hardware. Read when: choosing how to verify a change, or before calling something verified. |
| `docs/agents/toolkit/code.md` | current | What each analysis module does, the data and coordinate conventions, pins and the offline IERS setting. Read when: before editing any module in toolkit/stars/2026-10-06/analysis/. |
| `docs/agents/toolkit/historical.md` | current | Pipeline, folders and reproduction commands of the dated Vega experiments; deep processing, never the default. Read when: only to reproduce or explain an October 2026 result. |
| `docs/agents/toolkit/mathematics.md` | current | The ON/OFF vector model, the Vogel and VNS geometry, and what the installed C4 sectors allow. Read when: changing or explaining the drift arithmetic, a platform model or a travel limit. |
| `docs/agents/toolkit/north-line.md` | current | north_line.py: inputs, bearing, offset direction, uncertainty and the site regression numbers. Read when: running or changing north_line.py or tracking_northline.py. |
| `docs/agents/toolkit/observing.md` | current | The fast-decision observing workflow: what to report, when to stop, the current drift target and the analysis approval gate. Read when: advising during a night, judging drift, or deciding whether a deeper analysis is allowed. |
| `docs/agents/toolkit/platesolve.md` | current | platesolve_alignment.py: commands, hard failures, slew safety, outputs and the three-frame consistency check. Read when: running or changing platesolve_alignment.py or tracking_platesolve.py. |
| `docs/agents/toolkit/polar-watch.md` | current | polar_watch.py: segments, slew marks, uncertainty, withheld readings and the advice wording. Read when: running or changing polar_watch.py or tracking_polarwatch.py. |
| `docs/agents/toolkit/testing.md` | current | The toolkit test commands, when checks are needed and what a scientific change must exercise. Read when: verifying a toolkit change. |
| `docs/agents/toolkit/tracking-modes.md` | current | Budgets of QUICK, STANDARD, DEEP and CAMPAIGN, the advanced inputs, and when a recommendation is withheld. Read when: going beyond QUICK, declaring controls or interventions, or reviewing a recommendation. |
| `docs/agents/toolkit/tracking-sessions.md` | current | The session JSON, commands, seeds, saturation rules, pairs and outputs of analysis/tracking_session.py. Read when: writing a session JSON, running an inspection or QUICK analysis, or changing how sessions are read. |
| `docs/PRD.md` | current | Product requirements: user, problem, goals/non-goals, hardware, journeys, `FR-*`/`NF-*` requirements, V1–V22 and B1–B30 acceptance with status from `HANDOFF.md` and the 2026-11-12 bench review, open items. |
| `docs/ARCHITECTURE.md` | current | System context, deployment pipeline, components, external software, storage, data flows (mermaid), privilege model, state locations, CLI/HTTP interfaces, toolkit boundary, key decisions. |
| `docs/SOLUTION.md` | current | Per-feature implementation (files, evidence, limits), testing strategy and how to run it, known limitations. |
| `docs/README.md` | current | This index. |
| `README.md` | current | User guide: what runs where, prerequisites, wiring, install, provisioning, bench checks V1–V22, Ekos/PHD2/AstroDMx setup, alignment tools, phone control, night workflow, clock/GPS, troubleshooting. |
| `HANDOFF.md` | current | Live state: Pi/hardware status, open work, and the bench log of every verified result (append here). |
| `BENCH_SESSION.md` | current | Numbered bench runbook (steps 0–10) and Appendix B (web app B1–B30, including the 2026-11-11 features as B15–B19, the 2026-11-13 fault-recovery checks as B20–B24, the 2026-11-15 dead-USB/hung-SSD check as B25 and the live-view stream as B26, the 2026-11-17 GPS/site check as B27 and the 2026-11-18 night-start checks as B28–B30); header lists V1–V22 but the steps still omit V8/V9/V13–V15. |
| `TOOLKIT_CONTRACT.md` | current | What the Pi needs from `toolkit/` (functions, keys, layout, offline behaviour) — keep in step with `pi/toolkit_selftest.py`. |
| `docs/webapp-guide.md` | current | Web app user guide. The same text is `pi/app/help.md` (byte-identical, shown in More → Help). |
| `docs/specs/01-original-plan.md` | historical | The user's original intent for the Pi field computer, end-state and fixed choices. Names predate the rename (`astropi` → `astrodragonpi`). |
| `docs/specs/02-plan-amendments.md` | historical | Amendment: `solve_timelapse.py` also reports mm corrections (now implemented). |
| `docs/specs/03-bash-impl-notes.md` | historical | Shared bash implementation notes from the first session; conventions still broadly match `AGENTS.md`. |
| `docs/specs/04-slew-and-polarwatch-spec.md` | historical | The user-approved design for `dragon-slew` + `dragon-watch` (one-full-move corrections). Implemented. |
| `docs/specs/05-travel-camera-spec.md` | historical | The alpha travel-camera design (ArUco, LED, position in mm). Implemented; hardware unverified. |
| `docs/specs/06-toolkit-sync-spec.md` | historical | The pinned-local-toolkit sync design; implemented by `mac/dragon-sync.sh` + `pi/dragon-sync`. |
| `docs/specs/08-webapp-brief.md` | historical | The web-app brief (constraints, drivable capabilities, blockers, deliverables) that produced spec 09. |
| `docs/specs/09-webapp-design.md` | current (contract) | The web app design: decisions, features F1–F13, screens, API, security, safety, tool changes T1–T11, bench B1–B30, sky checks. Amended 2026-11-08/09/11/13/14/15/17/18; code wins where they differ. |
| `docs/specs/10-webapp-implementation.md` | historical (point-in-time build summary, 2026-11-08) | What was built, deviations from spec 09, reviews/design pass, tests, open items. `HANDOFF.md` has newer fixes. |
| `docs/design/design-brief-2026-11-08.md` | historical | The UI design brief (13 items) that drove the design pass; all items addressed. |
| `docs/design/webapp-review-2026-11-08.md` | historical | First web-app review: blockers B1–B6 + majors; all fixed (see spec 10). |
| `docs/design/webapp-review-2-2026-11-08.md` | historical | Second review (R1/R2): three majors fixed, verdict "ready to install". |
| `docs/design/liveview-stream-2026-11-15.md` | current (built; bench B26 not fully run) | Live view on the camera's video stream: the bench measurements (0.75 → about 5 frames a second at a 512 px region), the design decisions, the prompt for the coding agent and the bench acceptance. |
| `docs/design/night-start-2026-11-18.md` | current (built 2026-11-18) | The ordered start-of-night sequence, the gaps it found and the fix contract: `status.night` checklist, HA-based travel, Sync Ekos validity, mount tracking/Reset mount position, sequence preconditions, recalibrate, framing target, focus/alignment records. Built in commits 7023141/70bb46d/04a734f/5cb948a + c1404d5/f3aebd6; the "As built" section lists the deviations; **bench B28–B30 owed**. |
| `docs/design/usability-review-2026-11-19.md` | current (built 2026-11-19) | Usability review of the web app at 375 px against the mock (Tonight checklist first, then every screen): findings U1–U22 ranked and built (one Next, filled next button, precondition sheet in words with Fix on Tonight, touch-friendly Focus exposure/gain/offset, …), O1/O4/O5 left open with reasons. Front end only; not yet checked on the iPhone. |
| `docs/design/ui-mockups/` | current | Approved mockups (png/html), design tokens and screen list; the screenshot test compares against `png/`. |
| `toolkit/stars/2026-10-06/AGENTS.md` | current | The toolkit's own short guide: rules that always apply and a table routing to `docs/agents/toolkit/`. Read before using or changing any toolkit tool. |
| `toolkit/platform_controller/HISTORY.md` | current | Ledger of user-supplied OnStepX `Config.h` versions with sha256 and key values. Add an entry per new version (the `AXIS1_LIMIT_MAX 360` reflash is pending). |
| `toolkit/platform_controller/ONSTEPX_REFERENCE.md` | current | OnStepX reference notes (tracking speed, steps/degree sources, TMC2209 microstepping, manual-move rules) with upstream citations. |
| `toolkit/platform_controller/plate_solve_alignment_tool_prompt.md` | historical | The original prompt that produced the alignment tool; the toolkit guide and code are authoritative. |
| `toolkit/platform_controller/wall_bearing_north_line_prompt.md` | historical | The original prompt for the north-line tool; superseded by the toolkit's `north_line.py`. |
| `pi/app/help.md` | current | Mirror of `docs/webapp-guide.md` served by the app; keep them identical. |
| `docs/Claude outputs/` | untracked scratch | Prompt drafts and screenshots from the web-app build session. Not part of the repo; do not build on it or commit it. |
| `first screenshot.jpg` | untracked scratch | The user's first iPhone screenshot of the app; used once as evidence, not maintained. |

Superseded by the code + README (kept for history only): the stale SSD guides
(`Astrophotography/AGENTS.md`, `stars/AGENTS.md` — not in the repo) and anything in
`docs/specs/01–08` that the code has since changed; where a spec and the code disagree, the code
and `README.md` win.
