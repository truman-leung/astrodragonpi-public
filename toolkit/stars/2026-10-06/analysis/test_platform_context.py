"""Standard-library regressions for pure platform and operating-state metadata."""
from __future__ import annotations

import copy
import json
import unittest

from platform_context import validate_operating_state, validate_platforms


def quantity(**changes):
    value = dict(value=480, unit="mm", basis="measured", source="Caliper notebook", uncertainty=0.5)
    value.update(changes)
    return value


def parameter(**changes):
    value = dict(name="board-to-contact distance")
    value.update(changes)
    return quantity(**value)


def platform(**changes):
    value = dict(design="VNS", source="Observer's platform record", parameters=[parameter()])
    value.update(changes)
    return value


class PlatformContextTests(unittest.TestCase):
    def test_empty_platforms_mean_no_mechanical_assumptions(self):
        self.assertEqual(validate_platforms({}), {})

    def test_arbitrary_designs_units_and_bases_are_preserved(self):
        definitions = {
            "vns-A": platform(parameters=[
                parameter(value=480, unit="mm", basis="measured"),
                parameter(name="intended radius", value=480, unit="mm", basis="design",
                          source="Design drawing revision B"),
            ], notes="Measurements are not certification."),
            "circular_sector": platform(design="circular-sector", parameters=[
                parameter(value=480, unit="inch", basis="reported", source="Observer report"),
                parameter(name="nominal angle", value=14.26, unit="degree", basis="design"),
            ]),
            "other": platform(design="My custom linkage", parameters=[
                parameter(name="mass", value=4, unit="kg"),
                parameter(name="dimensionless ratio", value=0.5, unit="1"),
            ]),
            "unknown": dict(design="unknown", source="Design not identified"),
        }
        result = validate_platforms(definitions)
        self.assertEqual(result, definitions)
        self.assertEqual(result["vns-A"]["parameters"][0]["value"],
                         result["circular_sector"]["parameters"][0]["value"])
        self.assertNotEqual(result["vns-A"]["parameters"][0]["unit"],
                            result["circular_sector"]["parameters"][0]["unit"])
        self.assertEqual(json.loads(json.dumps(result, allow_nan=False)), definitions)
        self.assertEqual(result["unknown"], definitions["unknown"])

    def test_optional_fields_do_not_gain_defaults(self):
        definitions = {"A": dict(design="unknown", source="Unidentified build")}
        self.assertEqual(validate_platforms(definitions), definitions)
        self.assertEqual(validate_platforms({"A": platform(parameters=[], notes="")}),
                         {"A": platform(parameters=[], notes="")})

    def test_preserves_original_numeric_types_and_strings(self):
        definitions = {"A": platform(design=" VNS ", parameters=[
            parameter(value=0, uncertainty=0, unit=" arbitrary unit "),
            parameter(name="signed offset", value=-1.25, uncertainty=0.0),
            parameter(name="large count", value=10**400),
        ])}
        result = validate_platforms(definitions)
        self.assertEqual(result, definitions)
        self.assertIs(type(result["A"]["parameters"][0]["value"]), int)
        self.assertIs(type(result["A"]["parameters"][1]["uncertainty"]), float)

    def test_duplicate_parameter_names_rejected(self):
        with self.assertRaisesRegex(ValueError, "duplicate parameter name"):
            validate_platforms({"A": platform(parameters=[parameter(), parameter(unit="inch")])})

    def test_ids_must_be_filename_safe(self):
        for identifier in ("", " ", "../A", "A/B", "A\\B", ".A", "-A", "A.B", "A B", "é", 1):
            with self.subTest(identifier=identifier), self.assertRaises(ValueError):
                validate_platforms({identifier: platform()})
        self.assertEqual(validate_platforms({"0_A-b": platform()}), {"0_A-b": platform()})

    def test_invalid_platform_definitions_rejected(self):
        definitions = [None, [], "VNS", {}, platform(design=""), platform(design=" "),
                       platform(design=False), platform(source=""), platform(source=None),
                       platform(notes=[]), platform(extra="unexpected"),
                       platform(parameters=None), platform(parameters={}),
                       platform(parameters=(parameter(),))]
        for definition in definitions:
            with self.subTest(definition=definition), self.assertRaises(ValueError):
                validate_platforms({"A": definition})
        for value in (None, [], "unknown", False):
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_platforms(value)

    def test_invalid_parameters_rejected(self):
        bad_parameters = [None, [], "radius", parameter(name=""), parameter(name=" "),
                          parameter(name=12), parameter(unit=""), parameter(unit=None),
                          parameter(basis="intended"), parameter(basis=[]),
                          parameter(source=" "), parameter(source=False),
                          parameter(extra=2), parameter(**{"": 1})]
        for value in (None, True, False, "480", [], {}, float("nan"), float("inf"), -float("inf")):
            bad_parameters.append(parameter(value=value))
        for uncertainty in (None, True, -1, "0.5", [], float("nan"), float("inf"), -float("inf")):
            bad_parameters.append(parameter(uncertainty=uncertainty))
        for missing in ("name", "value", "unit", "basis", "source"):
            value = parameter()
            del value[missing]
            bad_parameters.append(value)
        for value in bad_parameters:
            with self.subTest(parameter=value), self.assertRaises(ValueError):
                validate_platforms({"A": platform(parameters=[value])})

    def test_validators_never_mutate_input_or_share_mutable_output(self):
        definitions = {"A": platform()}
        original = copy.deepcopy(definitions)
        result = validate_platforms(definitions)
        self.assertEqual(definitions, original)
        result["A"]["parameters"][0]["value"] = 1
        result["A"]["parameters"].append(parameter(name="new"))
        result["A"]["notes"] = "Output-only note"
        self.assertEqual(definitions, original)
        invalid = {"A": platform(parameters=[parameter(), parameter()])}
        original = copy.deepcopy(invalid)
        with self.assertRaises(ValueError):
            validate_platforms(invalid)
        self.assertEqual(invalid, original)


class OperatingStateTests(unittest.TestCase):
    def test_arbitrary_controller_and_mechanical_snapshot(self):
        state = {
            "motor voltage": quantity(value=12, unit="V", basis="reported", source="Supply label"),
            "PWM duty": quantity(value=0.7, unit="1", basis="reported", source="Operator command"),
            "angular speed": quantity(value=15.041, unit="arcsec/s", basis="design",
                                      source="Requested angular rate"),
            "heading mark": "B",
            "tilt": quantity(value=-0.25, unit="degree", basis="measured", source="Inclinometer"),
            "travel mark": 85,
            "drive enabled": True,
            "annotation": "",
        }
        result = validate_operating_state(state)
        self.assertEqual(result, state)
        self.assertEqual(json.loads(json.dumps(result, allow_nan=False)), state)
        self.assertNotIn("steps_per_degree", result)
        self.assertNotIn("microsteps", result)
        self.assertNotIn("runtime_readback", result)

    def test_optional_uncertainty_and_generic_scalar_state(self):
        state = {"count": 10**400, "reverse": False, "signed rate": -0.2, "mark": "A",
                 "temperature": dict(value=20, unit="C", basis="measured", source="Thermometer")}
        self.assertEqual(validate_operating_state(state), state)

    def test_empty_null_and_nonobject_states_rejected(self):
        for state in ({}, None, [], "PWM", 4, True):
            with self.subTest(state=state), self.assertRaises(ValueError):
                validate_operating_state(state)

    def test_invalid_flat_keys_and_values_rejected(self):
        for key in ("", " ", 5, None):
            with self.subTest(key=key), self.assertRaises(ValueError):
                validate_operating_state({key: "A"})
        for value in (None, [], [1], (1, 2), set(), float("nan"), float("inf"), -float("inf")):
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_operating_state({"setting": value})

    def test_nested_or_unprovenanced_quantities_rejected(self):
        values = [{}, {"motor": {"voltage": 12}}, {"value": 12, "unit": "V"},
                  quantity(name="voltage"), quantity(value={"measured": 12}),
                  quantity(source=""), quantity(basis="readback"), quantity(unit=" "),
                  quantity(uncertainty=-1), quantity(uncertainty=True), quantity(extra="nested")]
        for missing in ("value", "unit", "basis", "source"):
            value = quantity()
            del value[missing]
            values.append(value)
        for bad in (True, float("nan"), float("inf")):
            values.append(quantity(value=bad))
            values.append(quantity(uncertainty=bad))
        for value in values:
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_operating_state({"voltage": value})

    def test_snapshot_copy_preserves_input(self):
        state = {"voltage": quantity(value=12, unit="V"), "mark": "A"}
        original = copy.deepcopy(state)
        result = validate_operating_state(state)
        self.assertEqual(state, original)
        result["voltage"]["value"] = 24
        result["mark"] = "B"
        self.assertEqual(state, original)


if __name__ == "__main__":
    unittest.main()
