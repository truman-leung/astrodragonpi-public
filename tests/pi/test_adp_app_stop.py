"""STOP and mount status against a fake INDI server (motion Off at start, on STOP and at exit)."""
from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path

from tests.pi import support
from tests.pi.fakes.fake_indi import FakeIndiServer, fill_send_buffer

OFF = {"MOTION_WEST": "Off", "MOTION_EAST": "Off"}


class StopTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.fake = FakeIndiServer().start()
        self.server = support.Server(self.tmp, indi_port=self.fake.port)

    def tearDown(self):
        self.server.app.close()
        self.fake.stop()
        self._tmp.cleanup()

    def test_startup_turns_a_stuck_press_off(self):
        self.fake.set_motion("On", "On")
        with self.server:
            support.wait_until(lambda: bool(self.fake.motion_commands()), timeout=5.0,
                               what="a motion vector")
            self.assertEqual(self.fake.last_motion(), OFF)
            commands = self.fake.motion_commands()
            self.assertEqual(commands[-1]["values"], OFF)

    def test_stop_readback_and_cancel(self):
        with self.server:
            support.wait_until(lambda: bool(self.fake.motion_commands()), what="startup STOP")
            self.fake.set_motion("On", "On")
            support.wait_until(lambda: self.server.app.indi.mount_view()["motion"]["west"] == "On",
                               what="monitor seeing the press")
            status, body = self.server.post_json("/api/stop")
            self.assertEqual(status, 200)
            self.assertEqual(body["motion"], {"west": "Off", "east": "Off"})
            self.assertTrue(body["readback"])
            self.assertTrue(body["reachable"])
            self.assertIs(body["confirmed"], True)
            self.assertIsNone(body["detail"])
            self.assertEqual(set(body), {"motion", "reachable", "readback", "confirmed", "detail",
                                         "cancelled_jobs"})
            self.assertEqual(body["cancelled_jobs"], [])
            self.assertEqual(self.fake.last_motion(), OFF)

    def test_stop_is_not_gated_and_not_behind_locks(self):
        with self.server:
            support.wait_until(lambda: bool(self.fake.motion_commands()), what="startup STOP")
            self.assertFalse(self.server.app.clock_ok())
            self.assertTrue(self.server.app.locks.acquire("camera", "live view"))
            status, body = self.server.post_json("/api/stop")
            self.assertEqual(status, 200)
            self.assertEqual(body["motion"], {"west": "Off", "east": "Off"})
            self.assertEqual(self.server.app.locks.holder("camera"), "live view")
            self.server.app.locks.release("camera", "live view")

    def test_stop_cancels_motion_jobs(self):
        with self.server:
            support.wait_until(lambda: bool(self.fake.motion_commands()), what="startup STOP")
            job = self.server.app.jobs.start("slew", ["/bin/sleep", "30"], locks=("motion",))
            support.wait_until(lambda: job.state == "running", what="slew running")
            status, body = self.server.post_json("/api/stop")
            self.assertEqual(status, 200)
            self.assertEqual(body["cancelled_jobs"], [job.id])
            support.wait_until(lambda: job.state == "cancelled", what="slew cancelled")

    def test_stop_clears_the_nudge_arm(self):
        with self.server:
            self.server.app.state.set(support.adp_app.ARM_STATE_KEY, 1234.0)
            status, body = self.server.post_json("/api/stop")
            self.assertEqual(status, 200)
            self.assertIsNone(self.server.app.state.get(support.adp_app.ARM_STATE_KEY))

    def test_mount_endpoint(self):
        with self.server:
            support.wait_until(lambda: self.server.app.indi.mount_view()["reachable"],
                               what="mount reachable")
            status, body = self.server.get_json("/api/mount")
            self.assertEqual(status, 200)
            self.assertTrue(body["reachable"])
            self.assertAlmostEqual(body["ra_h"], 11.606, places=6)
            self.assertAlmostEqual(body["dec_deg"], 90.0, places=5)
            self.assertTrue(body["tracking"])
            self.assertEqual(body["motion"], {"west": "Off", "east": "Off"})
            self.assertEqual(body["slew_rate_element"], 5)
            self.assertTrue(body["pulse_ready"])
            self.assertTrue(self.fake.blob_modes)
            self.assertTrue(all(mode == "Never" for _, mode in self.fake.blob_modes))

    def test_exit_sends_motion_off(self):
        self.server.__enter__()
        support.wait_until(lambda: bool(self.fake.motion_commands()), what="startup STOP")
        self.fake.set_motion("On", "On")
        before = len(self.fake.motion_commands())
        self.server.app.close()
        support.wait_until(lambda: len(self.fake.motion_commands()) > before, timeout=5.0,
                           what="exit STOP")
        self.assertEqual(self.fake.last_motion(), OFF)


class NoIndiTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.server = support.Server(self.tmp)          # indi_port=1: nothing listening

    def tearDown(self):
        self.server.app.close()
        self._tmp.cleanup()

    def test_stop_reports_indi_unreachable(self):
        with self.server:
            status, body = self.server.post_json("/api/stop")
            self.assertEqual(status, 503)
            self.assertEqual(body["error"]["code"], "indi_unreachable")
            self.assertIn("MOTION_WEST/EAST were not sent", body["error"]["message"])

    def test_stop_with_indi_down_still_cancels_motion_jobs(self):
        with self.server:
            job = self.server.app.jobs.start("slew", ["/bin/sleep", "30"], locks=("motion",))
            support.wait_until(lambda: job.state == "running", what="slew running")
            status, body = self.server.post_json("/api/stop")
            self.assertEqual(status, 503)
            self.assertEqual(body["error"]["detail"]["cancelled_jobs"], [job.id])
            support.wait_until(lambda: job.state == "cancelled", what="job cancelled")

    def test_mount_null_when_unreachable(self):
        with self.server:
            status, body = self.server.get_json("/api/mount")
            self.assertEqual(status, 200)
            self.assertFalse(body["reachable"])
            self.assertIsNone(body["ra_h"])
            self.assertIsNone(body["motion"]["west"])


class StaleReadbackTests(unittest.TestCase):
    """motion_off reports readback True only after an actual MOTION update."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_monitor_readback_is_false_without_a_motion_update(self):
        fake = FakeIndiServer(echo_motion=False).start()
        try:
            server = support.Server(self.tmp, indi_port=fake.port)
            try:
                with server:
                    app = server.app
                    support.wait_until(lambda: app.indi.mount_view()["reachable"],
                                       what="mount reachable")
                    fake.set_motion("On", "On")
                    support.wait_until(lambda: app.indi.mount_view()["motion"]["west"] == "On",
                                       what="the monitor seeing On")
                    started = time.monotonic()
                    result = app.indi.motion_off()
                    elapsed = time.monotonic() - started
                    self.assertIsNotNone(result)
                    self.assertFalse(result["readback"])          # no update: never a stale "On"
                    self.assertEqual(result["motion"]["west"], "On")
                    self.assertLess(elapsed, 3.0)
                    self.assertEqual(fake.last_motion(), OFF)     # the Off did reach the mount
                    status, body = server.post_json("/api/stop")
                    self.assertEqual(status, 200, body)
                    self.assertFalse(body["readback"])
                    # no readback: the cached "On" is not presented as the mount's state
                    self.assertEqual(body["motion"], {"west": None, "east": None})
                    self.assertIs(body["confirmed"], False)
                    self.assertTrue(body["detail"].startswith(
                        "STOP was sent but the mount did not confirm it"), body["detail"])
                    self.assertEqual(fake.last_motion(), OFF)
            finally:
                server.app.close()
        finally:
            fake.stop()

    def test_direct_readback_is_false_without_a_motion_update(self):
        fake = FakeIndiServer(echo_motion=False).start()
        try:
            server = support.Server(self.tmp, indi_port=fake.port)
            try:
                with server:
                    app = server.app
                    support.wait_until(lambda: app.indi.mount_view()["reachable"],
                                       what="mount reachable")
                    fake.set_motion("On", "On")
                    support.wait_until(lambda: app.indi.mount_view()["motion"]["west"] == "On",
                                       what="the monitor seeing On")
                    app.indi.stop()                               # force the short-lived link
                    started = time.monotonic()
                    result = app.motion_stop()
                    elapsed = time.monotonic() - started
                    self.assertFalse(result["readback"])
                    self.assertLess(elapsed, 3.0)
                    self.assertEqual(fake.last_motion(), OFF)
            finally:
                server.app.close()
        finally:
            fake.stop()


class StalledServerTests(unittest.TestCase):
    """The INDI server keeps its connections but stops reading them: a send must not block STOP."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.fake = FakeIndiServer().start()
        self.addCleanup(self.fake.stop)
        self.server = support.Server(Path(self._tmp.name), indi_port=self.fake.port)
        self.addCleanup(self.server.app.close)
        self.addCleanup(self.fake.unstall)

    def stall(self, **kwargs) -> None:
        """The monitor's own connection cannot take one more byte."""
        monitor = self.server.app.indi
        support.wait_until(lambda: monitor.mount_view()["reachable"], what="mount reachable")
        self.fake.set_motion("On", "On")
        self.fake.stall(**kwargs)
        with monitor._io:
            fill_send_buffer(monitor._client.sock)

    def test_stop_falls_through_to_a_fresh_connection(self):
        with self.server:
            self.stall()
            connections = self.fake.connections
            started = time.monotonic()
            status, body = self.server.post_json("/api/stop")
            self.assertLess(time.monotonic() - started, 6.0)
            self.assertEqual(status, 200)
            self.assertIs(body["readback"], True)
            self.assertEqual(self.fake.last_motion(), OFF)
            # the monitor gave the stalled connection up and is back on a new one
            support.wait_until(lambda: self.fake.connections >= connections + 2
                               and self.server.app.indi.mount_view()["reachable"],
                               timeout=8.0, what="the monitor to reconnect")

    def test_stop_is_bounded_when_nothing_is_read_at_all(self):
        with self.server:
            self.stall(new_too=True)
            started = time.monotonic()
            self.assertIsNone(self.server.app.indi.motion_off())
            self.assertLess(time.monotonic() - started, 3.5)
            started = time.monotonic()
            status, body = self.server.post_json("/api/stop")
            self.assertLess(time.monotonic() - started, 6.0)
            self.assertEqual(status, 200)
            self.assertIs(body["confirmed"], False)      # sent, never claimed as confirmed
            self.fake.unstall()


if __name__ == "__main__":
    unittest.main()
