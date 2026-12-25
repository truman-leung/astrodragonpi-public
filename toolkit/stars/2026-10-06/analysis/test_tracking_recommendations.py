"""Pure recommendation-policy regressions using explicit synthetic result records.

No FITS, archive outputs, hardware, numerical fitter or external dependency is
used. Run directly with Python's unittest after integration; these fixtures test
advice gates, not measurement accuracy or physical-platform performance.
"""
from __future__ import annotations

import copy
import json
import math
import unittest

from tracking_recommendations import recommend_session


SETTINGS = dict(target_px_s=.5, window_s=30., min_samples=8,
                min_window_span_s=25., source_velocity_tolerance_px_s=.5)


def fit(velocity, n=16, span=28.):
    vx, vy = velocity
    return dict(n=n, span_s=span, vx_px_s=vx, vy_px_s=vy,
                norm_px_s=math.hypot(vx, vy), ols_vx_px_s=vx, ols_vy_px_s=vy)


def summary(velocity, window_velocities=None):
    velocities = window_velocities if window_velocities is not None else [velocity, velocity]
    windows = []
    for i, v in enumerate(velocities):
        windows.append(dict(nominal_start_s=30. * i, nominal_end_s=30. * (i + 1),
                            actual_start_s=30. * i, actual_end_s=30. * i + 28.,
                            span_s=28., n=16, fit=fit(v), eligible_duration=True,
                            meets_point=all(abs(x) < .5 for x in v),
                            accepted_indices=list(range(16 * i, 16 * (i + 1)))))
    return dict(settings=dict(SETTINGS), primary_fit=fit(velocity, n=32, span=58.),
                capture_sample_span_s=58., accepted_start_s=0., accepted_end_s=58.,
                accepted_indices=list(range(32)), windows=windows,
                target=dict(meets_point=all(abs(x) < .5 for x in velocity), strong_pass=None),
                quality=dict(flags=[], n_samples=32, n_accepted=32, n_excluded=0,
                             excluded_samples=[], local_shift_indices=[], missing_sample_fields=[],
                             invalid_sample_indices=[], large_observed_gaps=[], duplicate_timestamp_indices=[]),
                nonstationarity=dict(first_half=fit(velocities[0]), second_half=fit(velocities[-1])))


def run(velocity, state, *, stars=None, source_tolerance=.5):
    config = dict(state=state, state_source="Logged switch state", epoch="fixed_local_setup",
                  operating_state=dict(physical_drive_mark="current", alignment_mark="unchanged",
                                       travel_start_mark="centre", travel_end_mark="short safe interval"))
    if stars is None:
        return dict(config=config, summary=summary(velocity), manifest={}, measurement={})
    ids = list(stars)
    mean = tuple(sum(stars[s][i] for s in ids) / len(ids) for i in (0, 1))
    s = summary(mean)
    config["sources"] = [dict(id=sid, seed_xy=[10. + 100. * i, 10.]) for i, sid in enumerate(ids)]
    s["per_source"] = {sid: summary(v) for sid, v in stars.items()}
    spread = max(math.hypot(*(stars[a][i] - stars[b][i] for i in (0, 1)))
                 for j, a in enumerate(ids) for b in ids[j + 1:])
    flags = [] if spread <= source_tolerance else ["source_velocity_disagreement", "possible_field_dependent_motion"]
    diagnostics = []
    for w in s["windows"]:
        diagnostics.append({**{k: w[k] for k in ("nominal_start_s", "nominal_end_s", "actual_start_s", "actual_end_s", "span_s", "n")},
                            "per_source_fits": {sid: fit(v) for sid, v in stars.items()},
                            "max_velocity_difference_px_s": spread, "velocity_agreement": not flags})
    s["multi_star"] = dict(mode="multi_star", source_ids=ids, fixed_membership=True,
                           n_shared_samples=32, n_selected_frames=32, membership_changes_observed=False,
                           projection_eligible=not flags, flags=flags,
                           shared_per_source_fits={sid: fit(v, n=32, span=58.) for sid, v in stars.items()},
                           shared_fit_interval=dict(actual_start_s=0., actual_end_s=58., accepted_indices=list(range(32))),
                           max_velocity_difference_px_s=spread, source_velocity_tolerance_px_s=source_tolerance,
                           window_velocity_diagnostics=diagnostics)
    s["quality"]["flags"].extend(flags)
    return dict(config=config, summary=s, manifest={}, measurement={})


def pair_projection(on, off):
    # Independent fixture construction; this does not call the advice arithmetic.
    t = [on["summary"]["primary_fit"][k] for k in ("vx_px_s", "vy_px_s")]
    o = [off["summary"]["primary_fit"][k] for k in ("vx_px_s", "vy_px_s")]
    p = [a - b for a, b in zip(t, o)]
    norm2 = sum(x * x for x in p)
    f = -sum(a * b for a, b in zip(o, p)) / norm2 if norm2 > 1e-9 else None
    residual = [a + f * b for a, b in zip(o, p)] if f is not None else None
    return dict(T=t, O=o, P=p, f_opt=f, R_opt=residual,
                identifiable_physical_correction=f is not None and f > 0,
                residual_norm=math.hypot(*residual) if residual is not None else None)


def session(on=(.8, .1), off=(-49.2, .1), repeat=None, *, on_stars=None, off_stars=None,
            include_repeat=True, source_tolerance=.5):
    runs = {"on": run(on, "ON", stars=on_stars, source_tolerance=source_tolerance),
            "off": run(off, "OFF", stars=off_stars, source_tolerance=source_tolerance)}
    repeats = []
    if include_repeat:
        runs["repeat"] = run(on if repeat is None else repeat, "ON", stars=on_stars, source_tolerance=source_tolerance)
        repeats.append(dict(a="on", b="repeat", status="descriptive", compatible=True,
                            basis="Same identified field, current speed/alignment and same physically marked interval",
                            comparison=dict(delta_vx_px_s=0., delta_vy_px_s=0., matching_windows=[])))
    projection = pair_projection(runs["on"], runs["off"])
    return dict(session_id="arbitrary_target_and_platform", settings={**SETTINGS, "source_velocity_tolerance_px_s": source_tolerance},
                platforms={}, provenance={}, limitations=[], runs=runs, repeats=repeats,
                pairs=[dict(on="on", off="off", status="conditional" if projection["identifiable_physical_correction"] else "withheld",
                            compatible=True, basis="Same identified sources/camera/optics/alignment/epoch, same local marked travel",
                            off_reference_uses=1, projection=projection)])


def controlled_session(**kwargs):
    data = session(**kwargs)
    data["controls"] = {"speed": dict(unit="drive_mark", increment=.001,
        current_value=1., current_confirmed=True, min_value=.9, max_value=1.1,
        safe_limits_confirmed=True, positive_direction="increase marked drive control",
        source="Independent operator operating-limit record", max_trial_change=.02)}
    data["physical_speed_mapping"] = dict(control="speed", confirmed=True,
        source="Independent active-state physical-rate calibration", current_physical_speed=1.,
        physical_speed_per_control_unit=1., unit="drive_mark", min_value=.98, max_value=1.02)
    data["observing_constraints"] = dict(conditions_acceptable=True,
        safe_marked_interval_confirmed=True, source="Independent observing/marked-travel record")
    for entry in data["runs"].values():
        entry["config"]["operating_state"]["speed"] = dict(value=1., unit="drive_mark")
    return data


def guard(decision, name):
    return next(g for g in decision["guards"] if g["name"] == name)


class RecommendationBehavior(unittest.TestCase):
    def assert_no_trial(self, advice):
        self.assertNotIn("trial", advice["next_action"])
        self.assertTrue(all("trial" not in p for p in advice["per_pair"]))

    def test_control_prerequisites_withhold_action_but_retain_math(self):
        advice = recommend_session(session())
        self.assert_no_trial(advice)
        self.assertEqual(advice["next_action"]["kind"], "confirm_control_mapping")
        pair = advice["per_pair"][0]
        self.assertEqual(pair["status"], "withheld_control_prerequisites")
        self.assertFalse(pair["evidence"]["mathematical_candidate"]["actionable"])
        self.assertAlmostEqual(pair["evidence"]["mathematical_candidate"]["physical_speed_multiplier"], .984)
        self.assertEqual(guard(pair, "achievable_active_safe_supported_speed_control")["status"], "failed")

    def test_each_missing_active_increment_mapping_range_or_safety_guard_withholds(self):
        for change in ("increment", "active", "safe", "domain", "mapping", "measured_state", "fine_uncertain"):
            with self.subTest(change=change):
                data = controlled_session()
                control = data["controls"]["speed"]
                if change == "increment":
                    control["increment"] = None
                elif change == "active":
                    control["current_confirmed"] = False
                elif change == "safe":
                    control["safe_limits_confirmed"] = False
                elif change == "domain":
                    data["physical_speed_mapping"].pop("min_value")
                elif change == "mapping":
                    data["physical_speed_mapping"]["confirmed"] = False
                elif change == "measured_state":
                    data["runs"]["on"]["config"]["operating_state"]["speed"]["value"] = 1.02
                else:
                    control["measurement_uncertainty"] = .01
                advice = recommend_session(data)
                self.assert_no_trial(advice)

    def test_clean_local_trial_with_stable_repeat(self):
        data = controlled_session()
        original = copy.deepcopy(data)
        advice = recommend_session(data)
        self.assertEqual(data, original)
        self.assertEqual(advice["next_action"]["kind"], "local_small_speed_trial")
        trial = advice["next_action"]["trial"]
        self.assertAlmostEqual(trial["physical_speed_multiplier"], .984)
        self.assertAlmostEqual(trial["relative_change_percent"], -1.6)
        self.assertLess(trial["predicted_worst_absolute_axis_px_s"], trial["current_worst_absolute_axis_px_s"])
        self.assertTrue(trial["all_sampled_tracked_predictions_meet_point"])
        self.assertIn("point prediction", trial["prediction_kind"])
        self.assertIn("ON/OFF/ON", advice["next_action"]["verification"]["sequence"])
        self.assertIn("safe", " ".join(advice["next_action"]["verification"]["conditions"]))
        self.assertEqual(advice["per_pair"][0]["status"], "conditional_trial")
        self.assertEqual(advice["repeat_checks"][0]["status"], "stable_descriptive")
        self.assertEqual(advice["policy"]["variation_threshold_px_s"], .25)
        json.dumps(advice, allow_nan=False)

    def test_trial_is_capped_not_promised_to_cure(self):
        advice = recommend_session(controlled_session(off=(-9.2, .1)))
        self.assertEqual(advice["next_action"]["kind"], "local_small_speed_trial")
        self.assertAlmostEqual(advice["next_action"]["trial"]["physical_speed_multiplier"], .98)
        self.assertAlmostEqual(advice["next_action"]["trial"]["relative_change_percent"], -2.)
        self.assertFalse(advice["next_action"]["trial"]["all_sampled_tracked_predictions_meet_point"])
        self.assertIn("No full-travel", advice["next_action"]["reason"])

    def test_absent_repeat_withholds_even_when_projection_looks_good(self):
        advice = recommend_session(session(include_repeat=False))
        self.assert_no_trial(advice)
        self.assertEqual(advice["next_action"]["kind"], "repeat_same_interval")
        self.assertEqual(guard(advice["per_pair"][0], "eligible_same_state_stable_on_repeat")["status"], "unknown")
        self.assertIn("point-pass alone", advice["next_action"]["reason"])

    def test_repeat_must_have_same_explicit_operating_state_and_distinct_capture(self):
        for change in ("different_state", "missing_state", "self_repeat", "not_compatible", "different_platform"):
            with self.subTest(change=change):
                data = session()
                if change == "different_state":
                    data["runs"]["repeat"]["config"]["operating_state"]["travel_start_mark"] = "other"
                elif change == "missing_state":
                    data["runs"]["repeat"]["config"].pop("operating_state")
                elif change == "self_repeat":
                    data["repeats"][0]["b"] = "on"
                elif change == "not_compatible":
                    data["repeats"][0]["compatible"] = False
                else:
                    data["runs"]["repeat"]["config"]["platform_id"] = "another_platform"
                advice = recommend_session(data)
                self.assert_no_trial(advice)
                self.assertEqual(advice["next_action"]["kind"], "repeat_same_interval")

    def test_repeat_variation_and_matching_windows_are_required(self):
        data = session(repeat=(1.1, .1))
        advice = recommend_session(data)
        self.assert_no_trial(advice)
        self.assertEqual(advice["repeat_checks"][0]["status"], "withheld")
        self.assertEqual(guard(advice["repeat_checks"][0], "small_descriptive_repeat_variation")["status"], "failed")
        data = session()
        data["runs"]["repeat"]["summary"]["windows"][1]["fit"] = fit((1.1, .1))
        advice = recommend_session(data)
        self.assert_no_trial(advice)
        self.assertEqual(advice["next_action"]["kind"], "check_local_stability")

    def test_unstable_windows_jump_or_exclusion_withhold(self):
        for change in ("window", "half", "method", "jump", "excluded"):
            with self.subTest(change=change):
                data = session()
                s = data["runs"]["on"]["summary"]
                if change == "window":
                    s["windows"][1]["fit"] = fit((1.2, .1))
                elif change == "half":
                    s["nonstationarity"]["second_half"] = fit((1.2, .1))
                elif change == "method":
                    s["primary_fit"]["ols_vx_px_s"] = 1.2
                elif change == "jump":
                    s["quality"]["local_shift_indices"] = [17]
                else:
                    s["quality"].update(n_accepted=31, n_excluded=1, excluded_samples=[dict(index=17, reasons=["identity_lost"])])
                advice = recommend_session(data)
                self.assert_no_trial(advice)
                self.assertEqual(advice["per_pair"][0]["status"], "withheld")

    def test_all_sampled_windows_need_actual_span_fit_and_eligibility(self):
        for change in ("short_span", "missing_window", "missing_fit", "ineligible", "too_few_samples"):
            with self.subTest(change=change):
                data = session()
                windows = data["runs"]["on"]["summary"]["windows"]
                if change == "short_span":
                    windows[0].update(span_s=20., actual_end_s=20., fit=fit((.8, .1), span=20.))
                elif change == "missing_window":
                    windows.pop()
                elif change == "missing_fit":
                    windows[0]["fit"] = None
                elif change == "ineligible":
                    windows[0]["eligible_duration"] = False
                else:
                    windows[0]["n"] = 7
                    windows[0]["fit"]["n"] = 7
                advice = recommend_session(data)
                self.assert_no_trial(advice)
                self.assertEqual(advice["next_action"]["kind"], "measure_eligible_windows")
                self.assertEqual(guard(advice["per_run"]["on"], "all_sampled_windows_fit_and_duration_eligible")["status"], "failed")

    def test_already_good_stable_repeated_points_leave_speed_unchanged(self):
        advice = recommend_session(session(on=(.1, .1)))
        self.assert_no_trial(advice)
        self.assertEqual(advice["next_action"]["kind"], "keep_speed")
        self.assertEqual(advice["per_pair"][0]["status"], "unchanged")
        self.assertIn("intended imaging exposure", advice["next_action"]["title"])
        self.assertIn("not continuous", advice["next_action"]["reason"])
        advice = recommend_session(session(on=(.1, .1), include_repeat=False))
        self.assert_no_trial(advice)
        self.assertEqual(advice["next_action"]["kind"], "repeat_same_interval")

    def test_perpendicular_remainder_cannot_be_invented_away(self):
        advice = recommend_session(session(on=(.8, .8), off=(-49.2, .8)))
        self.assert_no_trial(advice)
        self.assertEqual(advice["next_action"]["kind"], "alignment_tilt_response")
        pair = advice["per_pair"][0]
        self.assertEqual(pair["decision"], "speed_only_insufficient_locally")
        self.assertIn("Speed-only is insufficient locally", pair["reason"])
        self.assertIn("no physical direction/degrees or mechanical diagnosis", pair["reason"])
        self.assertEqual(guard(pair, "speed_only_can_meet_all_local_sampled_axis_targets")["status"], "failed")

    def test_nonpositive_degenerate_nonfinite_or_inconsistent_projection(self):
        cases = [session(on=(2., 0.), off=(1., 0.)), session(on=(.8, .1), off=(.8, .1))]
        bad = session()
        bad["pairs"][0]["projection"]["f_opt"] = float("nan")
        cases.append(bad)
        bad = session()
        bad["pairs"][0]["projection"]["P"] = [0., 1.]
        cases.append(bad)
        for data in cases:
            with self.subTest(projection=data["pairs"][0]["projection"]):
                advice = recommend_session(data)
                self.assert_no_trial(advice)
                self.assertEqual(advice["per_pair"][0]["status"], "withheld")
                json.dumps(advice, allow_nan=False)

    def test_vector_norm_reduction_is_not_axis_drift_reduction(self):
        data = session(on=(.585, .215), off=(1.085, -1.285))
        projection = data["pairs"][0]["projection"]
        self.assertLess(math.hypot(*projection["R_opt"]), math.hypot(*projection["T"]))
        self.assertGreater(max(map(abs, projection["R_opt"])), max(map(abs, projection["T"])))
        advice = recommend_session(data)
        self.assert_no_trial(advice)
        self.assertEqual(guard(advice["per_pair"][0], "demonstrable_worst_absolute_axis_reduction")["status"], "failed")

    def test_healthy_multi_star_trial_has_individual_shared_time_predictions(self):
        on = {"common": (.8, .1), "second": (.82, .12)}
        off = {"common": (-49.2, .1), "second": (-49.18, .12)}
        data = controlled_session(on_stars=on, off_stars=off)
        # Source order is not identity; 'common' is a legal source name and must
        # not overwrite the internal common-translation measurement.
        data["runs"]["off"]["config"]["sources"].reverse()
        advice = recommend_session(data)
        self.assertEqual(advice["next_action"]["kind"], "local_small_speed_trial")
        records = advice["per_pair"][0]["evidence"]["point_predictions"]
        self.assertEqual({r["source_id"] for r in records}, {None, "common", "second"})
        self.assertEqual(len(records), 18)
        self.assertTrue(all(r["predicted_point_pass"] for r in records))
        f = advice["next_action"]["trial"]["physical_speed_multiplier"]
        for record in records:
            for t, o, predicted in zip(record["current_velocity_px_s"], record["off_velocity_px_s"], record["predicted_velocity_px_s"]):
                self.assertAlmostEqual(predicted, o + f * (t - o))

    def test_partial_source_loss_and_disagreement_do_not_become_a_mean_cure(self):
        on = {"one": (.8, .1), "two": (.82, .12)}
        off = {"one": (-49.2, .1), "two": (-49.18, .12)}
        data = session(on_stars=on, off_stars=off)
        multi = data["runs"]["on"]["summary"]["multi_star"]
        multi.update(n_shared_samples=31, membership_changes_observed=True,
                     projection_eligible=False, flags=["source_loss_or_invalid_common_samples"])
        advice = recommend_session(data)
        self.assert_no_trial(advice)
        self.assertEqual(advice["next_action"]["kind"], "check_sources")
        opposed = session(on_stars={"one": (.8, .1), "two": (-.8, -.1)},
                          off_stars={"one": (-49.2, .1), "two": (-50.8, -.1)})
        advice = recommend_session(opposed)
        self.assert_no_trial(advice)
        self.assertNotEqual(advice["next_action"]["kind"], "keep_speed")
        self.assertEqual(advice["next_action"]["kind"], "check_sources")

    def test_aggregate_candidate_must_not_amplify_individual_out_of_target_axis(self):
        on = {"one": (.8, .495), "two": (.8, .485)}
        off = {"one": (-49.2, .995), "two": (-49.2, .505)}
        advice = recommend_session(session(on_stars=on, off_stars=off))
        self.assert_no_trial(advice)
        pair = advice["per_pair"][0]
        self.assertEqual(guard(pair, "speed_only_can_meet_all_local_sampled_axis_targets")["status"], "passed")
        self.assertEqual(guard(pair, "no_tracked_source_axis_degradation_outside_target")["status"], "failed")
        records = pair["evidence"]["point_predictions"]
        aggregate = next(r for r in records if r["run"] == "on" and r["scope"] == "primary" and r["source_id"] is None)
        individual = next(r for r in records if r["run"] == "on" and r["scope"] == "primary" and r["source_id"] == "one")
        self.assertTrue(aggregate["predicted_point_pass"])
        self.assertFalse(individual["predicted_point_pass"])
        self.assertGreater(individual["predicted_velocity_px_s"][1], .5)

    def test_empty_shared_source_speed_interval_is_not_aggregate_feasibility(self):
        data = session(on_stars={"one": (.8, .495), "two": (1.1, .485)},
                       off_stars={"one": (-49.2, .995), "two": (-48.9, .505)}, source_tolerance=1.)
        advice = recommend_session(data)
        self.assert_no_trial(advice)
        self.assertEqual(advice["per_pair"][0]["decision"], "speed_only_insufficient_locally")
        g = guard(advice["per_pair"][0], "speed_only_can_meet_all_local_sampled_axis_targets")
        self.assertIsNone(g["evidence"]["all_tracked_sources_windows_repeats_interval_open"])
        self.assertIn("not used as per-star feasibility", g["evidence"]["note"])

    def test_arbitrary_design_and_reported_controller_numbers_do_not_supply_commands(self):
        for design in ("linear actuator", "equatorial cradle", "unknown bespoke design"):
            with self.subTest(design=design):
                data = session()
                data["platforms"] = {"custom": dict(design=design, source="Observer description", parameters=[])}
                data["provenance"] = dict(controller_setting=232000, microsteps=8)
                for r in data["runs"].values():
                    r["config"]["platform_id"] = "custom"
                    r["config"]["operating_state"]["reported_controller_number"] = 232000
                advice = recommend_session(data)
                self.assert_no_trial(advice)
                self.assertEqual(advice["next_action"]["kind"], "confirm_control_mapping")
                self.assertFalse(advice["controller_conversion"]["available"])
                def check_keys(value):
                    if isinstance(value, dict):
                        self.assertNotIn("controller_command", value)
                        self.assertNotIn("controller_setting", value)
                        for child in value.values():
                            check_keys(child)
                    elif isinstance(value, list):
                        for child in value:
                            check_keys(child)
                check_keys(advice)

    def test_decision_trace_has_guard_status_evidence_and_json_pointers(self):
        advice = recommend_session(session())
        decisions = [*advice["per_run"].values(), *advice["per_pair"], *advice["repeat_checks"], advice]
        for decision in decisions:
            self.assertTrue(decision["guards"])
            for g in decision["guards"]:
                self.assertIn(g["status"], ("passed", "failed", "unknown"))
                self.assertTrue(g["name"])
                self.assertIn("evidence", g)
                self.assertTrue(g["paths"])
                self.assertTrue(all(p.startswith("/") for p in g["paths"]))

    def test_supporting_repeat_reuses_evaluated_local_off_without_missing_pair_action(self):
        data = session()
        advice = recommend_session(data)
        self.assert_no_trial(advice)
        self.assertEqual(advice["next_action"]["kind"], "confirm_control_mapping")
        repeated = advice["per_run"]["repeat"]
        self.assertEqual(repeated["decision"], "supports_evaluated_local_pair")
        self.assertEqual(repeated["evidence"]["shared_local_off_references"][0]["off"], "off")
        self.assertIn("not an independent trial", repeated["reason"])
        self.assertEqual(data["pairs"][0]["off_reference_uses"], 1)

    def test_unrelated_run_still_keeps_missing_reference_and_quality_priorities(self):
        data = controlled_session()
        for rid in ("unrelated", "unrelated_repeat"):
            data["runs"][rid] = run((1.2, .1), "ON")
            data["runs"][rid]["config"]["epoch"] = "another_field_epoch"
        data["repeats"].append(dict(a="unrelated", b="unrelated_repeat", status="descriptive",
                                    compatible=True, basis="Same other field and marked interval, unchanged state"))
        advice = recommend_session(data)
        self.assertEqual(advice["per_pair"][0]["decision"], "local_small_speed_trial")
        self.assertEqual(advice["next_action"]["kind"], "obtain_local_pair")
        self.assertEqual(advice["next_action"]["run_ids"][0], "unrelated")
        data["runs"]["unrelated"]["summary"]["quality"]["local_shift_indices"] = [17]
        advice = recommend_session(data)
        self.assertEqual(advice["next_action"]["kind"], "check_sources")
        self.assertEqual(guard(advice["per_run"]["unrelated"], "clean_selected_measurements")["status"], "failed")

    def test_timestamp_exclusions_and_empty_selection_windows_withhold(self):
        for selection in (dict(excluded_time_frame_indices=[0], window_count=2, empty_window_count=0),
                          dict(excluded_time_frame_indices=[], window_count=3, empty_window_count=1)):
            with self.subTest(selection=selection):
                data = session()
                data["runs"]["on"]["measurement"]["selection"] = selection
                advice = recommend_session(data)
                self.assert_no_trial(advice)
                self.assertEqual(advice["per_pair"][0]["status"], "withheld")

    def test_individual_star_half_variation_is_not_hidden_by_translation(self):
        data = session(on_stars={"one": (.8, .1), "two": (.82, .12)},
                       off_stars={"one": (-49.2, .1), "two": (-49.18, .12)})
        data["runs"]["on"]["summary"]["per_source"]["one"]["nonstationarity"]["second_half"] = fit((1.2, .1))
        advice = recommend_session(data)
        self.assert_no_trial(advice)
        self.assertEqual(guard(advice["per_run"]["on"], "small_descriptive_within_run_variation")["status"], "failed")

    def test_clean_multi_star_short_tail_requests_time_coverage_not_source_repair(self):
        stars = {"one": (.13, -.24), "two": (.13001, -.24001)}
        data = session(on_stars=stars, off_stars=stars, include_repeat=False)
        data["runs"] = {"on": data["runs"]["on"]}
        data["pairs"] = []
        aggregate = data["runs"]["on"]["summary"]
        for sid, s in [(None, aggregate), *aggregate["per_source"].items()]:
            velocity = stars[sid] if sid is not None else (.130005, -.240005)
            s.update(capture_sample_span_s=32., accepted_end_s=32., accepted_indices=list(range(20)),
                     primary_fit=fit(velocity, n=20, span=32.))
            s["quality"].update(n_samples=20, n_accepted=20)
            s["windows"][0].update(actual_end_s=29., span_s=29., n=17,
                                    fit=fit(velocity, n=17, span=29.), accepted_indices=list(range(17)))
            s["windows"][1].update(actual_start_s=30., actual_end_s=32., span_s=2., n=3,
                                    fit=None, eligible_duration=False, meets_point=None, accepted_indices=[17, 18, 19])
        multi = aggregate["multi_star"]
        multi.update(n_shared_samples=20, n_selected_frames=20,
                     shared_per_source_fits={sid: fit(v, n=20, span=32.) for sid, v in stars.items()})
        for index, (window, diagnostic) in enumerate(zip(aggregate["windows"], multi["window_velocity_diagnostics"])):
            diagnostic.update({key: window[key] for key in ("actual_start_s", "actual_end_s", "span_s", "n")})
            diagnostic["per_source_fits"] = ({sid: fit(v, n=17, span=29.) for sid, v in stars.items()}
                                             if index == 0 else {sid: None for sid in stars})
            diagnostic["velocity_agreement"] = True if index == 0 else None
            diagnostic["max_velocity_difference_px_s"] = multi["max_velocity_difference_px_s"] if index == 0 else None
        advice = recommend_session(data)
        self.assert_no_trial(advice)
        self.assertEqual(advice["next_action"]["kind"], "measure_eligible_windows")
        self.assertEqual(guard(advice["per_run"]["on"], "fixed_source_membership_without_reported_disagreement")["status"], "passed")
        self.assertEqual(guard(advice["per_run"]["on"], "fixed_complete_agreeing_shared_time_sources")["status"], "failed")
        for problem in ("loss", "disagreement"):
            with self.subTest(problem=problem):
                bad = copy.deepcopy(data)
                multi = bad["runs"]["on"]["summary"]["multi_star"]
                if problem == "loss":
                    multi.update(n_shared_samples=19, membership_changes_observed=True,
                                 projection_eligible=False, flags=["source_loss_or_invalid_common_samples"])
                else:
                    multi["flags"] = ["source_velocity_disagreement"]
                    multi["window_velocity_diagnostics"][0]["velocity_agreement"] = False
                advice = recommend_session(bad)
                self.assert_no_trial(advice)
                self.assertEqual(advice["next_action"]["kind"], "check_sources")

    def test_missing_or_invalid_records_are_conservative_and_json_safe(self):
        inputs = [None, {}, dict(status="inspection_only", manifests={}),
                  dict(settings=dict(SETTINGS), runs={"broken": None})]
        bad = session()
        bad["settings"]["target_px_s"] = float("inf")
        inputs.append(bad)
        bad = session()
        bad["pairs"] = [dict(on=[], off={}, status="conditional", basis="invalid run references")]
        bad["repeats"] = [dict(a=[], b={})]
        inputs.append(bad)
        bad = session(on_stars={"one": (.8, .1), "two": (.82, .12)},
                      off_stars={"one": (-49.2, .1), "two": (-49.18, .12)})
        bad["runs"]["on"]["summary"]["multi_star"]["source_ids"] = [{"invalid": "id"}]
        inputs.append(bad)
        for data in inputs:
            with self.subTest(data=data):
                advice = recommend_session(data)
                self.assert_no_trial(advice)
                self.assertFalse(advice["controller_conversion"]["available"])
                json.dumps(advice, allow_nan=False)


if __name__ == "__main__":
    unittest.main()
