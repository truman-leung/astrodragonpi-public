"""Numerical/guard regressions for saved-row windows and campaign descriptions.

Uses synthetic saved centroids and explicit calibration records; no raw captures,
imported files, hardware or historical outputs are touched. Run after integration
with the tracking suite. These are not optical or mechanical validation tests.
"""
from __future__ import annotations

import copy
import json
import unittest
from unittest.mock import patch

import numpy as np

from tracking_campaign import analyse_campaign, analyse_window_pairs
from tracking_inference import summarize_run, summarize_sources
from tracking_uncertainty import estimate_motion, estimate_motion_family, project_uncertainty


SETTINGS = {"mode": "QUICK", "window_s": 30.0, "target_px_s": .5,
            "min_samples": 8, "min_window_span_s": 25.0,
            "source_velocity_tolerance_px_s": .5, "bootstrap_replicates": 0, "seed": 73}


def saved_run(name, state="ON", velocity=(.1, .2), *, start=1000.0,
              count=61, settings=None, camera="camera_a", optics="optics_a", noise=0.0):
    settings = SETTINGS if settings is None else settings
    rng = np.random.default_rng(sum(map(ord, name)))
    residual = np.zeros(2)
    rows = []
    for index in range(count):
        residual = .25 * residual + rng.normal(0, noise, 2)
        rows.append({"time": start + index, "t_rel_s": float(index),
                     "x": 200. + velocity[0] * index + residual[0],
                     "y": 220. + velocity[1] * index + .4 * residual[0] + residual[1],
                     "usable": True, "exclusion_reason": None,
                     "path": f"/synthetic/{name}/{index}.fits", "frame_index": index,
                     "selected_index": index, "exposure": .2, "gain": 50.})
    return {"config": {"id": name, "path": f"/synthetic/{name}", "state": state,
                       "state_source": "Synthetic known switch state", "epoch": "setup_a",
                       "context": {"camera_id": camera, "optics_id": optics,
                                   "platform_revision": "revision_a", "load": "load_a",
                                   "alignment": "marked_a", "travel": {"mark": "centre", "source": "physical mark"}}},
            "manifest": {"directory": f"/synthetic/{name}",
                         "coordinates": "zero-based native X right, Y down; TOP-DOWN",
                         "frames": [{"width": 512, "height": 512, "bin_x": 1, "bin_y": 1,
                                     "bayer": None, "roworder": "TOP-DOWN", "usable_time": True}]},
            "measurement": {"samples": rows, "measurement_method": "Synthetic saved centroid fixture",
                            "selection": {"selected_frame_count": count}},
            "summary": summarize_run(rows, settings), "models": {}}


def local_pair(on="on", off="off", on_window=0, off_window=0):
    return {"on": on, "off": off, "status": "withheld", "reason": "Whole-run contamination",
            "window_pairs": [{"on_window": on_window, "off_window": off_window,
                              "compatible": True, "basis": "Same identified source, camera/optics/orientation, local setup and observed conditions",
                              "travel_context": {"on_mark": "centre", "off_mark": "centre",
                                                 "source": "Matched physical marks, not timestamps"}}]}


def session(runs, pairs=None):
    return {"session_id": "synthetic_campaign", "mode": "CAMPAIGN", "status": "complete",
            "runs": runs, "pairs": [] if pairs is None else pairs,
            "repeats": [], "platforms": {}, "models": {}}


def calibration(matrix):
    return {"matrix": matrix, "unit": "arcsec_per_pixel", "basis": "tangent_east_north",
            "source": "Independent synthetic astrometric calibration", "uncertainty_note": "Matrix treated as known for this fixture"}


def saved_uncertainty(run, *, channel_order=("y", "x"), draw_group=None):
    fit = run["summary"]["primary_fit"]
    centre = np.array([fit["vx_px_s"], fit["vy_px_s"]])
    xy_covariance = np.array([[.01, .006], [.006, .04]])
    offsets = np.random.default_rng(11).multivariate_normal([0., 0.], xy_covariance, size=119)
    xy_draws = centre + offsets
    order = [{"x": 0, "y": 1}[name] for name in channel_order]
    run["models"]["uncertainty"] = {
        "status": "available", "statistical": {"status": "available",
        "channel_names": list(channel_order), "slope_draws": xy_draws[:, order].tolist(),
        "estimate": centre[order].tolist(),
        "slope_covariance": xy_covariance[np.ix_(order, order)].tolist(),
        "draw_group": draw_group or run["config"]["id"], "draw_indices": list(range(119)),
        "method": "Synthetic saved joint-axis draws", "seed": 11}}
    return xy_covariance


class WindowPairs(unittest.TestCase):
    def test_clean_explicit_window_survives_contaminated_whole_run(self):
        on, off = saved_run("on"), saved_run("off", "OFF", (-1., .2), start=900.)
        on["measurement"]["samples"][45].update(usable=False, exclusion_reason="cloud_and_identity_loss")
        on["summary"] = summarize_run(on["measurement"]["samples"], SETTINGS)
        self.assertGreater(on["summary"]["quality"]["n_excluded"], 0)
        request = local_pair()
        request["window_pairs"].append({**request["window_pairs"][0], "on_window": 1, "off_window": 1})
        data = session({"on": on, "off": off}, [request])
        before = copy.deepcopy(data)
        first, second = analyse_window_pairs(data, SETTINGS)
        self.assertEqual(data, before)
        self.assertEqual(first["status"], "available")
        self.assertAlmostEqual(first["projection"]["f_opt"], 1. / 1.1)
        self.assertEqual(first["on_evidence"]["accepted_indices"], list(range(30)))
        self.assertEqual(first["on_evidence"]["summary"]["accepted_indices"], list(range(30)))
        self.assertEqual(first["on_evidence"]["span_s"], 29.)
        self.assertEqual(first["temporal_separation"]["absolute_midpoint_separation_s"], 100.)
        self.assertEqual(first["temporal_separation"]["interval_gap_s"], 71.)
        self.assertTrue(first["on_evidence"]["utc_interval"]["start_utc"].endswith("+00:00"))
        self.assertFalse(first["travel_position_inferred_from_time"])
        self.assertEqual(first["travel_context"]["on_mark"], "centre")
        self.assertEqual(second["status"], "unavailable")
        self.assertEqual(second["failed_window_reasons"]["on"], "excluded_measurements_inside_requested_window")
        json.dumps([first, second], allow_nan=False)

    def test_no_inference_without_explicit_window_mapping_or_basis(self):
        data = session({"on": saved_run("on"), "off": saved_run("off", "OFF", (-1., .2))})
        data["pairs"] = [{"on": "on", "off": "off", "compatible": True, "basis": "Whole-run assertion only"}]
        self.assertEqual(analyse_window_pairs(data, SETTINGS), [])
        data["pairs"] = [local_pair()]
        data["pairs"][0]["window_pairs"][0]["basis"] = ""
        self.assertEqual(analyse_window_pairs(data, SETTINGS)[0]["status"], "unavailable")

    def test_late_window_restores_original_indices_and_final_boundary(self):
        data = session({"on": saved_run("on"), "off": saved_run("off", "OFF", (-1., .2))},
                       [local_pair(on_window=1, off_window=1)])
        row = analyse_window_pairs(data, SETTINGS)[0]
        self.assertEqual(row["status"], "available")
        self.assertEqual(row["on_evidence"]["accepted_indices"], list(range(30, 61)))
        self.assertEqual(row["on_evidence"]["summary"]["windows"][0]["accepted_indices"], list(range(30, 61)))
        self.assertEqual(row["on_evidence"]["span_s"], 30.)

    def test_unclean_source_set_cannot_be_replaced_by_average_of_survivors(self):
        runs = {}
        for name, state, velocity in (("on", "ON", (.1, .2)), ("off", "OFF", (-1., .2))):
            run = saved_run(name, state, velocity)
            source_rows = {sid: [{**r, "source_id": sid, "x": r["x"] + offset}
                                for r in run["measurement"]["samples"]]
                           for sid, offset in (("star_a", 0.), ("star_b", 100.))}
            if state == "ON":
                source_rows["star_b"][45].update(usable=False, exclusion_reason="identity_lost")
            shared = summarize_sources(source_rows, SETTINGS)
            run["config"]["sources"] = [{"id": sid, "seed_xy": [200., 220.]} for sid in source_rows]
            run["measurement"]["source_samples"] = source_rows
            run["measurement"]["samples"] = shared.pop("aggregate_samples")
            run["summary"] = shared
            runs[name] = run
        self.assertFalse(runs["on"]["summary"]["multi_star"]["projection_eligible"])
        first = analyse_window_pairs(session(runs, [local_pair()]), SETTINGS)[0]
        self.assertEqual(first["status"], "available")
        self.assertEqual(first["on_evidence"]["source_ids"], ["star_a", "star_b"])
        self.assertEqual(first["on_evidence"]["summary"]["multi_star"]["shared_source_indices"]["star_b"], list(range(30)))
        self.assertEqual(set(first["per_source_projections"]), {"star_a", "star_b"})
        bad = analyse_window_pairs(session(runs, [local_pair(on_window=1, off_window=1)]), SETTINGS)[0]
        self.assertEqual(bad["status"], "unavailable")

    def test_local_events_guard_only_overlapping_window(self):
        on = saved_run("on")
        on["models"]["time_series"] = {"events": [{"kind": "jump", "left_index": 40, "right_index": 41,
                                                      "time_interval": [1040., 1041.]}]}
        data = session({"on": on, "off": saved_run("off", "OFF", (-1., .2))}, [local_pair()])
        self.assertEqual(analyse_window_pairs(data, SETTINGS)[0]["status"], "available")
        data["pairs"] = [local_pair(on_window=1, off_window=1)]
        row = analyse_window_pairs(data, SETTINGS)[0]
        self.assertEqual(row["failed_window_reasons"]["on"], "motion_regime_event_inside_requested_window")

    def test_unresolved_budget_boundary_guards_only_its_local_window(self):
        on = saved_run("on")
        on["models"]["time_series"] = {
            "events": [], "segments": [{"id": 0, "steady_model_status": "unavailable",
                "unresolved_boundaries": [{"left_index": 40, "right_index": 41,
                    "time_interval": [1040., 1041.], "reason": "max_segments budget exhausted"}]}]}
        data = session({"on": on, "off": saved_run("off", "OFF", (-1., .2))}, [local_pair()])
        self.assertEqual(analyse_window_pairs(data, SETTINGS)[0]["status"], "available")
        data["pairs"] = [local_pair(on_window=1, off_window=1)]
        row = analyse_window_pairs(data, SETTINGS)[0]
        self.assertEqual(row["status"], "unavailable")
        self.assertEqual(row["on_evidence"]["overlapping_motion_events"][0]["kind"], "unresolved_change")

    def test_mismatched_native_basis_units_geometry_and_short_actual_span_withhold(self):
        data = session({"on": saved_run("on"), "off": saved_run("off", "OFF", (-1., .2))}, [local_pair()])
        for key, value in (("coordinate_basis", "sky_ra_dec"), ("velocity_unit", "degree/s")):
            changed = copy.deepcopy(data)
            changed["runs"]["off"]["summary"][key] = value
            self.assertEqual(analyse_window_pairs(changed, SETTINGS)[0]["status"], "unavailable")
        changed = copy.deepcopy(data)
        changed["runs"]["off"]["manifest"]["frames"][0]["bin_x"] = 2
        self.assertEqual(analyse_window_pairs(changed, SETTINGS)[0]["status"], "unavailable")
        short = saved_run("on", count=20)
        row = analyse_window_pairs(session({"on": short, "off": data["runs"]["off"]}, [local_pair()]), SETTINGS)[0]
        self.assertEqual(row["failed_window_reasons"]["on"], "actual_window_span_below_required_minimum")

    def test_shared_off_window_is_estimated_once_with_identical_joint_draw_indices(self):
        settings = {**SETTINGS, "mode": "STANDARD", "window_s": 192., "min_window_span_s": 180.,
                    "bootstrap_replicates": 119}
        runs = {name: saved_run(name, state, velocity, count=385, settings=settings, noise=.04, start=start)
                for name, state, velocity, start in (("on", "ON", (.1, .2), 2000.),
                                                     ("on2", "ON", (.15, .2), 3000.),
                                                     ("off", "OFF", (-1., .2), 1000.))}
        with patch("tracking_campaign.estimate_motion", wraps=estimate_motion) as estimator:
            rows = analyse_window_pairs(session(runs, [local_pair(on_window=1, off_window=1),
                                                      local_pair(on="on2", on_window=1, off_window=1)]), settings)
        self.assertEqual(estimator.call_count, 3)
        self.assertTrue(all(row["status"] == "available" for row in rows))
        self.assertIs(rows[0]["off_evidence"], rows[1]["off_evidence"])
        self.assertTrue(all(row["off_reference_uses"] == 2 for row in rows))
        self.assertEqual(rows[0]["uncertainty"]["status"], "available")
        self.assertEqual(rows[0]["uncertainty"]["shared_off_draw_group"], rows[1]["uncertainty"]["shared_off_draw_group"])
        self.assertEqual(rows[0]["uncertainty"]["shared_off_draw_indices"], rows[1]["uncertainty"]["shared_off_draw_indices"])
        self.assertEqual(rows[0]["off_evidence"]["uncertainty"]["statistical"]["slope_draws"],
                         rows[1]["off_evidence"]["uncertainty"]["statistical"]["slope_draws"])
        self.assertEqual(rows[0]["off_evidence"]["uncertainty"]["statistical"]["accepted_indices"], list(range(192, 385)))
        self.assertEqual(rows[0]["off_evidence"]["uncertainty"]["cross_comparison_covariance"]["status"], "unavailable")
        self.assertIn("do not establish independence", rows[0]["off_evidence"]["uncertainty"]["statistical"]["cross_trajectory_draws"])

    def test_one_window_reuses_identical_whole_run_off_family_ensemble(self):
        settings = {**SETTINGS, "mode": "STANDARD", "window_s": 192., "min_window_span_s": 180.,
                    "bootstrap_replicates": 119}
        runs = {"on": saved_run("on", count=192, settings=settings, noise=.04, start=2000.),
                "off": saved_run("off", "OFF", (-1., .2), count=192, settings=settings, noise=.04, start=1000.)}
        for run in runs.values():
            samples = run["measurement"]["samples"]
            window_rows = [samples[i] for i in run["summary"]["windows"][0]["accepted_indices"]]
            family = estimate_motion_family({"primary": samples, "window:0": window_rows}, settings)
            run["models"]["motion_family"] = family
            run["models"]["uncertainty"] = family["members"]["primary"]
        data = session(runs, [local_pair()])
        before = copy.deepcopy(data)
        with patch("tracking_campaign.estimate_motion", wraps=estimate_motion) as estimator:
            row = analyse_window_pairs(data, settings)[0]
        estimator.assert_not_called()
        self.assertEqual(data, before)
        self.assertEqual(row["status"], "available")
        whole_off = runs["off"]["models"]["uncertainty"]["statistical"]
        local_off = row["off_evidence"]["uncertainty"]["statistical"]
        self.assertEqual(local_off["draw_group"], whole_off["draw_group"])
        self.assertEqual(local_off["draw_indices"], whole_off["draw_indices"])
        self.assertEqual(local_off["slope_draws"], whole_off["slope_draws"])
        self.assertEqual(row["off_evidence"]["uncertainty"]["ensemble_source"], "saved_motion_family")
        self.assertEqual(row["off_evidence"]["uncertainty"]["cross_comparison_covariance"]["status"], "available")
        whole_projection = project_uncertainty(
            runs["on"]["models"]["uncertainty"], runs["off"]["models"]["uncertainty"],
            row["projection"]["T"], row["projection"]["O"])
        self.assertEqual(row["uncertainty"]["status"], "available")
        self.assertEqual(row["uncertainty"]["shared_off_draw_group"], whole_projection["shared_off_draw_group"])
        self.assertEqual(row["uncertainty"]["f_draws"], whole_projection["f_draws"])

    def test_saved_family_row_mismatch_withholds_uncertainty_without_redrawing(self):
        runs = {"on": saved_run("on"), "off": saved_run("off", "OFF", (-1., .2))}
        for run in runs.values():
            saved_uncertainty(run)
            member = copy.deepcopy(run["models"]["uncertainty"])
            references = [{key: r.get(key) for key in ("time", "path", "frame_index", "selected_index")}
                          for r in run["measurement"]["samples"][:30]]
            member["accepted_rows"] = references
            member["statistical"]["accepted_rows"] = copy.deepcopy(references)
            run["models"]["motion_family"] = {"members": {"window:0": member}}
        runs["off"]["models"]["motion_family"]["members"]["window:0"]["accepted_rows"][0]["path"] = "/different/frame.fits"
        with patch("tracking_campaign.estimate_motion", wraps=estimate_motion) as estimator:
            row = analyse_window_pairs(session(runs, [local_pair()]), SETTINGS)[0]
        estimator.assert_not_called()
        self.assertEqual(row["status"], "available")
        self.assertEqual(row["off_evidence"]["uncertainty"]["reason"], "saved_motion_family_window_accepted_row_identity_mismatch")
        self.assertEqual(row["uncertainty"]["status"], "unavailable")


class CampaignComparisons(unittest.TestCase):
    def analyse(self, runs, imports=None):
        return analyse_campaign(session(runs), [] if imports is None else imports, {**SETTINGS, "mode": "CAMPAIGN"})

    def test_known_matrix_conversion_and_named_joint_covariance(self):
        a = saved_run("a", velocity=(1., 2.))
        b = saved_run("b", velocity=(2., 1.), camera="camera_b", optics="optics_b")
        a["config"]["angular_calibration"] = calibration([[0., 2.], [-3., 0.]])
        b["config"]["angular_calibration"] = calibration([[2., 0.], [0., 3.]])
        native_covariance = saved_uncertainty(a)
        saved_uncertainty(b)
        data = self.analyse({"a": a, "b": b})
        ar, br = data["records"]
        np.testing.assert_allclose(ar["angular"]["vector"], [4., -3.])
        np.testing.assert_allclose(br["angular"]["vector"], [4., 3.])
        matrix = np.array([[0., 2.], [-3., 0.]])
        np.testing.assert_allclose(ar["angular"]["uncertainty"]["slope_covariance"], matrix @ native_covariance @ matrix.T)
        comparison = data["comparisons"][0]
        self.assertEqual(comparison["status"], "available")
        self.assertEqual(comparison["unit"], "arcsec/s")
        np.testing.assert_allclose(comparison["delta_vector"], [0., 6.])
        self.assertEqual(comparison["uncertainty"]["status"], "unavailable")
        self.assertFalse(comparison["pooled"])
        json.dumps(data, allow_nan=False)

    def test_missing_or_mismatched_cross_camera_calibration_withholds_numbers(self):
        a, b = saved_run("a"), saved_run("b", camera="camera_b")
        for change in (None, {"basis": "camera_rotated"}, {"unit": "degree_per_pixel"}, {"matrix": [[1., 0.], [0., 0.]]}):
            changed = copy.deepcopy(b)
            a["config"]["angular_calibration"] = calibration([[1., 0.], [0., 1.]])
            if change is not None:
                changed["config"]["angular_calibration"] = {**calibration([[1., 0.], [0., 1.]]), **change}
            model = self.analyse({"a": a, "b": changed})
            self.assertEqual(model["comparisons"][0]["status"], "unavailable")
            self.assertNotIn("delta_vector", model["comparisons"][0])

    def test_same_camera_native_description_does_not_pool_epoch_revision_load(self):
        a, b = saved_run("a"), saved_run("b", velocity=(.3, .1))
        model = self.analyse({"a": a, "b": b})
        self.assertEqual(model["comparisons"][0]["unit"], "px/s")
        b["config"]["epoch"] = "setup_b"
        b["config"]["context"].update(platform_revision="revision_b", load="load_b")
        self.assertEqual(self.analyse({"a": a, "b": b})["comparisons"][0]["status"], "unavailable")
        for run in (a, b):
            run["config"]["context"]["native_basis_id"] = "Independent matched camera orientation registration"
        model = self.analyse({"a": a, "b": b})
        self.assertEqual(len(model["contexts"]), 2)
        comparison = model["comparisons"][0]
        self.assertEqual(comparison["status"], "available")
        self.assertEqual(comparison["interpretation"], "descriptive_B_minus_A_not_causal")
        self.assertIn("load", comparison["context_differences"])
        self.assertFalse(comparison["pooled"])

    def test_imports_are_read_only_and_duplicate_artifact_is_not_another_trial(self):
        imported = session({"b": saved_run("b", velocity=(.2, .1))})
        wrapper = {"path": "/nonexistent/read-only-result.json", "sha256": "a" * 64, "result": imported}
        before = copy.deepcopy(wrapper)
        model = self.analyse({"a": saved_run("a")}, [wrapper, copy.deepcopy(wrapper)])
        self.assertEqual(wrapper, before)
        self.assertEqual(len(model["records"]), 2)
        self.assertTrue(any(row["reason"] == "duplicate_imported_result_hash_not_independent_evidence"
                            for row in model["withheld_reasons"]))
        self.assertTrue(model["records"][1]["source"]["imported"])

    def test_matching_independence_basis_propagates_joint_difference_covariance(self):
        a, b = saved_run("a"), saved_run("b", velocity=(.2, .1))
        covariance = saved_uncertainty(a)
        saved_uncertainty(b)
        for run in (a, b):
            run["config"]["context"]["cross_run_uncertainty"] = {
                "kind": "independent", "basis": "Synthetic independently generated residual processes, distinct captures"}
        comparison = self.analyse({"a": a, "b": b})["comparisons"][0]
        self.assertEqual(comparison["uncertainty"]["status"], "available")
        np.testing.assert_allclose(comparison["uncertainty"]["delta_covariance"], 2 * covariance)
        self.assertEqual(len(comparison["uncertainty"]["ci95"]), 2)
        b["models"]["uncertainty"]["statistical"]["draw_group"] = "a"
        unavailable = self.analyse({"a": a, "b": b})["comparisons"][0]["uncertainty"]
        self.assertEqual(unavailable["status"], "unavailable")

    def test_aligned_joint_draws_preserve_cross_run_covariance(self):
        a, b = saved_run("a"), saved_run("b", velocity=(.3, .4))
        for run in (a, b):
            saved_uncertainty(run, draw_group="explicit_joint_capture_model")
            run["config"]["context"]["cross_run_uncertainty"] = {
                "kind": "joint_draws", "basis": "Saved jointly estimated simultaneous synthetic nuisance process"}
        comparison = self.analyse({"a": a, "b": b})["comparisons"][0]
        self.assertEqual(comparison["uncertainty"]["status"], "available")
        np.testing.assert_allclose(comparison["uncertainty"]["delta_covariance"], np.zeros((2, 2)), atol=1e-28)
        b["models"]["uncertainty"]["statistical"]["draw_indices"].reverse()
        self.assertEqual(self.analyse({"a": a, "b": b})["comparisons"][0]["uncertainty"]["status"], "unavailable")

    def test_shared_off_references_are_not_independent_campaign_trials(self):
        runs = {"on": saved_run("on"), "on2": saved_run("on2", velocity=(.2, .2)),
                "off": saved_run("off", "OFF", (-1., .2))}
        data = session(runs, [local_pair(), local_pair(on="on2")])
        data["models"]["window_pairs"] = analyse_window_pairs(data, SETTINGS)
        campaign = analyse_campaign(data, [], {**SETTINGS, "mode": "CAMPAIGN"})
        comparison = next(c for c in campaign["comparisons"] if c["a"] == "current:on" and c["b"] == "current:on2")
        self.assertEqual(comparison["status"], "available")
        self.assertFalse(comparison["independent_trials"])
        self.assertEqual(len(comparison["shared_reference_keys"]), 1)
        self.assertEqual(campaign["reference_reuse"][0]["uses"], 2)
        self.assertIsNone(campaign["identifiability"]["independent_trial_count"])

    def test_unknown_context_is_not_guessed_and_campaign_is_mode_explicit(self):
        a, b = saved_run("a"), saved_run("b")
        a["config"]["context"] = {}
        b["config"]["context"] = {}
        model = self.analyse({"a": a, "b": b})
        self.assertIn("camera_id", model["records"][0]["unknown_context"])
        self.assertEqual(model["comparisons"][0]["status"], "unavailable")
        self.assertEqual(analyse_campaign(session({"a": a}), [], SETTINGS)["status"], "not_requested")

    def test_all_pair_budget_withholds_without_truncating_and_calls_checkpoint(self):
        data = session({name: saved_run(name) for name in ("a", "b", "c", "d")})
        calls = []
        limited = analyse_campaign(data, [], {**SETTINGS, "mode": "CAMPAIGN", "campaign_max_comparisons": 5},
                                   checkpoint=lambda: calls.append(True))
        self.assertEqual(limited["comparisons"], [])
        self.assertEqual(limited["comparison_coverage"]["status"], "unavailable")
        self.assertEqual(limited["comparison_coverage"]["requested_comparisons"], 6)
        self.assertEqual(limited["comparison_coverage"]["computed_comparisons"], 0)
        self.assertFalse(limited["comparison_coverage"]["truncated"])
        self.assertEqual(len(limited["records"]), 4)
        self.assertGreaterEqual(len(calls), 4)
        complete = analyse_campaign(data, [], {**SETTINGS, "mode": "CAMPAIGN", "campaign_max_comparisons": 6},
                                    checkpoint=lambda: calls.append(True))
        self.assertEqual(len(complete["comparisons"]), 6)
        self.assertEqual(complete["comparison_coverage"]["computed_comparisons"], 6)
        self.assertGreaterEqual(len(calls), 14)

    def test_campaign_checkpoint_interrupt_is_not_suppressed(self):
        data = session({"a": saved_run("a")})

        def cancelled():
            raise InterruptedError("Synthetic safe cancellation")

        with self.assertRaises(InterruptedError):
            analyse_campaign(data, [], {**SETTINGS, "mode": "CAMPAIGN"}, checkpoint=cancelled)


if __name__ == "__main__":
    unittest.main()
