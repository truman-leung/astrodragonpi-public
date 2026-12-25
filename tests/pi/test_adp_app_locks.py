"""Locks, the clock gate, the Origin check and JSON-only bodies."""
from __future__ import annotations

import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from tests.pi import support
from tests.pi.fakes import fake_tools


class LockManagerTests(unittest.TestCase):
    def test_wording_and_holder(self):
        locks = support.adp_app.LockManager()
        self.assertTrue(locks.acquire("camera", "live view"))
        self.assertFalse(locks.acquire("camera", "capture job"))
        self.assertEqual(locks.holder("camera"), "live view")
        self.assertEqual(locks.snapshot(), {"camera": "live view", "motion": None, "solver": None})
        with self.assertRaises(support.adp_app.ApiError) as caught:
            with locks.hold("camera", "capture 1"):
                pass
        self.assertEqual(caught.exception.status, 409)
        self.assertEqual(caught.exception.code, "camera_busy")
        self.assertEqual(caught.exception.message, "camera busy: live view")
        locks.release("camera", "someone else")
        self.assertEqual(locks.holder("camera"), "live view")     # holder mismatch: still held
        locks.release("camera", "live view")
        self.assertIsNone(locks.holder("camera"))

    def test_motion_and_solver_wording(self):
        locks = support.adp_app.LockManager()
        for name, word, code in (("motion", "platform moving", "motion_busy"),
                                 ("solver", "a batch solve is running", "solver_busy")):
            with self.subTest(name=name):
                locks.acquire(name, "something")
                with self.assertRaises(support.adp_app.ApiError) as caught:
                    with locks.hold(name, "other"):
                        pass
                self.assertEqual(caught.exception.message, word)
                self.assertEqual(caught.exception.code, code)
                locks.release(name)

    def test_hold_releases_on_exception(self):
        locks = support.adp_app.LockManager()
        with self.assertRaises(RuntimeError):
            with locks.hold("solver", "whereami"):
                raise RuntimeError("boom")
        self.assertIsNone(locks.holder("solver"))

    def test_unknown_lock(self):
        locks = support.adp_app.LockManager()
        with self.assertRaises(ValueError):
            locks.acquire("focuser", "x")


class RouteLockTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        fake_tools.install(self.tmp / "bin")
        support.clock_marker(self.tmp / "field")
        self.server = support.Server(self.tmp)

    def tearDown(self):
        self.server.app.close()
        self._tmp.cleanup()

    def test_route_lock_refusal_and_release(self):
        self.server.app.route("POST", "/api/test/locked", lambda req: {"ok": True}, lock="camera")
        with self.server:
            self.assertTrue(self.server.app.locks.acquire("camera", "live view"))
            status, body = self.server.post_json("/api/test/locked", {})
            self.assertEqual(status, 409)
            self.assertEqual(body["error"]["message"], "camera busy: live view")
            self.server.app.locks.release("camera", "live view")
            status, body = self.server.post_json("/api/test/locked", {})
            self.assertEqual(status, 200)
            self.assertEqual(body, {"ok": True})
            self.assertIsNone(self.server.app.locks.holder("camera"))

    def test_job_lock_conflict(self):
        self.server.app.route("POST", "/api/test/locked", lambda req: {"ok": True}, lock="camera")
        with self.server:
            self.assertTrue(self.server.app.locks.acquire("camera", "live view"))
            with self.assertRaises(support.adp_app.ApiError) as caught:
                self.server.app.jobs.start("capture", ["/bin/true"], locks=("camera",))
            self.assertEqual(caught.exception.status, 409)
            self.assertEqual(caught.exception.message, "camera busy: live view")
            self.assertEqual(self.server.app.jobs.active(), [])


class GateAndOriginTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        fake_tools.install(self.tmp / "bin")
        self.server = support.Server(self.tmp)

    def tearDown(self):
        self.server.app.close()
        self._tmp.cleanup()

    def test_clock_gate_refuses_actions_with_exact_wording(self):
        with self.server:
            status, body = self.server.post_json("/api/travel/reset", {"confirm": True})
            self.assertEqual(status, 409)
            self.assertEqual(body["error"]["code"], "clock_not_set")
            self.assertEqual(body["error"]["message"], "set the Pi clock first")
            status, body = self.server.post_json("/api/jobs", {"kind": "preflight"})
            self.assertEqual(status, 409)
            self.assertEqual(body["error"]["message"], "set the Pi clock first")
            # status and preflight stay available before the clock
            status, _ = self.server.get_json("/api/status")
            self.assertEqual(status, 200)
            status, body = self.server.post_json("/api/preflight")
            self.assertEqual(status, 202)
            self.assertIn("job_id", body)
            # setting a valid marker opens the gate
            support.clock_marker(self.tmp / "field")
            self.server.app.refresh_clock(force=True)
            status, body = self.server.post_json("/api/travel/reset", {"confirm": True})
            self.assertEqual(status, 200)
            self.assertIsNotNone(body["reset_at"])

    def test_origin_check(self):
        with self.server:
            status, body = self.server.post_json("/api/preflight", origin="")
            self.assertEqual(status, 403)
            self.assertEqual(body["error"]["code"], "forbidden_origin")
            status, body = self.server.post_json("/api/preflight", origin="http://evil.example")
            self.assertEqual(status, 403)
            status, body = self.server.post_json("/api/preflight",
                                                 origin=f"http://{self.server.host}")
            self.assertEqual(status, 202)
            status, body = self.server.get_json("/api/status")     # GET needs no Origin
            self.assertEqual(status, 200)

    def test_json_only_bodies(self):
        with self.server:
            status, body = self.server.request("POST", "/api/travel/reset", b'{"confirm":true}',
                                               content_type="text/plain")[0:2]
            self.assertEqual(status, 400)
            self.assertEqual(body["error"]["code"], "bad_request")
            status, body = self.server.request("POST", "/api/travel/reset", b"{not json")[0:2]
            self.assertEqual(status, 400)
            status, body = self.server.request("POST", "/api/travel/reset", b"[1,2]")[0:2]
            self.assertEqual(status, 400)
            status, body = self.server.post_json("/api/shutdown", {})
            self.assertEqual(status, 400)                      # confirm required
            self.assertEqual(body["error"]["code"], "confirm_required")

    def test_json_rejects_nan_and_infinity(self):
        with self.server:
            for body in (b'{"epoch_ms": NaN}', b'{"epoch_ms": Infinity}',
                         b'{"epoch_ms": -Infinity}', b'{"epoch_ms": 1e999}'):
                with self.subTest(body=body):
                    status, parsed = self.server.request("POST", "/api/clock", body)[0:2]
                    self.assertEqual(status, 400, parsed)
                    self.assertEqual(parsed["error"]["code"], "bad_request")

    def test_route_errors(self):
        with self.server:
            status, body = self.server.get_json("/api/nope")
            self.assertEqual(status, 404)
            self.assertEqual(body["error"]["code"], "not_found")
            status, body = self.server.get_json("/api/stop")
            self.assertEqual(status, 405)
            self.assertEqual(body["error"]["code"], "method_not_allowed")

    def test_stop_available_before_clock(self):
        with self.server:
            # no INDI server in this test: STOP reports 503, never a gate 409
            status, body = self.server.post_json("/api/stop")
            self.assertEqual(status, 503)
            self.assertEqual(body["error"]["code"], "indi_unreachable")

    def test_cancel_never_gated(self):
        with self.server:
            job = self.server.app.jobs.start("capture", ["/bin/sleep", "30"])
            status, body = self.server.post_json(f"/api/jobs/{job.id}/cancel")
            self.assertEqual(status, 202)


class ClockMarkerTests(unittest.TestCase):
    """The gate follows the same sources as dragon-preflight's check_clock."""

    def test_clock_sources(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            config = support.base_config(tmp)
            checker = support.adp_app.ClockChecker(config)
            self.assertFalse(checker.sample()["ok"])
            support.clock_marker(tmp / "field", boot_id="another-boot")
            self.assertFalse(checker.sample()["ok"])
            # a marker in the future means the clock was set back after the sync
            support.clock_marker(tmp / "field", epoch=int(time.time()) + 3600)
            stale = checker.sample()
            self.assertFalse(stale["ok"])
            self.assertIn("behind the manual sync", stale["detail"])
            support.clock_marker(tmp / "field")
            good = checker.sample()
            self.assertTrue(good["ok"])
            self.assertIn("manual sync at", good["detail"])

    def test_ds3231_clock_says_when_chrony_is_off(self):
        """Mirror of dragon-preflight: a correct RTC clock must mention a stopped chronyd.

        The INDI GPSD driver disables NTP on every connect (measured 2026-11-17), which leaves a
        correct-but-undisciplined clock; the detail must not read as a quiet "GPS/NTP not
        synchronized yet".
        """
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "field").mkdir()
            (tmp / "field" / "rtc_written").touch()
            rtc_dev = tmp / "rtc0"
            rtc_dev.write_text("x", encoding="ascii")
            rtc_since = tmp / "rtc-since"
            rtc_since.write_text(str(int(time.time())), encoding="ascii")
            config = support.base_config(tmp, rtc_dev=rtc_dev, rtc_since=rtc_since)
            checker = support.adp_app.ClockChecker(config)
            chronyd = {"off": True}

            def fake_run(argv, **_kwargs):
                if argv[0] == "chronyc":
                    return subprocess.CompletedProcess(argv, 0, "", "")   # not synchronized
                self.assertEqual(argv[:3], ["systemctl", "is-active", "--quiet"])
                if chronyd["off"]:
                    return subprocess.CompletedProcess(argv, 3, "inactive", "")
                return subprocess.CompletedProcess(argv, 0, "active", "")

            with mock.patch.object(support.adp_app.subprocess, "run", side_effect=fake_run):
                off = checker.sample()
                self.assertTrue(off["ok"])
                self.assertIn("chrony is off", off["detail"])
                self.assertIn("timedatectl set-ntp true", off["detail"])
                chronyd["off"] = False
                on = checker.sample()
                self.assertTrue(on["ok"])
                self.assertEqual(on["detail"], "from DS3231; GPS/NTP not synchronized yet")


if __name__ == "__main__":
    unittest.main()
