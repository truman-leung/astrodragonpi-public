---
title: "Bash implementation notes"
status: historical
summary: "Shared bash notes from the first session."
read_when: "Only for history; docs/agents/conventions.md wins."
---

> Historical design spec from the first ADP session (names may predate the AstroDragonPi rename: astropi -> astrodragonpi, astropi-* -> dragon-*, ASTROPI_* -> ADP_*). The code and README are authoritative.

# Shared implementation notes (all script agents)

Plan: local://astropi-pi4-setup-plan.md ; overrides: local://astropi-amendments.md. Output dir: /Volumes/DragonSSD/astropi/{pi,mac}/.
`pi/99-astropi.rules` already written — do not touch.

## Target platform facts (verified from github.com/devDucks/astroarch main)
- Pi runs AstroArch (Arch Linux ARM), bash 5, GNU coreutils, systemd, NetworkManager, chrony (chronyd), gpsd, tigervnc, jq, rsync installed.
- `/boot/config.txt` exists; its `[all]` section contains a bare `dtoverlay=i2c-rtc` line; file ends in `[pi5]` section.
- Stock `/etc/systemd/system/x0vncserver.service`: `ExecStart=x0vncserver -AlwaysShared -CompareFB 0 -display :0 -SecurityTypes None`, Environment=HOME=/root.
- AstroArch stock kwinrc has `[Compositing]` section with `OpenGLIsUnsafe=false` and no `Enabled=` key.
- AstroDMx package on the image: `astro_dmx` (desktop file /usr/share/applications/astrodmx_capture.desktop).
- Mac astap_cli -h first line: `ASTAP astrometric solver version CLI-2026.09.01`.
- The Mac dev box has only bash 3.2 and BSD tools: do NOT try to run pi scripts on the Mac beyond `bash -n`; docker exists at /opt/homebrew/bin/docker (daemon state unknown) — do not use it, the orchestrator handles Linux smoke tests.

## Robustness rules (bash, `set -euo pipefail`)
- NEVER `cmd | grep -q` / `| head` in a condition or `$(…)` under pipefail (SIGPIPE → false failure). Capture output into a variable first (`out=$(cmd 2>&1 || true)`), then test with `[[ … ]]` / here-string grep.
- Any `$(… pipeline …)` that may legitimately fail (timeout 124, jq parse error, blkid exit 2) MUST end in `|| true` and decide on the captured text.
- chrony sync test: regex `^Leap status *: Normal` on `chronyc -n tracking` output (multi-line; use `grep -E` on a here-string or bash `=~` with line handling).
- Reference ID line from chronyc: line starting `Reference ID`.
- Quote everything; arrays for argument lists.
- Scripts start `#!/usr/bin/env bash` + `set -euo pipefail`. Root scripts check `EUID` and exit 1 with "run with sudo".
- uv path: `UV=$(command -v uv || echo /home/astronaut/.local/bin/uv)`.
- mode 0755 for executables: `chmod 0755` after writing.
- No emojis. Keep scripts lean, comment only non-obvious decisions.
