"""Clock sync, preflight jobs and the shutdown paths (all through fake dragon-* commands)."""
from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path

from tests.pi import support
from tests.pi.fakes import fake_tools


class AppToolTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        fake_tools.install(self.tmp / "bin")
        self._env = {}
        for name, value in (("ADP_BOOT_ID", support.TEST_BOOT_ID),
                            ("ADP_FIELD_STATE", str(self.tmp / "field"))):
            self._env[name] = os.environ.get(name)
            os.environ[name] = value
        self.server = support.Server(self.tmp, sudo_prefix=())

    def tearDown(self):
        self.server.app.close()
        for name, value in self._env.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        self._tmp.cleanup()

    def set_mode(self, name: str, mode: str) -> None:
        (self.tmp / "bin" / name).write_text(mode, encoding="utf-8")

    def wait_result(self, job, timeout: float = 5.0):
        support.wait_for_job(self.server.app, job.id, timeout=timeout)
        support.wait_until(lambda: job.result is not None, timeout=timeout, what="job result")
        return job

    # ---- clock
    def test_clock_status_before_and_after_the_marker(self):
        with self.server:
            self.assertFalse(self.server.app.clock_ok())
            self.assertIn("time sync", self.server.app.clock_status()["detail"])
            support.clock_marker(self.tmp / "field", boot_id="another-boot")
            self.server.app.refresh_clock(force=True)
            self.assertFalse(self.server.app.clock_ok())
            support.clock_marker(self.tmp / "field")
            self.server.app.refresh_clock(force=True)
            self.assertTrue(self.server.app.clock_ok())
            status, body = self.server.get_json("/api/status")
            self.assertTrue(body["clock"]["ok"])
            self.assertIn("manual sync at", body["clock"]["detail"])
            # The app stamps alert times and the strip clock in the Pi's own zone.
            self.assertEqual(body["clock"]["tz"]["offset_s"], time.localtime().tm_gmtoff)
            self.assertTrue(body["at"].endswith("Z"))
            self.assertGreaterEqual(body["mono_s"], 0.0)

    def test_post_clock_runs_settime_and_opens_the_gate(self):
        with self.server:
            self.assertFalse(self.server.app.clock_ok())
            target_ms = int(time.time() * 1000)
            status, body = self.server.post_json("/api/clock", {"epoch_ms": target_ms})
            self.assertEqual(status, 200)
            self.assertEqual(set(body), {"before", "after", "offset_s"})
            self.assertTrue(body["before"].endswith("Z"))
            self.assertTrue(body["after"].endswith("Z"))
            self.assertLess(abs(body["offset_s"]), 2.0)
            self.assertTrue(self.server.app.clock_ok())
            marker = (self.tmp / "field" / "timesync").read_text(encoding="utf-8")
            self.assertIn(f"boot_id={support.TEST_BOOT_ID}", marker)
            fields = dict(line.split("=", 1) for line in marker.splitlines() if "=" in line)
            self.assertLessEqual(int(fields["epoch"]), int(time.time()))

    def test_post_clock_usage_error_is_422(self):
        self.set_mode("settime_mode", "refuse")
        with self.server:
            status, body = self.server.post_json("/api/clock", {"epoch_ms": int(time.time() * 1000)})
            self.assertEqual(status, 422)
            self.assertEqual(body["error"]["code"], "clock_set_failed")
            self.assertEqual(body["error"]["exit_code"], 2)
            self.assertEqual(body["error"]["message"], "error: refusing to set the clock")

    def test_post_clock_requires_epoch_ms(self):
        with self.server:
            status, body = self.server.post_json("/api/clock", {})
            self.assertEqual(status, 400)
            self.assertEqual(body["error"]["code"], "bad_request")

    # ---- preflight
    def test_preflight_job_and_last_result(self):
        with self.server:
            status, body = self.server.post_json("/api/preflight")
            self.assertEqual(status, 202)
            job = self.wait_result(self.server.app.jobs.get(body["job_id"]))
            self.assertEqual(job.state, "failed")           # exit 1 per section 5.2
            self.assertEqual(job.exit_code, 1)
            self.assertEqual(len(job.result["checks"]), 2)
            self.assertEqual(job.result["checks"][0]["status"], "FAIL")
            status, last = self.server.get_json("/api/preflight/last")
            self.assertEqual(status, 200)
            self.assertEqual(last["checks"], job.result["checks"])
            self.assertEqual(last["job_id"], job.id)
            self.assertEqual(last["boot_id"], support.TEST_BOOT_ID)
            self.assertIs(last["stale"], False)

    def test_preflight_last_is_stale_after_a_reboot(self):
        with self.server:
            status, body = self.server.post_json("/api/preflight")
            self.assertEqual(status, 202)
            self.wait_result(self.server.app.jobs.get(body["job_id"]))
            self.server.app.config.boot_id = "another-boot"
            status, last = self.server.get_json("/api/preflight/last")
            self.assertEqual(status, 200)
            self.assertEqual(last["boot_id"], support.TEST_BOOT_ID)   # the stored result's boot
            self.assertIs(last["stale"], True)

    def test_preflight_last_without_a_boot_id_is_stale(self):
        # A record saved before boot ids existed (no boot_id key) must not read as fresh.
        with self.server:
            self.server.app.state.set("preflight_last",
                                      {"checks": [{"name": "clock", "status": "PASS"}],
                                       "exit_code": 0, "at": "2026-11-10T20:00:00Z", "job_id": "old"})
            status, last = self.server.get_json("/api/preflight/last")
            self.assertEqual(status, 200)
            self.assertIs(last["stale"], True)
            self.assertIsNone(last["boot_id"])
            self.assertEqual(last["checks"], [{"name": "clock", "status": "PASS"}])

    def test_preflight_last_when_none(self):
        with self.server:
            status, last = self.server.get_json("/api/preflight/last")
            self.assertEqual(status, 200)
            self.assertEqual(last, {"checks": [], "exit_code": None, "at": None,
                                    "boot_id": None, "stale": False, "fresh": False,
                                    "age_s": None})

    # ---- shutdown
    def test_shutdown_check_lists_holders(self):
        with self.server:
            status, body = self.server.get_json("/api/shutdown/check")
            self.assertEqual(status, 200)
            self.assertTrue(body["ssd_mounted"])
            self.assertEqual(body["holders"], [{"pid": 4242, "comm": "konsole"}])
            self.assertEqual(body["exit_code"], 2)

    def test_shutdown_confirmed_but_refused_by_the_tool(self):
        self.set_mode("shutdown_mode", "refuse")
        with self.server:
            status, body = self.server.post_json("/api/shutdown", {"confirm": True})
            self.assertEqual(status, 202)
            job = self.wait_result(self.server.app.jobs.get(body["job_id"]))
            self.assertEqual(job.state, "refused")
            self.assertEqual(job.exit_code, 2)
            self.assertEqual(job.result["holders"], [{"pid": 4242, "comm": "konsole"}])

    def test_shutdown_unmount_failure_is_a_failure(self):
        self.set_mode("shutdown_mode", "unmount")
        with self.server:
            status, body = self.server.post_json("/api/shutdown", {"confirm": True})
            job = self.wait_result(self.server.app.jobs.get(body["job_id"]))
            self.assertEqual(job.state, "failed")
            self.assertEqual(job.exit_code, 3)
            self.assertIn("not powering off", job.result["error"])

    def test_shutdown_ok(self):
        self.set_mode("shutdown_mode", "ok")
        with self.server:
            status, body = self.server.post_json("/api/shutdown", {"confirm": True})
            job = self.wait_result(self.server.app.jobs.get(body["job_id"]))
            self.assertEqual(job.state, "succeeded")
            self.assertTrue(job.result["powering_off"])

    def test_shutdown_refused_by_a_busy_check(self):
        self.server.app.busy_check(lambda: "an Ekos sequence is running")
        with self.server:
            status, body = self.server.post_json("/api/shutdown", {"confirm": True})
            self.assertEqual(status, 409)
            self.assertIn("an Ekos sequence is running", body["error"]["message"])

    def test_shutdown_needs_confirm(self):
        with self.server:
            status, body = self.server.post_json("/api/shutdown", {})
            self.assertEqual(status, 400)
            self.assertEqual(body["error"]["code"], "confirm_required")

    def test_shutdown_refused_while_a_job_runs(self):
        with self.server:
            job = self.server.app.jobs.start("capture", ["/bin/sleep", "30"])
            support.wait_until(lambda: job.state == "running", what="job running")
            status, body = self.server.post_json("/api/shutdown", {"confirm": True})
            self.assertEqual(status, 409)
            self.assertEqual(body["error"]["code"], "busy")
            self.assertIn(job.id, body["error"]["detail"]["jobs"])


if __name__ == "__main__":
    unittest.main()


class ShutdownBodyTests(unittest.TestCase):
    """The app returns the section 5.10 shape from T3's JSON keys (mounted/command/poweroff)."""

    def test_t3_shape_is_normalised(self):
        body = support.adp_app.shutdown_body(
            {"mount": "/Volumes/DragonSSD", "mounted": True, "fstype": "exfat",
             "holders": [{"pid": 7, "command": "konsole"}], "poweroff": False, "exit_code": 2}, 2)
        self.assertIs(body["ssd_mounted"], True)
        self.assertEqual(body["holders"], [{"pid": 7, "comm": "konsole"}])
        self.assertIs(body["poweroff"], False)
        self.assertEqual(body["exit_code"], 2)

    def test_text_only_failure_keeps_the_message(self):
        body = support.adp_app.shutdown_body(None, 2, "close these apps first")
        self.assertEqual(body["holders"], [])
        self.assertIsNone(body["ssd_mounted"])
        self.assertEqual(body["error"], "close these apps first")
