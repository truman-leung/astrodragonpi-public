"""IndiMonitor: the mount's own error in status.mount and the tracking_lost alert (H10, 2026-11-13:
OnStep stopped tracking by itself with "Under Pole Limit Exceeded" and the app said nothing)."""
from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from tests.pi import support
from tests.pi.fakes.mount_indi import LIMIT_ERROR, FakeMountServer

SETTLE_S = 0.4          # TRACKING_LOST_SETTLE_S for these tests (5 s on the Pi)
PAST_SETTLE_S = SETTLE_S + 0.8
LIMIT_ALERT = ("The mount stopped tracking: Under Pole Limit Exceeded. Stars will trail. "
               "Rewind the platform, tap Reset mount position on the Mount screen, then tap "
               "Start Ekos (power-cycle the E4 only if that fails)")
NO_REASON_ALERT = ("The mount stopped tracking: no reason given. Stars will trail. "
                   "Tap Start Ekos to turn tracking back on")


class TrackingLostBase(unittest.TestCase):
    fake_kwargs: dict = {}

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        patcher = mock.patch.object(support.adp_app, "TRACKING_LOST_SETTLE_S", SETTLE_S)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.fake = FakeMountServer(**self.fake_kwargs)
        self.prepare_fake(self.fake)
        self.fake.start()
        self.server = support.Server(self.tmp, indi_port=self.fake.port)

    def prepare_fake(self, fake) -> None:
        """Set the fake's starting state before anything connects (overridden by tests)."""

    def tearDown(self):
        self.server.app.close()
        self.fake.stop()
        self._tmp.cleanup()

    def view(self) -> dict:
        return self.server.app.indi.mount_view()

    def wait_view(self, predicate, what: str) -> dict:
        support.wait_until(lambda: predicate(self.view()), timeout=5.0, what=what)
        return self.view()

    def wait_reachable(self) -> dict:
        return self.wait_view(lambda view: view["reachable"], "mount reachable")

    def alerts(self) -> list:
        return [alert for alert in self.server.app.alerts.recent(200)
                if alert["kind"] == "tracking_lost"]

    def wait_alerts(self, count: int) -> list:
        support.wait_until(lambda: len(self.alerts()) >= count, timeout=5.0,
                           what=f"{count} tracking_lost alert(s)")
        return self.alerts()


class MountErrorTests(TrackingLostBase):
    def test_the_fault_is_in_status_mount_with_a_plain_detail(self):
        with self.server:
            view = self.wait_reachable()
            self.assertIsNone(view["error"])
            self.assertIsNone(view["detail"])
            self.assertTrue(view["tracking"])
            self.fake.fault()                        # Error=Under Pole Limit Exceeded, Tracking=Idle
            view = self.wait_view(lambda v: v["error"] and v["tracking"] is False, "the fault")
            self.assertEqual(view["error"], LIMIT_ERROR)
            self.assertTrue(view["reachable"])
            self.assertEqual(view["detail"],
                             "the mount reports: Under Pole Limit Exceeded — tracking is off: "
                             "tap Reset mount position (Mount screen)")
            _, body = self.server.get_json("/api/status")
            self.assertEqual(body["mount"]["error"], LIMIT_ERROR)
            self.assertEqual(body["mount"]["detail"], view["detail"])
            self.assertIs(body["mount"]["tracking"], False)
            self.assertTrue(body["mount"]["reachable"])

    def test_an_error_while_tracking_omits_the_tracking_part_and_clears(self):
        with self.server:
            self.wait_reachable()
            self.fake.set_error("Some Other Error")
            view = self.wait_view(lambda v: v["error"], "the error")
            self.assertEqual(view["detail"], "the mount reports: Some Other Error")
            self.assertTrue(view["tracking"])
            self.fake.set_error(None)                 # the driver's "None" text is no error
            view = self.wait_view(lambda v: v["error"] is None, "the error to clear")
            self.assertIsNone(view["detail"])

    def test_unreachable_keeps_its_own_detail_and_no_error(self):
        with self.server:
            self.wait_reachable()
            self.fake.fault()
            self.wait_view(lambda v: v["error"], "the fault")
            self.fake.set_connected(False)
            view = self.wait_view(lambda v: not v["reachable"], "the mount to drop")
            self.assertIsNone(view["error"])
            self.assertEqual(view["detail"], "mount driver is not connected: tap Reconnect mount")

    def test_empty_or_none_texts_are_no_error(self):
        onstep_error = support.adp_app.onstep_error
        self.assertIsNone(onstep_error({}))
        self.assertIsNone(onstep_error(None))
        self.assertIsNone(onstep_error({"Error": ""}))
        self.assertIsNone(onstep_error({"Error": " None "}))
        self.assertEqual(onstep_error({"Error": " Under Pole Limit Exceeded "}), LIMIT_ERROR)


class TrackingLostAlertTests(TrackingLostBase):
    def test_one_error_alert_on_true_to_false_with_the_limit_wording(self):
        with self.server:
            self.wait_reachable()
            self.fake.fault()
            alerts = self.wait_alerts(1)
            time.sleep(PAST_SETTLE_S * 2)             # still the same incident
            alerts = self.alerts()
            self.assertEqual(len(alerts), 1, alerts)
            self.assertEqual(alerts[0]["level"], "error")
            self.assertEqual(alerts[0]["message"], LIMIT_ALERT)

    def test_no_reason_and_other_errors_say_tap_start_ekos(self):
        with self.server:
            self.wait_reachable()
            self.fake.set_tracking("Off")
            self.assertEqual(self.wait_alerts(1)[0]["message"], NO_REASON_ALERT)
        self.assertEqual(support.adp_app.tracking_lost_message("Motor Fault"),
                         "The mount stopped tracking: Motor Fault. Stars will trail. "
                         "Tap Start Ekos to turn tracking back on")

    def test_a_short_blip_does_not_alert(self):
        with self.server:
            self.wait_reachable()
            self.fake.set_tracking("Off")
            time.sleep(SETTLE_S / 4)
            self.fake.set_tracking("On")
            time.sleep(PAST_SETTLE_S)
            self.assertEqual(self.alerts(), [])
            self.assertTrue(self.view()["tracking"])

    def test_tracking_off_during_a_press_waits_for_the_press_to_end(self):
        with self.server:
            self.wait_reachable()
            self.fake.set_motion("Off", "On")         # a W/E press is running
            self.fake.set_tracking("Off")
            time.sleep(PAST_SETTLE_S)
            self.assertEqual(self.alerts(), [])       # never while the press runs
            self.fake.set_motion("Off", "Off")
            self.fake.set_tracking("On")              # tracking back on when the press ended
            time.sleep(PAST_SETTLE_S)
            self.assertEqual(self.alerts(), [])
            # a press that ends with tracking still off alerts once the settle window passes
            self.fake.set_motion("Off", "On")
            self.fake.set_tracking("Off")
            time.sleep(SETTLE_S / 2)
            self.fake.set_motion("Off", "Off")
            self.assertEqual(self.wait_alerts(1)[0]["message"], NO_REASON_ALERT)

    def test_re_armed_only_after_tracking_is_seen_again(self):
        with self.server:
            self.wait_reachable()
            self.fake.fault()
            self.wait_alerts(1)
            self.fake.set_error(None)
            self.fake.set_tracking("Off")             # still off: same incident
            time.sleep(PAST_SETTLE_S)
            self.assertEqual(len(self.alerts()), 1)
            self.fake.set_tracking("On")
            self.wait_view(lambda v: v["tracking"] is True, "tracking back on")
            time.sleep(0.4)
            self.fake.set_tracking("Off")
            alerts = self.wait_alerts(2)
            self.assertEqual(len(alerts), 2)
            self.assertEqual(alerts[0]["message"], LIMIT_ALERT)
            self.assertEqual(alerts[1]["message"], NO_REASON_ALERT)

    def test_unreachable_is_not_tracking_lost_and_the_next_connection_starts_afresh(self):
        with self.server:
            self.wait_reachable()
            self.fake.set_connected(False)            # the E4 lost power: no tracking_lost
            self.wait_view(lambda v: not v["reachable"], "the mount to drop")
            with self.fake._lock:
                self.fake.tracking = "Off"            # it comes back with tracking off
            self.fake.set_connected(True)
            view = self.wait_reachable()
            time.sleep(PAST_SETTLE_S)
            self.assertIs(self.view()["tracking"], False, view)
            self.assertEqual(self.alerts(), [])

    def test_an_expected_change_does_not_alert_and_disarms(self):
        with self.server:
            self.wait_reachable()
            monitor = self.server.app.indi
            with monitor.tracking_change_expected():
                self.fake.set_tracking("Off")
                time.sleep(PAST_SETTLE_S)
            time.sleep(PAST_SETTLE_S)                 # still off after it: no prior True counts
            self.assertEqual(self.alerts(), [])
            self.fake.set_tracking("On")
            self.wait_view(lambda v: v["tracking"] is True, "tracking back on")
            time.sleep(0.4)
            self.fake.set_tracking("Off")
            self.wait_alerts(1)


class FirstSampleTests(TrackingLostBase):
    def prepare_fake(self, fake) -> None:
        fake.tracking = "Off"                         # the app starts on an already-faulted mount
        fake.error_text = LIMIT_ERROR

    def test_tracking_off_at_the_first_sample_does_not_alert(self):
        with self.server:
            view = self.wait_reachable()
            time.sleep(PAST_SETTLE_S)
            self.assertIs(view["tracking"], False)
            self.assertEqual(view["error"], LIMIT_ERROR)
            self.assertEqual(self.alerts(), [])
            # a monitor reconnect (connection dropped) is a fresh start too
            self.fake.set_error(None)
            self.fake.set_tracking("On")
            self.wait_view(lambda v: v["tracking"] is True, "tracking on")
            self.fake.drop_clients(0)
            with self.fake._lock:
                self.fake.tracking = "Off"
            support.wait_until(lambda: self.fake.connections >= 2, timeout=10.0,
                               what="the monitor to reconnect")
            self.wait_view(lambda v: v["reachable"] and v["tracking"] is False,
                           "reachable again, tracking off")
            time.sleep(PAST_SETTLE_S)
            self.assertEqual(self.alerts(), [])


if __name__ == "__main__":
    unittest.main()
