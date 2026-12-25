---
title: "Testing, regression replay and known gaps"
status: current
summary: "Verification order, expected replay numbers, container testing and what was never exercised on hardware."
read_when: "Choosing how to verify a change, or before calling something verified."
---

# Testing, regression replay and known gaps

## Testing & QA
- **Verification:**
  1. static checks;
  2. the app/tool tests (`tests/pi`, stdlib `unittest`, no hardware): `PYTHONDONTWRITEBYTECODE=1 uv run --offline --no-project --python 3.14 --managed-python --with numpy==2.5.3 --with pillow==12.3.0 python -m unittest discover -s tests/pi -t .` from the repo root (without the two pins the live-view worker and preview tests skip silently: expect 1 skipped, not 127; `tools/test-parallel.sh pi` runs the same tests faster) (needs the empty `tests/__init__.py` + `tests/pi/__init__.py`; shared fakes live in `tests/pi/fakes/`). This is the suite for `adp_app.py` and the `adp_*` feature modules; keep it green on every server/app change;
  3. the toolkit suite for any toolkit change;
  4. behaviour runs on the Pi (scratch copy + `ADP_*` overrides) or in a container;
  5. bench checks V1–V22 in `README.md` §5.

  Hardware facts are only "verified" when exercised on the real Pi; otherwise label them unverified in README.
- **Regression replay** (Mac template replay, Pi V7, `dragon-sync` self-test):
  - Input: `2026-10-24/north-align` with `--hint-ra 5.2917 --hint-dec 45.943`, using the default site (no `--site-*`).
  - Expected: 10/10 solved; pair `00h25m41s->00h30m46s`; θ 1.2068° (±0.005); pole error 9.009° (±0.05).
  - Re-running the same label must exit 2.
  - Pi solve time ≈ 0.7–1.6 s/frame.
  - Second night: `2026-10-18/north align` with `--hint-ra 2.367 --hint-dec 58.56` → 13/15 solved (ASTAP "no solution" on 2 frames of the `21h36m55s` burst; the Mac reference had the same 3-of-5), pair counts 15/25/15, `pole_error_deg` 4.5224/4.9872/5.4936 against Mac 4.522/4.987/5.494.
- **Toolkit tests:** synthetic FITS in temp dirs; the astropy regressions skip without astropy.
  - `test_tracking_polarwatch.py` imports helpers from `test_tracking_platesolve.py`, so run discovery with `-s analysis`.
  - For scientific changes, also exercise real-data paths and inspect representative PNGs (see `docs/agents/toolkit/testing.md`).
- **Linux behaviour without hardware:** use an Arch ARM container (`docker run --platform linux/arm64 menci/archlinuxarm`).
  - Add `DisableSandbox` to `pacman.conf`.
  - colima only mounts paths under `$HOME`.
  - Stub `systemctl`/`udevadm`/`timedatectl`/`hostnamectl`.
  - For INDI, run `indiserver indi_simulator_telescope`.
  - Clean up scratch dirs, containers and images afterwards.
- **Known gaps (2026-10-26; app status 2026-11-14):**
  - `toolkit_selftest.py` finds its fixture via `analysis.parents[4]`. That works only with a `versions/<stamp>` path, not `current`.
  - The historical `vega_*`/`verify_*`/`compare_*` drivers resolve data relative to the old SSD layout; run them with explicit paths.
  - The provision step-20 sequence installer (conffile rules + `adp-sequences.sha256`) is pinned by `tests/pi/test_provision_lists.py` (`ProvisionSequenceInstallerTests`, R11 harness) and step 6 by the same file's `ProvisionSsdStepTests` (N5); the 2026-11-14 install was exercised on the Pi. BENCH_SESSION step 5.5 is the on-Pi check (including a first real capture with the new `/%t/%T/%t_%T_%e_%D` pattern).
  - Never exercised on the real Pi:
    - most of the web app bench pass **B1–B30** (B25, the dead-USB state and the hung-SSD status path, added 2026-11-15, not run at all; B26, the live-view video stream, added 2026-11-15, not run through the app — only the 16-bit byte order and a bench probe were measured on the Pi; B27, the GPS site, added 2026-11-17, not run; B28–B30, the 2026-11-18 night-start checks — the Tonight checklist, Reset mount position on the real E4 and HA travel — not run, except B26 1a, B29 step 6 and B30 step 6's reset half, which passed on the installed `090f58e` on 2026-11-19) (`docs/specs/09-webapp-design.md` §9.2) — in particular B1
      (iPhone install) and B2 (unit `DISPLAY`/`XAUTHORITY`/session-bus values); step 20 itself was
      exercised only in an Arch ARM container with stubbed `systemctl`/`uv`. The installed app is
      `d4953d2` (2026-12-25; `fe4775b`, 2026-11-19, before it); the fault-recovery paths **were** exercised on the Pi on `19258eb` (B20 Restart KStars
      17.2 s, B21/B22 `indi_hung` and "the E4 is not on USB", B24 six-hour tracking passed; see
      `BENCH_SESSION.md` Appendix B and `HANDOFF.md` 2026-11-14). Still owed there: the phone screens and
      the refusal paths.
    - `dragon-snapshot`
    - `dragon-sync --rollback`/`--geometry-from-source`
    - the `ADP-direct` NM fallback
    - phase-2 RTC writes
    - V8 `dragon-solve`
    - V9 shutdown refusal, `diskutil verifyVolume` and `capture_manifest` ingest
    - the `slew`/`polarwatch` validation prefixes
