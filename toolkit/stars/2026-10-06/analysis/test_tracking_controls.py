"""Deterministic controlled-response recovery and operational-guard regressions.

Synthetic motion records are stated truth, not hardware calibration evidence.
The integration owner runs these tests after all modules have landed.
"""
from __future__ import annotations

import copy
import json
import unittest

import numpy as np

from test_tracking_recommendations import SETTINGS, controlled_session, fit, run
from tracking_controls import analyse_controls, quantize_speed_trial, validate_controls
from tracking_recommendations import recommend_session


JACOBIAN = np.array([[-.6, 0.], [0., -.2]])


def response_session(jacobian=JACOBIAN, *, changes=None, jitter=0., star_responses=None,
                     window_responses=None, positive_only=False, baseline=(.8, .1)):
    names = ["speed", "heading"][:np.asarray(jacobian).shape[1]]
    controls = {name: dict(unit="control_mark" if name == "speed" else "marked_degree",
        increment=1., current_value=0., current_confirmed=True, min_value=-4., max_value=4.,
        safe_limits_confirmed=True, positive_direction="positive recorded physical mark",
        source="Independent operating-limit record", max_trial_change=2.,
        capture_cost_s=60., reset_cost_s=10.) for name in names}
    changes = changes if changes is not None else [dict(zip(names, row)) for row in (
        ([2., 0.], [0., 2.]) if positive_only else ([2., 0.], [-2., 0.], [0., 2.], [0., -2.]))]
    changes = [{name: value for name, value in change.items() if name in names and value != 0} for change in changes]
    changes = [change for change in changes if change]
    baseline = np.asarray(baseline, dtype=float)
    runs = {}
    def add(rid, coordinate, sign):
        coordinate = np.array([coordinate.get(name, 0.) for name in names])
        velocity = baseline + np.asarray(jacobian) @ coordinate + np.array([sign * jitter, 0.])
        if star_responses:
            stars = {sid: tuple(baseline + np.asarray(response) @ coordinate + np.array([sign * jitter, 0.]))
                     for sid, response in star_responses.items()}
            entry = run(velocity, "ON", stars=stars, source_tolerance=100.)
        else:
            entry = run(velocity, "ON")
        for name, value in zip(names, coordinate):
            entry["config"]["operating_state"][name] = dict(value=float(value), unit=controls[name]["unit"])
        if window_responses:
            for index, response in window_responses.items():
                value = baseline + np.asarray(response) @ coordinate + np.array([sign * jitter, 0.])
                entry["summary"]["windows"][index]["fit"] = fit(tuple(value))
        runs[rid] = entry
    for suffix, sign in (("a", -1), ("b", 1)):
        add("baseline_" + suffix, {}, sign)
    interventions = []
    for index, change in enumerate(changes):
        changed = []
        for suffix, sign in (("a", -1), ("b", 1)):
            rid = f"change{index}_{suffix}"
            add(rid, change, sign)
            changed.append(rid)
        interventions.append(dict(id=f"intervention{index}", baseline_runs=["baseline_a", "baseline_b"],
            changed_runs=changed, changes={name: dict(value=value, unit=controls[name]["unit"]) for name, value in change.items()},
            compatible=True, basis="Same sources, optics, load, epoch and physically marked travel",
            settled=True, travel_matched=True, nuisance_unchanged=True))
    return dict(settings={**SETTINGS, "samples_per_window": 16, "max_samples": 128,
                          "bootstrap_replicates": 200, "seed": 19},
        controls=controls, interventions=interventions, runs=runs, pairs=[], repeats=[],
        observing_constraints=dict(conditions_acceptable=True, safe_marked_interval_confirmed=True,
            capture_duration_s=60., frame_cadence_s=1., exposure_s=.1,
            settling_time_s=5., reset_required=True,
            setup_change_cost_s=15., available_time_s=1000.))


def model(data):
    return analyse_controls(data, data["settings"])


def add_joint_draws(data, *, independent_families=False, noise=.02):
    for rid, entry in data["runs"].items():
        primary = entry["summary"]["primary_fit"]
        fits = [("primary", primary), *[(f"window:{index}", window["fit"])
                                        for index, window in enumerate(entry["summary"]["windows"])]]
        perturbation = np.linspace(-noise, noise, 200) if rid.startswith("baseline") else np.zeros(200)
        for family, outcome in fits:
            point = np.array([outcome["vx_px_s"], outcome["vy_px_s"]])
            draws = np.tile(point, (200, 1)) + np.column_stack((perturbation, .5 * perturbation))
            outcome["uncertainty"] = dict(statistical=dict(status="available", channel_names=["x", "y"],
                estimate=point.tolist(), slope_draws=draws.tolist(), ci95=np.quantile(draws, [.025, .975], axis=0).T.tolist(),
                draw_group=rid + (family if independent_families else "_joint"), draw_indices=list(range(200))))


def add_scalar_motion_family(data, *, noise=.01, off_noise=None, window_noise=None, independent_families=False):
    for run_index, (rid, entry) in enumerate(data["runs"].items()):
        summary = entry["summary"]
        fits = [("primary", summary["primary_fit"]), *[
            (f"window:{index}", window["fit"]) for index, window in enumerate(summary["windows"])]]
        multi = summary.get("multi_star", {})
        fits.extend((f"star:{sid}", outcome) for sid, outcome in multi.get("shared_per_source_fits", {}).items())
        fits.extend((f"star:{sid}:window:{index}", outcome)
            for index, window in enumerate(multi.get("window_velocity_diagnostics", []))
            for sid, outcome in window["per_source_fits"].items())
        rng = np.random.default_rng(100 + run_index)
        perturbation = rng.normal(size=(200, 2))
        members = {}
        for key, outcome in fits:
            scale = off_noise if rid == "off" and off_noise is not None else window_noise if key == "window:1" and window_noise is not None else noise
            point = np.array([outcome["vx_px_s"], outcome["vy_px_s"]])
            draws = point + scale * perturbation
            members[key] = dict(statistical=dict(status="available", channel_names=["x", "y"],
                estimate=point.tolist(), slope_draws=draws.tolist(),
                ci95=np.quantile(draws, [.025, .975], axis=0).T.tolist(),
                draw_group=rid + (key if independent_families else "_same_frames"),
                draw_indices=list(range(200))))
        entry["models"] = dict(motion_family=dict(status="available", complete=True, members=members))
    return data


def comparable_psf_comparison(data, slopes, n=32):
    """An available PSF motion fit over the same usable ON rows as the primary."""
    rows = [dict(time=100000. + 2. * index, usable=True, frame_index=index) for index in range(n)]
    data["runs"]["on"]["measurement"]["samples"] = rows
    return dict(status="available", diagnostics={}, accepted_indices=list(range(n)),
                fit=dict(channel_names=["x", "y"], slopes=slopes))


class ControlledResponse(unittest.TestCase):
    def test_normalization_retains_unknowns_without_safety_or_active_defaults(self):
        normalized = validate_controls(dict(controls={"rough_heading": dict(unit="marked_degree")}))
        control = normalized["controls"]["rough_heading"]
        self.assertIsNone(control["increment"])
        self.assertIsNone(control["current_confirmed"])
        self.assertIsNone(control["safe_limits_confirmed"])
        self.assertIsNone(normalized["physical_speed_mapping"])
        self.assertEqual(normalized["interventions"], [])

    def test_unit_mismatch_nonfinite_values_and_invalid_run_reuse_rejected(self):
        cases = []
        data = response_session()
        data["interventions"][0]["changes"]["speed"]["unit"] = "degree"
        cases.append(data)
        data = response_session()
        data["controls"]["speed"]["increment"] = float("nan")
        cases.append(data)
        data = response_session()
        data["interventions"][0]["changed_runs"] = ["baseline_a", "baseline_b"]
        cases.append(data)
        for data in cases:
            with self.subTest(data=data):
                with self.assertRaises(ValueError):
                    validate_controls(data)
                self.assertEqual(model(data)["status"], "unavailable")

    def test_known_jacobian_recovered_and_trial_is_discrete_local_and_safe(self):
        data = response_session()
        original = copy.deepcopy(data)
        result = model(data)
        self.assertEqual(data, original)
        self.assertEqual(result["status"], "available")
        self.assertEqual(result["identifiability"]["rank"], 2)
        recovered = np.asarray(result["jacobian"]["values"])
        for family in recovered:
            np.testing.assert_allclose(family, JACOBIAN, atol=1e-12)
        optimization = result["optimization"]
        self.assertEqual(optimization["status"], "available")
        self.assertEqual(set(optimization["changes"]), {"speed"})
        change = optimization["changes"]["speed"]
        self.assertEqual(change["increment_steps"], 1)
        self.assertEqual(change["value"], 1.)
        self.assertLess(optimization["predicted_worst_absolute_axis_px_s"], .5)
        self.assertTrue(optimization["all_tracked_point_pass"])
        self.assertEqual(result["reference_reuse"]["run_uses"]["baseline_a"], 4)
        self.assertFalse(result["reference_reuse"]["independent_trial_count_claimed"])
        for name, change in optimization["changes"].items():
            control = data["controls"][name]
            self.assertGreaterEqual(change["proposed_value"], control["min_value"])
            self.assertLessEqual(change["proposed_value"], control["max_value"])
            self.assertEqual(change["value"] / control["increment"], change["increment_steps"])
        json.dumps(result, allow_nan=False)

    def test_rank_deficient_design_withheld_and_shortest_feasible_diagnostic_selected(self):
        data = response_session(changes=[dict(speed=2., heading=2.), dict(speed=-2., heading=-2.)])
        data["controls"]["speed"]["capture_cost_s"] = 100.
        data["controls"]["heading"]["capture_cost_s"] = 60.
        result = model(data)
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(result["identifiability"]["rank"], 1)
        self.assertEqual(result["optimization"]["status"], "unavailable")
        experiment = result["experimental_design"]["next_experiment"]
        self.assertEqual(experiment["control"], "heading")
        self.assertEqual(experiment["rank_gain"], 1)
        self.assertIsNone(experiment["expected_effect"])
        self.assertGreater(experiment["estimated_cost_s"], 0.)
        data["models"] = dict(controls=result)
        advice = recommend_session(data)
        self.assertNotIn("trial", advice["next_action"])
        self.assertEqual(advice["next_action"]["kind"], "controlled_response_experiment")

    def test_intervention_confounding_and_observed_nuisance_change_withhold(self):
        for field in ("compatible", "settled", "travel_matched", "nuisance_unchanged", "observed_nuisance"):
            with self.subTest(field=field):
                data = response_session()
                if field == "observed_nuisance":
                    data["runs"]["change0_a"]["config"]["operating_state"]["alignment_mark"] = "changed too"
                else:
                    data["interventions"][0][field] = False
                result = model(data)
                self.assertEqual(result["status"], "unavailable")
                self.assertEqual(result["optimization"]["status"], "unavailable")

    def test_nested_cli_context_camera_optics_load_and_geometry_conflicts_withhold(self):
        for key in ("camera_id", "optics_id", "load", "field_id", "native_basis_id", "geometry"):
            with self.subTest(key=key):
                data = response_session()
                for entry in data["runs"].values():
                    entry["config"]["context"] = dict(camera_id="camera_a", optics_id="optics_a",
                        load=7., field_id="matched_stars", native_basis_id="fixed_camera")
                    entry["manifest"]["frames"] = [dict(width=100, height=100, bin_x=1,
                        bin_y=1, roworder="TOP-DOWN", exposure=.1, gain=50)]
                if key == "geometry":
                    data["runs"]["change0_a"]["manifest"]["frames"][0]["bin_x"] = 2
                else:
                    data["runs"]["change0_a"]["config"]["context"][key] = "different"
                result = model(data)
                self.assertEqual(result["status"], "unavailable")
                guard = next(g for g in result["guards"] if g["name"] == "matching_epochs_families_and_recorded_nuisance_state")
                self.assertEqual(guard["status"], "failed")

    def test_only_actual_named_control_quantities_excluded_from_nuisance_context(self):
        data = response_session()
        for entry in data["runs"].values():
            state = entry["config"]["operating_state"]
            entry["config"]["context"] = dict(camera_id="fixed", optics_id="fixed", load=7.,
                alignment=dict(heading=state["heading"], base_mark="fixed"),
                controller=dict(speed=state["speed"], firmware="fixed"))
        self.assertEqual(model(data)["status"], "available")

    def test_partial_absolute_state_cannot_hide_recorded_control_contradiction(self):
        data = response_session()
        for entry in data["runs"].values():
            entry["config"]["operating_state"].pop("heading")
        data["runs"]["change0_b"]["config"]["operating_state"]["speed"]["value"] = 1.
        self.assertEqual(model(data)["status"], "unavailable")

    def test_repeated_runs_required_not_multiple_fits_of_one_capture(self):
        data = response_session()
        data["interventions"][0]["changed_runs"] = ["change0_a"]
        result = model(data)
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(result["optimization"]["status"], "unavailable")

    def test_renamed_duplicate_frame_paths_are_not_independent_repetitions(self):
        data = response_session()
        data["runs"]["baseline_a"]["manifest"]["frames"] = [dict(path="same_capture/frame0.fits")]
        data["runs"]["baseline_b"]["manifest"]["frames"] = [dict(path="same_capture/frame0.fits")]
        result = model(data)
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(result["optimization"]["status"], "unavailable")
        eligibility = next(g for g in result["guards"] if g["name"] == "all_repeated_outcomes_eligible")
        self.assertTrue(any(row.get("same_capture_as") == "baseline_a" for row in eligibility["evidence"]["failures"]))

    def test_poorly_conditioned_design_or_response_withheld(self):
        data = response_session(changes=[dict(speed=2., heading=2.), dict(speed=2., heading=2.001)])
        result = model(data)
        self.assertGreater(result["identifiability"]["condition_number"], 100.)
        self.assertEqual(result["status"], "unavailable")
        result = model(response_session(np.array([[-.6, 0.], [0., -1e-8]])))
        self.assertEqual(result["status"], "unavailable")
        self.assertGreater(result["adequacy"]["response_condition_number"], 100.)

    def test_noisy_response_and_unresolved_control_delta_withheld(self):
        result = model(response_session(jitter=.8))
        self.assertEqual(result["status"], "unavailable")
        self.assertTrue(result["adequacy"]["failed_interventions"])
        data = response_session()
        data["interventions"][0]["changes"]["speed"]["uncertainty"] = 1.
        self.assertEqual(model(data)["status"], "unavailable")

    def test_recorded_control_delta_cannot_contradict_absolute_run_state(self):
        data = response_session()
        data["runs"]["change0_b"]["config"]["operating_state"]["speed"]["value"] = 1.
        self.assertEqual(model(data)["status"], "unavailable")

    def test_unsupported_active_state_and_unknown_absolute_states_withhold_action(self):
        data = response_session()
        data["controls"]["speed"]["current_value"] = 3.
        result = model(data)
        self.assertEqual(result["status"], "available")
        self.assertEqual(result["optimization"]["status"], "unavailable")
        data = response_session()
        for entry in data["runs"].values():
            entry["config"]["operating_state"].pop("speed")
            entry["config"]["operating_state"].pop("heading")
        result = model(data)
        self.assertEqual(result["status"], "available")
        self.assertFalse(result["supported_range"]["absolute_states_recorded"])
        self.assertEqual(result["optimization"]["status"], "unavailable")

    def test_safety_and_control_resolution_veto_continuous_optimum(self):
        for change in ("safe", "active", "increment", "bounds", "fine", "marks", "conditions"):
            with self.subTest(change=change):
                data = response_session()
                control = data["controls"]["speed"]
                if change == "safe":
                    control["safe_limits_confirmed"] = False
                elif change == "active":
                    control["current_confirmed"] = False
                elif change == "increment":
                    control["increment"] = 3.
                elif change == "bounds":
                    control["max_value"] = .5
                elif change == "fine":
                    control["measurement_uncertainty"] = 1.
                elif change == "marks":
                    data["observing_constraints"]["safe_marked_interval_confirmed"] = False
                else:
                    data["observing_constraints"]["conditions_acceptable"] = False
                result = model(data)
                self.assertEqual(result["optimization"]["status"], "unavailable")

    def test_worst_individual_source_and_window_not_aggregate_vector_optimum(self):
        star_responses = {"one": JACOBIAN, "opposed": np.array([[.6, 0.], [0., -.2]])}
        result = model(response_session(star_responses=star_responses))
        self.assertEqual(result["status"], "available")
        self.assertEqual(result["optimization"]["status"], "unavailable")
        window_responses = {1: np.array([[.6, 0.], [0., -.2]])}
        result = model(response_session(window_responses=window_responses))
        self.assertEqual(result["status"], "available")
        self.assertEqual(result["optimization"]["status"], "unavailable")
        source_ids = {row["source_id"] for row in result["jacobian"]["outcome_families"]}
        self.assertEqual(source_ids, {None})
        self.assertEqual({row["scope"] for row in result["jacobian"]["outcome_families"]}, {"primary", "window:0", "window:1"})

    def test_complete_grid_budget_not_silently_truncated(self):
        data = response_session()
        data["settings"]["controls_max_candidates"] = 4
        result = model(data)
        self.assertEqual(result["optimization"]["status"], "unavailable")
        self.assertGreater(result["optimization"]["candidate_count"], result["optimization"]["max_candidates"])

    def test_shared_baseline_and_joint_axes_reused_in_response_uncertainty(self):
        data = response_session(positive_only=True)
        add_joint_draws(data)
        result = model(data)
        self.assertEqual(result["status"], "available")
        self.assertEqual(result["uncertainty"]["status"], "available")
        self.assertTrue(result["uncertainty"]["shared_baseline_covariance_preserved"])
        self.assertEqual(result["optimization"]["status"], "available")
        draws = np.asarray(result["jacobian"]["joint_draws"])
        # Both contrasts use exactly the same baseline realization, not two
        # independent baseline draws. Their X deviations must match draw-wise.
        np.testing.assert_allclose(draws[:, :, 0, 0] - JACOBIAN[0, 0],
                                   draws[:, :, 0, 1] - JACOBIAN[0, 1], atol=1e-12)
        self.assertTrue(any(row["ci95_px_s"] is not None for row in result["optimization"]["predictions"]))

    def test_independent_source_window_draws_not_misrepresented_as_joint_uncertainty(self):
        data = response_session(positive_only=True)
        add_joint_draws(data, independent_families=True)
        result = model(data)
        self.assertEqual(result["uncertainty"]["status"], "unavailable")
        self.assertNotIn("ci95", result["jacobian"])
        self.assertIsNone(result["optimization"]["all_tracked_ci95_pass"])
        self.assertEqual(result["optimization"]["status"], "unavailable")

    def test_known_statistical_response_noise_or_estimator_disagreement_vetoes_j_trial(self):
        for problem in ("noise", "estimator"):
            with self.subTest(problem=problem):
                data = response_session(positive_only=True)
                add_joint_draws(data, noise=20. if problem == "noise" else .02)
                if problem == "estimator":
                    statistical = data["runs"]["baseline_a"]["summary"]["primary_fit"]["uncertainty"]["statistical"]
                    statistical["estimate"][0] = 5.
                result = model(data)
                self.assertEqual(result["status"], "unavailable")
                self.assertEqual(result["optimization"]["status"], "unavailable")
                self.assertIsNotNone(result["jacobian"])

    def test_actual_time_budget_and_missing_costs_limit_diagnostic(self):
        data = response_session(changes=[dict(speed=2., heading=2.), dict(speed=-2., heading=-2.)])
        data["observing_constraints"]["available_time_s"] = 1.
        self.assertEqual(model(data)["experimental_design"]["status"], "unavailable")
        data = response_session(changes=[dict(speed=2., heading=2.), dict(speed=-2., heading=-2.)])
        for control in data["controls"].values():
            control.pop("capture_cost_s")
        data["observing_constraints"].pop("capture_duration_s")
        self.assertEqual(model(data)["experimental_design"]["status"], "unavailable")

    def test_capture_cost_cannot_substitute_for_eligible_actual_capture_duration(self):
        for problem in ("short", "tail", "slow_cadence", "long_exposure", "cost_understates_duration", "sample_budget"):
            with self.subTest(problem=problem):
                data = response_session(changes=[dict(speed=2., heading=2.)])
                constraints = data["observing_constraints"]
                if problem == "short":
                    constraints["capture_duration_s"] = 10.
                elif problem == "tail":
                    constraints["capture_duration_s"] = 40.
                elif problem == "slow_cadence":
                    constraints["frame_cadence_s"] = 10.
                elif problem == "long_exposure":
                    constraints.update(exposure_s=20., frame_cadence_s=20.)
                elif problem == "cost_understates_duration":
                    data["controls"]["speed"]["capture_cost_s"] = 10.
                    data["controls"]["heading"]["capture_cost_s"] = 10.
                else:
                    data["settings"]["max_samples"] = 8
                result = model(data)
                self.assertEqual(result["experimental_design"]["status"], "unavailable")
                self.assertIsNone(result["experimental_design"]["next_experiment"])
                self.assertEqual(constraints["capture_duration_s"], 10. if problem == "short" else 40. if problem == "tail" else 60.)

    def test_cached_experiment_cannot_bypass_changed_safe_marks_time_or_acquisition(self):
        for problem in ("safe_mark", "time", "duration", "cost"):
            with self.subTest(problem=problem):
                data = response_session(changes=[dict(speed=2., heading=2.)])
                data["models"] = dict(controls=model(data))
                self.assertEqual(data["models"]["controls"]["experimental_design"]["status"], "available")
                if problem == "safe_mark":
                    data["observing_constraints"]["safe_marked_interval_confirmed"] = False
                elif problem == "time":
                    data["observing_constraints"]["available_time_s"] = 1.
                elif problem == "duration":
                    data["observing_constraints"]["capture_duration_s"] = 10.
                else:
                    data["observing_constraints"]["setup_change_cost_s"] = 10000.
                advice = recommend_session(data)
                self.assertNotEqual(advice["next_action"]["kind"], "controlled_response_experiment")
                self.assertNotIn("trial", advice["next_action"])
                self.assertNotIn("experiment", advice["next_action"])

    def test_numeric_trial_respects_actual_time_plan_and_cannot_reuse_stale_budget(self):
        for problem in ("time", "duration", "cost"):
            with self.subTest(problem=problem):
                data = response_session()
                data["models"] = dict(controls=model(data))
                self.assertEqual(data["models"]["controls"]["optimization"]["status"], "available")
                if problem == "time":
                    data["observing_constraints"]["available_time_s"] = 1.
                elif problem == "duration":
                    data["observing_constraints"]["capture_duration_s"] = 10.
                else:
                    data["observing_constraints"]["setup_change_cost_s"] = 10000.
                self.assertEqual(model(data)["optimization"]["status"], "unavailable")
                advice = recommend_session(data)
                self.assertNotIn("trial", advice["next_action"])
                self.assertNotIn("experiment", advice["next_action"])

    def test_meeting_current_objective_stops_adjustment_despite_better_model_minimum(self):
        data = response_session(np.array([[-.1], [0.]]), baseline=(.4, .1), positive_only=True)
        for left, right in (("baseline_a", "baseline_b"), ("change0_a", "change0_b")):
            data["repeats"].append(dict(a=left, b=right, status="descriptive", compatible=True,
                basis="Compatible unchanged-state controlled repetitions at the same safe mark"))
        result = model(data)
        self.assertEqual(result["status"], "available")
        self.assertEqual(result["optimization"]["decision"], "keep_state_check_imaging")
        self.assertNotIn("changes", result["optimization"])
        data["models"] = dict(controls=result)
        advice = recommend_session(data)
        self.assertEqual(advice["next_action"]["kind"], "keep_speed")
        self.assertNotIn("trial", advice["next_action"])
        self.assertNotIn("experiment", advice["next_action"])

    def test_one_entrypoint_selects_supported_control_trial_and_partial_poor_conditions_stop(self):
        data = response_session()
        data["models"] = dict(controls=model(data))
        advice = recommend_session(data)
        self.assertEqual(advice["next_action"]["kind"], "local_control_trial")
        self.assertEqual(set(advice["next_action"]["trial"]["changes"]), {"speed"})
        self.assertTrue(advice["stopping_rules"]["stop_or_revert_trial"])
        self.assertTrue(advice["stopping_rules"]["conditions_too_poor"])
        data["observing_constraints"]["conditions_acceptable"] = False
        advice = recommend_session(data)
        self.assertEqual(advice["next_action"]["kind"], "pause_conditions")
        self.assertNotIn("trial", advice["next_action"])
        data["status"] = "partial"
        advice = recommend_session(data)
        self.assertEqual(advice["next_action"]["kind"], "complete_requested_evidence")
        self.assertNotIn("trial", advice["next_action"])


    def test_actual_persisted_motion_family_schema_supports_joint_controls_uncertainty(self):
        data = response_session(positive_only=True)
        add_joint_draws(data)
        for entry in data["runs"].values():
            members = {"primary": entry["summary"]["primary_fit"].pop("uncertainty")}
            for index, window in enumerate(entry["summary"]["windows"]):
                members[f"window:{index}"] = window["fit"].pop("uncertainty")
            entry["models"] = dict(motion_family=dict(status="available", complete=True, members=members))
        result = model(data)
        self.assertEqual(result["uncertainty"]["status"], "available")
        self.assertEqual(result["optimization"]["status"], "available")
        self.assertTrue(result["optimization"]["joint_target_95_pass"])

    def test_multi_control_trial_requires_explicit_permission_and_convex_support(self):
        data = response_session(np.array([[-.6, 0.], [0., -.6]]), baseline=(.8, .8))
        self.assertEqual(model(data)["optimization"]["status"], "unavailable")
        data["observing_constraints"]["max_controls_per_trial"] = 2
        result = model(data)
        self.assertEqual(result["optimization"]["status"], "available")
        self.assertEqual(set(result["optimization"]["changes"]), {"speed", "heading"})
        self.assertTrue(result["optimization"]["all_tracked_point_pass"])
        self.assertEqual(result["optimization"]["max_controls_per_trial"], 2)

    def test_real_differential_source_motion_can_be_learned_not_hidden_in_mean(self):
        data = response_session(star_responses={"one": JACOBIAN,
            "two": np.array([[-1., 0.], [0., -.2]])})
        for entry in data["runs"].values():
            summary = entry["summary"]
            multi = summary["multi_star"]
            if multi["max_velocity_difference_px_s"] > .5:
                flags = ["source_velocity_disagreement", "possible_field_dependent_motion"]
                summary["quality"]["flags"] = flags
                multi.update(flags=flags, projection_eligible=False)
                for window in multi["window_velocity_diagnostics"]:
                    window["velocity_agreement"] = False
        result = model(data)
        self.assertEqual(result["status"], "available")
        self.assertEqual(result["optimization"]["status"], "available")
        self.assertTrue(result["optimization"]["all_tracked_point_pass"])
        self.assertEqual({row["source_id"] for row in result["optimization"]["predictions"]}, {None, "one", "two"})
        data["models"] = dict(controls=result)
        advice = recommend_session(data)
        self.assertEqual(advice["next_action"]["kind"], "local_control_trial")

    def test_changed_active_or_safe_control_evidence_cannot_reuse_an_old_numeric_trial(self):
        for key in ("current_value", "safe_limits_confirmed"):
            with self.subTest(key=key):
                data = response_session()
                data["models"] = dict(controls=model(data))
                data["controls"]["speed"][key] = 1. if key == "current_value" else False
                advice = recommend_session(data)
                self.assertNotIn("trial", advice["next_action"])
                guard = next(g for g in advice["guards"] if g["name"] == "current_advanced_control_inputs_match_evaluated_trial")
                self.assertEqual(guard["status"], "failed")


class ScalarMappedControls(unittest.TestCase):
    def test_quantization_respects_independent_limits_mapping_domain_and_direction(self):
        data = controlled_session()
        data["controls"]["speed"]["increment"] = .005
        result = quantize_speed_trial(data, .984)
        self.assertEqual(result["status"], "available")
        self.assertEqual(result["increment_steps"], -3)
        self.assertAlmostEqual(result["physical_speed_multiplier"], .985)
        self.assertGreaterEqual(result["proposed_value"], .98)
        self.assertLessEqual(result["proposed_value"], 1.02)
        data["physical_speed_mapping"]["physical_speed_per_control_unit"] = -1.
        result = quantize_speed_trial(data, .984)
        self.assertEqual(result["increment_steps"], 3)
        self.assertAlmostEqual(result["physical_speed_multiplier"], .985)

    def test_unreachable_too_fine_or_unverified_mapping_withholds(self):
        for change in ("coarse", "fine", "domain", "active", "safety"):
            with self.subTest(change=change):
                data = controlled_session()
                if change == "coarse":
                    data["controls"]["speed"]["increment"] = .1
                elif change == "fine":
                    data["controls"]["speed"]["measurement_uncertainty"] = .02
                elif change == "domain":
                    data["physical_speed_mapping"]["min_value"] = 1.01
                elif change == "active":
                    data["controls"]["speed"]["current_confirmed"] = False
                else:
                    data["controls"]["speed"]["safe_limits_confirmed"] = None
                self.assertEqual(quantize_speed_trial(data, .984)["status"], "unavailable")

    def test_events_method_motion_disagreement_and_field_bounds_veto_scalar_trial(self):
        for change in ("event", "gap", "method", "field"):
            with self.subTest(change=change):
                data = controlled_session()
                models = {}
                if change == "event":
                    models["time_series"] = dict(events=[dict(kind="possible_step")])
                elif change == "gap":
                    models["time_series"] = dict(sampling=dict(gaps=[dict(time_interval=[1., 100.])]))
                elif change == "method":
                    models["psf_motion_comparison"] = comparable_psf_comparison(data, [1.2, .1])
                else:
                    models["field_motion"] = dict(status="available", quality=dict(rigid_model_adequate_for_all_sources=False))
                    data = controlled_session(on_stars={"a": (.8, .1), "b": (.82, .1)},
                        off_stars={"a": (-49.2, .1), "b": (-49.18, .1)})
                data["runs"]["on"]["models"] = models
                advice = recommend_session(data)
                self.assertNotIn("trial", advice["next_action"])
                self.assertTrue(all("trial" not in pair for pair in advice["per_pair"]))


    def test_actual_single_source_field_fallback_does_not_veto_mapped_scalar_trial(self):
        from tracking_field import analyse_field
        data = controlled_session()
        times = np.concatenate((np.linspace(0., 28., 16), np.linspace(30., 58., 16)))
        for run_index, (rid, entry) in enumerate(data["runs"].items()):
            vector = entry["summary"]["primary_fit"]
            rows = [dict(time=100000. + 100. * run_index + float(t), t_rel_s=float(t),
                x=4000. + vector["vx_px_s"] * float(t), y=500. + vector["vy_px_s"] * float(t),
                usable=True, path=f"{rid}/frame{index}.fits", frame_index=index,
                selected_index=index, exposure=.05, gain=100.) for index, t in enumerate(times)]
            entry["measurement"]["samples"] = rows
            field = analyse_field({"primary": rows}, {**data["settings"], "mode": "QUICK"})
            self.assertEqual(field["status"], "available")
            self.assertIsNone(field["fit"]["omega_rad_s"])
            self.assertFalse(field["quality"]["rigid_model_adequate_for_all_sources"])
            entry["models"] = dict(field_motion=field)
        advice = recommend_session(data)
        self.assertEqual(advice["next_action"]["kind"], "local_small_speed_trial")
        self.assertAlmostEqual(advice["next_action"]["trial"]["physical_speed_multiplier"], .984)

    def test_single_source_actual_psf_producer_shape_vetoes_motion_disagreement(self):
        data = controlled_session()
        data["runs"]["on"]["models"] = dict(per_source=dict(primary=dict(
            psf_motion_comparison=comparable_psf_comparison(data, [1.2, .1]))))
        self.assertNotIn("per_source", data["runs"]["on"]["summary"])
        advice = recommend_session(data)
        self.assertEqual(advice["next_action"]["kind"], "check_local_stability")
        self.assertNotIn("trial", advice["next_action"])
        self.assertTrue(all("trial" not in pair for pair in advice["per_pair"]))

    def test_known_family_window_interval_failure_cannot_be_hidden_by_passing_primary(self):
        data = controlled_session(on=(.3, .1))
        add_scalar_motion_family(data)
        for rid in ("on", "repeat"):
            member = data["runs"][rid]["models"]["motion_family"]["members"]["window:1"]
            member["statistical"]["ci95"][0] = [.1, .6]
        advice = recommend_session(data)
        self.assertNotEqual(advice["next_action"]["kind"], "keep_speed")
        decision = advice["per_run"]["on"]
        point = next(g for g in decision["guards"] if g["name"] == "every_tracked_primary_and_window_point_inside_target")
        bounds = next(g for g in decision["guards"] if g["name"] == "no_known_field_or_uncertainty_target_failure")
        self.assertEqual(point["status"], "passed")
        self.assertEqual(bounds["status"], "failed")

    def test_achievable_scalar_uncertainty_preserves_joint_families_and_shared_off_draws(self):
        data = add_scalar_motion_family(controlled_session())
        data["controls"]["speed"]["increment"] = .005
        advice = recommend_session(data)
        self.assertEqual(advice["next_action"]["kind"], "local_small_speed_trial")
        trial = advice["next_action"]["trial"]
        self.assertAlmostEqual(trial["physical_speed_multiplier"], .985)
        uncertainty = trial["uncertainty"]
        self.assertEqual(uncertainty["status"], "available")
        self.assertTrue(uncertainty["supports_trial"])
        self.assertTrue(uncertainty["joint_family_propagation"])
        self.assertTrue(uncertainty["shared_off_covariance_preserved"])
        self.assertEqual(uncertainty["shared_off_draw_indices"], list(range(200)))
        self.assertEqual(len(uncertainty["families"]), 6)
        self.assertTrue(all(row["fixed_multiplier"] == .985 for row in uncertainty["families"]))
        primary = next(row for row in uncertainty["families"] if row["run"] == "on" and row["scope"] == "primary")
        self.assertGreater(sum(primary["predicted_ci95_px_s"][0]) / 2, .02)
        json.dumps(advice, allow_nan=False)

    def test_known_unresolved_or_contrary_uncertainty_withholds_point_only_scalar_trial(self):
        for problem in ("unresolved_motor", "uncertain_fixed_reduction", "window", "estimator", "saved_pair_failure"):
            with self.subTest(problem=problem):
                data = controlled_session()
                if problem == "saved_pair_failure":
                    data["pairs"][0]["uncertainty"] = dict(status="unavailable",
                        reason="motor_response_not_resolved_from_joint_statistical_uncertainty")
                else:
                    add_scalar_motion_family(data, noise=1. if problem == "uncertain_fixed_reduction" else .01,
                        off_noise=30. if problem == "unresolved_motor" else None,
                        window_noise=1. if problem == "window" else None)
                    if problem == "estimator":
                        member = data["runs"]["on"]["models"]["motion_family"]["members"]["primary"]
                        member["statistical"]["estimate"][0] = 5.
                advice = recommend_session(data)
                self.assertEqual(advice["next_action"]["kind"], "check_response_uncertainty")
                self.assertTrue(all("trial" not in pair for pair in advice["per_pair"]))
                self.assertNotIn("trial", advice["next_action"])
                self.assertFalse(advice["per_pair"][0]["evidence"]["fixed_achievable_trial_uncertainty"]["supports_trial"])

    def test_nonjoint_complete_scalar_families_use_conservative_bounds_not_independent_stars(self):
        data = add_scalar_motion_family(controlled_session(), independent_families=True)
        advice = recommend_session(data)
        self.assertEqual(advice["next_action"]["kind"], "local_small_speed_trial")
        uncertainty = advice["next_action"]["trial"]["uncertainty"]
        self.assertEqual(uncertainty["status"], "available")
        self.assertFalse(uncertainty["joint_family_propagation"])
        self.assertIsNone(uncertainty["all_tracked_joint_target_95_pass"])
        self.assertLess(uncertainty["family_tail_probability"], .05)

    def test_statistically_bad_individual_star_window_is_not_hidden_by_common_translation(self):
        data = controlled_session(on_stars={"one": (.8, .1), "two": (.82, .12)},
            off_stars={"one": (-49.2, .1), "two": (-49.18, .12)})
        add_scalar_motion_family(data)
        for rid in ("on", "repeat"):
            statistical = data["runs"][rid]["models"]["motion_family"]["members"]["star:two:window:1"]["statistical"]
            point = np.array(statistical["estimate"])
            draws = np.tile(point, (200, 1))
            draws[:, 1] += np.tile([-2., 2.], 100)
            statistical.update(slope_draws=draws.tolist(), ci95=np.quantile(draws, [.025, .975], axis=0).T.tolist())
        advice = recommend_session(data)
        self.assertEqual(advice["next_action"]["kind"], "check_response_uncertainty")
        self.assertNotIn("trial", advice["next_action"])

    def test_actual_motion_family_producer_feeds_fixed_trial_uncertainty(self):
        from tracking_uncertainty import estimate_motion_family
        from test_tracking_recommendations import pair_projection
        data = controlled_session()
        data["settings"].update(mode="STANDARD", bootstrap_replicates=200,
            samples_per_window=128, max_samples=256, max_fit_pairs=32768, seed=31)
        times = np.concatenate((np.linspace(0., 29.5, 128), np.linspace(30., 59.5, 128)))
        for run_index, (rid, entry) in enumerate(data["runs"].items()):
            summary = entry["summary"]
            velocity = np.array([summary["primary_fit"][key] for key in ("vx_px_s", "vy_px_s")])
            residuals = np.random.default_rng(200 + run_index).normal(0., .0001, (256, 2))
            rows = [dict(time=100000. + 100. * run_index + float(t), t_rel_s=float(t),
                x=4000. + velocity[0] * float(t) + residuals[index, 0],
                y=500. + velocity[1] * float(t) + residuals[index, 1],
                usable=True, path=f"{rid}/synthetic-frame{index}.fits", frame_index=index,
                selected_index=index, exposure=.05, gain=100.) for index, t in enumerate(times)]
            family = estimate_motion_family({"primary": rows, "window:0": rows[:128],
                                             "window:1": rows[128:]}, data["settings"])
            self.assertTrue(family["complete"], family["reason"])
            summary.update(primary_fit=fit(family["members"]["primary"]["fit"]["slopes"], n=256, span=59.5),
                capture_sample_span_s=59.5, accepted_end_s=59.5, accepted_indices=list(range(256)))
            summary["quality"].update(n_samples=256, n_accepted=256)
            for index, window in enumerate(summary["windows"]):
                window.update(n=128, span_s=29.5, actual_end_s=30. * index + 29.5,
                    accepted_indices=list(range(128 * index, 128 * (index + 1))),
                    fit=fit(family["members"][f"window:{index}"]["fit"]["slopes"], n=128, span=29.5))
            summary["nonstationarity"].update(first_half=summary["windows"][0]["fit"],
                                              second_half=summary["windows"][1]["fit"])
            entry["measurement"]["samples"] = rows
            entry["models"] = dict(motion_family=family)
        data["pairs"][0]["projection"] = pair_projection(data["runs"]["on"], data["runs"]["off"])
        advice = recommend_session(data)
        self.assertEqual(advice["next_action"]["kind"], "local_small_speed_trial")
        uncertainty = advice["next_action"]["trial"]["uncertainty"]
        self.assertTrue(uncertainty["supports_trial"])
        self.assertTrue(uncertainty["joint_family_propagation"])
        self.assertEqual(uncertainty["status"], "available")

    def test_mapping_fallback_checks_convex_experimental_support_not_only_box_bounds(self):
        data = response_session(positive_only=True)
        data["models"] = dict(controls=model(data))
        data["controls"]["heading"]["current_value"] = 2.
        data["physical_speed_mapping"] = dict(control="speed", confirmed=True,
            source="Independent calibrated physical rate mapping", current_physical_speed=1.,
            physical_speed_per_control_unit=.016, unit="control_mark")
        # Current (speed=0, heading=2) is observed. (speed=1, heading=2) is inside
        # the coordinate box but outside the observed triangular convex support.
        self.assertEqual(quantize_speed_trial(data, 1.016)["status"], "unavailable")


if __name__ == "__main__":
    unittest.main()
