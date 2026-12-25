"""Numerical PSF recovery, method identity and streamed-selection regressions.

All pixels and captures are temporary synthetic evidence. The direct cuts use
independent midpoint pixel integration rather than the fit's quadrature. Run in
the pinned NumPy/SciPy environment; no archived data is changed or processed.
"""
from __future__ import annotations

import builtins
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from tracking_capture import (c, capture_manifest, measure_capture, select_frames,
                              _attach_method_evidence, _measure_methods, _predict)
from tracking_psf import fit_psf
from test_tracking_session import make_capture, run_spec


def profile(shape=(129, 129), centre=(63.27, 61.81), *, amplitude=28000.,
            sigma=(3.2, 5.), rho=.3, samples=8):
    """Independent unit-pixel average of an elliptical Gaussian surface."""
    yy, xx = np.indices(shape, dtype=np.float64)
    image = np.zeros(shape)
    offsets = (np.arange(samples) + .5) / samples - .5
    for dx in offsets:
        for dy in offsets:
            u = (xx + dx - centre[0]) / sigma[0]
            v = (yy + dy - centre[1]) / sigma[1]
            image += amplitude * np.exp(-(u * u + v * v - 2 * rho * u * v)
                                        / (2 * (1 - rho * rho))) / samples ** 2
    return image


def cut(*, seed=124, noise=6., ceiling=65535., centre=(63.27, 61.81),
        amplitude=28000., sigma=(3.2, 5.), rho=.3, blend=None, shape=(129, 129)):
    rng = np.random.default_rng(seed)
    yy, xx = np.indices(shape, dtype=np.float64)
    image = 3000. + .07 * (xx - 64) - .11 * (yy - 64)
    image += profile(shape, centre, amplitude=amplitude, sigma=sigma, rho=rho)
    if blend is not None:
        image += profile(shape, blend[0], amplitude=blend[1], sigma=blend[2], rho=0.)
    image += rng.normal(0., noise, shape)
    return np.minimum(image, ceiling)


class NumericalPSF(unittest.TestCase):
    def assert_available(self, fit):
        self.assertEqual(fit["status"], "available", fit)
        self.assertEqual(fit["adequacy"]["jacobian_rank"], 9)
        self.assertTrue(fit["adequacy"]["wing_geometry_adequate"])

    def test_elliptical_integrated_centre_and_covariance(self):
        truth = (63.27, 61.81)
        fitted = fit_psf(cut(centre=truth), (61., 64.), saturation_level=65535.,
                         noise=6., aperture_radius=24.)
        self.assert_available(fitted)
        self.assertAlmostEqual(fitted["x"], truth[0], delta=.015)
        self.assertAlmostEqual(fitted["y"], truth[1], delta=.015)
        self.assertEqual(fitted["covariance_status"], "available", fitted)
        covariance = np.asarray(fitted["centroid_covariance"])
        self.assertEqual(covariance.shape, (2, 2))
        self.assertTrue(np.all(np.linalg.eigvalsh(covariance) > 0))
        self.assertNotEqual(covariance[0, 1], 0.)
        self.assertEqual(len(fitted["parameter_covariance"]), 9)
        self.assertIn("independent pixels conditional on the fitted profile",
                      fitted["covariance_assumptions"])

    def test_saturated_wings_recover_noninteger_centre(self):
        truth = (63.27, 61.81)
        image = cut(ceiling=16000., amplitude=110000., centre=truth)
        fitted = fit_psf(image, (60., 64.), saturation_level=16000.,
                         noise=6., aperture_radius=24.)
        self.assert_available(fitted)
        self.assertGreater(fitted["saturated_pixel_count"], 50)
        self.assertGreater(fitted["wing_pixel_count"], 100)
        self.assertIn("saturated_core_censored_not_exact_flux", fitted["flags"])
        self.assertTrue(fitted["adequacy"]["saturation_lower_bounds_consistent"])
        self.assertAlmostEqual(fitted["x"], truth[0], delta=.025)
        self.assertAlmostEqual(fitted["y"], truth[1], delta=.025)

    def test_pixel_origin_is_not_an_extra_coordinate_transform(self):
        truth = (63.27, 61.81)
        origin = (174, 321)
        fitted = fit_psf(cut(centre=truth), (truth[0] + origin[0] - 2, truth[1] + origin[1] + 1),
                         origin_xy=origin, saturation_level=65535., noise=6., aperture_radius=24.)
        self.assert_available(fitted)
        self.assertAlmostEqual(fitted["x"], truth[0] + origin[0], delta=.015)
        self.assertAlmostEqual(fitted["y"], truth[1] + origin[1], delta=.015)

    def test_covariance_follows_noise_not_profile_width(self):
        image = cut(noise=5.)
        low = fit_psf(image, (63., 62.), saturation_level=65535., noise=5., aperture_radius=24.)
        conservative = fit_psf(image, (63., 62.), saturation_level=65535., noise=20., aperture_radius=24.)
        self.assert_available(low)
        self.assert_available(conservative)
        self.assertEqual(low["covariance_status"], "available", low)
        self.assertEqual(conservative["covariance_status"], "available", conservative)
        self.assertGreater(np.trace(conservative["centroid_covariance"]),
                           10 * np.trace(low["centroid_covariance"]))
        self.assertAlmostEqual(low["sigma_x_px"], conservative["sigma_x_px"], delta=.01)

    def test_calibrated_noise_map_and_unknown_foreground_variance(self):
        truth = (63.27, 61.81)
        mean = profile(centre=truth) + 3000.
        noise_map = np.sqrt(mean)
        image = mean + np.random.default_rng(701).normal(0., 1., mean.shape) * noise_map
        calibrated = fit_psf(image, (62., 63.), saturation_level=65535.,
                             noise=noise_map, aperture_radius=24.)
        self.assert_available(calibrated)
        self.assertEqual(calibrated["covariance_status"], "available", calibrated)
        self.assertAlmostEqual(calibrated["x"], truth[0], delta=.05)
        self.assertAlmostEqual(calibrated["y"], truth[1], delta=.05)
        background_only = fit_psf(image, (62., 63.), saturation_level=65535.,
                                  noise=3000. ** .5, aperture_radius=24.)
        self.assert_available(background_only)
        self.assertEqual(background_only["covariance_status"], "unavailable", background_only)
        self.assertIsNone(background_only["centroid_covariance"])
        self.assertTrue(background_only["adequacy"]["foreground_variance_diagnostic"]["source_dependent_variance_detected"])


    def test_known_centres_with_joint_statistical_ellipses(self):
        # A bounded conditional-coverage regression, not a claim about unknown
        # atmospheric/registration errors or the statistical independence of stars.
        truth = np.array([63.27, 61.81])
        contained = 0
        for seed in range(700, 708):
            fitted = fit_psf(cut(seed=seed, noise=20.), (62., 63.), saturation_level=65535.,
                             noise=20., aperture_radius=24.)
            self.assert_available(fitted)
            self.assertEqual(fitted["covariance_status"], "available", fitted)
            error = np.array([fitted["x"], fitted["y"]]) - truth
            covariance = np.asarray(fitted["centroid_covariance"])
            contained += float(error @ np.linalg.solve(covariance, error)) <= 9.21034
            self.assertLess(np.linalg.norm(error), .06)
        self.assertGreaterEqual(contained, 7)

    def test_missing_wing_half_plane_is_not_identifiable(self):
        image = cut(ceiling=16000., amplitude=110000.)
        image[:, :64] = np.nan
        fitted = fit_psf(image, (63., 62.), saturation_level=16000., noise=6., aperture_radius=24.)
        self.assertEqual(fitted["status"], "unavailable", fitted)
        self.assertIsNone(fitted["centroid_covariance"])
        self.assertTrue(fitted["reason"])
        if fitted["adequacy"]:
            self.assertFalse(fitted["adequacy"]["wing_geometry_adequate"])

    def test_clipped_aperture_without_wings_fails_explicitly(self):
        image = cut(amplitude=0.)
        yy, xx = np.indices(image.shape)
        image[(xx - 63) ** 2 + (yy - 62) ** 2 <= 25 ** 2] = 16000.
        fitted = fit_psf(image, (63., 62.), saturation_level=16000., noise=6., aperture_radius=24.)
        self.assertEqual(fitted["status"], "unavailable")
        self.assertEqual(fitted["reason"], "insufficient_unsaturated_signal_wings")
        self.assertIsNone(fitted["x"])
        self.assertIsNone(fitted["centroid_covariance"])

    def test_blend_bias_is_not_reported_as_a_recovered_primary_star(self):
        truth = (60.5, 62.)
        image = cut(centre=truth, amplitude=38000., sigma=(3., 3.), rho=0.,
                    blend=((69.5, 62.5), 28000., (3., 3.)))
        moment = c.measure(image, truth[1], truth[0], r_ap=24., r_in=33., r_out=45.)
        self.assertGreater(abs(moment["x"] - truth[0]), 2.)
        fitted = fit_psf(image, truth, saturation_level=65535., noise=6., aperture_radius=24.)
        self.assertEqual(fitted["status"], "unavailable", fitted)
        self.assertIsNotNone(fitted["x"], "failed numerical solutions must remain diagnostic evidence")
        self.assertIn("blend_or_profile_substructure", fitted["flags"])
        self.assertIn("poor_spatial_profile_fit", fitted["flags"])
        self.assertIsNone(fitted["centroid_covariance"])

    def test_real_position_offset_is_recovered_not_clipped_to_seed(self):
        truth = (70.25, 58.6)
        fitted = fit_psf(cut(centre=truth), (57., 62.), saturation_level=65535.,
                         noise=6., aperture_radius=24.)
        self.assert_available(fitted)
        self.assertAlmostEqual(fitted["x"], truth[0], delta=.025)
        self.assertAlmostEqual(fitted["y"], truth[1], delta=.025)
        self.assertGreater(fitted["x"] - 57., 10.)

    def test_missing_noise_information_has_no_fake_precision(self):
        image = profile() + 3000.
        # A flat, exactly known background does not estimate a stochastic noise
        # variance; the caller must provide one rather than infer it from FWHM.
        yy, xx = np.indices(image.shape)
        image[(xx - 63) ** 2 + (yy - 62) ** 2 > 32 ** 2] = 3000.
        fitted = fit_psf(image, (63., 62.), saturation_level=65535., aperture_radius=24.)
        self.assertEqual(fitted["status"], "unavailable")
        self.assertEqual(fitted["reason"], "background_noise_unidentifiable")
        self.assertIsNone(fitted["centroid_covariance"])


class BoundedPrediction(unittest.TestCase):
    def test_dense_initial_baseline_uses_bounded_joint_theil_sen(self):
        from tracking_math import robust_line
        history = [dict(time=i / 1000, x=20 + 2 * i / 1000, y=30 - .4 * i / 1000)
                   for i in range(512)]
        with patch("tracking_math.robust_line", wraps=robust_line) as bounded:
            with patch("tracking_capture.c.ts_fit", side_effect=AssertionError("unbounded historical predictor")):
                predicted = _predict(history, .6, max_pairs=64)
        self.assertAlmostEqual(predicted[0], 21.2, delta=1e-10)
        self.assertAlmostEqual(predicted[1], 29.76, delta=1e-10)
        bounded.assert_called_once()
        self.assertEqual(bounded.call_args.kwargs["max_pairs"], 64)
        self.assertGreater(len(bounded.call_args.args[0]), 400)


class StreamAndMethodBehavior(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def manifest(self, name="capture", count=9, **kwargs):
        directory = make_capture(self.root, name, (.1, -.2), count=count, **kwargs)
        return capture_manifest(directory)

    def test_manifest_checkpoint_cancels_before_any_header_read(self):
        directory = make_capture(self.root, "metadata_before", (.1, -.2), count=9)
        def stop():
            raise RuntimeError("metadata cancellation before read")
        with patch("tracking_capture.c.read_header") as reader:
            with self.assertRaisesRegex(RuntimeError, "metadata cancellation before read"):
                capture_manifest(directory, checkpoint=stop)
        reader.assert_not_called()

    def test_manifest_checkpoint_cancels_during_header_scanning(self):
        directory = make_capture(self.root, "metadata_during", (.1, -.2), count=9)
        completed = []
        original_reader = c.read_header
        def read_header(path):
            result = original_reader(path)
            completed.append(str(path))
            return result
        def stop_after_two():
            if len(completed) >= 2:
                raise RuntimeError("metadata cancellation after two headers")
        with patch("tracking_capture.c.read_header", side_effect=read_header) as reader:
            with self.assertRaisesRegex(RuntimeError, "metadata cancellation after two headers"):
                capture_manifest(directory, checkpoint=stop_after_two, max_frames=20)
        self.assertEqual(reader.call_count, 2)
        self.assertEqual(len(completed), 2)

    def test_manifest_metadata_cap_prevents_header_retention(self):
        directory = make_capture(self.root, "metadata_cap", (.1, -.2), count=9)
        with patch("tracking_capture.c.read_header") as reader:
            with self.assertRaisesRegex(ValueError, "metadata max_frames=8.*no FITS headers"):
                capture_manifest(directory, max_frames=8)
        reader.assert_not_called()
        with patch("tracking_capture.c.read_header") as reader:
            with self.assertRaisesRegex(ValueError, "metadata max_frames=0"):
                capture_manifest(directory, max_frames=0)
        reader.assert_not_called()

    def test_manifest_enumeration_cap_precedes_excess_headers(self):
        directory = make_capture(self.root, "enumeration_cap", (.1, -.2), count=9)
        log = directory / "capture_log.txt"
        log.write_text(log.read_text().replace("Frames Captured = 9", "Frames Captured = 8"))
        with patch("tracking_capture.c.read_header") as reader:
            with self.assertRaisesRegex(ValueError, "enumeration exceeds metadata max_frames=8"):
                capture_manifest(directory, max_frames=8)
        reader.assert_not_called()

    def test_metadata_frame_allowance_is_not_the_analysis_sampling_cap(self):
        directory = make_capture(self.root, "metadata_independent", (.1, -.2), count=9)
        manifest = capture_manifest(directory, max_frames=20)
        self.assertEqual(len(manifest["frames"]), 9)
        self.assertEqual(manifest["metadata_frame_limit"], 20)
        measured = measure_capture(manifest, run_spec("metadata_independent", "ON"),
                                   dict(samples_per_window=2, max_samples=3))
        self.assertEqual(len(measured["samples"]), 3)
        self.assertEqual(measured["selection"]["eligible_frame_count"], 9)

    def test_dense_selection_includes_all_and_only_eligible_frames(self):
        manifest = self.manifest()
        for index in (2, 5):
            manifest["frames"][index].update(usable_time=False, exclusion_reason="injected_timing_gap")
        selected, selection = select_frames(manifest, dict(dense=True, window_s=3, max_samples=7))
        expected = [0, 1, 3, 4, 6, 7, 8]
        self.assertEqual([frame["frame_index"] for frame, _ in selected], expected)
        self.assertEqual(selection["selected_frame_indices"], expected)
        self.assertEqual(selection["initialization_frame_indices"], [])
        self.assertEqual(selection["excluded_time_frame_indices"], [2, 5])
        self.assertEqual(selection["selected_input_bytes"], sum(frame["size_bytes"] for frame, _ in selected))
        self.assertEqual(sum(window["eligible_count"] for window in selection["windows"]), 7)

    def test_dense_frame_cap_fails_before_any_pixel_map(self):
        manifest = self.manifest()
        with patch("tracking_capture.np.memmap") as mapping:
            with self.assertRaisesRegex(ValueError, "ALL 9.*max_samples=8.*no pixels"):
                measure_capture(manifest, run_spec("capture", "ON"), dict(dense=True, max_samples=8))
        mapping.assert_not_called()

    def test_dense_max_frames_alias_cannot_expand_the_frame_budget(self):
        manifest = self.manifest()
        with patch("tracking_capture.np.memmap") as mapping:
            with self.assertRaisesRegex(ValueError, "max_samples=8"):
                measure_capture(manifest, run_spec("capture", "ON"),
                                dict(dense=True, max_samples=100, max_frames=8))
        mapping.assert_not_called()

    def test_logical_byte_budget_fails_before_pixel_reads(self):
        manifest = self.manifest()
        with patch("tracking_capture.np.memmap") as mapping:
            with self.assertRaisesRegex(ValueError, "logical source bytes.*no pixels"):
                measure_capture(manifest, run_spec("capture", "ON"),
                                dict(dense=True, max_samples=9, max_input_mb=.1))
        mapping.assert_not_called()

    def test_three_argument_api_and_original_method_are_preserved(self):
        measured = measure_capture(self.manifest(), run_spec("capture", "ON"),
                                   dict(dense=True, max_samples=9))
        self.assertEqual(len(measured["samples"]), 9)
        self.assertEqual(measured["primary_method"], "moment")
        for row in measured["samples"]:
            self.assertTrue(row["usable"], row)
            self.assertEqual(row["x"], row["methods"]["moment"]["x"])
            self.assertEqual(row["y"], row["methods"]["moment"]["y"])
            self.assertEqual(row["methods"]["psf"]["status"], "not_requested")
            self.assertFalse(row["centroid_covariance_credible"])
            self.assertTrue(row["original_centroids"])
        self.assertLessEqual(measured["preview_count"], 3)

    def test_compare_does_not_assign_psf_covariance_to_moment(self):
        measured = measure_capture(self.manifest(count=3), run_spec("capture", "ON"),
                                   dict(mode="STANDARD", dense=True, max_samples=3, centroid_method="compare"))
        for row in measured["samples"]:
            self.assertTrue(row["usable"], row)
            self.assertEqual(row["primary_method"], "moment")
            self.assertEqual(row["x"], row["methods"]["moment"]["x"])
            self.assertEqual(row["methods"]["psf"]["status"], "available", row)
            self.assertFalse(row["centroid_covariance_credible"])
            self.assertIsNone(row.get("centroid_covariance"))

    def test_explicit_psf_is_chosen_and_original_centroid_remains(self):
        measured = measure_capture(self.manifest(count=3), run_spec("capture", "ON"),
                                   dict(mode="STANDARD", dense=True, max_samples=3, centroid_method="psf"))
        for row in measured["samples"]:
            self.assertTrue(row["usable"], row)
            self.assertEqual(row["primary_method"], "psf")
            self.assertEqual(row["x"], row["methods"]["psf"]["x"])
            self.assertIn("x", row["methods"]["moment"])
            self.assertTrue(row["centroid_covariance_credible"], row)
            self.assertTrue(row["centroid_covariance_source"])
            self.assertTrue(row["centroid_covariance_assumptions"])

    def test_requested_psf_failure_is_not_a_moment_fallback(self):
        manifest = self.manifest(count=3)
        failed = dict(status="unavailable", reason="injected_missing_wings", method="test",
                      x=None, y=None, centroid_covariance=None)
        with patch("tracking_capture.fit_psf", return_value=failed):
            measured = measure_capture(manifest, run_spec("capture", "ON"),
                                       dict(mode="STANDARD", dense=True, max_samples=3, centroid_method="psf"))
        self.assertEqual(len(measured["samples"]), 3)
        first = measured["samples"][0]
        self.assertFalse(first["usable"])
        self.assertEqual(first["primary_method"], "psf")
        self.assertEqual(first["methods"]["moment"]["status"], "available")
        self.assertIsNotNone(first["methods"]["moment"]["x"])
        self.assertIn("requested_psf_unavailable", first["exclusion_reason"])
        self.assertTrue(all(not row["usable"] for row in measured["samples"][1:]))
        self.assertIn("no_automatic_reacquisition", measured["samples"][1]["exclusion_reason"])

    def test_frame_progress_and_checkpoint_preserve_completed_evidence(self):
        manifest = self.manifest()
        events = []
        calls = 0

        def checkpoint():
            nonlocal calls
            calls += 1
            if len(events) == 3:
                raise RuntimeError("operator cancellation")

        with self.assertRaisesRegex(RuntimeError, "operator cancellation"):
            measure_capture(manifest, run_spec("capture", "ON"), dict(dense=True, max_samples=9),
                            progress=events.append, checkpoint=checkpoint)
        self.assertGreater(calls, 3)
        self.assertEqual([event["selected_index"] for event in events], [0, 1, 2])
        self.assertTrue(all(event["total"] == 9 for event in events))
        self.assertTrue(all(set(event["rows"]) == {"primary"} for event in events))
        self.assertEqual(events[-1]["input_bytes"], sum(frame["size_bytes"] for frame in manifest["frames"][:3]))
        self.assertEqual(events[-1]["rows"]["primary"]["frame_index"], 2)

    def test_checkpoint_can_cancel_before_first_pixel_read(self):
        manifest = self.manifest()
        def stop():
            raise RuntimeError("cancel before read")
        with patch("tracking_capture.np.memmap") as mapping:
            with self.assertRaisesRegex(RuntimeError, "cancel before read"):
                measure_capture(manifest, run_spec("capture", "ON"), dict(dense=True, max_samples=9), checkpoint=stop)
        mapping.assert_not_called()

    def test_progress_multi_source_ids_and_one_mapping_per_frame(self):
        manifest = self.manifest(count=4, extra_stars=((310, 290, .1, -.2),))
        spec = run_spec("capture", "ON")
        del spec["seed_xy"]
        spec["sources"] = [dict(id="a", seed_xy=[200, 220]), dict(id="b", seed_xy=[310, 290])]
        events = []
        original = np.memmap
        with patch("tracking_capture.np.memmap", wraps=original) as mapping:
            measured = measure_capture(manifest, spec, dict(dense=True, max_samples=4), progress=events.append)
        self.assertEqual(mapping.call_count, 4)
        self.assertEqual(len(events), 4)
        self.assertEqual(set(measured["source_samples"]), {"a", "b"})
        self.assertTrue(all(set(event["rows"]) == {"a", "b"} for event in events))
        self.assertTrue(all(row["usable"] for rows in measured["source_samples"].values() for row in rows))

    def test_nonoverlapping_sources_in_wide_search_do_not_manufacture_blends(self):
        manifest = self.manifest(name="wide_search", count=4, extra_stars=((310, 290, .1, -.2),))
        spec = run_spec("wide_search", "ON")
        del spec["seed_xy"]
        spec.update(source_radius_px=40, search_radius_px=160,
                    sources=[dict(id="a", seed_xy=[200, 220]), dict(id="b", seed_xy=[310, 290])])
        for mode, method in (("QUICK", "moment"), ("STANDARD", "compare")):
            with self.subTest(method=method):
                measured = measure_capture(manifest, spec, dict(
                    mode=mode, centroid_method=method, dense=True, max_samples=4))
                for rows in measured["source_samples"].values():
                    self.assertTrue(all(row["usable"] for row in rows), rows)
                    for row in rows[1:]:
                        self.assertGreaterEqual(row["candidate_count"], 2)
                        self.assertEqual(row["associated_candidate_count"], 1)
                        self.assertTrue(any(not item["decision_relevant"] for item in row["candidate_diagnostics"]))
                        for flag in ("multiple_source_candidates_or_blend",
                                     "blend_or_profile_substructure", "poor_spatial_profile_fit"):
                            self.assertNotIn(flag, row["measurement_flags"], row)

    def test_unrelated_failed_psf_remains_diagnostic_not_another_sources_bias(self):
        manifest = self.manifest(name="unrelated_blend", count=4,
            extra_stars=((310, 290, .1, -.2), (318, 290, .1, -.2)))
        spec = run_spec("unrelated_blend", "ON")
        del spec["seed_xy"]
        spec.update(source_radius_px=40, search_radius_px=160,
                    sources=[dict(id="a", seed_xy=[200, 220]), dict(id="b", seed_xy=[310, 290])])
        measured = measure_capture(manifest, spec, dict(
            mode="STANDARD", centroid_method="compare", dense=True, max_samples=4))
        for row in measured["source_samples"]["a"][1:]:
            self.assertTrue(row["usable"], row)
            unrelated = [item for item in row["candidate_diagnostics"] if not item["decision_relevant"]]
            self.assertTrue(any("blend_or_profile_substructure" in item.get("psf", {}).get("flags", [])
                                for item in unrelated), unrelated)
            self.assertNotIn("blend_or_profile_substructure", row["measurement_flags"], row)
            self.assertNotIn("poor_spatial_profile_fit", row["measurement_flags"], row)
            self.assertNotIn("multiple_source_candidates_or_blend", row["measurement_flags"], row)
        self.assertTrue(any("blend_or_profile_substructure" in row["measurement_flags"]
                            for row in measured["source_samples"]["b"]),
                        "the actual associated blend must remain flagged")

    def test_first_acquisition_psf_failure_cannot_replace_chosen_fainter_star(self):
        from tracking_capture import _candidate_sources
        shape = (320, 320)
        image = (3000. + profile(shape, (115., 150.), amplitude=3000., sigma=(.6, .6), rho=0.)
                 + profile(shape, (189., 150.), amplitude=30000., sigma=(4., 4.), rho=0.)
                 + np.random.default_rng(731).normal(0., 6., shape))
        raw = (np.clip(np.rint(image), 0, 65535).astype(np.int32) - 32768).astype(">i2")
        frame = dict(width=320, height=320, bscale=1., bzero=32768.)
        prediction = (150., 150.)
        candidates, rejected, detection_error = _candidate_sources(
            raw, frame, prediction, 40., 40., 65535.)
        self.assertIsNone(detection_error)
        self.assertEqual(len(candidates), 2, (candidates, rejected))
        nearest = min(candidates, key=lambda item:
            (item["x"] - prediction[0]) ** 2 + (item["y"] - prediction[1]) ** 2)
        self.assertAlmostEqual(nearest["x"], 115., delta=3.)
        brighter = max(candidates, key=lambda item: item["flux"])
        self.assertGreater(brighter["flux"] / nearest["flux"], 4.)
        for method in ("psf", "compare"):
            with self.subTest(method=method):
                chosen, reason, methods, diagnostics = _measure_methods(
                    raw, frame, prediction, 40., 40., 65535.,
                    candidates, rejected, detection_error, [], method, None)
                self.assertEqual(methods["moment"]["x"], nearest["x"])
                self.assertEqual(methods["moment"]["y"], nearest["y"])
                self.assertEqual(methods["psf"]["status"], "unavailable")
                self.assertIn("chosen_moment_identity_psf_unavailable", methods["psf"]["reason"])
                own = next(item for item in diagnostics if item["moment"]["x"] == nearest["x"])
                other = next(item for item in diagnostics if item["moment"]["x"] == brighter["x"])
                self.assertEqual(own["psf"]["status"], "unavailable", own)
                self.assertEqual(other["psf"]["status"], "available", other)
                if method == "psf":
                    self.assertIsNone(chosen)
                    self.assertIn("requested_psf_unavailable", reason)
                else:
                    self.assertIsNone(reason)
                    self.assertEqual(chosen["x"], nearest["x"])
                row = dict(usable=chosen is not None, exclusion_reason=reason or "",
                           predicted_xy=list(prediction), identity_radius_px=40.)
                _attach_method_evidence(row, methods, diagnostics, method, 1.)
                self.assertFalse(other["decision_relevant"])
                self.assertTrue(own["decision_relevant"])
                self.assertIsNone(row["method_delta_xy"], "different stars are not method comparisons")

    def test_quick_does_not_import_scipy_or_accept_hidden_escalation(self):
        manifest = self.manifest(count=3)
        original_import = builtins.__import__
        def guarded_import(name, *args, **kwargs):
            if name == "scipy" or name.startswith("scipy."):
                raise AssertionError("QUICK imported SciPy")
            return original_import(name, *args, **kwargs)
        with patch("builtins.__import__", side_effect=guarded_import):
            measured = measure_capture(manifest, run_spec("capture", "ON"), dict(dense=True, max_samples=3))
        self.assertEqual(measured["primary_method"], "moment")
        with patch("tracking_capture.np.memmap") as mapping:
            with self.assertRaisesRegex(ValueError, "QUICK.*STANDARD"):
                measure_capture(manifest, run_spec("capture", "ON"),
                                dict(mode="QUICK", centroid_method="psf", max_samples=3))
        mapping.assert_not_called()

    def alias_candidates(self):
        image = cut(ceiling=16000., amplitude=110000., centre=(100.27, 98.81), shape=(201, 201))
        original = c.py(c.measure(image, 99., 100., r_ap=40., r_in=55., r_out=75.))
        original.update(sat_count=int(np.count_nonzero(image >= 16000.)))
        candidates = [{**original, "x": 95.27, "y": 98.81},
                      {**original, "x": 105.27, "y": 98.81}]
        # These are deliberately conflicting original-method observations, not
        # fabricated fitter answers. Real raw wings must justify their association.
        raw = np.rint(image - 32768).astype(np.int16)
        frame = dict(width=201, height=201, bscale=1., bzero=32768.)
        return raw, frame, candidates

    def test_ten_pixel_saturated_aliases_need_actual_fit_evidence(self):
        raw, frame, candidates = self.alias_candidates()
        chosen, reason, methods, diagnostics = _measure_methods(
            raw, frame, (100.27, 98.81), 40., 40., 16000., candidates, [], None, [], "psf", None)
        self.assertIsNone(reason)
        self.assertIsNotNone(chosen)
        self.assertAlmostEqual(chosen["x"], 100.27, delta=.04)
        self.assertAlmostEqual(chosen["y"], 98.81, delta=.04)
        self.assertEqual(methods["moment"]["status"], "unavailable")
        self.assertEqual(len(methods["moment"]["original_candidates"]), 2)
        self.assertTrue(all(item["psf"]["status"] == "available" for item in diagnostics))
        self.assertTrue(methods["psf"]["association"]["convergence_evidence"])
        row = dict(usable=True)
        _attach_method_evidence(row, methods, diagnostics, "psf", 1.)
        self.assertTrue(row["method_disagreement"])
        self.assertEqual([item["x"] for item in row["original_centroids"]], [95.27, 105.27])

    def test_same_alias_evidence_does_not_make_ambiguous_moment_primary_usable(self):
        raw, frame, candidates = self.alias_candidates()
        chosen, reason, methods, _ = _measure_methods(
            raw, frame, (100.27, 98.81), 40., 40., 16000., candidates, [], None, [], "compare", None)
        self.assertIsNone(chosen)
        self.assertEqual(reason, "ambiguous_similar_source_candidates")
        self.assertEqual(methods["psf"]["status"], "available")
        self.assertEqual(methods["moment"]["status"], "unavailable")

    def test_alias_with_one_failed_psf_is_still_ambiguous(self):
        raw, frame, candidates = self.alias_candidates()
        failed = dict(status="unavailable", reason="injected_inadequate_wings", method="test",
                      x=None, y=None, centroid_covariance=None)
        calls = 0
        def partial_evidence(*args, **kwargs):
            nonlocal calls
            calls += 1
            return fit_psf(*args, **kwargs) if calls == 1 else failed
        with patch("tracking_capture.fit_psf", side_effect=partial_evidence):
            chosen, reason, methods, diagnostics = _measure_methods(
                raw, frame, (100.27, 98.81), 40., 40., 16000., candidates, [], None, [], "psf", None)
        self.assertIsNone(chosen)
        self.assertIn("ambiguous_candidate_psf_evidence_incomplete", reason)
        self.assertEqual(methods["psf"]["status"], "unavailable")
        self.assertEqual(len(diagnostics), 2)


if __name__ == "__main__":
    unittest.main()
