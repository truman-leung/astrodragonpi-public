"""align_slew: the interrupt path (SIGTERM/SIGHUP -> both Off + exit 130) and the external-STOP abort.

``slew_move`` is exercised in-process with the INDI helpers monkeypatched (the exact press loop), and
the installed signal handler is exercised once directly and once through a real subprocess with fake
``indi_getprop``/``indi_setprop`` tools, so both the Off sends and the exit code are observed.
"""
from __future__ import annotations

import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import types
import time
import unittest
from pathlib import Path
from unittest import mock

PI_DIR = Path(__file__).resolve().parents[2] / "pi"
if str(PI_DIR) not in sys.path:
    sys.path.insert(0, str(PI_DIR))

# align_slew imports the toolkit at module import time; the tests must not need a toolkit checkout.
# Nothing else under tests/pi uses these names, so a stub in sys.modules is safe (and only installed
# when the real module is absent).
if "tracking_platesolve" not in sys.modules:
    _tp = types.ModuleType("tracking_platesolve")
    _tp.GEOMETRY_PATH = PI_DIR.parent / "toolkit" / "platform_controller" / "platform_geometry.json"
    _tp.MARKED_TRAVEL_DEG_DEFAULT = 17.8
    _tp.SIDEREAL_RATE_ARCSEC_S = 15.041
    _tp.SITE_DEFAULTS = {}
    sys.modules["tracking_platesolve"] = _tp
if "tracking_polarwatch" not in sys.modules:
    _pw = types.ModuleType("tracking_polarwatch")
    _pw.BURST_QUIET_S = 1.0
    _pw.MAX_FRAMES_PER_BURST = 3
    sys.modules["tracking_polarwatch"] = _pw

import align_slew  # noqa: E402  (after the toolkit stubs)

MOUNT = "LX200 OnStep"
MOTION_WEST = f"{MOUNT}.TELESCOPE_MOTION_WE.MOTION_WEST"

TP_STUB = """
GEOMETRY_PATH = "geometry.json"
MARKED_TRAVEL_DEG_DEFAULT = 17.8
SIDEREAL_RATE_ARCSEC_S = 15.041
SITE_DEFAULTS = {"lat_deg": 45.4, "lon_deg": -75.7, "height_m": 0.0, "source": "test"}
_APPLEDOUBLE_PREFIX = "._"


def travel_check(*args, **kwargs):
    return {"status": "ok", "advice": []}


def geometry_from_file(path):
    return {}


def iso_utc(moment):
    return "2026-11-08T00:00:00Z"


def file_sha256(path):
    return "0" * 64
"""

PW_STUB = "BURST_QUIET_S = 1.0\nMAX_FRAMES_PER_BURST = 3\n"

INDI_GET_STUB = """import sys
prop = sys.argv[-1]
if prop.endswith("EQUATORIAL_EOD_COORD.RA"):
    print(prop + "=1.2345")
elif prop.endswith("TELESCOPE_TRACK_STATE.TRACK_ON"):
    print(prop + "=On")
else:
    print(prop + "=Off")
"""

INDI_SET_STUB = """import os
import sys
with open(os.environ["ADP_TEST_INDI_LOG"], "a", encoding="utf-8") as handle:
    handle.write(sys.argv[-1] + "\\n")
"""


def _write_executable(path: Path, body: str) -> None:
    path.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
    path.chmod(0o755)


class PreconditionTests(unittest.TestCase):
    """F10: the messages name a button in the app first and the INDI panel second."""

    def test_tracking_message_names_the_app_first(self):
        def fake_get(prop, **kwargs):
            return "1.2345" if prop.endswith("EQUATORIAL_EOD_COORD.RA") else "Off"

        with mock.patch.object(align_slew.shutil, "which", lambda name: f"/usr/bin/{name}"), \
             mock.patch.object(align_slew, "indi_get", fake_get):
            with self.assertRaises(SystemExit) as caught:
                align_slew.check_preconditions(MOUNT)
        message = str(caught.exception)
        self.assertIn("tap Start Ekos", message)
        self.assertIn("turn tracking on in the INDI panel", message)
        self.assertLess(message.index("Start Ekos"), message.index("INDI panel"))


class SlewMoveTests(unittest.TestCase):
    """The press loop of slew_move: external Off and interrupt handling."""

    def _move(self, *, indi_get, indi_set, read_ra, stop_motion):
        with mock.patch.object(align_slew, "MOTION_POLL_S", 0.01), \
             mock.patch.object(align_slew, "MOTION_PAUSE_S", 0.0), \
             mock.patch.object(align_slew, "MOTION_AFTER_STOP_S", 0.0), \
             mock.patch.object(align_slew, "MOTION_PRESS_MAX_S", 0.05), \
             mock.patch.object(align_slew, "indi_get", indi_get), \
             mock.patch.object(align_slew, "indi_set", indi_set), \
             mock.patch.object(align_slew, "read_ra_hours", read_ra), \
             mock.patch.object(align_slew, "stop_motion", stop_motion):
            return align_slew.slew_move(MOUNT, "west", 6.0, "6")

    def test_no_move_message_names_the_app_button_first(self):
        sets, stops = [], []
        with self.assertRaises(align_slew.SlewAbort) as caught:
            self._move(indi_get=lambda prop, **kw: "On",
                       indi_set=lambda value, **kw: sets.append(value),
                       read_ra=lambda mount: 1.0,       # RA never changes: the first press moved 0
                       stop_motion=lambda mount, **kw: stops.append(mount))
        message = str(caught.exception)
        self.assertEqual(caught.exception.moved_deg, 0.0)
        self.assertIn("tap Reconnect mount on the Mount screen", message)
        self.assertIn("reconnect LX200 OnStep in the INDI panel", message)
        self.assertLess(message.index("Reconnect mount"), message.index("INDI panel"))
        self.assertEqual(stops, [MOUNT])                     # the outer finally still sent Off
        self.assertIn(f"{MOTION_WEST}=Off", sets)

    def test_external_stop_aborts_before_pressing_again(self):
        sets, stops = [], []
        with self.assertRaises(align_slew.SlewAbort) as caught:
            self._move(indi_get=lambda prop, **kw: "Off",
                       indi_set=lambda value, **kw: sets.append(value),
                       read_ra=lambda mount: 1.0,
                       stop_motion=lambda mount, **kw: stops.append(mount))
        self.assertIn("stopped externally", str(caught.exception))
        self.assertEqual(caught.exception.moved_deg, 0.0)
        presses = [value for value in sets if value.endswith("MOTION_WEST=On")]
        self.assertEqual(presses, [f"{MOTION_WEST}=On"])  # exactly one press, never a second
        self.assertIn(f"{MOTION_WEST}=Off", sets)         # the press ends with Off
        self.assertEqual(stops, [MOUNT])                  # the outer finally ran as well

    def test_off_error_while_unwinding_keeps_the_interrupt(self):
        reads, sets, stops = [], [], []

        def read_ra(mount):
            reads.append(mount)
            if len(reads) >= 2:                          # the first read is ra_start
                raise KeyboardInterrupt
            return 1.0

        def indi_set(value, **kw):
            sets.append(value)
            if value.endswith("=Off"):
                raise align_slew.IndiError("Off failed")

        with self.assertRaises(KeyboardInterrupt):
            self._move(indi_get=lambda prop, **kw: "On", indi_set=indi_set, read_ra=read_ra,
                       stop_motion=lambda mount, **kw: stops.append(mount))
        self.assertIn(f"{MOTION_WEST}=Off", sets)        # the inner finally still attempted Off
        self.assertEqual(stops, [MOUNT])                 # and stop_motion sent both elements

    def test_off_error_without_an_interrupt_still_raises(self):
        reads, stops = [], []

        def read_ra(mount):
            reads.append(mount)
            return 1.0 if len(reads) == 1 else 1.4       # 0.4 h of RA = 6 deg: the target at once

        def indi_set(value, **kw):
            if value.endswith("=Off"):
                raise align_slew.IndiError("Off failed (normal path)")

        with self.assertRaises(align_slew.IndiError):
            self._move(indi_get=lambda prop, **kw: "On", indi_set=indi_set, read_ra=read_ra,
                       stop_motion=lambda mount, **kw: stops.append(mount))
        self.assertEqual(stops, [MOUNT])

    def test_repeated_signals_do_not_cut_the_cleanup_short(self):
        align_slew._INTERRUPTED = False
        try:
            with mock.patch("sys.stderr", new=io.StringIO()):
                with self.assertRaises(KeyboardInterrupt):
                    align_slew._raise_interrupt(signal.SIGTERM, None)
                # a repeat (terminal + uv relay, or the app's SIGINT -> SIGTERM escalation) is ignored
                self.assertIsNone(align_slew._raise_interrupt(signal.SIGTERM, None))
        finally:
            align_slew._INTERRUPTED = False


class SigtermTests(unittest.TestCase):
    """A real SIGTERM to the app-mode tool: both motion elements Off, exit code 130."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        home = self.tmp / "home"
        home.mkdir()
        self.watch = self.tmp / "watch"
        self.watch.mkdir()
        self.out = self.tmp / "out"
        analysis = self.tmp / "analysis"
        analysis.mkdir()
        (analysis / "tracking_platesolve.py").write_text(TP_STUB, encoding="utf-8")
        (analysis / "tracking_polarwatch.py").write_text(PW_STUB, encoding="utf-8")
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        self.indi_log = self.tmp / "indi.log"
        _write_executable(bin_dir / "indi_getprop", INDI_GET_STUB)
        _write_executable(bin_dir / "indi_setprop", INDI_SET_STUB)
        self.env = dict(os.environ, PATH=str(bin_dir) + ":/usr/bin:/bin", HOME=str(home),
                        ADP_ANALYSIS=str(analysis), ADP_TEST_INDI_LOG=str(self.indi_log),
                        PYTHONDONTWRITEBYTECODE="1")

    def tearDown(self):
        self._tmp.cleanup()

    def test_sigterm_stops_motion_and_exits_130(self):
        proc = subprocess.Popen(
            [sys.executable, str(PI_DIR / "align_slew.py"), "--watch", str(self.watch),
             "--output", str(self.out), "--app", "--control", str(self.tmp / "control")],
            env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            deadline = time.monotonic() + 20.0
            while time.monotonic() < deadline:
                try:
                    run = json.loads((self.out / "run.json").read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    run = None
                if isinstance(run, dict) and run.get("within_marks_confirmed"):
                    break
                time.sleep(0.05)
            else:
                self.fail(f"align_slew did not reach the control loop (rc={proc.poll()})")
            time.sleep(0.2)                              # inside ControlReader.next_command()
            proc.send_signal(signal.SIGTERM)
            _, stderr = proc.communicate(timeout=20.0)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()
        self.assertEqual(proc.returncode, 130, stderr)
        sent = self.indi_log.read_text(encoding="utf-8").splitlines()
        self.assertIn(f"{MOUNT}.TELESCOPE_MOTION_WE.MOTION_WEST=Off", sent)
        self.assertIn(f"{MOUNT}.TELESCOPE_MOTION_WE.MOTION_EAST=Off", sent)
        self.assertIn("SIGTERM", stderr)
        self.assertIn("interrupted", stderr)


if __name__ == "__main__":
    unittest.main()
