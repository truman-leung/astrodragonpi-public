"""Evidence that saturation does or does not change a measured drift.

Saturation shifts a star's measured position. A constant shift leaves drift
(slope) unchanged; only a shift that changes during the recording biases it.
This model tests the two observable routes for such a change on the primary
moment centroids of one source:

1. Aperture sensitivity: the same frames re-centroided at 0.75x and 1.25x the
   source aperture (row ``aperture_sensitivity``). A time-varying saturated
   profile or halo/substructure bias changes with aperture; the drift from
   every aperture must agree with the primary drift on the same rows.
2. Saturation covariate: ordinary least squares of position on time with and
   without the row's saturated-pixel count and log flux. If saturation changes
   track position changes, adding them alters the fitted drift.

PSF fits are refused on clipped flat-top profiles (tracking_psf saturation
lower-bound gate), so a PSF comparison is unavailable for saturated rows and is
not part of this test. Passing does not prove absolute centroid accuracy or
remove seeing/atmospheric jitter; it shows only that the tested saturation
routes do not move the drift by more than the tolerance (target/2, the same
threshold used for centroid-method motion disagreement). Missing evidence,
too few rows, or saturation changes collinear with time are unavailable, which
withholds numerical advice exactly as before.
"""
import math

import numpy as np

from tracking_math import robust_line

MAX_TIME_COLLINEARITY = 0.9


def _finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _span(times):
    return float(max(times) - min(times)) if len(times) >= 2 else 0.0


def assess_saturation(rows, settings, *, max_pairs=32768):
    target = settings.get("target_px_s", 0.5)
    tolerance = target / 2 if _finite(target) else None
    min_samples = int(settings.get("min_samples", 8))
    usable = [row for row in rows if row.get("usable") and _finite(row.get("time"))
              and _finite(row.get("x")) and _finite(row.get("y"))]
    saturated = [row for row in usable if (row.get("sat_count") or 0) > 0]
    base = dict(tolerance_px_s=tolerance, min_samples=min_samples,
                saturated_usable_rows=len(saturated), usable_rows=len(usable),
                psf_comparison={"status": "unavailable",
                                "reason": "PSF fits are refused on clipped saturated profiles; not used as evidence"},
                limitations=["Tests only aperture and saturation-covariate routes; not absolute centroid accuracy.",
                             "Seeing, wind and atmospheric jitter remain; within-run variation is assessed separately."])
    if not saturated:
        return dict(base, status="not_applicable", reason="no_saturated_usable_rows")
    if tolerance is None:
        return dict(base, status="unavailable", reason="target_px_s_unavailable")
    if len(usable) < min_samples:
        return dict(base, status="unavailable", reason="insufficient_usable_rows")
    usable.sort(key=lambda row: row["time"])
    full_span = _span([row["time"] for row in usable])

    # 1. Aperture sensitivity on rows where every variant is valid.
    complete = []
    for row in usable:
        variants = (row.get("aperture_sensitivity") or {}).get("positions") or []
        if variants and all(v.get("valid") and _finite(v.get("x")) and _finite(v.get("y")) for v in variants):
            complete.append((row, variants))
    aperture = dict(status="unavailable", reason="aperture_variants_missing")
    if len(complete) >= min_samples and _span([row["time"] for row, _ in complete]) >= 0.5 * full_span:
        t = np.array([row["time"] for row, _ in complete], dtype=np.float64)
        t -= t[0]
        primary = robust_line(t, np.array([[row["x"], row["y"]] for row, _ in complete]), max_pairs=max_pairs)
        results, worst = [], 0.0
        for k, variant in enumerate(complete[0][1]):
            fit = robust_line(t, np.array([[v[k]["x"], v[k]["y"]] for _, v in complete]), max_pairs=max_pairs)
            difference = [float(a - b) for a, b in zip(fit["slopes"], primary["slopes"])]
            worst = max(worst, *map(abs, difference))
            results.append(dict(factor=variant.get("factor"), radius_px=variant.get("radius_px"),
                                slopes_px_s=[float(v) for v in fit["slopes"]], difference_px_s=difference))
        aperture = dict(status="passed" if worst <= tolerance else "failed", n=len(complete),
                        primary_same_rows_slopes_px_s=[float(v) for v in primary["slopes"]],
                        variants=results, max_axis_difference_px_s=worst)
    elif complete:
        aperture["reason"] = "aperture_variants_cover_too_few_rows_or_too_short_span"

    # 2. Saturation covariate: OLS drift with and without saturation regressors.
    t = np.array([row["time"] for row in usable], dtype=np.float64)
    t -= t[0]
    positions = np.array([[row["x"], row["y"]] for row in usable], dtype=np.float64)
    regressors = []
    for name, values in (("sat_count", [float(row.get("sat_count") or 0) for row in usable]),
                         ("log_flux", [math.log(row["flux"]) if _finite(row.get("flux")) and row["flux"] > 0 else math.nan
                                       for row in usable])):
        values = np.array(values, dtype=np.float64)
        if not np.isfinite(values).all() or np.std(values) == 0:
            continue
        regressors.append((name, (values - values.mean()) / values.std()))
    covariate = dict(status="passed", reason="saturation_level_constant_no_time_varying_route", n=len(usable))
    if regressors:
        collinearity = {name: float(abs(np.corrcoef(t, values)[0, 1])) for name, values in regressors}
        if max(collinearity.values()) > MAX_TIME_COLLINEARITY:
            covariate = dict(status="unavailable", reason="saturation_change_collinear_with_time_not_separable",
                             time_correlation=collinearity, n=len(usable))
        else:
            plain = np.column_stack([np.ones_like(t), t])
            full = np.column_stack([plain] + [values for _, values in regressors])
            without = np.linalg.lstsq(plain, positions, rcond=None)[0][1]
            with_cov = np.linalg.lstsq(full, positions, rcond=None)[0][1]
            difference = [float(a - b) for a, b in zip(with_cov, without)]
            worst = max(map(abs, difference))
            covariate = dict(status="passed" if worst <= tolerance else "failed", n=len(usable),
                             regressors=[name for name, _ in regressors], time_correlation=collinearity,
                             ols_slopes_without_px_s=[float(v) for v in without],
                             ols_slopes_with_px_s=[float(v) for v in with_cov],
                             difference_px_s=difference, max_axis_difference_px_s=worst)

    tests = dict(aperture=aperture, saturation_covariate=covariate)
    statuses = [test["status"] for test in tests.values()]
    status = "failed" if "failed" in statuses else "passed" if all(s == "passed" for s in statuses) else "unavailable"
    reason = {"passed": "saturation_routes_do_not_change_drift_beyond_tolerance",
              "failed": "saturation_changes_measured_drift_beyond_tolerance",
              "unavailable": "insufficient_evidence_to_exclude_saturation_bias"}[status]
    return dict(base, status=status, reason=reason, tests=tests)


# Option A (capture for calibration): keep the brightest seeded pixel below this
# fraction of the ceiling so seeing/transparency peaks do not clip the core.
PEAK_HEADROOM_FRACTION = 0.7


def capture_guidance(peak, saturation_level, saturated_pixels):
    """Observer-facing exposure advice from one measured peak; never a setting.

    A clipped core has no measurable true peak, so no reduction factor can be
    computed for saturated stars; only the direction is given.
    """
    if not (_finite(peak) and _finite(saturation_level) and saturation_level > 0):
        return dict(status="unavailable", reason="peak_or_saturation_level_unknown")
    fraction = float(peak / saturation_level)
    base = dict(peak=float(peak), saturation_level=float(saturation_level), peak_fraction=fraction,
                saturated_pixels=int(saturated_pixels or 0), headroom_target_fraction=PEAK_HEADROOM_FRACTION)
    if (saturated_pixels or 0) > 0:
        return dict(base, status="saturated",
                    advice=("Core is clipped. For direct numerical advice, shorten exposure or lower gain in steps and "
                            "re-inspect until the peak stays below about 70% of saturation, or seed a fainter star. "
                            "The true peak is unknown, so no reduction factor can be computed. Otherwise numerical "
                            "advice depends on saturation-sensitivity evidence passing."))
    if fraction > PEAK_HEADROOM_FRACTION:
        return dict(base, status="near_saturation",
                    advice=(f"Peak is {fraction:.0%} of saturation; brighter seeing moments may clip it. Reducing "
                            f"exposure or gain by about {fraction / PEAK_HEADROOM_FRACTION:.2f}x restores 70% headroom."))
    return dict(base, status="unsaturated", advice="Peak has headroom; no exposure change needed for saturation.")


def summarize_capture_saturation(rows):
    """Per-source saturation state across usable rows, with option-A guidance."""
    usable = [row for row in rows if row.get("usable")]
    if not usable:
        return dict(status="unavailable", reason="no_usable_rows")
    saturated = [row for row in usable if (row.get("sat_count") or 0) > 0]
    peaks = [row for row in usable if _finite(row.get("peak")) and _finite(row.get("saturation_level"))]
    worst = max(peaks, key=lambda row: (row.get("sat_count") or 0, row["peak"] / row["saturation_level"]),
                default=None)
    guidance = (capture_guidance(worst["peak"], worst["saturation_level"], worst.get("sat_count"))
                if worst else dict(status="unavailable", reason="peak_or_saturation_level_unknown"))
    return dict(status=guidance["status"], usable_rows=len(usable), saturated_rows=len(saturated),
                saturated_fraction=len(saturated) / len(usable),
                max_saturated_pixels=max((row.get("sat_count") or 0 for row in usable), default=0),
                worst_row_guidance=guidance)
