import unittest

import numpy as np

from tracking_controls import advanced_motion_failures
from tracking_saturation import assess_saturation, capture_guidance

SETTINGS = dict(target_px_s=0.5, min_samples=8)


def rows(n=40, velocity=(0.3, -0.2), variant_velocity=None, sat=lambda i: 400 + (i % 7) * 10,
         bias=lambda sat: 0.0, seed=4):
    rng = np.random.default_rng(seed)
    variant_velocity = variant_velocity or velocity
    out = []
    for i in range(n):
        t = 1000.0 + 0.75 * i
        s = sat(i)
        x = 500 + velocity[0] * (t - 1000) + bias(s) + rng.normal(0, 0.05)
        y = 600 + velocity[1] * (t - 1000) + rng.normal(0, 0.05)
        variants = [dict(factor=f, radius_px=80 * f, valid=True,
                         x=500 + variant_velocity[0] * (t - 1000) + rng.normal(0, 0.05),
                         y=600 + variant_velocity[1] * (t - 1000) + rng.normal(0, 0.05), sat_count=s)
                    for f in (0.75, 1.25)]
        out.append(dict(usable=True, time=t, x=x, y=y, sat_count=s, flux=4e7 * (1 + 0.01 * (i % 5)),
                        peak=65520.0, saturation_level=65520.0, primary_method="moment",
                        measurement_flags=["saturated_moment_possible_bias"],
                        aperture_sensitivity=dict(factors=[0.75, 1.25], positions=variants)))
    return out


def run_with(samples, sensitivity):
    return dict(measurement=dict(samples=samples), summary={},
                models=dict(per_source=dict(primary=dict(saturation_sensitivity=sensitivity))))


class SaturationEvidence(unittest.TestCase):
    def test_saturation_with_stable_apertures_and_no_covariate_effect_passes(self):
        result = assess_saturation(rows(), SETTINGS)
        self.assertEqual(result["status"], "passed")
        self.assertLess(result["tests"]["aperture"]["max_axis_difference_px_s"], 0.25)

    def test_aperture_dependent_drift_fails(self):
        result = assess_saturation(rows(variant_velocity=(0.9, -0.2)), SETTINGS)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["tests"]["aperture"]["status"], "failed")

    def test_time_correlated_saturation_bias_fails_covariate_test(self):
        # Saturation trends upward (partially, corr ~0.4 with time) and each
        # saturated pixel shifts the centroid, so the plain drift is biased by
        # ~0.3 px/s while apertures alone would not reveal it.
        result = assess_saturation(rows(n=60, sat=lambda i: 300 + 4 * i + 200 * ((i * 7) % 3),
                                        bias=lambda s: 0.06 * (s - 300)), SETTINGS)
        covariate = result["tests"]["saturation_covariate"]
        self.assertEqual(covariate["status"], "failed")
        self.assertGreater(covariate["max_axis_difference_px_s"], 0.25)
        self.assertEqual(result["status"], "failed")

    def test_time_independent_saturation_offset_does_not_change_drift(self):
        result = assess_saturation(rows(n=60, sat=lambda i: 300 + 200 * ((i * 7) % 3),
                                        bias=lambda s: 0.06 * (s - 300)), SETTINGS)
        self.assertEqual(result["tests"]["saturation_covariate"]["status"], "passed")

    def test_saturation_changing_with_time_is_not_separable(self):
        result = assess_saturation(rows(sat=lambda i: 100 + 20 * i), SETTINGS)
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(result["tests"]["saturation_covariate"]["reason"],
                         "saturation_change_collinear_with_time_not_separable")

    def test_missing_aperture_evidence_is_unavailable_not_pass(self):
        samples = rows()
        for row in samples:
            row["aperture_sensitivity"] = None
        self.assertEqual(assess_saturation(samples, SETTINGS)["status"], "unavailable")


class SaturationGuard(unittest.TestCase):
    def test_saturated_rows_veto_unless_evidence_passed(self):
        samples = rows()
        kinds = lambda status: [f["kind"] for f in advanced_motion_failures(
            run_with(samples, dict(status=status)), 0.5)]
        self.assertIn("centroid_method_or_saturation_bias", kinds("unavailable"))
        self.assertIn("centroid_method_or_saturation_bias", kinds("failed"))
        self.assertNotIn("centroid_method_or_saturation_bias", kinds("passed"))

    def test_candidate_blend_still_vetoes_after_saturation_pass(self):
        samples = rows()
        samples[5]["measurement_flags"].append("multiple_source_candidates_or_blend")
        failures = advanced_motion_failures(run_with(samples, dict(status="passed")), 0.5)
        self.assertIn("centroid_method_or_saturation_bias", [f["kind"] for f in failures])

    def test_unavailable_short_psf_comparison_never_vetoes(self):
        samples = rows()
        run = run_with(samples, dict(status="passed"))
        run["summary"] = dict(primary_fit=dict(vx_px_s=0.3, vy_px_s=-0.2))
        run["models"]["per_source"]["primary"]["psf_motion_comparison"] = dict(
            status="unavailable", accepted_indices=[10, 11], diagnostics=dict(failures=["insufficient_accepted_samples"]),
            fit=dict(channel_names=["x", "y"], slopes=[-4.0, 3.0]))
        kinds = [f["kind"] for f in advanced_motion_failures(run, 0.5)]
        self.assertNotIn("centroid_method_motion_disagreement", kinds)
        run["models"]["per_source"]["primary"]["psf_motion_comparison"].update(
            status="available", accepted_indices=list(range(40)), diagnostics={})
        kinds = [f["kind"] for f in advanced_motion_failures(run, 0.5)]
        self.assertIn("centroid_method_motion_disagreement", kinds)


class CaptureGuidance(unittest.TestCase):
    def test_guidance_states(self):
        self.assertEqual(capture_guidance(65520, 65520, 400)["status"], "saturated")
        near = capture_guidance(56000, 65520, 0)
        self.assertEqual(near["status"], "near_saturation")
        self.assertAlmostEqual(near["peak_fraction"], 56000 / 65520)
        self.assertEqual(capture_guidance(20000, 65520, 0)["status"], "unsaturated")
        self.assertEqual(capture_guidance(None, 65520, 0)["status"], "unavailable")


if __name__ == "__main__":
    unittest.main()
