#!/usr/bin/env python3
"""Self-test for the AstroDragonPi pinned toolkit.

Run with ADP_ANALYSIS set to the analysis directory under test. Exits 0 on pass,
1 on failure. Prints a short report.
"""
import inspect
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

TP_ATTRS = [
    "solve_frame", "frame_metadata", "rotation_and_axis", "physical_correction",
    "geometry_from_file", "store_geometry", "travel_check", "axis_uncertainty_deg",
    "iso_utc", "parse_iso_utc", "is_original_frame_name", "file_sha256",
    "ut1_basis", "_astropy",  # iers_expiry.py: the toolkit's own iers.conf (auto_max_age None)
    "SITE_DEFAULTS", "GEOMETRY_PATH", "SIDEREAL_RATE_ARCSEC_S",
    "MARKED_TRAVEL_DEG_DEFAULT", "AXIS_FROM_POLE_LIMIT_DEG", "_APPLEDOUBLE_PREFIX",
]
PW_ATTRS = [
    "solve_burst", "frame_ready", "discover_bursts", "MAX_FRAMES_PER_BURST",
    "BURST_QUIET_S", "latest_reading",
]

EXPECTED_THETA = 1.2068
EXPECTED_POLE_ERROR = 9.009
THETA_TOL = 0.005
POLE_TOL = 0.05
PAIR = "00h25m41s->00h30m46s"


def fail(msg):
    print(f"FAIL: {msg}", file=sys.stderr)
    sys.exit(1)


def main():
    analysis = Path(os.environ.get("ADP_ANALYSIS", ""))
    if not analysis.is_dir():
        fail(f"ADP_ANALYSIS not set or not a directory: {analysis}")

    sys.path.insert(0, str(analysis))
    try:
        import tracking_platesolve as tp
        import tracking_polarwatch as pw
    except ImportError as e:
        fail(f"import failed: {e}")

    for attr in TP_ATTRS:
        if not hasattr(tp, attr):
            fail(f"tracking_platesolve missing attribute: {attr}")
    for attr in PW_ATTRS:
        if not hasattr(pw, attr):
            fail(f"tracking_polarwatch missing attribute: {attr}")
    if "slew_marks_unix" not in inspect.signature(pw.latest_reading).parameters:
        fail("tracking_polarwatch.latest_reading missing slew_marks_unix parameter")
    for parameter in ("search_radius_deg", "name_check"):
        if parameter not in inspect.signature(tp.solve_frame).parameters:
            fail(f"tracking_platesolve.solve_frame missing parameter: {parameter}")

    for fname in ("platesolve_alignment.py", "polar_watch.py"):
        if not (analysis / fname).is_file():
            fail(f"missing {fname} in {analysis}")

    print("PASS: API check")

    fixture = analysis.parents[4] / "selftest" / "north-align"
    if not fixture.is_dir():
        fail(f"fixture directory not found: {fixture}")

    with tempfile.TemporaryDirectory(prefix="adp-selftest-") as tmp:
        out = Path(tmp)
        scripts = out / "scripts"
        scripts.mkdir()
        src_script = Path(__file__).resolve().parent / "solve_timelapse.py"
        if not src_script.is_file():
            fail(f"missing {src_script}")
        shutil.copy2(src_script, scripts / "solve_timelapse.py")

        t0 = time.time()
        cmd = [
            sys.executable, str(scripts / "solve_timelapse.py"),
            str(fixture),
            "--hint-ra", "5.2917",
            "--hint-dec", "45.943",
            "--geometry-file", str(out / "nonexistent.json"),
        ]
        env = dict(os.environ)
        env["ADP_ANALYSIS"] = str(analysis)

        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=300)
        except subprocess.TimeoutExpired:
            fail("replay timed out")
        elapsed = time.time() - t0

        if proc.returncode != 0:
            fail(f"replay exited {proc.returncode}\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")

        summary_file = out / "summary.json"
        if not summary_file.is_file():
            fail("summary.json not produced")
        summary = json.loads(summary_file.read_text())

        pairs = summary.get("pairs", {})
        if PAIR not in pairs:
            fail(f"pair {PAIR} not found in summary.json; got {list(pairs)}")

        pair_data = pairs[PAIR]
        theta = pair_data["theta_deg"][0]
        pole = pair_data["pole_error_deg"][0]

        bursts = summary.get("bursts", {})
        total_frames = 0
        solved_frames = 0
        for _b, d in bursts.items():
            total_frames += d.get("frames", 0)
            solved_frames += d.get("solved", 0)

        if total_frames != 10 or solved_frames != 10:
            fail(f"expected 10/10 solved, got {solved_frames}/{total_frames}")

        if abs(theta - EXPECTED_THETA) > THETA_TOL:
            fail(f"theta {theta:.4f} outside {THETA_TOL} of {EXPECTED_THETA}")
        if abs(pole - EXPECTED_POLE_ERROR) > POLE_TOL:
            fail(f"pole_error {pole:.4f} outside {POLE_TOL} of {EXPECTED_POLE_ERROR}")

        print(f"PASS: replay 10/10 solved, theta {theta:.4f} (expected {EXPECTED_THETA}), "
              f"pole_error {pole:.4f} (expected {EXPECTED_POLE_ERROR}), {elapsed:.1f}s")


if __name__ == "__main__":
    main()
