"""Process level: the documented CLI starts, serves /api/status and ends with MOTION Off on SIGTERM."""
from __future__ import annotations

import http.client
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from tests.pi import support
from tests.pi.fakes.fake_indi import FakeIndiServer

REPO = Path(__file__).resolve().parents[2]
OFF = {"MOTION_WEST": "Off", "MOTION_EAST": "Off"}
ON = {"MOTION_WEST": "On", "MOTION_EAST": "On"}

DEMO_FEATURE = """
from adp_app import ApiError, Response


def _refuse(req):
    raise ApiError(409, "demo_refusal", "refused by the feature")


def _text(req):
    return Response(200, b"feature body", "text/plain")


def register(app):
    app.route("POST", "/api/demo/refuse", _refuse, gate=False)
    app.route("GET", "/api/demo/text", _text, gate=False)
"""

SLOW_STEP_FEATURE = """
import os
import time

import adp_indi

MOUNT = "LX200 OnStep"
MOTION = "TELESCOPE_MOTION_WE"
OFF = {"MOTION_WEST": "Off", "MOTION_EAST": "Off"}
STATE = {"started": False, "finished": False, "sent_on": False}


def register(app):
    def slow_step(request):
        # The documented motion-path shape: capture the sequence, count the operation, re-check
        # the gate immediately before the press, end with Off in finally.
        seq = app.stop_seq
        with app.motion_op():
            STATE["started"] = True
            client = adp_indi.IndiClient("127.0.0.1", int(os.environ["ADP_INDI_PORT"]), timeout=3.0)
            try:
                client.send("<getProperties version='1.7'/>")
                client.wait_until(lambda: client.prop(MOUNT, MOTION) is not None, 3.0, "motion")
                if not app.motion_allowed(seq):
                    client.new_vector(MOUNT, MOTION, "Switch", OFF)
                    STATE["finished"] = True
                    return {"sent_on": False, "aborted": True}
                STATE["sent_on"] = True
                client.new_vector(MOUNT, MOTION, "Switch", {"MOTION_WEST": "On"})
                time.sleep(0.2)
                client.new_vector(MOUNT, MOTION, "Switch", OFF)
                STATE["finished"] = True
                return {"sent_on": True, "aborted": False}
            finally:
                client.close()

    app.route("POST", "/api/demo/slow-step", slow_step, gate=False)
    app.route("GET", "/api/demo/step-state", lambda request: dict(STATE), gate=False)
"""


def _free_port() -> int:
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    return port


def _wait_ready(port: int, proc, timeout: float = 20.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=1.0)
            conn.request("GET", "/api/status")
            response = conn.getresponse()
            response.read()
            conn.close()
            if response.status == 200:
                return True
        except OSError:
            pass
        if proc.poll() is not None:
            return False
        time.sleep(0.05)
    return False


class MainProcessTests(unittest.TestCase):
    def test_sigterm_stops_motion_and_exits(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            for name in ("state", "bin", "field", "buffer"):
                (tmp / name).mkdir(parents=True, exist_ok=True)
            support.clock_marker(tmp / "field")
            fake = FakeIndiServer().start()
            try:
                probe = socket.socket()
                probe.bind(("127.0.0.1", 0))
                port = probe.getsockname()[1]
                probe.close()
                env = os.environ.copy()
                env.update({
                    "ADP_APP_STATE": str(tmp / "state"),
                    "ADP_BIN_DIR": str(tmp / "bin"),
                    "ADP_FIELD_STATE": str(tmp / "field"),
                    "ADP_BOOT_ID": support.TEST_BOOT_ID,
                    "ADP_SUDO": "",
                    "ADP_BUFFER": str(tmp / "buffer"),
                    "ADP_INDI_HOST": "127.0.0.1",
                    "ADP_INDI_PORT": str(fake.port),
                    "ADP_APP_FEATURES": "",
                })
                proc = subprocess.Popen(
                    [sys.executable, str(REPO / "pi" / "adp_app.py"),
                     "--bind", "127.0.0.1", "--port", str(port), "--state", str(tmp / "state")],
                    cwd=str(REPO), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    text=True)
                try:
                    deadline = time.monotonic() + 20.0
                    ready = False
                    while time.monotonic() < deadline:
                        try:
                            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=1.0)
                            conn.request("GET", "/api/status")
                            response = conn.getresponse()
                            response.read()
                            conn.close()
                            if response.status == 200:
                                ready = True
                                break
                        except OSError:
                            pass
                        if proc.poll() is not None:
                            break
                        time.sleep(0.05)
                    self.assertTrue(ready, "the server did not answer /api/status")
                    self.assertEqual(fake.last_motion(), OFF)      # startup recovery
                    fake.set_motion("On", "On")
                    support.wait_until(lambda: fake.last_motion() == ON, what="press")
                    for _ in range(3):          # a second SIGTERM must not interrupt the cleanup
                        try:
                            proc.send_signal(signal.SIGTERM)
                        except ProcessLookupError:
                            break
                        time.sleep(0.01)
                    output, _ = proc.communicate(timeout=15)
                finally:
                    if proc.poll() is None:
                        proc.kill()
                        proc.communicate()
                self.assertEqual(proc.returncode, 0, output)
                self.assertEqual(output.count("signal 15 received"), 1, output)
                self.assertIn("MOTION_WEST/EAST Off", output)
                self.assertEqual(fake.last_motion(), OFF)
            finally:
                fake.stop()


class SignalHandlerTests(unittest.TestCase):
    """The handler interrupts the main thread anywhere, so it may take no lock and clean up nothing."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        # never started, so nothing to close: a blocked handler must fail the test, not hang close()
        self.app = support.adp_app.App(support.base_config(Path(self._tmp.name)))

    def handlers(self) -> dict:
        """Install the handlers into a dict instead of the test process."""
        installed: dict = {}
        patcher = mock.patch.object(support.adp_app.signal, "signal", installed.__setitem__)
        patcher.start()
        self.addCleanup(patcher.stop)
        support.adp_app.install_signal_handlers(self.app)
        return installed

    def test_the_handler_returns_while_its_own_thread_holds_every_lock(self):
        installed = self.handlers()
        handler = installed[signal.SIGTERM]
        log = support.adp_app.logging.StreamHandler()
        support.adp_app.LOG.addHandler(log)
        self.addCleanup(support.adp_app.LOG.removeHandler, log)
        returned = threading.Event()

        def interrupted():               # the handler runs on the thread that holds the locks
            log.acquire()
            try:
                with self.app._servers_lock, self.app._stop_seq_lock, self.app._motion_ops_lock:
                    handler(signal.SIGTERM, None)
                    returned.set()
            finally:
                log.release()

        with mock.patch.object(self.app, "close") as close, \
                self.assertNoLogs("adp_app", level="DEBUG"):
            threading.Thread(target=interrupted, daemon=True).start()
            self.assertTrue(returned.wait(3.0), "the handler blocked on a lock")
            close.assert_not_called()
        self.assertEqual(self.app.stop_signal, signal.SIGTERM)
        self.assertFalse(self.app.motion_allowed(self.app.stop_seq))    # no press starts any more
        self.assertEqual(installed[signal.SIGTERM], signal.SIG_IGN)
        self.assertEqual(installed[signal.SIGINT], signal.SIG_IGN)
        handler(signal.SIGINT, None)                                    # a late second signal
        self.assertEqual(self.app.stop_signal, signal.SIGTERM)
        self.assert_wait_returns()

    def assert_wait_returns(self) -> None:
        for _ in range(2):                                              # for every waiter
            waiter = threading.Thread(target=self.app.wait, daemon=True)
            waiter.start()
            waiter.join(3.0)
            self.assertFalse(waiter.is_alive(), "wait() did not return")

    def test_wait_returns_after_close_without_a_signal(self):
        self.app.close()
        self.assertIsNone(self.app.stop_signal)
        self.assert_wait_returns()


class SignalDuringStartTests(unittest.TestCase):
    def test_sigterm_during_start_ends_cleanly(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            for name in ("state", "bin", "field", "buffer"):
                (tmp / name).mkdir(parents=True, exist_ok=True)
            fake = FakeIndiServer(getprops_delay_s=1.0).start()   # start() waits in its MOTION Off
            self.addCleanup(fake.stop)
            env = os.environ.copy()
            env.update({
                "ADP_APP_STATE": str(tmp / "state"), "ADP_BIN_DIR": str(tmp / "bin"),
                "ADP_FIELD_STATE": str(tmp / "field"), "ADP_BOOT_ID": support.TEST_BOOT_ID,
                "ADP_SUDO": "", "ADP_BUFFER": str(tmp / "buffer"),
                "ADP_INDI_HOST": "127.0.0.1", "ADP_INDI_PORT": str(fake.port),
                "ADP_APP_FEATURES": "",
            })
            proc = subprocess.Popen(
                [sys.executable, str(REPO / "pi" / "adp_app.py"),
                 "--bind", "127.0.0.1", "--port", str(_free_port()), "--state", str(tmp / "state")],
                cwd=str(REPO), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            try:
                support.wait_until(lambda: fake.connections > 0, timeout=20.0, what="start()")
                proc.send_signal(signal.SIGTERM)
                output, _ = proc.communicate(timeout=20)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.communicate()
            self.assertEqual(proc.returncode, 0, output)
            self.assertEqual(output.count("signal 15 received: stopping motion and exiting"), 1, output)
            self.assertNotIn("adp-app ready", output)
            self.assertNotIn("Traceback", output)
            self.assertEqual(fake.last_motion(), OFF)


class ScriptModeFeatureTests(unittest.TestCase):
    """Production mode (`python adp_app.py`) must hand feature modules the same ApiError/Response."""

    def test_feature_apierror_and_response_match_the_core_classes(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            modules = tmp / "modules"
            modules.mkdir()
            (modules / "demo_api_error.py").write_text(DEMO_FEATURE, encoding="utf-8")
            for name in ("state", "bin", "field", "buffer"):
                (tmp / name).mkdir(parents=True, exist_ok=True)
            port = _free_port()
            env = os.environ.copy()
            env.update({
                "ADP_APP_STATE": str(tmp / "state"),
                "ADP_BIN_DIR": str(tmp / "bin"),
                "ADP_FIELD_STATE": str(tmp / "field"),
                "ADP_BOOT_ID": support.TEST_BOOT_ID,
                "ADP_SUDO": "",
                "ADP_BUFFER": str(tmp / "buffer"),
                "ADP_INDI_PORT": "1",
                "ADP_APP_FEATURES": "demo_api_error",
                "PYTHONPATH": str(modules),
            })
            proc = subprocess.Popen(
                [sys.executable, str(REPO / "pi" / "adp_app.py"),
                 "--bind", "127.0.0.1", "--port", str(port), "--state", str(tmp / "state")],
                cwd=str(REPO), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True)
            try:
                self.assertTrue(_wait_ready(port, proc), "the server did not answer /api/status")
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5.0)
                try:
                    conn.request("POST", "/api/demo/refuse", body=b"",
                                 headers={"Origin": f"http://127.0.0.1:{port}",
                                          "Content-Type": "application/json"})
                    response = conn.getresponse()
                    refusal = json.loads(response.read())
                    refusal_status = response.status
                    conn.request("GET", "/api/demo/text")
                    response = conn.getresponse()
                    body = response.read()
                    text_status = response.status
                finally:
                    conn.close()
                self.assertEqual(refusal_status, 409, refusal)
                self.assertEqual(refusal["error"]["code"], "demo_refusal")
                self.assertEqual(text_status, 200)
                self.assertEqual(body, b"feature body")
            finally:
                if proc.poll() is None:
                    proc.send_signal(signal.SIGTERM)
                try:
                    proc.communicate(timeout=15)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.communicate()
            self.assertEqual(proc.returncode, 0)


class SigtermDuringSlowPressTests(unittest.TestCase):
    """B3: SIGTERM during a press's slow link open must not leave MOTION On.

    Review2Motion's repro: close() sends Off, then the press opens its link and sends On after the
    process has already stopped. The press here follows the documented motion_op/motion_allowed
    pattern, and the final Off after the operation is the core's second guarantee.
    """

    def _state(self, port: int) -> dict:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=1.0)
        try:
            conn.request("GET", "/api/demo/step-state")
            response = conn.getresponse()
            return json.loads(response.read())
        finally:
            conn.close()

    def test_sigterm_during_the_slow_open_leaves_motion_off(self):
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            modules = tmp / "modules"
            modules.mkdir()
            (modules / "demo_slow_step.py").write_text(SLOW_STEP_FEATURE, encoding="utf-8")
            for name in ("state", "bin", "field", "buffer"):
                (tmp / name).mkdir(parents=True, exist_ok=True)
            support.clock_marker(tmp / "field")
            fake = FakeIndiServer(getprops_delay_s=0.6).start()
            try:
                port = _free_port()
                env = os.environ.copy()
                env.update({
                    "ADP_APP_STATE": str(tmp / "state"),
                    "ADP_BIN_DIR": str(tmp / "bin"),
                    "ADP_FIELD_STATE": str(tmp / "field"),
                    "ADP_BOOT_ID": support.TEST_BOOT_ID,
                    "ADP_SUDO": "",
                    "ADP_BUFFER": str(tmp / "buffer"),
                    "ADP_INDI_HOST": "127.0.0.1",
                    "ADP_INDI_PORT": str(fake.port),
                    "ADP_APP_FEATURES": "demo_slow_step",
                    "PYTHONPATH": str(modules),
                })
                proc = subprocess.Popen(
                    [sys.executable, str(REPO / "pi" / "adp_app.py"),
                     "--bind", "127.0.0.1", "--port", str(port), "--state", str(tmp / "state")],
                    cwd=str(REPO), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    text=True)
                thread = None
                try:
                    self.assertTrue(_wait_ready(port, proc), "the server did not answer")
                    support.wait_until(lambda: bool(fake.motion_commands()), timeout=10.0,
                                       what="the startup MOTION Off")
                    request_error = []

                    def fire():
                        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5.0)
                        try:
                            conn.request(
                                "POST", "/api/demo/slow-step", body=b"",
                                headers={"Origin": f"http://127.0.0.1:{port}",
                                         "Content-Type": "application/json"})
                            conn.getresponse().read()
                        except Exception as exc:      # the server may exit mid-request
                            request_error.append(exc)
                        finally:
                            conn.close()

                    thread = threading.Thread(target=fire, daemon=True)
                    thread.start()
                    support.wait_until(lambda: self._state(port).get("started"),
                                       timeout=5.0, what="the press to start")
                    proc.send_signal(signal.SIGTERM)
                    output, _ = proc.communicate(timeout=20)
                    thread.join(5.0)
                finally:
                    if proc.poll() is None:
                        proc.kill()
                        proc.communicate()
                self.assertEqual(proc.returncode, 0, output)
                self.assertIn("signal 15 received", output)
                self.assertEqual(fake.last_motion(), OFF)
                commands = [command["values"] for command in fake.motion_commands()]
                self.assertNotIn({"MOTION_WEST": "On"}, commands, commands)
                self.assertEqual(commands[-1], OFF)
            finally:
                fake.stop()


if __name__ == "__main__":
    unittest.main()
