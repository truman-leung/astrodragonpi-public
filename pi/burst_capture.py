#!/usr/bin/env python3
"""Headless burst capture through INDI, in the AstroDMx folder layout (no AstroDMx needed).

Writes <root>/<YYYY-MM-DD>/<object>/<HHhMMmSSs>/<object>__NNNNNN__HH-MM-SS__data.fits, the exact
layout and names the alignment tools read (dragon-slew, dragon-watch, dragon-align): one burst per
folder, a running frame counter across bursts, local date/time in the folder and file names, UTC
DATE-OBS in the header. Every frame is checked with the toolkit's own tp.frame_metadata before it
counts. Frames go through the INDI server's BLOB channel (UPLOAD_CLIENT), are written to a hidden
.partial file and renamed into place, so a reader never sees a half-written frame. A burst is built in
a hidden staging folder next to the object folder (<date>/.dragon-capture-staging/<object>/<HHhMMmSSs>/)
and renamed in once it is complete, because the alignment tools treat a burst folder as finished once
its newest frame is BURST_QUIET_S old.

The SV705C is driven by indi_svbony_ccd. It can stay connected in Ekos (same INDI server); it must not
be open in AstroDMx, and no Ekos capture sequence may run at the same time. With no INDI server
listening, one is started for this run (indiserver <driver>) and stopped again at the end.

The INDI client itself lives in adp_indi.py (stdlib only), shared with the app server and the
live-view worker; this file keeps only the capture loop and the AstroDMx layout.

Usage: python burst_capture.py --root DIR --object NAME [--exposure 1] [--gain 260] [--offset 10]
       [--frames 3] [--interval 15] [--bursts 0] [--camera "SVBONY CCD SV705C"]
       [--driver indi_svbony_ccd] [--host localhost] [--port 7624] [--no-start-indi] [--json]

--bursts 0 runs until Ctrl-C; SIGHUP (a dropped SSH session) and SIGTERM stop it the same way, and an
interrupted run still records its burst (with "interrupted": true) and prints the summary. One JSON
record per burst is appended to <object>/capture.ndjson.
Exit codes: 0 done, 1 runtime failure (INDI, camera, repeated frame failures), 2 usage,
130 Ctrl-C/SIGHUP/SIGTERM.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import signal
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ANALYSIS = os.environ.get("ADP_ANALYSIS", "/home/astronaut/astrodragonpi-toolkit/current/stars/2026-10-06/analysis")
sys.path.insert(0, ANALYSIS)
try:
    import tracking_platesolve as tp
except ImportError as exc:  # name the mount problem instead of a bare traceback
    sys.exit(f"error: toolkit import failed ({exc}): is the analysis directory present at {ANALYSIS}?")

# The INDI client lives in adp_indi.py (T7), installed beside this script: its directory is
# sys.path[0] when the script is started directly, and the append covers an import from elsewhere.
sys.path.append(str(Path(__file__).resolve().parent))
from adp_indi import Camera, FrameError, IndiError, connect_or_start, fits_check, stop_server

DEFAULT_CAMERA = "SVBONY CCD SV705C"
DEFAULT_DRIVER = "indi_svbony_ccd"
DEFAULT_EXPOSURE_S = 1.0
DEFAULT_GAIN = 260                 # the 2026-10-24 alignment preset (north-align log)
DEFAULT_OFFSET = 10
DEFAULT_FRAMES = 3                 # pw.MAX_FRAMES_PER_BURST; dragon-slew's shape
DEFAULT_INTERVAL_S = 15.0          # burst start to burst start; dragon-slew's shape
MAX_CONSECUTIVE_FAILURES = 3
LEDGER_NAME = "capture.ndjson"
STAGING_NAME = ".dragon-capture-staging"   # bursts are built here, then renamed into the object folder
_INDEX_RE = re.compile(r"__(\d{6})__\d{2}-\d{2}-\d{2}__data\.fit[s]?$", re.IGNORECASE)


# --- FITS checks and the AstroDMx layout ------------------------------------------------------------



def next_frame_index(object_dir):
    """AstroDMx numbers frames across bursts; continue after the highest index already present."""
    highest = 0
    if object_dir.is_dir():
        for path in object_dir.rglob("*__data.fit*"):
            match = _INDEX_RE.search(path.name)
            if match and not path.name.startswith(tp._APPLEDOUBLE_PREFIX):
                highest = max(highest, int(match.group(1)))
    return highest + 1


def write_frame(burst_dir, object_name, index, data):
    """Write <object>__NNNNNN__HH-MM-SS__data.fits via a hidden .partial file; never overwrites."""
    name = f"{object_name}__{index:06d}__{datetime.now().strftime('%H-%M-%S')}__data.fits"
    final = burst_dir / name
    if final.exists():
        raise FrameError(f"{final} already exists")
    partial = burst_dir / f".{name}.partial"
    try:
        with open(partial, "xb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.rename(partial, final)
    except OSError as exc:
        # A disk-full or I/O error leaves a truncated hidden file behind, and dragon-offload copies
        # everything but ._* files to the SSD, so remove our own .partial before giving up.
        try:
            os.unlink(partial)
        except OSError:
            pass
        raise IndiError(f"cannot write {partial}: {exc}") from None
    try:
        tp.frame_metadata(final)
    except (ValueError, KeyError, OSError) as exc:
        os.rename(final, burst_dir / f".{name}.rejected")
        raise FrameError(f"toolkit rejected {name}: {exc}") from None
    return final


def remove_empty_dir(path):
    """rmdir a burst folder that holds nothing (never deletes files); True when it was removed."""
    if path is None:
        return False
    try:
        path.rmdir()
    except OSError:
        return False
    return True


def remove_empty_parents(path, stop):
    """rmdir dirs from path up to (not including) stop while they are empty; never deletes files."""
    path, stop = Path(path), Path(stop)
    while path != stop and remove_empty_dir(path):
        path = path.parent


def staging_burst_dir(object_dir, name):
    """Where a burst is built before it is published: outside the watched object folder.

    The alignment tools treat a burst folder as finished once its newest frame is BURST_QUIET_S old
    (pw.discover_bursts, align_slew.folder_quiet), so a burst must not appear under the object folder
    until all its frames are there. Frames get their final names here, so tp.frame_metadata still
    validates them; the finished folder is renamed into the object folder in one step.
    """
    return object_dir.parent / STAGING_NAME / object_dir.name / name


def publish_burst(staged, target):
    """Move a finished staged burst into the object folder; never overwrites an existing burst."""
    if target.exists():
        raise IndiError(f"{target} already exists; refusing to overwrite it (the frames stay in {staged})")
    os.rename(staged, target)


def discard_staged_burst(staged, date_dir):
    """Remove a staged burst that holds nothing, with its now-empty parents; never deletes files.

    Called both after a publish (the folder is already renamed away, only the parents are left) and
    when a burst is abandoned: an abandoned burst that still holds frames is left alone."""
    if staged is None:
        return
    if staged.exists() and not remove_empty_dir(staged):
        return
    remove_empty_parents(staged.parent, date_dir)


def valid_object_name(name):
    return bool(name) and name == name.strip() and not name.startswith(".") and "/" not in name \
        and not any(ord(ch) < 32 for ch in name)


# --- main -------------------------------------------------------------------------------------------

def parse_args(argv):
    p = argparse.ArgumentParser(description="Headless INDI burst capture in the AstroDMx layout.")
    p.add_argument("--root", required=True, help="capture root (holds the <YYYY-MM-DD> folders)")
    p.add_argument("--object", required=True, help="object folder name, as in AstroDMx")
    p.add_argument("--exposure", type=float, default=DEFAULT_EXPOSURE_S)
    p.add_argument("--gain", type=int, default=DEFAULT_GAIN)
    p.add_argument("--offset", type=int, default=DEFAULT_OFFSET)
    p.add_argument("--frames", type=int, default=DEFAULT_FRAMES, help="frames per burst")
    p.add_argument("--interval", type=float, default=DEFAULT_INTERVAL_S, help="seconds between burst starts")
    p.add_argument("--bursts", type=int, default=0, help="number of bursts; 0 = until Ctrl-C")
    p.add_argument("--camera", default=DEFAULT_CAMERA, help="INDI device name")
    p.add_argument("--driver", default=DEFAULT_DRIVER, help="driver started when no INDI server runs")
    p.add_argument("--host", default="localhost")
    p.add_argument("--port", type=int, default=7624)
    p.add_argument("--no-start-indi", action="store_true", help="never start an INDI server")
    p.add_argument("--json", action="store_true", help="print one JSON record per burst and a JSON summary")
    args = p.parse_args(argv)
    problems = []
    if not valid_object_name(args.object):
        problems.append(f"bad object name {args.object!r} (no '/', no leading '.' or surrounding spaces)")
    if not args.exposure > 0:
        problems.append("--exposure must be > 0")
    if args.frames < 1:
        problems.append("--frames must be >= 1")
    if args.interval < 0:
        problems.append("--interval must be >= 0")
    if args.bursts < 0:
        problems.append("--bursts must be >= 0")
    if not Path(args.root).is_dir():
        problems.append(f"capture root {args.root} is not a directory")
    if problems:
        for problem in problems:
            print(f"error: {problem}", file=sys.stderr)
        sys.exit(2)
    return args


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def run(args):
    date_dir = Path(args.root) / datetime.now().strftime("%Y-%m-%d")
    object_dir = date_dir / args.object
    object_dir.mkdir(parents=True, exist_ok=True)
    ledger = object_dir / LEDGER_NAME
    index = next_frame_index(object_dir)     # only published frames: the staging tree is not scanned
    summary = {"tool": "dragon-capture", "status": "ok", "watch_dir": str(object_dir), "camera": args.camera,
               "exposure_s": args.exposure, "gain": args.gain, "offset": args.offset,
               "frames_per_burst": args.frames, "interval_s": args.interval, "bursts": 0,
               "frames_written": 0, "frames_failed": 0, "started_utc": utc_now()}
    if not args.json:
        print(f"watch dir: {object_dir}")
    client = server = camera = staged = None
    try:
        client, server = connect_or_start(args.host, args.port, args.driver, not args.no_start_indi)
        camera = Camera(client, args.camera)
        camera.open()
        notes = camera.configure(args.gain, args.offset)
        for note in notes:
            print(f"note: {note}", file=sys.stderr)
        summary["notes"] = notes
        consecutive_failures = 0
        burst_no = 0
        while args.bursts == 0 or burst_no < args.bursts:
            burst_no += 1
            started = time.monotonic()
            name = datetime.now().strftime("%Hh%Mm%Ss")
            staged = staging_burst_dir(object_dir, name)
            staged.mkdir(parents=True, exist_ok=False)
            record = {"burst": name, "started_utc": utc_now(), "frames": [], "failed": []}
            interrupted_here = False
            failure = None
            try:
                for _ in range(args.frames):
                    try:
                        data = camera.expose(args.exposure)
                        facts = fits_check(data)
                        path = write_frame(staged, args.object, index, data)
                    except FrameError as exc:
                        consecutive_failures += 1
                        record["failed"].append({"reason": str(exc)[:300], "at_utc": utc_now()})
                        print(f"frame failed: {exc}", file=sys.stderr)
                        if consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
                            raise IndiError(f"{consecutive_failures} frames in a row failed; stopping") from None
                        continue
                    consecutive_failures = 0
                    index += 1
                    record["frames"].append({"name": path.name, **facts})
            except KeyboardInterrupt:
                interrupted_here = True
            except IndiError as exc:
                failure = exc
            # Publish the burst as one rename, so the tools never see it half written. A burst that
            # got no frames is not published at all; interrupted frames still count for the record.
            if record["frames"]:
                publish_burst(staged, object_dir / name)
            else:
                record["path_removed"] = True
            record["path"] = str(object_dir / name)
            discard_staged_burst(staged, date_dir)
            staged = None
            if interrupted_here:
                record["interrupted"] = True
            record["ended_utc"] = utc_now()
            with open(ledger, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(record) + "\n")
            summary["bursts"] += 1
            summary["frames_written"] += len(record["frames"])
            summary["frames_failed"] += len(record["failed"])
            if args.json:
                print(json.dumps(record), flush=True)
            else:
                print(f"burst {record['burst']}: {len(record['frames'])}/{args.frames} frames"
                      + (f", {len(record['failed'])} failed" if record["failed"] else "")
                      + (", interrupted" if interrupted_here else ""), flush=True)
            if interrupted_here:
                summary["status"] = "interrupted"
                break
            if failure is not None:
                raise failure
            if args.bursts and burst_no >= args.bursts:
                break
            wait = args.interval - (time.monotonic() - started)
            if wait < 0:
                print(f"note: burst took {args.interval - wait:.1f} s, longer than --interval {args.interval:g} s",
                      file=sys.stderr)
            deadline = time.monotonic() + max(0.0, wait)
            try:
                while time.monotonic() < deadline:
                    client.pump(min(0.5, deadline - time.monotonic()))
            except KeyboardInterrupt:
                summary["status"] = "interrupted"
                break
    finally:
        if camera is not None:
            try:
                aborted = camera.abort()
                camera.settle(watch=aborted)   # abort mid-exposure: Idle, then Busy again ~2 s later (measured)
                camera.restore()
            except (IndiError, OSError):
                pass
        discard_staged_burst(staged, date_dir)   # an interrupted burst leaves no empty staging tree
        if client is not None:
            client.close()
        stop_server(server)
        summary["ended_utc"] = utc_now()
        summary["ledger"] = str(ledger)
    return summary


_INTERRUPTED = False       # a stop signal was taken: repeats must not cut the shutdown short


def _interrupt(signum, _frame):
    """Ctrl-C, a dropped SSH session (SIGHUP) and SIGTERM all take the same stopping path.

    These arrive more than once (the terminal signals the whole process group and `uv run` relays the
    signal as well), so only the first one is acted on: a repeat must not interrupt the shutdown that
    publishes the interrupted burst and releases the camera."""
    global _INTERRUPTED
    if _INTERRUPTED:
        return
    _INTERRUPTED = True
    print(f"\ncaught signal {signal.Signals(signum).name}: stopping", file=sys.stderr)
    raise KeyboardInterrupt


def main(argv=None):
    args = parse_args(sys.argv[1:] if argv is None else argv)
    # SIGINT is installed explicitly: when the tool is started as a shell background job the inherited
    # SIGINT is SIG_IGN (POSIX), and Python then never installs its own KeyboardInterrupt handler.
    for name in ("SIGHUP", "SIGINT", "SIGTERM"):
        signal.signal(getattr(signal, name), _interrupt)
    try:
        summary = run(args)
    except KeyboardInterrupt:
        print("stopped (Ctrl-C/SIGHUP/SIGTERM); the camera exposure was aborted", file=sys.stderr)
        return 130
    except IndiError as exc:
        print(f"error: {exc}", file=sys.stderr)
        if args.json:
            print(json.dumps({"tool": "dragon-capture", "status": "error", "error": str(exc)}))
        return 1
    if args.json:
        print(json.dumps(summary))
    elif summary["status"] == "interrupted":
        print(f"interrupted: {summary['frames_written']} frames in {summary['bursts']} bursts"
              f" ({summary['frames_failed']} failed); ledger {summary['ledger']}")
    else:
        print(f"done: {summary['frames_written']} frames in {summary['bursts']} bursts"
              f" ({summary['frames_failed']} failed); ledger {summary['ledger']}")
    return 130 if summary["status"] == "interrupted" else 0


if __name__ == "__main__":
    sys.exit(main())
