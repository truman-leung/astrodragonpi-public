---
title: "Toolkit sync spec"
status: historical
summary: "Design of the pinned, self-tested toolkit push and rollback."
read_when: "Working on dragon-sync."
---

> Historical design spec from the first ADP session (names may predate the AstroDragonPi rename: astropi -> astrodragonpi, astropi-* -> dragon-*, ASTROPI_* -> ADP_*). The code and README are authoritative.

# AstroDragonPi: Pi-local toolkit with explicit sync (user-approved)

Deliverables: /Volumes/DragonSSD/astrodragonpi/{pi,mac,README.md}. Bash rules: local://astropi-impl-notes.md (names there are old: project is now AstroDragonPi, commands dragon-*, env ADP_*, paths astrodragonpi). The live Pi is reachable as `ssh astronaut@astrodragonpi.local` (key auth; NO sudo: never install to /usr/local or edit /etc; test by running scripts from ~/astrodragonpi with ADP_* overrides). Never modify anything under /Volumes/DragonSSD/Astrophotography.

## Why
The Pi currently runs the toolkit live from the SSD (/Volumes/DragonSSD/Astrophotography/stars/2026-10-06/analysis). Another chat session edits it at any time. Goal: the Pi uses a pinned local copy that changes only via `dragon-sync`, after a self-test passes.

## Facts
- Toolkit = analysis/*.py (41 files, 5.4 MB, excluding test_*.py). Not a git repo.
- Path dependencies: tracking_platesolve.GEOMETRY_PATH and tracking_northline.GEOMETRY_PATH_DEFAULT = Path(__file__).parents[3]/platform_controller/platform_geometry.json; ASTAP_CLI_CANDIDATES includes parents[3]/astap_cli (harmless). So the local copy MUST mirror `<root>/stars/2026-10-06/analysis/` with `<root>/platform_controller/`.
- Real geometry: /Volumes/DragonSSD/Astrophotography/platform_controller/platform_geometry.json (L_az 390, L_alt 390, feet adjustable).
- Pi scripts using the toolkit (default ANALYSIS path today): pi/dragon-align, dragon-slew, dragon-watch, dragon-solve, pi/solve_timelapse.py (sys.path from ADP_ANALYSIS), pi/align_slew.py, pi/dragon-preflight (none?), provision.sh. Grep for `stars/2026-10-06/analysis`.
- Validation outputs stay at /Volumes/DragonSSD/Astrophotography/validation (SSD) — unchanged; only the toolkit code moves.

## Layout on the Pi (astronaut-owned, no sudo needed)
```
/home/astronaut/astrodragonpi-toolkit/
  versions/<UTC stamp e.g. 20261026T013000Z>/stars/2026-10-06/analysis/*.py  (+ MANIFEST.sha256, SOURCE.txt)
  versions/<stamp>/platform_controller -> ../../platform_controller   (symlink to the persistent dir)
  platform_controller/platform_geometry.json   (persistent across versions)
  current -> versions/<stamp>        (atomic symlink swap: ln -sfn + mv -T)
  incoming/                          (staging for the Mac push)
  selftest/north-align/{00h25m41s,00h30m46s}/*  (fixture: copy of the real 2026-10-24 north-align frames, ~161 MB)
```
Default toolkit path for all wrappers: `ADP_ANALYSIS` override, else `/home/astronaut/astrodragonpi-toolkit/current/stars/2026-10-06/analysis`. Toolkit-missing message becomes: "error: no Pi toolkit at $ANALYSIS: run dragon-sync (SSD plugged in) or mac/dragon-sync.sh".

## pi/dragon-sync (bash, astronaut)
`dragon-sync [--from DIR] [--check] [--rollback] [--geometry-from-source] [--keep N(3)]`
- Source: `--from DIR` (an `analysis/` dir; used by the Mac push with ~/astrodragonpi-toolkit/incoming/analysis), else the SSD path if mounted (`ls` it to trigger automount). None → exit 1 with a clear message.
- Geometry source: sibling `../../../platform_controller/platform_geometry.json` relative to the source analysis dir, or `incoming/platform_controller/...` for the Mac push.
- `--check`: compare source manifest (sha256 of the copied file set) with current's MANIFEST: print `same` (exit 0) / `differs: N changed, M added, K removed` (exit 10) / `no Pi toolkit yet` (exit 11). No changes made. (Used by preflight.)
- Sync: build new version dir (copy *.py except test_*.py; write MANIFEST.sha256 and SOURCE.txt with source path + time); if manifest equals current → print "already current (<stamp>)" exit 0 and delete the new dir. Ensure fixture exists (copy from SSD `/Volumes/DragonSSD/Astrophotography/2026-10-24/north-align` excluding ._*, or from `incoming/selftest/north-align`; missing → fail "self-test fixture missing").
- Geometry: persistent file absent → copy from source. Present and differs → keep the Pi's, print both values and "pass --geometry-from-source to take the Mac's"; with that flag copy it. Source has none → keep.
- Self-test (new file pi/toolkit_selftest.py, installed to /usr/local/share/astrodragonpi/): run with ADP_ANALYSIS=<new>/.../analysis in the pinned uv env (`uv run --offline --no-project --python 3.14 --managed-python --with numpy==2.5.3 --with astropy==8.0.1`):
  1. API check: import tracking_platesolve as tp, tracking_polarwatch as pw; assert every attribute the pi/*.py scripts use exists (grep pi/solve_timelapse.py, pi/align_slew.py for `tp.` / `pw.` uses and list them explicitly); `inspect.signature(pw.latest_reading)` has `slew_marks_unix`; platesolve_alignment.py and polar_watch.py exist.
  2. Replay: copy solve_timelapse.py into a temp OUT/scripts, run it on the fixture with `--hint-ra 5.2917 --hint-dec 45.943` and `--geometry-file <tmp nonexistent>`; require rc 0, 10/10 solved, pair 00h25m41s->00h30m46s theta within 0.005 of 1.2068 and pole_error within 0.05 of 9.009. Temp dir removed. Print timing.
  Pass → atomic switch of `current`, prune to the newest N versions (never the current or previous), print `toolkit <stamp> active (was <old>)`. Fail → delete the new dir, keep current, print the failing check, exit 1.
- `--rollback`: point `current` at the previous version (by stamp order); none → exit 1.
- Concurrency: flock on ~/astrodragonpi-toolkit/.lock.

## mac/dragon-sync.sh (bash 3.2-safe; uses lib-host.sh `dragon_host`)
rsync (no --delete needed into a fresh incoming) Mac `/Volumes/DragonSSD/Astrophotography/stars/2026-10-06/analysis/*.py` (excluding test_*.py, ._*) → `astronaut@host:astrodragonpi-toolkit/incoming/analysis/` (clear incoming first via ssh), the geometry → `incoming/platform_controller/`, and the fixture → `incoming/selftest/north-align/` only if the Pi lacks `selftest/north-align`; then `ssh -t ... dragon-sync --from ~/astrodragonpi-toolkit/incoming/analysis "$@"` (fallback to ~/astrodragonpi/dragon-sync if not on PATH yet). Pass extra args through. Exit with the remote rc.

## Integration
- All wrappers + solve_timelapse.py + align_slew.py default to the new toolkit path (ADP_ANALYSIS still overrides). dragon-align copies solve_timelapse.py per run as before.
- dragon-preflight: new `toolkit` check: no current → WARN "no Pi toolkit: run dragon-sync"; else run `dragon-sync --check` (timeout 30): same → PASS "<stamp>, matches the SSD"; differs → WARN "the SSD toolkit differs (…): run dragon-sync at home"; SSD not mounted → PASS "<stamp> (SSD not mounted; not compared)". Never FAIL.
- provision.sh: install dragon-sync (0755) and toolkit_selftest.py (0644), add to REQUIRED_FILES/BIN_SCRIPTS/SHARE_PY; new tail of step 14 or 15: if no current toolkit and the SSD toolkit is reachable, run `sudo -u astronaut -H dragon-sync` (WARN on failure, never die); else print "skipped: run dragon-sync (SSD) or mac/dragon-sync.sh".
- README: replace "runs the toolkit straight from the SSD" text (§5/§7) with the local-copy model; add `dragon-sync` usage, `mac/dragon-sync.sh`, rollback, the preflight `toolkit` line, the routine "run dragon-sync + dragon-refresh at home the day before a session", troubleshooting (self-test failed → stay on the old version, tell the other session; geometry differs). Update the command table in §5 step 9 and anywhere `ADP_ANALYSIS` default is described.

## Verification (on the real Pi as astronaut, no sudo)
1. From the Mac: `ADP_HOST=astrodragonpi.local bash mac/dragon-sync.sh` (the Pi's dragon-sync not installed yet → uses ~/astrodragonpi/dragon-sync after you rsync pi/ there; the self-test probe path needs an override env, e.g. ADP_SELFTEST=~/astrodragonpi/toolkit_selftest.py; add such overrides) → first version active, self-test PASS with numbers.
2. Run again → "already current".
3. `--check` → same.
4. Make a throwaway modified source (copy of analysis with a whitespace change in one file, under /tmp on the Pi) → `--from` it → new version active; `--rollback` → previous active.
5. Broken source (copy with tracking_polarwatch.latest_reading renamed) → self-test FAIL, current unchanged.
6. Run `~/astrodragonpi/dragon-align` against the fixture with ADP_VALIDATION=/tmp/... (no ADP_ANALYSIS) → uses the Pi toolkit, results match.
7. bash -n + `uvx --from shellcheck-py shellcheck -s bash -x -S warning` on all touched bash; py_compile.
Clean up: delete the extra test versions (keep exactly one good current version + fixture), /tmp scratch, incoming/. Report the final state on the Pi.
