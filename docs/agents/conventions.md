---
title: "Code conventions and patterns"
status: current
summary: "Bash and Python rules, output vocabularies, exit codes, safety invariants, naming."
read_when: "Before editing any script, tool or module."
---

# Code conventions and patterns

## Code Conventions & Common Patterns
- **Bash:** `#!/usr/bin/env bash` + `set -euo pipefail`.
  - Never put `cmd | grep -q` or `| head` inside conditions or `$(…)` (SIGPIPE under pipefail): capture to a variable, then test.
  - End fallible substitutions with `|| true`.
  - Quote everything; use arrays for argument lists.
  - Root-only scripts check `EUID` ("run with sudo").
- **Output vocabularies (app-parsed; keep stable):**
  - `provision.sh` prints `[NN label] ok|changed|skipped <reason>` / `WARN …` / `ERROR: …` (via `step/ok/changed/skipped/warn/die`). Its 20 steps print 21 lines, because step 12 prints twice (`hotspot`, `ethernet`); step 19 is the finish marker, step 20 (`app`) is the last action and the reboot advice follows it.
  - `dragon-preflight` prints `PASS|WARN|FAIL  <check>: <detail>` and exits 1 only on FAIL (2 on a bad argument). `--json` prints one `{"checks":[{"status","check","detail"}],"exit_code"}` object instead of the lines, and `--only CHECK[,…]` runs a subset — both keep the text and the exit status identical. New hardware-optional or alpha checks must never FAIL; `hotspot` WARNs ("default hotspot password") until `/var/lib/astrodragonpi/hotspot_psk_set` exists (provision step 12). `usb` (after `power`, 2026-11-15, H12) FAILs only when nothing but root hubs is left under `/sys/bus/usb/devices` **and** this boot's kernel log shows `HC died` (a dead USB controller: the cameras, the E4 and the SSD are gone and only a reboot helps); the same state without readable kernel confirmation, `error -71` enumeration errors and an earlier `HC died` are WARNs.
- **Machine-readable results:** results go to JSON beside the human text (`summary.json`, `solves.json`, `results.json`, `run.json`, `latest.json`, `readings.ndjson`, `cycles.ndjson`, `capture.ndjson`, `dragon-travel where --json`, `dragon-preflight --json`, `dragon-shutdown --check`/`--json`, which print their JSON as the last line). New tools must write JSON too.
- **Interactive steps** (app blockers to remove, not add to):
  - `provision.sh` password prompts (skipped without a tty);
  - `dragon-slew` y/N confirm + Enter/q per cycle (app mode: `--app --control <ndjson> --events <ndjson>`);
  - `dragon-watch`/`polar_watch.py` stdin marks (`s`+Enter = slewed, Enter = base moved; app mode: `--marks-file <file>`);
  - `dragon-travel watch` desktop `notify-send`.

  Any new prompt needs a non-interactive flag.
- **Idempotency:**
  - compare before writing (`cmp -s`, `stat -c %a`, text compare for unit files);
  - keep fstab entries behind `# astrodragonpi …` markers;
  - a re-run of provisioning prints only `ok`/expected WARNs.
- **Exit codes:**
  - 0: ok.
  - 1: runtime failure or preconditions; for `dragon-offload`, SSD absent/unwritable, another offload running, conflicts or copy failures.
  - 2: usage or refusal — unknown arguments, existing output, `--site-gps` + `--site-*`, no GPS fix, `dragon-settime` unparsable/pre-2026 time, `dragon-shutdown` with SSD files open.
  - 3: `dragon-travel` position outside the travel; `dragon-shutdown` could not unmount the SSD (it prints "failed to unmount …; not powering off" and does not power off).
  - 10/11: `dragon-sync --check` (differs from the last push / no Pi toolkit).
  - 130: Ctrl-C.

  The toolkit CLIs also use 2 for refusals and 1 for `status != ok`.
- **Safety invariants:**
  - Raw captures are only read.
  - Outputs never overwrite; the toolkit opens completion files with mode `"x"` and refuses output inside a capture tree.
  - Every INDI motion path ends with `MOTION_WEST=Off` and `MOTION_EAST=Off` in `finally`; OnStep also cuts a press after 10 s.
  - The travel LED is driven off in `finally`/`atexit`.
  - Corrections are withheld when the axis is more than `tp.AXIS_FROM_POLE_LIMIT_DEG` (20°) from the pole. ADP enforces this itself (`solve_timelapse.py`), because `pw.advise` does not.
- **Corrections:** `dragon-align`/`dragon-solve` use `tp.physical_correction`, halved above 2° ("(halved: re-measure)"). `dragon-slew`/`dragon-watch` use polar_watch's one-full-move advice. Print mm first and degrees for reference; show the toolkit's advice text verbatim.
- **Toolkit style:**
  - snake_case, 4-space indents;
  - stdlib + numpy/scipy, deterministic/seeded, no async;
  - status dicts `{status, reason, prerequisites, limitations}`;
  - results labelled `measured`/`computed`/`assumptions`;
  - tests beside the modules (stdlib `unittest`, synthetic FITS from `tracking_synthetic.py`).
- **Toolkit ↔ Pi boundary:**
  - The Pi depends on the API listed in `TOOLKIT_CONTRACT.md`.
  - Keep that file and `pi/toolkit_selftest.py`'s `TP_ATTRS`/`PW_ATTRS` in step.
  - A breaking toolkit change must update `pi/` in the same commit.
  - Never add a new top-level import to `tp`/`pw` that the Pi's numpy+astropy pin lacks.
- **Naming:**
  - commands are `dragon-<verb>`;
  - paths and identifiers use `astrodragonpi`;
  - env vars use the `ADP_*` prefix;
  - "ADP" is the short name in prose, Shortcuts and the Ekos profile;
  - validation dirs are `<date>_{field,slew,polarwatch}_<label>`;
  - AstroDMx frames are `<object>__NNNNNN__HH-MM-SS__data.fits`.
- Prefer small hardware-access helpers (`_indi_run`, `capture_image`, `led_set`) so that `--image PATH`, env templates (`ADP_CAPTURE_CMD`, `ADP_LED_CMD`) and fakes can test the logic without hardware.
