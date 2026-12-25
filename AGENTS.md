# AstroDragonPi (ADP): agent guide

A Raspberry Pi 4 (AstroArch) that runs a whole astrophotography night: INDI/Ekos, PHD2, AstroDMx,
plate-solve polar alignment and a phone web app, for an equatorial-platform Dob. This repo is the
single source of truth. Code wins over documents.

Keep this file short. Load only what the task needs: match a skill first, then open the one
reference it names.

## Pick by task

| Task | Skill (`.claude/skills/`) | Reference |
|---|---|---|
| Is the Pi healthy, reachable, up to date? | `checking-pi-status` | `HANDOFF.md` (top, then newest bench-log entry) |
| Edit a `dragon-*` command, `provision.sh`, a Pi tool | `changing-pi-code` | `docs/agents/conventions.md`, `docs/agents/files.md` |
| Edit the web app, live view or INDI client | `changing-the-web-app` | `docs/agents/webapp.md` |
| Edit anything under `toolkit/` | `changing-the-toolkit` | `TOOLKIT_CONTRACT.md` |
| Analyse captures: drift, polar error, north line, advice during a night | `analysing-captures` | `toolkit/stars/2026-10-06/AGENTS.md` |
| Run tests or decide how to verify | `running-adp-tests` | `docs/agents/testing.md` |
| Get code onto the Pi | `deploying-to-the-pi` | `docs/agents/commands.md` |
| Record a hardware result, run bench checks | `recording-bench-results` | `BENCH_SESSION.md` |
| Find a file, path or state record | none | `docs/agents/directories.md` |
| Understand how parts connect | none | `docs/agents/architecture.md`, then `docs/ARCHITECTURE.md` |
| Add a dependency or a remote/Mac script | none | `docs/agents/runtime.md` |
| Anything else | none | `docs/README.md` (index with status and "read when") |

`README.md` (200 KB) is too large to read whole: search it, then read
the section.

## Always true

1. **Raw captures are read-only and outputs never overwrite.** An existing output dir is a refusal
   (exit 2).
2. **Motion always ends.** Every INDI motion path sends `MOTION_WEST=Off` and `MOTION_EAST=Off` in
   `finally`. Never move the mount or start a capture unless the user asked for it.
3. **Agents have no sudo on the Pi.** Agents may rsync; the user runs `provision.sh`.
4. **Never run `update-astroarch` or `pacman -Syu`:** the pending Plasma update breaks VNC.
5. **Output wording and exit codes are an API.** The app parses them. See
   `docs/agents/conventions.md` before changing any.
6. **Pi tools call toolkit functions; they never reimplement them.** A breaking toolkit change
   updates `pi/` in the same commit.
7. **New tools write JSON; new prompts need a non-interactive flag.**
8. **"Verified" means exercised on the real Pi.** Otherwise write "unverified".
9. **A behaviour change updates `README.md`;** a result or decision is appended to `HANDOFF.md`.
10. **Commit each finished change separately.**

## Layout

- `pi/`: everything deployed to the Pi (`provision.sh`, `dragon-*`, Python tools, `app/`, `sequences/`)
- `mac/`: Mac helpers, macOS bash 3.2
- `toolkit/`: analysis code; its short guide `toolkit/stars/2026-10-06/AGENTS.md` routes to `docs/agents/toolkit/`
- `tests/pi/`, `tests/webapp_ui/`: hardware-free tests
- `tools/`: repo tooling (parallel tests, agent-doc checker)
- `docs/`: product docs, `docs/agents/` (reference split by topic), specs and reviews

## Where the old sections went

Older documents cite sections of this file. They now live in `docs/agents/`: Architecture & Data Flow
→ `architecture.md`; Key Directories → `directories.md`; Development Commands → `commands.md`;
Code Conventions → `conventions.md`; Important Files → `files.md` and `webapp.md`;
Runtime/Tooling → `runtime.md`; Testing & QA and Known gaps → `testing.md`.

## Keeping this agent-friendly

- Every document under `docs/` starts with `title`, `status`, `summary` and `read_when` metadata.
- Every `AGENTS.md` is a router under 8 KB. A reference in `docs/agents/` covers one topic, stays under
  12 KB and has no paragraph over 2,000 characters; split it by topic when it grows past that.
- Skill descriptions say only when to use the skill; details go in the body or a reference.
- After changing any of these, run `python3 tools/check_agent_docs.py`.
