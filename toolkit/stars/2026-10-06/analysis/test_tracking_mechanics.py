"""Closed-form conditional mechanics and explicit unsupported-case regressions.

No archived data, controller state or geometry renderer is touched.  These tests
check reference/design mathematics, not the as-built validity of a platform.
"""
from __future__ import annotations

import copy
import json
import math
import unittest

from platform_context import validate_platforms
from tracking_mechanics import (
    SIDEREAL_DAY_S, MEAN_SOLAR_DAY_S, VOGEL_PLANNING_URL, VOGEL_VNS_URL,
    analyse_mechanics, validate_model,
)


def quantity(value, unit, basis="design", **changes):
    result = {"value": value, "unit": unit, "basis": basis,
              "source": "Explicit test geometry/evidence, not a real platform"}
    result.update(changes)
    return result


def circular():
    return {
        "kind": "circular_segment", "source": "Circular tangent design definition", "basis": "design",
        "parameters": {"polar_axis_radius": quantity(480, "mm"), "roller_radius": quantity(4, "mm")},
        "conventions": {"contact": "tangent_to_polar_circle"},
        "assumptions": {"no_slip": True, "rigid_contact": True},
    }


def measured():
    return {
        "kind": "measured_effective_lever", "source": "Measured travel-coordinate/drive-distance table",
        "basis": "measured",
        "parameters": {
            "roller_radius": quantity(4, "mm", "measured"),
            "samples": [
                {"position": quantity(-10, "deg", "measured"),
                 "effective_lever": quantity(400, "mm/rad", "measured")},
                {"position": quantity(0, "rad", "measured"),
                 "effective_lever": quantity(48, "cm/rad", "measured")},
                {"position": quantity(10, "degree", "measured"),
                 "effective_lever": quantity(0.6, "m/rad", "measured")},
            ],
        },
        "conventions": {"position": "polar_rotation", "lever": "drive_distance_per_polar_radian"},
        "assumptions": {"no_slip": True, "rigid_contact": True},
    }


def vogel():
    return {
        "kind": "vogel_vns", "source": "Explicit Vogel graphical construction", "basis": "design",
        "parameters": {
            "polar_axis_radius": quantity(1000, "mm"), "latitude": quantity(60, "deg"),
            "sector_yaw": quantity(math.pi / 3, "rad"),
            "profile_angles": [quantity(-90, "deg"), quantity(-30, "deg"),
                               quantity(0, "rad"), quantity(30, "degree"), quantity(90, "deg")],
        },
        "conventions": {"latitude": "north_positive",
                        "sector_yaw": "vertical_axis_rotation_from_east_west",
                        "profile_angle": "zero_at_bottom_positive_x", "profile_axes": "x_horizontal_z_up"},
    }


def platform(model, **changes):
    result = {"design": "Free-text build label that must not select a model",
              "source": "Test provenance", "model": model}
    result.update(changes)
    return result


def model_result(model):
    return analyse_mechanics({"fixture": platform(model)})["platforms"]["fixture"]


class ReferenceAndCircularTests(unittest.TestCase):
    def test_sidereal_not_mean_solar_reference(self):
        result = analyse_mechanics({})
        self.assertEqual(result["status"], "not_requested")
        reference = result["reference_rotation"]
        self.assertEqual(reference["sidereal_day_s"], 86164.0905)
        self.assertEqual(reference["mean_solar_day_s"], 86400)
        self.assertAlmostEqual(reference["sidereal_angular_speed_arcsec_s"], 15.0410686, places=7)
        self.assertAlmostEqual(reference["sidereal_angular_speed_rad_s"], 2 * math.pi / 86164.0905)
        self.assertGreater(reference["sidereal_angular_speed_rad_s"], reference["mean_solar_angular_speed_rad_s"])
        self.assertAlmostEqual(reference["sidereal_over_mean_solar_speed"], 86400 / 86164.0905)

    def test_circular_constant_lever_closed_form(self):
        result = model_result(circular())
        self.assertEqual(result["status"], "available")
        self.assertAlmostEqual(result["polar_axis_radius_m"], 0.480)
        self.assertAlmostEqual(result["roller_radius_m"], 0.004)
        self.assertAlmostEqual(result["effective_lever_m_per_rad"], 0.480)
        self.assertAlmostEqual(result["profile_curvature_radius_m"], 0.480)
        rates = result["kinematics"]
        self.assertAlmostEqual(rates["roller_turns_per_polar_turn"], 120)
        self.assertAlmostEqual(rates["required_roller_rpm"], 120 * 60 / 86164.0905)
        self.assertAlmostEqual(rates["required_drive_surface_speed_m_s"], 0.480 * 2 * math.pi / 86164.0905)
        self.assertAlmostEqual(0.004 * rates["required_roller_angular_speed_rad_s"],
                               0.480 * rates["target_polar_angular_speed_rad_s"])
        self.assertAlmostEqual(rates["required_roller_angular_speed_rad_s"] /
                               rates["mean_solar_comparison_roller_angular_speed_rad_s"],
                               MEAN_SOLAR_DAY_S / SIDEREAL_DAY_S)

    def test_metric_conversion_is_explicit_and_uncertainty_preserved(self):
        model = circular()
        model["parameters"]["polar_axis_radius"] = quantity(48, "cm", uncertainty=0.05)
        model["parameters"]["roller_radius"] = quantity(4000, "um", "measured", uncertainty=10)
        original = copy.deepcopy(model)
        result = model_result(model)
        self.assertAlmostEqual(result["effective_lever_m_per_rad"], 0.480)
        self.assertAlmostEqual(result["roller_radius_m"], 0.004)
        self.assertEqual(result["input_model"], original)
        self.assertNotIn("ci95", result["kinematics"])
        self.assertEqual(model, original)

    def test_missing_or_false_contact_assumptions_withhold_rates(self):
        for key in ("no_slip", "rigid_contact"):
            for value in (False, None):
                model = circular()
                if value is None:
                    del model["assumptions"][key]
                else:
                    model["assumptions"][key] = value
                with self.subTest(key=key, value=value):
                    result = model_result(model)
                    self.assertEqual(result["status"], "unavailable")
                    self.assertIn(f"assumptions.{key}=true", result["missing_prerequisites"])
                    self.assertNotIn("kinematics", result)

    def test_circular_geometry_convention_is_required_not_assumed(self):
        model = circular()
        del model["conventions"]
        result = model_result(model)
        self.assertEqual(result["status"], "unavailable")
        self.assertIn("conventions.contact", result["missing_prerequisites"])
        model["conventions"] = {"contact": "arbitrary_tangent"}
        with self.assertRaisesRegex(ValueError, "unsupported convention"):
            validate_model(model)

    def test_unrepresentable_rate_is_explicitly_unavailable(self):
        model = circular()
        model["parameters"]["polar_axis_radius"] = quantity(1e300, "m")
        model["parameters"]["roller_radius"] = quantity(1e-300, "m")
        result = model_result(model)
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(result["kinematics"]["status"], "unavailable")
        json.dumps(result, allow_nan=False)

    def test_representable_rate_avoids_intermediate_multiplication_overflow(self):
        model = circular()
        model["parameters"]["polar_axis_radius"] = quantity(1e300, "m")
        model["parameters"]["roller_radius"] = quantity(1e-7, "m")
        result = model_result(model)
        self.assertEqual(result["status"], "available")
        self.assertTrue(math.isfinite(result["kinematics"]["required_roller_rpm"]))
        self.assertAlmostEqual(result["kinematics"]["required_roller_rpm"] / 1e307,
                               60 / SIDEREAL_DAY_S)
        json.dumps(result, allow_nan=False)


class MeasuredLeverTests(unittest.TestCase):
    def test_exact_samples_and_no_slip_invariant(self):
        result = model_result(measured())
        self.assertEqual(result["status"], "available")
        self.assertEqual(result["position_unit"], "rad")
        self.assertEqual(result["coverage"], "complete")
        self.assertEqual(result["available_positions"], 3)
        for index, (row, lever) in enumerate(zip(result["predictions"], (0.4, 0.48, 0.6))):
            self.assertEqual(row["sample_indices"], [index])
            self.assertAlmostEqual(row["effective_lever_m_per_rad"], lever)
            rates = row["kinematics"]
            self.assertAlmostEqual(0.004 * rates["required_roller_angular_speed_rad_s"],
                                   lever * 2 * math.pi / 86164.0905)
        self.assertGreater(result["predictions"][2]["kinematics"]["required_roller_rpm"],
                           result["predictions"][0]["kinematics"]["required_roller_rpm"])

    def test_piecewise_interpolation_closed_form(self):
        model = measured()
        model["parameters"]["query_positions"] = [quantity(-5, "deg", "measured"),
                                                  quantity(5 * math.pi / 180, "rad", "measured")]
        result = model_result(model)
        for row, lever, indices in zip(result["predictions"], (0.44, 0.54), ([0, 1], [1, 2])):
            self.assertEqual(row["status"], "available")
            self.assertAlmostEqual(row["effective_lever_m_per_rad"], lever)
            self.assertEqual(row["sample_indices"], indices)
            self.assertAlmostEqual(row["interpolation_fraction"], 0.5)

    def test_queries_outside_observed_bounds_are_never_clipped(self):
        model = measured()
        model["parameters"]["query_positions"] = [quantity(value, "deg", "measured")
                                                  for value in (-10.001, -10, 0, 10, 10.001)]
        result = model_result(model)
        self.assertEqual(result["status"], "available")
        self.assertEqual(result["coverage"], "partial")
        self.assertEqual(result["requested_positions"], 5)
        self.assertEqual(result["available_positions"], 3)
        self.assertEqual([row["status"] for row in result["predictions"]],
                         ["unavailable", "available", "available", "available", "unavailable"])
        for row in (result["predictions"][0], result["predictions"][-1]):
            self.assertNotIn("effective_lever_m_per_rad", row)
            self.assertNotIn("kinematics", row)
            self.assertIn("extrapolation", row["reason"])
        model["parameters"]["query_positions"] = [quantity(11, "deg", "measured")]
        self.assertEqual(model_result(model)["status"], "unavailable")

    def test_physical_linear_travel_coordinate_with_mixed_metric_units(self):
        model = measured()
        model["conventions"]["position"] = "marked_travel_coordinate"
        for sample, value, unit in zip(model["parameters"]["samples"], (0, 5, 100), ("m", "cm", "mm")):
            sample["position"] = quantity(value, unit, "measured")
        model["parameters"]["query_positions"] = [quantity(25, "mm", "measured")]
        result = model_result(model)
        self.assertEqual(result["position_unit"], "m")
        self.assertEqual(result["observed_range"], [0, 0.1])
        self.assertAlmostEqual(result["predictions"][0]["effective_lever_m_per_rad"], 0.44)

    def test_position_dimension_mismatch_rejected(self):
        model = measured()
        model["parameters"]["samples"][1]["position"] = quantity(0, "mm", "measured")
        with self.assertRaisesRegex(ValueError, "mixed position dimensions"):
            validate_model(model)
        model = measured()
        model["parameters"]["query_positions"] = [quantity(4, "mm", "measured")]
        with self.assertRaisesRegex(ValueError, "mixed position dimensions"):
            validate_model(model)
        model = measured()
        model["conventions"]["position"] = "marked_travel_coordinate"
        with self.assertRaisesRegex(ValueError, "position units do not match"):
            validate_model(model)

    def test_length_radius_is_not_effective_lever_measurement(self):
        model = measured()
        model["parameters"]["samples"][0]["effective_lever"]["unit"] = "mm"
        with self.assertRaisesRegex(ValueError, "unsupported unit"):
            validate_model(model)

    def test_one_or_zero_samples_lack_identifiable_interpolation(self):
        for count in (0, 1):
            model = measured()
            model["parameters"]["samples"] = model["parameters"]["samples"][:count]
            with self.subTest(count=count):
                result = model_result(model)
                self.assertEqual(result["status"], "unavailable")
                self.assertIn("at least two measured effective-lever samples", result["missing_prerequisites"])

    def test_duplicate_or_reversed_positions_rejected_after_conversion(self):
        for position in (-10 * math.pi / 180, -11 * math.pi / 180):
            model = measured()
            model["parameters"]["samples"][1]["position"] = quantity(position, "rad", "measured")
            with self.subTest(position=position), self.assertRaisesRegex(ValueError, "strictly increasing"):
                validate_model(model)

    def test_unrepresentable_interpolation_span_is_rejected(self):
        model = measured()
        model["conventions"]["position"] = "marked_travel_coordinate"
        model["parameters"]["samples"] = model["parameters"]["samples"][:2]
        for sample, position in zip(model["parameters"]["samples"], (-1e308, 1e308)):
            sample["position"] = quantity(position, "m", "measured")
        with self.assertRaisesRegex(ValueError, "adjacent position span"):
            validate_model(model)

    def test_nonmeasured_geometry_is_not_silently_promoted(self):
        models = []
        model = measured()
        model["basis"] = "design"
        models.append(model)
        for key in ("position", "effective_lever"):
            model = measured()
            model["parameters"]["samples"][1][key]["basis"] = "reported"
            models.append(model)
        model = measured()
        model["parameters"]["roller_radius"]["basis"] = "design"
        models.append(model)
        for model in models:
            with self.subTest(model=model):
                result = model_result(model)
                self.assertEqual(result["status"], "unavailable")
                self.assertTrue(result["missing_prerequisites"])

    def test_time_is_not_platform_position(self):
        model = measured()
        model["parameters"]["samples"][0]["position"]["unit"] = "s"
        with self.assertRaisesRegex(ValueError, "unsupported unit"):
            validate_model(model)
        model = measured()
        model["conventions"]["position"] = "elapsed_time"
        with self.assertRaisesRegex(ValueError, "unsupported convention"):
            validate_model(model)

    def test_explicit_empty_queries_do_not_invent_a_request(self):
        model = measured()
        model["parameters"]["query_positions"] = []
        result = model_result(model)
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(result["predictions"], [])
        self.assertEqual(result["requested_positions"], 0)


class VogelProjectionTests(unittest.TestCase):
    def test_projection_and_stretch_closed_form(self):
        result = model_result(vogel())
        self.assertEqual(result["status"], "available")
        self.assertAlmostEqual(result["profile_horizontal_semiaxis_m"], 2)
        self.assertAlmostEqual(result["profile_vertical_semiaxis_m"], 0.5)
        self.assertAlmostEqual(result["projection_vertical_factor"], 0.5)
        self.assertAlmostEqual(result["yaw_horizontal_stretch"], 2)
        left, bottom, right = result["curve"][1:4]
        self.assertAlmostEqual(left["x_m"], -1)
        self.assertAlmostEqual(right["x_m"], 1)
        self.assertAlmostEqual(left["z_m"], -math.sqrt(3) / 4)
        self.assertAlmostEqual(right["z_m"], -math.sqrt(3) / 4)
        self.assertAlmostEqual(bottom["z_m"], -0.5)
        self.assertAlmostEqual(bottom["x_m"], 0)
        self.assertAlmostEqual(bottom["profile_arc_derivative_m_per_rad"], 2)
        self.assertAlmostEqual(bottom["profile_curvature_radius_m"], 8)
        self.assertAlmostEqual(result["curve"][0]["profile_curvature_radius_m"], 0.125)
        self.assertIn(VOGEL_PLANNING_URL, result["source_references"])
        self.assertIn(VOGEL_VNS_URL, result["source_references"])

    def test_ellipse_projection_and_tangent_invariants(self):
        model = vogel()
        result = model_result(model)
        a, b = result["profile_horizontal_semiaxis_m"], result["profile_vertical_semiaxis_m"]
        for row in result["curve"]:
            phi = row["profile_angle_rad"]
            self.assertAlmostEqual((row["x_m"] / a) ** 2 + (row["z_m"] / b) ** 2, 1)
            self.assertAlmostEqual(row["x_m"] * math.cos(result["sector_yaw_rad"]), math.sin(phi))
            self.assertAlmostEqual(row["z_m"] / math.cos(result["latitude_rad"]), -math.cos(phi))
            self.assertAlmostEqual(row["x_m"] * row["tangent_x_m_per_rad"] / a ** 2 +
                                   row["z_m"] * row["tangent_z_m_per_rad"] / b ** 2, 0)
            self.assertAlmostEqual(row["height_above_profile_bottom_m"], row["z_m"] + b)
        phi = result["curve"][3]["profile_angle_rad"]
        epsilon = 1e-6
        dx = (a * math.sin(phi + epsilon) - a * math.sin(phi - epsilon)) / (2 * epsilon)
        dz = (-b * math.cos(phi + epsilon) + b * math.cos(phi - epsilon)) / (2 * epsilon)
        self.assertAlmostEqual(result["curve"][3]["tangent_x_m_per_rad"], dx, places=8)
        self.assertAlmostEqual(result["curve"][3]["tangent_z_m_per_rad"], dz, places=8)

    def test_signed_yaw_changes_no_stretch_magnitude(self):
        model = vogel()
        positive = model_result(model)
        model["parameters"]["sector_yaw"]["value"] *= -1
        negative = model_result(model)
        self.assertEqual(positive["curve"], negative["curve"])
        self.assertAlmostEqual(positive["sector_yaw_rad"], -negative["sector_yaw_rad"])
        self.assertIn("mirrored", " ".join(negative["limitations"]))

    def test_static_profile_is_never_a_rolling_lever(self):
        model = vogel()
        model["parameters"]["roller_radius"] = quantity(4, "mm", "measured")
        model["assumptions"] = {"no_slip": True, "rigid_contact": True}
        result = model_result(model)
        self.assertEqual(result["status"], "available")
        self.assertEqual(result["kinematics"]["status"], "unavailable")
        self.assertIn("profile arc derivative is not", result["kinematics"]["reason"])
        self.assertNotIn("required_roller_rpm", result["kinematics"])
        self.assertNotIn("effective_lever_m_per_rad", result)
        self.assertAlmostEqual(result["roller_radius_m"], 0.004)

    def test_no_slip_not_required_for_a_static_graphical_curve(self):
        model = vogel()
        model["assumptions"] = {"no_slip": False, "rigid_contact": False}
        self.assertEqual(model_result(model)["status"], "available")

    def test_latitude_yaw_and_profile_domains_are_explicit(self):
        for name, value in (("latitude", 91), ("latitude", -91),
                            ("sector_yaw", 90), ("sector_yaw", -90)):
            model = vogel()
            model["parameters"][name] = quantity(value, "deg")
            with self.subTest(name=name, value=value), self.assertRaises(ValueError):
                validate_model(model)
        for value in (-90.01, 90.01):
            model = vogel()
            model["parameters"]["profile_angles"] = [quantity(value, "deg")]
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_model(model)
        for value in (-43, 90):
            model = vogel()
            model["parameters"]["latitude"] = quantity(value, "degree")
            with self.subTest(value=value):
                self.assertEqual(model_result(model)["status"], "unavailable")

    def test_missing_conventions_or_angles_are_unavailable(self):
        for key in vogel()["conventions"]:
            model = vogel()
            del model["conventions"][key]
            with self.subTest(key=key):
                result = model_result(model)
                self.assertEqual(result["status"], "unavailable")
                self.assertIn(f"conventions.{key}", result["missing_prerequisites"])
        model = vogel()
        model["parameters"]["profile_angles"] = []
        self.assertEqual(model_result(model)["status"], "unavailable")


class OptionalModelValidationTests(unittest.TestCase):
    def test_explicit_selection_only_no_free_text_or_parameter_inference(self):
        legacy = {"design": "Vogel VNS P1 circular platform", "source": "Unknown actual geometry",
                  "parameters": [dict(name="radius", **quantity(480, "mm")),
                                 dict(name="roller radius", **quantity(4, "mm")),
                                 dict(name="latitude", **quantity(43, "deg"))]}
        result = analyse_mechanics(validate_platforms({"legacy": legacy}))
        self.assertEqual(result["platforms"]["legacy"]["status"], "not_requested")
        self.assertNotIn("curve", result["platforms"]["legacy"])
        self.assertNotIn("kinematics", result["platforms"]["legacy"])

    def test_unknown_and_p1_kinds_unavailable_without_radius_merge(self):
        for kind in ("unknown", "custom_linkage", "P1", "p1_asbuilt", "VNS", "circular"):
            model = {"kind": kind, "basis": "design", "source": "Unverified declared model",
                     "parameters": {"radius": quantity(402.287, "mm"),
                                    "angle_convention": "must not be inferred"}}
            definitions = {"A": platform(model, design="VNS", parameters=[dict(name="intended radius", **quantity(480, "mm"))])}
            with self.subTest(kind=kind):
                validated = validate_platforms(definitions)
                result = analyse_mechanics(validated)
                self.assertEqual(result["status"], "unavailable")
                self.assertEqual(result["platforms"]["A"]["kind"], kind)
                self.assertNotIn("polar_axis_radius_m", result["platforms"]["A"])
                self.assertNotIn("curve", result["platforms"]["A"])
                self.assertEqual(validated, definitions)

    def test_partially_defined_supported_model_is_legal_but_unavailable(self):
        model = {"kind": "circular_segment", "source": "Intended model, dimensions unknown", "basis": "design"}
        self.assertEqual(validate_model(model), model)
        result = model_result(model)
        self.assertEqual(result["status"], "unavailable")
        self.assertIn("parameters.polar_axis_radius", result["missing_prerequisites"])
        self.assertIn("parameters.roller_radius", result["missing_prerequisites"])

    def test_explicit_model_does_not_depend_on_design_label_or_legacy_units(self):
        definitions = {"A": platform(circular(), design="Unidentified historical label",
                                     parameters=[dict(name="radius", **quantity(123, "inch"))])}
        validated = validate_platforms(definitions)
        result = analyse_mechanics(validated)["platforms"]["A"]
        self.assertEqual(result["status"], "available")
        self.assertAlmostEqual(result["polar_axis_radius_m"], 0.480)
        self.assertEqual(validated["A"]["parameters"][0]["unit"], "inch")

    def test_invalid_envelopes_rejected(self):
        models = [None, [], "VNS", {}, {"kind": "", "source": "x", "basis": "design"},
                  {"kind": "vogel_vns", "source": "", "basis": "design"},
                  {"kind": "vogel_vns", "source": "x", "basis": "asbuilt"},
                  {"kind": "unknown", "source": "x", "basis": "design", "parameters": []}]
        for model in models:
            with self.subTest(model=model), self.assertRaises(ValueError):
                validate_platforms({"A": platform(model)})
        model = circular()
        model["arbitrary"] = 4
        with self.assertRaisesRegex(ValueError, "unknown keys"):
            validate_model(model)

    def test_supplied_quantities_must_have_valid_units_numbers_and_provenance(self):
        bad_quantities = [quantity(480, "inch"), quantity(True, "mm"), quantity(0, "mm"),
                          quantity(-1, "m"), quantity(float("nan"), "mm"),
                          quantity(float("inf"), "mm"), quantity(10**400, "mm"),
                          quantity(480, "mm", uncertainty=-0.1), quantity(480, "mm", source=" "),
                          quantity(480, "mm", basis="asbuilt")]
        for missing in ("value", "unit", "basis", "source"):
            item = quantity(480, "mm")
            del item[missing]
            bad_quantities.append(item)
        for item in bad_quantities:
            model = circular()
            model["parameters"]["polar_axis_radius"] = item
            with self.subTest(quantity=item), self.assertRaises(ValueError):
                validate_model(model)

    def test_wrong_model_fields_and_assumption_types_are_not_silently_ignored(self):
        model = circular()
        model["parameters"]["radius"] = quantity(480, "mm")
        with self.assertRaisesRegex(ValueError, "unknown keys"):
            validate_model(model)
        for value in (1, "true", None):
            model = circular()
            model["assumptions"]["no_slip"] = value
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_model(model)
        model = vogel()
        model["conventions"]["profile_axes"] = "image_x_right_y_down"
        with self.assertRaisesRegex(ValueError, "unsupported convention"):
            validate_model(model)

    def test_unsupported_model_data_still_must_be_finite_json(self):
        for value in (float("nan"), float("inf"), {1: "not a string key"}, (1, 2)):
            model = {"kind": "unknown", "source": "Unknown kinematics", "basis": "reported",
                     "parameters": {"data": value}}
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_model(model)

    def test_validated_inputs_and_results_are_independent_json(self):
        definitions = {"A": platform(measured()), "B": platform(vogel())}
        original = copy.deepcopy(definitions)
        validated = validate_platforms(definitions)
        result = analyse_mechanics(validated)
        json.dumps(result, allow_nan=False)
        self.assertEqual(definitions, original)
        validated["A"]["model"]["parameters"]["samples"][0]["effective_lever"]["value"] = 999
        result["platforms"]["B"]["input_model"]["parameters"]["profile_angles"][0]["value"] = 12
        self.assertEqual(definitions, original)
        self.assertEqual(result["platforms"]["A"]["input_model"]["parameters"]["samples"][0]["effective_lever"]["value"], 400)


if __name__ == "__main__":
    unittest.main()
