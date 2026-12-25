"""Behavioral regressions for the supported future-session workflow.

Run directly in the pinned NumPy/Pillow environment. Every image and output lives
in a TemporaryDirectory; archived observations are never used as writable fixtures.
"""
from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import numpy as np

from tracking_capture import capture_manifest, measure_capture
from tracking_inference import summarize_run, summarize_sources, project_pair, target_status
from tracking_session import load_session, run_session, comparison_reason


def fits_frame(path, image, date_obs, exposure=.05):
    def card(key, value):
        if isinstance(value, str):
            field = ("'" + value + "'").ljust(20)
        elif isinstance(value, bool):
            field = ("T" if value else "F").rjust(20)
        else:
            field = str(value).rjust(20)
        return f"{key:<8}= {field}".ljust(80).encode("ascii")
    fields = [("SIMPLE", True), ("BITPIX", 16), ("NAXIS", 2),
              ("NAXIS1", image.shape[1]), ("NAXIS2", image.shape[0]),
              ("BSCALE", 1), ("BZERO", 32768), ("DATE-OBS", date_obs),
              ("EXPTIME", exposure), ("GAIN", 100), ("XBINNING", 1),
              ("YBINNING", 1), ("BAYERPAT", "GRBG"), ("ROWORDER", "TOP-DOWN")]
    header = b"".join(card(k, v) for k, v in fields) + b"END".ljust(80)
    header = header.ljust(((len(header) + 2879) // 2880) * 2880, b" ")
    pixels = (np.clip(np.rint(image), 0, 65535).astype(np.int32) - 32768).astype(">i2").tobytes()
    pixels += b"\0" * ((-len(pixels)) % 2880)
    path.write_bytes(header + pixels)


def make_capture(root, name, velocity, count=33, *, timezone_hours=0, exposure=.05, source_loss=False,
                 extra_stars=(), nearby_replacement=False, jump_px=0):
    directory = root / name
    directory.mkdir()
    y, x = np.mgrid[:384, :512]
    rng = np.random.default_rng(731)
    start = datetime(2027, 2, 3, 22, 0, tzinfo=timezone(timedelta(hours=timezone_hours)))
    for i in range(count):
        xc, yc = 200 + velocity[0] * i, 220 + velocity[1] * i
        if i >= 16:
            xc += jump_px
        image = 3200 + rng.normal(0, 8, x.shape)
        if not source_loss or i < 12:
            image += 35000 * np.exp(-((x - xc)**2 + (y - yc)**2) / (2 * 4**2))
        # A distant brighter star must never substitute for the seeded source.
        image += 42000 * np.exp(-((x - 430)**2 + (y - 100)**2) / (2 * 4**2))
        for sx, sy, vx, vy in extra_stars:
            image += 28000 * np.exp(-((x - sx - vx * i)**2 + (y - sy - vy * i)**2) / (2 * 4**2))
        if nearby_replacement and i >= 12:
            image += 35000 * np.exp(-((x - xc - 35)**2 + (y - yc)**2) / (2 * 4**2))
        fits_frame(directory / f"frame__{i + 1:06d}__data.fits", image,
                   (start + timedelta(seconds=i)).isoformat(), exposure)
    (directory / "capture_log.txt").write_text(
        f"AstroDMx Capture Log\nApplication = AstroDMx Capture\nFrames Captured = {count}\nCapture Started = 2027/02/03 at 22:00:00\n"
        f"Capture Ended = 2027/02/03 at 22:00:{count - 1:02d}\nExposure = {exposure} s\n"
        "Gain = 100\nFlip Position = NOT ACTIVE\n")
    return directory


def run_spec(name, state):
    return dict(id=name, path=name, state=state, state_source="Recorded switch state",
                epoch="fixed_setup", completed=True, seed_xy=[200, 220],
                source_radius_px=12, search_radius_px=60,
                operating_state=dict(drive_voltage_V=3.2, alignment_mark="A", travel_start_mark="centre"),
                provenance={})


class SessionBehavior(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def config(self, runs, **extra):
        cfg = dict(schema_version=1, session_id="new_field_next_year", runs=runs,
                   settings=dict(samples_per_window=16, max_samples=64))
        cfg.update(extra)
        path = self.root / "session.json"
        path.write_text(json.dumps(cfg))
        return path

    def test_new_field_pair_and_repeat_end_to_end(self):
        for name, velocity in (("off", (.2, -2)), ("on", (.1, -.2)), ("repeat", (.1, -.2))):
            make_capture(self.root, name, velocity)
        runs = [run_spec("off", "OFF"), run_spec("on", "ON"), run_spec("repeat", "ON")]
        cfg = self.config(runs, pairs=[dict(on="on", off="off", compatible=True,
                                          basis="Same source, camera, optics and alignment; local OFF")],
                          repeats=[dict(a="on", b="repeat", compatible=True,
                                        basis="Same marked interval and field at unchanged setting")])
        result = run_session(cfg, self.root / "analysis")
        fit = result["runs"]["on"]["summary"]["primary_fit"]
        self.assertAlmostEqual(fit["vx_px_s"], .1, delta=.025)
        self.assertAlmostEqual(fit["vy_px_s"], -.2, delta=.025)
        self.assertAlmostEqual(fit["span_s"], 32., delta=1e-6)
        self.assertTrue(result["runs"]["on"]["summary"]["target"]["meets_point"])
        self.assertIsNone(result["runs"]["on"]["summary"]["target"]["strong_pass"])
        self.assertEqual(result["pairs"][0]["status"], "conditional")
        projection = result["pairs"][0]["projection"]
        self.assertAlmostEqual(projection["f_opt"], 3.62 / 3.25, delta=.025)
        self.assertAlmostEqual(projection["orthogonality"], 0, delta=1e-9)
        self.assertEqual(result["repeats"][0]["status"], "descriptive")
        original = (self.root / "analysis" / "results.json").read_bytes()
        with self.assertRaisesRegex(ValueError, "already exists"):
            run_session(cfg, self.root / "analysis")
        self.assertEqual((self.root / "analysis" / "results.json").read_bytes(), original)

    def test_quick_config_derives_sample_cap_and_records_derivation(self):
        make_capture(self.root, "on", (.1, -.2))
        raw = dict(schema_version=1, session_id="derived_cap", runs=[run_spec("on", "ON")])
        path = self.root / "derived.json"
        path.write_text(json.dumps(raw))
        loaded = load_session(path)
        self.assertEqual(loaded["budget"]["max_frames"], 256)
        self.assertEqual(loaded["settings"]["max_samples"], 256)
        self.assertTrue(loaded["execution_policy"]["sample_cap_derived"])
        self.assertIn("derived", loaded["execution_policy"]["sample_cap_basis"])
        path.write_text(json.dumps(dict(raw, settings={"max_samples": 32})))
        explicit = load_session(path)
        self.assertEqual(explicit["settings"]["max_samples"], 32)
        self.assertFalse(explicit["execution_policy"]["sample_cap_derived"])

    def test_cancelled_session_preserves_rows_without_success_or_raw_mutation(self):
        capture = make_capture(self.root, "cancel", (.1, -.2))
        raw = capture / "frame__000001__data.fits"
        original = raw.read_bytes()
        cfg = self.config([run_spec("cancel", "ON")])
        destination = self.root / "cancelled"

        def cancelled():
            rows = destination / "execution" / "rows.ndjson"
            return rows.exists() and rows.stat().st_size > 0

        with self.assertRaisesRegex(ValueError, "Partial evidence preserved"):
            run_session(cfg, destination, cancelled=cancelled)
        result = json.loads((destination / "results.json").read_text())
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["recommendations"]["next_action"]["kind"], "review_partial_evidence")
        rows = [json.loads(line) for line in (destination / "execution" / "rows.ndjson").read_text().splitlines()]
        self.assertEqual(rows[0]["run_id"], "cancel")
        self.assertAlmostEqual(rows[0]["rows"]["primary"]["x"], 200, delta=.05)
        self.assertAlmostEqual(rows[0]["rows"]["primary"]["y"], 220, delta=.05)
        self.assertEqual(raw.read_bytes(), original)

    def test_deep_budget_refuses_incomplete_dense_coverage(self):
        make_capture(self.root, "dense", (.1, -.2))
        cfg = self.config([run_spec("dense", "ON")], mode="DEEP", budget={"max_frames": 16},
                          settings={"max_samples": 16})
        destination = self.root / "too_small"
        with self.assertRaises(ValueError):
            run_session(cfg, destination)
        result = json.loads((destination / "results.json").read_text())
        self.assertEqual(result["status"], "partial")
        self.assertNotIn("dense", result["runs"])

    def test_small_dense_cap_admits_all_frames_without_sampling_minimum(self):
        make_capture(self.root, "dense", (.1, -.2), count=12)
        cfg = self.config([run_spec("dense", "ON")], mode="DEEP", budget={"max_frames": 16},
                          settings={"max_samples": 16})
        result = run_session(cfg, self.root / "small_dense")
        self.assertEqual(result["status"], "complete")
        measured = result["runs"]["dense"]
        self.assertEqual([r["frame_index"] for r in measured["measurement"]["samples"]], list(range(12)))
        self.assertAlmostEqual(measured["summary"]["primary_fit"]["vy_px_s"], -.2, delta=.025)

    def test_finalization_cancellation_exports_completed_measurements_as_partial(self):
        from tracking_execution import ExecutionMonitor
        make_capture(self.root, "late_cancel", (.1, -.2), count=12)
        cfg = self.config([run_spec("late_cancel", "ON")])
        destination = self.root / "late_partial"
        cancel = False
        original_finish = ExecutionMonitor.finish

        def finish(monitor, status="complete", error=None):
            nonlocal cancel
            if status == "complete":
                cancel = True
            return original_finish(monitor, status, error)

        with patch.object(ExecutionMonitor, "finish", finish):
            with self.assertRaisesRegex(ValueError, "Partial evidence preserved"):
                run_session(cfg, destination, cancelled=lambda: cancel)
        result = json.loads((destination / "results.json").read_text())
        self.assertEqual(result["status"], "partial")
        self.assertAlmostEqual(result["runs"]["late_cancel"]["summary"]["primary_fit"]["vy_px_s"], -.2, delta=.025)
        self.assertEqual(result["recommendations"]["next_action"]["kind"], "review_partial_evidence")

    def test_audit_export_failure_cannot_publish_complete_delivery(self):
        make_capture(self.root, "export_failure", (.1, -.2), count=12)
        cfg = self.config([run_spec("export_failure", "ON")])
        destination = self.root / "failed_delivery"
        with patch("tracking_session.export_llm_audit", side_effect=OSError("injected storage failure")):
            with self.assertRaisesRegex(ValueError, "Evidence delivery failed"):
                run_session(cfg, destination)
        result = json.loads((destination / "results.json").read_text())
        self.assertEqual(result["status"], "partial")
        self.assertEqual(json.loads((destination / "execution" / "status.json").read_text())["status"], "partial")
        self.assertFalse((destination / "completion.json").exists())
        self.assertAlmostEqual(result["runs"]["export_failure"]["summary"]["primary_fit"]["vy_px_s"], -.2, delta=.025)

    def test_preentry_cancellation_creates_no_output_or_raw_change(self):
        capture = make_capture(self.root, "not_started", (.1, -.2), count=12)
        raw = capture / "frame__000001__data.fits"
        before = raw.read_bytes()
        cfg = self.config([run_spec("not_started", "ON")])
        destination = self.root / "not_created"
        with self.assertRaisesRegex(ValueError, "Metadata preflight stopped"):
            run_session(cfg, destination, cancelled=lambda: True)
        self.assertFalse(destination.exists())
        self.assertEqual(raw.read_bytes(), before)

    def test_campaign_does_not_claim_completion_for_unfinished_import(self):
        imported = self.root / "unfinished.json"
        imported.write_text(json.dumps({"status": "preliminary", "runs": {}}))
        cfg = self.config([], mode="CAMPAIGN", campaign_inputs=[str(imported)])
        destination = self.root / "rejected_campaign"
        with self.assertRaisesRegex(ValueError, "completed run evidence"):
            run_session(cfg, destination)
        self.assertEqual(json.loads((destination / "results.json").read_text())["status"], "partial")

    def test_multistar_trace_measures_only_registered_source_exposure_motion(self):
        make_capture(self.root, "trace", (.1, -.2), count=12,
                     extra_stars=((100, 100, .1, -.2),))
        run = run_spec("trace", "ON")
        run.pop("seed_xy")
        run["sources"] = [{"id": "a", "seed_xy": [200, 220]}, {"id": "b", "seed_xy": [100, 100]}]
        start = datetime(2027, 2, 3, 22, 0, tzinfo=timezone.utc).timestamp()
        points = []
        for frame in range(12):
            for relative in np.linspace(frame - 1e-6, frame + .050001, 9):
                points.append({"time": start + relative, "x": 200 + .1 * relative, "y": 220 - .2 * relative})
        run["exposure_trace"] = {
            "source_id": "a", "samples": points, "coordinate_basis": "native_image",
            "instantaneous": True, "independent": True, "calibrated": True,
            "source": "Independent synthetic linear trace", "registration_basis": "Known source a coordinates",
            "max_gap_s": .007}
        cfg = self.config([run], mode="DEEP", budget={"max_frames": 16}, settings={"max_samples": 16})
        result = run_session(cfg, self.root / "trace_output")
        models = result["runs"]["trace"]["models"]
        motion = models["per_source"]["a"]["time_series"]["exposure_motion"]
        self.assertEqual(motion["integration"]["n_integrated"], 12)
        np.testing.assert_allclose(motion["integration"]["exposures"][0]["covariance_px2"],
                                   np.outer([.1, -.2], [.1, -.2]) * .05**2 / 12, atol=1e-8)
        self.assertEqual(motion["total_blur_status"], "unavailable")
        self.assertEqual(models["per_source"]["b"]["time_series"]["exposure_motion"]["integration"]["status"],
                         "unavailable")

    def test_utc_midpoint_and_sidecar_filter(self):
        capture = make_capture(self.root, "utc", (0, -.1), count=12, timezone_hours=2, exposure=.4)
        (capture / "._frame__000001__data.fits").write_bytes(b"not a FITS file")
        (capture / "._capture_log.txt").write_bytes(b"not a log")
        manifest = capture_manifest(capture)
        self.assertEqual(len(manifest["frames"]), 12)
        expected = datetime(2027, 2, 3, 20, 0, tzinfo=timezone.utc).timestamp() + .2
        self.assertAlmostEqual(manifest["frames"][0]["time"], expected, places=6)

    def test_incomplete_capture_and_unsafe_output_rejected(self):
        capture = make_capture(self.root, "incomplete", (0, -.1), count=12)
        (capture / "frame__000012__data.fits").unlink()
        with self.assertRaises(ValueError):
            capture_manifest(capture)
        complete = make_capture(self.root, "complete", (0, -.1), count=12)
        cfg = self.config([run_spec("complete", "ON")])
        with self.assertRaisesRegex(ValueError, "separate"):
            run_session(cfg, complete / "analysis")
        self.assertFalse((complete / "analysis").exists())
        link, target = self.root / "existing_link", self.root / "uncreated_target"
        link.symlink_to(target, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "already exists"):
            run_session(cfg, link)
        self.assertTrue(link.is_symlink())
        self.assertFalse(target.exists())

    def test_sampling_cap_refuses_to_drop_later_windows(self):
        capture = make_capture(self.root, "long", (.1, -.2))
        with self.assertRaisesRegex(ValueError, "max_samples"):
            measure_capture(capture_manifest(capture), run_spec("long", "ON"),
                            dict(samples_per_window=16, window_s=10, max_samples=16))

    def test_run_name_cannot_overwrite_session_manifest(self):
        make_capture(self.root, "session", (.1, -.2), count=12)
        cfg = self.config([run_spec("session", "ON")])
        result = run_session(cfg, self.root / "output")
        saved = json.loads((self.root / "output" / "session.json").read_text())
        self.assertEqual(saved["session_id"], result["session_id"])
        self.assertEqual(saved["runs"][0]["id"], "session")
        run = json.loads((self.root / "output" / "runs" / "session" / "run.json").read_text())
        self.assertAlmostEqual(run["summary"]["primary_fit"]["vy_px_s"], -.2, delta=.025)

    def test_case_colliding_run_identifiers_rejected(self):
        make_capture(self.root, "one", (0, -.1), count=12)
        make_capture(self.root, "two", (0, -.1), count=12)
        runs = [run_spec("one", "ON"), run_spec("two", "ON")]
        runs[0]["id"], runs[1]["id"] = "A", "a"
        with self.assertRaisesRegex(ValueError, "unique"):
            load_session(self.config(runs))

    def test_unknown_state_and_cross_epoch_do_not_produce_speed_inference(self):
        make_capture(self.root, "on", (.1, -.2), count=12)
        make_capture(self.root, "off", (.2, -2), count=12)
        runs = [run_spec("on", "ON"), run_spec("off", "OFF")]
        runs[1]["epoch"] = "after_reset_and_camera_change"
        cfg = self.config(runs, pairs=[dict(on="on", off="off", compatible=True, basis="Claimed compatible")])
        result = run_session(cfg, self.root / "analysis")
        self.assertEqual(result["pairs"][0]["status"], "withheld")
        self.assertNotIn("projection", result["pairs"][0])
        runs[1]["state"] = "guess"
        cfg = self.config(runs)
        with self.assertRaisesRegex(ValueError, "state must"):
            load_session(cfg)
        runs[1]["state"] = "OFF"
        runs[1]["epoch"] = runs[0]["epoch"]
        runs[0]["context"] = {"camera_id": "camera_A"}
        runs[1]["context"] = {"camera_id": "camera_B"}
        cfg = self.config(runs, pairs=[dict(on="on", off="off", compatible=True,
                                           basis="Observer assertion contradicted by camera record")])
        result = run_session(cfg, self.root / "changed_camera")
        self.assertEqual(result["pairs"][0]["status"], "withheld")
        self.assertNotIn("projection", result["pairs"][0])
        left, right = result["runs"]["on"], result["runs"]["off"]
        left["config"]["context"] = {"field_id": "field_A"}
        right["config"]["context"] = {"field_id": "field_B"}
        assertion = {"compatible": True, "basis": "Contradicted field identity"}
        self.assertIsNotNone(comparison_reason(assertion, left, right))
        right["config"]["state"] = "ON"
        self.assertIsNotNone(comparison_reason(assertion, left, right, repeat=True))
        right["config"]["context"]["field_id"] = "field_A"
        self.assertIsNone(comparison_reason(assertion, left, right, repeat=True))

    def test_measured_jump_is_not_a_steady_speed_correction(self):
        make_capture(self.root, "jump", (.1, -.2), jump_px=20)
        make_capture(self.root, "off", (.2, -2))
        runs = [run_spec("jump", "ON"), run_spec("off", "OFF")]
        runs[0]["source_radius_px"] = 40
        cfg = self.config(runs, pairs=[dict(on="jump", off="off", compatible=True,
                                          basis="Same field with recorded motion disturbance")])
        result = run_session(cfg, self.root / "jump_output")
        self.assertTrue(result["runs"]["jump"]["summary"]["quality"]["local_shift_indices"])
        self.assertEqual(result["pairs"][0]["status"], "withheld")
        self.assertNotIn("projection", result["pairs"][0])

    def test_source_loss_does_not_switch_to_brighter_distant_star(self):
        capture = make_capture(self.root, "lost", (0, -.2), source_loss=True)
        manifest = capture_manifest(capture)
        result = measure_capture(manifest, run_spec("lost", "ON"),
                                 dict(samples_per_window=16, window_s=30, max_samples=64))
        good = [r for r in result["samples"] if r["usable"]]
        self.assertTrue(good)
        self.assertTrue(all(abs(r["x"] - 200) < 10 for r in good))
        self.assertTrue(any(not r["usable"] for r in result["samples"]))

    def test_source_loss_does_not_adopt_nearby_matching_brightness(self):
        capture = make_capture(self.root, "nearby", (0, -.2), source_loss=True,
                               nearby_replacement=True)
        measured = measure_capture(capture_manifest(capture), run_spec("nearby", "ON"),
                                   dict(samples_per_window=16, window_s=30, max_samples=64))
        good = [r for r in measured["samples"] if r["usable"]]
        self.assertTrue(good)
        self.assertTrue(all(abs(r["x"] - 200) < 10 for r in good))
        lost = [r for r in measured["samples"] if r["frame_index"] >= 12]
        self.assertTrue(lost)
        self.assertTrue(all(not r["usable"] for r in lost))

    def test_multi_star_motion_preserves_individual_trajectories(self):
        make_capture(self.root, "field", (.1, -.2), extra_stars=[(100, 100, .1, -.2)])
        spec = run_spec("field", "ON")
        del spec["seed_xy"]
        spec["sources"] = [dict(id="primary", seed_xy=[200, 220]),
                           dict(id="secondary", seed_xy=[100, 100])]
        result = run_session(self.config([spec]), self.root / "multi")
        run = result["runs"]["field"]
        self.assertEqual(set(run["measurement"]["source_samples"]), {"primary", "secondary"})
        for summary in [run["summary"], *run["summary"]["per_source"].values()]:
            fit = summary["primary_fit"]
            self.assertAlmostEqual(fit["vx_px_s"], .1, delta=.025)
            self.assertAlmostEqual(fit["vy_px_s"], -.2, delta=.025)

    def test_multi_star_loss_does_not_continue_as_single_star(self):
        capture = make_capture(self.root, "field_loss", (.1, -.2), source_loss=True,
                               extra_stars=[(100, 100, .1, -.2)])
        spec = run_spec("field_loss", "ON")
        del spec["seed_xy"]
        spec["sources"] = [dict(id="primary", seed_xy=[200, 220]),
                           dict(id="secondary", seed_xy=[100, 100])]
        measured = measure_capture(capture_manifest(capture), spec,
                                   dict(samples_per_window=16, window_s=30, max_samples=64))
        summary = summarize_sources(measured["source_samples"])
        aggregate = summary["aggregate_samples"]
        self.assertTrue(any(r["usable"] for r in aggregate))
        self.assertTrue(any(not r["usable"] for r in aggregate))
        good_times = [r["time"] for r in aggregate if r["usable"]]
        self.assertLess(max(good_times) - min(good_times), 12)
        self.assertFalse(summary["multi_star"]["projection_eligible"])

    def test_different_platforms_are_not_a_shared_speed_response(self):
        make_capture(self.root, "circular", (.1, -.2), count=12)
        make_capture(self.root, "vns", (.2, -2), count=12)
        runs = [run_spec("circular", "ON"), run_spec("vns", "OFF")]
        for run in runs:
            run["platform_id"] = run["id"]
        platforms = {name: dict(design=design, source="Observer measurement sheet",
                                parameters=[dict(name="roller_radius", value=value, unit=unit,
                                                 basis="measured", source="Calliper")])
                     for name, design, value, unit in (("circular", "circular-sector", 8., "mm"),
                                                       ("vns", "VNS", .25, "inch"))}
        cfg = self.config(runs, platforms=platforms,
                          pairs=[dict(on="circular", off="vns", compatible=True,
                                      basis="Same image basis but different physical platforms")])
        result = run_session(cfg, self.root / "different_platforms")
        self.assertEqual(result["pairs"][0]["status"], "withheld")
        self.assertIn("Different platforms", result["pairs"][0]["reason"])
        self.assertEqual(result["platforms"]["vns"]["parameters"][0]["unit"], "inch")


class InferenceBoundaries(unittest.TestCase):
    def test_opposed_stars_do_not_hide_behind_zero_mean(self):
        stars = {
            sid: [dict(time=float(t), x=offset + velocity * t, y=50., usable=True, path=str(t))
                  for t in range(33)]
            for sid, offset, velocity in (("left", 100., 1.), ("right", 500., -1.))
        }
        summary = summarize_sources(stars)
        self.assertAlmostEqual(summary["primary_fit"]["vx_px_s"], 0., delta=1e-12)
        self.assertFalse(summary["multi_star"]["projection_eligible"])
        self.assertGreaterEqual(summary["multi_star"]["max_velocity_difference_px_s"], 2.)
        self.assertFalse(summary["target"]["meets_point"])
        self.assertTrue(summary["target"]["common_translation_point_pass"])

    def test_crossing_ci_is_not_a_clear_miss(self):
        status = target_status(.6, 0, dict(ci_x=[-.8, .9], ci_y=[-.1, .1]))
        self.assertFalse(status["clear_miss"])
        self.assertFalse(status["meets_point"])

    def test_nonfinite_and_exact_threshold_are_not_passes(self):
        self.assertFalse(target_status(.5, 0)["meets_point"])
        self.assertIsNone(target_status(float("nan"), 0)["meets_point"])

    def test_windows_use_actual_span_and_do_not_double_count_boundary(self):
        samples = [dict(time=float(t), x=.1 * t, y=.2 * t, usable=True, path=str(t))
                   for t in range(61)]
        summary = summarize_run(samples, dict(window_s=30, min_samples=8,
                                              min_window_span_s=25, target_px_s=.5))
        windows = summary["windows"]
        self.assertEqual(sum(w["n"] for w in windows), 61)
        self.assertEqual([w["n"] for w in windows], [30, 31])
        short = summarize_run(samples[:23], dict(window_s=30, min_samples=8,
                                                 min_window_span_s=25, target_px_s=.5))
        self.assertFalse(short["windows"][0]["eligible_duration"])
        self.assertEqual(short["windows"][0]["span_s"], 22)

    def test_degenerate_motor_vector_is_not_a_correction(self):
        same = dict(primary_fit=dict(vx_px_s=1., vy_px_s=-2.))
        result = project_pair(same, same)
        self.assertFalse(result["identifiable_physical_correction"])
        self.assertIsNone(result["f_opt"])

    def test_speed_only_cannot_remove_perpendicular_component(self):
        on = dict(primary_fit=dict(vx_px_s=2., vy_px_s=-1.))
        off = dict(primary_fit=dict(vx_px_s=2., vy_px_s=-10.))
        result = project_pair(on, off)
        self.assertAlmostEqual(result["f_opt"], 10 / 9)
        np.testing.assert_allclose(result["R_opt"], [2, 0], atol=1e-12)
        self.assertIsNone(result["both_axis_feasible_multiplier"])


if __name__ == "__main__":
    unittest.main()
