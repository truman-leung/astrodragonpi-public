"""status.night -- the Tonight checklist and the Sync Ekos validity (night-start spec 3.1/3.2)."""
from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path

from tests.pi import support
from tests.pi.fakes.mount_indi import FakeMountServer

import adp_align  # noqa: E402  (support puts pi/ on sys.path)
import adp_app  # noqa: E402
import adp_liveview_api  # noqa: E402


class NightBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        support.clock_marker(self.tmp / "field")
        self.server = support.Server(self.tmp)
        self.app = self.server.app
        self.app.refresh_clock(force=True)          # the marker opens the gate without a request
        # A stable view for the pure checklist tests; the e2e classes use the real monitor.
        self._mount = {"reachable": False, "ra_h": None, "dec_deg": None, "tracking": None,
                       "motion": {"west": None, "east": None},
                       "detail": adp_app.MOUNT_DETAIL_NO_INDI, "error": None}
        self.app.indi.mount_view = lambda: dict(self._mount)
        self.app.indi.connected_since = lambda: None
        self.app.indi.connected_at = lambda: None

    def tearDown(self):
        self.server.app.close()
        self._tmp.cleanup()

    def set_mount(self, **fields):
        self._mount.update(fields)

    def provider(self, name: str, value) -> None:
        self.app.status_provider(name, lambda: value)

    def night(self, step: str | None = None):
        night = adp_app.night_status(self.app)
        return night if step is None else night[step]

    def set_preflight(self, *, status="PASS", at=None, boot_id=support.TEST_BOOT_ID) -> dict:
        record = {"checks": [{"status": status, "check": "clock", "detail": "clock is fine"}],
                  "exit_code": 0 if status != "FAIL" else 1,
                  "at": at or adp_app.utc_iso(), "job_id": "preflight-1", "boot_id": boot_id}
        self.app.state.set(adp_app.PREFLIGHT_STATE_KEY, record)
        return record

    def set_sync(self, *, mono_s=None, boot_id=support.TEST_BOOT_ID, synced_at=None) -> dict:
        record = {"job_id": "whereami-1", "ra_h": 1.0, "dec_deg": 2.0,
                  "synced_at": synced_at or adp_app.utc_iso(),
                  "mono_s": self.app.boot() if mono_s is None else mono_s,
                  "boot_id": boot_id, "mcp": {}, "indi": {}}
        self.app.state.set(adp_app.WHEREAMI_SYNC_STATE_KEY, record)
        return record

    def set_position_reset(self, *, mono_s=None, boot_id=support.TEST_BOOT_ID) -> dict:
        record = {"at": adp_app.utc_iso(), "mono_s": self.app.boot() if mono_s is None else mono_s,
                  "boot_id": boot_id, "ra_h": 5.0, "dec_deg": 90.0}
        self.app.state.set(adp_app.POSITION_RESET_STATE_KEY, record)
        return record


class NightChecklistTests(NightBase):
    def test_steps_and_ready_missing_in_part_one_order(self):
        night = self.night()
        self.assertEqual(night["ready"], {"state": "todo",
                                          "missing": ["preflight", "ekos", "focus", "alignment",
                                                      "travel", "position"]})
        self.assertEqual(night["clock"]["state"], "done")           # the marker is set
        self.assertEqual(night["preflight"]["state"], "todo")
        self.assertEqual(night["ekos"]["state"], "attention")
        self.assertEqual(night["ekos"]["detail"], adp_app.MOUNT_DETAIL_NO_INDI)
        self.assertEqual(night["site"]["state"], "done")
        self.assertEqual(night["site"]["detail"], "Balcony default (no GPS fix)")
        self.assertEqual(night["focus"]["state"], "todo")
        self.assertEqual(night["alignment"]["state"], "todo")
        self.assertEqual(night["travel"]["state"], "todo")
        self.assertIn("START", night["travel"]["detail"])
        self.assertEqual(night["position"]["state"], "todo")
        self.assertIn("not synced yet", night["position"]["detail"])
        self.assertEqual(night["guiding"]["state"], "skip")
        self.assertNotIn("guiding", night["ready"]["missing"])

    def test_clock_not_ok_is_attention_with_the_checker_detail(self):
        (self.tmp / "field" / "timesync").unlink()
        self.app.refresh_clock(force=True)
        night = self.night()
        self.assertEqual(night["clock"]["state"], "attention")
        self.assertIn("clock", night["ready"]["missing"])

    def test_preflight_done_attention_and_the_six_hour_rule(self):
        self.set_preflight()
        self.assertEqual(self.night("preflight")["state"], "done")
        self.assertIn("no FAIL", self.night("preflight")["detail"])
        self.assertEqual(self.night("preflight")["at"], self.app.state.get(
            adp_app.PREFLIGHT_STATE_KEY)["at"])

        self.set_preflight(status="FAIL")
        step = self.night("preflight")
        self.assertEqual(step["state"], "attention")
        self.assertIn("FAIL", step["detail"])
        self.assertIn("clock", step["detail"])

        # a FAIL is attention even when the run is older than 6 h: the reason still stands
        old = adp_app.utc_iso(time.time() - adp_app.PREFLIGHT_FRESH_S - 600)
        self.set_preflight(status="FAIL", at=old)
        step = self.night("preflight")
        self.assertEqual(step["state"], "attention")
        self.assertIn("FAIL", step["detail"])
        self.assertIn("run it again", step["detail"])

        # older than 6 h under the same boot: not fresh any more, so the step is todo again
        old = adp_app.utc_iso(time.time() - adp_app.PREFLIGHT_FRESH_S - 600)
        self.set_preflight(at=old)
        step = self.night("preflight")
        self.assertEqual(step["state"], "todo")
        self.assertIn("run it again", step["detail"])

        # a run under another boot is never tonight's result
        self.set_preflight(boot_id="another-boot")
        step = self.night("preflight")
        self.assertEqual(step["state"], "todo")
        self.assertIn("reboot", step["detail"])

    def test_preflight_just_under_six_hours_is_still_fresh(self):
        self.set_preflight(at=adp_app.utc_iso(time.time() - adp_app.PREFLIGHT_FRESH_S + 60))
        self.assertEqual(self.night("preflight")["state"], "done")

    def test_preflight_fresh_endpoint_fields(self):
        self.set_preflight(at=adp_app.utc_iso(time.time() - 3600))
        with self.server:
            status, last = self.server.get_json("/api/preflight/last")
            self.assertEqual(status, 200)
            self.assertIs(last["fresh"], True)
            self.assertAlmostEqual(last["age_s"], 3600, delta=5)
            self.set_preflight(at=adp_app.utc_iso(time.time() - adp_app.PREFLIGHT_FRESH_S - 60))
            _, stale = self.server.get_json("/api/preflight/last")
        self.assertIs(stale["fresh"], False)
        self.assertIs(stale["stale"], False)          # same boot, only not fresh

    def test_ekos_step_states(self):
        self.set_mount(reachable=True, tracking=True, error=None, detail=None)
        self.provider("ekos", {"connected": True})
        step = self.night("ekos")
        self.assertEqual(step["state"], "done")
        self.assertIn("tracking", step["detail"])

        self.provider("ekos", {"connected": False})
        step = self.night("ekos")
        self.assertEqual(step["state"], "attention")
        self.assertIn("Start Ekos", step["detail"])

        self.set_mount(error="Under Pole Limit Exceeded", tracking=False)
        step = self.night("ekos")
        self.assertEqual(step["state"], "attention")
        self.assertIn("Under Pole Limit Exceeded", step["detail"])
        self.assertIn("Reset mount position", step["detail"])

        self.set_mount(error=None, tracking=False)
        step = self.night("ekos")
        self.assertEqual(step["state"], "attention")
        self.assertIn("tracking is off", step["detail"])

        self.set_mount(tracking=None, detail=adp_app.MOUNT_DETAIL_NO_STATE)
        step = self.night("ekos")
        self.assertEqual(step["state"], "attention")
        self.assertEqual(step["detail"], adp_app.MOUNT_DETAIL_NO_STATE)

        self.set_mount(reachable=False, detail="mount driver is not connected: tap Reconnect mount")
        self.assertEqual(self.night("ekos")["detail"],
                         "mount driver is not connected: tap Reconnect mount")

    def test_site_step_states(self):
        self.provider("site", {"source": "gps", "lat": 46.12, "lon": -74.9, "height_m": 250.0,
                               "set_at": "2026-11-18T21:30:00Z", "mount_match": True})
        step = self.night("site")
        self.assertEqual(step["state"], "done")
        self.assertEqual(step["detail"], "GPS site 46.1200 -74.9000, the mount matches")
        self.assertEqual(step["at"], "2026-11-18T21:30:00Z")

        self.provider("site", {"source": "gps", "lat": 46.12, "lon": -74.9, "mount_match": False})
        step = self.night("site")
        self.assertEqual(step["state"], "attention")
        self.assertIn("does not match", step["detail"])

        self.provider("site", {"source": "gps", "lat": 46.12, "lon": -74.9, "mount_match": None})
        step = self.night("site")
        self.assertEqual(step["state"], "done")
        self.assertIn("not pushed to the mount yet", step["detail"])

    def test_focus_step_and_record_improvements(self):
        self.assertTrue(adp_liveview_api.record_focus(self.app, 2.35, 7))
        step = self.night("focus")
        self.assertEqual(step["state"], "done")
        record = self.app.state.get(adp_app.NIGHT_FOCUS_STATE_KEY)
        self.assertEqual(record["best_hfr_px"], 2.35)
        self.assertEqual(record["seq"], 7)
        self.assertEqual(record["boot_id"], support.TEST_BOOT_ID)
        self.assertEqual(step["detail"], f"best 2.35 px at {adp_app._clock_text(record['at'])}")
        self.assertEqual(step["at"], record["at"])
        self.assertFalse(adp_liveview_api.record_focus(self.app, 3.5, 8))   # worse: kept
        self.assertEqual(adp_liveview_api.tonight_best_hfr(self.app), 2.35)
        self.assertTrue(adp_liveview_api.record_focus(self.app, 1.8, 9))   # better: replaced
        self.assertEqual(self.app.state.get(adp_app.NIGHT_FOCUS_STATE_KEY)["best_hfr_px"], 1.8)
        # a record from another boot is stale: the step is todo and the helper does not show it
        record["boot_id"] = "another-boot"
        self.app.state.set(adp_app.NIGHT_FOCUS_STATE_KEY, record)
        self.assertIsNone(adp_liveview_api.tonight_best_hfr(self.app))
        self.assertEqual(self.night("focus")["state"], "todo")

    def test_alignment_step_and_stale_after_reboot(self):
        self.assertFalse(adp_align.record_alignment(self.app, float("nan")))
        self.assertIsNone(self.app.state.get(adp_app.NIGHT_ALIGN_STATE_KEY))
        self.assertTrue(adp_align.record_alignment(self.app, 0.1249, "aligned", "slew-1"))
        step = self.night("alignment")
        self.assertEqual(step["state"], "done")
        self.assertIn("pole error 0.12 deg", step["detail"])
        self.assertIn("(aligned)", step["detail"])
        record = self.app.state.get(adp_app.NIGHT_ALIGN_STATE_KEY)
        self.assertEqual(record["job_id"], "slew-1")
        record["boot_id"] = "another-boot"
        self.app.state.set(adp_app.NIGHT_ALIGN_STATE_KEY, record)
        self.assertEqual(self.night("alignment")["state"], "todo")

    def test_travel_step_states(self):
        self.app.travel.reset()
        step = self.night("travel")
        self.assertEqual(step["state"], "done")
        self.assertEqual(step["detail"], "71 min left")
        self.assertIsNotNone(step["at"])

        self.app.travel.add_move(17.0, "test")
        step = self.night("travel")
        self.assertEqual(step["state"], "attention")
        self.assertIn("rewind", step["detail"])

        self.app.travel.add_move(1.0, "test")                 # past END: clamped
        step = self.night("travel")
        self.assertEqual(step["state"], "attention")
        self.assertIn("no travel left", step["detail"])

    def test_position_states(self):
        self.assertEqual(self.night("position")["state"], "todo")
        self.set_sync()
        step = self.night("position")
        self.assertEqual(step["state"], "done")
        record = self.app.state.get(adp_app.WHEREAMI_SYNC_STATE_KEY)
        self.assertEqual(step["detail"], f"synced at {adp_app._clock_text(record['synced_at'])}")

        # the mount reconnected after the sync: not synced since that connection
        self.app.indi.connected_since = lambda: self.app.boot() + 10.0
        self.app.indi.connected_at = lambda: "2026-11-18T21:30:00Z"
        step = self.night("position")
        self.assertEqual(step["state"], "todo")
        self.assertIn("not synced since the mount connected at", step["detail"])

        # a sync older than the last START reset: attention (the Dob was rewound since)
        self.app.indi.connected_since = lambda: None
        self.app.indi.connected_at = lambda: None
        self.app.travel.reset()
        step = self.night("position")
        self.assertEqual(step["state"], "attention")
        self.assertIn("rewound since the sync", step["detail"])

        # a Reset mount position after the sync: attention too (pointing is approximate again)
        self.set_sync()
        self.set_position_reset()
        step = self.night("position")
        self.assertEqual(step["state"], "attention")
        self.assertIn("position was reset since the sync", step["detail"])

        # a sync from a previous boot never counts
        self.set_sync(boot_id="another-boot")
        self.app.travel.reset()
        step = self.night("position")
        self.assertEqual(step["state"], "todo")
        self.assertIn("rebooted since the sync", step["detail"])

    def test_position_reset_with_only_an_iso_stamp_supersedes_the_sync(self):
        # the MountTracking record may carry only {at, boot_id}: ordered against synced_at
        self.set_sync(synced_at="2026-11-18T21:00:00Z")
        self.app.state.set(adp_app.POSITION_RESET_STATE_KEY,
                           {"at": "2026-11-18T21:05:00Z", "boot_id": support.TEST_BOOT_ID})
        step = self.night("position")
        self.assertEqual(step["state"], "attention")
        self.assertIn("position was reset since the sync", step["detail"])

        # a reset from before the sync is the normal order: the sync stands
        self.set_sync(synced_at="2026-11-18T21:10:00Z")
        self.assertEqual(self.night("position")["state"], "done")

    def test_guiding_step_states(self):
        self.assertEqual(self.night("guiding")["state"], "skip")
        self.provider("phd2", {"running": True, "connected": True, "state": "Looping"})
        step = self.night("guiding")
        self.assertEqual(step["state"], "todo")
        self.assertIn("Looping", step["detail"])

        self.provider("phd2", {"running": True, "connected": True, "state": "Guiding",
                               "settle": {"state": "settling", "detail": "settling…"}})
        step = self.night("guiding")
        self.assertEqual(step["state"], "attention")
        self.assertEqual(step["detail"], "settling…")

        self.provider("phd2", {"running": True, "connected": True, "state": "Guiding",
                               "settle": {"state": "settled", "detail": "settled (0.60 px)",
                                          "rms_px": 0.6}})
        step = self.night("guiding")
        self.assertEqual(step["state"], "done")
        self.assertEqual(step["detail"], "settled (0.60 px)")

        self.provider("phd2", {"running": True, "connected": True, "state": "Stopped",
                               "settle": {"state": "failed", "error": "timeout"}})
        step = self.night("guiding")
        self.assertEqual(step["state"], "attention")
        self.assertIn("settle failed: timeout", step["detail"])

        self.provider("phd2", {"running": True, "connected": True, "state": "LostLock"})
        step = self.night("guiding")
        self.assertEqual(step["state"], "attention")
        self.assertIn("guide star was lost", step["detail"])

        self.provider("phd2", {"running": True, "connected": False, "state": "Guiding"})
        self.assertEqual(self.night("guiding")["state"], "skip")

    def test_ready_done_when_every_step_is_done_and_skipped_guiding(self):
        self.set_preflight()
        self.set_mount(reachable=True, tracking=True, error=None, detail=None)
        self.provider("ekos", {"connected": True})
        adp_liveview_api.record_focus(self.app, 2.0, 1)
        adp_align.record_alignment(self.app, 0.2, "aligned", "j1")
        self.app.travel.reset()
        self.set_sync()
        night = self.night()
        self.assertEqual(night["ready"], {"state": "done", "missing": []})
        with self.server:
            status, body = self.server.get_json("/api/status")
            self.assertEqual(status, 200)
            self.assertEqual(body["night"]["ready"], {"state": "done", "missing": []})
            self.assertEqual(body["night"]["focus"]["state"], "done")
            self.assertEqual(body["night"]["guiding"]["state"], "skip")


class NightMountPositionE2ETests(unittest.TestCase):
    """status.mount.position and night.position against the fake mount's real monitor."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        support.clock_marker(self.tmp / "field")
        self.fake = FakeMountServer().start()
        self.server = support.Server(self.tmp, indi_port=self.fake.port)
        self.addCleanup(self.fake.stop)
        self.addCleanup(self._tmp.cleanup)
        self.addCleanup(self.server.app.close)

    def status_position(self) -> dict:
        status, body = self.server.get_json("/api/status")
        self.assertEqual(status, 200)
        return body["mount"]["position"]

    def sync_now(self) -> None:
        app = self.server.app
        app.state.set(adp_app.WHEREAMI_SYNC_STATE_KEY,
                      {"job_id": "j", "ra_h": 1.0, "dec_deg": 2.0, "synced_at": adp_app.utc_iso(),
                       "mono_s": app.boot(), "boot_id": app.clock.boot_id(), "mcp": {}, "indi": {}})

    def wait_reachable(self) -> None:
        support.wait_until(lambda: self.server.app.indi.mount_view()["reachable"],
                           timeout=5.0, what="the fake mount")

    def test_synced_after_connect_then_reset_then_rewind(self):
        with self.server:
            self.wait_reachable()
            position = self.status_position()
            self.assertFalse(position["synced"])
            self.assertIn("not synced", position["reason"])
            self.sync_now()
            position = self.status_position()
            self.assertIs(position["synced"], True)
            self.assertIsNone(position["reason"])
            self.server.app.travel.reset()
            position = self.status_position()
            self.assertIs(position["synced"], False)
            self.assertIn("rewound since the sync", position["reason"])
            # a Reset mount position after the sync invalidates it too
            self.sync_now()
            self.server.app.state.set(adp_app.POSITION_RESET_STATE_KEY,
                                      {"at": adp_app.utc_iso(), "mono_s": self.server.app.boot(),
                                       "boot_id": self.server.app.clock.boot_id(),
                                       "ra_h": 5.0, "dec_deg": 90.0})
            position = self.status_position()
            self.assertIn("position was reset since the sync", position["reason"])

    def test_a_mount_reconnect_invalidates_the_sync(self):
        with self.server:
            self.wait_reachable()
            self.sync_now()
            self.assertIs(self.status_position()["synced"], True)
            self.fake.set_connected(False)
            support.wait_until(lambda: not self.server.app.indi.mount_view()["reachable"],
                               timeout=5.0, what="the mount to drop")
            self.fake.set_connected(True)
            self.wait_reachable()
            position = self.status_position()
            self.assertIs(position["synced"], False)
            self.assertIn("not synced since the mount connected at", position["reason"])


class TravelMountBasisE2ETests(unittest.TestCase):
    """travel from the mount's hour angle (night-start 3.2) with the fake mount's TIME_LST."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        support.clock_marker(self.tmp / "field")
        self.addCleanup(self._tmp.cleanup)

    def make(self, **fake_kwargs):
        fake = FakeMountServer(**fake_kwargs).start()
        self.addCleanup(fake.stop)
        # no background status tick: the fake steps LST and RA in two messages, and a sample
        # taken between them would be a (correctly re-based) non-physical HA jump (F1)
        server = support.Server(self.tmp, indi_port=fake.port, status_interval_s=3600.0)
        self.addCleanup(server.app.close)
        return fake, server

    def test_mount_basis_reads_the_platform_motion_not_the_clock(self):
        fake, server = self.make(time_lst=11.606)
        with server:
            app = server.app

            def seen(predicate, what):
                support.wait_until(predicate, timeout=5.0, what=what)

            seen(lambda: app.indi.mount_view()["reachable"], "the fake mount")
            # the fake LST steps instantly; the travel's clock steps with it so every HA change
            # is physically possible (review 2026-11-18 F1: a change faster than sidereal with no
            # press or app move is a readback jump and is re-based away)
            clock = {"t": adp_app.boottime()}
            app.travel.clock = lambda: clock["t"]
            record = app.travel.reset()
            self.assertEqual(record["basis"], "mount")
            self.assertEqual(record["position_deg"], 0.0)
            self.assertEqual(record["left_min"], 71.0)
            self.assertEqual(app.state.get(adp_app.TRAVEL_STATE_KEY)["ha_at_reset"], 0.0)

            clock["t"] += 900.0                       # 15 min of tracking...
            fake.set_lst(11.856)                      # ...HA +0.25 h = 3.75 deg
            seen(lambda: ((app.indi.prop("LX200 OnStep", "TIME_LST") or {}).get("values") or {}
                          ).get("LST") == "11.856000",
                 "the new LST to reach the monitor")
            status = app.travel.status()
            self.assertEqual(status["basis"], "mount")
            self.assertAlmostEqual(status["position_deg"], 3.75, places=1)
            self.assertAlmostEqual(status["left_min"], 56.0, places=0)

            # a nudge toward END (west: RA down) is counted by the mount itself
            fake.set_ra(11.606 - 300.0 / 54000.0)
            seen(lambda: abs((app.indi.mount_view()["ra_h"] or 0) - (11.606 - 300.0 / 54000.0)) < 1e-6,
                 "the nudge to reach the monitor")
            self.assertAlmostEqual(app.travel.status()["position_deg"], 3.75 + 300.0 / 3600.0,
                                   places=2)

            # tracking off, both RA and LST advance at the sidereal rate: no travel used
            before = app.travel.status()["position_deg"]
            fake.set_tracking("Off")
            seen(lambda: app.indi.mount_view()["tracking"] is False, "tracking off")
            ra_now = app.indi.mount_view()["ra_h"]
            clock["t"] += 900.0
            fake.set_lst(11.856 + 0.25)
            fake.set_ra((ra_now + 0.25) % 24.0)       # the RA readback drifts with the sky
            seen(lambda: (app.indi.mount_view()["ra_h"] or 0) > ra_now + 0.2,
                 "the drifted RA to reach the monitor")
            self.assertAlmostEqual(app.travel.status()["position_deg"], before, delta=0.05)

    def test_fallback_to_the_time_estimate_without_time_lst(self):
        fake, server = self.make(time_lst=None)
        with server:
            app = server.app
            support.wait_until(lambda: app.indi.mount_view()["reachable"], timeout=5.0,
                               what="the fake mount")
            status = app.travel.reset()
            self.assertEqual(status["basis"], "time")
            self.assertIsNone(app.state.get(adp_app.TRAVEL_STATE_KEY)["ha_at_reset"])
            fake.set_lst(12.0)                        # the driver now publishes it...
            fake.set_ra(fake.ra_h() - 0.5)            # ...and the mount moves
            status = app.travel.status()
            self.assertEqual(status["basis"], "time")  # still the clock: no HA at the reset
            self.assertEqual(status["position_deg"], 0.0)

    def test_no_ha_at_reset_keeps_the_time_basis(self):
        fake, server = self.make(time_lst=None)
        with server:
            app = server.app
            support.wait_until(lambda: app.indi.mount_view()["reachable"], timeout=5.0,
                               what="the fake mount")
            app.travel.reset()
            self.assertEqual(app.travel.status()["basis"], "time")


if __name__ == "__main__":
    unittest.main()
