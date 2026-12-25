"""Numerical photon-injection/recovery checks for the shared tracking models.

All FITS live in TemporaryDirectory, with explicit seeds and finite acquisition
budgets. Coverage below is a small deterministic regression ensemble, not a
claim to have certified a general 95% frequentist coverage rate. No archived
pixels, report artifacts, controller settings, or hardware are modified.
"""
from __future__ import annotations

import hashlib
import json
import math
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

import numpy as np

from tracking_capture import capture_manifest, measure_capture
from tracking_field import analyse_field
from tracking_inference import summarize_run, summarize_sources
from tracking_psf import fit_psf
from tracking_synthetic import create_capture, MAX_FRAMES
from tracking_timeseries import analyse_timeseries, integrate_exposure_trace
from tracking_uncertainty import estimate_motion, project_uncertainty


def settings(count, mode="STANDARD", **extra):
    result = dict(mode=mode, dense=True, samples_per_window=count, max_samples=count,
                  window_s=30., min_samples=8, min_window_span_s=15., target_px_s=.5,
                  source_velocity_tolerance_px_s=.5, centroid_method="moment",
                  max_fit_pairs=32768, bootstrap_replicates=199, seed=1103)
    result.update(extra)
    return result


def read_pixels(frame):
    raw = np.memmap(frame["path"], dtype=">i2", mode="r", offset=frame["header_bytes"],
                    shape=(frame["height"], frame["width"]))
    try:
        return raw.astype(np.float64) * frame["bscale"] + frame["bzero"]
    finally:
        raw._mmap.close()


class PhotonInjection(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def measure(self, fixture, mode="STANDARD", **extra):
        count = len(fixture["truth"]["frames"])
        spec = dict(id=fixture["path"].name, path=str(fixture["path"]),
                    source_radius_px=12., search_radius_px=24.)
        if len(fixture["seeds"]) == 1:
            spec["seed_xy"] = fixture["seeds"][0]["seed_xy"]
        else:
            spec["sources"] = fixture["seeds"]
        return measure_capture(capture_manifest(fixture["path"]), spec,
                               settings(count, mode, **extra))

    def source_rows(self, measured, fixture):
        if "source_samples" in measured:
            return measured["source_samples"]
        return {fixture["seeds"][0]["id"]: measured["samples"]}

    def assert_centroid_errors(self, fixture, measured, *, rms_limit=.06, fraction=.95):
        errors = []
        for sid, rows in self.source_rows(measured, fixture).items():
            truth = {r["path"]: r for r in fixture["truth"]["source_samples"][sid]}
            usable = [r for r in rows if r["usable"]]
            self.assertGreaterEqual(len(usable), fraction * len(rows), sid)
            for row in usable:
                known = truth[row["path"]]
                self.assertTrue(known["visible"])
                errors.append([row["x"] - known["x"], row["y"] - known["y"]])
        self.assertTrue(errors)
        self.assertLess(float(np.sqrt(np.mean(np.array(errors) ** 2))), rms_limit)

    def test_timestamps_acceleration_dropped_frames_and_noise_match_pixels(self):
        times = [0., 1., 2.1, 3.3, 4.4, 5.6, 6.7, 7.9, 9., 10.4, 11.5, 13.]
        exposures = [.2 if index % 2 else .4 for index in range(len(times))]
        options = dict(stars=[dict(id="known", xy=(105.2, 130.7))], times_s=times,
                       exposure_s=exposures, velocity_px_s=(.2, -.1),
                       motion=lambda t: (.02 * t * t, -.01 * t * t),
                       missing_frames=(3, 7), start_utc="2028-02-29T23:17:00+02:00",
                       sky_e_per_s=1600., read_noise_e=7., electrons_per_adu=2., seed=707)
        fixture = create_capture(self.root, "irregular", **options)
        manifest = capture_manifest(fixture["path"])
        self.assertEqual(len(manifest["frames"]), 10)
        self.assertEqual(fixture["truth"]["missing_frame_indices"], [3, 7])
        for frame, known in zip(manifest["frames"], fixture["truth"]["frames"]):
            self.assertAlmostEqual(frame["time"], known["time"], delta=1e-6)
            self.assertAlmostEqual(frame["time"], datetime.fromisoformat(frame["date_obs"]).timestamp()
                                   + frame["exposure"] / 2, delta=1e-6)
            midpoint, duration = known["midpoint_s"], known["exposure"]
            expected = [105.2 + .2 * midpoint + .02 * (midpoint ** 2 + duration ** 2 / 12),
                        130.7 - .1 * midpoint - .01 * (midpoint ** 2 + duration ** 2 / 12)]
            np.testing.assert_allclose(known["sources"]["known"]["photon_mean_xy"], expected, atol=1e-9)
        self.assert_centroid_errors(fixture, self.measure(fixture), rms_limit=.05, fraction=1.)
        # Dropping acquisitions must not perturb retained per-acquisition noise.
        full_options = dict(options, missing_frames=())
        full = create_capture(self.root, "same_seed_full", **full_options)
        full_hashes = {f["acquisition_index"]: hashlib.sha256(Path(f["path"]).read_bytes()).digest()
                       for f in full["truth"]["frames"]}
        for frame in fixture["truth"]["frames"]:
            self.assertEqual(hashlib.sha256(Path(frame["path"]).read_bytes()).digest(),
                             full_hashes[frame["acquisition_index"]])
        image = read_pixels(manifest["frames"][0])
        sky = image[200:246, 200:246]
        expected_mean = 1200 + 1600 * exposures[0] / 2
        expected_variance = (1600 * exposures[0] + 7 ** 2) / 2 ** 2
        self.assertAlmostEqual(float(np.mean(sky)), expected_mean,
                               delta=5 * math.sqrt(expected_variance / sky.size))
        self.assertAlmostEqual(float(np.var(sky, ddof=1)), expected_variance,
                               delta=.18 * expected_variance)
        with self.assertRaises(FileExistsError):
            create_capture(self.root, "irregular", **options)
        with self.assertRaisesRegex(ValueError, "count"):
            create_capture(self.root, "too_many", count=MAX_FRAMES + 1)

    def test_missing_timestamp_is_not_filled_from_simulated_truth(self):
        fixture = create_capture(self.root, "missing_time", count=5,
                                 stars=[dict(id="one", xy=(128, 128))],
                                 missing_timestamps=(2,), seed=708)
        missing = fixture["truth"]["frames"][2]
        self.assertFalse(missing["timestamp_recorded"])
        self.assertIsNone(missing["date_obs"])
        self.assertIsNotNone(missing["simulated_date_obs"])
        self.assertFalse(fixture["truth"]["source_samples"]["one"][2]["usable"])
        before = {frame["path"]: hashlib.sha256(Path(frame["path"]).read_bytes()).digest()
                  for frame in fixture["truth"]["frames"]}
        with self.assertRaisesRegex(ValueError, "DATE-OBS"):
            capture_manifest(fixture["path"])
        for path, checksum in before.items():
            self.assertEqual(hashlib.sha256(Path(path).read_bytes()).digest(), checksum)
        # Parent CLI fixtures serialize this truth unchanged. Callable inputs
        # describe render operations, not unserializable objects in the export.
        self.assertTrue(json.dumps(fixture["truth"], allow_nan=False))

    def test_translation_rotation_with_seeing_clouds_and_correlated_jitter(self):
        fixture = create_capture(self.root, "rigid", count=64, cadence_s=.6, exposure_s=.18,
                                 velocity_px_s=(.18, -.12), rotation_rad_s=.0012,
                                 seeing=lambda t: 1 + .12 * math.sin(t / 4),
                                 correlated_jitter_px=.04, correlation_time_s=1.4,
                                 jitter_px=.008, jitter_xy_correlation=.45,
                                 clouds=lambda t: 1 - .2 * math.exp(-((t - 16) / 5) ** 2), seed=110)
        measured = self.measure(fixture)
        self.assert_centroid_errors(fixture, measured, rms_limit=.045, fraction=1.)
        rows = measured["source_samples"]
        model = analyse_field(rows, settings(64))
        self.assertEqual(model["status"], "available")
        self.assertTrue(model["geometry"]["rotation_identifiable"])
        self.assertAlmostEqual(model["fit"]["vx_px_s"], .18, delta=.008)
        self.assertAlmostEqual(model["fit"]["vy_px_s"], -.12, delta=.008)
        self.assertAlmostEqual(model["fit"]["omega_rad_s"], .0012, delta=3e-5)
        self.assertEqual(set(model["observed_locations"]), set(rows))
        for sid, raw in rows.items():
            self.assertEqual(len(model["per_source"][sid]["trajectory"]), len(raw))
            known = fixture["truth"]["source_samples"][sid]
            t = np.array([r["t_rel_s"] for r in known])
            expected = np.polyfit(t, np.array([[r["x"], r["y"]] for r in known]), 1)[0]
            fit = model["observed_locations"][sid]["fit"]
            np.testing.assert_allclose([fit["vx_px_s"], fit["vy_px_s"]], expected, atol=.012)
        self.assertIsNone(model["target"]["field_wide_pass"])

    def test_single_and_compact_fields_withhold_unidentifiable_rotation(self):
        fixture = create_capture(self.root, "single", stars=[dict(id="only", xy=(128.2, 126.6))],
                                 count=40, velocity_px_s=(.22, -.16), seed=211)
        measured = self.measure(fixture)
        self.assert_centroid_errors(fixture, measured, fraction=1.)
        model = analyse_field({"only": measured["samples"]}, settings(40))
        self.assertIsNone(model["fit"]["omega_rad_s"])
        self.assertFalse(model["geometry"]["rotation_identifiable"])
        self.assertTrue(all(p["theta_rad"] is None for p in model["poses"]))
        self.assertAlmostEqual(model["fit"]["vx_px_s"], .22, delta=.008)
        # Even perfectly labelled, noiseless close pairs cannot identify the
        # declared field-rotation geometry. This is truth-only, not raw extraction.
        compact = {sid: [dict(row, x=row["x"] + offset, source_id=sid)
                         for row in fixture["truth"]["source_samples"]["only"]]
                   for sid, offset in (("a", 0), ("b", 2.))}
        guarded = analyse_field(compact, settings(40))
        self.assertFalse(guarded["geometry"]["rotation_identifiable"])
        self.assertTrue(all(p["theta_rad"] is None for p in guarded["poses"]))
        if guarded["fit"] is not None:
            self.assertIsNone(guarded["fit"]["omega_rad_s"])

    def test_opposed_sources_cannot_pass_from_cancelling_mean(self):
        fixture = create_capture(self.root, "opposed", count=48, velocity_px_s=(0, 0),
                                 stars=[dict(id="left", xy=(62, 112), velocity_px_s=(.72, 0)),
                                        dict(id="right", xy=(194, 144), velocity_px_s=(-.72, 0))], seed=331)
        measured = self.measure(fixture)
        self.assert_centroid_errors(fixture, measured, fraction=1.)
        summary = summarize_sources(measured["source_samples"], settings(48))
        self.assertTrue(summary["target"]["common_translation_point_pass"])
        self.assertFalse(summary["target"]["meets_point"])
        self.assertFalse(summary["multi_star"]["projection_eligible"])
        self.assertGreater(summary["multi_star"]["max_velocity_difference_px_s"], 1.4)
        model = analyse_field(measured["source_samples"], settings(48))
        self.assertIsNot(model["target"]["meets_point"], True)
        for sid, velocity in (("left", .72), ("right", -.72)):
            fit = model["observed_locations"][sid]["fit"]
            self.assertAlmostEqual(fit["vx_px_s"], velocity, delta=.015)

    def test_saturated_psf_wings_recover_centre_and_blends_fail_adequacy(self):
        fixture = create_capture(self.root, "clipped", count=3, exposure_s=.35,
                                 velocity_px_s=(0, 0), stars=[dict(id="bright", xy=(127.25, 128.65),
                                 flux_e_per_s=18_000_000, axis_ratio=.76, angle_rad=.4)], seed=440)
        manifest = capture_manifest(fixture["path"])
        image = read_pixels(manifest["frames"][0])
        cut = image[103:155, 102:154]
        # Plug-in Poisson variance in unsaturated pixels plus known read noise;
        # clipping is a censored lower bound, not an exact core-flux measurement.
        noise = np.sqrt(np.maximum(cut - 1200, 0) + 4 ** 2)
        fit = fit_psf(cut, (127.25, 128.65), saturation_level=65535,
                      noise=noise, origin_xy=(102, 103), aperture_radius=18)
        self.assertGreater(fixture["truth"]["frames"][0]["saturation_pixel_count"], 0)
        self.assertEqual(fit["status"], "available", fit["reason"])
        self.assertGreater(fit["saturated_pixel_count"], 0)
        self.assertIn("saturated_core_censored_not_exact_flux", fit["flags"])
        np.testing.assert_allclose([fit["x"], fit["y"]], [127.25, 128.65], atol=.07)
        self.assertTrue(fit["adequacy"]["wing_geometry_adequate"])
        if fit["centroid_covariance"] is not None:
            covariance = np.asarray(fit["centroid_covariance"])
            self.assertTrue(np.all(np.linalg.eigvalsh(covariance) > 0))
            self.assertLess(float(np.max(np.diag(covariance))), .03)
        else:
            self.assertNotEqual(fit["covariance_status"], "available")
        wholly_clipped = fit_psf(np.full((52, 52), 65535.), (26, 26),
                                saturation_level=65535, noise=10., aperture_radius=18)
        self.assertEqual(wholly_clipped["status"], "unavailable")
        self.assertIsNone(wholly_clipped["centroid_covariance"])
        blend = create_capture(self.root, "blend", count=3, velocity_px_s=(0, 0),
                               stars=[dict(id="target", xy=(126.3, 128.2))],
                               blends=[dict(id="companion", xy=(134.5, 130.5), flux_e_per_s=1_600_000)], seed=441)
        blended = read_pixels(capture_manifest(blend["path"])["frames"][0])[102:156, 101:155]
        fit = fit_psf(blended, (126.3, 128.2), saturation_level=65535,
                      noise=np.sqrt(np.maximum(blended - 1200, 0) + 16),
                      origin_xy=(101, 102), aperture_radius=20)
        self.assertEqual(fit["status"], "unavailable")
        self.assertTrue(any("blend" in flag or "profile" in flag for flag in fit["flags"]), fit)
        self.assertTrue(blend["truth"]["frames"][0]["sources"]["companion"]["visible"])

    def test_pipeline_psf_comparison_and_chosen_covariance_recover_same_source(self):
        fixture = create_capture(self.root, "methods", count=12, exposure_s=.15,
                                 stars=[dict(id="one", xy=(121.4, 131.8), sigma_px=3.4)],
                                 velocity_px_s=(.18, -.12), pixel_subsamples=4, seed=449)
        comparison = self.measure(fixture, centroid_method="compare")
        self.assert_centroid_errors(fixture, comparison, rms_limit=.07, fraction=1.)
        truth = {r["path"]: r for r in fixture["truth"]["source_samples"]["one"]}
        adequate = 0
        for row in comparison["samples"]:
            self.assertEqual(row["primary_method"], "moment")
            self.assertFalse(row["centroid_covariance_credible"])
            self.assertAlmostEqual(row["x"], row["methods"]["moment"]["x"], delta=1e-12)
            psf = row["methods"]["psf"]
            if psf["status"] == "available":
                adequate += 1
                expected = truth[row["path"]]
                self.assertLess(math.hypot(psf["x"] - expected["x"], psf["y"] - expected["y"]), .08)
        self.assertGreaterEqual(adequate, 10)
        chosen = self.measure(fixture, centroid_method="psf")
        self.assert_centroid_errors(fixture, chosen, rms_limit=.07, fraction=.8)
        for row in chosen["samples"]:
            self.assertEqual(row["primary_method"], "psf")
            if row["usable"]:
                self.assertEqual(row["methods"]["psf"]["status"], "available")
                self.assertAlmostEqual(row["x"], row["methods"]["psf"]["x"], delta=1e-12)
                if row["centroid_covariance_credible"]:
                    self.assertTrue(row["centroid_covariance_source"])
                    self.assertTrue(row["centroid_covariance_assumptions"])
                    self.assertTrue(np.all(np.linalg.eigvalsh(row["centroid_covariance"]) > 0))
            else:
                self.assertIn("psf", row["exclusion_reason"])

    def test_cloud_source_loss_and_nearby_replacement_never_relock(self):
        fixture = create_capture(self.root, "lost", count=44,
                                 stars=[dict(id="primary", xy=(108, 128))],
                                 velocity_px_s=(.08, -.05), source_loss={"primary": 18.},
                                 clouds=lambda t: 1 - .15 * math.exp(-((t - 12) / 4) ** 2),
                                 blends=[dict(id="replacement", xy=(139, 128), visibility=lambda t: float(t >= 18))],
                                 seed=557)
        measured = self.measure(fixture)
        before = [r for r in measured["samples"] if r["time"] < fixture["truth"]["frames"][18]["time"]]
        after = [r for r in measured["samples"] if r["time"] >= fixture["truth"]["frames"][18]["time"]]
        self.assertGreaterEqual(sum(r["usable"] for r in before), 17)
        self.assertTrue(after)
        self.assertTrue(all(not r["usable"] for r in after))
        for row in measured["samples"]:
            if row["usable"]:
                expected = fixture["truth"]["source_samples"]["primary"][row["frame_index"]]
                self.assertLess(math.hypot(row["x"] - expected["x"], row["y"] - expected["y"]), .1)
        self.assertTrue(all(not r["visible"] for r in fixture["truth"]["source_samples"]["primary"][18:]))

    def test_jump_and_changing_drift_recovery_preserve_full_framing(self):
        velocity = (.08, -.04)
        for name, change, jumps, expected_kind in (
                ("jump", None, [(60., (7., -5.))], "jump"),
                ("drift_change", lambda t: (.32 * max(0, t - 60), -.2 * max(0, t - 60)), (), "drift_change")):
            fixture = create_capture(self.root, name, count=120, stars=[dict(id="one", xy=(90, 142))],
                                     exposure_s=.18, velocity_px_s=velocity, motion=change,
                                     jumps=jumps, jitter_px=.005, seed=660)
            measured = self.measure(fixture)
            self.assert_centroid_errors(fixture, measured, rms_limit=.05, fraction=1.)
            rows = measured["samples"]
            model = analyse_timeseries(rows, settings(120, "DEEP"))
            events = [e for e in model["events"] if expected_kind in e["kind"]]
            self.assertEqual(len(events), 1, model["events"])
            event = events[0]
            event_start, event_end = event["time_interval"]
            event_time = fixture["truth"]["frames"][60]["start_time"]
            self.assertLessEqual(event_start - .2, event_time)
            self.assertGreaterEqual(event_end + .2, event_time)
            if expected_kind == "jump":
                np.testing.assert_allclose(event["estimated_jump_px"], [7, -5], atol=.5)
            else:
                np.testing.assert_allclose(event["delta_velocity_px_s"], [.32, -.2], atol=.04)
            segments = [segment for segment in model["segments"] if segment["status"] == "available"]
            self.assertGreaterEqual(len(segments), 2)
            self.assertAlmostEqual(segments[0]["fit"]["vx_px_s"], velocity[0], delta=.02)
            expected_last = velocity[0] + (0 if expected_kind == "jump" else .32)
            self.assertAlmostEqual(segments[-1]["fit"]["vx_px_s"], expected_last, delta=.02)
            accepted = [r for r in rows if r["usable"]]
            self.assertEqual(len(model["trajectory"]), len(accepted))
            self.assertTrue(model["framing"]["complete_accepted_trajectory"])
            self.assertAlmostEqual(model["framing"]["width_px"],
                                   max(r["x"] for r in accepted) - min(r["x"] for r in accepted), delta=1e-9)
            self.assertEqual(set(model["accepted_indices"]), set(range(120)))

    def test_stationary_motion_has_bounded_false_positive_rate(self):
        false_events = 0
        for seed in (771, 772, 773, 774):
            fixture = create_capture(self.root, f"steady_{seed}", count=80,
                                     stars=[dict(id="one", xy=(115, 142))], velocity_px_s=(.09, -.06),
                                     correlated_jitter_px=.035, correlation_time_s=.8, jitter_px=.005,
                                     seeing=lambda t: 1 + .1 * math.sin(t / 5), seed=seed)
            measured = self.measure(fixture)
            self.assert_centroid_errors(fixture, measured, fraction=1.)
            model = analyse_timeseries(measured["samples"], settings(80, "STANDARD"))
            false_events += sum(e["kind"] != "ambiguous" for e in model["events"])
            self.assertEqual(len(model["trajectory"]), 80)
        # Small fixed ensemble catches a pathological over-segmentation policy;
        # it is explicitly not a population-level false-alarm certification.
        self.assertLessEqual(false_events, 1)

    def test_actual_exposure_motion_needs_trace_and_recovers_covariance(self):
        fixture = create_capture(self.root, "exposure", count=20, exposure_s=.6,
                                 stars=[dict(id="one", xy=(100, 145))], velocity_px_s=(1.8, -.7), seed=881)
        measured = self.measure(fixture)
        self.assert_centroid_errors(fixture, measured, fraction=1.)
        trace = fixture["truth"]["exposure_traces"]["one"]
        first = fixture["truth"]["frames"][0]
        exact = integrate_exposure_trace(trace, first["start_time"], first["start_time"] + first["exposure"])
        self.assertEqual(exact["status"], "available")
        expected_covariance = np.outer([1.8, -.7], [1.8, -.7]) * .6 ** 2 / 12
        np.testing.assert_allclose(exact["covariance_px2"], expected_covariance, atol=2e-6)
        np.testing.assert_allclose(exact["mean_position_px"], first["sources"]["one"]["photon_mean_xy"], atol=2e-6)
        with_trace = analyse_timeseries(measured["samples"], settings(20, "DEEP"), exposure_trace=trace)
        integrated = with_trace["exposure_motion"]["integration"]
        self.assertEqual(integrated["status"], "available")
        self.assertEqual(len(integrated["exposures"]), 20)
        np.testing.assert_allclose(integrated["exposures"][0]["covariance_px2"], expected_covariance, atol=2e-6)
        without = analyse_timeseries(measured["samples"], settings(20, "DEEP"))
        self.assertEqual(without["exposure_motion"]["integration"]["status"], "unavailable")
        uncalibrated = dict(trace, calibrated=False)
        self.assertEqual(integrate_exposure_trace(uncalibrated, first["start_time"], first["start_time"] + .6)["status"], "unavailable")
        gapped = dict(trace, samples=[trace["samples"][0], trace["samples"][-1]], max_gap_s=.1)
        self.assertEqual(integrate_exposure_trace(gapped, first["start_time"], first["start_time"] + .6)["status"], "unavailable")
        # Fast symmetric motion can average to a stationary centroid while
        # broadening each exposure. Sparse centroids must not claim zero blur.
        oscillating = create_capture(self.root, "hidden_blur", count=12, exposure_s=1.,
                                     stars=[dict(id="one", xy=(128, 128))], velocity_px_s=(0, 0),
                                     motion=lambda t: (1.5 * math.sin(4 * math.pi * t), 0),
                                     exposure_subsamples=16, seed=882)
        known = oscillating["truth"]["frames"][0]["sources"]["one"]
        self.assertAlmostEqual(known["photon_mean_xy"][0], 128., delta=1e-7)
        self.assertAlmostEqual(known["exposure_motion_covariance_px2"][0][0], 1.125, delta=.02)
        hidden_rows = self.measure(oscillating)["samples"]
        self.assertAlmostEqual(summarize_run(hidden_rows, settings(12))["primary_fit"]["vx_px_s"], 0., delta=.01)
        unsupported = analyse_timeseries(hidden_rows, settings(12, "DEEP"))
        self.assertEqual(unsupported["exposure_motion"]["integration"]["status"], "unavailable")
        hidden_trace = oscillating["truth"]["exposure_traces"]["one"]
        observed = integrate_exposure_trace(hidden_trace, oscillating["truth"]["frames"][0]["start_time"],
                                            oscillating["truth"]["frames"][0]["start_time"] + 1.)
        self.assertEqual(observed["status"], "available")
        self.assertGreater(observed["covariance_px2"][0][0], .8)

    def test_joint_rotation_uncertainty_keeps_common_jitter_not_sqrt_star_count(self):
        fixture = create_capture(self.root, "joint_pose", count=192, exposure_s=.2,
                                 velocity_px_s=(.018, -.012), rotation_rad_s=.0008,
                                 correlated_jitter_px=.14, correlation_time_s=.7,
                                 jitter_xy_correlation=.55, seed=887)
        measured = self.measure(fixture)
        self.assert_centroid_errors(fixture, measured, rms_limit=.05, fraction=1.)
        field = analyse_field(measured["source_samples"], settings(192, "DEEP"))
        self.assertTrue(field["geometry"]["rotation_identifiable"])
        uncertainty = estimate_motion(field["poses"], settings(192, "DEEP", seed=888),
                                      channels=("x", "y", "theta_rad"))
        stat = uncertainty["statistical"]
        self.assertEqual(stat["status"], "available", uncertainty.get("reason"))
        self.assertEqual(stat["channel_names"], ["x", "y", "theta_rad"])
        self.assertEqual(np.asarray(stat["slope_draws"]).shape, (199, 3))
        covariance = np.asarray(stat["slope_covariance"])
        self.assertTrue(np.all(np.linalg.eigvalsh(covariance) > 0))
        np.testing.assert_allclose(stat["estimate"][:2], [.018, -.012], atol=.004)
        self.assertLess(abs(stat["estimate"][2] - .0008),
                        max(1e-6, 4 * math.sqrt(covariance[2, 2])))
        # In this simulation only, remove the *known injected* position-dependent
        # rotation from one measured source. Its remaining common jitter must
        # match the field-origin jitter, not shrink by four independent stars.
        # This truth-based benchmark is not a correction available on real data.
        first_id = fixture["seeds"][0]["id"]
        known_paths = fixture["truth"]["source_samples"]
        corrected = []
        for row in measured["source_samples"][first_id]:
            index = row["frame_index"]
            own = known_paths[first_id][index]
            origin = np.mean([[known_paths[sid][index]["x"], known_paths[sid][index]["y"]]
                              for sid in measured["source_samples"]], axis=0)
            offset = np.array([own["x"], own["y"]]) - origin
            corrected.append(dict(row, x=row["x"] - offset[0], y=row["y"] - offset[1]))
        single = estimate_motion(corrected, settings(192, "DEEP", seed=889))
        self.assertEqual(single["statistical"]["status"], "available", single.get("reason"))
        single_covariance = np.asarray(single["statistical"]["slope_covariance"])
        variance_ratios = np.diag(covariance)[:2] / np.diag(single_covariance)
        self.assertTrue(np.all(variance_ratios > .5), variance_ratios)

    def test_joint_correlated_uncertainty_coverage_and_reference_reuse(self):
        truth_velocity = np.array([.018, -.012])
        covered = 0
        correlations = []
        available = []
        for seed in (7, 19, 41, 67, 101, 131):
            known_velocity = np.array([.12, -.3]) if seed == 131 else truth_velocity
            shape = (256, 256) if seed == 131 else (128, 128)
            initial_xy = (62, 170) if seed == 131 else (62, 66)
            fixture = create_capture(self.root, f"uncertainty_{seed}", count=256, shape=shape,
                                     stars=[dict(id="one", xy=initial_xy)], exposure_s=.2,
                                     velocity_px_s=known_velocity, correlated_jitter_px=.16,
                                     correlation_time_s=1.3, jitter_xy_correlation=.6, seed=seed)
            measured = self.measure(fixture)
            self.assert_centroid_errors(fixture, measured, rms_limit=.05, fraction=1.)
            rows = measured["samples"]
            model = estimate_motion(rows, settings(256, "DEEP", seed=seed + 900))
            statistical = model["statistical"]
            self.assertEqual(statistical["status"], "available", model.get("reason"))
            ci = np.asarray(statistical["ci95"])
            draws = np.asarray(statistical["slope_draws"])
            covariance = np.asarray(statistical["slope_covariance"])
            self.assertEqual(draws.shape, (199, 2))
            self.assertEqual(covariance.shape, (2, 2))
            self.assertTrue(np.all(np.linalg.eigvalsh(covariance) > 0))
            self.assertTrue(np.all(ci[:, 1] > ci[:, 0]))
            covered += int(np.all((known_velocity >= ci[:, 0]) & (known_velocity <= ci[:, 1])))
            correlations.append(float(np.corrcoef(draws.T)[0, 1]))
            fit = summarize_run(rows, settings(256))["primary_fit"]
            np.testing.assert_allclose([fit["vx_px_s"], fit["vy_px_s"]], known_velocity, atol=.004)
            # Moment profile widths are deliberately not labelled credible
            # centroid covariance. WLS must not invent inverse-width weights.
            self.assertEqual(model["wls"]["status"], "unavailable")
            available.append(model)
        self.assertGreaterEqual(covered, 4, "fixed-seed joint XY CI coverage regressed")
        self.assertGreater(float(np.median(correlations)), .25)
        on, second_on, off = available[0], available[1], available[-1]
        on_point = on["statistical"]["estimate"]
        second_point = second_on["statistical"]["estimate"]
        off_point = off["statistical"]["estimate"]
        before = np.asarray(off["statistical"]["slope_draws"]).copy()
        projection_a = project_uncertainty(on, off, on_point, off_point)
        projection_b = project_uncertainty(second_on, off, second_point, off_point)
        self.assertEqual(projection_a["status"], "available")
        self.assertEqual(projection_b["status"], "available")
        known_off = np.array([.12, -.3])
        p = truth_velocity - known_off
        expected_f = -float(known_off @ p) / float(p @ p)
        self.assertAlmostEqual(projection_a["f_point"], expected_f, delta=.007)
        measured_p = np.asarray(on_point) - np.asarray(off_point)
        self.assertAlmostEqual(float(np.asarray(projection_a["residual_point"]) @ measured_p), 0., delta=1e-12)
        self.assertEqual(projection_a["shared_off_draw_group"], projection_b["shared_off_draw_group"])
        self.assertEqual(projection_a["shared_off_draw_indices"], projection_b["shared_off_draw_indices"])
        for projection, source in ((projection_a, on), (projection_b, second_on)):
            self.assertTrue(projection["off_draws_reused_without_resampling"])
            f = projection["f_point"]
            recovered_off = (np.asarray(projection["fixed_f_residual_draws"])
                             - f * np.asarray(source["statistical"]["slope_draws"])) / (1 - f)
            np.testing.assert_allclose(recovered_off, before, atol=1e-11)
        # Saved uncertainty draws are immutable. A reused OFF cannot become a
        # new independent reference or a freshly resampled dataset.
        again = project_uncertainty(on, off, on_point, off_point)
        np.testing.assert_array_equal(off["statistical"]["slope_draws"], before)
        self.assertEqual(projection_a, again)
        identical = project_uncertainty(on, on, on_point, on_point)
        self.assertEqual(identical["status"], "unavailable")

    def test_quick_short_and_nonstationary_uncertainty_are_not_fake_intervals(self):
        fixture = create_capture(self.root, "short_uncertainty", count=28,
                                 stars=[dict(id="one", xy=(128, 128))], seed=996)
        rows = self.measure(fixture)["samples"]
        quick = estimate_motion(rows, settings(28, "QUICK"))
        self.assertEqual(quick["statistical"]["status"], "not_requested")
        short = estimate_motion(rows, settings(28, "DEEP"))
        self.assertEqual(short["statistical"]["status"], "unavailable")
        self.assertIsNone(short["statistical"].get("ci95"))
        nonstationary = create_capture(self.root, "unstable_uncertainty", count=128,
                                      stars=[dict(id="one", xy=(92, 145))],
                                      motion=lambda t: (.3 * max(0, t - 64), -.2 * max(0, t - 64)), seed=997)
        unstable = estimate_motion(self.measure(nonstationary)["samples"], settings(128, "DEEP"))
        self.assertEqual(unstable["statistical"]["status"], "unavailable")
        self.assertIsNone(unstable["statistical"].get("ci95"))


if __name__ == "__main__":
    unittest.main()
