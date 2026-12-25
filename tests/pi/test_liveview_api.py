"""adp_liveview_api: endpoints, worker lifecycle, pause/resume and auto-stop (fake worker, stdlib)."""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import time
import unittest
from pathlib import Path

from tests.pi import support
from tests.pi.fakes.fake_indi import FakeIndiServer

PI_DIR = support.PI_DIR
if str(PI_DIR) not in sys.path:
    sys.path.insert(0, str(PI_DIR))

import adp_liveview_api  # noqa: E402  (the module under test; use self.api, see setUp)

FAKE_WORKER = Path(__file__).resolve().parent / "fakes" / "liveview_fake_worker.py"


class LiveViewApiTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        support.clock_marker(self.tmp / "field")
        self.spool = self.tmp / "spool"
        self._env = {}
        self.set_env("ADP_LIVEVIEW_CMD", f"{sys.executable} {FAKE_WORKER}")
        self.set_env("ADP_LIVEVIEW_SPOOL", str(self.spool))
        self.set_env("LIVEVIEW_FAKE_INTERVAL", "0.1")
        self.server = support.Server(self.tmp, feature_modules=("adp_liveview_api",))
        self.server.__enter__()
        # Resolve the module object the manager actually came from: another test module may have
        # stubbed adp_liveview_api out of sys.modules, so the app could have imported a second
        # copy whose globals are the ones the manager's methods read.
        self.api = sys.modules.get("adp_liveview_api")
        if self.api is None or not hasattr(self.api, "active"):
            raise AssertionError("adp_liveview_api was not importable for this app")
        self.addCleanup(self._cleanup)

    def set_env(self, key, value):
        """Set an env var for this test; addCleanup restores the previous value."""
        if key not in self._env:
            self._env[key] = os.environ.get(key)
        os.environ[key] = value

    def unset_env(self, key):
        if key not in self._env:
            self._env[key] = os.environ.get(key)
        os.environ.pop(key, None)

    def patch(self, name, value):
        old = getattr(self.api, name)
        setattr(self.api, name, value)
        self.addCleanup(lambda: setattr(self.api, name, old))

    def _cleanup(self):
        try:
            self.server.__exit__(None, None, None)
        finally:
            for key, old in self._env.items():
                if old is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = old
            self._tmp.cleanup()

    # helpers
    def start_liveview(self, body=None, expect=200):
        status, parsed = self.server.post_json("/api/liveview/start", body or {})
        self.assertEqual(status, expect, parsed)
        return parsed

    def get_frame(self, after=0, expect=200, timeout=10.0):
        status, parsed, raw, headers = self.server.request(
            "GET", f"/api/liveview/frame?after={after}", timeout=timeout)
        self.assertEqual(status, expect, raw[:200])
        return raw, headers

    def read_liveview_until(self, predicate, timeout=6.0):
        """Read liveview SSE events (with replay) until ``predicate(events)`` or timeout."""
        conn, response = self.server.open_sse(last_event_id=0)
        try:
            events = []
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                try:
                    entries = support.read_sse_events(
                        response, 1, timeout=max(0.2, deadline - time.monotonic()),
                        event_name="liveview")
                except AssertionError:
                    break
                events.append(json.loads(entries[0]["data"]))
                if predicate(events):
                    return events
            return events
        finally:
            conn.close()

    # tests
    def test_start_streams_frames_with_headers_and_lock(self):
        summary = self.start_liveview({"roi": {"cx": 200, "cy": 160, "size": 256}})
        self.assertEqual(summary["state"], "streaming")
        self.assertEqual(summary["camera"], {"width": 1280, "height": 1024, "bayer": "GRBG"})
        self.assertEqual(summary["overview"], {"bin": 8, "width": 160, "height": 128})
        self.assertEqual(summary["settings"]["roi"], {"cx": 200, "cy": 160, "size": 256})
        holder = self.server.app.locks.holder("camera")
        self.assertTrue(holder.startswith("liveview "), holder)
        job = self.server.app.jobs.list(active=True)[0]
        self.assertEqual(job.kind, "liveview")
        self.assertIn(str(self.spool), job.argv)

        body, headers = self.get_frame(0)
        self.assertTrue(body.startswith(b"FAKE-JPEG"), body[:20])
        self.assertEqual(headers["Content-Type"], "image/jpeg")
        self.assertEqual(headers["X-HFR-Px"], "3.500")
        self.assertEqual(headers["X-FWHM-Arcsec"], "3.501")
        self.assertEqual(headers["X-Peak-ADU"], "12345")
        self.assertEqual(headers["X-Saturated"], "0")
        self.assertEqual(headers["X-Exposure-S"], "0.5")
        self.assertEqual(headers["X-Interval-Ms"], "500")
        seq = int(headers["X-Seq"])
        self.assertGreaterEqual(seq, 1)
        body2, headers2 = self.get_frame(seq)
        self.assertGreater(int(headers2["X-Seq"]), seq)

    def test_sse_liveview_events(self):
        self.start_liveview()
        self.get_frame(0)
        self.server.post_json("/api/liveview/stop")
        events = self.read_liveview_until(
            lambda seen: {"started", "frame", "stopped"} <= {e.get("state") for e in seen})
        states = {event.get("state") for event in events}
        self.assertIn("started", states)
        self.assertIn("frame", states)
        self.assertIn("stopped", states)
        frames = [event for event in events if event.get("state") == "frame"]
        self.assertEqual(frames[0]["camera"]["width"], 1280)
        self.assertEqual(frames[0]["exposure_s"], 0.5)
        stopped = [event for event in events if event.get("state") == "stopped"][-1]
        self.assertEqual(stopped["reason"], "client")

    def test_settings_merge_validation_and_generation(self):
        self.start_liveview()
        status, body = self.server.post_json(
            "/api/liveview/settings",
            {"exposure_s": 1.5, "gain": 300, "fps_max": 3, "zoom": 2,
             "roi": {"cx": 101, "cy": 77, "size": 513}})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["settings"]["exposure_s"], 1.5)
        self.assertEqual(body["settings"]["gain"], 300)
        self.assertEqual(body["settings"]["fps_max"], 3.0)          # 0.2..4 allowed
        self.assertEqual(body["settings"]["roi"], {"cx": 100, "cy": 76, "size": 512})
        written = json.loads((self.spool / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(written["generation"], 2)
        self.assertEqual(written["exposure_s"], 1.5)
        self.assertEqual(written["roi"], {"cx": 100, "cy": 76, "size": 512})
        status, body = self.server.post_json("/api/liveview/settings", {"fps_max": 9})
        self.assertEqual(body["settings"]["fps_max"], 6.0)          # the stream raises the ceiling
        status, body = self.server.post_json("/api/liveview/settings", {"fps_max": 0.01})
        self.assertEqual(body["settings"]["fps_max"], 0.2)
        for bad in ({"exposure_s": 9}, {"exposure_s": 0}, {"gain": -1}, {"gain": "x"},
                    {"roi": {"cx": 0, "cy": 0, "size": 10}}, {"roi": "x"},
                    {"stretch": {"mode": "weird"}}, {"stretch": {"mode": "manual", "black": 9,
                                                                 "white": 3}}):
            status, body = self.server.post_json("/api/liveview/settings", bad)
            self.assertEqual(status, 400, (bad, body))
        status, body = self.server.post_json("/api/liveview/settings", {"roi": None})
        self.assertEqual(status, 200)
        self.assertIsNone(body["settings"]["roi"])

    def test_settings_without_a_change_do_not_bump_the_generation(self):
        """N1: the phone posts the whole settings object on every tweak; an identical body is a
        no-op (no generation, so no worker wake-up)."""
        self.start_liveview({"exposure_s": 0.4, "gain": 260})
        self.get_frame(0)
        generation = json.loads((self.spool / "settings.json").read_text(encoding="utf-8"))["generation"]
        status, body = self.server.post_json("/api/liveview/settings",
                                             {"exposure_s": 0.4, "gain": 260})
        self.assertEqual(status, 200, body)
        written = json.loads((self.spool / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(written["generation"], generation)
        status, body = self.server.post_json(
            "/api/liveview/settings", {"stretch": {"mode": "manual", "black": 100, "white": 900}})
        self.assertEqual(status, 200, body)
        written = json.loads((self.spool / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(written["generation"], generation + 1)      # a real change does bump it
        self.assertEqual(written["stretch"], {"mode": "manual", "black": 100, "white": 900})

    def test_module_stop_ends_the_session_and_is_idempotent(self):
        """N3: the module-level stop() is the path Stop Ekos uses (worker restores, lock freed)."""
        self.start_liveview()
        self.get_frame(0)
        result = self.api.stop(self.server.app, "Ekos stopped")
        self.assertTrue(result["stopped"])
        self.assertEqual(result["reason"], "Ekos stopped")
        self.assertTrue(result["camera_free"])
        self.assertTrue(result["restored"])
        self.assertIsNone(self.server.app.locks.holder("camera"))
        self.assertTrue((self.spool / "fake-restored").exists())
        self.assertFalse(self.api.active(self.server.app))
        again = self.api.stop(self.server.app, "Ekos stopped")
        self.assertFalse(again["stopped"])
        self.assertIn("no live-view session", again["reason"])

    def test_refusals(self):
        status, body = self.server.post_json("/api/liveview/settings", {})
        self.assertEqual((status, body["error"]["code"]), (409, "liveview_not_running"))
        status, _, raw, _ = self.server.request("GET", "/api/liveview/frame?after=0")
        self.assertEqual(status, 409)
        self.assertEqual(json.loads(raw)["error"]["code"], "liveview_not_running")
        status, body = self.server.post_json("/api/liveview/start", {"exposure_s": "x"})
        self.assertEqual(status, 400)

        self.server.app.locks.acquire("camera", "dragon-capture 20261108T000000-aaaa")
        try:
            status, body = self.server.post_json("/api/liveview/start", {})
            self.assertEqual(status, 409)
            self.assertEqual(body["error"]["code"], "camera_busy")
            self.assertIn("dragon-capture", body["error"]["message"])
        finally:
            self.server.app.locks.release("camera")

        self.start_liveview()
        status, body = self.server.post_json("/api/liveview/start", {})
        self.assertEqual((status, body["error"]["code"]), (409, "liveview_running"))

        (self.tmp / "field" / "timesync").unlink()
        self.server.app.refresh_clock(force=True)
        status, body = self.server.post_json("/api/liveview/settings", {"gain": 100})
        self.assertEqual((status, body["error"]["code"]), (409, "clock_not_set"))

    def test_stop_releases_camera_and_is_idempotent(self):
        self.start_liveview()
        self.get_frame(0)
        status, body = self.server.post_json("/api/liveview/stop")
        self.assertEqual(status, 200)
        self.assertTrue(body["stopped"])
        self.assertTrue(body["camera_free"])
        self.assertGreaterEqual(body["frames"], 1)
        self.assertEqual(body["best_hfr_px"], 3.5)
        self.assertIsNone(self.server.app.locks.holder("camera"))
        self.assertTrue((self.spool / "fake-restored").exists())
        self.assertEqual(self.server.app.jobs.list(active=True), [])
        status, body = self.server.post_json("/api/liveview/stop")
        self.assertEqual(status, 200)
        self.assertFalse(body["stopped"])

    def test_frames_record_tonights_best_hfr(self):
        """night.focus (3.2): the Tonight checklist's focus step, and status.liveview's mirror."""
        def live():
            _status, body = self.server.get_json("/api/status")
            return body["liveview"]

        def record():
            return self.server.app.state.get("night.focus")

        def session(hfr):
            """One whole live-view session at a fixed HFR; returns after its frame was ingested."""
            self.set_env("LIVEVIEW_FAKE_HFR", hfr)
            self.start_liveview()
            self.get_frame(0)
            support.wait_until(lambda: live().get("frames", 0) >= 1, timeout=5.0,
                               what=f"a frame at HFR {hfr}")
            status, _body = self.server.post_json("/api/liveview/stop")
            self.assertEqual(status, 200)

        session("3.5")
        support.wait_until(lambda: record() is not None, timeout=5.0,
                           what="tonight's best HFR record")
        first = record()
        self.assertEqual(first["best_hfr_px"], 3.5)
        self.assertEqual(first["boot_id"], support.TEST_BOOT_ID)
        self.assertIsInstance(first["seq"], int)
        self.assertTrue(first["at"])
        self.assertEqual(live()["best_hfr_tonight_px"], 3.5)      # mirrored while streaming
        self.assertEqual(live()["best_hfr_tonight_at"], first["at"])
        _status, body = self.server.get_json("/api/status")
        self.assertFalse(body["liveview"]["running"])
        self.assertEqual(body["liveview"]["best_hfr_tonight_px"], 3.5)
        self.assertEqual(body["liveview"]["best_hfr_tonight_at"], first["at"])
        # a later session with a worse best never overwrites tonight's record: only improvements
        session("4.25")
        self.assertEqual(record(), first)
        # a better one does replace it, and the mirror follows
        session("2.5")
        support.wait_until(lambda: (record() or {}).get("best_hfr_px") == 2.5, timeout=5.0,
                           what="the improved record")
        self.assertNotEqual(record(), first)
        self.assertIsInstance(record()["seq"], int)
        self.assertTrue(record()["at"])
        # a record from another boot is stale: neither shown nor used as tonight's best
        stale = dict(record(), boot_id="another-boot")
        self.server.app.state.set("night.focus", stale)
        self.assertIsNone(live()["best_hfr_tonight_px"])
        self.assertIsNone(live()["best_hfr_tonight_at"])
        self.assertIsNone(self.api.tonight_best_hfr(self.server.app))
        self.assertIsNone(self.api.tonight_focus(self.server.app))
        # and a record without a boot id is not tonight's either (the core's rule)
        self.server.app.state.set("night.focus",
                                  {"best_hfr_px": 1.1, "at": first["at"], "seq": 3})
        self.assertIsNone(live()["best_hfr_tonight_px"])
        self.assertTrue(self.api.record_focus(self.server.app, 2.9, 99))   # replaces the stale one
        fresh = record()
        self.assertEqual(fresh["boot_id"], support.TEST_BOOT_ID)
        self.assertEqual(fresh["best_hfr_px"], 2.9)

    def test_a_failing_focus_record_does_not_break_the_stream(self):
        # the record is a convenience for Tonight: a broken state store must not stop the frames
        def boom(*_args, **_kwargs):
            raise RuntimeError("state is broken")

        def live():
            _status, body = self.server.get_json("/api/status")
            return body["liveview"]

        self.patch("record_focus", boom)
        self.start_liveview()
        raw, headers = self.get_frame(0)
        self.assertEqual(headers.get("Content-Type"), "image/jpeg")
        self.assertTrue(raw)
        support.wait_until(lambda: live().get("frames", 0) >= 1, timeout=5.0,
                           what="a frame that failed to record")
        self.assertIsNone(self.server.app.state.get("night.focus"))
        status, body = self.server.post_json("/api/liveview/stop")
        self.assertEqual((status, body["stopped"]), (200, True))

    def test_worker_exit_mid_stream_finalizes_the_session(self):
        self.set_env("LIVEVIEW_FAKE_FRAMES", "2")
        self.set_env("LIVEVIEW_FAKE_INTERVAL", "0.05")
        self.start_liveview()
        deadline = time.monotonic() + 10
        while self.api.active(self.server.app) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertFalse(self.api.active(self.server.app))
        self.assertIsNone(self.server.app.locks.holder("camera"))
        status, body = self.server.get_json("/api/status")
        self.assertFalse(body["liveview"]["running"])
        events = self.read_liveview_until(
            lambda seen: any(e.get("state") == "stopped" for e in seen), timeout=3.0)
        stopped = [e for e in events if e.get("state") == "stopped"]
        self.assertTrue(stopped)
        self.assertIn("worker exited", stopped[-1]["reason"])

    def test_worker_error_gives_503_and_frees_the_lock(self):
        self.set_env("LIVEVIEW_FAKE_ERROR", "no INDI server at localhost:7624")
        status, body = self.server.post_json("/api/liveview/start", {})
        self.assertEqual(status, 503)
        self.assertEqual(body["error"]["code"], "liveview_failed")
        self.assertIn("no INDI server", body["error"]["message"])
        self.assertIsNone(self.server.app.locks.holder("camera"))
        self.assertFalse(self.api.active(self.server.app))
        self.assertEqual(self.server.app.jobs.list(active=True), [])

    def test_frame_long_poll_times_out_204(self):
        self.patch("FRAME_TIMEOUT_S", 0.4)
        self.set_env("LIVEVIEW_FAKE_NO_FRAMES", "1")
        self.start_liveview()
        started = time.monotonic()
        status, _, _, _ = self.server.request("GET", "/api/liveview/frame?after=0")
        self.assertEqual(status, 204)
        self.assertGreaterEqual(time.monotonic() - started, 0.35)
        status, body = self.server.get_json("/api/liveview/frame?after=x")
        self.assertEqual(status, 400)

    def test_auto_stop_after_no_client_polls(self):
        self.patch("TICK_INTERVAL_S", 0.05)
        self.patch("AUTO_STOP_S", 0.4)
        self.start_liveview()
        self.get_frame(0)
        deadline = time.monotonic() + 20
        while self.api.active(self.server.app) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertFalse(self.api.active(self.server.app))
        self.assertIsNone(self.server.app.locks.holder("camera"))
        events = self.read_liveview_until(
            lambda seen: any(e.get("state") == "stopped" for e in seen), timeout=3.0)
        stopped = [e for e in events if e.get("state") == "stopped"]
        self.assertTrue(stopped)
        self.assertEqual(stopped[-1]["reason"], "no client")

    def test_the_no_client_stop_outlasts_the_apps_hide_grace(self):
        """The app keeps live view through a short hide without polling frames (HIDE_GRACE_MS). The
        server's idle stop must not end the session inside that window, and it is what frees the
        camera when a locked phone never comes back, so it must stay short too."""
        source = (PI_DIR / "app" / "app.js").read_text(encoding="utf-8")
        grace_s = int(re.search(r"const HIDE_GRACE_MS = (\d+);", source).group(1)) / 1000.0
        self.assertGreater(self.api.AUTO_STOP_S, grace_s + self.api.FRAME_TIMEOUT_S)
        self.assertLessEqual(self.api.AUTO_STOP_S, 180.0)

    def test_paused_session_auto_stops_eventually(self):
        self.patch("TICK_INTERVAL_S", 0.05)
        self.patch("PAUSED_AUTO_STOP_S", 0.4)
        self.start_liveview()
        self.get_frame(0)
        self.assertTrue(self.api.pause(self.server.app)["paused"])
        deadline = time.monotonic() + 20
        while self.api.active(self.server.app) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertFalse(self.api.active(self.server.app))

    def test_pause_releases_camera_and_resume_continues_seq(self):
        self.start_liveview({"roi": {"cx": 200, "cy": 160, "size": 256}})
        _, headers = self.get_frame(0)
        seq = int(headers["X-Seq"])

        result = self.api.pause(self.server.app)
        self.assertTrue(result["paused"], result)
        self.assertTrue(self.api.active(self.server.app))
        self.assertEqual(self.api.manager(self.server.app).status()["state"], "paused")
        self.assertIsNone(self.server.app.locks.holder("camera"))
        self.assertTrue((self.spool / "fake-restored").exists())

        # A capture that still holds the camera makes resume fail; the session stays paused.
        self.patch("RESUME_LOCK_WAIT_S", 0.4)
        self.server.app.locks.acquire("camera", "whereami capture")
        try:
            result = self.api.resume(self.server.app)
        finally:
            self.server.app.locks.release("camera", "whereami capture")
        self.assertFalse(result["resumed"])
        self.assertIn("camera busy", result["reason"])
        self.assertTrue(self.api.active(self.server.app))
        self.assertEqual(self.api.manager(self.server.app).status()["state"], "paused")

        result = self.api.resume(self.server.app)
        self.assertTrue(result["resumed"], result)
        self.assertEqual(result["session"]["state"], "streaming")
        _, headers2 = self.get_frame(seq)
        self.assertGreater(int(headers2["X-Seq"]), seq)
        settings = json.loads((self.spool / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(settings["roi"], {"cx": 200, "cy": 160, "size": 256})

    def test_pause_and_resume_without_session(self):
        app = self.server.app
        self.assertFalse(self.api.active(app))
        self.assertEqual(self.api.pause(app),
                         {"was_active": False, "paused": False, "reason": "no live-view session"})
        result = self.api.resume(app)
        self.assertFalse(result["resumed"])
        self.assertEqual(result["reason"], "no live-view session")
        self.start_liveview()
        result = self.api.resume(app)
        self.assertFalse(result["resumed"])
        self.assertIn("live view is", result["reason"])

    def test_status_provider_reports_the_session(self):
        status, body = self.server.get_json("/api/status")
        self.assertIn("liveview", body)
        self.assertFalse(body["liveview"]["running"])
        self.start_liveview()
        self.get_frame(0)
        status, body = self.server.get_json("/api/status")
        self.assertTrue(body["liveview"]["running"])
        self.assertEqual(body["liveview"]["state"], "streaming")
        self.assertEqual(body["liveview"]["best_hfr_px"], 3.5)
        self.assertGreaterEqual(body["liveview"]["seq"], 1)

    def test_color_setting_and_headers(self):
        summary = self.start_liveview({"color": True})
        self.assertEqual(summary["color"], True)
        self.assertEqual(summary["settings"]["color"], True)
        raw, headers = self.get_frame(0)
        self.assertEqual(headers.get("X-Color"), "1")
        status, body = self.server.get_json("/api/status")
        self.assertEqual(body["liveview"]["color"], True)
        status, body = self.server.post_json("/api/liveview/settings", {"color": "yes"})
        self.assertEqual(status, 400)
        status, body = self.server.post_json("/api/liveview/settings", {"color": False})
        self.assertEqual(status, 200)
        self.assertEqual(body["color"], False)
        self.assertEqual(body["settings"]["color"], False)
        raw, headers = self.get_frame(0)
        self.assertEqual(headers.get("X-Color"), "0")
        written = json.loads((self.spool / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(written["color"], False)

    def test_worker_argv_uses_the_pinned_uv_command(self):
        instance = self.api.manager(self.server.app)
        session = self.api.Session(id="x", settings=dict(self.api.SETTINGS_DEFAULTS),
                                           spool=self.tmp / "spool2")
        self.unset_env("ADP_LIVEVIEW_CMD")
        argv = instance.worker_argv(session)
        self.assertEqual(argv[1:6], ["run", "--offline", "--no-project", "--python", "3.14"])
        self.assertIn("numpy==2.5.3", argv)
        self.assertIn("pillow==12.3.0", argv)
        self.assertTrue(any(str(item).endswith("liveview.py") for item in argv), argv)
        self.assertIn("--seq-base", argv)
        self.assertEqual(argv[argv.index("--seq-base") + 1], "1")
        self.assertEqual(argv[argv.index("--device") + 1], self.server.app.config.camera_device)

    def test_close_cancels_the_worker(self):
        self.start_liveview()
        self.get_frame(0)
        app = self.server.app
        app.close()
        deadline = time.monotonic() + 5
        while app.jobs.list(active=True) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(app.jobs.list(active=True), [])
        self.assertTrue((self.spool / "fake-restored").exists())


    def test_capture_and_stream_note_reach_the_summary_and_status(self):
        self.set_env("LIVEVIEW_FAKE_CAPTURE", "exposure")
        self.set_env("LIVEVIEW_FAKE_STREAM_NOTE", "the driver has no CCD_VIDEO_STREAM")
        summary = self.start_liveview()
        self.assertEqual(summary["capture"], "exposure")
        self.assertEqual(summary["stream_note"], "the driver has no CCD_VIDEO_STREAM")
        self.get_frame(0)
        status, body = self.server.get_json("/api/status")
        self.assertEqual(body["liveview"]["capture"], "exposure")
        self.assertEqual(body["liveview"]["stream_note"], "the driver has no CCD_VIDEO_STREAM")
        self.assertEqual(body["liveview"]["interval_ms"], 500)
        self.assertEqual(body["liveview"]["depth_bits"], 16)

    def test_fps_max_defaults_to_four_and_the_summary_carries_the_stream_fields(self):
        summary = self.start_liveview()
        self.assertEqual(summary["settings"]["fps_max"], 4.0)   # the app's stream default
        self.assertEqual(summary["capture"], "stream")
        self.assertIsNone(summary["stream_note"])
        self.assertEqual(summary["interval_ms"], 500)           # from the worker's first status
        self.assertEqual(summary["depth_bits"], 16)

    def test_frame_headers_carry_capture_and_depth(self):
        self.set_env("LIVEVIEW_FAKE_DEPTH", "8")
        self.set_env("LIVEVIEW_FAKE_INTERVAL_MS", "250")
        self.start_liveview()
        raw, headers = self.get_frame(0)
        self.assertEqual(headers.get("X-Capture"), "stream")
        self.assertEqual(headers.get("X-Depth-Bits"), "8")
        self.assertEqual(headers.get("X-Interval-Ms"), "250")

    def test_status_picks_up_a_mid_session_stream_note(self):
        self.start_liveview()
        self.get_frame(0)
        data = json.loads((self.spool / "status.json").read_text(encoding="utf-8"))
        data["capture"] = "exposure"
        data["stream_note"] = "five malformed stream frames in a row"
        (self.spool / "status.json").write_text(json.dumps(data), encoding="utf-8")
        deadline = time.monotonic() + 6
        body = {}
        while time.monotonic() < deadline:
            _, body = self.server.get_json("/api/status")
            if body["liveview"]["stream_note"] == "five malformed stream frames in a row":
                break
            time.sleep(0.1)
        self.assertEqual(body["liveview"]["capture"], "exposure")
        self.assertEqual(body["liveview"]["stream_note"], "five malformed stream frames in a row")

    def test_status_picks_up_a_mid_session_roi_mode(self):
        """Bench 2026-11-19: after overview -> region the worker says "hardware" but the status kept
        the session-start "none" because roi_mode was copied only at the start."""
        self.start_liveview()
        self.get_frame(0)
        data = json.loads((self.spool / "status.json").read_text(encoding="utf-8"))
        start_mode = data.get("roi_mode")
        new_mode = "software" if start_mode == "hardware" else "hardware"
        data["roi_mode"] = new_mode
        (self.spool / "status.json").write_text(json.dumps(data), encoding="utf-8")
        deadline = time.monotonic() + 6
        body = {}
        while time.monotonic() < deadline:
            _, body = self.server.get_json("/api/status")
            if body["liveview"]["roi_mode"] == new_mode:
                break
            time.sleep(0.1)
        self.assertEqual(body["liveview"]["roi_mode"], new_mode)

    def test_a_worker_that_dies_with_indi_gone_raises_the_hung_advice(self):
        """R3: the server disappeared mid-session. The monitor reports "INDI is not running" and
        raises nothing, so the live view raises the existing indi_hung advice itself."""
        self.set_env("LIVEVIEW_FAKE_FRAMES", "2")
        self.set_env("LIVEVIEW_FAKE_INTERVAL", "0.05")
        self.set_env("LIVEVIEW_FAKE_EXIT", "1")               # the worker dies mid-session
        self.start_liveview()
        deadline = time.monotonic() + 10
        while self.api.active(self.server.app) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertFalse(self.api.active(self.server.app))
        status, body = self.server.get_json("/api/alerts?limit=10")
        alerts = body["alerts"]
        self.assertTrue(any(alert["kind"] == "indi_hung"
                            and alert["message"] == "INDI is not answering: tap Restart KStars"
                            for alert in alerts), alerts)
        self.assertEqual(alerts[-1]["level"], "error")
        self.assertFalse([alert for alert in alerts if alert["kind"] == "liveview"], alerts)

    def test_a_worker_that_dies_with_indi_answering_keeps_the_liveview_alert(self):
        """R3: with INDI up the worker's own message stays; the hung advice is for a gone server."""
        fake = FakeIndiServer().start()
        try:
            self.server.app.config.indi_port = fake.port
            support.wait_until(lambda: self.server.app.indi.mount_view()["reachable"], timeout=5.0,
                               what="the fake INDI server to be reachable")
            self.set_env("LIVEVIEW_FAKE_FRAMES", "2")
            self.set_env("LIVEVIEW_FAKE_INTERVAL", "0.05")
            self.set_env("LIVEVIEW_FAKE_EXIT", "1")
            self.start_liveview()
            deadline = time.monotonic() + 10
            while self.api.active(self.server.app) and time.monotonic() < deadline:
                time.sleep(0.05)
            status, body = self.server.get_json("/api/alerts?limit=10")
            alerts = body["alerts"]
            self.assertTrue(any(alert["kind"] == "liveview"
                                and "live view stopped" in alert["message"] for alert in alerts),
                            alerts)
            self.assertFalse([alert for alert in alerts if alert["kind"] == "indi_hung"], alerts)
        finally:
            fake.stop()

    def test_stop_alerts_when_the_worker_could_not_restore(self):
        """A worker that could not put the camera back exits non-zero: the app must alert."""
        self.set_env("LIVEVIEW_FAKE_EXIT", "1")
        self.start_liveview()
        self.get_frame(0)
        status, body = self.server.post_json("/api/liveview/stop")
        self.assertEqual(status, 200)
        self.assertTrue(body["stopped"])
        self.assertTrue(body["camera_free"])
        self.assertFalse(body["restored"])
        self.assertIsNone(self.server.app.locks.holder("camera"))
        status, body = self.server.get_json("/api/alerts?limit=10")
        self.assertEqual(status, 200)
        messages = [alert["message"] for alert in body["alerts"]]
        self.assertTrue(any("live view stopped" in message for message in messages), messages)
        self.assertEqual(body["alerts"][-1]["level"], "error")
        self.assertIn("CCD_BINNING", body["alerts"][-1]["message"])
        self.assertIn("tap Restart KStars", body["alerts"][-1]["message"])

    def test_stop_alerts_when_the_worker_was_killed(self):
        """N7: a worker that ignores SIGINT/SIGTERM is SIGKILLed mid-restore. Its negative exit
        code is not a clean stop: the camera restore is unconfirmed, so the stop must alert and
        report restored: false (the review's wedged-driver case)."""
        self.set_env("LIVEVIEW_FAKE_IGNORE_SIGNALS", "1")
        self.start_liveview()
        self.get_frame(0)
        status, body = self.server.post_json("/api/liveview/stop")
        self.assertEqual(status, 200)
        self.assertTrue(body["stopped"])
        self.assertTrue(body["camera_free"])            # the SIGKILL released the camera lock
        self.assertFalse(body["restored"])              # ... but no worker confirmed the restore
        self.assertIsNone(self.server.app.locks.holder("camera"))
        status, body = self.server.get_json("/api/alerts?limit=10")
        self.assertEqual(status, 200)
        alerts = body["alerts"]
        killed = [alert for alert in alerts if alert["kind"] == "liveview"]
        self.assertTrue(killed, alerts)
        self.assertEqual(killed[-1]["level"], "error")
        self.assertIn("live view stopped", killed[-1]["message"])
        self.assertIn("the camera may be left streaming or binned", killed[-1]["message"])
        self.assertTrue(killed[-1]["message"].endswith("tap Restart KStars"), killed[-1]["message"])
        self.assertFalse([alert for alert in alerts if alert["kind"] == "indi_hung"], alerts)

    def test_clean_stop_raises_no_alert(self):
        self.start_liveview()
        self.get_frame(0)
        status, body = self.server.post_json("/api/liveview/stop")
        self.assertEqual(status, 200)
        self.assertTrue(body["camera_free"])
        self.assertTrue(body["restored"])
        status, body = self.server.get_json("/api/alerts?limit=10")
        self.assertFalse([alert for alert in body["alerts"] if "live view" in alert["message"]])


if __name__ == "__main__":
    unittest.main()
