"""Numerical regime/sampling/exposure tests; fixtures never touch archived data.

Run with the integrated pinned NumPy/SciPy environment. These tests deliberately
check recovery, false positives and withholding, not merely execution.
"""
import builtins
import copy
import math
import unittest
from unittest.mock import patch

import numpy as np

from tracking_timeseries import analyse_timeseries, integrate_exposure_trace


EPOCH = 1800000000.0


def samples(t, xy, exposure=0.2):
    return [{"time": EPOCH + float(time), "t_rel_s": float(time),
             "x": float(point[0]), "y": float(point[1]), "usable": True,
             "exclusion_reason": "", "exposure": exposure,
             "path": f"synthetic/frame-{index}.fits", "frame_index": index,
             "selected_index": index} for index, (time, point) in enumerate(zip(t, xy))]


def motion(t, velocity=(0.03, -0.02)):
    return np.array([100., 200.]) + np.asarray(t)[:, None] * np.array(velocity)


def trace(t, xy, **extra):
    out = {"samples": [{"time": EPOCH + float(time), "x": float(point[0]), "y": float(point[1])}
                       for time, point in zip(t, xy)],
           "coordinate_basis": "native_image", "instantaneous": True,
           "independent": True, "calibrated": True,
           "source": "Independent synthetic instantaneous ground truth",
           "registration_basis": "Known identity transform into native X-right/Y-down detector pixels",
           "max_gap_s": 0.3}
    out.update(extra)
    return out


def analyse(rows, mode="STANDARD", **parameters):
    return analyse_timeseries(rows, {"mode": mode, "time_series": parameters})


class MotionRegimes(unittest.TestCase):
    def test_jump_amplitude_and_complete_framing_are_retained(self):
        t = np.arange(120, dtype=float)
        xy = motion(t, (0.2, -0.1))
        xy[60:] += [7., -3.]
        rows = samples(t, xy)
        original = copy.deepcopy(rows)
        result = analyse(rows, "DEEP")
        self.assertEqual(rows, original)
        self.assertEqual(result["accepted_indices"], list(range(120)))
        self.assertEqual(len(result["trajectory"]), 120)
        self.assertEqual(len(result["events"]), 1)
        event = result["events"][0]
        self.assertEqual(event["kind"], "jump")
        self.assertEqual(event["right_index"], 60)
        np.testing.assert_allclose(event["estimated_jump_px"], [7., -3.], atol=1e-9)
        self.assertEqual(event["temporal_resolution_s"], 1.)
        self.assertEqual(event["time_interval"], [EPOCH + 59, EPOCH + 60])
        self.assertTrue(event["stable_under_tested_thresholds"])
        self.assertEqual(len(result["segments"]), 2)
        for segment in result["segments"]:
            np.testing.assert_allclose([segment["fit"]["vx_px_s"], segment["fit"]["vy_px_s"]],
                                       [0.2, -0.1], atol=1e-10)
        framing = result["framing"]
        self.assertEqual(framing["bound_kind"], "sampled_lower_bound")
        self.assertTrue(framing["complete_accepted_trajectory"])
        np.testing.assert_allclose(framing["x_range_px"], [xy[:, 0].min(), xy[:, 0].max()])
        np.testing.assert_allclose(framing["y_range_px"], [xy[:, 1].min(), xy[:, 1].max()])
        self.assertGreater(framing["width_px"], 0.2 * 119)
        self.assertIn("No cause", event["interpretation"])

    def test_changed_drift_recovery_does_not_invent_a_position_jump(self):
        t = np.arange(160, dtype=float)
        xy = motion(t, (0.05, -0.1))
        xy += np.maximum(t - 80, 0)[:, None] * np.array([0.3, 0.25])
        result = analyse(samples(t, xy), "DEEP")
        self.assertEqual(len(result["events"]), 1)
        event = result["events"][0]
        self.assertEqual(event["kind"], "drift_change")
        self.assertLessEqual(abs(event["right_index"] - 80), 1)
        np.testing.assert_allclose(event["delta_velocity_px_s"], [0.3, 0.25], atol=1e-10)
        self.assertLess(event["jump_norm_px"], event["jump_detection_limit_px"])
        first, second = result["segments"]
        np.testing.assert_allclose([first["fit"]["vx_px_s"], first["fit"]["vy_px_s"]], [.05, -.1], atol=1e-10)
        np.testing.assert_allclose([second["fit"]["vx_px_s"], second["fit"]["vy_px_s"]], [.35, .15], atol=1e-10)

    def test_jump_and_velocity_change_are_separate_signed_amounts(self):
        t = np.arange(144, dtype=float)
        xy = motion(t, (.06, .03))
        xy[72:] += [6., -4.]
        xy += np.maximum(t - 72, 0)[:, None] * np.array([.35, -.2])
        result = analyse(samples(t, xy))
        self.assertEqual(len(result["events"]), 1)
        event = result["events"][0]
        self.assertEqual(event["kind"], "jump_and_drift_change")
        np.testing.assert_allclose(event["delta_velocity_px_s"], [.35, -.2], atol=1e-10)
        # The declared jump reference is the midpoint of a finite bracket, not
        # the injected instantaneous time. Correct that reference analytically.
        centre = event["model_boundary_time"] - EPOCH
        expected = np.array([6., -4.]) + (centre - 72) * np.array([.35, -.2])
        np.testing.assert_allclose(event["estimated_jump_px"], expected, atol=1e-9)

    def test_stationary_white_and_correlated_jitter_false_positive_control(self):
        t = np.arange(160, dtype=float)
        falsely_flagged_runs = 0
        for seed in range(24):
            rng = np.random.default_rng(9900 + seed)
            white = rng.normal(0, .12, (len(t), 2))
            correlated = np.zeros_like(white)
            for i in range(1, len(t)):
                correlated[i] = .7 * correlated[i - 1] + rng.normal(0, .12, 2)
            result = analyse(samples(t, motion(t) + white + correlated))
            falsely_flagged_runs += bool(result["events"])
            self.assertEqual(len(result["trajectory"]), len(t))
        # A fixed recovery ensemble guards this algorithm against pathological
        # oversegmentation; it is not a claimed universal false-alarm rate.
        self.assertLessEqual(falsely_flagged_runs, 1)

    def test_noisy_jump_recovers_neighbouring_boundary_and_amount(self):
        t = np.arange(160, dtype=float)
        rng = np.random.default_rng(729)
        xy = motion(t, (.04, -.03)) + rng.normal(0, .035, (len(t), 2))
        xy[80:] += [5., -2.]
        result = analyse(samples(t, xy))
        self.assertEqual(len(result["events"]), 1)
        event = result["events"][0]
        self.assertLessEqual(abs(event["right_index"] - 80), 1)
        np.testing.assert_allclose(event["estimated_jump_px"], [5., -2.], atol=.15)
        self.assertGreater(event["jump_detection_limit_px"], 0)
        self.assertGreater(event["required_gain_px2"], 0)

    def test_isolated_measurement_excursion_is_not_removed_from_framing(self):
        t = np.arange(120, dtype=float)
        xy = motion(t)
        xy[55] += [100., -80.]
        result = analyse(samples(t, xy))
        self.assertEqual(result["events"], [])
        self.assertEqual(len(result["trajectory"]), 120)
        self.assertEqual(result["trajectory"][55]["x"], xy[55, 0])
        self.assertEqual(result["framing"]["x_range_px"][1], xy[55, 0])
        self.assertEqual(result["framing"]["y_range_px"][0], xy[55, 1])

    def test_gaps_are_not_fabricated_jumps_or_continuous_regimes(self):
        t = np.r_[np.arange(60), np.arange(120, 180)].astype(float)
        xy = motion(t)
        xy[60:] += [30., 10.]
        result = analyse(samples(t, xy), "DEEP")
        self.assertEqual(len(result["sampling"]["gaps"]), 1)
        self.assertEqual(result["sampling"]["gaps"][0]["span_s"], 61.)
        self.assertEqual(result["events"], [])
        self.assertEqual(len(result["segments"]), 2)
        self.assertEqual(result["segments"][0]["accepted_indices"], list(range(60)))
        self.assertEqual(result["segments"][1]["accepted_indices"], list(range(60, 120)))
        self.assertEqual(result["spectrum"]["status"], "unavailable")
        self.assertEqual(len(result["trajectory"]), 120)
        self.assertGreater(result["framing"]["width_px"], 30.)

    def test_minimum_segment_support_and_split_budget_are_explicit(self):
        t = np.arange(120, dtype=float)
        xy = motion(t)
        xy[5:] += [5., 0.]
        result = analyse(samples(t, xy))
        self.assertEqual(result["events"], [])
        self.assertEqual(result["segmentation"]["detection_limits"]["minimum_segment_points"], 8)
        xy = motion(t)
        xy[60:] += [7., 0.]
        limited = analyse(samples(t, xy), max_segments=1)
        self.assertEqual(limited["events"], [])
        self.assertTrue(limited["segmentation"]["detection_limits"]["unresolved_boundary_indices"])
        self.assertEqual(len(limited["trajectory"]), 120)

    def test_unresolved_budget_stopped_jump_withholds_steady_diagnostics(self):
        t = np.arange(256, dtype=float)
        xy = motion(t)
        xy[128:] += [12., -4.]
        result = analyse(samples(t, xy), "DEEP", max_segments=1)
        self.assertEqual(result["accepted_indices"], list(range(256)))
        self.assertEqual(len(result["trajectory"]), 256)
        self.assertTrue(result["segmentation"]["detection_limits"]["unresolved_boundary_indices"])
        segment = result["segments"][0]
        self.assertIsNotNone(segment["fit"])  # Descriptive full-position fit retained.
        self.assertEqual(segment["steady_model_status"], "unavailable")
        self.assertTrue(segment["unresolved_boundaries"])
        for name in ("spectrum", "allan"):
            self.assertEqual(result[name]["status"], "unavailable")
            self.assertEqual(result[name]["segments"][0]["status"], "unavailable")
            self.assertNotIn("frequencies_hz", result[name]["segments"][0])
            self.assertNotIn("rows", result[name]["segments"][0])
        conditional = result["exposure_motion"]["conditional_steady_drift"]
        self.assertEqual(conditional["status"], "unavailable")
        self.assertTrue(all(row["status"] == "unavailable" for row in conditional["exposures"]))
        self.assertGreater(result["framing"]["width_px"], 12.)

    def test_unresolved_leaf_does_not_withhold_a_separate_clean_coverage_block(self):
        t = np.r_[np.arange(256), np.arange(400, 656)].astype(float)
        xy = motion(t)
        xy[128:256] += [12., -4.]
        xy[256:, 0] += .3 * np.sin(2 * np.pi * t[256:] / 16)
        result = analyse(samples(t, xy), "DEEP", max_segments=1)
        self.assertEqual(len(result["segments"]), 2)
        self.assertEqual(result["segments"][0]["steady_model_status"], "unavailable")
        self.assertEqual(result["segments"][1]["steady_model_status"], "available")
        for name in ("spectrum", "allan"):
            self.assertEqual(result[name]["status"], "available")
            self.assertEqual(result[name]["segments"][0]["status"], "unavailable")
            self.assertEqual(result[name]["segments"][1]["status"], "available")
        conditional = result["exposure_motion"]["conditional_steady_drift"]["exposures"]
        self.assertTrue(all(row["status"] == "unavailable" for row in conditional[:256]))
        self.assertTrue(all(row["status"] == "available" for row in conditional[256:]))
        self.assertEqual(len(result["trajectory"]), 512)

    def test_duplicates_and_exclusions_are_not_repaired_or_clipped(self):
        t = np.arange(20, dtype=float)
        rows = samples(t, motion(t))
        rows[4]["usable"] = False
        rows[4]["exclusion_reason"] = "source_identity_lost"
        rows[10]["time"] = rows[9]["time"]
        rows[10]["t_rel_s"] = rows[9]["t_rel_s"]
        result = analyse(rows, "DEEP")
        self.assertEqual(result["segmentation"]["status"], "unavailable")
        self.assertEqual(result["spectrum"]["status"], "unavailable")
        self.assertEqual(len(result["trajectory"]), 19)
        self.assertNotIn(4, result["accepted_indices"])
        self.assertIn(10, result["accepted_indices"])
        self.assertEqual(result["excluded_samples"][0]["input_index"], 4)
        self.assertEqual(result["exposure_motion"]["conditional_steady_drift"]["status"], "unavailable")

    def test_modes_do_not_import_scipy_or_escalate_for_a_jump(self):
        t = np.arange(120, dtype=float)
        xy = motion(t)
        xy[60:] += [7., 0.]
        actual_import = builtins.__import__

        def prohibit_scipy(name, *args, **kwargs):
            if name.startswith("scipy"):
                raise AssertionError("non-DEEP time-series analysis imported SciPy")
            return actual_import(name, *args, **kwargs)

        with patch("builtins.__import__", prohibit_scipy):
            for mode in ("QUICK", "STANDARD", "CAMPAIGN"):
                result = analyse(samples(t, xy), mode)
                self.assertEqual(result["spectrum"]["status"], "not_requested")
                self.assertEqual(result["allan"]["status"], "not_requested")
                self.assertEqual(result["segmentation"]["sensitivity"]["status"], "not_requested")
                self.assertEqual(result["exposure_motion"]["integration"]["status"], "not_requested")
                self.assertTrue(result["events"])
                if mode == "QUICK":
                    self.assertEqual(result["events"][0]["kind"], "possible_step")
                    self.assertNotIn("estimated_jump_px", result["events"][0])

    def test_cancellation_callback_is_not_swallowed(self):
        t = np.arange(80, dtype=float)

        def cancel():
            raise RuntimeError("safe cancellation requested")

        with self.assertRaisesRegex(RuntimeError, "safe cancellation"):
            analyse_timeseries(samples(t, motion(t)), {"mode": "DEEP"}, checkpoint=cancel)


class SamplingDiagnostics(unittest.TestCase):
    def test_fft_peak_density_and_resolution_recover_injected_sinusoid(self):
        t = np.arange(512, dtype=float) * .2
        frequency = .3125
        xy = motion(t, (.025, -.02))
        xy[:, 0] += 1.8 * np.sin(2 * np.pi * frequency * t)
        xy[:, 1] += .9 * np.cos(2 * np.pi * frequency * t)
        result = analyse(samples(t, xy, exposure=.01), "DEEP")
        self.assertEqual(result["events"], [])
        self.assertEqual(result["spectrum"]["status"], "available")
        spectrum = result["spectrum"]["segments"][0]
        self.assertEqual(spectrum["method"], "hann_one_sided_fft_psd")
        self.assertEqual(spectrum["psd_density_status"], "available")
        self.assertAlmostEqual(spectrum["peak"]["frequency_hz"], frequency,
                               delta=spectrum["detection_limits"]["rayleigh_resolution_hz"])
        self.assertAlmostEqual(spectrum["detection_limits"]["rayleigh_resolution_hz"], 1 / (t[-1] - t[0]), delta=1e-8)
        df = spectrum["detection_limits"]["frequency_grid_spacing_hz"]
        integrated_power = np.sum(np.array(spectrum["power_xy"]), axis=0) * df
        np.testing.assert_allclose(integrated_power, np.array([1.8**2, .9**2]) / 2, rtol=.08)
        self.assertFalse(spectrum["exposure_response"]["deconvolution_performed"])

    def test_irregular_lomb_scargle_peak_and_allan_withholding(self):
        t = np.cumsum(1 + .16 * np.sin(np.arange(256) * .71))
        t -= t[0]
        frequency = .065
        xy = motion(t)
        xy[:, 0] += 1.6 * np.sin(2 * np.pi * frequency * t)
        xy[:, 1] += .8 * np.cos(2 * np.pi * frequency * t)
        result = analyse(samples(t, xy), "DEEP")
        self.assertEqual(result["spectrum"]["status"], "available")
        spectrum = result["spectrum"]["segments"][0]
        self.assertEqual(spectrum["method"], "generalized_lomb_scargle_periodogram")
        self.assertEqual(spectrum["psd_density_status"], "unavailable")
        self.assertIsNone(spectrum["detection_limits"]["nominal_nyquist_hz"])
        self.assertAlmostEqual(spectrum["peak"]["frequency_hz"], frequency,
                               delta=spectrum["detection_limits"]["rayleigh_resolution_hz"])
        self.assertEqual(result["allan"]["status"], "unavailable")
        self.assertIn("Irregular cadence", result["allan"]["segments"][0]["reason"])

    def test_irregular_sampling_without_scipy_withholds_instead_of_resampling(self):
        t = np.cumsum(1 + .15 * np.sin(np.arange(96) * .7))
        t -= t[0]
        xy = motion(t)
        xy[:, 0] += np.sin(2 * np.pi * .08 * t)
        actual_import = builtins.__import__

        def unavailable_scipy(name, *args, **kwargs):
            if name.startswith("scipy"):
                raise ImportError("offline SciPy prerequisite unavailable")
            return actual_import(name, *args, **kwargs)

        with patch("builtins.__import__", unavailable_scipy):
            result = analyse(samples(t, xy), "DEEP")
        self.assertEqual(result["spectrum"]["status"], "unavailable")
        spectrum = result["spectrum"]["segments"][0]
        self.assertIn("SciPy", spectrum["reason"])
        self.assertNotIn("frequencies_hz", spectrum)
        self.assertEqual(len(result["trajectory"]), 96)

    def test_accumulated_cadence_error_uses_actual_time_lomb_grid(self):
        dt = np.r_[np.full(512, .99), np.full(512, 1.01)]
        t = np.r_[0., np.cumsum(dt)]
        xy = motion(t)
        frequency = .08
        xy[:, 0] += 1.6 * np.sin(2 * np.pi * frequency * t)
        result = analyse(samples(t, xy), "DEEP")
        self.assertEqual(result["events"], [])
        spectrum = result["spectrum"]["segments"][0]
        self.assertEqual(spectrum["status"], "available")
        self.assertLess(spectrum["detection_limits"]["max_relative_cadence_deviation"], .02)
        self.assertGreater(spectrum["detection_limits"]["max_uniform_grid_error_samples"], 4.)
        self.assertEqual(spectrum["method"], "generalized_lomb_scargle_periodogram")
        self.assertAlmostEqual(spectrum["peak"]["frequency_hz"], frequency,
                               delta=spectrum["detection_limits"]["rayleigh_resolution_hz"])
        self.assertEqual(result["allan"]["status"], "unavailable")

    def test_duration_and_sample_limits_withhold_without_zero_models(self):
        t = np.arange(8, dtype=float)
        result = analyse(samples(t, motion(t)), "DEEP", spectrum_min_samples=8)
        self.assertEqual(result["spectrum"]["status"], "unavailable")
        spectrum = result["spectrum"]["segments"][0]
        self.assertIn("Insufficient duration", spectrum["reason"])
        self.assertNotIn("peak", spectrum)
        self.assertNotIn("frequencies_hz", spectrum)
        self.assertEqual(result["allan"]["status"], "unavailable")
        tiny = analyse(samples(t[:3], motion(t[:3])), "DEEP")
        self.assertEqual(tiny["segmentation"]["status"], "unavailable")
        self.assertEqual(tiny["segments"], [])
        self.assertEqual(len(tiny["trajectory"]), 3)

    def test_joint_allan_white_noise_scale_and_averaging_law(self):
        t = np.arange(512, dtype=float)
        rng = np.random.default_rng(302)
        x_noise = rng.normal(0, .8, len(t))
        y_noise = .5 * x_noise + rng.normal(0, .3, len(t))
        xy = motion(t) + np.column_stack([x_noise, y_noise])
        result = analyse(samples(t, xy), "DEEP")
        self.assertEqual(result["events"], [])
        allan = result["allan"]["segments"][0]
        self.assertEqual(allan["status"], "available")
        rows = allan["rows"]
        self.assertAlmostEqual(rows[0]["adev_x_px"], .8, delta=.09)
        self.assertAlmostEqual(rows[0]["adev_y_px"], .5, delta=.07)
        self.assertAlmostEqual(rows[0]["joint_allan_covariance_px2"][0][1], .32, delta=.075)
        self.assertLess(rows[2]["adev_x_px"], rows[0]["adev_x_px"] * .65)
        self.assertEqual(rows[2]["tau_s"], 4.)
        self.assertGreaterEqual(rows[-1]["disjoint_pair_count"], 8)
        self.assertIsNone(allan["ci95"])

    def test_correlated_jitter_allan_exposes_nonwhite_timescale(self):
        t = np.arange(1024, dtype=float)
        rng = np.random.default_rng(522)
        jitter = np.zeros((len(t), 2))
        for i in range(1, len(t)):
            jitter[i] = .8 * jitter[i - 1] + rng.normal(0, .24, 2)
        result = analyse(samples(t, motion(t) + jitter), "DEEP")
        self.assertEqual(result["events"], [])
        rows = result["allan"]["segments"][0]["rows"]
        self.assertGreater(rows[2]["adev_x_px"], rows[0]["adev_x_px"] * 1.1)
        self.assertEqual(result["spectrum"]["status"], "available")


class ExposureIntegration(unittest.TestCase):
    def test_linear_trace_exact_mean_joint_covariance_and_bounds(self):
        t = np.arange(0, 8.125, .125)
        xy = motion(t, (2., -1.))
        result = integrate_exposure_trace(trace(t, xy), EPOCH + 2.1, EPOCH + 4.1)
        self.assertEqual(result["status"], "available")
        np.testing.assert_allclose(result["mean_position_px"], [106.2, 196.9], atol=1e-6)
        expected = np.outer([2., -1.], [2., -1.]) * 2**2 / 12
        np.testing.assert_allclose(result["covariance_px2"], expected, atol=1e-6)
        self.assertAlmostEqual(result["rms_motion_px"], math.sqrt(np.trace(expected)), delta=1e-6)
        self.assertAlmostEqual(result["path_length_px"], 2 * math.sqrt(5), delta=1e-6)
        np.testing.assert_allclose(result["x_range_px"], [104.2, 108.2], atol=1e-6)

    def test_triangle_trace_closed_form_retains_reversal_motion(self):
        t = np.arange(0, 2.125, .125)
        x = 1 - np.abs(t - 1)
        xy = np.column_stack([x, 2 * x])
        result = integrate_exposure_trace(trace(t, xy), EPOCH, EPOCH + 2)
        self.assertEqual(result["status"], "available")
        np.testing.assert_allclose(result["mean_position_px"], [.5, 1.], atol=1e-12)
        np.testing.assert_allclose(result["covariance_px2"], np.outer([1., 2.], [1., 2.]) / 12, atol=1e-12)
        self.assertAlmostEqual(result["path_length_px"], 2 * math.sqrt(5), delta=1e-12)
        self.assertGreater(result["rms_motion_px"], .6)
        self.assertEqual(result["x_range_px"], [0., 1.])

    def test_corner_trace_closed_form_cross_covariance(self):
        t = np.arange(0, 2.125, .125)
        xy = np.column_stack([np.minimum(t, 1), np.maximum(t - 1, 0)])
        result = integrate_exposure_trace(trace(t, xy), EPOCH, EPOCH + 2)
        self.assertEqual(result["status"], "available")
        np.testing.assert_allclose(result["mean_position_px"], [.75, .25], atol=1e-12)
        np.testing.assert_allclose(result["covariance_px2"], [[5 / 48, 1 / 16], [1 / 16, 5 / 48]], atol=1e-12)

    def test_sparse_centroids_only_report_conditional_steady_drift(self):
        t = np.arange(80, dtype=float)
        result = analyse(samples(t, motion(t, (.4, -.2)), exposure=2.), "DEEP")
        exposure = result["exposure_motion"]
        self.assertEqual(exposure["integration"]["status"], "unavailable")
        self.assertEqual(exposure["total_blur_status"], "unavailable")
        contribution = exposure["conditional_steady_drift"]["exposures"][20]
        self.assertEqual(contribution["status"], "available")
        np.testing.assert_allclose(contribution["axis_extent_px"], [.8, .4], atol=1e-10)
        expected = np.outer([.4, -.2], [.4, -.2]) * 4 / 12
        np.testing.assert_allclose(contribution["motion_covariance_px2"], expected, atol=1e-10)
        self.assertIn("not_total_blur", contribution["scope"])

    def test_exposure_average_can_hide_large_motion_but_trace_recovers_it(self):
        t = np.arange(0, 80.025, .025)
        true_x = np.sin(2 * np.pi * t)
        instantaneous = np.column_stack([true_x, np.zeros_like(t)])
        frame_t = np.arange(1, 80, dtype=float)
        rows = samples(frame_t, np.zeros((len(frame_t), 2)), exposure=1.)
        result = analyse_timeseries(rows, {"mode": "DEEP"}, exposure_trace=trace(t, instantaneous, max_gap_s=.026))
        exposure = result["exposure_motion"]
        self.assertEqual(exposure["integration"]["status"], "available")
        measured = exposure["integration"]["exposures"][20]
        self.assertAlmostEqual(measured["mean_position_px"][0], 0, delta=1e-7)
        self.assertAlmostEqual(measured["covariance_px2"][0][0], .5, delta=.003)
        self.assertGreater(measured["path_length_px"], 3.9)
        self.assertEqual(exposure["conditional_steady_drift"]["exposures"][20]["path_length_px"], 0.)
        self.assertEqual(exposure["total_blur_status"], "unavailable")
        self.assertEqual(exposure["within_exposure_motion_status"], "available")

    def test_gaps_incomplete_coverage_and_sparse_trace_withhold(self):
        t = np.r_[np.arange(0, 1.125, .125), np.arange(2, 3.125, .125)]
        complete_elsewhere = trace(t, motion(t))
        valid = integrate_exposure_trace(complete_elsewhere, EPOCH, EPOCH + 1)
        self.assertEqual(valid["status"], "available")
        gap = integrate_exposure_trace(complete_elsewhere, EPOCH + .5, EPOCH + 2.5)
        self.assertEqual(gap["status"], "unavailable")
        self.assertIn("gap", gap["reason"].lower())
        incomplete = integrate_exposure_trace(complete_elsewhere, EPOCH - .1, EPOCH + 1)
        self.assertEqual(incomplete["status"], "unavailable")
        self.assertNotIn("covariance_px2", incomplete)
        sparse = integrate_exposure_trace(trace([0, 1], [[0, 0], [2, 0]], max_gap_s=2), EPOCH, EPOCH + 1)
        self.assertEqual(sparse["status"], "unavailable")
        self.assertNotIn("covariance_px2", sparse)

    def test_utc_epoch_roundoff_does_not_create_a_nominal_trace_gap(self):
        t = np.arange(21, dtype=float) * .1
        registered = trace(t, motion(t, (2., -1.)), max_gap_s=.1)
        result = integrate_exposure_trace(registered, EPOCH + .4, EPOCH + 1.6)
        self.assertEqual(result["status"], "available")
        self.assertGreater(result["max_gap_s_in_interval"], .1)
        self.assertGreater(result["time_roundoff_tolerance_s"], 1e-7)
        np.testing.assert_allclose(result["covariance_px2"], np.outer([2., -1.], [2., -1.]) * 1.2**2 / 12, atol=1e-6)
        missing = copy.deepcopy(registered)
        missing["samples"].pop(8)
        withheld = integrate_exposure_trace(missing, EPOCH + .4, EPOCH + 1.6)
        self.assertEqual(withheld["status"], "unavailable")
        self.assertIn("gap", withheld["reason"].lower())

    def test_equivalent_utc_exposure_bounds_snap_only_at_float_resolution(self):
        t = .2 + np.arange(9, dtype=float) * .025
        registered = trace(t, motion(t, (2., -1.)), max_gap_s=.026)
        requested_start = np.nextafter(EPOCH + float(t[0]), -np.inf)
        requested_end = EPOCH + float(t[-1])
        result = integrate_exposure_trace(registered, requested_start, requested_end)
        self.assertEqual(result["status"], "available")
        self.assertEqual(result["requested_exposure_interval"], [requested_start, requested_end])
        adjustment = result["endpoint_roundoff_adjustment_s"][0]
        self.assertGreater(adjustment, 0.)
        self.assertLessEqual(adjustment, result["coverage_roundoff_tolerance_s"][0])
        np.testing.assert_allclose(result["covariance_px2"], np.outer([2., -1.], [2., -1.]) * .2**2 / 12, atol=1e-6)
        real_missing = integrate_exposure_trace(registered, requested_start - 1e-4, requested_end)
        self.assertEqual(real_missing["status"], "unavailable")
        self.assertNotIn("covariance_px2", real_missing)

    def test_independence_registration_and_trace_quality_guards(self):
        t = np.arange(0, 2.125, .125)
        registered = trace(t, motion(t))
        for changed in ({"independent": False}, {"calibrated": False}, {"instantaneous": False},
                        {"registration_basis": ""}, {"coordinate_basis": "sensor_axes"}):
            result = integrate_exposure_trace({**registered, **changed}, EPOCH, EPOCH + 1)
            self.assertEqual(result["status"], "unavailable")
            self.assertNotIn("rms_motion_px", result)
        excluded = copy.deepcopy(registered)
        excluded["samples"][4]["usable"] = False
        self.assertEqual(integrate_exposure_trace(excluded, EPOCH, EPOCH + 1)["status"], "unavailable")
        duplicate = copy.deepcopy(registered)
        duplicate["samples"][3]["time"] = duplicate["samples"][2]["time"]
        self.assertEqual(integrate_exposure_trace(duplicate, EPOCH, EPOCH + 1)["status"], "unavailable")

    def test_partial_exposure_coverage_is_reported_not_called_full(self):
        frame_t = np.arange(20, dtype=float)
        trace_t = np.arange(0, 19.225, .025)
        result = analyse_timeseries(samples(frame_t, motion(frame_t)), {"mode": "DEEP"},
                                    exposure_trace=trace(trace_t, motion(trace_t), max_gap_s=.026))
        integration = result["exposure_motion"]["integration"]
        self.assertEqual(integration["status"], "available")
        self.assertTrue(integration["partial_coverage"])
        self.assertEqual(integration["n_integrated"], 19)
        self.assertEqual(integration["n_requested"], 20)
        self.assertEqual(integration["exposures"][0]["status"], "unavailable")
        self.assertNotIn("covariance_px2", integration["exposures"][0])


if __name__ == "__main__":
    unittest.main()
