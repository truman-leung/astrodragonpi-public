"""Status shape, static files, SSE replay/keepalive, alerts and the error envelope."""
from __future__ import annotations

import http.client
import json
import tempfile
import unittest
from pathlib import Path

from tests.pi import support
from tests.pi.fakes import fake_tools


class HttpTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        fake_tools.install(self.tmp / "bin")
        support.clock_marker(self.tmp / "field")
        static = self.tmp / "static"
        static.mkdir(parents=True, exist_ok=True)
        (static / "index.html").write_text("<!doctype html><title>ADP</title>", encoding="utf-8")
        (static / "app.js").write_text("console.log('adp');", encoding="utf-8")
        (static / "manifest.webmanifest").write_text("{}", encoding="utf-8")
        self.server = support.Server(self.tmp)

    def tearDown(self):
        self.server.app.close()
        self._tmp.cleanup()

    def test_status_shape(self):
        with self.server:
            status, body, _, headers = self.server.request("GET", "/api/status")
            self.assertEqual(status, 200)
            self.assertEqual(set(body), {"clock", "cpu", "storage", "usb", "travel", "mount", "ekos",
                                         "phd2", "jobs", "locks", "alerts_unread", "at", "mono_s",
                                         "night"})
            self.assertIsInstance(body["clock"]["ok"], bool)
            self.assertIn("detail", body["clock"])
            self.assertIn("temp_c", body["cpu"])
            self.assertIn("throttled_hex", body["cpu"])
            self.assertIsInstance(body["cpu"]["flags"], list)
            self.assertEqual(set(body["storage"]),
                             {"root", "free_gb", "buffer_files", "buffer_hours", "stale", "age_s"})
            self.assertIs(body["storage"]["stale"], False)
            # the test sysfs path does not exist: USB state unknown, never "dead"
            self.assertEqual(body["usb"], {"devices": None, "root_hubs": None, "dead": False,
                                           "since": None, "detail": None})
            self.assertIs(body["travel"]["estimate"], True)
            self.assertEqual(set(body["travel"]),
                             {"reset_at", "elapsed_min", "left_min", "position_deg", "estimate",
                              "basis", "lst_source", "reason", "prompt", "auto_stopped_at",
                              "auto_stopped"})
            self.assertIsNone(body["travel"]["prompt"])
            self.assertIsNone(body["travel"]["auto_stopped_at"])
            self.assertEqual(body["travel"]["auto_stopped"], [])
            self.assertIsNone(body["travel"]["left_min"])        # never reset: unknown, with a reason
            self.assertTrue(body["travel"]["reason"])
            self.assertEqual(set(body["mount"]),
                             {"reachable", "ra_h", "dec_deg", "tracking", "motion", "detail",
                              "error", "position"})
            self.assertFalse(body["mount"]["reachable"])
            self.assertIsNone(body["mount"]["error"])
            self.assertEqual(body["mount"]["detail"], "INDI is not running: tap Start Ekos")
            self.assertEqual(set(body["mount"]["position"]), {"synced", "synced_at", "reason"})
            self.assertIs(body["mount"]["position"]["synced"], False)
            self.assertIn("not synced", body["mount"]["position"]["reason"])
            self.assertEqual(set(body["night"]),
                             {"clock", "preflight", "ekos", "site", "focus", "alignment", "travel",
                              "position", "guiding", "ready"})
            for step in ("clock", "preflight", "ekos", "site", "focus", "alignment", "travel",
                         "position", "guiding"):
                self.assertEqual(set(body["night"][step]), {"state", "detail", "at"})
            self.assertEqual(body["night"]["ready"], {"state": "todo",
                                                      "missing": ["preflight", "ekos", "focus",
                                                                  "alignment", "travel",
                                                                  "position"]})
            self.assertIsNone(body["ekos"])
            self.assertIsNone(body["phd2"])
            self.assertEqual(body["locks"], {"camera": None, "motion": None, "solver": None})
            self.assertIsInstance(body["jobs"], list)
            self.assertIsInstance(body["alerts_unread"], int)
            self.assertNotIn("Access-Control-Allow-Origin", headers)
            self.assertIn("mono_s", body)
            self.assertIn("at", body)

    def test_status_provider_merge_and_failure_isolation(self):
        self.server.app.status_provider("ekos", lambda: {"running": True, "connected": False})

        def broken():
            raise RuntimeError("provider boom")

        self.server.app.status_provider("phd2", broken)
        with self.server:
            status, body = self.server.get_json("/api/status")
            self.assertEqual(status, 200)
            self.assertEqual(body["ekos"], {"running": True, "connected": False})
            self.assertIsNone(body["phd2"])

    def test_status_value_accessor(self):
        app = self.server.app
        self.assertIsNone(app.status_value("phd2"))          # not registered
        app.status_provider("phd2", lambda: {"state": "Guiding"})
        self.assertEqual(app.status_value("phd2"), {"state": "Guiding"})
        app.status_provider("broken", lambda: 1 / 0)
        self.assertIsNone(app.status_value("broken"))        # never raises into the caller

    def test_static_files(self):
        with self.server:
            status, _, raw, headers = self.server.request("GET", "/")
            self.assertEqual(status, 200)
            self.assertEqual(raw, b"<!doctype html><title>ADP</title>")
            self.assertTrue(headers["Content-Type"].startswith("text/html"))
            status, _, raw, headers = self.server.request("GET", "/app.js")
            self.assertEqual(status, 200)
            self.assertIn("javascript", headers["Content-Type"])
            status, _, _, headers = self.server.request("GET", "/manifest.webmanifest")
            self.assertEqual(status, 200)
            self.assertEqual(headers["Content-Type"], "application/manifest+json")
            status, body, _, _ = self.server.request("GET", "/missing.png")
            self.assertEqual(status, 404)
            self.assertEqual(body["error"]["code"], "not_found")
            status, _, raw, _ = self.server.request("GET", "/deep/link")
            self.assertEqual(status, 200)                      # single-page app fallback
            self.assertIn(b"ADP", raw)
            status, _, _, _ = self.server.request("GET", "/%2e%2e/%2e%2e/etc/passwd")
            self.assertEqual(status, 404)
            status, _, raw, headers = self.server.request("HEAD", "/")
            self.assertEqual(status, 200)
            self.assertEqual(raw, b"")
            self.assertEqual(int(headers["Content-Length"]),
                             len("<!doctype html><title>ADP</title>"))

    def test_static_response_has_one_cache_control_header(self):
        # F13: static files carried both "no-store" (the JSON default) and "no-cache"; the browser
        # could then not cache the shell at all.
        with self.server:
            host, port = self.server.app.addresses()[0]
            conn = http.client.HTTPConnection(host, port, timeout=5.0)
            try:
                conn.request("GET", "/app.js")
                response = conn.getresponse()
                values = [value for name, value in response.getheaders()
                          if name.lower() == "cache-control"]
                response.read()
            finally:
                conn.close()
            self.assertEqual(values, ["no-cache"])

    def test_sse_replay_with_last_event_id(self):
        with self.server:
            app = self.server.app
            first = app.publish("test", {"n": 0})
            second = app.publish("test", {"n": 1})
            third = app.publish("test", {"n": 2})
            conn, response = self.server.open_sse(last_event_id=first, timeout=5.0)
            try:
                events = support.read_sse_events(response, count=2, event_name="test")
            finally:
                response.close()
                conn.close()
            self.assertEqual([event["id"] for event in events], [str(second), str(third)])
            self.assertEqual(json.loads(events[0]["data"]), {"n": 1})

    def test_sse_fresh_client_gets_no_history(self):
        with self.server:
            self.server.app.publish("test", {"old": True})
            conn, response = self.server.open_sse(timeout=5.0)
            try:
                fresh = self.server.app.publish("test", {"new": True})
                events = support.read_sse_events(response, count=1, event_name="test")
            finally:
                response.close()
                conn.close()
            self.assertEqual([event["id"] for event in events], [str(fresh)])
            self.assertEqual(json.loads(events[0]["data"]), {"new": True})

    def test_sse_client_count(self):
        self.server.config.sse_keepalive_s = 0.2
        with self.server:
            self.assertEqual(self.server.app.events.client_count(), 0)
            conn, response = self.server.open_sse(timeout=5.0)
            try:
                support.wait_until(lambda: self.server.app.events.client_count() == 1,
                                   what="an SSE subscriber")
            finally:
                response.close()
                conn.close()
            support.wait_until(lambda: self.server.app.events.client_count() == 0,
                               timeout=3.0, what="the subscriber to go away")

    def test_sse_keepalive(self):
        self.server.config.sse_keepalive_s = 0.15
        with self.server:
            conn, response = self.server.open_sse(last_event_id=10 ** 9, timeout=5.0)
            try:
                lines = []
                for _ in range(4):
                    lines.append(response.readline().decode("utf-8").strip())
            finally:
                response.close()
                conn.close()
            self.assertIn("retry: 3000", lines)
            self.assertTrue(any(line.startswith(":") for line in lines), lines)

    def test_alerts_record_and_read(self):
        with self.server:
            app = self.server.app
            record = app.alert("heat", "CPU 80 C", "warn")
            self.assertEqual(record["kind"], "heat")
            self.assertEqual(app.alerts.unread(), 1)
            status, body = self.server.get_json("/api/status")
            self.assertEqual(body["alerts_unread"], 1)
            status, body = self.server.get_json("/api/alerts?limit=10")
            self.assertEqual(status, 200)
            self.assertEqual(body["unread"], 0)
            self.assertEqual(body["alerts"][-1]["message"], "CPU 80 C")
            self.assertEqual(app.alerts.unread(), 0)
            lines = self.server.app.paths.alerts_file.read_text(encoding="utf-8").splitlines()
            self.assertEqual(json.loads(lines[-1])["message"], "CPU 80 C")


if __name__ == "__main__":
    unittest.main()
