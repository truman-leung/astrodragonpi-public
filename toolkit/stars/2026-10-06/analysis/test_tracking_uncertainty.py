"""Bounded numerical regressions; no raw captures or historical outputs are read.

Run with the project's NumPy/SciPy pinned environment. Coverage tests retain 64
independent 384-row datasets per noise law and add 64 independent 4096-row
datasets. Both check admitted-interval coverage and scale against empirical
error; only the long records carry a high-admission benchmark.
"""

import builtins
import math
import unittest
from unittest.mock import patch

import numpy as np

from tracking_inference import _fit, summarize_run
from tracking_math import robust_line
from tracking_uncertainty import estimate_motion, estimate_motion_family, project_uncertainty, _ou_whiten, _weighted_fit


def trajectory(seed=11, n=384, rho=.45, slope=(.13, -.07), scale=1.0,
               irregular=False, heteroscedastic=False, credible=False, name="source"):
    rng = np.random.default_rng(seed)
    dt = rng.uniform(.65, 1.35, n - 1) if irregular else np.ones(n - 1)
    relative = np.r_[0, np.cumsum(dt)]
    # Actual epoch float times are used to construct both truth and observations.
    times = 1_700_000_000.0 + relative
    relative = times - times[0]
    stationary = np.array([[.04, .032], [.032, .09]]) * scale**2
    lower = np.linalg.cholesky(stationary)
    noise = np.empty((n, 2))
    noise[0] = lower @ rng.normal(size=2)
    for i in range(1, n):
        decay = rho ** (relative[i] - relative[i - 1]) if rho else 0.0
        noise[i] = decay * noise[i - 1] + math.sqrt(1 - decay**2) * (lower @ rng.normal(size=2))
    factors = np.tile([.6, 1.8, 1.1, .8], (n + 3) // 4)[:n] if heteroscedastic else np.ones(n)
    noise *= factors[:, None]
    positions = np.array([120.0, 85.0]) + relative[:, None] * np.asarray(slope) + noise
    rows = []
    for i in range(n):
        row = dict(time=float(times[i]), t_rel_s=float(relative[i]), x=float(positions[i, 0]), y=float(positions[i, 1]),
                   usable=True, path=f"{name}/{i}.fits", frame_index=i, exposure=.1)
        if credible:
            row.update(centroid_covariance=(stationary * factors[i]**2).tolist(),
                       centroid_covariance_credible=True,
                       centroid_covariance_source="known synthetic marginal coordinate-noise covariance",
                       centroid_covariance_assumptions=["same estimator and coordinate units", "temporal dependence not independent frames"])
        rows.append(row)
    return rows, np.asarray(slope, dtype=float), noise


def settings(**extra):
    return dict(mode="STANDARD", bootstrap_replicates=199, seed=91, max_fit_pairs=2048, **extra)


def lower_binomial_tail(successes, trials, probability):
    return sum(math.comb(trials, k) * probability**k * (1 - probability)**(trials - k)
               for k in range(successes + 1))


def delayed_trajectory(seed, kind, n=384, delay=20):
    rows, _, _ = trajectory(seed=seed, n=n, rho=0)
    rng = np.random.default_rng(seed + 3000)
    z = rng.normal(size=n + delay)
    independent = rng.normal(size=n)
    for i, row in enumerate(rows):
        row["x"] = 120 + .13 * row["t_rel_s"] + .2 * (z[i + delay] + z[i] if kind == "marginal" else z[i + delay])
        row["y"] = 85 - .07 * row["t_rel_s"] + .2 * (z[i] if kind == "cross" else independent[i])
        if kind == "rotation":
            row["theta_rad"] = .0003 * row["t_rel_s"] + 1e-5 * z[i]
    return rows, z


class SharedBoundedMath(unittest.TestCase):
    def test_exact_theil_sen_matches_independent_pair_enumeration(self):
        rng = np.random.default_rng(51)
        t = 15 + np.cumsum(rng.uniform(.1, 1.2, 21))
        values = np.column_stack([.3 * (t - t[0]) + 7, -.8 * (t - t[0]) - 2]) + rng.normal(0, .05, (21, 2))
        values[8] += [12, -4]
        result = robust_line(t, values, max_pairs=500)
        expected = np.median([(values[j] - values[i]) / (t[j] - t[i])
                              for i in range(len(t)) for j in range(i + 1, len(t))], axis=0)
        np.testing.assert_allclose(result["slopes"], expected, atol=1e-13)
        np.testing.assert_allclose(result["intercepts"], np.median(values - (t - t[0])[:, None] * expected, axis=0))
        self.assertEqual(result["residuals"].shape, values.shape)
        self.assertEqual(result["pair_count"], 210)
        self.assertEqual(result["estimator"], "exact_theil_sen")
        self.assertEqual(result["time_origin"], t[0])

    def test_dense_work_is_pair_capped_and_deterministic(self):
        t = np.arange(40_000, dtype=float) * .02 + 150
        values = np.column_stack([3 + 2 * (t - t[0]), 4 - .3 * (t - t[0])])
        a, b = robust_line(t, values, 1024), robust_line(t, values, 1024)
        self.assertEqual(a["pair_count"], 1024)
        self.assertEqual(a["possible_pair_count"], 40_000 * 39_999 // 2)
        self.assertEqual(a["estimator"], "bounded_pair_theil_sen")
        self.assertEqual(a["slopes"], b["slopes"])
        np.testing.assert_allclose(a["slopes"], [2, -.3], atol=1e-12)
        np.testing.assert_allclose(a["intercepts"], [3, 4], atol=1e-10)
        points = [dict(time=float(t[i]), x=float(values[i, 0]), y=float(values[i, 1])) for i in range(10_000)]
        fit = _fit(points, 8, 512)
        self.assertEqual(fit["pair_count"], 512)
        self.assertAlmostEqual(fit["vx_px_s"], 2, places=10)
        self.assertIn("ols_vx_px_s", fit)

    def test_invalid_math_is_rejected_not_repaired(self):
        for t, values in (([0, 0], [1, 2]), ([1, 0], [1, 2]), ([0, 1], [1, float("nan")]),
                          ([0], [1]), ([0, 1], [[1], [2], [3]])):
            with self.subTest(t=t, values=values):
                with self.assertRaises(ValueError):
                    robust_line(t, values)
        with self.assertRaises(ValueError):
            robust_line([0, 1], [1, 2], 1)

    def test_summary_propagates_dense_pair_cap_and_original_row_indices(self):
        rows, truth, _ = trajectory(n=512, rho=0)
        summary = summarize_run(rows, dict(max_fit_pairs=256))
        self.assertEqual(summary["primary_fit"]["pair_count"], 256)
        self.assertEqual(summary["accepted_indices"], list(range(512)))
        self.assertAlmostEqual(summary["primary_fit"]["vx_px_s"], truth[0], delta=.003)


class JointMotionUncertainty(unittest.TestCase):
    def test_determinism_joint_covariance_and_distinct_input_groups(self):
        rows, truth, _ = trajectory()
        first, again = estimate_motion(rows, settings()), estimate_motion(rows, settings())
        self.assertEqual(first["status"], "available", first["reason"])
        self.assertEqual(first["statistical"], again["statistical"])
        stat = first["statistical"]
        self.assertEqual(np.asarray(stat["slope_draws"]).shape, (199, 2))
        self.assertEqual(np.asarray(stat["ci95"]).shape, (2, 2))
        self.assertGreater(np.asarray(stat["slope_covariance"])[0, 1], 0)
        np.testing.assert_allclose(stat["estimate"], truth, atol=.003)
        self.assertEqual(first["accepted_indices"], list(range(len(rows))))
        self.assertEqual(stat["resampling_unit"], "joint_temporal_block")
        distinct = [dict(row, path=f"another/{i}.fits") for i, row in enumerate(rows)]
        other = estimate_motion(distinct, settings())
        self.assertNotEqual(stat["draw_group"], other["statistical"]["draw_group"])
        self.assertNotEqual(stat["slope_draws"], other["statistical"]["slope_draws"])
        self.assertTrue(first["systematics"]["status"] == "unavailable")

    def test_rotation_is_kept_in_the_same_joint_draw(self):
        rows, truth, noise = trajectory(seed=45)
        omega = .0003
        for i, row in enumerate(rows):
            row["theta_rad"] = omega * row["t_rel_s"] + .002 * noise[i, 0]
        result = estimate_motion(rows, settings(), channels=("x", "y", "theta_rad"))
        self.assertEqual(result["status"], "available", result["reason"])
        draws = np.asarray(result["statistical"]["slope_draws"])
        np.testing.assert_allclose(draws[:, 2], omega + .002 * (draws[:, 0] - truth[0]), atol=2e-12)
        self.assertGreater(np.asarray(result["statistical"]["slope_covariance"])[0, 2], 0)

    def test_temporal_correlation_widens_intervals_not_sqrt_frames(self):
        white, _, _ = trajectory(seed=52, n=512, rho=0)
        correlated, _, _ = trajectory(seed=52, n=512, rho=.75)
        a, b = estimate_motion(white, settings()), estimate_motion(correlated, settings())
        self.assertEqual(a["status"], "available", a["reason"])
        self.assertEqual(b["status"], "available", b["reason"])
        width_a = np.diff(np.asarray(a["statistical"]["ci95"]), axis=1).ravel()
        width_b = np.diff(np.asarray(b["statistical"]["ci95"]), axis=1).ravel()
        self.assertGreater(float(np.mean(width_b / width_a)), 1.5)
        self.assertGreater(b["statistical"]["block_duration_s"], a["statistical"]["block_duration_s"])

    def test_irregular_actual_times_and_known_heteroscedasticity(self):
        rows, truth, _ = trajectory(seed=72, irregular=True, heteroscedastic=True, credible=True)
        result = estimate_motion(rows, settings())
        self.assertEqual(result["status"], "available", result["reason"])
        self.assertGreater(result["diagnostics"]["cadence_cv"], .1)
        self.assertIn("fixed_actual_times", result["statistical"]["irregular_cadence_handling"])
        self.assertEqual(result["wls"]["status"], "available")
        self.assertEqual(result["wls"]["covariance"]["reason"], "joint_temporal_block_sandwich")
        np.testing.assert_allclose(result["wls"]["slopes"], truth, atol=.004)
        # This fixture's row covariance is total marginal noise, not a separately
        # identified measurement-noise component; OU+measurement GLS must not
        # manufacture a positive shared variance by regularizing subtraction.
        self.assertEqual(result["gls"]["status"], "unavailable")

    def test_quick_omits_scipy_and_short_zero_or_flagged_data_withhold(self):
        rows, _, _ = trajectory(n=192)
        original_import = builtins.__import__

        def without_scipy(name, *args, **kwargs):
            if name.startswith("scipy"):
                raise AssertionError("QUICK imported SciPy")
            return original_import(name, *args, **kwargs)

        with patch("builtins.__import__", side_effect=without_scipy):
            quick = estimate_motion(rows, dict(mode="QUICK"))
        self.assertEqual(quick["statistical"]["status"], "not_requested")
        self.assertEqual(estimate_motion(rows[:24], settings())["status"], "unavailable")
        exact = [dict(row, x=2 + .1 * row["t_rel_s"], y=3 - .2 * row["t_rel_s"]) for row in rows]
        self.assertEqual(estimate_motion(exact, settings())["status"], "unavailable")
        flagged = [dict(row) for row in rows]
        flagged[32]["local_shift_flag"] = True
        result = estimate_motion(flagged, settings())
        self.assertEqual(result["status"], "unavailable")
        self.assertIn("flagged_shift", result["reason"])
        self.assertNotIn("slope_draws", result["statistical"])

    def test_inadmissible_covariance_timestamps_gaps_and_nonstationarity(self):
        rows, _, _ = trajectory(n=256, rho=.3)
        duplicate = [dict(row) for row in rows]
        duplicate[22]["time"] = duplicate[21]["time"]
        self.assertIn("duplicate", estimate_motion(duplicate, settings())["reason"])
        gap = [dict(row, time=row["time"] + (100 if i >= 128 else 0)) for i, row in enumerate(rows)]
        result = estimate_motion(gap, settings())
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(result["statistical"]["status"], "unavailable")
        self.assertNotIn("slope_draws", result["statistical"])
        regime = [dict(row, x=row["x"] + (0 if i < 128 else (i - 128) * .4)) for i, row in enumerate(rows)]
        self.assertEqual(estimate_motion(regime, settings())["status"], "unavailable")
        cov = [dict(row, centroid_covariance=[[1, 2], [2, 1]], centroid_covariance_credible=True,
                    centroid_covariance_source="invalid test", centroid_covariance_assumptions=["invalid test"])
               for row in rows]
        result = estimate_motion(cov, settings())
        self.assertEqual(result["wls"]["status"], "unavailable")
        self.assertIn("nonpositive", result["wls"]["reason"])
        widths = [dict(row, fwhm_x=2, fwhm_y=3, centroid_covariance=[[1, 0], [0, 1]]) for row in rows]
        self.assertEqual(estimate_motion(widths, settings())["wls"]["status"], "unavailable")
        too_short = settings()
        too_short["uncertainty"] = {"block_duration_s": .25}
        self.assertIn("requested_blocks_shorter", estimate_motion(rows, too_short)["reason"])
        inadequate_draws = settings()
        inadequate_draws["bootstrap_replicates"] = 64
        self.assertIn("100_joint_draws", estimate_motion(rows, inadequate_draws)["reason"])

    def test_exclusions_preserve_input_row_references_and_cancel_callback(self):
        rows, _, _ = trajectory(n=192, rho=.25)
        rows[5]["usable"] = False
        rows[5]["exclusion_reason"] = "source_loss"
        rows[7]["x"] = float("inf")
        result = estimate_motion(rows, settings())
        self.assertNotIn(5, result["accepted_indices"])
        self.assertNotIn(7, result["accepted_indices"])
        self.assertEqual({row["index"] for row in result["excluded_rows"]}, {5, 7})
        self.assertEqual(result["accepted_rows"][5]["index"], 6)
        calls = []

        def cancel():
            calls.append(True)
            raise InterruptedError("synthetic safe cancellation")

        with self.assertRaises(InterruptedError):
            estimate_motion(rows, settings(), checkpoint=cancel)
        self.assertEqual(len(calls), 1)


class DelayedJointDependence(unittest.TestCase):
    def test_later_marginal_peak_does_not_stop_at_two_white_lags(self):
        rows, _ = delayed_trajectory(1714, "marginal")
        out = estimate_motion(rows, settings())
        self.assertEqual(out["status"], "unavailable")
        diagnostics = out["diagnostics"]
        self.assertGreater(diagnostics["acf"][19]["correlation"][0], .3)
        self.assertIn(20, diagnostics["joint_lag_dependence_support"]["significant_lag_samples"])
        self.assertGreaterEqual(diagnostics["automatic_block_duration_s"], 80)
        self.assertIn("insufficient_effective_temporal_blocks", out["reason"])

    def test_directed_cross_axis_and_rotation_lags_with_white_marginals(self):
        for kind, channels, column in (("cross", ("x", "y"), 1),
                                       ("rotation", ("x", "y", "theta_rad"), 2)):
            rows, _ = delayed_trajectory(1715, kind)
            out = estimate_motion(rows, settings(), channels=channels)
            self.assertEqual(out["status"], "unavailable", kind)
            lag = out["diagnostics"]["acf"][19]
            self.assertGreater(lag["directed_cross_correlation"][0][column], .8)
            self.assertLess(abs(lag["correlation"][0]), .2)
            self.assertLess(abs(lag["correlation"][column]), .2)
            self.assertGreaterEqual(out["diagnostics"]["automatic_block_duration_s"], 80)


class SharedFrameMotionFamily(unittest.TestCase):
    def test_star_window_family_preserves_common_motion_and_duplicate_information(self):
        rows, truth, noise = trajectory(seed=713, n=384, rho=.3)
        other = [dict(row, x=300 + .09 * row["t_rel_s"] + 2 * noise[i, 0],
                      y=200 - .12 * row["t_rel_s"] + 2 * noise[i, 1])
                 for i, row in enumerate(rows)]
        family = estimate_motion_family({"primary": rows, "star:a": rows, "star:b": other,
                                          "window:0": rows[:192], "window:1": rows[192:]}, settings())
        self.assertEqual(family["status"], "available", family["reason"])
        self.assertTrue(family["complete"])
        members = family["members"]
        for member in members.values():
            self.assertEqual(member["statistical"]["draw_group"], family["draw_group"])
            self.assertEqual(member["statistical"]["draw_indices"], family["draw_indices"])
            self.assertEqual(member["statistical"]["cross_trajectory_draws"], "same_frame_joint_family")
        a = np.asarray(members["star:a"]["statistical"]["slope_draws"])
        primary = np.asarray(members["primary"]["statistical"]["slope_draws"])
        b = np.asarray(members["star:b"]["statistical"]["slope_draws"])
        np.testing.assert_allclose(a, primary, atol=1e-13)
        np.testing.assert_allclose(b, np.array([.09, -.12]) + 2 * (a - truth), atol=2e-12)
        # Counting the same observed information twice cannot produce sqrt(2)
        # precision: the duplicate source shares the actual realization.
        np.testing.assert_allclose(np.cov((primary + a).T / 2),
                                   members["primary"]["statistical"]["slope_covariance"], atol=1e-16)
        self.assertEqual(members["window:1"]["accepted_rows"][0]["frame_index"], 192)
        self.assertEqual(family["total_bootstrap_line_fits"], 5 * 199)

    def test_missing_member_prerequisites_and_conflicting_frame_identity_withhold(self):
        rows, _, _ = trajectory(seed=714, n=256, rho=.3)
        partial = estimate_motion_family({"primary": rows, "window:short": rows[:12]}, settings())
        self.assertEqual(partial["status"], "unavailable")
        self.assertFalse(partial["complete"])
        self.assertEqual(partial["members"]["primary"]["statistical"]["status"], "available")
        self.assertEqual(partial["members"]["window:short"]["statistical"]["status"], "unavailable")
        inconsistent = [dict(row, path=f"different_frame/{i}") for i, row in enumerate(rows)]
        invalid = estimate_motion_family({"primary": rows, "star:b": inconsistent}, settings())
        self.assertIn("inconsistent_frame_identity", invalid["reason"])
        self.assertTrue(all(member["statistical"]["status"] == "unavailable" for member in invalid["members"].values()))
        no_identity = [dict(row, path=None, frame_index=None) for row in rows]
        self.assertIn("same_frame_identity", estimate_motion_family({"primary": no_identity}, settings())["reason"])


    def test_directed_shared_source_lag_is_screened_before_joint_draws(self):
        a, z = delayed_trajectory(1716, "rotation")
        rng = np.random.default_rng(4717)
        b = [dict(row, x=300 + .09 * row["t_rel_s"] + .2 * z[i],
                  y=200 - .12 * row["t_rel_s"] + .2 * rng.normal())
             for i, row in enumerate(a)]
        # Each star's own XY residuals are white; the cross-star lag is not.
        self.assertEqual(estimate_motion(a, settings())["status"], "available")
        self.assertEqual(estimate_motion(b, settings())["status"], "available")
        family = estimate_motion_family({"star:a": a, "star:b": b}, settings())
        self.assertEqual(family["status"], "unavailable")
        self.assertIn("joint_cross_series_dependence_duration", family["reason"])
        lag_screen = family["joint_lag_screen"]
        self.assertGreaterEqual(lag_screen["dependence_support"]["duration_lower_bound_s"], 80)
        lag20 = next(row for row in lag_screen["lag_records"] if row["lag_samples"] == 20)
        self.assertGreater(lag20["directed_cross_correlation"][0][2], .8)
        self.assertTrue(all(member["statistical"]["status"] == "unavailable"
                            for member in family["members"].values()))


class WeightedGeneralizedModels(unittest.TestCase):
    def test_full_cross_channel_wls_and_ou_gls_match_bounded_dense_reference(self):
        rng = np.random.default_rng(441)
        t = np.cumsum(rng.uniform(.4, 1.4, 18))
        n, d = len(t), 2
        stationary = np.array([[.7, .3], [.3, 1.2]])
        measurement = np.asarray([np.array([[.03, .008], [.008, .05]]) * (1 + i % 3) for i in range(n)])
        values = rng.normal(size=(n, d))
        u = (t - np.mean(t)) / np.std(t)
        design = np.zeros((n, d, 4))
        design[:, :, :2] = np.eye(2)
        design[:, :, 2:] = u[:, None, None] * np.eye(2)
        flat = design.reshape(n * d, 4)
        block_measurement = np.zeros((n * d, n * d))
        for i in range(n):
            block_measurement[2*i:2*i+2, 2*i:2*i+2] = measurement[i]
        weighted_normal = flat.T @ np.linalg.solve(block_measurement, flat)
        expected_wls = np.linalg.solve(weighted_normal, flat.T @ np.linalg.solve(block_measurement, values.reshape(-1)))[2:] / np.std(t)
        actual_wls = _weighted_fit(t, values, measurement)[0]
        np.testing.assert_allclose(actual_wls, expected_wls, atol=1e-12)
        for known_measurement in (None, measurement):
            transformed, transformed_design, _ = _ou_whiten(t, values, design, stationary, 2.3, known_measurement)
            estimate = np.linalg.lstsq(transformed_design.reshape(n * d, 4), transformed.reshape(-1), rcond=None)[0]
            dense = np.kron(np.exp(-np.abs(t[:, None] - t[None, :]) / 2.3), stationary)
            if known_measurement is not None:
                dense += block_measurement
            reference = np.linalg.solve(flat.T @ np.linalg.solve(dense, flat), flat.T @ np.linalg.solve(dense, values.reshape(-1)))
            np.testing.assert_allclose(estimate, reference, atol=1e-11)

    def test_heteroscedastic_wls_improves_recovery_without_iid_precision(self):
        rng = np.random.default_rng(557)
        errors_robust, errors_wls = [], []
        for trial in range(24):
            n = 192
            t = np.arange(n, dtype=float)
            sigma = np.where(np.arange(n) % 4 == 0, .12, 2.5)
            covariance = np.asarray([np.array([[1, .5], [.5, 1.4]]) * s**2 for s in sigma])
            noise = np.einsum("nij,nj->ni", np.linalg.cholesky(covariance), rng.normal(size=(n, 2)))
            truth = np.array([.1, -.04])
            xy = t[:, None] * truth + noise
            rows = [dict(time=1700000000.0 + t[i], x=xy[i, 0], y=xy[i, 1], usable=True,
                         path=f"hetero{trial}/{i}", centroid_covariance=covariance[i].tolist(),
                         centroid_covariance_credible=True, centroid_covariance_source="known synthetic noise",
                         centroid_covariance_assumptions=["same measured coordinates"])
                    for i in range(n)]
            cfg = settings()
            cfg["bootstrap_replicates"] = 0
            out = estimate_motion(rows, cfg)
            self.assertEqual(out["wls"]["status"], "available")
            errors_robust.append(np.asarray(out["fit"]["slopes"]) - truth)
            errors_wls.append(np.asarray(out["wls"]["slopes"]) - truth)
            if out["wls"]["covariance"]["status"] == "available":
                self.assertEqual(out["wls"]["covariance"]["reason"], "joint_temporal_block_sandwich")
        self.assertLess(np.mean(np.asarray(errors_wls)**2), .2 * np.mean(np.asarray(errors_robust)**2))

    def test_endpoint_precision_cannot_turn_two_information_blocks_into_tight_ci(self):
        n, epsilon = 384, 1e-8
        rng = np.random.default_rng(1717)
        t = np.arange(n, dtype=float)
        variances = np.ones(n)
        variances[[0, -1]] = epsilon
        truth = np.array([.1, -.04])
        xy = np.array([120, 85]) + t[:, None] * truth + rng.normal(size=(n, 2)) * np.sqrt(variances)[:, None]
        rows = [dict(time=1700000000.0 + t[i], x=xy[i, 0], y=xy[i, 1], usable=True,
                     path=f"weighted_endpoint/{i}", frame_index=i,
                     centroid_covariance=(np.eye(2) * variances[i]).tolist(),
                     centroid_covariance_credible=True,
                     centroid_covariance_source="known endpoint-local measurement precision",
                     centroid_covariance_assumptions=["same coordinate estimator; temporal uncertainty is separate"])
                for i in range(n)]
        out = estimate_motion(rows, settings())
        wls = out["wls"]
        self.assertEqual(wls["status"], "available")
        self.assertLess(wls["weighted_information"]["effective_weighted_slope_blocks"], 3)
        self.assertGreater(wls["weighted_information"]["maximum_weighted_block_leverage"], .9)
        self.assertEqual(wls["covariance"]["status"], "unavailable")
        self.assertIn("insufficient_effective_weighted", wls["covariance"]["reason"])
        np.testing.assert_allclose(wls["slopes"], truth, atol=1e-5)

    def test_fitted_gls_has_actual_temporal_and_cross_axis_model_diagnostics(self):
        rows, truth, _ = trajectory(seed=160, n=768, rho=.65, irregular=True)
        out = estimate_motion(rows, settings())
        self.assertEqual(out["status"], "available", out["reason"])
        gls = out["gls"]
        self.assertEqual(gls["status"], "available", gls["reason"])
        self.assertGreater(gls["covariance_model"]["tau_s"], .3)
        self.assertLess(gls["covariance_model"]["tau_s"], 8)
        self.assertLessEqual(gls["covariance_model"]["calibration_samples"], 256)
        self.assertGreater(gls["covariance_model"]["stationary_covariance"][0][1], 0)
        self.assertEqual(gls["innovations"]["failed_diagnostics"], [])
        self.assertIn("not_plugin_white_noise", gls["covariance"]["reason"])
        np.testing.assert_allclose(gls["slopes"], truth, atol=.003)

    def test_gls_joint_pixels_and_radians_use_dimensionless_conditioning(self):
        rows, _, noise = trajectory(seed=2110, n=768, rho=.65, irregular=True)
        rng = np.random.default_rng(2111)
        angular_noise = rng.normal()
        omega = .00002
        for i, row in enumerate(rows):
            if i:
                elapsed = row["time"] - rows[i - 1]["time"]
                decay = .65**elapsed
                angular_noise = decay * angular_noise + math.sqrt(1 - decay**2) * rng.normal()
            row["theta_rad"] = omega * row["t_rel_s"] + 1e-6 * (angular_noise + noise[i, 0])
        out = estimate_motion(rows, settings(), channels=("x", "y", "theta_rad"))
        self.assertEqual(out["status"], "available", out["reason"])
        self.assertEqual(out["gls"]["status"], "available", out["gls"]["reason"])
        self.assertLess(out["gls"]["covariance_model"]["dimensionless_channel_scale"][2], 1e-4)
        self.assertAlmostEqual(out["gls"]["slopes"][2], omega, delta=3e-8)
        self.assertGreater(out["gls"]["covariance"]["slope_covariance"][2][2], 0)


class JointProjectionAndCoverage(unittest.TestCase):
    def test_saved_shared_off_draws_preserve_cross_pair_covariance(self):
        off_rows, _, _ = trajectory(seed=331, n=256, rho=.3, slope=(-1.1, .4), scale=2, name="off")
        a_rows, _, _ = trajectory(seed=332, n=256, rho=.3, slope=(.2, .1), scale=.04, name="onA")
        b_rows, _, _ = trajectory(seed=333, n=256, rho=.3, slope=(.25, .12), scale=.04, name="onB")
        off, a, b = [estimate_motion(rows, settings()) for rows in (off_rows, a_rows, b_rows)]
        for value in (off, a, b):
            self.assertEqual(value["status"], "available", value["reason"])
        o, av, bv = [value["statistical"]["estimate"] for value in (off, a, b)]
        pa, pb = project_uncertainty(a, off, av, o), project_uncertainty(b, off, bv, o)
        self.assertEqual(pa["status"], "available", pa["reason"])
        self.assertEqual(pb["status"], "available", pb["reason"])
        self.assertEqual(pa["shared_off_draw_indices"], pb["shared_off_draw_indices"])
        self.assertEqual(pa["shared_off_draw_group"], pb["shared_off_draw_group"])
        od, td = np.asarray(off["statistical"]["slope_draws"]), np.asarray(a["statistical"]["slope_draws"])
        p = td - od
        independent_arithmetic = -np.sum(od * p, axis=1) / np.sum(p**2, axis=1)
        np.testing.assert_allclose(pa["f_draws"], independent_arithmetic, atol=1e-14)
        self.assertGreater(np.corrcoef(pa["f_draws"], pb["f_draws"])[0, 1], .8)
        self.assertEqual(pa, project_uncertainty(a, off, av, o))
        residuals = np.asarray(pa["residual_draws"])
        np.testing.assert_allclose(np.sum(residuals * p, axis=1), 0, atol=1e-12)
        fixed = od + pa["f_point"] * p
        np.testing.assert_allclose(pa["fixed_f_residual_draws"], fixed)
        trial = project_uncertainty(a, off, av, o, fixed_f=.98)
        self.assertEqual(trial["status"], "available")
        self.assertEqual(trial["fixed_physical_speed_multiplier"], .98)
        self.assertEqual(trial["fixed_multiplier_basis"], "supplied_achievable_trial")
        expected_trial = od + .98 * p
        np.testing.assert_allclose(trial["fixed_f_residual_draws"], expected_trial)
        np.testing.assert_allclose(trial["fixed_f_residual_ci95"], np.quantile(expected_trial, [.025, .975], axis=0).T)
        np.testing.assert_allclose(trial["fixed_f_residual_covariance"], np.cov(expected_trial, rowvar=False))
        self.assertEqual(trial["shared_off_draw_indices"], pa["shared_off_draw_indices"])
        self.assertEqual(trial["f_draws"], pa["f_draws"])
        self.assertEqual(trial["residual_draws"], pa["residual_draws"])
        for invalid_trial in (0, -1, True, float("nan"), float("inf")):
            rejected = project_uncertainty(a, off, av, o, fixed_f=invalid_trial)
            self.assertEqual(rejected["status"], "unavailable")
            self.assertEqual(rejected["reason"], "invalid_fixed_physical_speed_multiplier")
        self.assertEqual(project_uncertainty(off, off, o, o)["status"], "unavailable")
        self.assertEqual(project_uncertainty(a, off, o, o)["status"], "unavailable")

    def test_monte_carlo_coverage_and_precision_over_two_noise_laws(self):
        # 64 independent paths for each law give binomial evidence. The exact
        # lower-tail check rejects substantial undercoverage at the 1% level;
        # it does not claim that a finite experiment proves exact 95% coverage.
        # A 384-row record need not retain eight leverage-effective blocks
        # after screening every supported lag. Keep its conditional coverage
        # checks, and add long records covering the configured 64-lag range for
        # the high-admission benchmark; neither screen nor admission is reduced.
        for sample_count, law in ((count, law) for count in (384, 4096)
                                  for law in ("correlated", "heteroscedastic_irregular")):
            with self.subTest(law=law, samples=sample_count):
                covered, jointly_covered, errors, widths = [], [], [], []
                available, withheld = 0, []
                for trial in range(64):
                    hetero = law == "heteroscedastic_irregular"
                    rows, truth, _ = trajectory(seed=9010 + trial, n=sample_count, rho=.6 if not hetero else .4,
                                                irregular=hetero, heteroscedastic=hetero, credible=hetero,
                                                name=f"coverage_{law}_{trial}")
                    cfg = settings()
                    cfg["bootstrap_replicates"] = 119
                    cfg["max_fit_pairs"] = 1024
                    out = estimate_motion(rows, cfg)
                    if out["status"] != "available":
                        diagnostics = out["diagnostics"]
                        withheld.append(dict(trial=trial, reason=out["reason"],
                            block_duration_s=diagnostics.get("block_duration_s"),
                            effective_blocks=diagnostics.get("effective_blocks"),
                            significant_lag_samples=diagnostics.get("joint_lag_dependence_support", {}).get("significant_lag_samples")))
                        continue
                    available += 1
                    stat = out["statistical"]
                    ci = np.asarray(stat["ci95"])
                    inside = (ci[:, 0] <= truth) & (truth <= ci[:, 1])
                    covered.append(inside)
                    jointly_covered.append(bool(np.all(inside)))
                    errors.append(np.asarray(stat["estimate"]) - truth)
                    widths.append((ci[:, 1] - ci[:, 0]) / 2)
                    self.assertGreaterEqual(np.linalg.eigvalsh(stat["slope_covariance"])[0], -1e-16)
                if sample_count == 4096:
                    with self.subTest(check="admission"):
                        self.assertGreaterEqual(available, 60, f"excessive model withholding for {law}: {withheld}")
                if available < 2:
                    self.fail(f"too few admitted paths to assess coverage/precision for {law}: {withheld}")
                successes = np.sum(covered, axis=0)
                for axis, count in enumerate(successes):
                    with self.subTest(check="marginal_coverage", axis=axis):
                        self.assertGreaterEqual(lower_binomial_tail(int(count), available, .95), .01,
                                                f"statistically material marginal undercoverage for {law}: {count}/{available}")
                with self.subTest(check="joint_coverage"):
                    self.assertGreaterEqual(lower_binomial_tail(sum(jointly_covered), available, .9), .01)
                empirical_se = np.std(errors, axis=0, ddof=1)
                nominal_halfwidth = np.mean(widths, axis=0)
                scale_ratio = nominal_halfwidth / (1.96 * empirical_se)
                with self.subTest(check="precision_lower_bound"):
                    self.assertTrue(np.all(scale_ratio > .65), scale_ratio)
                with self.subTest(check="precision_upper_bound"):
                    self.assertTrue(np.all(scale_ratio < 1.65), scale_ratio)
                # Both signs/errors remain in the calculation; unavailable paths
                # are counted, not silently replaced until an interval passes.
                with self.subTest(check="bias"):
                    self.assertTrue(np.all(np.abs(np.mean(errors, axis=0)) < 4 * empirical_se / math.sqrt(available)))


if __name__ == "__main__":
    unittest.main()
