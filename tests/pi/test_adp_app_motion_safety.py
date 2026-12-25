"""B3/B4/C9: the stop sequence, motion jobs, close() ordering and the final MOTION Off."""
from __future__ import annotations

import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from tests.pi import support
from tests.pi.fakes.fake_indi import FakeIndiServer

import adp_indi  # noqa: E402  (support put pi/ on sys.path)

MOUNT = "LX200 OnStep"
MOTION = "TELESCOPE_MOTION_WE"
OFF = {"MOTION_WEST": "Off", "MOTION_EAST": "Off"}
ON = {"MOTION_WEST": "On"}


class StopSequenceTests(unittest.TestCase):
    """stop_seq/motion_allowed are the gate STOP and close() leave for every press/step."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.server = support.Server(self.tmp)      # no INDI: STOP still has to count

    def tearDown(self):
        self.server.app.close()
        self._tmp.cleanup()

    def test_stop_seq_bumps_and_motion_allowed_follows(self):
        app = self.server.app
        with self.server:
            self.assertEqual(app.stop_seq, 0)
            self.assertFalse(app.closing)
            seq = app.stop_seq
            self.assertTrue(app.motion_allowed(seq))
            status, body = self.server.post_json("/api/stop")
            self.assertEqual(status, 503)                  # INDI down, but the STOP still counts
            self.assertEqual(app.stop_seq, 1)
            self.assertFalse(app.motion_allowed(seq))      # a press that started before STOP
            self.assertTrue(app.motion_allowed(app.stop_seq))   # a fresh press may start
        self.assertTrue(app.closing)                       # set by close(), first thing
        self.assertFalse(app.motion_allowed(app.stop_seq))


class MotionJobStopTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.fake = FakeIndiServer().start()
        self.server = support.Server(self.tmp, indi_port=self.fake.port)

    def tearDown(self):
        self.server.app.close()
        self.fake.stop()
        self._tmp.cleanup()

    def test_stop_cancels_a_motion_job_that_holds_no_lock(self):
        with self.server:
            app = self.server.app
            support.wait_until(lambda: bool(self.fake.motion_commands()), what="startup STOP")
            job = app.jobs.start("slew", ["/bin/sleep", "30"], motion=True)
            support.wait_until(lambda: job.state == "running", what="slew running")
            job.set_state("running", waiting_for="frames A")     # waiting for A frames
            other = app.jobs.start("capture", ["/bin/sleep", "30"])
            support.wait_until(lambda: other.state == "running", what="capture running")
            status, body = self.server.post_json("/api/stop")
            self.assertEqual(status, 200, body)
            self.assertEqual(body["cancelled_jobs"], [job.id])
            support.wait_until(lambda: job.state == "cancelled", what="slew cancelled")
            self.assertTrue(job.motion)
            self.assertTrue(job.to_dict()["motion"])
            self.assertTrue(job.cancelled)
            self.assertEqual(other.state, "running")
            self.assertEqual(self.fake.last_motion(), OFF)
            other.cancel("test")


class CloseOrderingTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.fake = FakeIndiServer().start()
        self.server = support.Server(self.tmp, indi_port=self.fake.port)

    def tearDown(self):
        self.server.app.close()
        self.fake.stop()
        self._tmp.cleanup()

    def test_close_waits_for_a_motion_op_and_its_final_off_is_last(self):
        app = self.server.app
        with self.server:
            support.wait_until(lambda: app.indi.mount_view()["reachable"], what="mount reachable")
            support.wait_until(lambda: bool(self.fake.motion_commands()), what="startup STOP")
            before = len(self.fake.motion_commands())
            entered = threading.Event()
            proceed = threading.Event()

            def late_press():
                # Worst case: a press that does NOT re-check the gate, but is inside motion_op.
                with app.motion_op():
                    entered.set()
                    proceed.wait(5.0)
                    client = adp_indi.IndiClient("127.0.0.1", self.fake.port, timeout=3.0)
                    try:
                        client.send("<getProperties version='1.7'/>")
                        client.wait_until(
                            lambda: client.prop(MOUNT, MOTION) is not None, 2.0, "motion")
                        client.new_vector(MOUNT, MOTION, "Switch", ON)
                        time.sleep(0.05)
                        client.new_vector(MOUNT, MOTION, "Switch", OFF)
                    finally:
                        client.close()

            press = threading.Thread(target=late_press, daemon=True)
            press.start()
            self.assertTrue(entered.wait(5.0))
            closer = threading.Thread(target=app.close, daemon=True)
            closer.start()
            support.wait_until(lambda: len(self.fake.motion_commands()) > before,
                               what="the early MOTION Off")
            proceed.set()
            closer.join(10.0)
            self.assertFalse(closer.is_alive(), "close() did not finish")
            press.join(5.0)
            commands = self.fake.motion_commands()
            self.assertEqual(commands[-1]["values"], OFF)     # the final Off is last
            self.assertTrue(any(command["values"] == ON for command in commands[before:]),
                            commands[before:])               # the late On did happen
            self.assertEqual(self.fake.last_motion(), OFF)


class SlowPressCloseTests(unittest.TestCase):
    """Review2Motion's SIGTERM-during-a-step repro, at the process level."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.fake = FakeIndiServer(getprops_delay_s=0.6).start()
        self.server = support.Server(self.tmp, indi_port=self.fake.port)

    def tearDown(self):
        self.server.app.close()
        self.fake.stop()
        self._tmp.cleanup()

    def test_a_press_that_checks_the_gate_never_sends_on_after_close(self):
        app = self.server.app
        with self.server:
            support.wait_until(lambda: bool(self.fake.motion_commands()), what="startup STOP")
            entered = threading.Event()
            result = {}

            def slow_step():
                seq = app.stop_seq
                with app.motion_op():
                    client = adp_indi.IndiClient("127.0.0.1", self.fake.port, timeout=3.0)
                    try:
                        client.send("<getProperties version='1.7'/>")
                        entered.set()
                        client.wait_until(
                            lambda: client.prop(MOUNT, MOTION) is not None, 3.0,
                            "motion properties")
                        if not app.motion_allowed(seq):
                            client.new_vector(MOUNT, MOTION, "Switch", OFF)
                            result["sent_on"] = False
                            return
                        result["sent_on"] = True
                        client.new_vector(MOUNT, MOTION, "Switch", ON)
                    finally:
                        client.close()

            step = threading.Thread(target=slow_step, daemon=True)
            step.start()
            self.assertTrue(entered.wait(5.0), "the step never reached its slow open")
            app.close()
            step.join(5.0)
            self.assertFalse(step.is_alive())
            self.assertIs(result.get("sent_on"), False)
            self.assertNotIn(ON, [command["values"] for command in self.fake.motion_commands()])
            self.assertEqual(self.fake.last_motion(), OFF)


class LockOrderingTests(unittest.TestCase):
    """Review2Core #1: locks and on_exit finish before the terminal state becomes visible."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.server = support.Server(self.tmp)

    def tearDown(self):
        self.server.app.close()
        self._tmp.cleanup()

    def test_locks_release_before_on_exit_and_the_terminal_state(self):
        app = self.server.app
        entered = threading.Event()
        proceed = threading.Event()

        def on_exit(_job):
            entered.set()
            proceed.wait(5.0)

        with self.server:
            job = app.jobs.start("capture", [sys.executable, "-c", "pass"],
                                 locks=("camera",), on_exit=on_exit)
            self.assertTrue(entered.wait(10.0), "on_exit never ran")
            # on_exit is still blocked: the lock is already free and the job is not terminal yet
            self.assertIsNone(app.locks.holder("camera"))
            self.assertNotIn(job.state, support.adp_app.TERMINAL_STATES)
            self.assertEqual(job.exit_code, 0)
            self.assertFalse(job.cancelled)
            second = app.jobs.start("capture", [sys.executable, "-c", "pass"], locks=("camera",))
            proceed.set()
            support.wait_for_job(app, job.id)
            support.wait_for_job(app, second.id)
            self.assertEqual(job.state, "succeeded")
            self.assertIsNone(app.locks.holder("camera"))

    def test_cancelled_is_readable_in_on_exit_while_the_state_is_not_terminal_yet(self):
        app = self.server.app
        seen = {}

        def on_exit(job):
            seen["state"] = job.state
            seen["cancelled"] = job.cancelled
            seen["exit_code"] = job.exit_code

        with self.server:
            job = app.jobs.start("capture",
                                 [sys.executable, "-c", "import time; time.sleep(30)"],
                                 on_exit=on_exit)
            support.wait_until(lambda: job.state == "running", what="running")
            job.cancel("test")
            support.wait_for_job(app, job.id)
            self.assertEqual(job.state, "cancelled")
            self.assertEqual(seen["state"], "running")
            self.assertTrue(seen["cancelled"])


if __name__ == "__main__":
    unittest.main()