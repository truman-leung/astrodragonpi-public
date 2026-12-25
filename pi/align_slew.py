#!/usr/bin/env python3
"""Semi-automated slew polar alignment: AstroDMx keeps capturing while the platform is slewed.

The watch folder is the AstroDMx object folder (any layout; frames found by rglob of the original
names). AstroDMx timelapse settings for slew mode: 1 s frames, 3 frames per burst, one burst every
15 s (each burst gets its own folder, which the solver needs: see folder_quiet), tracking on,
platform reset near the START (east) end of its marks. Each cycle waits for A frames, slews the
platform by --slew-deg with the INDI LX200 OnStep motion elements, waits for B frames, solves both
sets and prints the base correction (one full polar_watch move, no half steps). Directions alternate
west/east starting with --first; the position estimate (0 at the session start, reset to the START
end) refuses moves that would leave [0, travel-deg - 1.0] deg.

Usage: python align_slew.py --watch DIR --output DIR [--hint-ra H --hint-dec D] [--slew-deg 6]
       [--first west|east] [--frames 3] [--settle-s 5] [--site-lat X --site-lon Y --site-height Z]
       [--mount "LX200 OnStep"] [--rate-element 6] [--geometry-file PATH] [--travel-deg 17.8]
       [--travel-cam | --no-travel-cam] [--mm-per-deg 7]
       [--app --control FILE [--events FILE]]

App mode (the web app drives this tool): --app skips the y/N within-marks confirmation (the app
confirms) and never reads stdin; --control FILE replaces the Enter/q prompts with an ndjson file the
app appends to ({"cmd":"cycle"} runs one cycle, {"cmd":"quit"} stops). --events FILE appends one
ndjson state event per step (waiting_cycle, waiting_frames with set A|B, slewing, settling, solving,
cycle_result with the cycles.ndjson record, abort with the reason), each with `t` (UTC ISO) and
`mono_s` (CLOCK_BOOTTIME), so the app can follow the job without parsing the console. Without these
flags the terminal behaviour is unchanged.

The travel camera is an optional ALPHA check, on by default once
~/.config/astrodragonpi/travel_calibration.json exists: `dragon-travel where --json` is read before each
slew (refusing the slew when the platform is off its marks or nearly out of room in the slew
direction) and again after it (measured mm before/after and the observed mm/deg land in
cycles.ndjson). A camera failure only warns, so alignment never blocks on it.

Output goes to the new --output directory (the dragon-slew wrapper creates it empty and tees
console.txt). Raw frames are never modified; every ASTAP run uses a copy under output/solves/.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

ANALYSIS = os.environ.get("ADP_ANALYSIS", "/home/astronaut/astrodragonpi-toolkit/current/stars/2026-10-06/analysis")
sys.path.insert(0, ANALYSIS)
try:
    import tracking_platesolve as tp
    import tracking_polarwatch as pw
except ImportError as exc:  # name the mount problem instead of a bare traceback
    sys.exit(f"error: toolkit import failed ({exc}): is the analysis directory present at {ANALYSIS}?")

DEFAULT_SLEW_DEG = 6.0            # platform rotation per cycle; 6-8 deg is the recommended slew-pair range
DEFAULT_SETTLE_S = 5.0            # seconds a frame must be older than t0/t_stop to count as fresh
DEFAULT_MOUNT = "LX200 OnStep"    # INDI telescope device (OnStep driver)
DEFAULT_RATE_ELEMENT = "6"        # TELESCOPE_SLEW_RATE element "6" sends :R6# = 20x
WORKING_MARGIN_DEG = 1.0          # keep the estimated platform position inside [0, travel - this]
WAIT_FRAMES_TIMEOUT_S = 120.0     # per frame set
MOTION_POLL_S = 0.5               # RA poll while a motion element is On
MOTION_PRESS_MAX_S = 9.0          # one press is cut at 9 s (the controller cuts at 10 s)
MOTION_PAUSE_S = 1.0              # between presses
MOTION_AFTER_STOP_S = 1.0         # t_stop = the final Off + this
MOTION_MIN_DEG = 0.1              # a first press below this means the mount never moved
INDI_GET_TIMEOUT_S = 3.0          # indi_getprop -t
INDI_POLL_TIMEOUT_S = 1.0         # indi_getprop -t while polling RA
INDI_SET_TIMEOUT_S = 5.0          # indi_setprop subprocess timeout
INDI_STOP_TIMEOUT_S = 3.0         # the always-Off sends; short so Ctrl-C stays snappy
CONSOLE_NAME = "console.txt"      # the wrapper's tee file is allowed inside an otherwise fresh output dir
CONTROL_POLL_S = 0.5              # --control ndjson file poll interval in app mode
TRAVEL_CAM_CMD = "dragon-travel"  # installed wrapper around pi/travel_cam.py
TRAVEL_CAM_TIMEOUT_S = 30.0       # one `where --json`: capture + ArUco detection over the ribbon
TRAVEL_CAM_MARGIN_MM = 5.0        # extra room (mm) kept in the slew direction on top of the computed need
DEFAULT_MM_PER_DEG = 7.0          # INFERENCE from the C4 lever notes (130 mm of travel over ~17.8 deg);
                                  # the travel camera hook is the only thing that measures it for real


class IndiError(RuntimeError):
    """An indi_getprop/indi_setprop CLI call failed."""


class SlewAbort(RuntimeError):
    """A handled cycle abort; ``moved_deg`` is the measured movement (0 if none, None if unknown)."""

    def __init__(self, message, moved_deg=None):
        super().__init__(message)
        self.moved_deg = moved_deg


# --- travel camera (alpha hook; a check, never a dependency) -------------------------------------------

class TravelCamError(RuntimeError):
    """`dragon-travel where --json` could not be run or did not answer with a reading."""


def travel_cal_path():
    """Calibration file the travel camera reads (same default as pi/travel_cam.py)."""
    configured = os.environ.get("ADP_TRAVEL_CAL", "").strip()
    return Path(configured) if configured else Path.home() / ".config" / "astrodragonpi" / "travel_calibration.json"


def travel_where():
    """One `dragon-travel where --json` reading as a dict.

    Exit 0 is a reading inside the platform's marked range; exit 3 is a reading outside it (still a
    reading: the status decides). Anything else, no JSON, or no answer within the timeout raises.
    """
    try:
        completed = subprocess.run([TRAVEL_CAM_CMD, "where", "--json"], stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                   errors="replace", timeout=TRAVEL_CAM_TIMEOUT_S)
    except FileNotFoundError as exc:
        raise TravelCamError(f"{TRAVEL_CAM_CMD}: not found on PATH") from exc
    except subprocess.TimeoutExpired as exc:
        raise TravelCamError(f"{TRAVEL_CAM_CMD} where: no answer within {TRAVEL_CAM_TIMEOUT_S:g} s") from exc
    lines = [line for line in completed.stdout.splitlines() if line.strip()]
    try:
        reading = json.loads(lines[-1]) if lines else None
    except ValueError:
        reading = None
    if not isinstance(reading, dict) or "status" not in reading:
        detail = (completed.stderr.strip() or completed.stdout.strip())[-200:]
        raise TravelCamError(f"{TRAVEL_CAM_CMD} where: exit {completed.returncode}: {detail or 'no output'}")
    return reading


class TravelCamera:
    """Platform positions from the Pi camera, read around each slew.

    The camera never blocks a cycle: any camera failure prints a warning and the cycle continues with
    the existing position estimate. A *refusal* (platform outside the marked range, or not enough room
    left in the slew direction) raises SlewAbort with moved_deg=0.0, which leaves the estimate alone.
    """

    def __init__(self, mm_per_deg, margin_mm=TRAVEL_CAM_MARGIN_MM):
        self.mm_per_deg = float(mm_per_deg)
        self.margin_mm = float(margin_mm)

    @staticmethod
    def enabled(explicit):
        """--travel-cam/--no-travel-cam, else on only when the calibration file exists."""
        if explicit is not None:
            return bool(explicit)
        return travel_cal_path().is_file()

    def describe(self):
        return (f"{travel_cal_path()} (slew room assumes {self.mm_per_deg:g} mm/deg, an inference from "
                f"the C4 lever notes, + {self.margin_mm:g} mm margin)")

    def refusal(self, reading, direction, slew_deg):
        """Why the coming slew is refused, else None."""
        status = str(reading.get("status", ""))
        position_mm, travel_mm = reading.get("position_mm"), reading.get("travel_mm")
        if status in ("before_start", "past_end"):
            return (f"travel camera: the platform is {status.replace('_', ' ')} at {position_mm} mm of "
                    f"{travel_mm} mm: reset the platform to the START (east) end of its marks and rerun")
        if not isinstance(position_mm, (int, float)) or not isinstance(travel_mm, (int, float)):
            return f"travel camera: no usable position in {reading!r}"
        room = travel_mm - position_mm if direction == "west" else position_mm
        needed = slew_deg * self.mm_per_deg + self.margin_mm
        if room < needed:
            return (f"travel camera: {room:.1f} mm of room left {direction} (at {position_mm} mm of "
                    f"{travel_mm} mm), but a {slew_deg:.2f} deg slew needs {needed:.1f} mm "
                    f"({self.mm_per_deg:g} mm/deg + {self.margin_mm:g} mm): reset the platform to the "
                    "START (east) end of its marks and rerun")
        return None

    def probe(self, direction, slew_deg):
        """Pre-slew reading; None (with a warning) when the camera failed, SlewAbort when refused."""
        try:
            reading = travel_where()
        except TravelCamError as exc:
            print(f"  travel camera: {exc}; using the position estimate")
            return None
        refusal = self.refusal(reading, direction, slew_deg)
        if refusal is not None:
            raise SlewAbort(refusal, moved_deg=0.0)
        print(f"  travel camera: {reading.get('position_mm')} mm of {reading.get('travel_mm')} mm "
              f"({reading.get('percent')} %), off-axis {reading.get('off_axis_mm')} mm")
        return reading

    def sample(self):
        """Post-slew reading; None (with a warning) when the camera failed."""
        try:
            return travel_where()
        except TravelCamError as exc:
            print(f"  travel camera: {exc}")
            return None

    def record(self, before, after, commanded_deg):
        """The cycles.ndjson block, or None when both readings failed."""
        if before is None and after is None:
            return None
        block = {"mm_per_deg_assumed": self.mm_per_deg, "margin_mm": self.margin_mm,
                 "before": before, "after": after, "observed_mm_per_deg": None}
        if before is not None and after is not None and commanded_deg > 0.0:
            start_mm, end_mm = before.get("position_mm"), after.get("position_mm")
            if isinstance(start_mm, (int, float)) and isinstance(end_mm, (int, float)):
                block["observed_mm_per_deg"] = abs(end_mm - start_mm) / commanded_deg
        return block


# --- INDI (one call path: host/port flags, subprocess timeout, rc check, `=value` parsing) -------------

def _indi_run(tool, arguments, *, timeout):
    """Run one INDI CLI call against $ADP_INDI_HOST:$ADP_INDI_PORT (default localhost:7624)."""
    command = [tool, "-h", os.environ.get("ADP_INDI_HOST", "localhost"),
               "-p", os.environ.get("ADP_INDI_PORT", "7624"), *arguments]
    try:
        completed = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, text=True, errors="replace", timeout=timeout)
    except FileNotFoundError as exc:
        raise IndiError(f"{tool}: not found on PATH") from exc
    except subprocess.TimeoutExpired as exc:
        raise IndiError(f"{tool}: no answer within {timeout:g} s") from exc
    if completed.returncode != 0:
        detail = (completed.stderr.strip() or completed.stdout.strip())[-300:]
        raise IndiError(f"{tool} {' '.join(arguments)}: exit code {completed.returncode}"
                        + (f": {detail}" if detail else ""))
    return completed.stdout


def indi_get(prop, *, timeout=INDI_GET_TIMEOUT_S):
    """Current value of an INDI property element (waits up to ``timeout`` seconds)."""
    text = _indi_run("indi_getprop", ["-t", f"{timeout:g}", "-1", prop], timeout=timeout + 2.0)
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        raise IndiError(f"indi_getprop {prop}: empty answer (device or property missing?)")
    return lines[-1].split("=", 1)[1].strip() if "=" in lines[-1] else lines[-1]


def indi_set(prop_value, *, timeout=INDI_SET_TIMEOUT_S):
    """Set an INDI property element (`dev.prop.elem=On`)."""
    _indi_run("indi_setprop", [prop_value], timeout=timeout)


def read_ra_hours(mount):
    """Controller RA in hours (EQUATORIAL_EOD_COORD.RA)."""
    text = indi_get(f"{mount}.EQUATORIAL_EOD_COORD.RA", timeout=INDI_POLL_TIMEOUT_S)
    try:
        return float(text)
    except ValueError as exc:
        raise IndiError(f"{mount} RA: not a number: {text!r}") from exc


def stop_motion(mount, *, quiet=False):
    """Both motion elements Off (always sent at cycle/run exit, Ctrl-C included); never raises."""
    for word in ("WEST", "EAST"):
        try:
            indi_set(f"{mount}.TELESCOPE_MOTION_WE.MOTION_{word}=Off", timeout=INDI_STOP_TIMEOUT_S)
        except IndiError as exc:
            if not quiet:
                print(f"warning: {exc}", file=sys.stderr)


def check_preconditions(mount):
    """Exit 1 with a clear message when the INDI side is not ready."""
    missing = [name for name in ("indi_getprop", "indi_setprop") if shutil.which(name) is None]
    if missing:
        sys.exit(f"error: {' and '.join(missing)} not found on PATH (the INDI client tools come with "
                 "libindi; install them or run this on the Pi)")
    try:
        float(indi_get(f"{mount}.EQUATORIAL_EOD_COORD.RA"))
    except (IndiError, ValueError) as exc:
        sys.exit(f"error: {mount} is not reachable by INDI: {exc}; is indiserver/Ekos running and the "
                 "mount connected?")
    try:
        tracking = indi_get(f"{mount}.TELESCOPE_TRACK_STATE.TRACK_ON")
    except IndiError as exc:
        sys.exit(f"error: {mount} tracking state is unreadable: {exc}")
    if tracking.strip().lower() != "on":
        sys.exit(f"error: tracking is '{tracking}' on {mount}: tap Start Ekos (it connects the mount "
                 "and turns tracking on), or turn tracking on in the INDI panel")


# --- frames, solving, position -------------------------------------------------------------------------

def folder_quiet(folder, now, quiet_s=pw.BURST_QUIET_S):
    """True when nothing in ``folder`` changed for ``quiet_s``.

    tp.solve_frame refuses a frame whose directory gains an entry during the solve, so only frames
    from finished AstroDMx bursts (one subfolder per timelapse burst) are used.
    """
    try:
        newest = max(child.stat().st_mtime for child in Path(folder).iterdir())
    except (OSError, ValueError):
        return False
    return now - newest >= quiet_s


def wait_frames(watch_dir, count, start_unix, *, newest, timeout_s=WAIT_FRAMES_TIMEOUT_S, poll_s=1.0):
    """Wait for ``count`` complete original frames whose DATE-OBS start is at or after ``start_unix``.

    Returns [(start_unix, path), ...] (the newest ``count`` when ``newest`` else the first ones), or
    None on timeout. Unfinished files, frames in a burst folder still being written, and non-original
    names (AppleDouble ``._`` included) never count.
    """
    watch_dir = Path(watch_dir)
    deadline = time.time() + timeout_s
    while True:
        now = time.time()
        found = []
        for path in sorted(watch_dir.rglob("*")):
            if not path.is_file() or path.name.startswith(tp._APPLEDOUBLE_PREFIX):
                continue
            if not tp.is_original_frame_name(path.name):
                continue
            try:
                if path.stat().st_mtime < start_unix:
                    continue
                frame_start = tp.parse_iso_utc(tp.frame_metadata(path)["date_obs"], path.name)
            except (OSError, ValueError):
                continue
            if frame_start >= start_unix and pw.frame_ready(path, now) and folder_quiet(path.parent, now):
                found.append((frame_start, str(path)))
        found.sort()
        if len(found) >= count:
            return found[-count:] if newest else found[:count]
        if now >= deadline:
            return None
        time.sleep(poll_s)


def make_burst(burst_id, picked):
    """solve_burst input for a picked frame set (same shape as pw.discover_bursts output)."""
    frames = [str(path) for _, path in picked]
    return {"id": burst_id, "frames": frames,
            "first_time_unix": tp.frame_metadata(Path(frames[0]))["time_unix"]}


def safe_label(text):
    return re.sub(r"[^A-Za-z0-9_.-]+", "-", str(text))


def make_solver(output):
    """Solver closure like polar_watch.make_solver: copies under output/solves/<burst id>, raw untouched."""
    def solver_for(burst_id):
        destination = output / "solves" / safe_label(burst_id)

        def solve(meta, hint):
            return tp.solve_frame(meta, destination, hint_ra_hours=hint[0] if hint else None,
                                  hint_dec_deg=hint[1] if hint else None, blind=hint is None,
                                  label=safe_label(burst_id))
        return solve
    return solver_for


def ra_delta_deg(ra_hours, ra_start_hours):
    """|ΔRA| in degrees from the controller RA (hours), with the 24 h wrap handled."""
    delta = (float(ra_hours) - float(ra_start_hours)) % 24.0
    if delta > 12.0:
        delta -= 24.0
    return abs(delta) * 15.0


def flip(direction):
    return "east" if direction == "west" else "west"


def slew_move(mount, direction, slew_deg, rate_element):
    """One full slew: slew-rate element, 9 s presses with RA polling, both Off on every exit path."""
    motion = f"{mount}.TELESCOPE_MOTION_WE.MOTION_{direction.upper()}"
    try:
        indi_set(f"{mount}.TELESCOPE_SLEW_RATE.{rate_element}=On")
        ra_start = read_ra_hours(mount)
    except IndiError as exc:
        raise SlewAbort(f"could not start the slew: {exc}", moved_deg=0.0) from exc
    t_start = time.time()
    max_presses = math.ceil(slew_deg / 0.5) + 2
    presses, moved, ra_now = 0, 0.0, ra_start
    try:
        while moved < slew_deg:
            if presses >= max_presses:
                raise SlewAbort(f"the platform reached only {moved:.2f} deg in {presses} presses (asked for "
                                f"{slew_deg:.2f} deg): check the slew-rate element and the OnStep guide rate",
                                moved_deg=moved)
            presses += 1
            indi_set(f"{motion}=On")
            try:
                deadline = time.time() + MOTION_PRESS_MAX_S
                while True:
                    time.sleep(MOTION_POLL_S)
                    ra_now = read_ra_hours(mount)
                    moved = ra_delta_deg(ra_now, ra_start)
                    # C9: an external STOP (or OnStep's own 10 s cut) sets the element Off while we
                    # believe it is pressing; never press again after that.
                    try:
                        state = indi_get(f"{motion}")
                    except IndiError:
                        state = "On"
                    if state.strip().lower() != "on":
                        raise SlewAbort("the press was stopped externally (MOTION seen Off): "
                                        "the cycle aborted; do not press again", moved_deg=moved)
                    if moved >= slew_deg or time.time() >= deadline:
                        break
            finally:
                # An Off that fails while an interrupt is unwinding must not replace the
                # KeyboardInterrupt: keep the exit 130 path. The outer stop_motion() still sends
                # both elements Off, so both attempts happen either way.
                in_flight = sys.exc_info()[0] is not None
                try:
                    indi_set(f"{motion}=Off")
                except IndiError:
                    if in_flight:
                        pass
                    else:
                        raise
            if presses == 1 and moved < MOTION_MIN_DEG:
                raise SlewAbort("the mount did not move: tap Reconnect mount on the Mount screen "
                                "(or reconnect LX200 OnStep in the INDI panel) -- a stale session "
                                "after an E4 power cycle?", moved_deg=0.0)
            time.sleep(MOTION_PAUSE_S)
    finally:
        stop_motion(mount)
    time.sleep(MOTION_AFTER_STOP_S)
    t_stop = time.time()
    return {"presses": presses, "commanded_deg": moved, "ra_start_hours": ra_start, "ra_end_hours": ra_now,
            "t_start": t_start, "t_stop": t_stop, "t_mid": 0.5 * (t_start + t_stop)}


def report_cycle(cycle_n, direction, commanded_deg, reading, advice, breaks):
    """One status block per cycle (advice texts verbatim)."""
    header = f"cycle {cycle_n} ({direction} {commanded_deg:.2f} deg"
    if reading is None:
        if breaks:
            print(f"{header}): no reading: {breaks[-1]['reason']}")
        else:
            print(f"{header}): no reading: fewer than one good frame in A or B")
        return
    print(f"{header}, theta {reading['theta_deg']:.2f} deg): pole error {reading['pole_error_deg']:.2f} "
          f"+/- {reading['pole_sigma_deg']:.2f} deg (alt {reading['alt_error_deg']:+.2f}, "
          f"heading {reading['az_error_angle_deg_west']:+.2f})")
    if advice["status"] == "move":
        # The toolkit's heading text already carries the degree figure (and the turn direction), so the
        # block prints the advice verbatim.
        texts = [advice["move"][key]["text"] for key in ("heading", "tilt")]
        print("  MOVE: " + "; ".join(texts))
    else:
        print(f"  {advice['status'].upper()}: {advice['reason']}")


def run_cycle(*, cycle_n, watch_dir, solver_for, site, geometry, hint, mount, direction, slew_deg,
              rate_element, frames_n, settle_s, travel_cam=None, events=None):
    """One A-slew-B cycle; returns {"signed_move": None|float, "record": None|dict, "hint": hint}."""
    events = events or EventLog()
    started = time.time()
    burst_a_id, burst_b_id = f"cycle-{cycle_n:02d}-A", f"cycle-{cycle_n:02d}-B"
    print(f"cycle {cycle_n}: {direction} {slew_deg:.2f} deg; waiting for {frames_n} fresh A frames ...")
    events.emit("waiting_frames", cycle=cycle_n, set="A", count=frames_n, timeout_s=WAIT_FRAMES_TIMEOUT_S)
    picked_a = wait_frames(watch_dir, frames_n, time.time() + settle_s, newest=True)
    if picked_a is None:
        print(f"no fresh AstroDMx frames: is the timelapse (3 x 1 s per burst, every 15 s) running into {watch_dir}?")
        events.emit("abort", cycle=cycle_n, reason=(
            f"no fresh A frames within {WAIT_FRAMES_TIMEOUT_S:g} s: is the timelapse (3 x 1 s per burst, "
            f"every 15 s) running into {watch_dir}?"))
        return {"signed_move": None, "record": None, "hint": hint}
    print(f"  A: {', '.join(Path(path).name for _, path in picked_a)}")
    travel_before = travel_cam.probe(direction, slew_deg) if travel_cam is not None else None
    print(f"  slewing {direction} ...")
    events.emit("slewing", cycle=cycle_n, direction=direction, deg=slew_deg)
    motion = slew_move(mount, direction, slew_deg, rate_element)
    signed = (1.0 if direction == "west" else -1.0) * motion["commanded_deg"]
    print(f"  commanded {motion['commanded_deg']:.2f} deg in {motion['presses']} press(es) "
          f"(RA {motion['ra_start_hours']:.4f} -> {motion['ra_end_hours']:.4f} h)")
    travel_block = None
    if travel_cam is not None:
        travel_block = travel_cam.record(travel_before, travel_cam.sample(), motion["commanded_deg"])
        if travel_block is not None and travel_block["observed_mm_per_deg"] is not None:
            print(f"  travel camera: {travel_block['before']['position_mm']} -> "
                  f"{travel_block['after']['position_mm']} mm = {travel_block['observed_mm_per_deg']:.1f} "
                  f"mm/deg (assumed {travel_cam.mm_per_deg:g})")
    events.emit("settling", cycle=cycle_n, settle_s=settle_s)
    picked_b = wait_frames(watch_dir, frames_n, motion["t_stop"] + settle_s, newest=False)
    if picked_b is None:
        print(f"no fresh AstroDMx frames: is the timelapse (3 x 1 s per burst, every 15 s) running into {watch_dir}?")
        events.emit("abort", cycle=cycle_n, reason=(
            f"no fresh B frames within {WAIT_FRAMES_TIMEOUT_S:g} s after the slew: is the timelapse "
            f"(3 x 1 s per burst, every 15 s) running into {watch_dir}?"))
        return {"signed_move": signed, "record": None, "hint": hint}
    print(f"  B: {', '.join(Path(path).name for _, path in picked_b)}")
    burst_a = make_burst(burst_a_id, picked_a)
    burst_b = make_burst(burst_b_id, picked_b)
    events.emit("solving", cycle=cycle_n)
    solved_a, hint = pw.solve_burst(burst_a, solver_for(burst_a_id), max_frames=frames_n, hint=hint)
    solved_b, hint = pw.solve_burst(burst_b, solver_for(burst_b_id), max_frames=frames_n, hint=hint)
    for burst_id, solved in ((burst_a_id, solved_a), (burst_b_id, solved_b)):
        for failure in solved["failed"]:
            print(f"  {burst_id}: {failure['frame']} not used: {failure['reason'][:160]}")
    # The slew mark between A and B switches the pair to the platform-rotation check; the measured
    # rotation-vs-sidereal value is recorded, but never used for the advice (it is slew + tracking).
    try:
        reading_result = pw.latest_reading([solved_a, solved_b], site=site,
                                           slew_marks_unix=[motion["t_mid"]], geometry=geometry)
        reading, advice, breaks = reading_result["reading"], reading_result["advice"], reading_result["breaks"]
    except ValueError as exc:
        # e.g. "degenerate rotation axis (zero-length)": A and B show the same attitude, so the platform
        # did not turn (clutch slip, stale INDI session, wrong frames). A no-reading cycle, not a crash.
        reading, breaks = None, [{"after": solved_a["id"], "before": solved_b["id"],
                                  "reason": f"analysis failed: {exc}; check that the platform really moved"}]
        advice = {"status": "unavailable", "reason": breaks[0]["reason"], "move": None}
    report_cycle(cycle_n, direction, motion["commanded_deg"], reading, advice, breaks)
    record = {
        "cycle": cycle_n,
        "started_utc": tp.iso_utc(started),
        "direction": direction,
        "slew_requested_deg": slew_deg,
        "commanded_deg": motion["commanded_deg"],
        "presses": motion["presses"],
        "ra_start_hours": motion["ra_start_hours"],
        "ra_end_hours": motion["ra_end_hours"],
        "motion_start_utc": tp.iso_utc(motion["t_start"]),
        "motion_stop_utc": tp.iso_utc(motion["t_stop"]),
        "slew_mark_utc": tp.iso_utc(motion["t_mid"]),
        "burst_ids": {"a": burst_a_id, "b": burst_b_id},
        "frames": {
            "a": {"names": [Path(path).name for _, path in picked_a], "first_utc": tp.iso_utc(picked_a[0][0]),
                  "last_utc": tp.iso_utc(picked_a[-1][0])},
            "b": {"names": [Path(path).name for _, path in picked_b], "first_utc": tp.iso_utc(picked_b[0][0]),
                  "last_utc": tp.iso_utc(picked_b[-1][0])},
        },
        "solved": {"a": [{"frame": good["frame"], "time_utc": good["time_utc"], "stars": good["stars"],
                          "scale_arcsec_px": good["scale_arcsec_px"]} for good in solved_a["good"]],
                   "b": [{"frame": good["frame"], "time_utc": good["time_utc"], "stars": good["stars"],
                          "scale_arcsec_px": good["scale_arcsec_px"]} for good in solved_b["good"]]},
        "failed": {"a": solved_a["failed"], "b": solved_b["failed"]},
        "reading": reading,
        "advice": advice,
        "breaks": breaks,
        "rotation_vs_sidereal": reading["rate_ratio"] if reading is not None else None,
        "hint_after": [hint[0], hint[1]] if hint is not None else None,
        "travel_cam": travel_block,
    }
    return {"signed_move": signed, "record": record, "hint": hint}


def write_json(path, data):
    Path(path).write_text(json.dumps(data, indent=1, default=str) + "\n", encoding="utf-8")


def write_cycle(output, record):
    """Append the cycle record to cycles.ndjson and refresh latest.json."""
    with (output / "cycles.ndjson").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, default=str) + "\n")
    write_json(output / "latest.json", record)


# --- interactive loop ------------------------------------------------------------------------------------

def mono_s():
    """CLOCK_BOOTTIME seconds (the app's clock-sync-safe clock); monotonic where that clock is missing."""
    try:
        return time.clock_gettime(time.CLOCK_BOOTTIME)
    except (AttributeError, OSError, ValueError):
        return time.monotonic()


class EventLog:
    """Append-only ndjson state events for the app (--events); a no-op when the flag is absent.

    Every line is ``{"event": ..., "t": <UTC ISO>, "mono_s": <CLOCK_BOOTTIME>}`` plus the event's own
    fields, written and closed per event (a new file is created, an existing one is appended to). A
    write failure warns once and never aborts a cycle: motion safety does not depend on the app.
    """

    def __init__(self, path=None):
        self.path = Path(path) if path is not None else None
        self.warned = False

    def emit(self, event, **fields):
        if self.path is None:
            return
        line = {"event": event, "t": tp.iso_utc(time.time()), "mono_s": round(mono_s(), 3)}
        line.update(fields)
        try:
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(line, default=str) + "\n")
        except OSError as exc:
            if not self.warned:
                self.warned = True
                print(f"warning: cannot append {self.path}: {exc}", file=sys.stderr)


class ControlReader:
    """Tails the app's ndjson control file (``{"cmd": "cycle"|"quit"}``) in app mode.

    Only complete lines are consumed, from a remembered byte offset, so a command is never repeated
    or half-read; a missing file is tolerated (the app may create it after the job starts) and a
    rotated/truncated file restarts from the top. Unknown lines are reported and skipped.
    """

    def __init__(self, path, poll_s=CONTROL_POLL_S, out=print):
        self.path = Path(path)
        self.poll_s = poll_s
        self.out = out
        self.offset = 0
        self.pending = b""

    def _read_new_lines(self):
        try:
            with self.path.open("rb") as handle:
                if handle.seek(0, 2) < self.offset:      # rotated or truncated: start from the top
                    self.offset, self.pending = 0, b""
                handle.seek(self.offset)
                chunk = handle.read()
                self.offset = handle.tell()
        except OSError:
            return []
        self.pending += chunk
        complete, _, self.pending = self.pending.rpartition(b"\n")
        return [line for line in complete.split(b"\n") if line.strip()]

    def next_command(self):
        """Block until the app writes `cycle` or `quit`; returns that word."""
        self.out(f"waiting for a cycle/quit command in {self.path}")
        while True:
            for raw in self._read_new_lines():
                try:
                    message = json.loads(raw.decode("utf-8", "replace"))
                except ValueError:
                    self.out(f"control: ignoring unreadable line: {raw[:120]!r}")
                    continue
                command = str(message.get("cmd", "")).strip().lower() if isinstance(message, dict) else ""
                if command in ("cycle", "quit"):
                    return command
                self.out(f"control: ignoring unknown command {command!r}")
            time.sleep(self.poll_s)


def ask(prompt):
    """Enter (or anything but q/quit) continues; q, quit or EOF stops."""
    try:
        answer = input(prompt)
    except EOFError:
        return False
    return answer.strip().lower() not in ("q", "quit")


def confirm(prompt):
    """y/yes only; anything else (EOF included) declines."""
    try:
        answer = input(prompt)
    except EOFError:
        return False
    return answer.strip().lower() in ("y", "yes")


def interactive(*, watch, output, mount, site, geometry, solver_for, travel_deg, slew_deg, first,
                rate_element, frames_n, settle_s, hint, travel_cam=None, control=None, events=None):
    """The cycle loop: one A-slew-B cycle per Enter (terminal) or `cycle` command (--control).

    Returns (cycles run, readings obtained). Motion is stopped in `finally` on every exit path.
    """
    events = events or EventLog()
    pos = 0.0
    last_drift = time.time()
    direction = first
    cycle_n = readings = 0
    prompt = f"platform position estimate {pos:.2f} deg; press Enter to run cycle 1 (q quits): "
    retry = "press Enter to retry (q quits): "
    try:
        while True:
            events.emit("waiting_cycle", cycle=cycle_n + 1,
                        position_deg=None if pos is None else round(pos, 3))
            if control is not None:
                if control.next_command() != "cycle":
                    break
            elif not ask(prompt):
                break
            now = time.time()
            if pos is not None:
                # Tracking moves the platform forward all session; the estimate drifts with it
                # (sidereal rate; an estimate, not a measurement).
                pos += (now - last_drift) * tp.SIDEREAL_RATE_ARCSEC_S / 3600.0
            last_drift = now
            if pos is None:
                reason = ("the position estimate is unreliable after the aborted slew: reset the platform "
                          "to the START (east) end of its marks and restart this tool")
                print(reason)
                events.emit("abort", cycle=cycle_n + 1, reason=reason)
                prompt = retry
                continue
            signed = slew_deg if direction == "west" else -slew_deg
            if not 0.0 <= pos + signed <= travel_deg - WORKING_MARGIN_DEG:
                reason = (f"position estimate {pos:.2f} deg: a {direction} {slew_deg:.2f} deg move would leave "
                          f"the [0, {travel_deg - WORKING_MARGIN_DEG:.2f}] deg working range; reset the platform "
                          "to the START (east) end of its marks and restart this tool")
                print(reason)
                events.emit("abort", cycle=cycle_n + 1, reason=reason)
                prompt = retry
                continue
            cycle_n += 1
            pos_before = pos
            try:
                result = run_cycle(cycle_n=cycle_n, watch_dir=watch, solver_for=solver_for, site=site,
                                   geometry=geometry, hint=hint, mount=mount, direction=direction,
                                   slew_deg=slew_deg, rate_element=rate_element, frames_n=frames_n,
                                   settle_s=settle_s, travel_cam=travel_cam, events=events)
            except SlewAbort as exc:
                print(f"cycle {cycle_n} aborted: {exc}")
                events.emit("abort", cycle=cycle_n, reason=str(exc))
                if exc.moved_deg is None:
                    pos = None
                else:
                    pos = pos_before + (1.0 if direction == "west" else -1.0) * exc.moved_deg
                    if exc.moved_deg > 0.0:
                        direction = flip(direction)
                prompt = retry
                continue
            except IndiError as exc:
                print(f"cycle {cycle_n} aborted: {exc}")
                print("the platform may have moved: the position estimate is unreliable; reset the platform "
                      "to the START (east) end of its marks and restart this tool")
                events.emit("abort", cycle=cycle_n, reason=(
                    f"{exc}; the platform may have moved: reset the platform to the START (east) end of "
                    "its marks and restart this tool"))
                pos = None
                prompt = retry
                continue
            hint = result["hint"]
            if result["signed_move"] is None:
                prompt = retry
                continue
            pos = pos_before + result["signed_move"]
            direction = flip(direction)
            record = result["record"]
            if record is not None:
                record["pos_before_deg"] = pos_before
                record["pos_after_deg"] = pos
                write_cycle(output, record)
                events.emit("cycle_result", cycle=cycle_n, record=record)
                if record["reading"] is not None:
                    readings += 1
            prompt = "Adjust the base as above (or not), then press Enter to measure again; q to quit: "
    finally:
        stop_motion(mount, quiet=True)
    return cycle_n, readings


# --- CLI ---------------------------------------------------------------------------------------------------

def build_parser():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--watch", type=Path, required=True,
                        help="AstroDMx object folder the timelapse is writing into (frames found by rglob)")
    parser.add_argument("--output", type=Path, required=True,
                        help="new output directory (the dragon-slew wrapper creates it empty)")
    parser.add_argument("--hint-ra", type=float, help="approximate RA hours of the field (with --hint-dec)")
    parser.add_argument("--hint-dec", type=float, help="approximate Dec degrees of the field (with --hint-ra)")
    parser.add_argument("--slew-deg", type=float, default=DEFAULT_SLEW_DEG,
                        help=f"platform rotation per cycle (default {DEFAULT_SLEW_DEG:g})")
    parser.add_argument("--first", choices=("west", "east"), default="west",
                        help="direction of the first slew, then alternating (default west)")
    parser.add_argument("--frames", type=int, default=pw.MAX_FRAMES_PER_BURST,
                        help=f"frames solved per A/B set, minimum 2 (default {pw.MAX_FRAMES_PER_BURST})")
    parser.add_argument("--settle-s", type=float, default=DEFAULT_SETTLE_S,
                        help=f"seconds before accept frames count as fresh (default {DEFAULT_SETTLE_S:g})")
    parser.add_argument("--site-lat", type=float, help="site latitude degrees (with --site-lon/--site-height)")
    parser.add_argument("--site-lon", type=float, help="site longitude degrees")
    parser.add_argument("--site-height", type=float, help="site height metres")
    parser.add_argument("--mount", default=DEFAULT_MOUNT,
                        help=f'INDI mount device name (default "{DEFAULT_MOUNT}")')
    parser.add_argument("--rate-element", default=DEFAULT_RATE_ELEMENT,
                        help=f"TELESCOPE_SLEW_RATE element to switch On (default {DEFAULT_RATE_ELEMENT} = 20x)")
    parser.add_argument("--geometry-file", type=Path, default=tp.GEOMETRY_PATH,
                        help=f"platform geometry JSON (default {tp.GEOMETRY_PATH})")
    parser.add_argument("--travel-deg", type=float,
                        default=tp.MARKED_TRAVEL_DEG_DEFAULT,
                        help=f"marked travel between the platform end marks (default {tp.MARKED_TRAVEL_DEG_DEFAULT:g})")
    parser.add_argument("--travel-cam", dest="travel_cam", action="store_true", default=None,
                        help="read the platform position from the travel camera (alpha) around each slew "
                             "(default: on when the calibration file exists)")
    parser.add_argument("--no-travel-cam", dest="travel_cam", action="store_false",
                        help="never call the travel camera; use the position estimate only")
    parser.add_argument("--mm-per-deg", type=float, default=DEFAULT_MM_PER_DEG,
                        help=f"mm of platform travel per degree of platform rotation, used for the travel "
                             f"camera's slew-room check (default {DEFAULT_MM_PER_DEG:g}: an INFERENCE from "
                             "the C4 lever notes, not a measurement)")
    parser.add_argument("--app", action="store_true",
                        help="app mode: skip the within-marks y/N confirm (the app confirms) and never read "
                             "stdin; requires --control")
    parser.add_argument("--control", type=Path,
                        help='ndjson control file the app appends to: {"cmd":"cycle"} runs one cycle, '
                             '{"cmd":"quit"} stops (replaces Enter/q)')
    parser.add_argument("--events", type=Path,
                        help="append ndjson state events (waiting_cycle, waiting_frames, slewing, settling, "
                             "solving, cycle_result, abort) with t and mono_s for the app")
    return parser


def validate_arguments(parser, args):
    """Usage checks (parser.error exits 2); returns the tp.travel_check result."""
    if not args.watch.is_dir():
        parser.error(f"{args.watch}: not a directory (pass the AstroDMx object folder being written into)")
    if not math.isfinite(args.slew_deg) or args.slew_deg <= 0.0:
        parser.error("--slew-deg must be a positive finite angle in degrees")
    if not math.isfinite(args.travel_deg) or args.travel_deg <= WORKING_MARGIN_DEG:
        parser.error(f"--travel-deg must be a finite angle above {WORKING_MARGIN_DEG:g} deg")
    if args.slew_deg > args.travel_deg:
        parser.error(f"--slew-deg {args.slew_deg:g} exceeds --travel-deg {args.travel_deg:g}")
    if not math.isfinite(args.mm_per_deg) or args.mm_per_deg <= 0.0:
        parser.error("--mm-per-deg must be a positive finite number of millimetres per degree")
    if args.frames < 2:
        parser.error("--frames must be at least 2 (a reading needs a frame pair)")
    if not math.isfinite(args.settle_s) or args.settle_s < 0.0:
        parser.error("--settle-s must be a non-negative number of seconds")
    if not args.mount.strip():
        parser.error("--mount must not be empty")
    if not args.rate_element.strip():
        parser.error("--rate-element must not be empty")
    if (args.hint_ra is None) != (args.hint_dec is None):
        parser.error("give --hint-ra and --hint-dec together (or neither, for a blind first solve)")
    if args.hint_ra is not None:
        if not math.isfinite(args.hint_ra) or not 0.0 <= args.hint_ra < 24.0:
            parser.error("--hint-ra must be in [0, 24) hours")
        if not math.isfinite(args.hint_dec) or not -90.0 <= args.hint_dec <= 90.0:
            parser.error("--hint-dec must be in [-90, 90] degrees")
    site_values = (args.site_lat, args.site_lon, args.site_height)
    if any(value is not None for value in site_values):
        if not all(value is not None for value in site_values):
            parser.error("supply --site-lat, --site-lon and --site-height together")
        if not all(math.isfinite(value) for value in site_values):
            parser.error("--site-lat, --site-lon and --site-height must be finite numbers")
    if args.app and args.control is None:
        parser.error("--app requires --control <file>: app mode never reads stdin (the app confirms the "
                     "within-marks state and drives the cycle loop)")
    if args.events is not None:
        try:
            with args.events.open("a", encoding="utf-8"):
                pass
        except OSError as exc:
            parser.error(f"--events {args.events}: cannot append: {exc}")
    travel = tp.travel_check(args.slew_deg, marked_travel_deg=args.travel_deg, confirmed_within_marks=True)
    if travel["status"] == "refused":
        parser.error(travel["advice"][0])
    return travel


_INTERRUPTED = False       # a stop signal was taken: repeats must not cut the shutdown short


def _raise_interrupt(signum, _frame):
    """SIGINT, a dropped SSH session (SIGHUP) and SIGTERM all take the same stopping path (C9).

    They arrive more than once (a terminal signals the whole process group and ``uv run`` relays the
    signal as well; the app's cancel escalates SIGINT -> SIGTERM), so only the first one is acted on:
    a repeat must not interrupt the cleanup that sends both motion elements Off."""
    global _INTERRUPTED
    if _INTERRUPTED:
        return
    _INTERRUPTED = True
    print(f"\ncaught signal {signal.Signals(signum).name}: stopping (motion will be set Off)",
          file=sys.stderr)
    raise KeyboardInterrupt


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    # A job cancelled by POST /api/stop receives SIGINT, but a dropped SSH session (SIGHUP) or a
    # systemd stop (SIGTERM) must stop the platform the same way: convert both to KeyboardInterrupt.
    for name in ("SIGHUP", "SIGINT", "SIGTERM"):
        try:
            signal.signal(getattr(signal, name), _raise_interrupt)
        except (AttributeError, ValueError, OSError):
            pass
    travel = validate_arguments(parser, args)
    travel_cam = TravelCamera(args.mm_per_deg) if TravelCamera.enabled(args.travel_cam) else None
    try:
        geometry = tp.geometry_from_file(args.geometry_file)
    except ValueError as exc:
        parser.error(str(exc))
    watch = args.watch.resolve()
    output = args.output
    if output.is_symlink():
        parser.error(f"refused: {output} is a symlink")
    if output.exists():
        if not output.is_dir():
            parser.error(f"refused: {output} exists and is not a directory")
        leftovers = sorted(entry.name for entry in output.iterdir() if entry.name != CONSOLE_NAME)
        if leftovers:
            parser.error(f"refused: output directory is not empty: {output} (found "
                         + ", ".join(leftovers[:5]) + (", ..." if len(leftovers) > 5 else "") + ")")
    else:
        output.mkdir(parents=True)
    site = dict(tp.SITE_DEFAULTS)
    if args.site_lat is not None:
        site.update(lat_deg=args.site_lat, lon_deg=args.site_lon, height_m=args.site_height,
                    source="align_slew.py --site-* arguments")
    tool_path = Path(__file__).resolve()
    run = {
        "tool": {"path": str(tool_path), "sha256": tp.file_sha256(tool_path)},
        "analysis": ANALYSIS,
        "started_utc": tp.iso_utc(time.time()),
        "watch": str(watch),
        "output": str(output),
        "args": vars(args),
        "site": site,
        "geometry": geometry,
        "travel_check": travel,
        "travel_cam": {"enabled": travel_cam is not None, "calibration": str(travel_cal_path()),
                       "mm_per_deg": args.mm_per_deg,
                       "margin_mm": TRAVEL_CAM_MARGIN_MM},
        "within_marks_confirmed": None,
    }
    write_json(output / "run.json", run)
    check_preconditions(args.mount)
    if args.app:
        # The app shows the confirm sheet before starting the job; app mode never reads stdin, so the
        # within-marks confirmation is taken as given here.
        confirmed = True
        print(f"app mode: within-marks confirmation assumed (the app confirms); control {args.control}")
    else:
        try:
            confirmed = confirm("Platform reset near the START (east) end of its marks, AstroDMx timelapse "
                                f"running into {watch} (3 x 1 s frames per burst, one burst every 15 s), "
                                "tracking on? [y/N] ")
        except KeyboardInterrupt:
            return 130
    if not confirmed:
        print("refused: the within-marks confirmation is required before any slew", file=sys.stderr)
        return 2
    run["within_marks_confirmed"] = True
    run["confirmed_utc"] = tp.iso_utc(time.time())
    write_json(output / "run.json", run)
    for note in travel["advice"] if travel["status"] == "warn" else ():
        print(f"note: {note}")
    if travel_cam is not None:
        print(f"note: travel camera (alpha) check on: {travel_cam.describe()}")
    elif args.travel_cam is False and travel_cal_path().is_file():
        print("note: travel camera check off (--no-travel-cam)")
    solver_for = make_solver(output)
    hint = (args.hint_ra, args.hint_dec) if args.hint_ra is not None else None
    control = ControlReader(args.control) if args.control is not None else None
    events = EventLog(args.events)
    try:
        cycles, readings = interactive(watch=watch, output=output, mount=args.mount, site=site,
                                       geometry=geometry, solver_for=solver_for, travel_deg=args.travel_deg,
                                       slew_deg=args.slew_deg, first=args.first,
                                       rate_element=args.rate_element, frames_n=args.frames,
                                       settle_s=args.settle_s, hint=hint, travel_cam=travel_cam,
                                       control=control, events=events)
    except KeyboardInterrupt:
        print("\ninterrupted: motion stopped (both motion elements set Off)", file=sys.stderr)
        return 130
    print(f"stopped: {cycles} cycle(s), {readings} reading(s); results in {output}")
    return 0 if readings else 1


if __name__ == "__main__":
    sys.exit(main())
