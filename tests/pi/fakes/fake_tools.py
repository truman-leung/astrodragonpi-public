"""Fake dragon-* commands for the app server tests.

Each script is written with the running interpreter's shebang, so the pinned uv Python is used.
Mode files live next to the script (``shutdown_mode``, ``settime_mode``, ``preflight_mode``).
"""
from __future__ import annotations

from pathlib import Path

from tests.pi.support import write_script

EXIT_SCRIPT = """
import sys
print("stdout line", flush=True)
print("stderr line", file=sys.stderr, flush=True)
sys.exit(int(sys.argv[1]))
"""

STUBBORN_SCRIPT = """
import signal
import sys
import time

mode = sys.argv[1] if len(sys.argv) > 1 else "term"
if mode == "term":
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
elif mode == "kill":
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
elif mode == "int":
    signal.signal(signal.SIGINT, lambda *_: sys.exit(130))
print("ready", flush=True)
while True:
    time.sleep(0.05)
"""

WAITS_SCRIPT = """
import sys
import time
from pathlib import Path

control = Path("control.txt")
print("waiting", flush=True)
deadline = time.time() + 30
seen_cycles = 0
while time.time() < deadline:
    if control.exists():
        text = control.read_text(encoding="utf-8")
        if "quit" in text:
            print("bye", flush=True)
            sys.exit(0)
        cycles = text.count("cycle")
        if cycles > seen_cycles:
            print(f"cycle {cycles}", flush=True)
            seen_cycles = cycles
    time.sleep(0.02)
sys.exit(1)
"""

SLOW_SCRIPT = """
import time
print("started", flush=True)
time.sleep(30)
"""

PRINTS_SCRIPT = """
import sys
for index in range(int(sys.argv[1])):
    print(f"line {index}", flush=True)
print("last line on stderr", file=sys.stderr, flush=True)
sys.exit(int(sys.argv[2]) if len(sys.argv) > 2 else 0)
"""

PREFLIGHT_SCRIPT = """
import json
import sys
from pathlib import Path

here = Path(__file__).with_name("preflight_mode")
mode = here.read_text(encoding="utf-8").strip() if here.exists() else "fail"
if mode == "pass":
    checks = [{"status": "PASS", "check": "clock", "detail": "synchronized, ntp"}]
    print("PASS  clock: synchronized, ntp")
    print(json.dumps({"checks": checks, "exit_code": 0}))
    sys.exit(0)
checks = [{"status": "FAIL", "check": "e4", "detail": "no /dev/onstep"},
          {"status": "PASS", "check": "clock", "detail": "synchronized, ntp"}]
print("FAIL  e4: no /dev/onstep")
print("PASS  clock: synchronized, ntp")
print(json.dumps({"checks": checks, "exit_code": 1}))
sys.exit(1)
"""

SHUTDOWN_SCRIPT = """
import json
import sys
from pathlib import Path

here = Path(__file__).with_name("shutdown_mode")
mode = here.read_text(encoding="utf-8").strip() if here.exists() else "refuse"
holders = [{"pid": 4242, "comm": "konsole"}]
if "--check" in sys.argv:
    print(json.dumps({"ssd_mounted": True, "holders": holders}))
    sys.exit(2)
if "--json" in sys.argv:
    if mode == "ok":
        print(json.dumps({"ssd_mounted": True, "holders": [], "powering_off": True}))
        sys.exit(0)
    if mode == "unmount":
        print(json.dumps({"ssd_mounted": True, "holders": [],
                          "error": "failed to unmount /Volumes/DragonSSD; not powering off"}))
        sys.exit(3)
    print(json.dumps({"ssd_mounted": True, "holders": holders}))
    print("close these apps first", file=sys.stderr)
    sys.exit(2)
print("usage: dragon-shutdown [--check] [--json]", file=sys.stderr)
sys.exit(2)
"""

SETTIME_SCRIPT = """
import os
import sys
import time
from pathlib import Path

here = Path(__file__).with_name("settime_mode")
mode = here.read_text(encoding="utf-8").strip() if here.exists() else "ok"
if mode == "refuse" or len(sys.argv) != 2:
    print("error: refusing to set the clock", file=sys.stderr)
    sys.exit(2)
epoch = int(sys.argv[1])
if epoch < 1767225600:
    print(f"error: {epoch} is before 2026-01-01; refusing to set the clock", file=sys.stderr)
    sys.exit(2)
# The real tool sets the system clock; this fake cannot. Record the time the clock would then read
# (never in the future), exactly what dragon-preflight/dragon-settime agree on after a sync.
epoch = min(epoch, int(time.time()))
field = Path(os.environ["ADP_FIELD_STATE"])
field.mkdir(parents=True, exist_ok=True)
set_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch))
(field / "timesync").write_text(
    f"boot_id={os.environ.get('ADP_BOOT_ID', '')}\\nepoch={epoch}\\nset_at={set_at}\\n",
    encoding="utf-8")
print(f"before: 1970-01-01T00:00:00Z")
print(f"after: {set_at}")
"""


def install(bin_dir: Path) -> None:
    """Write every standard fake next to each other (modes default to fail/refuse)."""
    write_script(bin_dir, "dragon-preflight", PREFLIGHT_SCRIPT)
    write_script(bin_dir, "dragon-shutdown", SHUTDOWN_SCRIPT)
    write_script(bin_dir, "dragon-settime", SETTIME_SCRIPT)


def job_scripts(directory: Path) -> dict[str, Path]:
    """Write the generic job scripts and return their paths."""
    return {
        "exit": write_script(directory, "exit.py", EXIT_SCRIPT),
        "stubborn": write_script(directory, "stubborn.py", STUBBORN_SCRIPT),
        "waits": write_script(directory, "waits.py", WAITS_SCRIPT),
        "slow": write_script(directory, "slow.py", SLOW_SCRIPT),
        "prints": write_script(directory, "prints.py", PRINTS_SCRIPT),
    }
