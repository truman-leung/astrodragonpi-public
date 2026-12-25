"""Focused behavioural regressions for capture radius preflight, fragment
merging, guarded identity continuation and aperture-sensitivity evidence.

Every image lives in a TemporaryDirectory with explicit seeds and finite
budgets; archived observations are never used as writable fixtures. The
2026-10-12 real-data validation (saturated Vega: moment FWHM 20-25px, sub-peaks
10-15px away at ~1/3 flux, lost at source_radius_px=40) is the reference case
these checks keep observable without the raw capture set.
"""
from __future__ import annotations

import math
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from tracking_capture import (RadiusPreflightError, _candidate_sources, _measure_methods,
                              capture_manifest, measure_capture)
from tracking_synthetic import create_capture


def settings(count):
    return dict(mode="QUICK", dense=True, samples_per_window=count, max_samples=count,
                centroid_method="moment", max_fit_pairs=256)


def run_spec(name, path, radius, search, seed=(128.0, 128.0)):
    return dict(id=name, path=str(path), source_radius_px=radius, search_radius_px=search,
                seed_xy=list(seed))


def profile_shape(shape, centre, amplitude, sigma):
    yy, xx = np.indices(shape, dtype=np.float64)
    return amplitude * np.exp(-((xx - centre[0]) ** 2 + (yy - centre[1]) ** 2) / (2 * sigma ** 2))


class RadiusPreflight(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def bloated(self):
        """Saturated main profile with two saturated ~1/3-flux sub-peaks."""
        return create_capture(self.root, "bloat", count=6, shape=(256, 256), exposure_s=0.5,
                              stars=[dict(id="primary", xy=(128.0, 128.0), flux_e_per_s=2e7, sigma_px=1.5)],
                              blends=[dict(id="subL", xy=(116.0, 128.0), flux_e_per_s=7e6, sigma_px=1.5),
                                      dict(id="subR", xy=(140.0, 128.0), flux_e_per_s=7e6, sigma_px=1.5)],
                              velocity_px_s=(0.05, -0.03), seed=911, jitter_px=0.0)

    def test_too_small_saturated_radius_fails_before_further_reads(self):
        fixture = self.bloated()
        manifest = capture_manifest(fixture["path"])
        original = np.memmap
        with patch("tracking_capture.np.memmap", wraps=original) as mapping:
            with self.assertRaises(RadiusPreflightError) as caught:
                measure_capture(manifest, run_spec("bloat", fixture["path"], 40.0, 60.0), settings(6))
        message = str(caught.exception)
        self.assertIn("bloat/primary", message)
        # The width that sizes the radius comes from the fixed reference
        # aperture, never from the configured radius it is sizing.
        self.assertIn("fixed 40px reference aperture", message)
        self.assertRegex(message, r"FWHM=22\.\d+px with \d+ pixels at the storage ceiling")
        self.assertRegex(message, r"suggested source_radius_px=\d+")
        suggested = int(message.rsplit("=", 1)[1])
        self.assertIn(f"requires source_radius_px>={suggested}px (2.5x the reference-aperture width", message)
        self.assertGreaterEqual(suggested, 41)
        # Only the first selected frame was mapped: no further frame was read.
        self.assertEqual(mapping.call_count, 1)
        # Acting on the suggestion passes the preflight on the same data: the
        # pinned requirement is a property of the frame, so the decision is
        # monotone in radius.
        accepted = measure_capture(capture_manifest(fixture["path"]),
                                   run_spec("bloat", fixture["path"], float(suggested), 60.0), settings(6))
        self.assertEqual(accepted["source_preflight"]["primary"]["required_radius_px"], suggested)
        self.assertTrue(all(row["usable"] for row in accepted["samples"]))

    def test_unsaturated_width_and_larger_saturated_radius_are_accepted(self):
        unsaturated = create_capture(self.root, "unsat", count=6, shape=(256, 256), exposure_s=0.5,
                                     stars=[dict(id="primary", xy=(128.0, 128.0), flux_e_per_s=2e6, sigma_px=3.4)],
                                     velocity_px_s=(0.05, -0.03), seed=911, jitter_px=0.0)
        measured = measure_capture(capture_manifest(unsaturated["path"]),
                                   run_spec("unsat", unsaturated["path"], 40.0, 60.0), settings(6))
        self.assertEqual(measured["source_preflight"]["primary"]["sat_count"], 0)
        self.assertTrue(all(row["usable"] for row in measured["samples"]))
        bloated = self.bloated()
        accepted = measure_capture(capture_manifest(bloated["path"]),
                                   run_spec("bloat", bloated["path"], 60.0, 60.0), settings(6))
        self.assertGreater(accepted["source_preflight"]["primary"]["sat_count"], 0)
        self.assertGreaterEqual(accepted["source_preflight"]["primary"]["width_px"], 20.0)
        self.assertTrue(all(row["usable"] for row in accepted["samples"]))
        policy = accepted["identity_policy"]
        self.assertEqual(policy["radius_preflight_reference_aperture_px"], 40.0)
        self.assertEqual(policy["radius_preflight_width_factor"], 2.5)
        self.assertEqual(policy["radius_preflight_min_saturated_pixels"], 20)


class FragmentMerging(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def bloated_pair(self):
        """A saturated bloated profile plus a saturated sub-peak ~12px away at 1/3 flux.

        The pair's fixed-reference-aperture width stays inside 2.5x the tested
        40px radius so the radius preflight admits the configuration while the
        two detections still measure as mergeable fragments.
        """
        fixture = create_capture(self.root, "bloated_subpeak", count=10, shape=(512, 512), exposure_s=0.5,
                                 stars=[dict(id="primary", xy=(256.0, 256.0), flux_e_per_s=6e7, sigma_px=2.2)],
                                 blends=[dict(id="sub", xy=(256.0, 268.0), flux_e_per_s=2e7, sigma_px=2.2)],
                                 velocity_px_s=(0.05, -0.03), seed=911, jitter_px=0.0)
        return fixture

    def test_saturated_subpeak_tracks_and_fragments_are_recorded(self):
        fixture = self.bloated_pair()
        truth = fixture["truth"]["frames"][0]["sources"]
        self.assertGreater(truth["primary"]["saturated_pixel_count"], 0)
        self.assertGreater(truth["sub"]["saturated_pixel_count"], 0)
        fluxes = {star["id"]: star["flux_e_per_s"] for star in fixture["truth"]["source_profiles"]}
        self.assertAlmostEqual(fluxes["sub"] / fluxes["primary"], 1 / 3, delta=0.01)
        measured = measure_capture(capture_manifest(fixture["path"]),
                                   run_spec("bloated_subpeak", fixture["path"], 40.0, 120.0, seed=(256.0, 256.0)), settings(10))
        rows = measured["samples"]
        self.assertTrue(all(row["usable"] for row in rows), rows)
        self.assertLess(math.hypot(rows[0]["x"] - 256.0, rows[0]["y"] - 262.0), 8.0)
        first = rows[0]
        fragments = [item for item in first["candidate_diagnostics"] if item.get("merged_fragment")]
        self.assertTrue(fragments, first["candidate_diagnostics"])
        for fragment in fragments:
            self.assertEqual(fragment["reason"], "merged_fragment_of_stronger_candidate")
            self.assertIn(fragment["merged_into_xy"], [[first["x"], first["y"]]])
            self.assertLessEqual(fragment["merge_distance_px"], fragment["merge_radius_px"])
        self.assertTrue(first["merged_fragments"])
        self.assertEqual(first["candidate_count"], 1)
        self.assertEqual(measured["identity_policy"]["fragment_merge_fwhm_factor"], 1.5)

    def test_without_fragment_merging_the_subpeak_is_an_ambiguous_loss(self):
        fixture = self.bloated_pair()
        without = lambda candidates, merge_radius: []
        with patch("tracking_capture._merge_candidate_fragments", side_effect=without):
            measured = measure_capture(capture_manifest(fixture["path"]),
                                       run_spec("bloated_subpeak", fixture["path"], 40.0, 120.0, seed=(256.0, 256.0)), settings(10))
        rows = measured["samples"]
        self.assertFalse(any(row["usable"] for row in rows))
        self.assertEqual(rows[0]["exclusion_reason"], "ambiguous_similar_source_candidates")
        self.assertEqual(rows[0]["identity_continuity"]["state"], "verification_started")
        self.assertEqual(rows[2]["exclusion_reason"],
                         "source_identity_lost_after_prior_failure_no_automatic_reacquisition")

    def test_usable_rows_carry_aperture_variants_and_unusable_rows_do_not(self):
        fixture = self.bloated_pair()
        measured = measure_capture(capture_manifest(fixture["path"]),
                                   run_spec("bloated_subpeak", fixture["path"], 40.0, 120.0, seed=(256.0, 256.0)), settings(10))
        row = measured["samples"][3]
        self.assertTrue(row["usable"])
        variants = row["aperture_sensitivity"]
        self.assertEqual(variants["factors"], [0.75, 1.25])
        self.assertEqual([position["factor"] for position in variants["positions"]], [0.75, 1.25])
        for position in variants["positions"]:
            self.assertTrue(position["valid"], position)
            self.assertAlmostEqual(position["radius_px"], position["factor"] * 40.0)
            self.assertTrue(math.isfinite(position["x"]) and math.isfinite(position["y"]))
            self.assertIsInstance(position["sat_count"], int)
            self.assertGreater(position["sat_count"], 0)
        self.assertLess(math.hypot(row["x"] - variants["positions"][0]["x"],
                                   row["y"] - variants["positions"][0]["y"]), 6.0)
        without = lambda candidates, merge_radius: []
        with patch("tracking_capture._merge_candidate_fragments", side_effect=without):
            ambiguous = measure_capture(capture_manifest(fixture["path"]),
                                        run_spec("bloated_subpeak", fixture["path"], 40.0, 120.0, seed=(256.0, 256.0)), settings(10))
        for row in ambiguous["samples"]:
            self.assertFalse(row["usable"])
            self.assertIsNone(row["aperture_sensitivity"])


class GuardedContinuation(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def isolated_ambiguity(self, name, *, ghost_until=0.5, jumps=(), clouds=None):
        """A seeded star with a bright companion visible only in the first frame.

        The frame-0 seed-locked measurement has no history yet, so the two
        distinct candidates are equal candidates without the association filter
        that later frames apply; the frame is therefore ambiguous exactly once.
        """
        fixture = create_capture(self.root, name, count=8, shape=(256, 256), exposure_s=0.15,
                                 stars=[dict(id="primary", xy=(128.0, 128.0), flux_e_per_s=2e6, sigma_px=1.5)],
                                 blends=[dict(id="ghost", xy=(173.0, 128.0), flux_e_per_s=6e6, sigma_px=1.5,
                                              visibility=lambda t: 1.0 if t < ghost_until else 0.0)],
                                 velocity_px_s=(0.05, -0.03), seed=733, jitter_px=0.0,
                                 jumps=list(jumps), clouds=clouds)
        return measure_capture(capture_manifest(fixture["path"]),
                               run_spec(name, fixture["path"], 40.0, 60.0), settings(8))

    def test_isolated_ambiguity_excludes_only_that_frame_and_continues(self):
        measured = self.isolated_ambiguity("isolated")
        rows = measured["samples"]
        first = rows[0]
        self.assertFalse(first["usable"])
        self.assertEqual(first["exclusion_reason"], "ambiguous_similar_source_candidates")
        self.assertGreaterEqual(first["candidate_count"], 2)
        self.assertEqual(first["identity_continuity"]["state"], "verification_started")
        self.assertEqual(first["identity_continuity"]["required_frames"], 2)
        for index, expected_verified in ((1, 1), (2, 2)):
            row = rows[index]
            self.assertTrue(row["usable"], row)
            self.assertEqual(row["identity_continuity"]["state"], "verified_frame")
            self.assertEqual(row["identity_continuity"]["verified_frames"], expected_verified)
            self.assertLessEqual(row["identity_continuity"]["prediction_offset_px"], 10.0)
        for row in rows[3:]:
            self.assertTrue(row["usable"], row)
            self.assertNotIn("identity_continuity", row)
        self.assertTrue(any("identity continuity verified" in warning for warning in measured["warnings"]))
        self.assertTrue(any("isolated ambiguous candidate" in warning for warning in measured["warnings"]))

    def test_off_prediction_verification_frame_is_permanent_loss(self):
        measured = self.isolated_ambiguity("off_prediction", jumps=[(0.5, (15.0, 0.0))])
        rows = measured["samples"]
        self.assertEqual(rows[0]["exclusion_reason"], "ambiguous_similar_source_candidates")
        self.assertEqual(rows[1]["identity_continuity"]["state"], "verification_failed")
        self.assertLess(rows[1]["x"], 145.0)
        self.assertIn("prediction_offset_px", rows[1]["exclusion_reason"])
        self.assertTrue(rows[1]["exclusion_reason"].startswith("identity_verification_failed_after_ambiguous_frame:"))
        self.assertFalse(rows[1]["usable"])
        for row in rows[2:]:
            self.assertEqual(row["exclusion_reason"],
                             "source_identity_lost_after_prior_failure_no_automatic_reacquisition")
        self.assertFalse(any(row["usable"] for row in rows))

    def test_wrong_flux_verification_frame_is_permanent_loss(self):
        measured = self.isolated_ambiguity("wrong_flux", clouds=lambda t: 0.5 if t >= 0.5 else 1.0)
        rows = measured["samples"]
        self.assertEqual(rows[0]["exclusion_reason"], "ambiguous_similar_source_candidates")
        failure = rows[1]["exclusion_reason"]
        self.assertTrue(failure.startswith("identity_verification_failed_after_ambiguous_frame:"))
        self.assertIn("flux_ratio=", failure)
        self.assertEqual(rows[1]["identity_continuity"]["state"], "verification_failed")
        self.assertIsNone(rows[1]["aperture_sensitivity"])
        self.assertTrue(any("identity verification failed" in warning for warning in measured["warnings"]))
        self.assertFalse(any(row["usable"] for row in rows))

    def test_second_ambiguity_during_verification_is_permanent_loss(self):
        measured = self.isolated_ambiguity("repeated", ghost_until=2.0)
        rows = measured["samples"]
        self.assertEqual(rows[0]["exclusion_reason"], "ambiguous_similar_source_candidates")
        self.assertEqual(rows[0]["identity_continuity"]["state"], "verification_started")
        self.assertEqual(rows[1]["exclusion_reason"], "ambiguous_similar_source_candidates")
        self.assertEqual(rows[1]["identity_continuity"]["state"], "verification_failed")
        for row in rows[2:]:
            self.assertEqual(row["exclusion_reason"],
                             "source_identity_lost_after_prior_failure_no_automatic_reacquisition")

    def test_other_failure_reasons_still_lose_identity_permanently(self):
        # A missing source (no companion involved) keeps the historical
        # permanent-loss behaviour; the guarded continuation is ambiguity-only.
        fixture = create_capture(self.root, "cloud_loss", count=8, shape=(256, 256), exposure_s=0.15,
                                 stars=[dict(id="primary", xy=(128.0, 128.0), flux_e_per_s=2e6, sigma_px=1.5)],
                                 velocity_px_s=(0.05, -0.03), seed=733, jitter_px=0.0,
                                 clouds=lambda t: 0.0 if t >= 1.0 else 1.0)
        measured = measure_capture(capture_manifest(fixture["path"]),
                                   run_spec("cloud_loss", fixture["path"], 40.0, 60.0), settings(8))
        rows = measured["samples"]
        self.assertTrue(rows[0]["usable"])
        self.assertNotIn("identity_continuity", rows[0])
        self.assertFalse(rows[1]["usable"])
        self.assertNotEqual(rows[1]["exclusion_reason"], "ambiguous_similar_source_candidates")
        self.assertIsNone(rows[1].get("identity_continuity"))
        for row in rows[2:]:
            self.assertEqual(row["exclusion_reason"],
                             "source_identity_lost_after_prior_failure_no_automatic_reacquisition")


class PsfFailureReasonPreservation(unittest.TestCase):
    def test_chosen_moment_identity_psf_reason_is_kept(self):
        shape = (320, 320)
        rng = np.random.default_rng(731)
        image = (3000.0 + profile_shape(shape, (115.0, 150.0), 3000.0, 0.6)
                 + profile_shape(shape, (189.0, 150.0), 30000.0, 4.0) + rng.normal(0.0, 6.0, shape))
        raw = (np.clip(np.rint(image), 0, 65535).astype(np.int32) - 32768).astype(">i2")
        frame = dict(width=320, height=320, bscale=1.0, bzero=32768.0)
        prediction = (150.0, 150.0)
        candidates, rejected, detection_error = _candidate_sources(raw, frame, prediction, 40.0, 40.0, 65535.0)
        self.assertIsNone(detection_error)
        chosen, reason, methods, diagnostics = _measure_methods(
            raw, frame, prediction, 40.0, 40.0, 65535.0, candidates, rejected, detection_error, [], "psf", None)
        chosen_moment = methods["moment"]
        diagnostic = next(item for item in diagnostics
                          if (item["moment"]["x"], item["moment"]["y"]) == (chosen_moment["x"], chosen_moment["y"]))
        self.assertEqual(diagnostic["psf"]["status"], "unavailable")
        self.assertEqual(methods["psf"]["status"], "unavailable")
        expected = ("chosen_moment_identity_psf_unavailable_no_source_substitution:"
                    + diagnostic["psf"]["reason"])
        self.assertEqual(methods["psf"]["reason"], expected)
        self.assertIn(expected, reason)
        self.assertIsNone(chosen)


if __name__ == "__main__":
    unittest.main()
