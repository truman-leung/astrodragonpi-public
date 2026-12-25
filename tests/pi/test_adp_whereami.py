"""adp_whereami tests (stdlib unittest; every tool, MCP answer and INDI read-back is a fake).

Covers spec 09 section 5.11: the hint ladder (rungs, radii, propagation), the section 4.4
"Where am I and the camera" table, the blind confirm, Sync Ekos read-back pass/fail with a fake MCP
client and a stubbed INDI view, live-view pause/resume (also after a forced failure), the "whereami"
status provider and the job driver. Results here are labelled fake: nothing touches the SV705C, the
mount or the real Ekos MCP.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from tests.pi import support
from tests.pi.fakes import whereami_tools as wt

import adp_app
import adp_whereami  # via support's sys.path insert (pi/)

TRUTH_RA_H = 5.2917
TRUTH_DEC_DEG = 45.943
_MISSING = object()   # "the name was not in sys.modules"


class WhereamiBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.bin = self.tmp / "bin"
        self.tools = wt.write_fake_tools(self.bin)
        self.config_path = wt.write_config(self.tmp / "fake_config.json",
                                           true_ra_h=TRUTH_RA_H, true_dec_deg=TRUTH_DEC_DEG)
        self.log_path = self.tmp / "fake.log"
        self.capture_root = self.tmp / "captures"
        self.capture_root.mkdir()
        self.validation = self.tmp / "validation"
        support.clock_marker(self.tmp / "field")
        # Absent by default: a missing sibling module must degrade, never import the real one.
        # Restore whatever was in sys.modules (unittest discovery imports the real sibling test
        # modules, which hold their module objects): popping would make the next App load a second
        # copy and break those modules' module-level state (found by LiveView, 2026-11-08).
        self._prior_modules = {name: sys.modules.get(name, _MISSING)
                               for name in ("adp_ekos", "adp_liveview_api")}
        sys.modules["adp_ekos"] = None
        sys.modules["adp_liveview_api"] = None
        self.addCleanup(self._restore_modules)
        patcher = mock.patch.dict(os.environ, {
            "FAKE_WHEREAMI_CONFIG": str(self.config_path),
            "FAKE_WHEREAMI_LOG": str(self.log_path),
            "ADP_CAPTURE_ROOT": str(self.capture_root),
            "ADP_VALIDATION": str(self.validation)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.ekos = None
        self.liveview = None

    # helpers
    def set_config(self, **values):
        return wt.write_config(self.config_path, true_ra_h=TRUTH_RA_H, true_dec_deg=TRUTH_DEC_DEG,
                               **values)

    def install_ekos(self):
        self.ekos = wt.install(wt.fake_ekos_module())
        return self.ekos

    def install_liveview(self):
        self.liveview = wt.install(wt.fake_liveview_module())
        return self.liveview

    def server(self, **overrides):
        return support.Server(self.tmp, feature_modules=("adp_whereami",), indi_port=1, **overrides)

    def bare_app(self):
        """An unstarted App for the pure plan/ladder functions (no clock gate involved)."""
        app = adp_app.App(support.base_config(self.tmp, feature_modules=()))
        self.addCleanup(app.close)
        return app

    def frame(self, name="bench__000001__21-00-00__data.fits", *, age_s=5.0, day="2026-11-08"):
        return wt.frame_file(self.capture_root / day / "bench" / "21h00m00s", name, age_s=age_s)

    def set_target(self, server, name="M42"):
        status, body = server.post_json("/api/whereami/target", {"name": name})
        self.assertEqual(status, 200, body)
        return body

    def set_target_at_truth(self, server, name="Capella"):
        """A target at the fake solver's true field (the north-align fixture position)."""
        status, body = server.post_json("/api/whereami/target",
                                        {"name": name, "ra_h": TRUTH_RA_H, "dec_deg": TRUTH_DEC_DEG})
        self.assertEqual(status, 200, body)
        return body

    def solve(self, server, *, frame=None, **post):
        frame = frame or self.frame()
        payload = {"hint": "auto", "frame": str(frame)}
        payload.update(post)
        status, body = server.post_json("/api/whereami", payload)
        self.assertEqual(status, 202, body)
        return self.wait_job(server, body["job_id"], timeout=20.0)

    def whereami_log(self):
        return [record for record in wt.read_log(self.log_path) if record.get("tool") == "whereami"]

    def capture_log(self):
        return [record for record in wt.read_log(self.log_path) if record.get("tool") == "capture"]

    def whereami_status(self, server):
        """GET /api/status with the whereami provider's plan cache reset (it is TTL-cached)."""
        provider = server.app._providers.get("whereami")
        if provider is not None and hasattr(provider, "cache"):
            provider.cache["at"] = 0.0
        status, body = server.get_json("/api/status")
        self.assertEqual(status, 200)
        return body["whereami"]

    def wait_job(self, server, job_id, timeout=20.0):
        """Wait for a terminal job state and for its result (on_exit lands just after the state)."""
        job = support.wait_for_job(server.app, job_id, timeout=timeout)
        deadline = time.monotonic() + 5.0
        while job.result is None and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertIsNotNone(job.result, f"job {job.id} ended {job.state} without a result")
        return job

    def _restore_modules(self):
        """Put back the sibling modules exactly as they were before the stub (not just pop)."""
        for name, previous in self._prior_modules.items():
            if previous is _MISSING:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = previous


class LadderTests(WhereamiBase):
    def test_rungs_target_then_last_solve_then_wide(self):
        app = self.bare_app()
        now = app.boot()
        app.state.set(adp_whereami.STATE_TARGET,
                      {"name": "M31", "ra_h": 0.712, "dec_deg": 41.269, "mono_s": now, "set_at": None})
        app.state.set(adp_whereami.STATE_LAST_SOLVE,
                      {"ra_h": 5.0, "dec_deg": 45.0, "solved_at": None, "mono_s": now - 60,
                       "mount_ra_h": None})
        attempts = adp_whereami.build_attempts(app, "auto", False)
        self.assertEqual([entry["source"] for entry in attempts], ["target", "last_solve", "wide"])
        self.assertEqual([entry["radius_deg"] for entry in attempts], [10.0, 10.0, 30.0])

    def test_rungs_last_solve_first_when_it_is_newer(self):
        app = self.bare_app()
        now = app.boot()
        app.state.set(adp_whereami.STATE_TARGET,
                      {"name": "M31", "ra_h": 0.712, "dec_deg": 41.269, "mono_s": now - 120,
                       "set_at": None})
        app.state.set(adp_whereami.STATE_LAST_SOLVE,
                      {"ra_h": 5.0, "dec_deg": 45.0, "solved_at": None, "mono_s": now - 30,
                       "mount_ra_h": None})
        attempts = adp_whereami.build_attempts(app, "auto", False)
        self.assertEqual([entry["source"] for entry in attempts],
                         ["last_solve", "target", "wide"])

    def test_rungs_target_only_when_the_last_solve_is_stale(self):
        app = self.bare_app()
        now = app.boot()
        app.state.set(adp_whereami.STATE_TARGET,
                      {"name": "M31", "ra_h": 0.712, "dec_deg": 41.269, "mono_s": now - 120,
                       "set_at": None})
        app.state.set(adp_whereami.STATE_LAST_SOLVE,
                      {"ra_h": 5.0, "dec_deg": 45.0, "solved_at": None,
                       "mono_s": now - adp_whereami.LAST_SOLVE_MAX_AGE_S - 10, "mount_ra_h": None})
        attempts = adp_whereami.build_attempts(app, "auto", False)
        self.assertEqual([entry["source"] for entry in attempts], ["target", "wide"])

    def test_rungs_empty_without_any_hint(self):
        app = self.bare_app()
        self.assertEqual(adp_whereami.build_attempts(app, "auto", False), [])

    def test_last_solve_propagates_by_the_mount_ra_delta(self):
        app = self.bare_app()
        app.state.set(adp_whereami.STATE_LAST_SOLVE,
                      {"ra_h": 5.0, "dec_deg": 45.0, "solved_at": None, "mono_s": app.boot(),
                       "mount_ra_h": 11.0})
        app.indi.mount_view = lambda: {"reachable": True, "ra_h": 11.25, "dec_deg": 90.0}
        attempts = adp_whereami.build_attempts(app, "auto", False)
        self.assertEqual(attempts[0]["source"], "last_solve")
        self.assertAlmostEqual(attempts[0]["hint_ra_h"], 5.25, places=6)
        self.assertAlmostEqual(attempts[0]["hint_dec_deg"], 45.0, places=6)

    def test_manual_hint_gets_ten_then_thirty_degrees(self):
        app = self.bare_app()
        attempts = adp_whereami.build_attempts(app, {"ra_h": 5.0, "dec_deg": 45.0}, False)
        self.assertEqual([entry["radius_deg"] for entry in attempts], [10.0, 30.0])
        self.assertEqual({entry["source"] for entry in attempts}, {"manual"})
        with self.assertRaises(adp_app.ApiError):
            adp_whereami.build_attempts(app, {"ra_h": 99.0, "dec_deg": 45.0}, False)

    def test_blind_is_the_explicit_request_and_false_is_refused(self):
        app = self.bare_app()
        with self.assertRaises(adp_app.ApiError) as caught:
            adp_whereami.build_attempts(app, "blind", False)
        self.assertEqual(caught.exception.code, "confirm_required")
        self.assertEqual(adp_whereami.build_attempts(app, "blind", None),
                         [{"source": "blind", "radius_deg": 180.0}])
        self.assertEqual(adp_whereami.build_attempts(app, "blind", True),
                         [{"source": "blind", "radius_deg": 180.0}])


class CatalogTests(WhereamiBase):
    def test_catalog_has_messier_caldwell_and_bright_stars(self):
        entries = adp_whereami.load_catalog()
        self.assertGreater(len(entries), 300)
        names = {row[0] for row in entries}
        for wanted in ("M1", "M31", "M42", "M45", "M102", "C20", "C41", "C99", "Sirius", "Vega"):
            self.assertIn(wanted, names)

    def test_nearest_orders_by_separation(self):
        entries = adp_whereami.load_catalog()
        nearest = adp_whereami.nearest_objects(entries, 5.588, -5.389667, 4)
        self.assertEqual(nearest[0]["name"], "M42")
        self.assertLess(nearest[0]["sep_deg"], 0.05)
        separations = [item["sep_deg"] for item in nearest]
        self.assertEqual(separations, sorted(separations))

    def test_target_offset_signs_and_cost(self):
        target = {"name": "M31", "ra_h": 0.712319, "dec_deg": 41.269056}
        offset = adp_whereami.target_offset(target, 1.0, 41.0)
        self.assertEqual(offset["name"], "M31")
        self.assertLess(offset["d_ra_deg"], 0)      # M31 is west of the pointing
        self.assertGreater(offset["d_dec_deg"], 0)  # and north of it
        self.assertGreater(offset["sep_deg"], 3.0)
        self.assertGreater(offset["cost_min"], 0.0)


class PlanTests(WhereamiBase):
    """The section 4.4 "Where am I and the camera" table, through the real job and driver."""

    def test_nobody_takes_one_capture_frame_and_solves_it(self):
        self.set_config(capture_slow_s=0.6)
        with self.server() as server:
            self.set_target_at_truth(server)
            status, body = server.post_json("/api/whereami", {"hint": "auto", "frame": "new"})
            self.assertEqual(status, 202, body)
            deadline = time.monotonic() + 6.0
            holder = None
            while time.monotonic() < deadline:
                holder = server.app.locks.holder("camera")
                if holder and holder.startswith("whereami "):
                    break
                time.sleep(0.02)
            self.assertTrue(holder and holder.startswith("whereami "),
                            f"the capture did not hold the camera lock: {holder!r}")
            job = self.wait_job(server, body["job_id"], timeout=20.0)
            result = job.result
            self.assertEqual(job.state, "succeeded", job.to_dict())
            self.assertEqual(result["status"], "ok")
            self.assertEqual(result["frame_source"], "capture")
            self.assertAlmostEqual(result["ra_h"], TRUTH_RA_H, places=4)
            self.assertEqual([entry["source"] for entry in result["attempts"]], ["target"])
            self.assertEqual(result["attempts"][0]["radius_deg"], 10.0)
            self.assertEqual(result["nearest"][0]["name"], "Capella")
            self.assertEqual(result["target_offset"]["name"], "Capella")
            self.assertLess(result["target_offset"]["sep_deg"], 0.05)
            self.assertEqual(server.app.locks.holder("camera"), None)
            self.assertEqual(server.app.locks.holder("solver"), None)
            last = server.app.state.get(adp_whereami.STATE_LAST_SOLVE)
            self.assertAlmostEqual(last["ra_h"], TRUTH_RA_H, places=4)
            self.assertIsNotNone(last["solved_at"])
        self.assertEqual(len(self.capture_log()), 1)
        self.assertEqual(len(self.whereami_log()), 1)
        self.assertEqual(self.whereami_log()[0]["name_check"], "astrodmx")
        self.assertAlmostEqual(self.whereami_log()[0]["hint_ra"], TRUTH_RA_H, places=3)

    def test_camera_lock_is_released_before_the_solve(self):
        self.set_config(slow_s=0.8)
        with self.server() as server:
            self.set_target_at_truth(server)
            status, body = server.post_json("/api/whereami", {"hint": "auto", "frame": "new"})
            self.assertEqual(status, 202, body)
            solving = Path(str(self.log_path) + ".solving")
            deadline = time.monotonic() + 6.0
            while time.monotonic() < deadline and not solving.exists():
                time.sleep(0.02)
            self.assertTrue(solving.exists(), "the fake solve never started")
            self.assertEqual(server.app.locks.holder("camera"), None,
                             "the camera lock must be released once the capture is done")
            self.wait_job(server, body["job_id"], timeout=20.0)

    def test_live_view_pauses_captures_and_resumes(self):
        liveview = self.install_liveview()
        liveview.state["active"] = True
        with self.server() as server:
            self.set_target_at_truth(server)
            status, body = server.post_json("/api/whereami", {"hint": "auto", "frame": "new"})
            self.assertEqual(status, 202, body)
            job = self.wait_job(server, body["job_id"], timeout=20.0)
            self.assertEqual(job.state, "succeeded")
        self.assertEqual(liveview.state["events"], ["pause", "resume"])
        self.assertIsNone(liveview.state["holder_at_pause"])
        self.assertIsNone(liveview.state["holder_at_resume"])
        self.assertTrue(liveview.state["active"])
        self.assertEqual(self.whereami_log()[0]["solved"], True)

    def test_live_view_resumes_after_a_forced_failure(self):
        liveview = self.install_liveview()
        liveview.state["active"] = True
        self.set_config(refuse=True)
        with self.server() as server:
            self.set_target_at_truth(server)
            status, body = server.post_json("/api/whereami", {"hint": "auto", "frame": "new"})
            self.assertEqual(status, 202, body)
            job = self.wait_job(server, body["job_id"], timeout=20.0)
            self.assertEqual(job.state, "refused")
            self.assertIn("refused", str(job.result.get("reason")))
        self.assertEqual(liveview.state["resume_calls"], 1)
        self.assertTrue(liveview.state["active"], "live view must be running again after the failure")

    def test_dragon_capture_job_frame_is_reused(self):
        object_dir = self.capture_root / "2026-11-08" / "bench"
        wt.write_ledger(object_dir, bursts=2, interval_s=15.0, frame_age_s=5.0)
        ledger = [json.loads(line) for line in
                  (object_dir / "capture.ndjson").read_text().splitlines()]
        newest = ledger[-1]
        with self.server() as server:
            self.set_target_at_truth(server)
            server.app.jobs.start("capture", [sys.executable, "-c", "import time; time.sleep(8)"],
                                  {"object_dir": str(object_dir),
                                   "ledger": str(object_dir / "capture.ndjson"), "interval": 15})
            status, body = server.post_json("/api/whereami", {"hint": "auto", "frame": "auto"})
            self.assertEqual(status, 202, body)
            job = self.wait_job(server, body["job_id"], timeout=20.0)
            result = job.result
            self.assertEqual(job.state, "succeeded", job.to_dict())
            self.assertEqual(result["frame_source"], "burst")
            self.assertEqual(result["frame_path"], str(Path(newest["path"]) /
                                                        newest["frames"][-1]["name"]))
            self.assertEqual(job.params["frame_plan"]["source"], "burst")
            self.assertEqual(job.params["frame_plan"]["burst"], newest["burst"])
            self.assertEqual(server.app.locks.holder("camera"), None)
        self.assertEqual(self.capture_log(), [], "a reused frame must not capture")
        self.assertEqual(len(self.whereami_log()), 1)

    def test_stale_burst_waits_for_the_next_one(self):
        object_dir = self.capture_root / "2026-11-08" / "bench"
        wt.write_ledger(object_dir, bursts=2, interval_s=62.0, frame_age_s=61.0)
        with self.server() as server:
            self.set_target_at_truth(server)
            server.app.jobs.start("capture", [sys.executable, "-c", "import time; time.sleep(10)"],
                                  {"object_dir": str(object_dir),
                                   "ledger": str(object_dir / "capture.ndjson"), "interval": 62})
            started = time.monotonic()
            status, body = server.post_json("/api/whereami", {"hint": "auto", "frame": "auto"})
            self.assertEqual(status, 202, body)
            job = self.wait_job(server, body["job_id"], timeout=25.0)
            elapsed = time.monotonic() - started
            self.assertEqual(job.state, "succeeded", job.to_dict())
            self.assertGreater(elapsed, 1.5, "the job should wait for the burst that was due")
        self.assertEqual(self.capture_log(), [])

    def test_ekos_sequence_frame_uses_the_ekos_name_check(self):
        ekos = self.install_ekos()
        ekos_dir = self.tmp / "ekos"
        wt.frame_file(ekos_dir / "Light", "Light_001.fits", age_s=5.0)
        ekos.capture_dir_value = ekos_dir
        with self.server() as server:
            server.app.status_provider("ekos", lambda: {"running": True, "connected": True,
                                                        "capture": {"state": "running", "frame": 3,
                                                                    "of": 10}})
            self.set_target_at_truth(server)
            status, body = server.post_json("/api/whereami", {"hint": "auto", "frame": "auto"})
            self.assertEqual(status, 202, body)
            job = self.wait_job(server, body["job_id"], timeout=20.0)
            self.assertEqual(job.state, "succeeded", job.to_dict())
            self.assertEqual(job.result["frame_source"], "ekos")
            self.assertTrue(job.result["frame_path"].endswith("Light_001.fits"))
        self.assertEqual(self.capture_log(), [], "an Ekos frame must never trigger a capture")
        self.assertEqual(self.whereami_log()[0]["name_check"], "ekos")

    def test_ekos_sequence_frame_with_a_target_is_found(self):
        # I3 regression: the new placeholder writes <target>_<Type>_<exposure>_secs_<stamp>_NNN.fits
        # under ekos/<target>/<type>/, and a target-set frame must be found like the no-target
        # Light_001.fits above (the old ^Light anchor never matched a target prefix).
        ekos = self.install_ekos()
        ekos_dir = self.tmp / "ekos"
        wt.frame_file(ekos_dir / "bright-hdr" / "Light",
                      "bright-hdr_Light_2_secs_2026-11-14T05-18-46_001.fits", age_s=120.0)
        newest = wt.frame_file(ekos_dir / "nebula" / "Light",
                               "nebula_Light_30_secs_2026-11-14T05-20-10_002.fits", age_s=5.0)
        ekos.capture_dir_value = ekos_dir
        with self.server() as server:
            server.app.status_provider("ekos", lambda: {"running": True, "connected": True,
                                                        "capture": {"state": "running", "frame": 3,
                                                                    "of": 10}})
            self.set_target_at_truth(server)
            status, body = server.post_json("/api/whereami", {"hint": "auto", "frame": "auto"})
            self.assertEqual(status, 202, body)
            job = self.wait_job(server, body["job_id"], timeout=20.0)
            self.assertEqual(job.state, "succeeded", job.to_dict())
            self.assertEqual(job.result["frame_source"], "ekos")
            self.assertEqual(Path(job.result["frame_path"]).resolve(), newest.resolve())
        self.assertEqual(self.capture_log(), [], "an Ekos frame must never trigger a capture")
        self.assertEqual(self.whereami_log()[0]["name_check"], "ekos")
        self.assertEqual(self.whereami_log()[0]["frame"], str(newest))

    def test_find_ekos_frame_under_both_namings(self):
        # I3 regression, at the finder itself: target-set Light frames (new placeholder shape and
        # the old <target>_Light_NNN.fits) are candidates; Dark/Flat frames, r_* copies, AppleDouble
        # sidecars and non-capture names never are. now is shifted so the settle guard (2 s) is not
        # what filters the refused names -- the regex is.
        ekos_dir = self.tmp / "ekos"
        for index, name in enumerate((
                "bright-hdr_Light_2_secs_2026-11-14T05-18-46_003.fits",
                "M31_Light_0.5_secs_2026-11-14T05-18-46_001.fits",
                "bright-core_Light_001.fits",
                "Light_001.fits")):
            wt.frame_file(ekos_dir / "old", name, age_s=10.0 + index)
        newest = wt.frame_file(ekos_dir / "nebula" / "Light",
                               "nebula_Light_30_secs_2026-11-14T05-20-10_004.fits", age_s=4.0)
        refused = ("r_nebula_Light_30_secs_2026-11-14T05-20-10_004.fits",
                   "._nebula_Light_30_secs_2026-11-14T05-20-10_004.fits",
                   "_Light_001.fits",                   # the toolkit's name check refuses it too
                   "darks-30s_Dark_30_secs_2026-11-14T05-11-02_002.fits",
                   "flat-uvir_Flat_1_secs_2026-11-14T05-12-00_001.fits",
                   "Lightcurve.fits",
                   "light.txt")
        for name in refused:
            wt.frame_file(ekos_dir / "newer", name, age_s=0.0)
        found = adp_whereami.find_ekos_frame([ekos_dir], now=time.time() + 30.0)
        self.assertIsNotNone(found)
        self.assertEqual(found["frame"], newest)
        for name in refused:
            if name.startswith(("r_", "._")):
                self.assertIsNotNone(adp_whereami.SKIP_NAME_RE.match(name), name)
            else:
                self.assertIsNone(adp_whereami.EKOS_FRAME_RE.match(name), name)
        for name in ("bright-hdr_Light_2_secs_2026-11-14T05-18-46_003.fits",
                     "M31_Light_0.5_secs_2026-11-14T05-18-46_001.fits",
                     "bright-core_Light_001.fits", "Light_001.fits"):
            self.assertIsNotNone(adp_whereami.EKOS_FRAME_RE.match(name), name)

    def test_astrodmx_newest_frame_is_reused_before_refusing(self):
        original = adp_whereami.astrodmx_running
        adp_whereami.astrodmx_running = lambda app=None: True
        self.addCleanup(setattr, adp_whereami, "astrodmx_running", original)
        day = time.strftime("%Y-%m-%d")
        frame = wt.frame_file(self.capture_root / day / "bench" / "21h00m00s",
                              "bench__000005__21-00-00__data.fits", age_s=3.0)
        with self.server() as server:
            self.set_target_at_truth(server)
            status, body = server.post_json("/api/whereami", {"hint": "auto", "frame": "auto"})
            self.assertEqual(status, 202, body)
            job = self.wait_job(server, body["job_id"], timeout=20.0)
            self.assertEqual(job.result["frame_source"], "astrodmx")
            self.assertEqual(self.whereami_log()[0]["frame"], str(frame))
            # stale now: AstroDMx has the camera and nothing fresh to reuse
            old = time.time() - 300
            os.utime(frame, (old, old))
            status, body = server.post_json("/api/whereami", {"hint": "auto", "frame": "auto"})
            self.assertEqual(status, 409, body)
            self.assertEqual(body["error"]["code"], "camera_busy")
            self.assertIn("AstroDMx has the camera", body["error"]["message"])

    def test_motion_refuses_where_am_i(self):
        with self.server() as server:
            self.set_target_at_truth(server)
            server.app.locks.acquire("motion", "slew test")
            self.addCleanup(server.app.locks.release, "motion", "slew test")
            status, body = server.post_json("/api/whereami", {"hint": "auto", "frame": "auto"})
            self.assertEqual(status, 409, body)
            self.assertEqual(body["error"]["code"], "motion_busy")
            self.assertEqual(body["error"]["message"], "platform moving")

    def test_solver_lock_waits_then_refuses_and_recovers(self):
        original = adp_whereami.SOLVER_WAIT_S
        adp_whereami.SOLVER_WAIT_S = 0.4
        self.addCleanup(setattr, adp_whereami, "SOLVER_WAIT_S", original)
        with self.server() as server:
            self.set_target_at_truth(server)
            server.app.locks.acquire("solver", "align test")
            started = time.monotonic()
            status, body = server.post_json("/api/whereami", {"hint": "auto", "frame": str(self.frame())})
            elapsed = time.monotonic() - started
            self.assertEqual(status, 409, body)
            self.assertEqual(body["error"]["code"], "solver_busy")
            self.assertGreaterEqual(elapsed, 0.35)
            server.app.locks.release("solver", "align test")
            status, body = server.post_json("/api/whereami", {"hint": "auto", "frame": str(self.frame())})
            self.assertEqual(status, 202, body)
            self.wait_job(server, body["job_id"], timeout=20.0)

    def test_frame_outside_the_capture_roots_is_refused(self):
        outside = self.tmp / "outside" / "bench__000001__21-00-00__data.fits"
        wt.frame_file(outside.parent, outside.name, age_s=5.0)
        with self.server() as server:
            self.set_target_at_truth(server)
            status, body = server.post_json("/api/whereami", {"hint": "auto", "frame": str(outside)})
            self.assertEqual(status, 422, body)
            self.assertEqual(body["error"]["code"], "bad_frame")

    def test_ekos_dir_path_gets_the_ekos_name_check(self):
        ekos = self.install_ekos()
        ekos_dir = self.tmp / "ekos"
        ekos.capture_dir_value = ekos_dir
        frame = wt.frame_file(ekos_dir, "Light_007.fits", age_s=30.0)
        with self.server() as server:
            self.set_target_at_truth(server)
            status, body = server.post_json("/api/whereami", {"hint": "auto", "frame": str(frame)})
            self.assertEqual(status, 202, body)
            job = self.wait_job(server, body["job_id"], timeout=20.0)
            self.assertEqual(job.state, "succeeded", job.to_dict())
        self.assertEqual(self.whereami_log()[0]["name_check"], "ekos")

    def test_no_hint_refuses_with_the_ask_the_user_code(self):
        with self.server() as server:
            status, body = server.post_json("/api/whereami", {"hint": "auto", "frame": str(self.frame())})
            self.assertEqual(status, 409, body)
            self.assertEqual(body["error"]["code"], "no_hint")
            self.assertIn("blind", body["error"]["message"])

    def test_blind_runs_only_on_the_explicit_request(self):
        with self.server() as server:
            frame = str(self.frame())
            status, body = server.post_json("/api/whereami",
                                            {"hint": "blind", "confirm": False, "frame": frame})
            self.assertEqual(status, 409, body)
            self.assertEqual(body["error"]["code"], "confirm_required")
            status, body = server.post_json("/api/whereami", {"hint": "blind", "frame": frame})
            self.assertEqual(status, 202, body)
            job = self.wait_job(server, body["job_id"], timeout=20.0)
            self.assertEqual(job.state, "succeeded", job.to_dict())
            self.assertEqual(job.result["hint_source"], "blind")
            self.assertEqual([entry["source"] for entry in job.result["attempts"]], ["blind"])
        record = self.whereami_log()[0]
        self.assertTrue(record["blind"])
        self.assertEqual(record["frame"], str(self.frame()))

    def test_auto_never_blinds_and_does_not_solve_without_a_hint(self):
        with self.server() as server:
            self.set_target(server, "Sirius")   # ~66 deg away from the true field
            status, body = server.post_json("/api/whereami",
                                            {"hint": "auto", "frame": str(self.frame())})
            self.assertEqual(status, 202, body)
            job = self.wait_job(server, body["job_id"], timeout=25.0)
            self.assertEqual(job.state, "failed", job.to_dict())
            entries = [entry["source"] for entry in job.result["attempts"]]
            self.assertNotIn("blind", entries)
        self.assertFalse(any(record["blind"] for record in self.whereami_log()))

    def test_a_wrong_target_falls_through_to_the_wide_rung(self):
        with self.server() as server:
            self.set_target(server, "Sirius")   # ~66 deg away from the true field
            status, body = server.post_json("/api/whereami", {"hint": "auto", "frame": str(self.frame())})
            self.assertEqual(status, 202, body)
            job = self.wait_job(server, body["job_id"], timeout=25.0)
            self.assertEqual(job.state, "failed", job.to_dict())
            self.assertEqual(job.result["status"], "unsolved")
            entries = job.result["attempts"]
            self.assertEqual([entry["source"] for entry in entries], ["target", "wide"])
            self.assertEqual([entry["radius_deg"] for entry in entries], [10.0, 30.0])
            self.assertFalse(any(entry["solved"] for entry in entries))

    def test_tool_refusal_passes_through(self):
        self.set_config(refuse=True)
        with self.server() as server:
            self.set_target_at_truth(server)
            status, body = server.post_json("/api/whereami", {"hint": "auto", "frame": str(self.frame())})
            self.assertEqual(status, 202, body)
            job = self.wait_job(server, body["job_id"], timeout=20.0)
            self.assertEqual(job.state, "refused", job.to_dict())
            self.assertEqual(job.result["status"], "refused")
            self.assertIn("fake whereami refusal", job.result["reason"])


class ProviderTests(WhereamiBase):
    def test_available_with_nothing_in_the_way(self):
        with self.server() as server:
            whereami = self.whereami_status(server)
            self.assertTrue(whereami["available"])
            self.assertIsNone(whereami["reason"])
            self.assertEqual(whereami["frame_plan"],
                             {"source": "capture", "burst": None, "age_s": None})

    def test_blocked_while_motion_is_held_with_the_slew_reason(self):
        with self.server() as server:
            server.app.locks.acquire("motion", "slew test")
            self.addCleanup(server.app.locks.release, "motion", "slew test")
            whereami = self.whereami_status(server)
            self.assertFalse(whereami["available"])
            self.assertEqual(whereami["reason"], adp_whereami.MOTION_OFF_REASON)
            self.assertEqual(whereami["reason"],
                             "Available after the slew: the field is moving")

    def test_reports_the_watch_burst(self):
        object_dir = self.capture_root / "2026-11-08" / "bench"
        wt.write_ledger(object_dir, bursts=1, interval_s=240.0, frame_age_s=5.0)
        records = [json.loads(line) for line in
                   (object_dir / "capture.ndjson").read_text().splitlines()]
        burst_dir = Path(records[-1]["path"])
        with self.server() as server:
            server.app.jobs.start("watch", [sys.executable, "-c", "import time; time.sleep(8)"],
                                  {"watch_dir": str(burst_dir), "interval": 240})
            whereami = self.whereami_status(server)
            self.assertTrue(whereami["available"])
            plan = whereami["frame_plan"]
            self.assertEqual(plan["source"], "burst")
            self.assertEqual(plan["burst"], records[-1]["burst"])
            self.assertLess(plan["age_s"], 20.0)

    def test_reports_the_astrodmx_refusal_without_a_fresh_frame(self):
        original = adp_whereami.astrodmx_running
        adp_whereami.astrodmx_running = lambda app=None: True
        self.addCleanup(setattr, adp_whereami, "astrodmx_running", original)
        with self.server() as server:
            whereami = self.whereami_status(server)
            self.assertFalse(whereami["available"])
            self.assertEqual(whereami["reason"], "AstroDMx has the camera")


class SyncTests(WhereamiBase):
    def _solved(self, server):
        self.ekos.indi_state.update({"ra_h": 11.0, "dec_deg": 90.0})
        server.app.indi.mount_view = lambda: dict(self.ekos.indi_state)
        self.set_target_at_truth(server)
        return self.solve(server)

    def test_read_back_pass_records_synced_at(self):
        ekos = self.install_ekos()
        with self.server() as server:
            ekos.mcp["mount_coords"] = {"ra": 11.606, "dec": 90.0}  # home position, far away
            job = self._solved(server)
            status, body = server.post_json("/api/mount/sync",
                                            {"job_id": job.id, "confirm": True})
            self.assertEqual(status, 200, body)
            self.assertTrue(body["success"])
            self.assertAlmostEqual(body["ra_h"], TRUTH_RA_H, places=4)
            self.assertIsNotNone(body["synced_at"])
            self.assertAlmostEqual(body["mcp"]["ra"], TRUTH_RA_H, places=4)
            self.assertAlmostEqual(body["indi"]["ra_h"], TRUTH_RA_H, places=4)
            state = server.app.state.get(adp_whereami.STATE_SYNC)
            self.assertEqual(state["job_id"], job.id)
            self.assertEqual(state["synced_at"], body["synced_at"])
            self.assertEqual(state["boot_id"], support.TEST_BOOT_ID)
            status, status_body = server.get_json("/api/status")
            self.assertEqual(status_body["whereami"]["synced_at"], body["synced_at"])
        sync_calls = [call for call in ekos.calls if call["tool"] == "mount_sync"]
        self.assertEqual(len(sync_calls), 1)
        self.assertTrue(sync_calls[0]["full"], "mount_sync needs the full token")

    def test_a_sync_keeps_the_last_solve_hint_on_the_sky(self):
        # review 2026-11-18 F7: the sync moves the RA readback; the last solve's mount RA must move
        # with it, or the next Where am I's "last solve" rung is off by the whole sync offset
        ekos = self.install_ekos()
        with self.server() as server:
            ekos.mcp["mount_coords"] = {"ra": 11.606, "dec": 90.0}
            job = self._solved(server)
            self.assertAlmostEqual(
                server.app.state.get(adp_whereami.STATE_LAST_SOLVE)["mount_ra_h"], 11.0, places=6)
            status, body = server.post_json("/api/mount/sync", {"job_id": job.id, "confirm": True})
            self.assertEqual(status, 200, body)
            last = server.app.state.get(adp_whereami.STATE_LAST_SOLVE)
            self.assertAlmostEqual(last["mount_ra_h"], TRUTH_RA_H, places=4)
            server.app.indi.mount_view = lambda: {"reachable": True, "ra_h": TRUTH_RA_H,
                                                  "dec_deg": 90.0}
            hint = adp_whereami.propagated_last_solve(server.app, last)
            self.assertAlmostEqual(hint["ra_h"], last["ra_h"], places=4)

    def test_a_sync_moves_the_last_solve_to_the_ra_the_mount_read_back(self):
        # inside the 0.1 deg tolerance the mount may settle beside the requested RA: the last solve
        # follows the readback (what the next propagation compares with), not the request
        ekos = self.install_ekos()
        with self.server() as server:
            ekos.sync_state["ra_error_h"] = 0.004
            ekos.mcp["mount_coords"] = {"ra": 11.606, "dec": 90.0}
            job = self._solved(server)
            status, body = server.post_json("/api/mount/sync", {"job_id": job.id, "confirm": True})
            self.assertEqual(status, 200, body)
            self.assertAlmostEqual(body["ra_h"], TRUTH_RA_H, places=5)      # still the solve's RA
            last = server.app.state.get(adp_whereami.STATE_LAST_SOLVE)
            self.assertAlmostEqual(last["mount_ra_h"], TRUTH_RA_H + 0.004, places=5)

    def test_a_sync_without_an_indi_readback_uses_the_requested_ra(self):
        ekos = self.install_ekos()
        original = ekos.mount_sync_verify
        ekos.mount_sync_verify = lambda *args, **kwargs: {**original(*args, **kwargs), "indi": None}
        with self.server() as server:
            ekos.sync_state["ra_error_h"] = 0.004
            ekos.mcp["mount_coords"] = {"ra": 11.606, "dec": 90.0}
            job = self._solved(server)
            status, body = server.post_json("/api/mount/sync", {"job_id": job.id, "confirm": True})
            self.assertEqual(status, 200, body)
            last = server.app.state.get(adp_whereami.STATE_LAST_SOLVE)
            self.assertAlmostEqual(last["mount_ra_h"], TRUTH_RA_H, places=5)

    def test_concurrent_sync_is_single_flight(self):
        """A second sync while the MCP call and read-back run gets 409 busy; one mount_sync only."""
        ekos = self.install_ekos()
        entered, release = threading.Event(), threading.Event()
        original = ekos.mount_sync_verify
        results: dict = {}

        def slow(app, ra_h, dec_deg, **kwargs):
            entered.set()
            release.wait(10.0)
            return original(app, ra_h, dec_deg, **kwargs)

        self.addCleanup(release.set)
        ekos.mount_sync_verify = slow
        with self.server() as server:
            ekos.mcp["mount_coords"] = {"ra": 11.606, "dec": 90.0}
            job = self._solved(server)
            request_body = {"job_id": job.id, "confirm": True}

            def post():
                results["first"] = server.post_json("/api/mount/sync", request_body)

            thread = threading.Thread(target=post, name="sync-first", daemon=True)
            thread.start()
            try:
                self.assertTrue(entered.wait(10.0), "the first sync never reached the MCP call")
                status, body = server.post_json("/api/mount/sync", request_body)
                self.assertEqual(status, 409, body)
                self.assertEqual(body["error"]["code"], "busy")
                self.assertEqual(body["error"]["message"], "a sync is already running")
            finally:
                release.set()
                thread.join(15.0)
            self.assertFalse(thread.is_alive(), "the first sync did not finish")
            status, body = results["first"]
            self.assertEqual(status, 200, body)
            self.assertTrue(body["success"])
        sync_calls = [call for call in ekos.calls if call["tool"] == "mount_sync"]
        self.assertEqual(len(sync_calls), 1)

    def test_read_back_failure_is_a_500_and_says_so(self):
        original = adp_whereami.SYNC_READBACK_TIMEOUT_S
        adp_whereami.SYNC_READBACK_TIMEOUT_S = 0.3
        self.addCleanup(setattr, adp_whereami, "SYNC_READBACK_TIMEOUT_S", original)
        ekos = self.install_ekos()
        with self.server() as server:
            ekos.sync_state["apply"] = False   # the mount takes neither the sync nor the read-back
            ekos.mcp["mount_coords"] = {"ra": 11.606, "dec": 90.0}
            job = self._solved(server)
            status, body = server.post_json("/api/mount/sync",
                                            {"job_id": job.id, "confirm": True})
            self.assertEqual(status, 500, body)
            self.assertEqual(body["error"]["code"], "sync_failed")
            self.assertIn("did not take the sync", body["error"]["message"])
            self.assertIsNone(server.app.state.get(adp_whereami.STATE_SYNC))

    def test_refused_while_guiding(self):
        self.install_ekos()
        with self.server() as server:
            server.app.status_provider("phd2", lambda: {"state": "Guiding", "running": True})
            job = self._solved(server)
            status, body = server.post_json("/api/mount/sync",
                                            {"job_id": job.id, "confirm": True})
            self.assertEqual(status, 409, body)
            self.assertIn("PHD2", body["error"]["message"])

    def test_refused_while_phd2_has_lost_its_star(self):
        # LostLock: PHD2 looks for the star and resumes its pulses by itself, so it is guiding
        self.install_ekos()
        with self.server() as server:
            phd2 = {"running": True}
            server.app.status_provider("phd2", lambda: phd2)
            job = self._solved(server)
            for state in ("LostLock", "lostlock", " LOSTLOCK "):
                with self.subTest(state=state):
                    phd2["state"] = state
                    status, body = server.post_json("/api/mount/sync",
                                                    {"job_id": job.id, "confirm": True})
                    self.assertEqual(status, 409, body)
                    self.assertEqual(body["error"]["code"], "busy")
                    self.assertEqual(body["error"]["message"],
                                     "PHD2 is guiding: stop guiding first")
            self.assertIsNone(server.app.state.get(adp_whereami.STATE_SYNC))

    def test_refused_while_moving(self):
        self.install_ekos()
        with self.server() as server:
            job = self._solved(server)
            server.app.locks.acquire("motion", "slew test")
            self.addCleanup(server.app.locks.release, "motion", "slew test")
            status, body = server.post_json("/api/mount/sync",
                                            {"job_id": job.id, "confirm": True})
            self.assertEqual(status, 409, body)
            self.assertEqual(body["error"]["code"], "busy")

    def test_refused_during_an_ekos_sequence(self):
        self.install_ekos()
        with self.server() as server:
            server.app.status_provider("ekos", lambda: {"running": True,
                                                        "capture": {"state": "running"}})
            job = self._solved(server)
            status, body = server.post_json("/api/mount/sync",
                                            {"job_id": job.id, "confirm": True})
            self.assertEqual(status, 409, body)
            self.assertIn("Ekos sequence", body["error"]["message"])

    def test_stale_solve_is_refused(self):
        original = adp_whereami.SYNC_MAX_SOLVE_AGE_S
        adp_whereami.SYNC_MAX_SOLVE_AGE_S = 0.0
        self.addCleanup(setattr, adp_whereami, "SYNC_MAX_SOLVE_AGE_S", original)
        self.install_ekos()
        with self.server() as server:
            job = self._solved(server)
            status, body = server.post_json("/api/mount/sync",
                                            {"job_id": job.id, "confirm": True})
            self.assertEqual(status, 409, body)
            self.assertEqual(body["error"]["code"], "stale_solve")

    def test_unsolved_and_unknown_jobs(self):
        self.install_ekos()
        with self.server() as server:
            self.set_config(refuse=True)
            self.set_target_at_truth(server)
            status, body = server.post_json("/api/whereami",
                                            {"hint": "auto", "frame": str(self.frame())})
            refused = self.wait_job(server, body["job_id"], timeout=20.0)
            self.assertEqual(refused.state, "refused")
            status, body = server.post_json("/api/mount/sync",
                                            {"job_id": refused.id, "confirm": True})
            self.assertEqual(status, 409, body)
            self.assertEqual(body["error"]["code"], "no_solve")
            status, body = server.post_json("/api/mount/sync",
                                            {"job_id": "nope", "confirm": True})
            self.assertEqual(status, 404, body)
            status, body = server.post_json("/api/mount/sync",
                                            {"job_id": refused.id, "confirm": False})
            self.assertEqual(status, 400, body)
            self.assertEqual(body["error"]["code"], "confirm_required")

    def test_without_the_ekos_module_it_is_503(self):
        # adp_ekos is absent (the base setUp leaves it as None): the MCP call cannot happen.
        with self.server() as server:
            self.set_target_at_truth(server)
            job = self.solve(server)
            status, body = server.post_json("/api/mount/sync",
                                            {"job_id": job.id, "confirm": True})
            self.assertEqual(status, 503, body)
            self.assertEqual(body["error"]["code"], "mcp_unavailable")


class TargetTests(WhereamiBase):
    def test_resolves_names_to_coordinates_and_clears(self):
        with self.server() as server:
            status, body = server.post_json("/api/whereami/target", {"name": "M31"})
            self.assertEqual(status, 200, body)
            self.assertEqual(body["target"]["name"], "M31")
            self.assertAlmostEqual(body["target"]["ra_h"], 0.712319, places=5)
            self.assertIsNotNone(body["target"]["set_at"])
            self.assertEqual(body["target"]["boot_id"], support.TEST_BOOT_ID)
            self.assertEqual(server.app.state.get(adp_whereami.STATE_TARGET)["source"], "app")
            _, status_body = server.get_json("/api/status")
            self.assertEqual(status_body["whereami"]["target_source"], "user")
            status, body = server.post_json("/api/whereami/target",
                                            {"name": "Polaris area", "ra_h": 2.53, "dec_deg": 89.26})
            self.assertEqual(status, 200, body)
            self.assertAlmostEqual(body["target"]["dec_deg"], 89.26, places=4)
            status, body = server.post_json("/api/whereami/target", {"clear": True})
            self.assertEqual(status, 200, body)
            self.assertIsNone(body["target"])
            self.assertIsNone(server.app.state.get(adp_whereami.STATE_TARGET))
            _, status_body = server.get_json("/api/status")
            self.assertIsNone(status_body["whereami"]["target_source"])

    def test_unresolvable_and_bad_targets(self):
        with self.server() as server:
            status, body = server.post_json("/api/whereami/target", {"name": "Zzzzyx 9"})
            self.assertEqual(status, 422, body)
            self.assertEqual(body["error"]["code"], "cannot_resolve")
            status, body = server.post_json("/api/whereami/target", {})
            self.assertEqual(status, 400, body)
            status, body = server.post_json("/api/whereami/target",
                                            {"ra_h": 25.0, "dec_deg": 10.0})
            self.assertEqual(status, 400, body)


class SequenceTargetTests(WhereamiBase):
    """3.5: a sequence start adopts the framing target under the spec's rule."""

    def test_sets_when_nothing_was_set_this_boot(self):
        with self.server() as server:
            app = server.app
            target = adp_whereami.apply_sequence_target(app, "M42")
            self.assertEqual(target["name"], "M42")
            record = app.state.get(adp_whereami.STATE_TARGET)
            self.assertEqual(record["source"], "sequence")
            self.assertEqual(record["boot_id"], support.TEST_BOOT_ID)
            _, body = server.get_json("/api/status")
            self.assertEqual(body["whereami"]["target_source"], "sequence")
            self.assertEqual(body["whereami"]["target"]["name"], "M42")

    def test_keeps_a_target_newer_than_the_travel_reset(self):
        with self.server() as server:
            app = server.app
            app.travel.reset()                      # the START tap first...
            self.set_target(server, "M57")          # ...then the user's target: newer than it
            target = adp_whereami.apply_sequence_target(app, "M42")
            self.assertEqual(target["name"], "M57")     # kept: the phone offers "Use M42"
            self.assertEqual(app.state.get(adp_whereami.STATE_TARGET)["source"], "app")

    def test_replaces_a_target_older_than_the_travel_reset(self):
        with self.server() as server:
            app = server.app
            self.set_target(server, "M57")
            app.travel.reset()                      # the Dob was rewound after the target
            target = adp_whereami.apply_sequence_target(app, "M42")
            self.assertEqual(target["name"], "M42")
            self.assertEqual(app.state.get(adp_whereami.STATE_TARGET)["source"], "sequence")

    def test_replaces_a_target_from_a_previous_boot(self):
        with self.server() as server:
            app = server.app
            self.set_target(server, "M57")
            record = app.state.get(adp_whereami.STATE_TARGET)
            record["boot_id"] = "another-boot"
            app.state.set(adp_whereami.STATE_TARGET, record)
            target = adp_whereami.apply_sequence_target(app, "M42")
            self.assertEqual(target["name"], "M42")
            self.assertEqual(app.state.get(adp_whereami.STATE_TARGET)["boot_id"],
                             support.TEST_BOOT_ID)

    def test_resolves_through_the_mcp_catalog_first(self):
        with self.server() as server:
            ekos = self.install_ekos()
            ekos.mcp["catalog_search"] = {"results": [{"name": "M42 (catalog)",
                                                       "ra_h": 5.588, "dec_deg": -5.391}]}
            target = adp_whereami.apply_sequence_target(server.app, "M42")
            self.assertEqual(target["name"], "M42 (catalog)")     # the MCP answer, not offline
            self.assertAlmostEqual(target["ra_h"], 5.588, places=3)
            self.assertEqual([call["tool"] for call in ekos.calls], ["catalog_search"])
            self.assertEqual(server.app.state.get(adp_whereami.STATE_TARGET)["source"], "sequence")

    def test_an_unresolvable_name_changes_nothing(self):
        with self.server() as server:
            app = server.app
            self.assertIsNone(adp_whereami.apply_sequence_target(app, "Zzzzyx 9"))
            self.assertIsNone(adp_whereami.apply_sequence_target(app, ""))
            self.assertIsNone(app.state.get(adp_whereami.STATE_TARGET))


class DriverTests(WhereamiBase):
    def test_driver_reports_a_missing_frame_and_writes_a_result(self):
        plan = {"tool": str(self.tools["whereami"]), "name_check": "astrodmx",
                "frame_source": "path", "frame": {"path": str(self.tmp / "missing.fits")},
                "capture": None, "reuse": None, "wait_s": 0.0,
                "attempts": [{"source": "manual", "hint_ra_h": 5.0, "hint_dec_deg": 45.0,
                              "radius_deg": 10.0}],
                "label_prefix": "wt", "attempt_timeout_s": 30}
        plan_path = self.tmp / "plan.json"
        plan_path.write_text(json.dumps(plan), encoding="utf-8")
        cwd = Path.cwd()
        self.addCleanup(os.chdir, cwd)
        os.chdir(self.tmp)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(adp_whereami.run_driver(plan_path), 1)
        result = json.loads((self.tmp / adp_whereami.RESULT_NAME).read_text(encoding="utf-8"))
        self.assertEqual(result["status"], "error")
        self.assertIn("no such frame", result["reason"])
