"""Fakes for the adp_whereami tests: dragon-whereami / dragon-capture scripts and the two sibling
feature modules (adp_ekos MCP pieces, adp_liveview_api pause/resume) that adp_whereami integrates
with. Everything here is a fake: the scripts solve by comparing the hint with a configured "truth";
the MCP client returns test-controlled dictionaries; the INDI read-back is stubbed by the tests."""
from __future__ import annotations

import json
import math
import os
import sys
import time
from pathlib import Path
from types import ModuleType

WHEREAMI_SCRIPT = r'''
import json
import math
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path


def sep(a_ra, a_dec, b_ra, b_dec):
    a1, d1 = math.radians(a_ra * 15.0), math.radians(a_dec)
    a2, d2 = math.radians(b_ra * 15.0), math.radians(b_dec)
    cos_sep = math.sin(d1) * math.sin(d2) + math.cos(d1) * math.cos(d2) * math.cos(a1 - a2)
    return math.degrees(math.acos(max(-1.0, min(1.0, cos_sep))))


def main():
    args = sys.argv[1:]
    config = json.loads(Path(os.environ["FAKE_WHEREAMI_CONFIG"]).read_text())
    log = os.environ.get("FAKE_WHEREAMI_LOG")
    name_check, label, blind, radius = None, "w", False, 30.0
    hint_ra = hint_dec = None
    frame = None
    index = 0
    while index < len(args):
        token = args[index]
        if token == "--name-check":
            name_check = args[index + 1]; index += 2
        elif token == "--hint-ra":
            hint_ra = float(args[index + 1]); index += 2
        elif token == "--hint-dec":
            hint_dec = float(args[index + 1]); index += 2
        elif token == "--radius-deg":
            radius = float(args[index + 1]); index += 2
        elif token == "--label":
            label = args[index + 1]; index += 2
        elif token == "--blind":
            blind = True; index += 1
        elif token.startswith("-"):
            index += 1
        else:
            frame = token; index += 1
    if config.get("refuse"):
        print("refused: fake whereami refusal", file=sys.stderr)
        return 2
    true_ra = float(config["true_ra_h"]); true_dec = float(config["true_dec_deg"])
    if blind:
        solved = bool(config.get("blind_solves", True))
    else:
        solved = hint_ra is not None and hint_dec is not None and \
            sep(hint_ra, hint_dec, true_ra, true_dec) <= radius
    record = {"tool": "whereami", "frame": frame, "name_check": name_check, "label": label,
              "blind": blind, "radius_deg": radius, "hint_ra": hint_ra, "hint_dec": hint_dec,
              "solved": solved, "at": time.time()}
    if log:
        with open(log, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record) + "\n")
    if solved and config.get("slow_s"):
        if log:
            Path(str(log) + ".solving").write_text("1", encoding="utf-8")
        time.sleep(float(config["slow_s"]))
    label_dir = Path(os.environ.get("ADP_VALIDATION") or ".") / (
        datetime.now().strftime("%Y-%m-%d") + "_whereami_" + label)
    label_dir.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    payload = {"tool": "dragon-whereami", "status": "ok" if solved else "fail",
               "reason": None if solved else "ASTAP: no solution (fake)",
               "ra_h": true_ra if solved else None, "dec_deg": true_dec if solved else None,
               "rotation_deg": 1.2 if solved else None,
               "scale_arcsec_px": 0.5 if solved else None,
               "solve_s": float(config.get("solve_s", 1.0)) if solved else None,
               "hint_source": "blind" if blind else "arguments",
               "frame": Path(frame).name if frame else None, "frame_path": frame,
               "frame_source": "argument", "solved_at": now if solved else None,
               "nearest": [], "target_offset": None}
    (label_dir / "whereami.json").write_text(json.dumps(payload), encoding="utf-8")
    if frame:
        print("frame: " + Path(frame).name)
    if solved:
        print("solved: RA %.5f h, Dec %+.4f deg" % (true_ra, true_dec))
    else:
        print("solve failed: ASTAP: no solution (fake)", file=sys.stderr)
    print(json.dumps(payload))
    return 0 if solved else 1


if __name__ == "__main__":
    sys.exit(main())
'''

CAPTURE_SCRIPT = r'''
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

args = sys.argv[1:]
config = json.loads(Path(os.environ["FAKE_WHEREAMI_CONFIG"]).read_text())
log = os.environ.get("FAKE_WHEREAMI_LOG")
object_name = args[0] if args else "whereami"
if config.get("capture_fail"):
    print("capture: fake failure", file=sys.stderr)
    sys.exit(1)
if config.get("capture_slow_s"):
    time.sleep(float(config["capture_slow_s"]))
root = Path(os.environ.get("ADP_CAPTURE_ROOT") or ".")
day = datetime.now().strftime("%Y-%m-%d")
stamp = datetime.now().strftime("%Hh%Mm%Ss")
object_dir = root / day / object_name
burst_dir = object_dir / stamp
burst_dir.mkdir(parents=True, exist_ok=True)
name = "%s__000001__%s__data.fits" % (object_name, datetime.now().strftime("%H-%M-%S"))
frame = burst_dir / name
frame.write_bytes(b"SIMPLE  =                    T" + b" " * (2880 - 30))
now = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
record = {"burst": stamp, "started_utc": now, "frames": [{"name": name}], "failed": [],
          "path": str(burst_dir), "ended_utc": now}
with open(object_dir / "capture.ndjson", "a", encoding="utf-8") as handle:
    handle.write(json.dumps(record) + "\n")
if log:
    with open(log, "a", encoding="utf-8") as handle:
        handle.write(json.dumps({"tool": "capture", "argv": args, "frame": str(frame)}) + "\n")
print("watch dir: " + str(object_dir))
print(json.dumps(record))
'''

def write_fake_tools(bin_dir: Path) -> dict:
    """Write the two fake dragon-* commands; returns their paths."""
    bin_dir = Path(bin_dir)
    bin_dir.mkdir(parents=True, exist_ok=True)
    whereami = bin_dir / "dragon-whereami"
    capture = bin_dir / "dragon-capture"
    whereami.write_text(f"#!{sys.executable}\n" + WHEREAMI_SCRIPT.lstrip(), encoding="utf-8")
    capture.write_text(f"#!{sys.executable}\n" + CAPTURE_SCRIPT.lstrip(), encoding="utf-8")
    whereami.chmod(0o755)
    capture.chmod(0o755)
    return {"whereami": whereami, "capture": capture}


def write_config(path: Path, **values) -> Path:
    """The fake tools' control file (true position, solve latency, failure modes)."""
    config = {"true_ra_h": 5.2917, "true_dec_deg": 45.943, "solve_s": 0.4, "blind_solves": True}
    config.update(values)
    Path(path).write_text(json.dumps(config), encoding="utf-8")
    return Path(path)


def read_log(path: Path) -> list:
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def write_ledger(object_dir: Path, *, bursts=1, interval_s=None, name="bench",
                 frame_age_s=5.0) -> Path:
    """An AstroDMx object tree with ``bursts`` finished bursts and their capture.ndjson ledger."""
    object_dir = Path(object_dir)
    object_dir.mkdir(parents=True, exist_ok=True)
    ledger = object_dir / "capture.ndjson"
    now = time.time()
    with open(ledger, "w", encoding="utf-8") as handle:
        for index in range(bursts):
            started = now - frame_age_s - (bursts - 1 - index) * (interval_s or 15.0)
            stamp = time.strftime("%Hh%Mm%Ss", time.localtime(started))
            burst_dir = object_dir / stamp
            burst_dir.mkdir(parents=True, exist_ok=True)
            frame = burst_dir / f"{name}__{index + 1:06d}__{time.strftime('%H-%M-%S', time.localtime(started))}__data.fits"
            frame.write_bytes(b"SIMPLE  =                    T" + b" " * (2880 - 30))
            os.utime(frame, (started, started))
            handle.write(json.dumps({
                "burst": stamp,
                "started_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(started)),
                "frames": [{"name": frame.name}], "failed": [],
                "path": str(burst_dir),
                "ended_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(started))}) + "\n")
    os.utime(ledger, (now, now))
    return ledger


def frame_file(directory: Path, name: str, *, age_s: float = 5.0) -> Path:
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_bytes(b"SIMPLE  =                    T" + b" " * (2880 - 30))
    stamp = time.time() - age_s
    os.utime(path, (stamp, stamp))
    return path


def fake_ekos_module() -> ModuleType:
    """A faithful miniature of the adp_ekos MCP pieces adp_whereami uses (never the real rig)."""
    module = ModuleType("adp_ekos")
    module.mcp = {}
    module.calls = []
    module.sync_state = {"apply": True, "ra_error_h": 0.0}   # the readback's offset after a sync
    module.capture_dir_value = None
    module.indi_state = {"reachable": True, "ra_h": None, "dec_deg": None}

    class McpError(RuntimeError):
        pass

    module.McpError = McpError

    def mcp_call(tool, args=None, *, full=False):
        module.calls.append({"tool": tool, "args": dict(args or {}), "full": full})
        if tool == "mount_coords":
            return dict(module.mcp.get("mount_coords") or {})
        return dict(module.mcp.get(tool) or {"success": True})

    def _close(a_ra, a_dec, b_ra, b_dec, tolerance):
        if a_ra is None or a_dec is None:
            return False
        a1, d1 = math.radians(a_ra * 15.0), math.radians(a_dec)
        a2, d2 = math.radians(b_ra * 15.0), math.radians(b_dec)
        cos_sep = math.sin(d1) * math.sin(d2) + math.cos(d1) * math.cos(d2) * math.cos(a1 - a2)
        return math.degrees(math.acos(max(-1.0, min(1.0, cos_sep)))) <= tolerance

    def mount_sync_verify(app, ra_h, dec_deg, *, tolerance_deg=0.1, timeout=10.0):
        started = time.monotonic()
        mcp_call("mount_sync", {"ra": ra_h, "dec": dec_deg}, full=True)
        if module.sync_state.get("apply"):
            module.mcp["mount_coords"] = {"ra": ra_h, "dec": dec_deg}
            module.indi_state.update({"ra_h": ra_h + module.sync_state["ra_error_h"],
                                      "dec_deg": dec_deg})
        attempts = 0
        while True:
            attempts += 1
            mcp = dict(module.mcp.get("mount_coords") or {})
            view = app.indi.mount_view() or {}
            indi = {"ra_h": view.get("ra_h"), "dec_deg": view.get("dec_deg")}
            if _close(mcp.get("ra"), mcp.get("dec"), ra_h, dec_deg, tolerance_deg) and \
               _close(indi.get("ra_h"), indi.get("dec_deg"), ra_h, dec_deg, tolerance_deg):
                return {"success": True, "mcp": mcp, "indi": indi,
                        "detail": "mount_coords and EQUATORIAL_EOD_COORD read back within "
                                  f"{tolerance_deg:g} deg", "attempts": attempts}
            if time.monotonic() - started > timeout:
                return {"success": False, "mcp": mcp or None, "indi": indi,
                        "detail": "the mount did not take the sync", "attempts": attempts}
            time.sleep(0.05)

    def capture_dir(app=None):
        return module.capture_dir_value

    def catalog_search(query):
        module.calls.append({"tool": "catalog_search", "args": {"query": query}})
        return module.mcp.get("catalog_search")

    module.mcp_call = mcp_call
    module.mount_sync_verify = mount_sync_verify
    module.capture_dir = capture_dir
    module.catalog_search = catalog_search
    return module


def fake_liveview_module() -> ModuleType:
    """The adp_liveview_api surface adp_whereami calls (active/pause/resume)."""
    module = ModuleType("adp_liveview_api")
    module.state = {"active": False, "paused": False, "pause_calls": 0, "resume_calls": 0,
                    "events": [], "reason": None}

    def active(app):
        return bool(module.state["active"])

    def pause(app):
        module.state["pause_calls"] += 1
        module.state["events"].append("pause")
        module.state["holder_at_pause"] = app.locks.holder("camera")
        was = bool(module.state["active"])
        module.state["paused"] = was
        module.state["active"] = False
        return {"was_active": was, "paused": was, "reason": module.state["reason"]}

    def resume(app):
        module.state["resume_calls"] += 1
        module.state["events"].append("resume")
        module.state["holder_at_resume"] = app.locks.holder("camera")
        if not module.state["paused"]:
            return {"resumed": False, "reason": "no live-view session"}
        module.state["paused"] = False
        module.state["active"] = True
        return {"resumed": True, "reason": None}

    module.active = active
    module.pause = pause
    module.resume = resume
    return module


def install(module: ModuleType) -> ModuleType:
    sys.modules[module.__name__] = module
    return module


def uninstall(name: str) -> None:
    sys.modules.pop(name, None)
