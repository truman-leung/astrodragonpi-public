"""The SSE and status shapes the web UI's mock server sends are the real server's (stdlib only).

The UI suite (tests/webapp_ui) only proves something when its mock speaks the real protocol: until
2026-12 the mock sent ``{"job": {...}}`` while adp_app sent flat job events, so the suite passed and
the phone dropped every one. This runs the real App and the mock side by side and compares shapes.
"""
from __future__ import annotations

import http.client
import json
import subprocess
import sys
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from tests.pi import support
from tests.pi.test_adp_ekos import EkosTestBase
from tests.webapp_ui import mock_server

ROOT = Path(__file__).resolve().parents[2]
FAKE_WORKER = Path(__file__).resolve().parent / "fakes" / "liveview_fake_worker.py"
TERMINAL = support.adp_app.TERMINAL_STATES


def shapes(events: list[dict], by: str | None = None) -> dict:
    """{value of ``by``: every key set seen}, or {None: ...} when all events are one kind."""
    out: dict = {}
    for event in events:
        out.setdefault(event.get(by) if by else None, set()).add(frozenset(event))
    return out


class MockRun:
    """The mock's own HTTP handler on an ephemeral port, recording everything it publishes."""

    def __init__(self, case: unittest.TestCase):
        self.events: list[tuple[str, dict]] = []
        rig = mock_server.RIG
        publish = type(rig)._publish

        def record(this, event, data):
            self.events.append((event, json.loads(json.dumps(data))))
            publish(this, event, data)

        for patch in (mock.patch.object(type(rig), "_publish", record),
                      mock.patch.object(mock_server.Handler, "log_message", lambda *args: None)):
            patch.start()
            case.addCleanup(patch.stop)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), mock_server.Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        case.addCleanup(self.server.server_close)
        case.addCleanup(self.server.shutdown)
        self.host = "127.0.0.1:%d" % self.server.server_address[1]
        case.addCleanup(rig.configure, "default")

    def post(self, path: str, body: dict | None = None) -> dict:
        conn = http.client.HTTPConnection(self.host, timeout=10)
        try:
            conn.request("POST", path, json.dumps(body or {}),
                         {"Content-Type": "application/json", "Origin": f"http://{self.host}"})
            return json.loads(conn.getresponse().read())
        finally:
            conn.close()

    def named(self, name: str) -> list[dict]:
        return [data for event, data in list(self.events) if event == name]


class SseContractTests(EkosTestBase):
    """Uses the Ekos test fakes so the whole real status can be built without touching the host."""

    def real(self, features=(), **env):
        # nothing listens on port 1: never talk to a PHD2 or gpsd that runs on the test machine
        return self.make_server(features=features, ADP_PHD2_PORT="1", ADP_GPSD_PORT="1", **env)

    def real_events(self, name: str, until, timeout: float = 10.0) -> list[dict]:
        """The real server's events of one name, replayed from the start, until ``until(events)``."""
        conn, response = self.server.open_sse(last_event_id=0)
        events: list[dict] = []
        deadline = time.monotonic() + timeout
        try:
            while not until(events):
                entry = support.read_sse_events(response, 1, event_name=name,
                                                timeout=max(0.2, deadline - time.monotonic()))
                events.append(json.loads(entry[0]["data"]))
        finally:
            conn.close()
        return events

    def assert_mock_keys_are_real(self, fake: dict, real: dict, where: str):
        self.assertEqual(set(fake) - set(real), set(), f"{where}: the mock invents keys")

    def test_the_mock_is_stdlib_only(self):
        """CI and this module import it without playwright (``-I -S``: no site-packages at all)."""
        script = ROOT / "tests" / "webapp_ui" / "mock_server.py"
        done = subprocess.run([sys.executable, "-B", "-I", "-S", str(script), "--help"],
                              capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_job_events_are_flat_and_the_same(self):
        self.real()
        script = support.write_script(self.tmp / "bin", "talker", """
            print("one line", flush=True)
        """)
        job = self.server.start_job("demo", [script])
        support.wait_for_job(self.server.app, job.id)
        real = self.real_events("job", lambda seen: any(e["state"] in TERMINAL for e in seen))
        plain = {frozenset(e) for e in real if "line" not in e}
        lines = {frozenset(e) for e in real if "line" in e}
        self.assertEqual(plain, {frozenset({"id", "kind", "state", "exit_code", "waiting_for"})})

        self.assertEqual({frozenset(mock_server.job_event(mock_server.make_job("slew", {})))}, plain)
        self.assertEqual({frozenset(mock_server.job_event(mock_server.make_job("slew", {}), "x"))}, lines)

        # and every place the mock publishes a job goes through that shape
        fake = MockRun(self)
        mock_server.RIG.configure("default")
        fake.post("/api/preflight")
        fake.post("/api/jobs", {"kind": "capture", "params": {"object": "bad/name"}})
        slew = fake.post("/api/jobs", {"kind": "slew", "params": {"label": "n"}})["job_id"]
        fake.post(f"/api/jobs/{slew}/cancel")
        watch = fake.post("/api/jobs", {"kind": "watch", "params": {"label": "n"}})["job_id"]
        fake.post(f"/api/jobs/{watch}/input", {"action": "mark_slew", "mark_id": "m1"})
        fake.post(f"/api/jobs/{watch}/input", {"action": "quit"})
        fake.post("/api/whereami", {"hint": "auto"})
        support.wait_until(lambda: any(e["kind"] == "whereami" and e["state"] == "succeeded"
                                       for e in fake.named("job") if "kind" in e),
                           what="the mock's Where am I")
        self.assertGreaterEqual(len(fake.named("job")), 8)
        self.assertEqual({frozenset(e) for e in fake.named("job")}, plain)

    def test_alert_records_are_the_same(self):
        self.real()
        self.server.app.alert("phd2", "PHD2: guiding stopped")
        real = self.real_events("alert", lambda seen: any(e["kind"] == "phd2" for e in seen))
        fake = MockRun(self)
        for scenario in ("monitor", "alerts"):
            mock_server.RIG.configure(scenario)
            self.assertTrue(mock_server.RIG.alerts)
            self.assertEqual(shapes(mock_server.RIG.alerts), shapes(real), scenario)
        fake.post("/api/_test/alert", {"kind": "phd2", "message": "x"})
        self.assertTrue(fake.named("alert"))
        self.assertEqual(shapes(fake.named("alert")), shapes(real))

    def test_status_shapes_match(self):
        self.real(features=support.adp_app.FEATURE_MODULES)
        app = self.server.app
        blocks = ("ekos", "phd2", "liveview", "whereami", "gps", "site", "nudge", "night")
        support.wait_until(lambda: all(isinstance(self.server.get_json("/api/status")[1].get(name), dict)
                                       for name in blocks), timeout=10.0, what="every status block")
        script = support.write_script(self.tmp / "bin", "sleeper", "import time; time.sleep(30)")
        self.server.start_job("demo", [script])
        app.storage.sample(force=True, wait_s=5.0)
        real = self.server.get_json("/api/status")[1]

        rig = mock_server.RIG
        rig.configure("slew")
        self.addCleanup(rig.configure, "default")
        with rig.lock:
            fake = json.loads(json.dumps(rig.status()))
        self.assertEqual(set(fake), set(real))
        for name in ("clock", "cpu", "storage", "usb", "travel", "mount", "locks", "nudge", "gps", "night"):
            self.assertEqual(set(fake[name]), set(real[name]), name)
        self.assertEqual(set(fake["mount"]["position"]), set(real["mount"]["position"]))
        self.assertEqual(set(fake["jobs"][0]), set(real["jobs"][0]))
        for name in ("ekos", "phd2", "site", "whereami"):         # the real blocks carry more
            self.assert_mock_keys_are_real(fake[name], real[name], name)

    def test_liveview_events_and_status_match(self):
        spool = self.tmp / "spool"
        self.real(features=("adp_liveview_api",), ADP_LIVEVIEW_CMD=f"{sys.executable} {FAKE_WORKER}",
                  ADP_LIVEVIEW_SPOOL=str(spool), LIVEVIEW_FAKE_INTERVAL="0.1")
        manager = self.server.app.liveview
        idle = manager.status()
        self.assertEqual(self.server.post_json("/api/liveview/start", {})[0], 200)
        self.assertEqual(self.server.post_json("/api/liveview/settings", {"gain": 200})[0], 200)
        running = manager.status()
        self.assertTrue(manager.pause()["paused"])
        self.assertTrue(manager.resume()["resumed"])
        self.assertEqual(self.server.post_json("/api/liveview/stop")[0], 200)
        real = shapes(self.real_events(
            "liveview", lambda seen: bool(seen) and seen[-1]["state"] == "stopped"), "state")

        fake = MockRun(self)
        mock_server.RIG.configure("default")
        fake.post("/api/liveview/start", {})
        fake.post("/api/liveview/settings", {"gain": 200})
        with mock_server.RIG.lock:
            status = mock_server.RIG.status()["liveview"]
        fake.post("/api/whereami", {"hint": "auto"})             # pauses, then resumes
        support.wait_until(lambda: any(e["state"] == "resumed" for e in fake.named("liveview")),
                           what="the mock's resume")
        fake.post("/api/liveview/stop")
        sent = shapes(fake.named("liveview"), "state")
        self.assertEqual(set(sent), {"started", "settings", "paused", "resumed", "stopped"})
        for state, key_sets in sent.items():
            self.assertIn(state, real)
            allowed = frozenset().union(*real[state])
            for keys in key_sets:
                self.assertEqual(keys - allowed, frozenset(), f"{state}: the mock invents keys")
        self.assert_mock_keys_are_real(status, {**idle, **running}, "status.liveview")


if __name__ == "__main__":
    unittest.main()
