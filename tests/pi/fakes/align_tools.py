"""Fake dragon-* alignment commands for the adp_align tests.

Each script is written with the running interpreter's shebang. A mode file next to a script changes
its behaviour (``slew_mode``, ``capture_mode``, ``align_mode``); the default is the happy path.
``slew_mode=frames`` runs only the A-frame wait of one cycle (for STOP while waiting for frames),
``slew_mode=refuse`` exits 2 with a refusal line.
The fake ``dragon-slew`` speaks the T4 app-mode protocol: it appends the ``--events`` ndjson records
and tails ``--control`` for ``{"cmd": "cycle"|"quit"}``.
"""
from __future__ import annotations

from pathlib import Path

from tests.pi.support import write_script

SLEW_SCRIPT = """
import json
import os
import sys
import time

args = sys.argv[1:]


def value(flag, default=None):
    if flag in args:
        i = args.index(flag)
        if i + 1 < len(args):
            return args[i + 1]
    return default


control = value("--control")
events = value("--events")
mode_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "slew_mode")
mode = "cycles"
if os.path.exists(mode_path):
    mode = open(mode_path).read().strip() or "cycles"

if mode == "refuse":
    print("refused: /tmp/slew-out exists; pass --label <new name>", file=sys.stderr, flush=True)
    sys.exit(2)


def emit(event, **fields):
    line = {"event": event, "t": "2026-11-08T00:00:00Z", "mono_s": time.monotonic()}
    line.update(fields)
    with open(events, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(line) + "\\n")


offset = 0
pending = b""


def commands():
    global offset, pending
    try:
        with open(control, "rb") as handle:
            if handle.seek(0, 2) < offset:
                offset, pending = 0, b""
            handle.seek(offset)
            chunk = handle.read()
            offset = handle.tell()
    except OSError:
        return []
    pending += chunk
    complete, _, pending = pending.rpartition(b"\\n")
    found = []
    for raw in complete.split(b"\\n"):
        if not raw.strip():
            continue
        try:
            found.append(json.loads(raw.decode("utf-8", "replace")))
        except ValueError:
            pass
    return found


cycle = 0
pos = 0.0
emit("waiting_cycle", cycle=1, position_deg=0.0)
while True:
    for message in commands():
        cmd = message.get("cmd") if isinstance(message, dict) else None
        if cmd == "quit":
            sys.exit(0)
        if cmd == "cycle":
            cycle += 1
            emit("waiting_frames", cycle=cycle, set="A", count=3, timeout_s=90)
            if mode == "frames":
                continue    # stay in the A-frame wait: the STOP-during-the-wait case
            emit("slewing", cycle=cycle, direction="west", deg=6.0)
            emit("settling", cycle=cycle, settle_s=5.0)
            emit("solving", cycle=cycle)
            before = pos
            pos = pos + 6.0
            record = {"cycle": cycle, "started_utc": "2026-11-08T00:00:00Z", "direction": "west",
                      "commanded_deg": 6.0, "presses": 1, "pos_before_deg": before, "pos_after_deg": pos,
                      "reading": {"pole_error_deg": 3.0 - 0.5 * cycle, "pole_sigma_deg": 0.1,
                                  "rate_ratio": 1.0},
                      "advice": {"status": "move", "move": None, "reason": "raise north 4 mm"},
                      "hint_after": None}
            emit("cycle_result", cycle=cycle, record=record)
            emit("waiting_cycle", cycle=cycle + 1, position_deg=pos)
    time.sleep(0.05)
"""

CAPTURE_SCRIPT = """
import json
import os
import sys

mode_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "capture_mode")
mode = "ok"
if os.path.exists(mode_path):
    mode = open(mode_path).read().strip() or "ok"
if mode == "refuse":
    print("refused: /tmp/capture exists", file=sys.stderr, flush=True)
    sys.exit(2)

obj = sys.argv[1]
burst = {"burst": 1, "object": obj, "frames": [{"name": "x__000001__00-00-01__data.fits"}], "failed": []}
print(json.dumps(burst), flush=True)
summary = {"tool": "dragon-capture", "status": "ok", "watch_dir": "/tmp/watch/" + obj, "bursts": 1,
           "frames_written": 1, "frames_failed": 0, "ledger": "/tmp/watch/" + obj + "/capture.ndjson"}
print(json.dumps(summary), flush=True)
sys.exit(0)
"""

WATCH_SCRIPT = """
import signal
import sys
import time

signal.signal(signal.SIGINT, lambda *_: sys.exit(0))
signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
print("watching", flush=True)
while True:
    time.sleep(0.05)
"""

ALIGN_SCRIPT = """
import json
import os
import sys
import time

mode_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "align_mode")
mode = "ok"
if os.path.exists(mode_path):
    mode = open(mode_path).read().strip() or "ok"
if mode == "refuse":
    print("refused: /tmp/align-out exists; pass --label <new name>", file=sys.stderr, flush=True)
    sys.exit(2)
if mode == "sleep":
    time.sleep(3.0)
print("correction a->b: altitude: raise north end 4 mm; azimuth: swing north end east 12 mm", flush=True)
sys.exit(0)
"""


def install(bin_dir: Path) -> None:
    """Write the four fake alignment commands next to each other."""
    write_script(bin_dir, "dragon-slew", SLEW_SCRIPT)
    write_script(bin_dir, "dragon-capture", CAPTURE_SCRIPT)
    write_script(bin_dir, "dragon-watch", WATCH_SCRIPT)
    write_script(bin_dir, "dragon-align", ALIGN_SCRIPT)


def set_mode(bin_dir: Path, tool: str, mode: str) -> None:
    (Path(bin_dir) / f"{tool}_mode").write_text(mode + "\n", encoding="utf-8")
