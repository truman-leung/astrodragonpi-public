"""IndiMonitor: logging (F8: one WARNING per distinct error, one INFO on reconnect, 2 s retry),
what "reachable" means (the driver is connected to the controller) and the liveness check."""
from __future__ import annotations

import logging
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from tests.pi import support
from tests.pi.fakes.fake_indi import CAMERA, MOUNT, FakeIndiServer

import adp_mount  # noqa: E402  (support puts pi/ on sys.path)


class IndiMonitorLoggingTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        # indi_port=1 by default in base_config: nothing listens there.
        self.app = support.adp_app.App(support.base_config(self.tmp))
        self.app.config.indi_port = 1

    def tearDown(self):
        self.app.indi.stop()
        self._tmp.cleanup()

    @staticmethod
    def _warnings(records) -> list:
        return [record for record in records
                if record.levelno == logging.WARNING and "INDI monitor" in record.getMessage()]

    def test_one_warning_per_distinct_error_across_retries(self):
        monitor = self.app.indi
        with mock.patch.object(support.adp_app, "INDI_RETRY_S", 0.01):
            with self.assertLogs("adp_app", level="WARNING") as logs:
                monitor.start()
                support.wait_until(lambda: self._warnings(logs.records), timeout=5.0,
                                   what="the first INDI warning")
                time.sleep(0.2)          # many 2 s retries at the patched interval
                monitor.stop()
        warnings = self._warnings(logs.records)
        self.assertEqual(len(warnings), 1, [record.getMessage() for record in warnings])
        self.assertIn("Connection refused", warnings[0].getMessage())

    def test_one_info_on_reconnect(self):
        fake = FakeIndiServer()
        monitor = self.app.indi
        try:
            with mock.patch.object(support.adp_app, "INDI_RETRY_S", 0.01):
                with self.assertLogs("adp_app", level="INFO") as logs:
                    monitor.start()
                    support.wait_until(lambda: self._warnings(logs.records), timeout=5.0,
                                       what="the closed-port warning")
                    self.app.config.indi_port = fake.port
                    fake.start()
                    support.wait_until(
                        lambda: any(record.getMessage() == "INDI monitor: connected"
                                    for record in logs.records),
                        timeout=5.0, what="the reconnect line")
                    monitor.stop()
        finally:
            fake.stop()
        infos = [record for record in logs.records
                 if record.getMessage() == "INDI monitor: connected"]
        self.assertEqual(len(infos), 1)
        self.assertEqual(len(self._warnings(logs.records)), 1)


DISCONNECTED = "mount driver is not connected: tap Reconnect mount"
HUNG = "INDI is not answering: tap Restart KStars"
DRIVER_HUNG = "the mount driver is not answering: tap Restart KStars"
NO_DRIVER = "INDI has no mount driver loaded: tap Start Ekos"
NO_STATE = "the mount is connected but not reporting its state yet"


class MonitorServerBase(unittest.TestCase):
    fake_kwargs: dict = {}
    server_kwargs: dict = {}

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        support.clock_marker(self.tmp / "field")
        self.fake = FakeIndiServer(**self.fake_kwargs).start()
        self.server = support.Server(self.tmp, indi_port=self.fake.port, **self.server_kwargs)

    def tearDown(self):
        self.server.app.close()
        self.fake.stop()
        self._tmp.cleanup()

    def view(self) -> dict:
        return self.server.app.indi.mount_view()

    def wait_reachable(self):
        support.wait_until(lambda: self.view()["reachable"], timeout=5.0, what="mount reachable")

    def alerts(self, kind: str) -> list:
        return [alert for alert in self.server.app.alerts.recent(200) if alert["kind"] == kind]


class MountReachableTests(MonitorServerBase):
    """A driver that lost its controller is not "reachable" and shows no stale values."""

    def test_a_disconnected_driver_is_not_reachable_and_has_no_stale_values(self):
        with self.server:
            self.wait_reachable()
            view = self.view()
            self.assertIsNone(view["detail"])
            self.assertTrue(view["tracking"])
            self.assertTrue(self.server.app.indi.pulse_ready())
            self.fake.set_connected(False)           # the E4 lost power: CONNECTION alone is left
            support.wait_until(lambda: not self.view()["reachable"], what="the mount to drop")
            view = dict(self.view())
            position = view.pop("position")
            self.assertEqual(view, {"reachable": False, "ra_h": None, "dec_deg": None,
                                    "tracking": None,
                                    "motion": {"west": None, "east": None},
                                    "detail": DISCONNECTED, "error": None})
            self.assertEqual(set(position), {"synced", "synced_at", "reason"})
            self.assertIs(position["synced"], False)
            self.assertFalse(self.server.app.indi.pulse_ready())
            self.assertTrue(self.server.app.indi.mount_present())     # the driver is still loaded
            status, body = self.server.get_json("/api/mount")
            self.assertEqual(status, 200)
            self.assertFalse(body["reachable"])
            self.assertIsNone(body["tracking"])
            self.assertIsNone(body["ra_h"])
            self.assertFalse(body["pulse_ready"])
            self.assertEqual(body["detail"], DISCONNECTED)
            status, body = self.server.get_json("/api/status")
            self.assertEqual(body["mount"]["detail"], DISCONNECTED)
            self.assertFalse(body["mount"]["reachable"])
            self.fake.set_connected(True)
            self.wait_reachable()
            view = self.view()
            self.assertIsNone(view["detail"])
            self.assertAlmostEqual(view["ra_h"], 11.606, places=5)
            self.assertTrue(view["tracking"])

    def test_a_driver_found_disconnected_at_start_is_not_reachable(self):
        self.fake.connected = False
        with self.server:
            support.wait_until(lambda: self.view()["detail"] == DISCONNECTED,
                               what="the disconnected detail")
            self.assertFalse(self.view()["reachable"])
            self.assertIsNone(self.view()["tracking"])

    def test_stop_with_a_disconnected_driver_reports_nothing_as_fact(self):
        with self.server:
            self.wait_reachable()
            self.fake.set_connected(False)
            support.wait_until(lambda: not self.view()["reachable"], what="the mount to drop")
            status, body = self.server.post_json("/api/stop")
            self.assertEqual(status, 200, body)
            self.assertEqual(body["motion"], {"west": None, "east": None})
            self.assertFalse(body["reachable"])
            self.assertFalse(body["readback"])
            self.assertIs(body["confirmed"], False)
            self.assertTrue(body["detail"].startswith(
                "STOP was sent but the mount did not confirm it"), body["detail"])
            self.assertIn(DISCONNECTED, body["detail"])
            self.assertEqual(body["cancelled_jobs"], [])


class NoIndiDetailTests(unittest.TestCase):
    def test_no_server_says_indi_is_not_running(self):
        with tempfile.TemporaryDirectory() as tmp:
            server = support.Server(Path(tmp))           # indi_port=1: nothing listens
            try:
                with server:
                    view = server.app.indi.mount_view()
                    self.assertFalse(view["reachable"])
                    self.assertEqual(view["detail"], "INDI is not running: tap Start Ekos")
                    self.assertFalse(server.app.indi.mount_present())
            finally:
                server.app.close()


class SimulatorWithoutConnectionTests(MonitorServerBase):
    fake_kwargs = {"with_connection": False}

    def test_a_device_without_connection_counts_while_it_has_coordinates(self):
        with self.server:
            self.wait_reachable()
            self.assertIsNone(self.view()["detail"])
            self.assertAlmostEqual(self.view()["ra_h"], 11.606, places=5)


class IndiHungTests(MonitorServerBase):
    """A server that keeps its connections open but answers nothing (indiserver busy loop)."""

    def setUp(self):
        super().setUp()
        for name, value in (("INDI_PING_INTERVAL_S", 0.2), ("INDI_PING_TIMEOUT_S", 0.3),
                            ("INDI_RETRY_S", 0.05), ("MOTION_READBACK_S", 0.2)):
            patcher = mock.patch.object(support.adp_app, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def wait_hung(self):
        support.wait_until(lambda: self.view()["detail"] == HUNG, timeout=5.0,
                           what="the hung detail")

    def test_a_healthy_server_is_pinged_and_never_called_hung(self):
        with self.server:
            self.wait_reachable()
            support.wait_until(
                lambda: any(item["name"] == "CONNECTION" for item in self.fake.getprops),
                timeout=5.0, what="a CONNECTION ping")
            time.sleep(1.0)                              # several ping rounds
            self.assertTrue(self.view()["reachable"])
            self.assertEqual(self.alerts("indi_hung"), [])
            pings = [item for item in self.fake.getprops if item["name"] == "CONNECTION"]
            self.assertEqual({item["device"] for item in pings}, {"LX200 OnStep"})

    def test_a_hung_server_is_unreachable_with_one_alert_until_it_answers(self):
        with self.server:
            self.wait_reachable()
            self.fake.hang()
            self.wait_hung()
            view = self.view()
            self.assertFalse(view["reachable"])
            self.assertIsNone(view["tracking"])
            self.assertIsNone(view["ra_h"])
            self.assertEqual(view["motion"], {"west": None, "east": None})
            self.assertTrue(self.server.app.indi.hung())
            connections = self.fake.connections
            support.wait_until(lambda: self.fake.connections >= connections + 3, timeout=10.0,
                               what="the monitor dropping and retrying its connection")
            self.assertEqual(self.view()["detail"], HUNG)   # still the same incident
            alerts = self.alerts("indi_hung")
            self.assertEqual(len(alerts), 1, alerts)
            self.assertEqual(alerts[0]["level"], "error")
            self.assertEqual(alerts[0]["message"], HUNG)
            # STOP: the Off is sent, but nothing stale is presented as the mount's answer
            status, body = self.server.post_json("/api/stop")
            self.assertEqual(status, 200, body)
            self.assertEqual(body["motion"], {"west": None, "east": None})
            self.assertFalse(body["reachable"])
            self.assertFalse(body["readback"])
            self.assertIs(body["confirmed"], False)
            self.assertIn("STOP was sent but the mount did not confirm it", body["detail"])
            self.assertIn("INDI is not answering", body["detail"])
            # it answers again: reachable, incident closed, no further alert
            self.fake.resume()
            self.wait_reachable()
            self.assertIsNone(self.view()["detail"])
            self.assertFalse(self.server.app.indi.hung())
            self.assertEqual(len(self.alerts("indi_hung")), 1)
            # a second incident raises its own alert
            self.fake.hang()
            self.wait_hung()
            self.assertEqual(len(self.alerts("indi_hung")), 2)

    def test_a_server_silent_for_one_ping_then_answering_is_not_hung(self):
        # A slow but alive driver (an OnStep serial handshake during connectDevices) misses one
        # ping; only INDI_PING_MISSES consecutive misses open an incident.
        with mock.patch.object(support.adp_app, "INDI_PING_INTERVAL_S", 1.0), \
                mock.patch.object(support.adp_app, "INDI_PING_TIMEOUT_S", 0.4):
            with self.server:
                self.wait_reachable()
                connections = self.fake.connections
                with self.assertLogs("adp_app", level="INFO") as logs:
                    self.fake.hang()
                    support.wait_until(
                        lambda: self.alerts("indi_hung") or any(
                            "no answer to a ping" in record.getMessage()
                            for record in logs.records),
                        timeout=5.0, what="one unanswered ping")
                    self.fake.resume()                   # it answers the next ping
                    support.wait_until(
                        lambda: any("answered again" in record.getMessage()
                                    for record in logs.records) or self.alerts("indi_hung"),
                        timeout=5.0, what="the next ping answered")
                time.sleep(0.5)
                self.assertEqual(self.alerts("indi_hung"), [])
                self.assertFalse(self.server.app.indi.hung())
                self.assertTrue(self.view()["reachable"])
                self.assertIsNone(self.view()["detail"])
                self.assertEqual(self.fake.connections, connections)   # never dropped

    def test_a_hung_server_that_is_killed_becomes_indi_is_not_running(self):
        with self.server:
            self.wait_reachable()
            self.fake.hang()
            self.wait_hung()
            self.fake.stop()                             # Stop Ekos: the process is gone
            support.wait_until(
                lambda: self.view()["detail"] == "INDI is not running: tap Start Ekos",
                timeout=5.0, what="the not-running detail")
            self.assertFalse(self.server.app.indi.hung())
            self.assertEqual(len(self.alerts("indi_hung")), 1)


class IndiDeafTests(MonitorServerBase):
    """2026-11-13: the mount's USB port re-enumerated under its driver. indiserver kept every
    connection open and kept broadcasting a trickle (+774 bytes / 10 s) to them, but answered no
    request. Bytes are not answers: only the pinged CONNECTION is."""

    PING_S, TIMEOUT_S = 0.2, 0.3
    server_kwargs = {"feature_modules": ("adp_mount",)}

    def setUp(self):
        super().setUp()
        for name, value in (("INDI_PING_INTERVAL_S", self.PING_S),
                            ("INDI_PING_TIMEOUT_S", self.TIMEOUT_S),
                            ("INDI_RETRY_S", 0.05), ("MOTION_READBACK_S", 0.2)):
            patcher = mock.patch.object(support.adp_app, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def wait_detail(self, detail, timeout=5.0):
        support.wait_until(lambda: self.view()["detail"] == detail, timeout=timeout,
                           what=f"the detail {detail!r}")

    def assert_cleared(self, detail):
        view = dict(self.view())
        position = view.pop("position")
        self.assertEqual(view, {"reachable": False, "ra_h": None, "dec_deg": None,
                                "tracking": None, "motion": {"west": None, "east": None},
                                "detail": detail, "error": None})
        self.assertEqual(set(position), {"synced", "synced_at", "reason"})
        self.assertIs(position["synced"], False)
        self.assertTrue(self.server.app.indi.hung())
        self.assertEqual(self.server.app.indi.hung_detail(), detail)
        self.assertFalse(self.server.app.indi.pulse_ready())
        self.assertFalse(self.server.app.indi.mount_present())


class DeafServerTrickleTests(IndiDeafTests):
    """The whole server is deaf; the trickle keeps reaching the monitor's open connection."""

    def test_a_trickle_is_not_an_answer_the_incident_opens_once_and_ends(self):
        with self.server:
            self.wait_reachable()
            self.fake.deafen()
            started = time.monotonic()
            self.wait_detail(HUNG)
            elapsed = time.monotonic() - started
            # two misses: interval + timeout + (interval) + timeout, plus the 0.25 s pump steps
            self.assertLess(elapsed, 2 * (self.PING_S + self.TIMEOUT_S) + 1.5, elapsed)
            self.assert_cleared(HUNG)
            time.sleep(1.0)                             # the trickle keeps coming, retries go on
            self.assertEqual(self.view()["detail"], HUNG)
            alerts = self.alerts("indi_hung")
            self.assertEqual(len(alerts), 1, alerts)
            self.assertEqual((alerts[0]["level"], alerts[0]["message"]), ("error", HUNG))
            self.fake.undeafen()
            self.wait_reachable()
            self.assertIsNone(self.view()["detail"])
            self.assertFalse(self.server.app.indi.hung())
            self.assertIsNone(self.server.app.indi.hung_detail())
            self.assertEqual(len(self.alerts("indi_hung")), 1)

    def test_the_trickle_alone_never_keeps_a_frozen_view(self):
        # the exact 2026-11-13 symptom: reachable with a frozen RA and no alert for minutes
        with self.server:
            self.wait_reachable()
            self.fake.deafen(trickle_s=0.05)
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline and self.view()["reachable"]:
                time.sleep(0.05)
            self.assertFalse(self.view()["reachable"])
            self.assertIsNone(self.view()["ra_h"])

    def test_reconnect_before_the_incident_opens_does_not_ask_if_the_driver_is_loaded(self):
        # The 2026-11-13 answer was 503 indi_unreachable "...is the mount's driver loaded?": the
        # driver was loaded (the monitor still had its CONNECTION), only deaf.
        with mock.patch.object(support.adp_app, "INDI_PING_INTERVAL_S", 30.0):
            with self.server:
                self.wait_reachable()
                self.fake.deafen()
                with mock.patch.object(adp_mount, "LINK_TIMEOUT_S", 0.5):
                    status, body = self.server.post_json("/api/mount/reconnect")
                self.assertEqual(status, 503, body)
                self.assertEqual((body["error"]["code"], body["error"]["message"]),
                                 ("indi_hung", DRIVER_HUNG))
                self.assertFalse(any(command["name"] == "CONNECTION"
                                     for command in self.fake.commands))

    def test_reconnect_while_deaf_answers_indi_hung_with_restart_kstars(self):
        with self.server:
            self.wait_reachable()
            self.fake.deafen()
            self.wait_detail(HUNG)
            status, body = self.server.post_json("/api/mount/reconnect")
            self.assertEqual(status, 503, body)
            self.assertEqual(body["error"]["code"], "indi_hung")
            self.assertEqual(body["error"]["message"], HUNG)
            self.assertTrue(body["error"]["message"].endswith("tap Restart KStars"))


class DeafMountDriverTests(IndiDeafTests):
    """The server and the camera still answer; the mount driver it had does not."""

    fake_kwargs = {"with_camera": True}

    def test_a_deaf_mount_driver_is_its_own_incident_on_a_kept_connection(self):
        with self.server:
            self.wait_reachable()
            support.wait_until(
                lambda: any(item["device"] == CAMERA and item["name"] == "CONNECTION"
                            for item in self.fake.getprops),
                timeout=5.0, what="a server ping to the camera")
            connections = self.fake.connections
            self.fake.deafen(mount_only=True)
            self.wait_detail(DRIVER_HUNG)
            self.assert_cleared(DRIVER_HUNG)
            time.sleep(1.0)
            self.assertEqual(self.view()["detail"], DRIVER_HUNG)
            self.assertEqual(self.fake.connections, connections)     # the server answers: kept
            alerts = self.alerts("indi_hung")
            self.assertEqual(len(alerts), 1, alerts)
            self.assertEqual(alerts[0]["message"], DRIVER_HUNG)
            # Reconnect names the same cure, not "is the mount's driver loaded?"
            status, body = self.server.post_json("/api/mount/reconnect")
            self.assertEqual(status, 503, body)
            self.assertEqual((body["error"]["code"], body["error"]["message"]),
                             ("indi_hung", DRIVER_HUNG))
            self.fake.undeafen()
            self.wait_reachable()
            self.assertIsNone(self.view()["detail"])
            self.assertFalse(self.server.app.indi.hung())
            self.assertEqual(len(self.alerts("indi_hung")), 1)

    def test_a_deaf_driver_then_a_deaf_server_rewords_without_a_second_alert(self):
        with self.server:
            self.wait_reachable()
            self.fake.deafen(mount_only=True)
            self.wait_detail(DRIVER_HUNG)
            self.fake.deafen()                           # now the camera goes quiet too
            self.wait_detail(HUNG)
            self.assertEqual(len(self.alerts("indi_hung")), 1)
            # a fresh connection where only the camera answers stays the mount's incident
            self.fake.deafen(mount_only=True)
            self.wait_detail(DRIVER_HUNG)
            self.assertTrue(self.server.app.indi.hung())
            self.assertEqual(len(self.alerts("indi_hung")), 1)
            self.fake.undeafen()
            self.wait_reachable()
            self.assertFalse(self.server.app.indi.hung())
            self.assertEqual(len(self.alerts("indi_hung")), 1)

    def test_a_busy_camera_and_a_blob_stream_are_not_a_hang(self):
        # A 60 s exposure: the camera driver answers nothing and BLOBs stream to every client;
        # the mount answers its own ping, so nothing is hung.
        with self.server:
            self.wait_reachable()
            self.fake.camera_silent = True
            self.fake.stream_blobs()
            time.sleep(2.0)                              # many ping rounds
            self.assertTrue(self.view()["reachable"])
            self.assertIsNone(self.view()["detail"])
            self.assertEqual(self.alerts("indi_hung"), [])

    def test_a_blob_stream_does_not_hide_a_deaf_mount(self):
        with self.server:
            self.wait_reachable()
            self.fake.stream_blobs()
            self.fake.deafen(mount_only=True)
            self.wait_detail(DRIVER_HUNG)
            self.assertEqual(len(self.alerts("indi_hung")), 1)


class CameraOnlyTests(IndiDeafTests):
    """A server with no mount driver: getProperties for the mount is never answered, and that is
    "no mount driver", never "hung"."""

    fake_kwargs = {"with_mount": False, "with_camera": True}

    def test_a_camera_only_server_is_not_hung(self):
        with self.server:
            self.wait_detail(NO_DRIVER)
            support.wait_until(
                lambda: any(item["device"] == CAMERA and item["name"] == "CONNECTION"
                            for item in self.fake.getprops),
                timeout=5.0, what="a server ping to the camera")
            time.sleep(1.5)                              # many ping rounds
            self.assertEqual(self.view()["detail"], NO_DRIVER)
            self.assertFalse(self.server.app.indi.hung())
            self.assertEqual(self.alerts("indi_hung"), [])
            self.assertFalse(any(item["device"] == MOUNT for item in self.fake.getprops))

    def test_a_deaf_camera_only_server_is_hung_and_recovers(self):
        with self.server:
            self.wait_detail(NO_DRIVER)
            self.fake.deafen()
            self.wait_detail(HUNG)
            self.assertEqual(len(self.alerts("indi_hung")), 1)
            self.fake.undeafen()
            self.wait_detail(NO_DRIVER)
            self.assertFalse(self.server.app.indi.hung())

    def test_reconnect_with_no_mount_driver_still_says_unreachable(self):
        with self.server:
            self.wait_detail(NO_DRIVER)
            with mock.patch.object(adp_mount, "LINK_TIMEOUT_S", 0.5):
                status, body = self.server.post_json("/api/mount/reconnect")
            self.assertEqual(status, 503, body)
            self.assertEqual(body["error"]["code"], "indi_unreachable")


class MountStateGraceTests(MonitorServerBase):
    """A connected mount that never reports its tracking state does not look healthy."""

    def test_connected_without_track_state_says_so_after_the_grace(self):
        original = self.fake._definitions

        def without_track_state(name=None):
            text = original(name)
            start = text.find('<defSwitchVector device="LX200 OnStep" name="TELESCOPE_TRACK_STATE"')
            if start < 0:
                return text
            end = text.index("</defSwitchVector>", start) + len("</defSwitchVector>")
            return text[:start] + text[end:]

        self.fake._definitions = without_track_state
        with mock.patch.object(support.adp_app, "MOUNT_STATE_GRACE_S", 0.6):
            with self.server:
                self.wait_reachable()
                support.wait_until(lambda: self.view()["detail"] == NO_STATE, timeout=5.0,
                                   what="the not-reporting detail")
                view = self.view()
                self.assertTrue(view["reachable"])
                self.assertIsNone(view["tracking"])
                status, body = self.server.get_json("/api/status")
                self.assertEqual(body["mount"]["detail"], NO_STATE)
                self.assertIsNone(body["mount"]["tracking"])

    def test_a_full_mount_has_no_detail(self):
        with mock.patch.object(support.adp_app, "MOUNT_STATE_GRACE_S", 0.3):
            with self.server:
                self.wait_reachable()
                time.sleep(0.8)
                self.assertIsNone(self.view()["detail"])
                self.assertTrue(self.view()["tracking"])


class StatusNeverWaitsForTheConnectionTests(MonitorServerBase):
    """``_io`` is held for as long as a pump or a blocked send takes; /api/status must not wait."""

    def test_status_and_the_hour_angle_answer_while_the_connection_is_busy(self):
        self.server.app.status_provider("site", lambda: {"lon": -75.7})   # the E4: computed LST
        with self.server:
            self.wait_reachable()
            indi = self.server.app.indi
            busy, release = threading.Event(), threading.Event()

            def hold():
                with indi._io:
                    busy.set()
                    release.wait(20.0)

            holder = threading.Thread(target=hold, daemon=True)
            holder.start()
            self.addCleanup(holder.join, 5.0)
            self.addCleanup(release.set)
            self.assertTrue(busy.wait(5.0))
            started = time.monotonic()
            self.assertIsNotNone(self.server.app._mount_ha())
            self.assertEqual(indi.site_coord(), {"LAT": "45.4", "LONG": "-75.7"})
            status, body = self.server.get_json("/api/status", timeout=5.0)
            self.assertLess(time.monotonic() - started, 1.5)
            self.assertEqual(status, 200)
            self.assertTrue(body["mount"]["reachable"])
            release.set()

    def test_the_cached_values_go_with_the_connection(self):
        with self.server:
            self.wait_reachable()
            self.assertEqual(self.server.app.indi.ra_lst(), (11.606, None))
            self.fake.set_connected(False)
            support.wait_until(lambda: not self.view()["reachable"], what="the mount to drop")
            self.assertEqual(self.server.app.indi.ra_lst(), (None, None))
            self.assertIsNone(self.server.app.indi.site_coord())
            self.assertIsNone(self.server.app._mount_ha())


if __name__ == "__main__":
    unittest.main()
