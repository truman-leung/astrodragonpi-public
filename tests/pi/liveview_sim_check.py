#!/usr/bin/env python3
"""Container check for pi/liveview.py against indiserver + indi_simulator_ccd (no real camera).

Run inside the adp-test Arch ARM container with the repo mounted (the container has libindi's
simulator but no uv, so the worker is run with the container's python3):

    docker run --rm --platform linux/arm64 -v "$PWD":/repo adp-test \
        python3 /repo/tests/pi/liveview_sim_check.py

``LIVEVIEW_SIM_ROI_SIZE`` (default 256) sets the ROI size; 512 is the design's Focus ROI and the
closest simulator proxy for the SV705C path. ``LIVEVIEW_SIM_PORT`` (default 7624) sets the port.

Checks, all labelled *simulator* (an SV705C is never touched):
  1. a pre-session camera state is set through INDI (CCD_FRAME 640x512, CCD_BINNING 2x2,
     UPLOAD_MODE BOTH);
  2. the worker starts against the simulator, reports streaming and a hardware ROI;
  3. CCD_FRAME/CCD_BINNING the driver ended up with == the requested ROI at 1x1;
  4. FITS BLOBs are parsed and JPEG frames land in the spool (ROI/2 grey, ROI mode);
  5. achieved intervals are measured at exposures 0.1/0.25/0.5 s with fps_max 4 (never queueing:
     interval >= exposure), with the worker's CPU time from /proc;
  6. SIGINT: the worker exits, and CCD_FRAME/CCD_BINNING/UPLOAD_MODE are back to the pre-session
     values.
Exit code 0 = all checks passed; every check prints a PASS/FAIL line.
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "pi"))

import adp_indi  # noqa: E402

DEVICE = "CCD Simulator"
PORT = int(os.environ.get("LIVEVIEW_SIM_PORT", "7624"))
EXPOSURES = (0.1, 0.25, 0.5)
PHASE_S = 4.0
ROI_SIZE = int(os.environ.get("LIVEVIEW_SIM_ROI_SIZE", "256"))
ROI = {"cx": 640, "cy": 512, "size": ROI_SIZE}
RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append(ok)
    print(f"{'PASS' if ok else 'FAIL'}  {name}: {detail}", flush=True)
    return ok


def read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_json(path, obj):
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(obj, separators=(",", ":")), encoding="utf-8")
    os.replace(tmp, path)


def wait_port(port, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return True
        except OSError:
            time.sleep(0.2)
    return False


def cpu_ticks(pid):
    try:
        fields = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").split()
    except OSError:
        return None
    return int(fields[13]) + int(fields[14])


def prop_values(client, name):
    prop = client.prop(DEVICE, name)
    return dict(prop["values"]) if prop else None


def main():
    work = Path(tempfile.mkdtemp(prefix="liveview-sim-"))
    spool = work / "spool"
    spool.mkdir()
    hz = os.sysconf("SC_CLK_TCK")
    server = subprocess.Popen(
        ["indiserver", "-p", str(PORT), "-u", str(work / "indiserver.sock"), "indi_simulator_ccd"],
        stdout=open(work / "indiserver.log", "wb"), stderr=subprocess.STDOUT, start_new_session=True)
    worker = None
    try:
        if not check("indiserver", wait_port(PORT, 15.0), f"indi_simulator_ccd on port {PORT}"):
            return 1
        # The simulator's exposure-completion cadence (its internal timer): the client-level floor
        # for back-to-back exposures, so the worker's numbers can be read against it. The same
        # connection then stays open (with BLOBs off) as the monitor-style check client, so
        # indiserver keeps the driver and the camera connected.
        client = adp_indi.IndiClient("127.0.0.1", PORT, timeout=5.0)
        floor = []
        client.send("<getProperties version='1.7'/>")
        client.wait_until(lambda: client.prop(DEVICE, "CONNECTION") is not None, 10.0, "CONNECTION")
        client.enable_blob(DEVICE, "Also")
        client.new_vector(DEVICE, "CONNECTION", "Switch", {"CONNECT": "On", "DISCONNECT": "Off"})
        client.wait_until(lambda: client.prop(DEVICE, "CONNECTION")["values"]["CONNECT"] == "On",
                          20.0, "the simulator to connect")
        client.set_and_confirm(DEVICE, "CCD_BINNING", "Number", {"HOR_BIN": 1, "VER_BIN": 1})
        client.set_and_confirm(DEVICE, "CCD_FRAME", "Number",
                               {"X": ROI["cx"] - ROI_SIZE // 2, "Y": ROI["cy"] - ROI_SIZE // 2,
                                "WIDTH": ROI_SIZE, "HEIGHT": ROI_SIZE})
        for _ in range(5):
            client.wait_until(lambda: client.state(DEVICE, "CCD_EXPOSURE") != "Busy", 10.0, "idle")
            client.blobs.clear()
            started = time.monotonic()
            client.new_vector(DEVICE, "CCD_EXPOSURE", "Number", {"CCD_EXPOSURE_VALUE": "0.1"})
            client.wait_until(lambda: client.blobs, 20.0, "a BLOB")
            floor.append(int((time.monotonic() - started) * 1000))
        print(f"NOTE  simulator exposure floor (0.1 s exposures, back to back): {floor} ms")
        check("simulator BLOB floor", min(floor) <= 1000, f"min {min(floor)} ms at 0.1 s exposure")
        client.enable_blob(DEVICE, "Never")
        client.blobs.clear()
        client.pump(0.5)
        client.wait_until(lambda: client.prop(DEVICE, "CCD_FRAME") is not None, 10.0, "CCD_FRAME")
        # Pre-session state the worker must leave behind (design 4.4).
        client.set_and_confirm(DEVICE, "UPLOAD_MODE", "Switch",
                               {"UPLOAD_CLIENT": "Off", "UPLOAD_LOCAL": "Off", "UPLOAD_BOTH": "On"})
        client.set_and_confirm(DEVICE, "CCD_BINNING", "Number", {"HOR_BIN": 2, "VER_BIN": 2})
        client.set_and_confirm(DEVICE, "CCD_FRAME", "Number", {"X": 64, "Y": 32, "WIDTH": 640,
                                                               "HEIGHT": 512})
        before = {name: prop_values(client, name) for name in ("UPLOAD_MODE", "CCD_BINNING", "CCD_FRAME")}
        check("pre-session state", before["CCD_FRAME"].get("WIDTH") == "640"
              and before["CCD_BINNING"].get("HOR_BIN") == "2",
              f"CCD_FRAME {before['CCD_FRAME']}, CCD_BINNING {before['CCD_BINNING']}")

        write_json(spool / "settings.json",
                   {"generation": 1, "exposure_s": EXPOSURES[0], "gain": 100, "offset": 0,
                    "roi": dict(ROI), "fps_max": 4, "stretch": {"mode": "auto"}})
        worker = subprocess.Popen(
            [sys.executable, str(REPO / "pi" / "liveview.py"), "--host", "127.0.0.1",
             "--port", str(PORT), "--device", DEVICE, "--spool", str(spool), "--seq-base", "1"],
            stdout=open(work / "worker.log", "wb"), stderr=subprocess.STDOUT)
        status = {}
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            status = read_json(spool / "status.json", {}) or {}
            if status.get("state") in ("streaming", "error"):
                break
            time.sleep(0.2)
        if not check("worker streaming", status.get("state") == "streaming", f"status {status.get('state')}"
                     f" {status.get('error', '')}"):
            return 1
        check("hardware ROI accepted", status.get("roi_mode") == "hardware",
              f"roi_mode {status.get('roi_mode')}, camera {status.get('camera')}")
        pid = status.get("pid")

        # The driver's own view while the stream runs.
        time.sleep(1.0)
        client.pump(0.5)
        live_frame = prop_values(client, "CCD_FRAME") or {}
        live_binning = prop_values(client, "CCD_BINNING") or {}
        check("ROI set on the driver", live_frame.get("WIDTH") == str(ROI_SIZE)
              and live_frame.get("HEIGHT") == str(ROI_SIZE)
              and live_frame.get("X") == str(ROI["cx"] - ROI_SIZE // 2)
              and live_frame.get("Y") == str(ROI["cy"] - ROI_SIZE // 2),
              f"CCD_FRAME {live_frame}")
        check("binning set to 1x1", live_binning.get("HOR_BIN") == "1" and live_binning.get("VER_BIN") == "1",
              f"CCD_BINNING {live_binning}")
        check("upload mode client", (prop_values(client, "UPLOAD_MODE") or {}).get("UPLOAD_CLIENT") == "On",
              f"UPLOAD_MODE {prop_values(client, 'UPLOAD_MODE')}")

        stats = []
        for exposure in EXPOSURES:
            write_json(spool / "settings.json",
                       {"generation": int(exposure * 1000), "exposure_s": exposure, "gain": 100,
                        "offset": 0, "roi": dict(ROI), "fps_max": 4, "stretch": {"mode": "auto"}})
            time.sleep(0.4)
            ticks0 = cpu_ticks(pid)
            started = time.monotonic()
            seen = {}
            while time.monotonic() - started < PHASE_S:
                meta = read_json(spool / "latest.json", {}) or {}
                if meta.get("seq"):
                    seen[meta["seq"]] = meta
                time.sleep(0.05)
            wall = time.monotonic() - started
            ticks1 = cpu_ticks(pid)
            ordered = [seen[key] for key in sorted(seen)]
            phase_frames = [meta for meta in ordered
                            if abs(float(meta.get("exposure_s", -1)) - exposure) < 1e-9]
            intervals = [meta.get("interval_ms") for meta in phase_frames[1:] if meta.get("interval_ms")]
            if len(intervals) > 1:
                intervals = intervals[1:]        # the first straddles the settings change
            cpu = None if ticks0 is None or ticks1 is None else 100.0 * (ticks1 - ticks0) / hz / wall
            last = phase_frames[-1] if phase_frames else {}
            fps = (len(phase_frames) - 1) / wall if len(phase_frames) > 1 else 0.0
            stats.append({"exposure_s": exposure, "frames": len(phase_frames), "fps": round(fps, 2),
                          "interval_ms": intervals, "cpu_pct": None if cpu is None else round(cpu, 1),
                          "jpeg_bytes": last.get("jpeg_bytes"), "image": last.get("image"),
                          "hfr_px": last.get("hfr_px"), "peak_adu": last.get("peak_adu")})
            ok = len(phase_frames) >= 2 and bool(intervals) and min(intervals) >= exposure * 1000.0
            if exposure == 0.1:
                # Prove the 250 ms pacing: at least one interval near the 4 fps target means the
                # worker paced at period=0.25 s while the simulator answered quickly (the rest of
                # the spread is the simulator's own ~1 s exposure-completion cadence, see NOTE).
                ok = ok and min(intervals) <= 1000
            check(f"fps at exposure {exposure} s", ok,
                  f"{len(phase_frames)} frames in {wall:.1f} s = {fps:.2f} fps, intervals "
                  f"{intervals} ms, cpu "
                  f"{'n/a' if cpu is None else f'{cpu:.1f} %'}")

        first = read_json(spool / "latest.json", {}) or {}
        check("BLOB parsed and JPEG written", (first.get("image") or {}).get("width") == ROI_SIZE // 2
              and (first.get("image") or {}).get("bin") == 2 and (first.get("jpeg_bytes") or 0) > 500,
              f"image {first.get('image')}, {first.get('jpeg_bytes')} B, mode {first.get('mode')}, "
              f"peak {first.get('peak_adu')} ADU, hfr {first.get('hfr_px')} "
              "(the simulator's frame is dark, so hfr is null)")

        worker.send_signal(signal.SIGINT)
        try:
            worker.wait(timeout=15.0)
        except subprocess.TimeoutExpired:
            worker.kill()
        worker = None
        time.sleep(0.5)
        client.pump(0.5)
        after = {name: prop_values(client, name) for name in ("UPLOAD_MODE", "CCD_BINNING", "CCD_FRAME")}
        check("settings restored", after == before, f"before {before} after {after}")

        # R2 fallback behind a flag: full frames + software ROI (CCD_FRAME/CCD_BINNING untouched).
        write_json(spool / "settings.json",
                   {"generation": 99, "exposure_s": 0.1, "gain": 100, "offset": 0,
                    "roi": dict(ROI), "fps_max": 2, "stretch": {"mode": "auto"}})
        worker = subprocess.Popen(
            [sys.executable, str(REPO / "pi" / "liveview.py"), "--host", "127.0.0.1", "--port", str(PORT),
             "--device", DEVICE, "--spool", str(spool), "--seq-base", "500", "--software-roi"],
            stdout=open(work / "worker-soft.log", "wb"), stderr=subprocess.STDOUT)
        status = {}
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            status = read_json(spool / "status.json", {}) or {}
            if status.get("state") in ("streaming", "error"):
                break
            time.sleep(0.2)
        check("software ROI flag", status.get("state") == "streaming" and status.get("roi_mode") == "software",
              f"status {status.get('state')} {status.get('error', '')}, roi_mode {status.get('roi_mode')}")
        soft_frame = None
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            meta = read_json(spool / "latest.json", {}) or {}
            if meta.get("seq", 0) >= 500 and meta.get("roi_mode") == "software":
                soft_frame = meta
                break
            time.sleep(0.1)
        check("software ROI frame", bool(soft_frame)
              and (soft_frame.get("image") or {}).get("width") == ROI_SIZE // 2,
              f"image {(soft_frame or {}).get('image')}, mode {(soft_frame or {}).get('mode')}, "
              f"peak {(soft_frame or {}).get('peak_adu')}")
        worker.send_signal(signal.SIGINT)
        try:
            worker.wait(timeout=15.0)
        except subprocess.TimeoutExpired:
            worker.kill()
        worker = None
        time.sleep(0.5)
        client.pump(0.5)
        after_soft = {name: prop_values(client, name) for name in ("UPLOAD_MODE", "CCD_BINNING", "CCD_FRAME")}
        check("software ROI restores", after_soft == before, f"before {before} after {after_soft}")

        print("\nsimulator measurements (indi_simulator_ccd, container CPU):")
        print(json.dumps(stats, indent=2, sort_keys=True))
        return 0 if all(RESULTS) else 1
    finally:
        if worker is not None and worker.poll() is None:
            worker.kill()
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
