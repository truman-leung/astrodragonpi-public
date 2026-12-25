---
name: changing-pi-code
description: Use when editing provision.sh, a dragon-* command, a Python tool in pi/, the udev rules, the Ekos sequences or a Mac helper in AstroDragonPi, or when adding a new command or prompt.
---

# Changing Pi code

Read `docs/agents/conventions.md` first; it is short and binding. Read the file's own entry in
`docs/agents/files.md` if it has one.

## Easy to miss

- **New file in `pi/`:** list it in `REQUIRED_FILES`, and in `BIN_SCRIPTS`, `SHARE_PY` or
  `APP_MODULES`, or it never installs.
- **New command:** exit 2 for usage errors, a `--json` option, no prompt without a flag. List it
  in `README.md` step 9, `docs/ARCHITECTURE.md` §3.3 (with the count), and the JSON and `ADP_*` lists in
  `docs/agents/conventions.md` and `docs/agents/commands.md`. Mark it "unverified on the Pi" in `README.md`
  until it has run there.
- **New Python dependency:** warm it in `provision.sh` step 15, or it fails offline in the field.
- **Pipes:** no `cmd | grep -q` or `| head` in a condition or `$(…)`; pipefail turns SIGPIPE into a
  failure. Capture, then test.
- **Preflight:** a hardware-optional check may WARN, never FAIL.
- **Mac scripts:** macOS bash 3.2, so no `mapfile` or `${x,,}`.
- **Sequences:** changing an `.esq` changes what every future night captures;
  `tests/pi/test_sequences.py` pins the values.

## Try it on the Pi without installing

Run the copy in `~/astrodragonpi/` with `ADP_*` overrides pointing at scratch paths. The full list is in
`docs/agents/commands.md`.

## Finish

Tests (`running-adp-tests`), then `README.md` for any behaviour change, then `deploying-to-the-pi` if
the user wants it live.
