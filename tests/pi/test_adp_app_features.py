"""Feature-module loading and the exact plugin API surface the wave-2 modules rely on."""
from __future__ import annotations

import importlib
import sys
import tempfile
import unittest
from pathlib import Path

from tests.pi import support

DEMO_FEATURE = """
import sys


def register(app):
    app.route("GET", "/api/demo", lambda req: {"hello": "demo"}, gate=False)

    def starter(params):
        return app.jobs.start("demo", [sys.executable, "-c", "print('demo job')"], params)

    app.job_kind("demo", starter)
    app.status_provider("ekos", lambda: {"running": True, "connected": False})
"""

BAD_FEATURE = """
def register(app):
    raise RuntimeError("feature boom")
"""


class FeatureTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.modules_dir = self.tmp / "modules"
        self.modules_dir.mkdir()
        (self.modules_dir / "demo_feature.py").write_text(DEMO_FEATURE, encoding="utf-8")
        (self.modules_dir / "bad_feature.py").write_text(BAD_FEATURE, encoding="utf-8")
        sys.path.insert(0, str(self.modules_dir))
        importlib.invalidate_caches()
        support.clock_marker(self.tmp / "field")

    def tearDown(self):
        sys.path.remove(str(self.modules_dir))
        for name in ("demo_feature", "bad_feature"):
            sys.modules.pop(name, None)
        self._tmp.cleanup()

    def test_feature_route_job_kind_and_status_provider(self):
        server = support.Server(self.tmp, feature_modules=("demo_feature",))
        try:
            with server:
                status, body = server.get_json("/api/demo")
                self.assertEqual(status, 200)
                self.assertEqual(body, {"hello": "demo"})
                status, body = server.post_json("/api/jobs", {"kind": "demo", "params": {"x": 1}})
                self.assertEqual(status, 202)
                job = support.wait_for_job(server.app, body["job_id"])
                self.assertEqual(job.state, "succeeded")
                self.assertEqual(job.params, {"x": 1})
                status, status_body = server.get_json("/api/status")
                self.assertEqual(status_body["ekos"], {"running": True, "connected": False})
        finally:
            server.app.close()

    def test_missing_feature_module_is_skipped(self):
        server = support.Server(self.tmp, feature_modules=("adp_missing_demo",))
        try:
            with server:
                status, body = server.get_json("/api/status")
                self.assertEqual(status, 200)
                self.assertIsNone(body["ekos"])
        finally:
            server.app.close()

    def test_broken_feature_module_is_skipped(self):
        server = support.Server(self.tmp, feature_modules=("bad_feature",))
        try:
            with server:
                status, body = server.get_json("/api/status")
                self.assertEqual(status, 200)
                status, body = server.get_json("/api/demo")
                self.assertEqual(status, 404)
        finally:
            server.app.close()

    def test_stop_hook_runs_on_stop_and_close(self):
        calls = []
        server = support.Server(self.tmp)
        server.app.stop_hook(lambda: calls.append("stop"))
        try:
            with server:
                status, _ = server.post_json("/api/stop")      # no INDI: 503, hooks still run
                self.assertEqual(status, 503)
                self.assertEqual(calls, ["stop"])
        finally:
            server.app.close()
        self.assertEqual(calls, ["stop", "stop"])

    def test_plugin_api_surface(self):
        import adp_app
        server = support.Server(self.tmp)
        app = server.app
        for name in ("route", "publish", "alert", "status_provider", "job_kind", "motion_stop",
                     "notify_status", "static_root", "addresses", "start", "close"):
            self.assertTrue(callable(getattr(app, name, None)), name)
        for name in ("locks", "jobs", "state", "paths", "travel", "indi", "alerts", "config",
                     "events", "clock", "cpu", "storage"):
            self.assertIsNotNone(getattr(app, name, None), name)
        self.assertEqual(set(app.locks.snapshot()), {"camera", "motion", "solver"})
        for name in ("acquire", "release", "holder", "hold"):
            self.assertTrue(callable(getattr(app.locks, name)))
        for name in ("start", "get", "list", "active", "summary", "prune"):
            self.assertTrue(callable(getattr(app.jobs, name)))
        for name in ("get", "set", "update", "delete", "read"):
            self.assertTrue(callable(getattr(app.state, name)))
        for name in ("reset", "add_move", "status"):
            self.assertTrue(callable(getattr(app.travel, name)))
        for name in ("mount_view", "prop", "slew_rate_element", "pulse_ready", "mount_present",
                     "hung"):
            self.assertTrue(callable(getattr(app.indi, name)))
        self.assertTrue(hasattr(app.paths, "jobs"))
        self.assertTrue(hasattr(app.paths, "state_file"))
        self.assertTrue(hasattr(app.paths, "alerts_file"))
        self.assertTrue(hasattr(app.config, "indi_host"))
        self.assertTrue(hasattr(app.config, "mount_device"))
        self.assertEqual(app.config.mount_device, "LX200 OnStep")
        self.assertEqual(app.config.camera_device, "SVBONY CCD SV705C")
        self.assertTrue(hasattr(adp_app, "ApiError"))
        self.assertTrue(hasattr(adp_app, "Response"))
        self.assertTrue(hasattr(adp_app, "SseStream"))
        self.assertEqual(adp_app.FEATURE_MODULES,
                         ("adp_mount", "adp_liveview_api", "adp_ekos", "adp_whereami", "adp_align",
                          "adp_preview", "adp_gps"))


if __name__ == "__main__":
    unittest.main()
