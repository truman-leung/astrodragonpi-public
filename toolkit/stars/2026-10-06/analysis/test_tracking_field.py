"""Numerical injection/recovery for explicit matched-source field motion.

These fixtures are centroid trajectories generated from known transforms, not
mocked model outputs. Pixel/FITS extraction is exercised in the separate shared
injection suite. No archived observation or historical output is modified.
"""
from __future__ import annotations

import copy
import math
import unittest

import numpy as np

from tracking_field import analyse_field


POINTS = np.array([[70., 60.], [310., 60.], [70., 260.], [310., 260.], [190., 160.]])
SETTINGS = {"min_samples": 8, "window_s": 30., "min_window_span_s": 25., "target_px_s": .5,
            "mode": "STANDARD", "max_fit_pairs": 32768}
EPOCH = 1800000000.


def injected(points=POINTS, velocity=(.12, -.08), omega=.0007, times=None, perturb=None):
    points = np.asarray(points, dtype=float)
    times = np.arange(61., dtype=float) if times is None else np.asarray(times, dtype=float)
    origin = points.mean(axis=0)
    sources = {f"s{i}": [] for i in range(len(points))}
    for frame_index, t in enumerate(times):
        c, s = math.cos(omega * t), math.sin(omega * t)
        rotation = np.array([[c, -s], [s, c]])
        positions = origin + np.asarray(velocity) * t + (points - origin) @ rotation.T
        for source_index, (x, y) in enumerate(positions):
            source_id = f"s{source_index}"
            if perturb is not None:
                dx, dy = perturb(source_index, frame_index, t)
                x, y = x + dx, y + dy
            sources[source_id].append(dict(source_id=source_id, frame_index=frame_index,
                                          selected_index=frame_index, path=f"synthetic-frame-{frame_index}.fits",
                                          time=EPOCH + t, t_rel_s=float(t), x=float(x), y=float(y),
                                          usable=True, exclusion_reason="", exposure=.05))
    return sources, origin


def lose(sources, source_id, start):
    for row in sources[source_id][start:]:
        row.update(usable=False, exclusion_reason="source_identity_lost_no_automatic_reacquisition", x=None, y=None)


class FieldMotionRecovery(unittest.TestCase):
    def test_known_small_proper_rotation_and_origin_translation(self):
        rows, origin = injected(velocity=(.12, -.08), omega=.0007)
        untouched = copy.deepcopy(rows)
        result = analyse_field(rows, SETTINGS)
        self.assertEqual(rows, untouched)
        self.assertEqual(result["status"], "available")
        self.assertEqual(result["method"], "robust_proper_rigid_fixed_reference")
        np.testing.assert_allclose(result["geometry"]["reference_origin_px"], origin, atol=1e-12)
        fit = result["fit"]
        self.assertAlmostEqual(fit["vx_px_s"], .12, delta=1e-10)
        self.assertAlmostEqual(fit["vy_px_s"], -.08, delta=1e-10)
        self.assertAlmostEqual(fit["omega_rad_s"], .0007, delta=1e-12)
        self.assertIs(result["target"]["meets_point"], True)
        self.assertIs(result["target"]["whole_run_observed_point_pass"], True)
        self.assertIsNone(result["target"]["field_wide_pass"])
        for pose in result["poses"]:
            t = pose["t_rel_s"]
            self.assertTrue(pose["usable"])
            self.assertAlmostEqual(pose["x"], origin[0] + .12 * t, delta=1e-10)
            self.assertAlmostEqual(pose["y"], origin[1] - .08 * t, delta=1e-10)
            self.assertAlmostEqual(pose["theta_rad"], .0007 * t, delta=1e-12)
            self.assertEqual(pose["rotation_determinant"], 1.)
            self.assertLess(pose["residual_max_px"], 1e-9)
        for source_id, measured in rows.items():
            star = result["per_source"][source_id]
            self.assertEqual(len(star["trajectory"]), len(measured))
            self.assertEqual(star["fit"]["accepted_row_indices"], list(range(61)))
            np.testing.assert_allclose([[r["x"], r["y"]] for r in star["trajectory"]],
                                       [[r["x"], r["y"]] for r in measured], atol=0.)
            location = result["observed_locations"][source_id]
            self.assertIs(location["measured_point_pass"], True)
            self.assertIs(location["predicted_motion"]["meets_point"], True)
            self.assertIs(location["meets_point"], True)
            self.assertLess(location["predicted_motion"]["max_abs_axis_px_s"], .5)
            rx, ry = np.array([measured[0]["x"], measured[0]["y"]]) - origin
            # The corner velocities are monotone over this small injected arc.
            endpoint_velocities = [
                (.12 - .0007 * (rx * math.sin(angle) + ry * math.cos(angle)),
                 -.08 + .0007 * (rx * math.cos(angle) - ry * math.sin(angle)))
                for angle in (0., .0007 * 60.)
            ]
            for axis_index, axis in enumerate(("vx", "vy")):
                expected = sorted(v[axis_index] for v in endpoint_velocities)
                np.testing.assert_allclose(location["predicted_motion"][f"{axis}_range_px_s"],
                                           expected, atol=1e-10, rtol=0.)
        self.assertFalse(result["joint_model"]["causal_separation"])
        self.assertFalse(result["joint_model"]["source_error_is_measurement_noise"])
        self.assertIsNone(result["joint_model"]["precision_gain_from_source_count"])

    def test_irregular_actual_timestamps_not_frame_number(self):
        times = np.cumsum(np.r_[0., np.tile([.4, 1.7, .9], 12)])
        rows, _ = injected(velocity=(.31, -.17), omega=-.0006, times=times)
        fit = analyse_field(rows, SETTINGS)["fit"]
        self.assertAlmostEqual(fit["vx_px_s"], .31, delta=2e-8)
        self.assertAlmostEqual(fit["vy_px_s"], -.17, delta=2e-8)
        self.assertAlmostEqual(fit["omega_rad_s"], -.0006, delta=1e-10)
        self.assertAlmostEqual(fit["span_s"], times[-1], delta=1e-6)

    def test_rotation_opposed_stars_cannot_pass_at_center(self):
        rows, _ = injected(points=[[90., 160.], [290., 160.]], velocity=(0., 0.), omega=.009)
        result = analyse_field(rows, SETTINGS)
        self.assertTrue(result["target"]["center_point_pass"])
        self.assertFalse(result["target"]["meets_point"])
        self.assertAlmostEqual(result["fit"]["omega_rad_s"], .009, delta=1e-12)
        self.assertIn("two_source_rotation_no_outlier_redundancy", result["quality"]["flags"])
        for location in result["observed_locations"].values():
            self.assertFalse(location["predicted_motion"]["meets_point"])
            self.assertGreater(location["predicted_motion"]["max_abs_axis_px_s"], .5)
        self.assertTrue(all(w["meets_point"] is False for w in result["windows"]))

    def test_opposed_nonrigid_stars_preserve_failure_not_mean_success(self):
        rows, _ = injected(points=[[90., 160.], [290., 160.]], velocity=(0., 0.), omega=0.)
        for source_id, sign in (("s0", -1.), ("s1", 1.)):
            for row in rows[source_id]:
                row["x"] += sign * .8 * row["t_rel_s"]
        result = analyse_field(rows, SETTINGS)
        self.assertFalse(result["target"]["meets_point"])
        self.assertFalse(result["quality"]["rigid_model_adequate_for_all_sources"])
        self.assertGreater(result["quality"]["n_withheld_poses"], 40)
        self.assertAlmostEqual(result["per_source"]["s0"]["fit"]["vx_px_s"], -.8, delta=1e-10)
        self.assertAlmostEqual(result["per_source"]["s1"]["fit"]["vx_px_s"], .8, delta=1e-10)
        self.assertEqual(len(result["per_source"]["s0"]["trajectory"]), 61)

    def test_compact_geometry_explicit_fixed_single_source_fallback(self):
        rows, _ = injected(points=[[100., 100.], [100.1, 100.], [100., 100.1]], omega=.01)
        result = analyse_field(rows, SETTINGS)
        self.assertFalse(result["geometry"]["rotation_identifiable"])
        self.assertEqual(result["geometry"]["reason"], "insufficient_spatial_baseline")
        self.assertEqual(result["method"], "fixed_single_source_fallback")
        self.assertIsNone(result["fit"]["omega_rad_s"])
        self.assertIsNone(result["target"]["meets_point"])
        self.assertFalse(result["quality"]["field_assessment_eligible"])
        self.assertTrue(all(p["theta_rad"] is None for p in result["poses"]))
        self.assertTrue(all(p.get("single_source_id") == "s0" for p in result["poses"]))

    def test_true_single_source_has_no_fabricated_zero_rotation(self):
        rows, origin = injected(points=[[150., 140.]], velocity=(.2, -.3), omega=0.)
        result = analyse_field(rows, SETTINGS)
        self.assertAlmostEqual(result["fit"]["vx_px_s"], .2, delta=1e-10)
        self.assertAlmostEqual(result["fit"]["vy_px_s"], -.3, delta=1e-10)
        self.assertIsNone(result["fit"]["omega_rad_s"])
        self.assertTrue(result["target"]["meets_point"])
        self.assertEqual(result["target"]["assessment_basis"], "single_observed_source_only")
        self.assertIsNone(result["target"]["field_wide_pass"])
        self.assertEqual(result["joint_model"]["status"], "unavailable")
        np.testing.assert_allclose(result["geometry"]["reference_origin_px"], origin)

    def test_missing_reference_anchor_does_not_move_origin_or_jump_mean(self):
        rows, origin = injected(velocity=(.12, -.08), omega=.0007)
        lose(rows, "s0", 30)
        result = analyse_field(rows, SETTINGS)
        self.assertEqual(result["geometry"]["reference_frame_index"], 0)
        np.testing.assert_allclose(result["geometry"]["reference_origin_px"], origin, atol=1e-12)
        for pose in result["poses"]:
            self.assertTrue(pose["usable"])
            self.assertAlmostEqual(pose["x"], origin[0] + .12 * pose["t_rel_s"], delta=1e-10)
            self.assertAlmostEqual(pose["theta_rad"], .0007 * pose["t_rel_s"], delta=1e-12)
        self.assertNotIn("s0", result["poses"][40]["source_ids"])
        self.assertAlmostEqual(result["fit"]["vx_px_s"], .12, delta=1e-10)
        self.assertIsNone(result["target"]["meets_point"])
        self.assertFalse(result["quality"]["complete_source_coverage"])
        self.assertEqual(len(result["per_source"]["s0"]["trajectory"]), 61)
        self.assertIsNone(result["per_source"]["s0"]["trajectory"][40]["x"])

    def test_one_remaining_member_is_not_mixed_into_rigid_origin_trajectory(self):
        rows, _ = injected()
        for source_id in ("s0", "s1", "s2", "s3"):
            lose(rows, source_id, 40)
        result = analyse_field(rows, SETTINGS)
        later = result["poses"][45]
        self.assertFalse(later["usable"])
        self.assertIsNone(later["x"])
        self.assertIsNone(later["theta_rad"])
        self.assertEqual(later["single_source_fallback"]["source_id"], "s4")
        self.assertIsNone(later["single_source_fallback"]["theta_rad"])
        self.assertEqual(result["fit"]["accepted_pose_indices"], list(range(40)))
        self.assertEqual(result["per_source"]["s4"]["fit"]["n"], 61)
        self.assertIsNone(result["target"]["meets_point"])

    def test_later_new_member_cannot_install_differently_timed_reference(self):
        rows, _ = injected(points=POINTS[:4])
        for row in rows["s3"][:30]:
            row.update(usable=False, exclusion_reason="not_observed", x=None, y=None)
        for source_id in ("s0", "s1", "s2"):
            lose(rows, source_id, 30)
        result = analyse_field(rows, SETTINGS)
        self.assertEqual(result["geometry"]["reference_source_ids"], ["s0", "s1", "s2"])
        self.assertEqual(result["geometry"]["unreferenced_source_ids"], ["s3"])
        self.assertIsNone(result["observed_locations"]["s3"]["reference_position_px"])
        self.assertEqual(result["observed_locations"]["s3"]["predicted_motion"]["status"], "unavailable")
        self.assertTrue(all(not p["usable"] for p in result["poses"][30:]))
        self.assertEqual(len(result["per_source"]["s3"]["trajectory"]), 61)
        self.assertIsNone(result["target"]["meets_point"])

    def test_spatial_outlier_recovery_preserves_source_and_frame_residual(self):
        rows, origin = injected(perturb=lambda star, frame, t: (80., -55.) if star == 4 and frame == 20 else (0., 0.))
        result = analyse_field(rows, SETTINGS)
        pose = result["poses"][20]
        self.assertTrue(pose["usable"])
        self.assertEqual(pose["outlier_source_ids"], ["s4"])
        self.assertAlmostEqual(pose["x"], origin[0] + .12 * 20, delta=1e-10)
        self.assertAlmostEqual(pose["theta_rad"], .0007 * 20, delta=1e-12)
        self.assertAlmostEqual(result["fit"]["omega_rad_s"], .0007, delta=1e-12)
        residual = result["per_source"]["s4"]["residuals"][20]
        self.assertFalse(residual["included_in_pose"])
        self.assertAlmostEqual(residual["dx_px"], 80., delta=1e-10)
        self.assertAlmostEqual(residual["dy_px"], -55., delta=1e-10)
        self.assertEqual(result["per_source"]["s4"]["trajectory"][20]["x"], rows["s4"][20]["x"])
        self.assertTrue(result["per_source"]["s4"]["trajectory"][20]["usable"])
        self.assertEqual(result["per_source"]["s4"]["fit"]["n"], 61)
        self.assertIsNone(result["target"]["meets_point"])
        self.assertFalse(result["quality"]["rigid_model_adequate_for_all_sources"])

    def test_source_specific_motion_not_assigned_a_mechanical_cause(self):
        rows, _ = injected(perturb=lambda star, frame, t: (.7 * t, 0.) if star == 4 else (0., 0.))
        result = analyse_field(rows, SETTINGS)
        source = result["joint_model"]["source_diagnostics"]["s4"]
        self.assertAlmostEqual(source["residual_motion_fit"]["vx_px_s"], .7, delta=.01)
        self.assertTrue(source["residual_velocity_exceeds_tolerance"])
        self.assertFalse(result["joint_model"]["causal_separation"])
        self.assertFalse(result["target"]["meets_point"])
        self.assertIn("source_specific_residual_motion", result["quality"]["flags"])

    def test_covariance_weights_require_credible_provenance_not_profile_widths(self):
        rows, _ = injected()
        for star in rows.values():
            for row in star:
                row.update(centroid_covariance=[[.04, .01], [.01, .09]], profile_width_px=4.)
        result = analyse_field(rows, SETTINGS)
        self.assertEqual(result["weighting"]["status"], "unavailable")
        for star in rows.values():
            for row in star:
                row.update(centroid_covariance_credible=True, centroid_covariance_source="known synthetic independent centroid noise",
                           centroid_covariance_assumptions=["Specified finite SPD marginal covariance; cross-source independence assumed only for comparison"])
        result = analyse_field(rows, SETTINGS)
        self.assertEqual(result["weighting"]["status"], "available")
        self.assertEqual(result["weighting"]["primary"], "robust_unweighted")
        weighted = result["poses"][10]["weighted_comparison"]
        self.assertEqual(weighted["status"], "available")
        self.assertIsNone(weighted["parameter_covariance"])
        self.assertFalse(weighted["primary_estimator_changed"])
        self.assertNotIn("centroid_covariance", result["poses"][10])
        self.assertLess(np.linalg.norm(weighted["delta_from_unweighted_translation_px"]), 1e-8)
        self.assertLess(abs(weighted["delta_from_unweighted_theta_rad"]), 1e-10)

    def test_window_bounds_real_span_and_individual_star_paths(self):
        rows, _ = injected()
        result = analyse_field(rows, SETTINGS)
        self.assertEqual(len(result["windows"]), 2)
        first, last = result["windows"]
        self.assertEqual((first["nominal_start_s"], first["nominal_end_s"], first["span_s"]), (0., 30., 29.))
        self.assertEqual((last["nominal_start_s"], last["nominal_end_s"], last["span_s"]), (30., 60., 30.))
        self.assertEqual((first["actual_start_s"], first["actual_end_s"]), (0., 29.))
        self.assertEqual((last["actual_start_s"], last["actual_end_s"]), (30., 60.))
        self.assertEqual(first["accepted_pose_indices"], list(range(30)))
        self.assertEqual(last["accepted_pose_indices"], list(range(30, 61)))
        self.assertEqual(last["accepted_pose_indices"][-1], 60)
        self.assertTrue(first["coverage_complete"])
        self.assertTrue(last["coverage_complete"])
        for window in result["windows"]:
            self.assertEqual(set(window["observed_locations"]), set(rows))
            self.assertIs(window["meets_point"], True)
            self.assertAlmostEqual(window["fit"]["omega_rad_s"], .0007, delta=1e-12)
            self.assertTrue(window["eligible_duration"])
            self.assertEqual(window["fit"]["span_s"], window["span_s"])
            self.assertAlmostEqual(window["fit"]["theta_at_fit_start_rad"],
                                   .0007 * window["actual_start_s"], delta=1e-12)
            for source_id, fit in window["per_source_fits"].items():
                self.assertEqual(fit["accepted_row_indices"], window["accepted_pose_indices"])
                self.assertEqual(window["accepted_row_indices"][source_id], window["accepted_pose_indices"])
                self.assertEqual(fit["span_s"], window["span_s"])
                self.assertEqual(fit["fit_start_time"], EPOCH + window["actual_start_s"])
                self.assertEqual(fit["fit_end_time"], EPOCH + window["actual_end_s"])
                location = window["observed_locations"][source_id]
                self.assertIs(location["measured_point_pass"], True)
                self.assertIs(location["predicted_motion"]["meets_point"], True)
                self.assertIs(location["meets_point"], True)

    def test_explicit_source_identity_mismatch_remains_excluded(self):
        rows, _ = injected()
        rows["s0"][20]["source_id"] = "replacement"
        result = analyse_field(rows, SETTINGS)
        star = result["per_source"]["s0"]
        self.assertNotIn(20, star["accepted_indices"])
        self.assertIn("source_identity_disagrees_with_explicit_map", star["trajectory"][20]["field_exclusion_reasons"])
        self.assertIsNone(result["target"]["meets_point"])
        self.assertTrue(result["poses"][20]["usable"])
        self.assertNotIn("s0", result["poses"][20]["source_ids"])

    def test_duplicate_time_withholds_fit_without_removing_rows(self):
        rows, _ = injected()
        for star in rows.values():
            star[20]["time"] = star[19]["time"]
            star[20]["t_rel_s"] = star[19]["t_rel_s"]
        result = analyse_field(rows, SETTINGS)
        self.assertIsNone(result["fit"])
        self.assertEqual(result["fit_reason"], "duplicate_or_nonincreasing_accepted_timestamps")
        self.assertTrue(all(len(star["trajectory"]) == 61 for star in result["per_source"].values()))
        self.assertIsNone(result["target"]["meets_point"])

    def test_geometry_and_budget_options_validate_direct_api(self):
        rows, _ = injected(times=np.arange(9.))
        for key, bad in (("field_min_sources", 1), ("field_min_sources", True), ("field_max_hypotheses", 1),
                         ("field_max_iterations", 0), ("field_min_baseline_px", 0),
                         ("field_residual_threshold_px", float("nan")), ("field_min_inlier_fraction", .5),
                         ("field_min_inlier_fraction", 1.1), ("max_fit_pairs", 1.5)):
            with self.subTest(key=key, bad=bad), self.assertRaises(ValueError):
                analyse_field(rows, {**SETTINGS, key: bad})

    def test_safe_cancellation_during_initial_row_preparation(self):
        rows, _ = injected()
        calls = 0

        def checkpoint():
            nonlocal calls
            calls += 1
            if calls == 12:
                raise InterruptedError("cancelled by observing budget")

        with self.assertRaisesRegex(InterruptedError, "observing budget"):
            analyse_field(rows, SETTINGS, checkpoint=checkpoint)
        self.assertEqual(calls, 12)

    def test_hypothesis_work_cap_and_no_sources_explicit(self):
        rows, _ = injected()
        result = analyse_field(rows, {**SETTINGS, "field_max_hypotheses": 2})
        self.assertTrue(all(p["hypothesis_count"] <= 2 for p in result["poses"]))
        self.assertAlmostEqual(result["fit"]["omega_rad_s"], .0007, delta=1e-12)
        empty = analyse_field({}, SETTINGS)
        self.assertEqual(empty["status"], "unavailable")
        self.assertIsNone(empty["fit"])
        self.assertIsNone(empty["geometry"]["reference_origin_px"])
        self.assertEqual(empty["poses"], [])
        self.assertIsNone(empty["target"]["meets_point"])

    def test_opposed_time_regimes_do_not_average_into_field_success(self):
        rows, _ = injected(velocity=(0., 0.), omega=0.)
        for star in rows.values():
            for row in star:
                t = row["t_rel_s"]
                row["x"] += .8 * min(t, 60. - t)
        result = analyse_field(rows, SETTINGS)
        self.assertAlmostEqual(result["fit"]["vx_px_s"], 0., delta=1e-10)
        self.assertIs(result["target"]["whole_run_observed_point_pass"], True)
        for location in result["observed_locations"].values():
            self.assertAlmostEqual(location["fit"]["vx_px_s"], 0., delta=1e-10)
            self.assertIs(location["measured_point_pass"], True)
            self.assertIs(location["predicted_motion"]["meets_point"], True)
            self.assertIs(location["meets_point"], True)
        self.assertFalse(result["target"]["all_sampled_windows_point_pass"])
        self.assertFalse(result["target"]["meets_point"])
        self.assertIn("observed_window_motion_failure", result["quality"]["flags"])
        self.assertAlmostEqual(result["windows"][0]["fit"]["vx_px_s"], .8, delta=1e-10)
        self.assertAlmostEqual(result["windows"][1]["fit"]["vx_px_s"], -.8, delta=1e-10)
        self.assertEqual(len(result["per_source"]["s0"]["trajectory"]), 61)
        self.assertEqual(result["per_source"]["s0"]["trajectory"][30]["x"], rows["s0"][30]["x"])

    def test_complete_turn_bounds_observed_star_motion_despite_returned_position(self):
        rows, _ = injected(velocity=(0., 0.), omega=2 * math.pi / 60.)
        result = analyse_field(rows, SETTINGS)
        self.assertTrue(result["target"]["center_point_pass"])
        self.assertAlmostEqual(result["fit"]["omega_rad_s"], 2 * math.pi / 60., delta=1e-12)
        self.assertFalse(result["target"]["meets_point"])
        prediction = result["observed_locations"]["s0"]["predicted_motion"]
        self.assertFalse(prediction["meets_point"])
        self.assertGreater(prediction["max_abs_axis_px_s"], 10.)
        first, last = result["per_source"]["s0"]["trajectory"][0], result["per_source"]["s0"]["trajectory"][-1]
        np.testing.assert_allclose([first["x"], first["y"]], [last["x"], last["y"]], atol=1e-10)
        self.assertIsNone(result["target"]["field_wide_pass"])

    def test_mirrored_frame_is_never_a_reflecting_rigid_fit_or_all_star_pass(self):
        rows, origin = injected(velocity=(0., 0.), omega=0.)
        for star in rows.values():
            for row in star[30:]:
                row["x"] = 2 * origin[0] - row["x"]
        result = analyse_field(rows, SETTINGS)
        self.assertFalse(result["geometry"]["reflection_allowed"])
        self.assertFalse(result["quality"]["rigid_model_adequate_for_all_sources"])
        self.assertIsNot(result["target"]["meets_point"], True)
        self.assertTrue(all(p.get("rotation_determinant", 1.) == 1. for p in result["poses"]))

    def test_two_collinear_but_separated_sources_identify_proper_rotation(self):
        rows, _ = injected(points=[[50., 140.], [350., 140.]], omega=.0003)
        result = analyse_field(rows, SETTINGS)
        self.assertEqual(result["geometry"]["rank"], 1)
        self.assertTrue(result["geometry"]["rotation_identifiable"])
        self.assertFalse(result["geometry"]["source_outlier_redundancy"])
        self.assertAlmostEqual(result["fit"]["omega_rad_s"], .0003, delta=1e-12)
        self.assertEqual(result["geometry"]["spatial_scope"], "observed_source_locations_only")

    def test_single_fallback_never_switches_to_surviving_ill_geometry_member(self):
        rows, _ = injected(points=[[100., 100.], [100.1, 100.], [100., 100.1]], omega=0.)
        lose(rows, "s0", 45)
        lose(rows, "s1", 40)
        lose(rows, "s2", 40)
        result = analyse_field(rows, SETTINGS)
        self.assertEqual(result["geometry"]["fallback_source_id"], "s0")
        self.assertTrue(all(p["usable"] and p["single_source_id"] == "s0" for p in result["poses"][:45]))
        self.assertTrue(all(not p["usable"] for p in result["poses"][45:]))
        self.assertIsNone(result["fit"]["omega_rad_s"])

    def test_actual_midpoint_disagreement_withholds_only_matched_pose(self):
        rows, _ = injected()
        rows["s0"][20]["time"] += .2
        rows["s0"][20]["t_rel_s"] += .2
        result = analyse_field(rows, SETTINGS)
        self.assertFalse(result["poses"][20]["usable"])
        self.assertEqual(result["poses"][20]["exclusion_reason"], "source_frame_time_or_index_disagreement")
        self.assertEqual(len(result["per_source"]["s0"]["trajectory"]), 61)
        self.assertIsNone(result["target"]["meets_point"])

    def test_shared_jump_is_retained_and_known_shift_withholds_steady_success(self):
        rows, origin = injected(velocity=(0., 0.), omega=0.)
        for star in rows.values():
            for row in star[30:]:
                row["x"] += 12.
            star[30]["local_shift_flag"] = True
        result = analyse_field(rows, SETTINGS)
        self.assertEqual(result["fit"]["accepted_pose_indices"], list(range(61)))
        self.assertAlmostEqual(result["poses"][29]["x"], origin[0], delta=1e-10)
        self.assertAlmostEqual(result["poses"][30]["x"], origin[0] + 12., delta=1e-10)
        self.assertIsNone(result["target"]["meets_point"])
        self.assertIn("source_position_shift_preserved", result["quality"]["flags"])
        self.assertEqual(result["per_source"]["s0"]["trajectory"][30]["x"], rows["s0"][30]["x"])


if __name__ == "__main__":
    unittest.main()
