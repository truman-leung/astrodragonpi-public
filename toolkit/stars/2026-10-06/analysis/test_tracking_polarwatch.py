"""Behaviour tests for the semi-automated polar watch (tracking_polarwatch + polar_watch).

Synthetic capture folders (tiny FITS with original AstroDMx names) live in temporary
directories; a fake solver returns WCS built from attitudes rotating exactly about a
constructed platform axis, so axis recovery, segmenting and advice are checked without ASTAP.
"""
from __future__ import annotations

import io
import json
import math
import os
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path

import numpy as np

import polar_watch
import tracking_platesolve as tp
import tracking_polarwatch as pw
from test_tracking_platesolve import (HAVE_ASTROPY, SITE, rotation_about, synthetic_attitudes,
                                      wcs_from_attitude, write_synthetic_fits)

T0 = tp.parse_iso_utc("2026-10-25T02:00:00")
SIDEREAL_DEG_S = tp.SIDEREAL_RATE_ARCSEC_S / 3600.0
GEOMETRY = {"l_az_mm": 390.0, "l_alt_mm": 390.0, "feet_adjustable": True, "path": "test"}


def hadec_from_altaz(alt_deg, az_east_deg, lat_deg=SITE["lat_deg"]):
    """Independent spherical conversion of an axis direction (alt, az east of north) to HA/Dec."""
    a, az, lat = (math.radians(v) for v in (alt_deg, az_east_deg, lat_deg))
    dec = math.asin(math.sin(lat) * math.sin(a) + math.cos(lat) * math.cos(a) * math.cos(az))
    ha = math.atan2(-math.sin(az) * math.cos(a),
                    (math.sin(a) - math.sin(lat) * math.sin(dec)) / math.cos(lat))
    return math.degrees(ha) / 15.0, math.degrees(dec)


def zenith_vector(t_unix):
    ns = tp._astropy()
    frame = ns["HADec"](obstime=ns["Time"](t_unix, format="unix", scale="utc"), location=tp._site_location(SITE))
    return ns["SkyCoord"](ha=0.0 * ns["u"].deg, dec=SITE["lat_deg"] * ns["u"].deg, frame=frame).cartesian.xyz.value


class CaptureBuilder:
    """Bursts of tiny FITS frames plus the WCS a solver would return for each."""

    def __init__(self, root, *, alt_err, az_west, rate=1.0):
        self.root = Path(root)
        ha, dec = hadec_from_altaz(SITE["lat_deg"] + alt_err, -az_west)
        self.attitude0, self.axis = synthetic_attitudes(ha_hours=ha, dec_deg=dec, t_unix=T0)
        self.rate = rate
        self.wcs = {}

    def attitude_at(self, t_unix):
        angle = (t_unix - T0) * SIDEREAL_DEG_S * self.rate
        return rotation_about(self.axis, angle) @ self.attitude0

    def base_move(self, rotation):
        """A move rotates the whole platform: M R(a, t) A0 = R(M a, t) M A0."""
        self.axis = rotation @ self.axis
        self.attitude0 = rotation @ self.attitude0

    def slew(self, angle_deg):
        """An Ekos slew: extra platform rotation about its own axis."""
        self.attitude0 = rotation_about(self.axis, angle_deg) @ self.attitude0

    def settle(self, alt_err, az_west, t_switch):
        """The axis drifts to a new direction (tilt settling) without any attitude jump."""
        ha, dec = hadec_from_altaz(SITE["lat_deg"] + alt_err, -az_west)
        _, new_axis = synthetic_attitudes(ha_hours=ha, dec_deg=dec, t_unix=T0)
        angle = (t_switch - T0) * SIDEREAL_DEG_S * self.rate
        at_switch = self.attitude_at(t_switch)
        self.axis = new_axis
        self.attitude0 = rotation_about(new_axis, -angle) @ at_switch

    def burst(self, name, t_start, *, frames=3, folder=True, stamp_old=True, run="align"):
        directory = self.root / name if folder else self.root
        directory.mkdir(parents=True, exist_ok=True)
        paths = []
        for i in range(frames):
            t = t_start + i
            stamp = tp.iso_utc(t - 0.5)[:23]
            hms = stamp[11:19].replace(":", "-")
            path = directory / f"{run}__{len(self.wcs) + 1:06d}__{hms}__data.fits"
            write_synthetic_fits(path, np.zeros((8, 8), np.int16), date_obs=stamp, exposure=1.0)
            if stamp_old:
                os.utime(path, (t - 1e5, t - 1e5))
            self.wcs[path.name] = wcs_from_attitude(self.attitude_at(t), t)
            paths.append(path)
        return paths

    def solver(self, overrides=None):
        overrides = overrides or {}

        def solve(meta, hint):
            wcs = dict(self.wcs[meta["name"]])
            wcs.update(overrides.get(meta["name"], {}))
            if wcs.get("fail"):
                raise tp.AstapSolveError("ASTAP exit code 1 (no solution)")
            return {"wcs": wcs, "detected_stars": 40}
        return solve


def solve_all(root, solver, now=None):
    bursts = pw.discover_bursts(root, now if now is not None else T0 + 1e6)
    solved, hint = [], None
    for burst in bursts:
        result, hint = pw.solve_burst(burst, solver, hint=hint)
        solved.append(result)
    return solved


@unittest.skipUnless(HAVE_ASTROPY, "astropy not installed")
class ReadingAndAdviceTests(unittest.TestCase):
    def test_recovers_axis_and_gives_one_full_heading_and_tilt_move(self):
        with tempfile.TemporaryDirectory() as tmp:
            cap = CaptureBuilder(tmp, alt_err=-2.5, az_west=5.0)
            for k in range(3):
                cap.burst(f"b{k}", T0 + 300 * k)
            result = pw.latest_reading(solve_all(tmp, cap.solver()), geometry=GEOMETRY)
        reading, advice = result["reading"], result["advice"]
        self.assertEqual((reading["from"], reading["to"]), ("b0", "b2"))   # longest baseline
        self.assertAlmostEqual(reading["rate_ratio"], 1.0, delta=0.01)
        self.assertAlmostEqual(reading["az_error_angle_deg_west"], 5.0, delta=0.05)
        self.assertAlmostEqual(reading["alt_error_deg"], -2.5, delta=0.05)
        self.assertEqual(advice["status"], "move")
        heading, tilt = advice["move"]["heading"], advice["move"]["tilt"]
        self.assertEqual(heading["direction"], "EAST")
        self.assertAlmostEqual(heading["mm"], 390.0 * math.tan(math.radians(5.0)), delta=0.5)   # full, not half
        self.assertAlmostEqual(heading["deg"], 5.0, delta=0.05)
        self.assertIn("north end 34 mm EAST (a 5.0 deg clockwise turn", heading["text"])
        self.assertEqual(tilt["direction"], "RAISE")
        self.assertAlmostEqual(tilt["deg"], 2.5, delta=0.05)          # inclinometer degrees, full correction
        self.assertIn("RAISE the north end by 2.5 deg", tilt["text"])

    def test_east_error_and_high_axis_reverse_both_directions(self):
        with tempfile.TemporaryDirectory() as tmp:
            cap = CaptureBuilder(tmp, alt_err=3.0, az_west=-4.0)
            for k in range(3):
                cap.burst(f"b{k}", T0 + 300 * k)
            advice = pw.latest_reading(solve_all(tmp, cap.solver()), geometry=GEOMETRY)["advice"]
        self.assertEqual(advice["move"]["heading"]["direction"], "WEST")
        self.assertEqual(advice["move"]["tilt"]["direction"], "LOWER")

    def test_threshold_and_aligned_verdicts(self):
        for alt_err, az_west, status in ((0.0, 1.2, "no_move"), (0.0, 0.3, "aligned")):
            with tempfile.TemporaryDirectory() as tmp:
                cap = CaptureBuilder(tmp, alt_err=alt_err, az_west=az_west)
                for k in range(3):
                    cap.burst(f"b{k}", T0 + 300 * k)
                advice = pw.latest_reading(solve_all(tmp, cap.solver()), geometry=GEOMETRY)["advice"]
            self.assertEqual(advice["status"], status, (az_west, advice["reason"]))
            self.assertIsNone(advice["move"])

    def test_small_component_within_uncertainty_is_left_alone(self):
        with tempfile.TemporaryDirectory() as tmp:
            cap = CaptureBuilder(tmp, alt_err=0.1, az_west=4.0)
            for k in range(3):
                cap.burst(f"b{k}", T0 + 300 * k)
            advice = pw.latest_reading(solve_all(tmp, cap.solver()), geometry=GEOMETRY)["advice"]
        self.assertEqual(advice["status"], "move")
        self.assertEqual(advice["move"]["heading"]["direction"], "EAST")
        self.assertIsNone(advice["move"]["tilt"]["direction"])

    def test_short_baseline_withholds_the_move(self):
        with tempfile.TemporaryDirectory() as tmp:
            cap = CaptureBuilder(tmp, alt_err=0.0, az_west=4.0)
            cap.burst("b0", T0)
            cap.burst("b1", T0 + 60)       # 0.25 deg rotation: axis floor ~3.8 deg
            advice = pw.latest_reading(solve_all(tmp, cap.solver()), geometry=GEOMETRY)["advice"]
        self.assertEqual(advice["status"], "withheld")
        self.assertIsNone(advice["move"])

    def test_slow_tracking_makes_the_reading_shaky(self):
        with tempfile.TemporaryDirectory() as tmp:
            cap = CaptureBuilder(tmp, alt_err=0.0, az_west=5.0, rate=0.85)
            for k in range(3):
                cap.burst(f"b{k}", T0 + 300 * k)
            advice = pw.latest_reading(solve_all(tmp, cap.solver()), geometry=GEOMETRY)["advice"]
        self.assertEqual(advice["status"], "withheld")
        self.assertIn("0.85x", advice["reason"])

    def test_no_geometry_gives_angles_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            cap = CaptureBuilder(tmp, alt_err=0.0, az_west=5.0)
            for k in range(2):
                cap.burst(f"b{k}", T0 + 300 * k)
            result = pw.latest_reading(solve_all(tmp, cap.solver()), geometry=None)
        self.assertEqual(result["advice"]["status"], "unavailable")
        self.assertAlmostEqual(result["reading"]["az_error_angle_deg_west"], 5.0, delta=0.1)


@unittest.skipUnless(HAVE_ASTROPY, "astropy not installed")
class SegmentTests(unittest.TestCase):
    def _moved_capture(self, tmp, move_deg):
        cap = CaptureBuilder(tmp, alt_err=0.0, az_west=5.0)
        cap.burst("b0", T0)
        cap.burst("b1", T0 + 300)
        zenith = zenith_vector(T0 + 450)
        # pick the zenith-rotation sense that reduces the west error (north end swung east)
        candidates = [rotation_about(zenith, s * move_deg) for s in (1, -1)]
        target_ha, target_dec = hadec_from_altaz(SITE["lat_deg"], -(5.0 - move_deg))
        _, target_axis = synthetic_attitudes(ha_hours=target_ha, dec_deg=target_dec, t_unix=T0)
        best = max(candidates, key=lambda r: float(np.dot(r @ cap.axis, target_axis)))
        cap.base_move(best)
        cap.burst("b2", T0 + 600)
        cap.burst("b3", T0 + 900)
        return cap

    def test_base_move_is_detected_and_only_post_move_bursts_are_paired(self):
        with tempfile.TemporaryDirectory() as tmp:
            cap = self._moved_capture(tmp, 4.0)
            solved = solve_all(tmp, cap.solver())
            result = pw.latest_reading(solved, geometry=GEOMETRY)
            right_after_move = pw.latest_reading(solved[:3], geometry=GEOMETRY)
        self.assertEqual(result["segments"], [["b0", "b1"], ["b2", "b3"]])
        self.assertIn("base moved or bumped", result["breaks"][0]["reason"])
        self.assertEqual((result["reading"]["from"], result["reading"]["to"]), ("b2", "b3"))
        self.assertAlmostEqual(result["reading"]["az_error_angle_deg_west"], 1.0, delta=0.1)
        self.assertEqual(result["advice"]["status"], "no_move")
        self.assertIsNone(right_after_move["reading"])        # never pairs across the move
        self.assertIn("base moved or bumped", pw.format_line(right_after_move))

    def test_user_move_mark_splits_even_a_small_move(self):
        with tempfile.TemporaryDirectory() as tmp:
            cap = self._moved_capture(tmp, 0.05)
            solved = solve_all(tmp, cap.solver())
            unmarked = pw.latest_reading(solved, geometry=GEOMETRY)
            marked = pw.latest_reading(solved, geometry=GEOMETRY, move_marks_unix=[T0 + 450])
        self.assertEqual(len(unmarked["segments"]), 1)       # rate check alone cannot see it
        self.assertEqual(marked["segments"], [["b0", "b1"], ["b2", "b3"]])
        self.assertIn("user marked", marked["breaks"][0]["reason"])

    def test_bad_frames_are_excluded_and_an_empty_burst_is_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            cap = CaptureBuilder(tmp, alt_err=0.0, az_west=5.0)
            b0 = cap.burst("b0", T0)
            b1 = cap.burst("b1", T0 + 300)
            b2 = cap.burst("b2", T0 + 600)
            overrides = {b0[0].name: {"astap_warning": "Warning, inaccurate solution"},
                         b0[1].name: {"cd": (np.asarray(cap.wcs[b0[1].name]["cd"]) * 1.02).tolist()},
                         **{p.name: {"fail": True} for p in b1}}
            solved = solve_all(tmp, cap.solver(overrides))
            result = pw.latest_reading(solved, geometry=GEOMETRY)
        by_id = {b["id"]: b for b in solved}
        self.assertEqual(len(by_id["b0"]["good"]), 1)
        reasons = " ".join(f["reason"] for f in by_id["b0"]["failed"])
        self.assertIn("ASTAP warning", reasons)
        self.assertIn("scale", reasons)
        self.assertEqual(by_id["b1"]["good"], [])
        self.assertEqual(result["segments"], [["b0", "b2"]])
        self.assertEqual((result["reading"]["from"], result["reading"]["to"]), ("b0", "b2"))

    def test_marked_slew_pair_gives_a_quick_precise_reading_and_unmarked_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            cap = CaptureBuilder(tmp, alt_err=-2.5, az_west=5.0)
            cap.burst("b0", T0)
            cap.slew(3.3)                          # three Ekos presses between the bursts
            cap.burst("b1", T0 + 60)
            solved = solve_all(tmp, cap.solver())
            marked = pw.latest_reading(solved, geometry=GEOMETRY, slew_marks_unix=[T0 + 30])
            unmarked = pw.latest_reading(solved, geometry=GEOMETRY)
        reading = marked["reading"]
        self.assertEqual(marked["segments"], [["b0", "b1"]])
        self.assertTrue(reading["includes_slew"])
        self.assertLess(reading["pole_sigma_deg"], 0.3)                  # 1'/3.5 deg after one minute
        self.assertAlmostEqual(reading["az_error_angle_deg_west"], 5.0, delta=0.05)
        self.assertEqual(marked["advice"]["status"], "move")             # rate check does not apply
        self.assertIn("includes a slew", pw.format_line(marked))
        self.assertIsNone(unmarked["reading"])
        self.assertIn("base moved or bumped", unmarked["breaks"][0]["reason"])

    def test_slew_then_tracking_stays_one_segment(self):
        with tempfile.TemporaryDirectory() as tmp:
            cap = CaptureBuilder(tmp, alt_err=0.0, az_west=5.0)
            cap.burst("b0", T0)
            cap.slew(3.3)
            cap.burst("b1", T0 + 60)
            cap.burst("b2", T0 + 360)
            result = pw.latest_reading(solve_all(tmp, cap.solver()), geometry=GEOMETRY, slew_marks_unix=[T0 + 30])
        self.assertEqual(result["segments"], [["b0", "b1", "b2"]])
        self.assertEqual((result["reading"]["from"], result["reading"]["to"]), ("b0", "b2"))
        self.assertTrue(result["reading"]["includes_slew"])

    def test_slew_mark_on_a_base_move_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            cap = CaptureBuilder(tmp, alt_err=0.0, az_west=5.0)
            cap.burst("b0", T0)
            cap.base_move(rotation_about(zenith_vector(T0 + 30), 4.0))   # lift-and-place, but 's' was typed
            cap.burst("b1", T0 + 60)
            result = pw.latest_reading(solve_all(tmp, cap.solver()), geometry=GEOMETRY, slew_marks_unix=[T0 + 30])
        self.assertIsNone(result["reading"])
        self.assertIn("not a platform rotation", result["breaks"][0]["reason"])

    def test_axis_drifting_inside_a_segment_withholds_the_move(self):
        with tempfile.TemporaryDirectory() as tmp:
            cap = CaptureBuilder(tmp, alt_err=-8.0, az_west=2.0)
            cap.burst("b0", T0)
            cap.burst("b1", T0 + 300)
            cap.settle(-2.0, 2.0, T0 + 450)        # tilt settles by 6 deg, no jump
            cap.burst("b2", T0 + 600)
            cap.burst("b3", T0 + 900)
            result = pw.latest_reading(solve_all(tmp, cap.solver()), geometry=GEOMETRY)
        self.assertEqual(result["segments"], [["b0", "b1", "b2", "b3"]])   # no jump, so no break
        self.assertEqual(result["advice"]["status"], "withheld")
        self.assertIn("axis changed between bursts", result["advice"]["reason"])

    def test_small_wobble_on_a_large_error_still_moves(self):
        with tempfile.TemporaryDirectory() as tmp:
            cap = CaptureBuilder(tmp, alt_err=-5.0, az_west=15.0)
            cap.burst("b0", T0)
            cap.burst("b1", T0 + 300)
            cap.settle(-3.0, 15.0, T0 + 450)       # 2 deg of settling on a ~16 deg error
            cap.burst("b2", T0 + 600)
            cap.burst("b3", T0 + 900)
            advice = pw.latest_reading(solve_all(tmp, cap.solver()), geometry=GEOMETRY)["advice"]
        self.assertEqual(advice["status"], "move")


@unittest.skipUnless(HAVE_ASTROPY, "astropy not installed")
class DiscoveryTests(unittest.TestCase):
    def test_incomplete_and_fresh_bursts_wait_and_sidecars_are_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            cap = CaptureBuilder(tmp, alt_err=0.0, az_west=5.0)
            cap.burst("b0", T0)
            fresh = cap.burst("b1", T0 + 300, stamp_old=False)
            (Path(tmp) / "b0" / "._align__000001__02-00-00__data.fits").write_bytes(b"\0" * 4096)
            truncated = cap.burst("b2", T0 + 600)
            truncated[-1].write_bytes(truncated[-1].read_bytes()[:3000])
            os.utime(truncated[-1], (T0, T0))
            now = os.path.getmtime(fresh[0]) + 1.0
            ids = [b["id"] for b in pw.discover_bursts(tmp, now)]
        self.assertEqual(ids, ["b0"])

    def test_loose_frames_are_grouped_by_time_gap(self):
        with tempfile.TemporaryDirectory() as tmp:
            cap = CaptureBuilder(tmp, alt_err=0.0, az_west=5.0)
            cap.burst("", T0, folder=False)
            cap.burst("", T0 + 240, folder=False)
            bursts = pw.discover_bursts(tmp, T0 + 1e6)
        self.assertEqual([len(b["frames"]) for b in bursts], [3, 3])


@unittest.skipUnless(HAVE_ASTROPY, "astropy not installed")
class CliTests(unittest.TestCase):
    def test_refusals_before_any_work(self):
        with tempfile.TemporaryDirectory() as tmp:
            watch = Path(tmp) / "capture"
            watch.mkdir()
            existing = Path(tmp) / "exists"
            existing.mkdir()
            for args in (["--watch", str(watch), "--output", str(existing)],
                         ["--watch", str(watch), "--output", str(watch / "out")],
                         ["--watch", str(Path(tmp) / "missing"), "--output", str(Path(tmp) / "new")],
                         ["--watch", str(watch), "--output", str(Path(tmp) / "new2"), "--hint-ra", "5"],
                         ["--watch", str(watch), "--output", str(Path(tmp) / "new3"),
                          "--marks-file", str(tmp)]):
                with redirect_stderr(io.StringIO()):
                    self.assertEqual(polar_watch.main(args), 2, args)
            self.assertFalse((watch / "out").exists())
            self.assertFalse((Path(tmp) / "new2").exists())
            self.assertFalse((Path(tmp) / "new3").exists())

    def test_process_writes_readings_summary_and_never_touches_the_capture(self):
        with tempfile.TemporaryDirectory() as tmp:
            watch = Path(tmp) / "capture"
            output = Path(tmp) / "out"
            output.mkdir()
            cap = CaptureBuilder(watch, alt_err=-2.5, az_west=5.0)
            for k in range(3):
                cap.burst(f"b{k}", T0 + 300 * k)
            before = sorted((p.name, p.stat().st_size, p.stat().st_mtime) for p in watch.rglob("*"))
            solved, lines, config = [], [], {"watch": str(watch), "geometry_text": "test", "move_threshold_deg": 2.0}
            count = polar_watch.process(watch, output, solver_for=lambda burst_id: cap.solver(), site=SITE,
                                        geometry=GEOMETRY, move_marks=[], move_threshold_deg=2.0, max_frames=3,
                                        hint=None, config=config, solved=solved, now=T0 + 1e6, out=lines.append)
            again = polar_watch.process(watch, output, solver_for=lambda burst_id: cap.solver(), site=SITE,
                                        geometry=GEOMETRY, move_marks=[], move_threshold_deg=2.0, max_frames=3,
                                        hint=config["hint"], config=config, solved=solved, now=T0 + 1e6,
                                        out=lines.append)
            after = sorted((p.name, p.stat().st_size, p.stat().st_mtime) for p in watch.rglob("*"))
            records = [json.loads(line) for line in (output / "readings.ndjson").read_text().splitlines()]
            summary = (output / "summary.md").read_text()
        self.assertEqual((count, again), (3, 0))
        self.assertEqual(before, after)
        self.assertEqual(len(records), 3)
        self.assertEqual(records[0]["advice"]["status"], "unavailable")
        self.assertEqual(records[-1]["advice"]["status"], "move")
        self.assertIn("MOVE: north end", lines[-1])
        self.assertIn("EAST", summary)


@unittest.skipUnless(HAVE_ASTROPY, "astropy not installed")
class MarksFileTests(unittest.TestCase):
    """The app's marks file (`slew`/`move`, optional ISO time) marks exactly like the stdin keys."""

    @staticmethod
    def _tailer(path, move_marks, slew_marks):
        return polar_watch.MarksFileTailer(path, move_marks, slew_marks, out=lambda *_args: None)

    def test_complete_lines_only_are_applied_once_with_their_own_times(self):
        with tempfile.TemporaryDirectory() as tmp:
            marks = Path(tmp) / "marks"
            move_marks, slew_marks = [], []
            tailer = self._tailer(marks, move_marks, slew_marks)
            self.assertEqual(tailer.poll_once(now=1000.0), 0)          # missing file is tolerated
            with marks.open("a", encoding="utf-8") as handle:
                handle.write("slew 2026-10-25T02:05:00\n")             # explicit UTC time
                handle.write("move 2026-10-25T02:10:00Z\n")            # Z suffix
                handle.write("s 2026-10-25T02:15:00\nm\n")             # short words, no time
                handle.write("\n")                                     # empty line: never a move
                handle.write("move 2026-10-25T02:20:00 extra\n")       # too many words: ignored
                handle.write("wobble\n")                               # unknown word: ignored
                handle.write("move not-a-time\n")                      # bad time: ignored
                handle.write("move 2026-10-25T02:30:00")               # no newline yet: not read
            self.assertEqual(tailer.poll_once(now=1000.0), 4)
            with marks.open("a", encoding="utf-8") as handle:
                handle.write("\n")                                     # completes the partial line
            self.assertEqual(tailer.poll_once(now=2000.0), 1)
            self.assertEqual(tailer.poll_once(now=3000.0), 0)          # nothing is applied twice
            self.assertEqual(move_marks, [tp.parse_iso_utc("2026-10-25T02:10:00"), 1000.0,
                                          tp.parse_iso_utc("2026-10-25T02:30:00")])
            self.assertEqual(slew_marks, [tp.parse_iso_utc("2026-10-25T02:05:00"),
                                          tp.parse_iso_utc("2026-10-25T02:15:00")])

    def test_a_truncated_file_restarts_from_the_top(self):
        with tempfile.TemporaryDirectory() as tmp:
            marks = Path(tmp) / "marks"
            move_marks, slew_marks = [], []
            tailer = self._tailer(marks, move_marks, slew_marks)
            marks.write_text("move 2026-10-25T02:00:00\n", encoding="utf-8")
            self.assertEqual(tailer.poll_once(now=1000.0), 1)
            marks.write_text("slew\n", encoding="utf-8")               # rotated/truncated by the app
            self.assertEqual(tailer.poll_once(now=2000.0), 1)
            self.assertEqual(slew_marks, [2000.0])
            self.assertEqual(move_marks, [tp.parse_iso_utc("2026-10-25T02:00:00")])

    def test_process_pairs_across_a_slew_mark_from_the_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            watch = Path(tmp) / "capture"
            output = Path(tmp) / "out"
            output.mkdir()
            cap = CaptureBuilder(watch, alt_err=-2.5, az_west=5.0)
            cap.burst("b0", T0)
            cap.slew(3.3)                                              # Ekos slew between the bursts
            cap.burst("b1", T0 + 60)
            marks = Path(tmp) / "marks"
            marks.write_text(f"slew {tp.iso_utc(T0 + 30)}\n", encoding="utf-8")
            move_marks, slew_marks = [], []
            self.assertEqual(self._tailer(marks, move_marks, slew_marks).poll_once(now=T0 + 60), 1)
            solved, lines, config = [], [], {"watch": str(watch), "geometry_text": "test", "move_threshold_deg": 2.0}
            count = polar_watch.process(watch, output, solver_for=lambda burst_id: cap.solver(), site=SITE,
                                        geometry=GEOMETRY, move_marks=move_marks, move_threshold_deg=2.0,
                                        max_frames=3, hint=None, config=config, solved=solved,
                                        slew_marks=slew_marks, now=T0 + 1e6, out=lines.append)
            record = json.loads((output / "readings.ndjson").read_text().splitlines()[-1])
        self.assertEqual(count, 2)
        self.assertTrue(record["reading"]["includes_slew"])            # the file mark made it a slew pair
        self.assertEqual(record["slew_marks_utc"], [tp.iso_utc(T0 + 30)])
        self.assertEqual(record["advice"]["status"], "move")


if __name__ == "__main__":
    unittest.main()
