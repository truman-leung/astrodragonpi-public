"""Regressions for the true-north floor-line tool (library + CLI).

Covers: the prompt's two site regression pairs, the multi-pair weighted mean and
agreement flag, the independent geodesic cross-check, the generalised direction
logic for all four wall-quadrants and all four balcony sides, output/geometry
writing safety, and the CLI's clear refusal when the balcony side is missing.
Pure stdlib; no capture or archived data is touched.
"""
from __future__ import annotations

import contextlib
import io
import json
import math
import tempfile
import unittest
from pathlib import Path

import north_line as cli
import tracking_northline as tnl

# Prompt's regression pairs (right-clicked Google Maps satellite-view coordinates).
PAIR1 = ((45.39410276815561, -75.71519727195536), (45.39416182904141, -75.71518486061980))
PAIR2 = ((45.39409114961384, -75.71519934051130), (45.39423396069984, -75.71516969120970))

REF_LAT, REF_LON = 45.394, -75.715
TEST_LENGTH_M = 50.0


def wall_points(bearing_deg, length_m=TEST_LENGTH_M):
    """A P1/P2 pair whose flat-earth edge bearing is ``bearing_deg`` (0-360)."""
    phi = math.radians(REF_LAT)
    mlat = tnl.metres_per_degree_lat(phi)
    mlon = tnl.metres_per_degree_lon(phi)
    th = math.radians(bearing_deg)
    p1 = (REF_LAT, REF_LON)
    p2 = (REF_LAT + length_m * math.cos(th) / mlat, REF_LON + length_m * math.sin(th) / mlon)
    return p1, p2


def dot(a, b):
    return a[0] * b[0] + a[1] * b[1]


class RegressionTests(unittest.TestCase):
    def test_pair1_reproduces_prompt(self):
        m = tnl.measure_pair(1, *PAIR1)
        self.assertAlmostEqual(m["bearing_deg_east_of_north"], 8.41, delta=0.02)
        self.assertAlmostEqual(m["length_m"], 6.6, delta=0.1)
        # Prompt quotes about +/-4 deg for this short pair (atan(e/L) convention).
        self.assertAlmostEqual(m["uncertainty_single_click_deg"], 4.3, delta=0.1)
        # The prompt's stated worst-case formula is atan(sqrt2*e/L).
        self.assertAlmostEqual(m["uncertainty_worst_case_deg"], 6.08, delta=0.1)

    def test_pair2_reproduces_prompt(self):
        m = tnl.measure_pair(2, *PAIR2)
        self.assertAlmostEqual(m["bearing_deg_east_of_north"], 8.32, delta=0.02)
        self.assertAlmostEqual(m["length_m"], 16.0, delta=0.1)
        self.assertAlmostEqual(m["uncertainty_single_click_deg"], 1.79, delta=0.05)
        self.assertAlmostEqual(m["uncertainty_worst_case_deg"], 2.52, delta=0.1)

    def test_combined_regression(self):
        pairs = [tnl.measure_pair(1, *PAIR1), tnl.measure_pair(2, *PAIR2)]
        c = tnl.combine_pairs(pairs)
        self.assertAlmostEqual(c["bearing_deg_east_of_north"], 8.3, delta=0.05)
        self.assertLess(c["spread_deg"], 0.1)                       # agree within 0.1 deg
        self.assertTrue(c["pairs_agree_within_uncertainty"])
        self.assertIn("L^2", c["weighting"])
        results = tnl.build_results(points=[*PAIR1, *PAIR2], balcony_side="W", parallel_confirmed=True,
                                    baselines_mm=[1000.0, 2000.0])
        offsets = results["computed"]["recommended_offset_mm"]
        self.assertAlmostEqual(offsets["D=1000mm"], 146.0, delta=2.0)    # prompt: s ~ 146 mm
        self.assertAlmostEqual(offsets["D=2000mm"], 293.0, delta=4.0)

    def test_geodesic_cross_check_within_tolerance(self):
        for pair in (PAIR1, PAIR2):
            m = tnl.measure_pair(1, *pair)
            self.assertLessEqual(m["geodesic_agreement_deg"], 0.01)
            self.assertLess(abs(m["geodesic_distance_difference_m"]), 0.01)

    def test_vincenty_matches_reference_distance(self):
        # London -> Paris WGS84 geodesic is ~343.5 km; check magnitude to 0.1 km.
        dist, az, _ = tnl.vincenty_inverse(51.5074, -0.1278, 48.8566, 2.3522)
        self.assertAlmostEqual(dist / 1000.0, 343.5, delta=0.5)
        self.assertTrue(140.0 < az < 160.0)   # London -> Paris initial bearing ~148 deg

    def test_bearing_is_direction_independent(self):
        m_forward = tnl.measure_pair(1, *PAIR1)
        m_reverse = tnl.measure_pair(1, PAIR1[1], PAIR1[0])
        self.assertAlmostEqual(m_forward["bearing_deg_east_of_north"],
                               m_reverse["bearing_deg_east_of_north"], places=9)


class DirectionLogicTests(unittest.TestCase):
    """Synthetic walls in every quadrant x every balcony side."""

    WALL_BEARINGS = (20.0, 160.0, 80.0, 100.0)
    SIDES = ("N", "E", "S", "W")

    def test_synthetic_wall_bearing_recovers(self):
        for bearing in self.WALL_BEARINGS:
            m = tnl.measure_pair(1, *wall_points(bearing))
            self.assertAlmostEqual(m["bearing_deg_east_of_north"], tnl.axial_deg(bearing), delta=1e-4)

    def test_marking_construction_all_cases(self):
        for bearing in self.WALL_BEARINGS:
            m = tnl.measure_pair(1, *wall_points(bearing))
            expected_axis = ("north-south" if min(tnl.axial_deg(bearing), 180.0 - tnl.axial_deg(bearing))
                             <= abs(tnl.axial_deg(bearing) - 90.0) else "east-west")
            for side in self.SIDES:
                with self.subTest(bearing=bearing, side=side):
                    plan = tnl.direction_plan(m["bearing_deg_east_of_north"], side, 1000.0)
                    self.assertEqual(plan["axis"], expected_axis)
                    a = plan["points_mm_en"]["A"]
                    b = plan["points_mm_en"]["B"]
                    c = plan["points_mm_en"]["C"]
                    ab = (b[0] - a[0], b[1] - a[1])
                    bc = (c[0] - b[0], c[1] - b[1])
                    # A->B is the baseline along the wall.
                    self.assertAlmostEqual(math.hypot(*ab), 1000.0, places=6)
                    # B->C is perpendicular to the wall (offset, not along it).
                    self.assertAlmostEqual(dot(ab, bc), 0.0, delta=1e-6)
                    # The offset points away from the wall onto the balcony floor.
                    self.assertGreater(dot(bc, plan["side_vec_en"]), 0.0)
                    # C lies exactly on the true axis the wall is closest to.
                    axis_target = 0.0 if expected_axis == "north-south" else 90.0
                    ac_bearing = tnl.bearing_of_vector(c[0] - a[0], c[1] - a[1])
                    self.assertAlmostEqual(tnl.axial_diff_deg(ac_bearing, axis_target), 0.0, places=6)
                    # A->C points one of the four true directions, matching the reported word.
                    self.assertEqual(plan["true_direction"], tnl._nearest_cardinal(ac_bearing)[1])
                    # Offset magnitude is D*tan(alpha).
                    self.assertAlmostEqual(plan["offset_mm"],
                                           1000.0 * math.tan(math.radians(plan["alpha_deg"])), places=6)

    def test_prompt_west_case(self):
        """The prompt's worked example: wall ~8.3 deg E of N, balcony west."""
        plan = tnl.direction_plan(8.3, "W", 1000.0)
        self.assertEqual(plan["a_to_b_end"], "north")            # go toward the wall's north end
        self.assertEqual(plan["offset_cardinal"], "west")         # offset west, away from the wall
        self.assertEqual(plan["true_direction"], "north")         # A->C points true north
        self.assertAlmostEqual(plan["offset_mm"], 145.9, delta=1.0)

    def test_prompt_east_case(self):
        """Balcony east: go toward the south end, offset east; A->C points true south."""
        plan = tnl.direction_plan(8.3, "E", 1000.0)
        self.assertEqual(plan["a_to_b_end"], "south")
        self.assertEqual(plan["offset_cardinal"], "east")
        self.assertEqual(plan["true_direction"], "south")

    def test_west_of_north_quadrant(self):
        """A wall borne 160 deg (west of north, closer to N-S) still yields a valid line."""
        plan = tnl.direction_plan(160.0, "W", 1000.0)
        self.assertEqual(plan["axis"], "north-south")
        self.assertAlmostEqual(plan["alpha_deg"], 20.0, places=9)
        self.assertAlmostEqual(plan["offset_mm"], 1000.0 * math.tan(math.radians(20.0)), places=6)
        bc = (plan["points_mm_en"]["C"][0] - plan["points_mm_en"]["B"][0],
              plan["points_mm_en"]["C"][1] - plan["points_mm_en"]["B"][1])
        self.assertGreater(dot(bc, plan["side_vec_en"]), 0.0)

    def test_axis_selection_boundary(self):
        self.assertEqual(tnl.choose_axis(44.9)[0], "north-south")
        self.assertEqual(tnl.choose_axis(45.1)[0], "east-west")
        self.assertAlmostEqual(tnl.choose_axis(100.0)[1], 10.0, places=9)

    def test_sketch_contains_nodes(self):
        plan = tnl.direction_plan(8.34, "W", 1000.0)
        sketch = tnl.ascii_sketch(plan)
        for letter in ("A", "B", "C"):
            self.assertIn(letter, sketch)
        self.assertIn("north", sketch)


class CombinationFlagTests(unittest.TestCase):
    def test_disagreeing_pairs_flagged(self):
        pairs = [tnl.measure_pair(1, *wall_points(10.0)), tnl.measure_pair(2, *wall_points(20.0))]
        c = tnl.combine_pairs(pairs)
        self.assertFalse(c["pairs_agree_within_uncertainty"])
        results = tnl.build_results(points=[*wall_points(10.0), *wall_points(20.0)], balcony_side="W")
        self.assertTrue(any("disagree" in w for w in results["warnings"]))

    def test_odd_point_count_refused(self):
        with self.assertRaises(tnl.NorthLineError):
            tnl.build_results(points=[PAIR1[0]], balcony_side="W")

    def test_unconfirmed_parallel_warns(self):
        results = tnl.build_results(points=[*PAIR1, *PAIR2], balcony_side="W", parallel_confirmed=False)
        self.assertTrue(any("parallel" in w for w in results["warnings"]))
        again = tnl.build_results(points=[*PAIR1, *PAIR2], balcony_side="W", parallel_confirmed=True)
        self.assertFalse(any("parallel" in w for w in again["warnings"]))


class OutputTests(unittest.TestCase):
    def _results(self):
        return tnl.build_results(points=[*PAIR1, *PAIR2], balcony_side="W", parallel_confirmed=True,
                                 baselines_mm=[1000.0, 2000.0],
                                 coordinate_source="Google Maps satellite view, right-click coordinates")

    def test_write_outputs_and_no_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "run"
            written = tnl.write_outputs(out, self._results())
            self.assertTrue(Path(written["results_json"]).is_file())
            self.assertTrue(Path(written["report_md"]).is_file())
            with self.assertRaises(tnl.NorthLineError):
                tnl.write_outputs(out, self._results())

    def test_report_has_steps_and_sketch(self):
        md = tnl.render_markdown(self._results())
        self.assertIn("A->C points true north", md)
        self.assertIn("```", md)
        self.assertIn("Design latitude", md)

    def test_geometry_recording_preserves_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "platform_geometry.json"
            path.write_text(json.dumps({
                "schema_version": 1, "tool": "platesolve_alignment", "custom_key": {"keep": True},
                "fields": {"l_az_mm": {"value": 300.0}}}) + "\n", encoding="utf-8")
            data = tnl.record_wall_bearing(path, bearing_deg=8.337, uncertainty_deg=2.33,
                                           pair_count=2, source="test")
            self.assertEqual(data["custom_key"], {"keep": True})
            self.assertEqual(data["fields"]["l_az_mm"], {"value": 300.0})
            self.assertAlmostEqual(data["fields"]["wall_bearing"]["value"], 8.337, places=3)
            self.assertEqual(data["tool"], "platesolve_alignment")     # existing tool preserved
            # Refuses to refresh without the explicit update flag.
            with self.assertRaises(tnl.NorthLineError):
                tnl.record_wall_bearing(path, bearing_deg=9.0, uncertainty_deg=1.0, pair_count=1, source="x")
            refreshed = tnl.record_wall_bearing(path, bearing_deg=9.0, uncertainty_deg=1.0,
                                                pair_count=1, source="x", update=True)
            self.assertAlmostEqual(refreshed["fields"]["wall_bearing"]["value"], 9.0, places=3)

    def test_geometry_recording_creates_missing_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sub" / "platform_geometry.json"
            data = tnl.record_wall_bearing(path, bearing_deg=8.3, uncertainty_deg=2.3,
                                           pair_count=2, source="test")
            self.assertTrue(path.is_file())
            self.assertEqual(data["tool"], "north_line")
            self.assertEqual(data["fields"]["wall_bearing"]["basis"], "measured")


class CliTests(unittest.TestCase):
    TOKENS = [f"{lat:.10f},{lon:.10f}" for lat, lon in (*PAIR1, *PAIR2)]

    def test_refuses_without_balcony_side(self):
        with tempfile.TemporaryDirectory() as tmp:
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc = cli.main([*self.TOKENS, "--output", str(Path(tmp) / "run")])
            self.assertEqual(rc, 2)
            self.assertIn("balcony side", err.getvalue())
            self.assertFalse((Path(tmp) / "run").exists())

    def test_refuses_odd_points(self):
        with tempfile.TemporaryDirectory() as tmp:
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc = cli.main([self.TOKENS[0], "--balcony-side", "W", "--output", str(Path(tmp) / "run")])
            self.assertEqual(rc, 2)
            self.assertIn("pairs", err.getvalue())

    def test_runs_and_writes(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "run"
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = cli.main([*self.TOKENS, "--balcony-side", "W", "--confirm-parallel",
                               "--baseline-mm", "1000", "--baseline-mm", "2000", "--output", str(out)])
            self.assertEqual(rc, 0)
            self.assertIn("8.3", buf.getvalue())
            self.assertIn("points true north", buf.getvalue())
            self.assertTrue((out / "results.json").is_file())

    def test_runs_with_geometry_recording(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "run"
            geom = Path(tmp) / "platform_geometry.json"
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = cli.main([*self.TOKENS, "--balcony-side", "W", "--confirm-parallel",
                               "--record-wall-bearing", "--geometry-file", str(geom),
                               "--output", str(out)])
            self.assertEqual(rc, 0)
            data = json.loads(geom.read_text(encoding="utf-8"))
            self.assertIn("wall_bearing", data["fields"])


if __name__ == "__main__":
    unittest.main()
