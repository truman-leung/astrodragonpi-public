#!/usr/bin/env python3
"""AstroDragonPi (ADP) travel camera (alpha).

Two printed ArUco markers (DICT_4X4_50): ID 0 on the FIXED base next to the camera,
ID 1 on the MOVING platform part.  The relative marker-centre vector in pixels is the
only measurement; the platform position along its marked travel is that vector
projected onto the calibrated start->end direction, scaled by --travel-mm.

Nothing here is verified on hardware yet: every hardware assumption (camera tool,
GPIO chip/line, exposure) is a flag or an environment override.

Exit codes: 0 ok, 1 runtime failure, 2 usage, 3 position outside the safe travel.
"""

from __future__ import annotations

import argparse
import atexit
import contextlib
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

import cv2
import numpy as np

PROG = "dragon-travel"

MARKER_DICT = cv2.aruco.DICT_4X4_50
FIXED_ID = 0
MOVING_ID = 1
MARKER_NAMES = {FIXED_ID: "0 (FIXED base)", MOVING_ID: "1 (MOVING platform)"}

DEFAULT_TRAVEL_MM = 130.0
DEFAULT_WIDTH = 1296
DEFAULT_HEIGHT = 972
DEFAULT_SHUTTER_US = 200_000
DEFAULT_GAIN = 4.0
DEFAULT_MARGIN_MM = 10.0
DEFAULT_BLINK_COUNT = 3
BLINK_ON_S = 0.25
BLINK_OFF_S = 0.25

CAPTURE_TIMEOUT_S = 30.0
# The libcamera-tools 'cam' backend needs longer: it writes several frames while
# auto-exposure/white balance settle and we keep the last one.
CAM_TIMEOUT_S = 60.0
CAM_FRAMES = 6
CAM_MIN_FRAME_US = 33333  # OV5647 at 1296x972 runs up to 30 fps; longer exposures need longer frames
# (kind, executable): 'cam' is the plain libcamera CLI from libcamera-tools.
CAPTURE_TOOLS = (("rpicam", "rpicam-still"), ("libcamera", "libcamera-still"), ("cam", "cam"))
GPIO_DEFAULT_CHIP = "gpiochip0"
GPIO_DEFAULT_LINE = 17
LED_CMD_TIMEOUT_S = 20.0
OFF_AXIS_WARN_MM = 3.0
GARBLED_STD = 0.5
MIN_SPAN_PX = 1.0

PDF_DPI = 300
A4_MM = (210.0, 297.0)


class Fail(Exception):
    """A runtime failure reported as `error: ...` with an exit code."""

    def __init__(self, message: str, code: int = 1):
        super().__init__(message)
        self.code = code


# --------------------------------------------------------------------------- time


def utc_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def default_snap_path() -> Path:
    return Path("/tmp") / f"astrodragonpi-travel-{utc_stamp()}.png"


# ---------------------------------------------------------------------- processes


def run_cmd(cmd: list[str], timeout: float = 15.0) -> tuple[int, str]:
    """Run a command, returning (returncode, stdout+stderr). 124 means timeout."""
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        raise Fail(f"{cmd[0]}: command not found")
    except PermissionError:
        raise Fail(f"{cmd[0]}: not executable")
    except subprocess.TimeoutExpired:
        return 124, f"timed out after {timeout:.0f} s"
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def stop_proc(proc: subprocess.Popen | None, timeout: float = 5.0) -> None:
    if proc is None or proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        try:
            proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            pass


# ---------------------------------------------------------------------------- LED

_active_leds: list["Led"] = []


def shutdown_leds() -> None:
    """Last-resort LED off (atexit, error paths): never leave the LED lit."""
    for led in list(_active_leds):
        try:
            led.off()
        except Exception:
            pass


atexit.register(shutdown_leds)


class Led:
    """GPIO LED through the libgpiod CLI, or through $ADP_LED_CMD.

    libgpiod v2 (`gpioset -c <chip> <line>=<value>`) holds the line until it is killed,
    so "on" is a background process and "off" is killing it plus a drive-low call.
    libgpiod v1 (`gpioset <chip> <line>=<value>`) exits immediately.

    ADP_LED_CMD replaces both commands with a shell-like template containing
    {state} (1 = on, 0 = off) and optionally {chip}/{line}, e.g.
    `ssh pi@zero.local gpioset -c gpiochip0 17={state}` when the camera and the LED
    live on a networked Pi Zero instead of this machine's GPIO.
    """

    def __init__(self, chip: str | None = None, line: int | None = None):
        env_chip = os.environ.get("ADP_LED_CHIP") or ""
        env_line = os.environ.get("ADP_LED_LINE") or ""
        self.chip = chip or env_chip or GPIO_DEFAULT_CHIP
        if line is not None:
            self.line = int(line)
        elif env_line.strip():
            try:
                self.line = int(env_line)
            except ValueError:
                raise Fail(f"ADP_LED_LINE={env_line!r}: not a GPIO line number")
        else:
            self.line = GPIO_DEFAULT_LINE
        self._hold: subprocess.Popen | None = None
        self._hold_err = None
        self._version: int | None = None
        _active_leds.append(self)

    # -- helpers

    @property
    def template(self) -> str:
        return os.environ.get("ADP_LED_CMD") or ""

    def template_command(self, state: int) -> list[str]:
        filled = (
            self.template.replace("{state}", str(state))
            .replace("{chip}", self.chip)
            .replace("{line}", str(self.line))
        )
        cmd = shlex.split(filled)
        if not cmd:
            raise Fail("ADP_LED_CMD is empty")
        return cmd

    def drive_template(self, state: int) -> None:
        cmd = self.template_command(state)
        rc, out = run_cmd(cmd, timeout=LED_CMD_TIMEOUT_S)
        if rc != 0:
            lines = [line.strip() for line in out.strip().splitlines()[-2:] if line.strip()]
            detail = " | ".join(lines)
            raise Fail(
                f"ADP_LED_CMD with state={state} failed (exit {rc}){': ' + detail if detail else ''}"
            )

    @property
    def gpioset(self) -> str:
        exe = shutil.which("gpioset")
        if not exe:
            raise Fail("gpioset not found: install libgpiod (pacman -S libgpiod), or use --no-led")
        return exe

    def version(self) -> int:
        if self.template:
            return 0
        if self._version is None:
            exe = self.gpioset
            _, help_text = run_cmd([exe, "--help"], timeout=10.0)
            _, ver_text = run_cmd([exe, "--version"], timeout=10.0)
            text = f"{help_text}\n{ver_text}"
            if "--chip" in text or re.search(r"\(libgpiod\)\s*v2", text):
                self._version = 2
            else:
                self._version = 1
        return self._version

    def describe(self) -> str:
        if self.template:
            return f"ADP_LED_CMD {self.template!r}"
        return f"{self.chip} line {self.line} (libgpiod v{self.version()})"

    def forget(self) -> None:
        """Leave the LED as it is: drop it from the atexit/error off list."""
        try:
            _active_leds.remove(self)
        except ValueError:
            pass

    # -- actions

    def on(self) -> None:
        if self.template:
            self.drive_template(1)
            return
        exe = self.gpioset
        if self.version() == 2:
            if self._hold is not None and self._hold.poll() is None:
                return
            self._hold_err = tempfile.TemporaryFile()
            self._hold = subprocess.Popen(
                [exe, "-c", self.chip, f"{self.line}=1"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=self._hold_err,
            )
            time.sleep(0.15)  # let the line be claimed before the capture starts
            rc = self._hold.poll()
            if rc is not None:
                msg = read_temp_text(self._hold_err)
                self._hold = None
                raise Fail(
                    f"gpioset could not drive {self.chip} line {self.line} high "
                    f"(exit {rc}){': ' + msg if msg else ''}"
                )
        else:
            rc, out = run_cmd([exe, self.chip, f"{self.line}=1"], timeout=10.0)
            if rc != 0:
                raise Fail(f"gpioset failed for {self.chip} line {self.line} (exit {rc}){': ' + out.strip() if out.strip() else ''}")

    def off(self) -> None:
        if self.template:
            self.drive_template(0)
            self.forget()
            return
        exe = self.gpioset
        if self.version() == 2:
            stop_proc(self._hold)
            self._hold = None
            # v2 latches only while it runs: --mode exit sets the value and returns.
            rc, _ = run_cmd([exe, "-c", self.chip, f"{self.line}=0", "-m", "exit"], timeout=10.0)
            if rc != 0:
                proc = subprocess.Popen(
                    [exe, "-c", self.chip, f"{self.line}=0"],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                time.sleep(0.2)
                stop_proc(proc)
        else:
            rc, out = run_cmd([exe, self.chip, f"{self.line}=0"], timeout=10.0)
            if rc != 0:
                raise Fail(f"gpioset failed for {self.chip} line {self.line} (exit {rc}){': ' + out.strip() if out.strip() else ''}")
        # the LED is off: drop out of the last-resort off list (a failed off stays listed)
        self.forget()


def read_temp_text(fh) -> str:
    if fh is None:
        return ""
    try:
        fh.seek(0)
        return fh.read().decode("utf-8", "replace").strip()
    except (OSError, ValueError):
        return ""


@contextlib.contextmanager
def led_session(enabled: bool):
    """LED on for the duration of the block, always driven off afterwards."""
    if not enabled:
        yield None
        return
    led = Led()
    led.on()
    try:
        yield led
    finally:
        try:
            led.off()
        except Fail as exc:
            print(f"{PROG}: warning: could not turn the LED off: {exc}", file=sys.stderr)


# ------------------------------------------------------------------------ capture


def capture_backend() -> tuple[str, str]:
    """First available capture tool as (kind, executable)."""
    for kind, name in CAPTURE_TOOLS:
        exe = shutil.which(name)
        if exe:
            return kind, exe
    raise Fail(
        "no camera tool found: install rpicam-apps (rpicam-still) or libcamera-apps "
        "(libcamera-still), or libcamera-tools (cam), or set ADP_CAPTURE_CMD"
    )


def capture_tool() -> str:
    return capture_backend()[1]


def capture_kind() -> str:
    """'template' | 'rpicam' | 'libcamera' | 'cam'."""
    if os.environ.get("ADP_CAPTURE_CMD"):
        return "template"
    return capture_backend()[0]


_cam_note_printed = False


def note_cam_exposure(settings: dict) -> None:
    """Say once per run which exposure mode the 'cam' backend uses."""
    global _cam_note_printed
    if _cam_note_printed:
        return
    _cam_note_printed = True
    if settings["manual_exposure"]:
        mode = (f"manual exposure {settings['shutter_us']} us, gain {settings['gain']:g} "
                "(capture script; applied from about frame 4)")
    else:
        mode = "auto exposure/white balance (pass --shutter-us/--gain for manual exposure)"
    print(f"{PROG}: note: 'cam' backend uses {mode} (alpha)", file=sys.stderr)


def settings_from_args(args) -> dict:
    template = os.environ.get("ADP_CAPTURE_CMD") or ""
    return {
        "tool": "ADP_CAPTURE_CMD" if template else os.path.basename(capture_tool()),
        "width": int(args.width),
        "height": int(args.height),
        "shutter_us": int(args.shutter_us) if args.shutter_us is not None else DEFAULT_SHUTTER_US,
        "gain": float(args.gain) if args.gain is not None else DEFAULT_GAIN,
        # 'cam' stays on auto exposure unless one of the two is given explicitly.
        "manual_exposure": args.shutter_us is not None or args.gain is not None,
    }


def write_cam_script(path: Path, settings: dict) -> Path:
    """libcamera 'cam' capture script for manual exposure (format verified on the Pi, 2026-10-25:
    ExposureTime 500000 / AnalogueGain 8 took effect from frame 4, frame rate 2 fps)."""
    shutter = settings["shutter_us"]
    lines = ["frames:", "  - 0:", "      AeEnable: false",
             f"      ExposureTime: {shutter}", f"      AnalogueGain: {settings['gain']:g}"]
    if shutter > CAM_MIN_FRAME_US:  # longer than one sensor frame: stretch the frame to fit it
        lines.append(f"      FrameDurationLimits: [{shutter}, {shutter}]")
    path.write_text("\n".join(lines) + "\n")
    return path


def capture_command(out_path: Path, settings: dict, cam_script: Path | None = None) -> list[str]:
    """Capture command line: ADP_CAPTURE_CMD (with {out} etc.) or the detected tool."""
    template = os.environ.get("ADP_CAPTURE_CMD") or ""
    if template:
        filled = template
        for key, value in (
            ("{out}", str(out_path)),
            ("{width}", str(settings["width"])),
            ("{height}", str(settings["height"])),
            ("{shutter_us}", str(settings["shutter_us"])),
            ("{gain}", str(settings["gain"])),
        ):
            filled = filled.replace(key, value)
        cmd = shlex.split(filled)
        if not cmd:
            raise Fail("ADP_CAPTURE_CMD is empty")
        return cmd
    kind, exe = capture_backend()
    if kind == "cam":
        # libcamera-tools 'cam': N stills as PPM into out_path (the frame-#.ppm pattern),
        # auto exposure only, no shutter/gain options without a capture script.
        # --capture[=count] and --file[=name] take OPTIONAL values, which getopt only accepts attached
        # ("--capture=6"); "-C 6" made cam print its help and exit 1 (verified on the Pi, 2026-10-25).
        cmd = [
            exe,
            "-c",
            "1",
            f"--capture={CAM_FRAMES}",
            "-s",
            f"role=still,width={settings['width']},height={settings['height']},pixelformat=BGR888",
            f"--file={out_path}",
        ]
        if cam_script is not None:
            cmd.append(f"--script={cam_script}")
        return cmd
    return [
        exe,
        "-n",
        "--immediate",
        "-e",
        "png",
        "--width",
        str(settings["width"]),
        "--height",
        str(settings["height"]),
        "--shutter",
        str(settings["shutter_us"]),
        "--gain",
        str(settings["gain"]),
        "-o",
        str(out_path),
    ]


def save_last_ppm(tmpdir: Path, out_path: Path) -> None:
    """Keep the last frame 'cam' wrote (the first ones are not settled) as out_path."""
    frames = sorted(p for p in tmpdir.iterdir() if p.suffix.lower() == ".ppm")
    if not frames:
        raise Fail(f"cam wrote no frames into {tmpdir}")
    last = max(frames, key=lambda p: (p.stat().st_mtime_ns, p.name))
    image = cv2.imread(str(last), cv2.IMREAD_COLOR)
    if image is None:
        raise Fail(f"{last}: cannot decode the cam frame")
    if not cv2.imwrite(str(out_path), image):
        raise Fail(f"{out_path}: cannot write the frame (unsupported extension?)")


def capture_image(out_path: Path, settings: dict) -> Path:
    """Capture one frame to out_path.  Raises Fail with the tool's own error text.

    'cam' cannot write the requested format: it writes PPM frames into a temporary
    directory and the last one is converted to out_path.
    """
    out_path = Path(out_path)
    try:
        out_path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise Fail(f"{out_path.parent}: cannot create directory ({exc})")
    kind = capture_kind()
    tmpdir: Path | None = None
    if kind == "cam":
        tmpdir = Path(tempfile.mkdtemp(prefix="astrodragonpi-travel-cam."))
        target = tmpdir / "frame-#.ppm"
        cam_script = write_cam_script(tmpdir / "exposure.yaml", settings) if settings["manual_exposure"] else None
        timeout = CAM_TIMEOUT_S + (CAM_FRAMES * settings["shutter_us"] / 1e6 if cam_script else 0.0)
        note_cam_exposure(settings)
    else:
        cam_script = None
        target = out_path
        timeout = max(CAPTURE_TIMEOUT_S, settings["shutter_us"] / 1e6 + 25.0)
    try:
        cmd = capture_command(target, settings, cam_script)
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        except FileNotFoundError:
            raise Fail(f"{cmd[0]}: command not found")
        except subprocess.TimeoutExpired:
            raise Fail(f"capture timed out after {timeout:.0f} s: {' '.join(cmd)}")
        if proc.returncode != 0:
            tail = (proc.stderr.strip() or proc.stdout.strip()).splitlines()[-3:]
            detail = " | ".join(line.strip() for line in tail if line.strip())
            raise Fail(f"capture failed (exit {proc.returncode}){': ' + detail if detail else ''}")
        if tmpdir is not None:
            save_last_ppm(tmpdir, out_path)
        elif not out_path.is_file() or out_path.stat().st_size == 0:
            raise Fail(f"capture wrote no data to {out_path}")
    finally:
        if tmpdir is not None:
            shutil.rmtree(tmpdir, ignore_errors=True)
    return out_path


def get_frame(args) -> tuple[Path, dict | None]:
    """Return (image_path, capture_settings).  --image never touches hardware."""
    image = getattr(args, "image", None)
    if image:
        path = Path(image)
        if not path.is_file():
            raise Fail(f"{path}: no such image")
        return path, None
    settings = settings_from_args(args)
    out = Path(getattr(args, "out", "") or default_snap_path())
    with led_session(enabled=not getattr(args, "no_led", False)):
        capture_image(out, settings)
    return out, settings


def load_frame(path: Path) -> np.ndarray:
    image = cv2.imread(str(path), cv2.IMREAD_COLOR)
    if image is None:
        raise Fail(f"{path}: cannot decode image (expected PNG/JPEG)")
    return image


# ----------------------------------------------------------------------- markers

_detector: cv2.aruco.ArucoDetector | None = None


def detector() -> cv2.aruco.ArucoDetector:
    global _detector
    if _detector is None:
        params = cv2.aruco.DetectorParameters()
        params.cornerRefinementMethod = cv2.aruco.CORNER_REFINE_SUBPIX
        params.cornerRefinementWinSize = 5
        params.cornerRefinementMaxIterations = 50
        params.cornerRefinementMinAccuracy = 0.01
        params.minMarkerPerimeterRate = 0.02
        _detector = cv2.aruco.ArucoDetector(
            cv2.aruco.getPredefinedDictionary(MARKER_DICT), params
        )
    return _detector


def detect_markers(image: np.ndarray) -> dict[int, dict]:
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
    corners, ids, _ = detector().detectMarkers(gray)
    found: dict[int, dict] = {}
    if ids is None:
        return found
    for quad, marker_id in zip(corners, ids.ravel().tolist()):
        pts = np.asarray(quad, dtype=np.float64).reshape(4, 2)
        sides = [float(np.linalg.norm(pts[i] - pts[(i + 1) % 4])) for i in range(4)]
        found[int(marker_id)] = {
            "center_px": pts.mean(axis=0),
            "corners_px": pts,
            "side_px": float(np.mean(sides)),
        }
    return found


def require_markers(found: dict[int, dict]) -> None:
    missing = [i for i in (FIXED_ID, MOVING_ID) if i not in found]
    if not missing:
        return
    seen = ", ".join(str(i) for i in sorted(found)) or "none"
    names = ", ".join(MARKER_NAMES[i] for i in missing)
    raise Fail(
        f"marker {names} not detected (ids seen: {seen}): "
        "check the LED, the focus and that both markers are in the frame"
    )


def endpoint_vector(found: dict[int, dict]) -> np.ndarray:
    return found[MOVING_ID]["center_px"] - found[FIXED_ID]["center_px"]


# -------------------------------------------------------------------- calibration


def cal_path() -> Path:
    override = os.environ.get("ADP_TRAVEL_CAL") or ""
    if override:
        return Path(override)
    return Path(os.path.expanduser("~")) / ".config" / "astrodragonpi" / "travel_calibration.json"


def read_cal_file(required: bool) -> dict:
    path = cal_path()
    if not path.is_file():
        if required:
            raise Fail(
                f"no calibration at {path}: run '{PROG} calibrate start' and '{PROG} calibrate end'"
            )
        return {}
    try:
        data = json.loads(path.read_text())
    except OSError as exc:
        raise Fail(f"{path}: cannot read calibration ({exc})")
    except json.JSONDecodeError as exc:
        raise Fail(f"{path}: calibration is not valid JSON ({exc})")
    if not isinstance(data, dict):
        raise Fail(f"{path}: calibration is not a JSON object")
    return data


def write_cal_file(data: dict) -> None:
    path = cal_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
        os.replace(tmp, path)
        os.chmod(path, 0o644)
    except OSError as exc:
        raise Fail(f"{path}: cannot write calibration ({exc})")


def require_endpoints(cal: dict) -> None:
    missing = [which for which in ("start", "end") if not cal.get(which)]
    if missing:
        raise Fail(
            "calibration incomplete: run "
            + " and ".join(f"'{PROG} calibrate {which}'" for which in missing)
        )


def travel_mm(cal: dict) -> float:
    try:
        value = float(cal.get("travel_mm", DEFAULT_TRAVEL_MM))
    except (TypeError, ValueError):
        value = DEFAULT_TRAVEL_MM
    if value <= 0:
        raise Fail(f"calibration travel_mm is {value:g}: must be positive")
    return value


def entry_from_detection(found: dict[int, dict], image: np.ndarray, source: dict) -> dict:
    fixed = found[FIXED_ID]
    moving = found[MOVING_ID]
    vector = endpoint_vector(found)
    return {
        "vector_px": [float(vector[0]), float(vector[1])],
        "fixed": {
            "center_px": [float(x) for x in fixed["center_px"]],
            "corners_px": fixed["corners_px"].tolist(),
            "side_px": fixed["side_px"],
        },
        "moving": {
            "center_px": [float(x) for x in moving["center_px"]],
            "corners_px": moving["corners_px"].tolist(),
            "side_px": moving["side_px"],
        },
        "image_size": [int(image.shape[1]), int(image.shape[0])],
        "source": source,
        "time_utc": utc_iso(),
    }


# ------------------------------------------------------------------------ geometry


def status_for(position_mm: float, travel: float, margin_mm: float) -> str:
    if position_mm < 0.0:
        return "before_start"
    if position_mm > travel:
        return "past_end"
    if position_mm <= margin_mm:
        return "near_start"
    if position_mm >= travel - margin_mm:
        return "near_end"
    return "ok"


def measure(cal: dict, found: dict[int, dict], margin_mm: float) -> dict:
    v_start = np.asarray(cal["start"]["vector_px"], dtype=np.float64)
    v_end = np.asarray(cal["end"]["vector_px"], dtype=np.float64)
    delta = v_end - v_start
    span_px = float(np.hypot(delta[0], delta[1]))
    travel = travel_mm(cal)
    if span_px < MIN_SPAN_PX:
        raise Fail(
            f"calibrated travel span is {span_px:.2f} px: recalibrate start and end "
            "(markers overlapping in the image?)"
        )
    unit = delta / span_px
    offset = endpoint_vector(found) - v_start
    along_px = float(offset @ unit)
    perp_px = float(np.hypot(*(offset - along_px * unit)))
    px_to_mm = travel / span_px
    position = along_px * px_to_mm
    off_axis = perp_px * px_to_mm
    return {
        "position_mm": position,
        "percent": 100.0 * position / travel,
        "remaining_mm": travel - position,
        "travel_mm": travel,
        "off_axis_mm": off_axis,
        "span_px": span_px,
        "px_per_mm": span_px / travel,
        "status": status_for(position, travel, margin_mm),
    }


def check_image_size(cal: dict, image: np.ndarray) -> None:
    expected = cal.get("image_size")
    size = [int(image.shape[1]), int(image.shape[0])]
    if isinstance(expected, list) and len(expected) == 2 and expected != size:
        print(
            f"{PROG}: warning: frame is {size[0]}x{size[1]} but was calibrated on "
            f"{expected[0]}x{expected[1]}: the scale changed, recalibrate or keep the same size",
            file=sys.stderr,
        )


def print_cal(cal: dict) -> None:
    print(f"calibration: {cal_path()}")
    print(f"travel_mm: {float(cal.get('travel_mm', DEFAULT_TRAVEL_MM)):g}")
    if cal.get("image_size"):
        print(f"image_size: {cal['image_size'][0]}x{cal['image_size'][1]}")
    for which in ("start", "end"):
        entry = cal.get(which)
        if not entry:
            print(f"{which}: not calibrated")
            continue
        vec = entry.get("vector_px") or [float("nan"), float("nan")]
        fixed = entry.get("fixed", {})
        moving = entry.get("moving", {})
        source = entry.get("source", {})
        src = source.get("image") or source.get("capture", {}).get("tool") or "?"
        print(
            f"{which}: vector_px ({vec[0]:+.2f}, {vec[1]:+.2f}), "
            f"sides {fixed.get('side_px', float('nan')):.1f}/"
            f"{moving.get('side_px', float('nan')):.1f} px, "
            f"{entry.get('time_utc', '?')}, from {src}"
        )
    if cal.get("start") and cal.get("end"):
        v0 = np.asarray(cal["start"]["vector_px"], dtype=np.float64)
        v1 = np.asarray(cal["end"]["vector_px"], dtype=np.float64)
        span = float(np.hypot(*(v1 - v0)))
        travel = float(cal.get("travel_mm", DEFAULT_TRAVEL_MM))
        rate = span / travel if travel else float("nan")
        print(f"span_px: {span:.2f} ({rate:.3f} px/mm over {travel:g} mm)")


# ----------------------------------------------------------------------------- LED CLI


def cmd_led(args) -> int:
    led = Led(chip=args.gpio_chip, line=args.gpio_line)
    action = args.action
    if action == "on":
        if led.template:
            led.on()
            led.forget()  # the template owns the line now; 'led off' turns it off
            print(f"LED on: {led.describe()}")
            return 0
        if led.version() == 2:
            led.on()
            print(f"LED on: {led.describe()} (holding the line; Ctrl-C turns it off)")
            try:
                while True:
                    time.sleep(3600)
            except KeyboardInterrupt:
                pass
            finally:
                led.off()
            print("LED off")
            return 0
        led.on()
        led.forget()  # nothing to hold: leave whatever state gpioset left
        print(f"LED on: {led.describe()} (libgpiod v1 releases the line when gpioset exits)")
        return 0
    if action == "off":
        led.off()
        print(f"LED off: {led.describe()}")
        return 0
    count = args.count
    if count < 1:
        raise Fail("--count must be >= 1", code=2)
    print(f"LED blinking {count}x on {led.describe()}")
    try:
        for _ in range(count):
            led.on()
            time.sleep(BLINK_ON_S)
            led.off()
            time.sleep(BLINK_OFF_S)
    finally:
        led.off()
    print("LED off")
    return 0


# ---------------------------------------------------------------------- snap/camera


def cmd_snap(args) -> int:
    settings = settings_from_args(args)
    out = Path(args.out) if args.out else default_snap_path()
    with led_session(enabled=not args.no_led):
        capture_image(out, settings)
    print(out)
    return 0


def cmd_check_camera(args) -> int:
    frames = args.frames
    if frames < 1:
        raise Fail("--frames must be >= 1", code=2)
    settings = settings_from_args(args)
    tmpdir = Path(tempfile.mkdtemp(prefix="astrodragonpi-travel-check."))
    ok = failed = garbled = 0
    try:
        with led_session(enabled=not args.no_led):
            for index in range(1, frames + 1):
                out = tmpdir / f"{index:04d}.png"
                try:
                    capture_image(out, settings)
                except Fail as exc:
                    failed += 1
                    print(f"frame {index}/{frames}: FAILED ({exc})")
                    continue
                try:
                    image = load_frame(out)
                except Fail as exc:
                    garbled += 1
                    print(f"frame {index}/{frames}: GARBLED ({exc})")
                    continue
                gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
                mean = float(gray.mean())
                std = float(gray.std())
                size = f"{image.shape[1]}x{image.shape[0]}"
                if std < GARBLED_STD:
                    garbled += 1
                    print(f"frame {index}/{frames}: GARBLED (uniform {size} image, mean {mean:.1f}, std {std:.2f})")
                    continue
                ok += 1
                print(f"frame {index}/{frames}: ok ({size}, mean {mean:.1f}, std {std:.1f})")
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
    print(f"{frames} frames: {ok} ok, {failed} failed, {garbled} garbled")
    return 0 if failed == 0 and garbled == 0 else 1


# ---------------------------------------------------------------------- calibrate


def cmd_calibrate(args) -> int:
    if args.which == "show":
        cal = read_cal_file(required=True)
        print_cal(cal)
        return 0

    path, settings = get_frame(args)
    image = load_frame(path)
    found = detect_markers(image)
    require_markers(found)

    cal = read_cal_file(required=False)
    source = {"image": str(path), "capture": settings or {"source": "image"}}
    cal[args.which] = entry_from_detection(found, image, source)
    cal["version"] = 1
    cal["image_size"] = [int(image.shape[1]), int(image.shape[0])]
    if args.travel_mm is not None:
        cal["travel_mm"] = float(args.travel_mm)
    cal.setdefault("travel_mm", DEFAULT_TRAVEL_MM)
    write_cal_file(cal)

    vector = endpoint_vector(found)
    print(
        f"calibrate {args.which}: vector_px ({vector[0]:+.2f}, {vector[1]:+.2f}), "
        f"marker sides {found[FIXED_ID]['side_px']:.1f}/{found[MOVING_ID]['side_px']:.1f} px, "
        f"image {image.shape[1]}x{image.shape[0]} -> {cal_path()}"
    )
    if cal.get("start") and cal.get("end"):
        v0 = np.asarray(cal["start"]["vector_px"], dtype=np.float64)
        v1 = np.asarray(cal["end"]["vector_px"], dtype=np.float64)
        span = float(np.hypot(*(v1 - v0)))
        print(f"travel span {span:.2f} px for {travel_mm(cal):g} mm ({span / travel_mm(cal):.3f} px/mm)")
    return 0


# -------------------------------------------------------------------------- where


def where_once(args, cal: dict, margin_mm: float, keep_image: bool) -> tuple[dict, Path, bool]:
    path, _ = get_frame(args)
    image = load_frame(path)
    check_image_size(cal, image)
    found = detect_markers(image)
    require_markers(found)
    result = measure(cal, found, margin_mm)
    payload = {
        "position_mm": round(result["position_mm"], 3),
        "percent": round(result["percent"], 2),
        "remaining_mm": round(result["remaining_mm"], 3),
        "travel_mm": result["travel_mm"],
        "off_axis_mm": round(result["off_axis_mm"], 3),
        "status": result["status"],
        "time_utc": utc_iso(),
        "image": str(path) if keep_image else None,
        "markers_px": {
            str(FIXED_ID): round(found[FIXED_ID]["side_px"], 2),
            str(MOVING_ID): round(found[MOVING_ID]["side_px"], 2),
        },
    }
    return payload, path, bool(getattr(args, "image", None))


def warn_off_axis(payload: dict) -> None:
    if payload["off_axis_mm"] > OFF_AXIS_WARN_MM:
        print(
            f"{PROG}: warning: off-axis {payload['off_axis_mm']:.1f} mm "
            f"(limit {OFF_AXIS_WARN_MM:g} mm): camera or a marker moved: recalibrate",
            file=sys.stderr,
        )


def format_line(payload: dict) -> str:
    return (
        f"at {payload['position_mm']:.1f} mm ({payload['percent']:.1f} %), "
        f"{payload['remaining_mm']:.1f} mm left, "
        f"off-axis {payload['off_axis_mm']:.1f} mm, {payload['status']}"
    )


def cmd_where(args) -> int:
    cal = read_cal_file(required=True)
    require_endpoints(cal)
    payload, _, _ = where_once(args, cal, float(args.margin_mm), keep_image=True)
    warn_off_axis(payload)
    if args.json:
        print(json.dumps(payload, sort_keys=True))
    else:
        print(format_line(payload))
    return 3 if payload["status"] in ("before_start", "past_end") else 0


# -------------------------------------------------------------------------- watch


def notify(title: str, body: str) -> bool:
    exe = shutil.which("notify-send")
    if not exe:
        return False
    env = dict(os.environ)
    env.setdefault("DISPLAY", ":0")
    try:
        subprocess.run([exe, title, body], env=env, capture_output=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return True


def cmd_watch(args) -> int:
    cal = read_cal_file(required=True)
    require_endpoints(cal)
    interval = max(1.0, float(args.interval))
    margin = float(args.warn_mm)
    print(f"watching every {interval:g} s (Ctrl-C stops)")
    last_status = None
    while True:
        captured: Path | None = None
        try:
            payload, path, from_image = where_once(args, cal, margin, keep_image=False)
            if not from_image:
                captured = path
            warn_off_axis(payload)
            print(f"{payload['time_utc']} {format_line(payload)}", flush=True)
            status = payload["status"]
            if status != last_status:
                if status != "ok":
                    notify(
                        f"ADP travel camera: {status}",
                        f"platform {payload['position_mm']:.1f} mm of {payload['travel_mm']:g} mm "
                        f"({payload['percent']:.1f} %), {payload['remaining_mm']:.1f} mm left",
                    )
                last_status = status
        except Fail as exc:
            print(f"{utc_iso()} error: {exc}", file=sys.stderr, flush=True)
        finally:
            if captured is not None:
                try:
                    captured.unlink()
                except OSError:
                    pass
        try:
            time.sleep(interval)
        except KeyboardInterrupt:
            print("stopped")
            return 0


# ------------------------------------------------------------------------ markers PDF


def mm_px(mm: float) -> int:
    return int(round(mm * PDF_DPI / 25.4))


def load_font(size: int):
    from PIL import ImageFont

    for candidate in (
        "/usr/share/fonts/TTF/DejaVuSans.ttf",
        "/usr/share/fonts/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/System/Library/Fonts/Supplemental/Arial.ttf",
        "/Library/Fonts/Arial.ttf",
        "/System/Library/Fonts/Helvetica.ttc",
    ):
        try:
            return ImageFont.truetype(candidate, size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # Pillow < 10.1
        return ImageFont.load_default()


def dashed_rect(draw, box: list[int], dash: int = 18, gap: int = 12, width: int = 2) -> None:
    """Dashed rectangle: a cut line that survives bilevel printing."""
    left, top, right, bottom = box
    for x0 in range(left, right, dash + gap):
        x1 = min(x0 + dash, right)
        draw.line([x0, top, x1, top], fill=0, width=width)
        draw.line([x0, bottom, x1, bottom], fill=0, width=width)
    for y0 in range(top, bottom, dash + gap):
        y1 = min(y0 + dash, bottom)
        draw.line([left, y0, left, y1], fill=0, width=width)
        draw.line([right, y0, right, y1], fill=0, width=width)


def cmd_markers(args) -> int:
    from PIL import Image, ImageDraw

    size_mm = float(args.size_mm)
    if not 10.0 <= size_mm <= 40.0:
        raise Fail("--size-mm must be between 10 and 40 (two markers must fit on A4)", code=2)
    out = Path(args.out) if args.out else Path("travel_markers.pdf")

    page_w, page_h = mm_px(A4_MM[0]), mm_px(A4_MM[1])
    # Bilevel: Pillow writes mode "1" PDFs lossless (CCITT G4), L/RGB become JPEG.
    page = Image.new("1", (page_w, page_h), 1)
    draw = ImageDraw.Draw(page)
    font_title = load_font(48)
    font_label = load_font(40)
    font_small = load_font(30)

    size_px = int(round(size_mm * PDF_DPI / 25.4))
    dictionary = cv2.aruco.getPredefinedDictionary(MARKER_DICT)
    centre_x = page_w // 2
    quiet_px = mm_px(15.0)
    bar_px = mm_px(50.0)

    y = mm_px(30)
    draw.text((centre_x, y), "ADP travel camera markers (alpha)", font=font_title, fill=0, anchor="mm")
    for line in (
        "Print at 100 % (no fit-to-page). Check the 50 mm bar at the bottom with a ruler.",
        f"ArUco DICT_4X4_50, marker {size_mm:g} mm = outer black border side ({size_px} px at {PDF_DPI} dpi)",
        "0 = FIXED base (next to the camera), 1 = MOVING platform",
    ):
        y += mm_px(8)
        draw.text((centre_x, y), line, font=font_small, fill=0, anchor="mm")

    def place(marker_id: int, label: str, top_mm: float) -> None:
        marker = cv2.aruco.generateImageMarker(dictionary, marker_id, size_px)
        tile = Image.fromarray(marker).convert("1", dither=Image.Dither.NONE)
        top = mm_px(top_mm)
        left = centre_x - size_px // 2
        dashed_rect(
            draw, [left - quiet_px, top - quiet_px, left + size_px + quiet_px, top + size_px + quiet_px]
        )
        page.paste(tile, (left, top))
        # labels stay outside the cut line: nothing may sit in the quiet zone
        draw.text(
            (centre_x, top + size_px + quiet_px + mm_px(8)),
            label,
            font=font_label,
            fill=0,
            anchor="mm",
        )
        draw.text(
            (centre_x, top + size_px + quiet_px + mm_px(16)),
            f"cut on the dashed line: {quiet_px * 25.4 / PDF_DPI:.0f} mm white quiet zone",
            font=font_small,
            fill=0,
            anchor="mm",
        )

    # Vertical layout: quiet zone 15 mm + label + sub-label + gap fits in 60 mm.
    top0 = 76.0
    top1 = top0 + size_mm + 60.0
    place(FIXED_ID, "0  FIXED base", top0)
    place(MOVING_ID, "1  MOVING platform", top1)

    bar_y = mm_px(max(241.0, top1 + size_mm + 45.0))
    bar_x0 = centre_x - bar_px // 2
    bar_h = mm_px(4.0)
    draw.rectangle([bar_x0, bar_y, bar_x0 + bar_px, bar_y + bar_h], fill=0)
    for tick in range(0, 51, 10):
        x = bar_x0 + mm_px(tick)
        draw.line([x, bar_y - mm_px(3), x, bar_y], fill=0, width=3)
        draw.text((x, bar_y + mm_px(10)), str(tick), font=font_small, fill=0, anchor="mm")
    draw.text(
        (centre_x, bar_y + mm_px(21)),
        "50 mm scale bar: if it measures 50 mm with a ruler the print is 1:1",
        font=font_small,
        fill=0,
        anchor="mm",
    )
    draw.text(
        (centre_x, page_h - mm_px(8)),
        f"generated {utc_iso()} by {PROG} markers --size-mm {size_mm:g}",
        font=font_small,
        fill=0,
        anchor="mm",
    )

    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        page.save(out, "PDF", resolution=float(PDF_DPI))
    except OSError as exc:
        raise Fail(f"{out}: cannot write PDF ({exc})")
    print(out)
    print(
        f"A4 {A4_MM[0]:g}x{A4_MM[1]:g} mm at {PDF_DPI} dpi ({page_w}x{page_h} px), "
        f"marker {size_mm:g} mm = {size_px} px",
        file=sys.stderr,
    )
    return 0


# ---------------------------------------------------------------------------- CLI


def add_gpio_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--gpio-chip",
        metavar="CHIP",
        help=f"GPIO chip name (default {GPIO_DEFAULT_CHIP} or ADP_LED_CHIP)",
    )
    parser.add_argument(
        "--gpio-line",
        type=int,
        metavar="N",
        help=f"GPIO line offset (default {GPIO_DEFAULT_LINE} or ADP_LED_LINE)",
    )


def add_capture_args(parser: argparse.ArgumentParser, *, image: bool = False) -> None:
    if image:
        parser.add_argument(
            "--image",
            metavar="PATH",
            help="measure an existing image instead of capturing (never touches hardware)",
        )
    parser.add_argument("--width", type=int, default=DEFAULT_WIDTH, help=f"capture width (default {DEFAULT_WIDTH})")
    parser.add_argument("--height", type=int, default=DEFAULT_HEIGHT, help=f"capture height (default {DEFAULT_HEIGHT})")
    parser.add_argument(
        "--shutter-us",
        type=int,
        default=None,
        help=f"exposure in microseconds (rpicam default {DEFAULT_SHUTTER_US}; the cam backend uses auto "
             "exposure unless this or --gain is given)",
    )
    parser.add_argument(
        "--gain",
        type=float,
        default=None,
        help=f"analogue gain (rpicam default {DEFAULT_GAIN:g}; giving it switches the cam backend to manual)",
    )
    parser.add_argument("--no-led", action="store_true", help="do not drive the LED during the capture")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=PROG,
        description="ADP travel camera (alpha): platform position from two ArUco markers.",
        epilog=(
            "exit codes: 0 ok, 1 runtime failure, 2 usage, 3 position before_start/past_end.\n"
            "\n"
            "environment:\n"
            "  ADP_TRAVEL_CAL     calibration file "
            "(default ~/.config/astrodragonpi/travel_calibration.json)\n"
            "  ADP_CAPTURE_CMD    full capture command template, replaces the camera tool;\n"
            "                         placeholders {out} {width} {height} {shutter_us} {gain}\n"
            "  ADP_LED_CMD        LED command template, replaces the local gpioset calls;\n"
            "                         {state} is 1 for on and 0 for off, {chip}/{line} also\n"
            "                         available, e.g. ssh pi@zero.local gpioset -c gpiochip0 17={state}\n"
            "  ADP_LED_CHIP       GPIO chip for the local LED (default gpiochip0)\n"
            "  ADP_LED_LINE       GPIO line for the local LED (default 17)\n"
            "\n"
            "capture: rpicam-still (rpicam-apps), else libcamera-still (libcamera-apps), else\n"
            "  'cam' (libcamera-tools). 'cam' runs\n"
            f"  cam -c 1 --capture={CAM_FRAMES} -s role=still,width=W,height=H,pixelformat=BGR888 --file=<tmp>/frame-#.ppm\n"
            "  keeps the last frame (auto exposure/white balance need a few frames). With --shutter-us\n"
            "  or --gain it writes a capture script (AeEnable false, ExposureTime, AnalogueGain) and\n"
            "  passes --script=, so long night exposures work. ADP_CAPTURE_CMD beats all three.\n"
            "The LED is always driven off at the end, including after a capture failure or Ctrl-C."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")
    sub.required = True

    led = sub.add_parser("led", help="drive the illumination LED on GPIO17")
    led.add_argument("action", choices=("on", "off", "blink"), help="on holds the line until Ctrl-C (libgpiod v2)")
    led.add_argument("--count", type=int, default=DEFAULT_BLINK_COUNT, help=f"blink count (default {DEFAULT_BLINK_COUNT})")
    add_gpio_args(led)
    led.set_defaults(func=cmd_led)

    snap = sub.add_parser("snap", help="LED on, capture one frame, LED off")
    snap.add_argument("--out", metavar="PATH", help="output PNG (default /tmp/astrodragonpi-travel-<utc>.png)")
    add_capture_args(snap)
    snap.set_defaults(func=cmd_snap)

    check = sub.add_parser("check-camera", help="capture N frames and report failures")
    check.add_argument("--frames", type=int, default=20, help="frames to capture (default 20)")
    add_capture_args(check)
    check.set_defaults(func=cmd_check_camera)

    cal = sub.add_parser("calibrate", help="record the platform at the start or end of its travel")
    cal.add_argument("which", choices=("start", "end", "show"), help="start/end record the position, show prints it")
    cal.add_argument(
        "--travel-mm",
        type=float,
        default=None,
        help=f"travel length in mm stored in the calibration (default {DEFAULT_TRAVEL_MM:g})",
    )
    add_capture_args(cal, image=True)
    cal.set_defaults(func=cmd_calibrate)

    where = sub.add_parser("where", help="report the platform position")
    where.add_argument("--json", action="store_true", help="machine-readable one-line JSON")
    where.add_argument(
        "--margin-mm",
        type=float,
        default=DEFAULT_MARGIN_MM,
        help=f"near_start/near_end margin (default {DEFAULT_MARGIN_MM:g} mm)",
    )
    add_capture_args(where, image=True)
    where.set_defaults(func=cmd_where)

    watch = sub.add_parser("watch", help="repeat 'where' and notify near the travel ends")
    watch.add_argument("--interval", type=float, default=60.0, help="seconds between readings (default 60)")
    watch.add_argument(
        "--warn-mm",
        type=float,
        default=DEFAULT_MARGIN_MM,
        help=f"margin that counts as near the end (default {DEFAULT_MARGIN_MM:g} mm)",
    )
    add_capture_args(watch, image=True)
    watch.set_defaults(func=cmd_watch)

    markers = sub.add_parser("markers", help="write the printable marker sheet (A4 PDF)")
    markers.add_argument("--out", metavar="PATH", help="output PDF (default ./travel_markers.pdf)")
    markers.add_argument("--size-mm", type=float, default=30.0, help="marker size in mm (default 30)")
    markers.set_defaults(func=cmd_markers)

    return parser


_TERMINATED = False


def _terminate(signum, _frame) -> None:
    """SIGTERM/SIGHUP end the run like Ctrl-C, so ``finally`` and atexit drive the LED off.

    Python's default action for these signals kills the process without running either. Only the
    first one is acted on: a repeat must not interrupt the LED shutdown that the first one started.
    """
    global _TERMINATED
    if _TERMINATED:
        return
    _TERMINATED = True
    raise KeyboardInterrupt


def _install_signal_handlers() -> None:
    for name in ("SIGTERM", "SIGHUP"):
        try:
            signal.signal(getattr(signal, name), _terminate)
        except (AttributeError, ValueError, OSError):
            pass                    # not the main thread, or the signal does not exist here


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    _install_signal_handlers()
    try:
        return args.func(args)
    except Fail as exc:
        print(f"{PROG}: error: {exc}", file=sys.stderr)
        return exc.code
    except KeyboardInterrupt:
        print(f"{PROG}: interrupted", file=sys.stderr)
        return 130
    finally:
        shutdown_leds()


if __name__ == "__main__":
    sys.exit(main())
