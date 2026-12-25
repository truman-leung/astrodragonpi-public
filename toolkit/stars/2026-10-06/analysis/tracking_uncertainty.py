"""Joint temporal-block uncertainty and explicitly conditional WLS/GLS comparisons.

The primary estimator remains the shared bounded-pair Theil--Sen line. A fixed
observed-time design and joint block-wild residual draws preserve X/Y/rotation,
heteroscedasticity and gaps; neither frames nor stars are resampled independently.
The intervals are conditional statistical intervals, not source-identity,
registration, centroid-method, plate-scale or mechanical-error allowances.

Admission is governed by observed slope-information blocks, not frame count
alone. A same-capture family uses the longest resolved dependence duration and
requires every requested member to retain enough information at that duration.
Short records may legitimately withhold intervals for a stationary noise law.
"""

import hashlib
import json
import math
from collections.abc import Mapping
from numbers import Integral, Real

import numpy as np

from tracking_math import robust_line


_PREREQUISITES = [
    "finite accepted observations on distinct exposure-midpoint timestamps",
    "identifiable linear mean motion without detected jumps or substantial regime changes",
    "enough observed temporal blocks to estimate dependent sampling uncertainty",
    "approximately sign-symmetric short-memory residuals after the mean-motion fit",
]
_LIMITATIONS = [
    "Conditional on accepted source identities, coordinate basis and the local linear mean model.",
    "Sparse observations do not bound unobserved framing excursions or within-exposure motion.",
    "Temporal blocks preserve shared channel noise; additional stars are not independent trials.",
    "Block and covariance diagnostics cannot prove stationarity or identify a physical cause.",
    "Unquantified centroid-method, registration and scale systematics are excluded from statistical intervals.",
]
_UNCERTAINTY_DEFAULTS = {
    "min_samples": 48,
    "min_effective_blocks": 8.0,
    "block_duration_s": None,
    "max_acf_lags": 64,
    "gls_calibration_max_samples": 256,
    "gls_max_evaluations": 24,
    "family_correlation_max_products_per_lag": 262144,
}


def _finite(value):
    return isinstance(value, Real) and not isinstance(value, bool) and math.isfinite(value)


def _result(status, reason, **values):
    return {"status": status, "reason": reason, "prerequisites": list(_PREREQUISITES),
            "limitations": list(_LIMITATIONS), **values}


def _parameters(settings):
    if not isinstance(settings, Mapping):
        raise ValueError("uncertainty settings must be a mapping")
    mode = str(settings.get("mode", "QUICK")).upper()
    if mode not in ("QUICK", "STANDARD", "DEEP", "CAMPAIGN"):
        raise ValueError("unknown uncertainty analysis mode")
    cfg = dict(_UNCERTAINTY_DEFAULTS)
    extra = settings.get("uncertainty", {})
    if not isinstance(extra, Mapping) or set(extra) - set(cfg):
        raise ValueError("uncertainty must contain only documented uncertainty parameters")
    cfg.update(extra)
    cfg.update(mode=mode, max_fit_pairs=settings.get("max_fit_pairs", 32768),
               bootstrap_replicates=settings.get("bootstrap_replicates", 0 if mode == "QUICK" else 500 if mode == "DEEP" else 200),
               seed=settings.get("seed", 0))
    for name, minimum in (("min_samples", 12), ("max_acf_lags", 4),
                          ("gls_calibration_max_samples", 48), ("gls_max_evaluations", 12),
                          ("family_correlation_max_products_per_lag", 2048),
                          ("max_fit_pairs", 2), ("bootstrap_replicates", 0), ("seed", 0)):
        value = cfg[name]
        if isinstance(value, bool) or not isinstance(value, Integral) or value < minimum:
            raise ValueError(f"{name} must be an integer of at least {minimum}")
        cfg[name] = int(value)
    if cfg["seed"] >= 2**64:
        raise ValueError("seed must be less than 2**64")
    if not _finite(cfg["min_effective_blocks"]) or cfg["min_effective_blocks"] < 8:
        raise ValueError("min_effective_blocks must be finite and at least 8")
    duration = cfg["block_duration_s"]
    if duration is not None and (not _finite(duration) or duration <= 0):
        raise ValueError("block_duration_s must be finite and positive when supplied")
    cfg["min_effective_blocks"] = float(cfg["min_effective_blocks"])
    return cfg


def _accepted(samples, channels, checkpoint):
    accepted, rejected = [], []
    for index, row in enumerate(samples):
        if checkpoint is not None and index % 256 == 0:
            checkpoint()
        reasons = []
        if not isinstance(row, Mapping):
            rejected.append({"index": index, "reason": "invalid_row"})
            continue
        if row.get("usable") is not True:
            reasons.append(str(row.get("exclusion_reason") or "unusable"))
        elif row.get("exclusion_reason"):
            reasons.append(str(row["exclusion_reason"]))
        if not _finite(row.get("time")):
            reasons.append("invalid_time")
        if not all(_finite(row.get(c)) for c in channels):
            reasons.append("invalid_channels")
        if reasons:
            rejected.append({"index": index, "path": row.get("path"), "reason": ";".join(reasons)})
        else:
            accepted.append((index, row))
    accepted.sort(key=lambda item: (item[1]["time"], item[0]))
    return accepted, rejected


def _row_covariances(accepted, channels):
    if tuple(channels) != ("x", "y"):
        return None, "credible_full_covariance_for_requested_channels_not_supplied"
    matrices, sources = [], []
    for _, row in accepted:
        source, assumptions = row.get("centroid_covariance_source"), row.get("centroid_covariance_assumptions")
        if (row.get("centroid_covariance_credible") is not True
                or not isinstance(source, str) or not source.strip()
                or not isinstance(assumptions, (list, tuple)) or not assumptions
                or not all(isinstance(a, str) and a.strip() for a in assumptions)):
            return None, "credible_same_estimator_centroid_covariance_missing"
        try:
            matrix = np.asarray(row.get("centroid_covariance"), dtype=np.float64)
        except (TypeError, ValueError):
            return None, "invalid_centroid_covariance"
        if (matrix.shape != (2, 2) or not np.isfinite(matrix).all()
                or not np.allclose(matrix, matrix.T, rtol=1e-10, atol=1e-14)):
            return None, "invalid_centroid_covariance"
        eigenvalues = np.linalg.eigvalsh(matrix)
        if eigenvalues[0] <= 0 or eigenvalues[-1] / eigenvalues[0] > 1e8:
            return None, "nonpositive_or_ill_conditioned_centroid_covariance"
        matrices.append(matrix)
        sources.append(source)
    return np.asarray(matrices), sorted(set(sources))


def _block_information(t, duration):
    labels = np.floor((t - t[0]) / duration).astype(np.int64)
    _, inverse, counts = np.unique(labels, return_inverse=True, return_counts=True)
    count_effective = float(len(t)**2 / np.sum(counts.astype(float)**2))
    centred = t - np.mean(t)
    leverage = np.bincount(inverse, weights=centred**2)
    leverage_effective = float(np.sum(leverage)**2 / np.sum(leverage**2)) if np.sum(leverage**2) > 0 else 0.0
    return inverse, {"observed_blocks": len(counts), "effective_count_blocks": count_effective,
                     "effective_slope_blocks": leverage_effective,
                     "effective_blocks": min(count_effective, leverage_effective),
                     "block_sample_counts": counts.tolist()}


def _acf(residuals, t, maximum, checkpoint=None):
    centred = residuals - np.mean(residuals, axis=0)
    variance = np.mean(centred**2, axis=0)
    lag_records = []
    for lag in range(1, min(maximum, len(t) // 8) + 1):
        if checkpoint is not None and lag % 16 == 0:
            checkpoint()
        cross = (centred[:-lag].T @ centred[lag:] / (len(t) - lag)
                 / np.sqrt(variance[:, None] * variance[None, :]))
        elapsed = t[lag:] - t[:-lag]
        lag_records.append({"lag_samples": lag, "median_lag_s": float(np.median(elapsed)),
                            "lag_s_p10_p90": np.quantile(elapsed, [.1, .9]).tolist(),
                            "correlation": np.diag(cross).tolist(),
                            "directed_cross_correlation": cross.tolist(),
                            "paired_samples": len(t) - lag})
    return lag_records


def _dependence_support(records, cadence):
    """Screen every supported lag, including delayed/directed joint dependence."""
    significant = []
    thresholds = []
    tested_pairs = (len(records) * np.asarray(records[0].get("directed_cross_correlation", [records[0]["correlation"]])).size
                    if records else 1)
    critical = max(4.0, math.sqrt(2 * math.log(2 * tested_pairs / .01)))
    for index, record in enumerate(records):
        # A conservative multiple-lag/channel screen, not an iid-frame CI.
        paired = np.asarray(record.get("pair_counts", record["paired_samples"]), dtype=float)
        threshold = np.maximum(.1, critical / np.sqrt(np.maximum(1, paired)))
        thresholds.append(float(np.max(threshold)))
        matrix = np.asarray(record.get("directed_cross_correlation", [record["correlation"]]))
        if np.any(np.abs(matrix) > threshold):
            significant.append(index)
    last = significant[-1] if significant else -1
    unresolved = bool(last >= len(records) - 2) if records else True
    tail = min(len(records) - 1, max(1, last + 2))
    decorrelation = records[tail]["lag_s_p10_p90"][1] if records else cadence
    latest_peak = records[last]["lag_s_p10_p90"][1] if last >= 0 else 0.0
    return {"resolved_decorrelation_s": float(decorrelation),
            "latest_significant_lag_s": float(latest_peak),
            "significant_lag_samples": [records[i]["lag_samples"] for i in significant],
            "screen_thresholds": thresholds, "unresolved_at_supported_boundary": unresolved,
            "duration_lower_bound_s": max(2 * decorrelation, 4 * latest_peak),
            "multiple_lag_channel_screen_factor": critical, "tested_directed_lag_pairs": tested_pairs,
            "scope": "all supported marginal and directed cross-channel lags; not a calibrated hypothesis test"}


def _diagnostics(t, values, fit, cfg, covariance, flagged, checkpoint):
    residuals = fit["residuals"]
    n, d = residuals.shape
    dt = np.diff(t)
    cadence = float(np.median(dt))
    variance = np.mean((residuals - np.mean(residuals, axis=0))**2, axis=0)
    failures = list(flagged)
    if np.any(variance <= np.finfo(float).eps**2 * np.maximum(1.0, np.max(np.abs(values), axis=0))**2):
        failures.append("unresolved_or_zero_residual_variance")
        return {"failures": failures, "n": n, "span_s": float(t[-1] - t[0]),
                "median_cadence_s": cadence, "residual_variance": variance.tolist()}, None
    # Precision normalization is only admitted from credible, same-estimator
    # covariance, never optical widths. Resampling retains original residuals.
    normalized = residuals / np.sqrt(np.diagonal(covariance, axis1=1, axis2=2)) if covariance is not None else residuals.copy()
    normalized -= np.mean(normalized, axis=0)
    acf = _acf(normalized, t, cfg["max_acf_lags"], checkpoint)
    support = _dependence_support(acf, cadence)
    threshold = max(support["screen_thresholds"], default=1.0)
    decorrelation = support["resolved_decorrelation_s"]
    if support["unresolved_at_supported_boundary"]:
        failures.append("correlation_not_resolved_within_observed_lag_range")
    # Do not stop at a first zero: separated peaks also contribute to dependence.
    integrated = []
    for channel in range(d):
        total = 1.0 + 2 * sum(max(0.0, record["correlation"][channel]) for record in acf)
        integrated.append(cadence * total)
    automatic = max(cadence * n**(1 / 3), support["duration_lower_bound_s"], 2 * max(integrated))
    duration = float(cfg["block_duration_s"] or automatic)
    if duration < .75 * automatic:
        failures.append("requested_blocks_shorter_than_resolved_dependence")
    block_labels, block_info = _block_information(t, duration)
    if block_info["effective_blocks"] < cfg["min_effective_blocks"]:
        failures.append("insufficient_effective_temporal_blocks")
    if np.max(dt) > .75 * duration:
        failures.append("sampling_gap_exceeds_supported_block_coverage")
    block_info["required_effective_blocks"] = cfg["min_effective_blocks"]
    block_info["joint_lag_dependence_support"] = support
    # Diagnostics describe accepted data; no jumps, tails or real motion are
    # clipped out of the line, bootstrap, WLS or GLS trajectory.
    parts = np.array_split(np.arange(n), 4)
    quarter_variances = np.asarray([np.var(normalized[part], axis=0, ddof=1) for part in parts])
    variance_ratios = np.max(quarter_variances, axis=0) / np.maximum(np.min(quarter_variances, axis=0), np.finfo(float).tiny)
    if np.max(variance_ratios) > 9:
        failures.append("substantial_unexplained_variance_nonstationarity")
    standardized = normalized / np.sqrt(np.mean(normalized**2, axis=0))
    skewness = np.mean(standardized**3, axis=0)
    if np.max(np.abs(skewness)) > 1.5:
        failures.append("residual_sign_symmetry_not_supported")
    halfway = (t[0] + t[-1]) / 2
    early, late = np.flatnonzero(t < halfway), np.flatnonzero(t >= halfway)
    if len(early) < 8 or len(late) < 8:
        slope_change, slope_change_scaled = None, None
        failures.append("insufficient_time_balanced_samples")
    else:
        first = robust_line(t[early], values[early], cfg["max_fit_pairs"])
        second = robust_line(t[late], values[late], cfg["max_fit_pairs"])
        slope_change = np.asarray(second["slopes"]) - np.asarray(first["slopes"])
        slope_change_scaled = np.abs(slope_change) * (t[-1] - t[0]) / (4 * np.sqrt(variance))
        if np.max(slope_change_scaled) > 4:
            failures.append("substantial_mean_motion_nonstationarity")
    differences = np.diff(residuals, axis=0)
    median_difference = np.median(differences, axis=0)
    difference_scale = 1.4826 * np.median(np.abs(differences - median_difference), axis=0)
    large_steps = np.any(np.abs(differences - median_difference) > np.maximum(8 * difference_scale, 6 * np.sqrt(variance)), axis=1)
    if np.any(large_steps):
        failures.append("unresolved_large_trajectory_step")
    ols_design = np.column_stack([np.ones(n), t - np.mean(t)])
    ols_slopes = np.linalg.lstsq(ols_design, values, rcond=None)[0][1]
    block_sensitivity = []
    for factor in (.75, 1.0, 1.5):
        labels, info = _block_information(t, duration * factor)
        slopes_covariance = _ols_block_covariance(t, residuals, labels, info["effective_blocks"])
        block_sensitivity.append({"block_duration_s": duration * factor, **info,
                                  "ols_block_slope_covariance": slopes_covariance.tolist()})
    return {"failures": sorted(set(failures)), "n": n, "span_s": float(t[-1] - t[0]),
            "median_cadence_s": cadence, "cadence_cv": float(np.std(dt) / np.mean(dt)),
            "max_gap_s": float(np.max(dt)), "irregular_cadence_handling": "fixed_actual_times_and_duration_blocks_no_interpolation",
            "residual_variance": variance.tolist(), "residual_skewness": skewness.tolist(),
            "quarter_variance_ratios": variance_ratios.tolist(), "acf": acf,
            "acf_screen_threshold": threshold, "estimated_integrated_correlation_s": integrated,
            "resolved_decorrelation_s": decorrelation, "automatic_block_duration_s": automatic,
            "block_duration_s": duration, **block_info,
            "half_slope_change": slope_change.tolist() if slope_change is not None else None,
            "half_slope_change_relative_to_residual": slope_change_scaled.tolist() if slope_change_scaled is not None else None,
            "large_step_indices": (np.flatnonzero(large_steps) + 1).tolist(),
            "ols_slopes": ols_slopes.tolist(), "robust_minus_ols": (np.asarray(fit["slopes"]) - ols_slopes).tolist(),
            "block_duration_sensitivity": block_sensitivity,
            "screen_scope": "diagnostic admission checks, not proof of stationarity or calibrated hypothesis tests"}, block_labels


def _ols_block_covariance(t, residuals, labels, effective):
    centred = t - np.mean(t)
    denominator = float(np.sum(centred**2))
    scores = centred[:, None] * residuals / denominator
    sums = np.zeros((int(np.max(labels)) + 1, residuals.shape[1]))
    np.add.at(sums, labels, scores)
    correction = effective / max(effective - 2, 1)
    return sums.T @ sums * correction


def _weighted_fit(t, values, covariance):
    centre, scale = float(np.mean(t)), float(np.std(t))
    u = (t - centre) / scale
    weights = np.linalg.inv(covariance)
    sum0 = np.sum(weights, axis=0)
    sum1 = np.einsum("n,nij->ij", u, weights)
    sum2 = np.einsum("n,nij->ij", u**2, weights)
    normal = np.block([[sum0, sum1], [sum1, sum2]])
    weighted = np.einsum("nij,nj->ni", weights, values)
    rhs = np.concatenate([np.sum(weighted, axis=0), np.sum(u[:, None] * weighted, axis=0)])
    coefficients = np.linalg.solve(normal, rhs)
    d = values.shape[1]
    residuals = values - coefficients[:d] - u[:, None] * coefficients[d:]
    score0 = np.einsum("nij,nj->ni", weights, residuals)
    scores = np.concatenate([score0, u[:, None] * score0], axis=1)
    row_information = np.empty((len(t), 2 * d, 2 * d))
    row_information[:, :d, :d] = weights
    row_information[:, :d, d:] = u[:, None, None] * weights
    row_information[:, d:, :d] = row_information[:, :d, d:]
    row_information[:, d:, d:] = u[:, None, None]**2 * weights
    return coefficients[d:] / scale, residuals, normal, scores, scale, row_information


def _weighted_block_covariance(normal, scores, row_information, labels, dimension, scale, minimum):
    """Actual-design weighted information guard and leverage-corrected CR3.

    Information is not inferred from residual scores: an almost interpolated
    endpoint can have a tiny score while determining the entire weighted fit.
    """
    count = int(np.max(labels)) + 1
    block_information = np.zeros((count, normal.shape[0], normal.shape[1]))
    block_scores = np.zeros((count, normal.shape[0]))
    np.add.at(block_information, labels, row_information)
    np.add.at(block_scores, labels, scores)
    inverse = np.linalg.inv(normal)
    eigenvalues, eigenvectors = np.linalg.eigh(inverse)
    inverse_root = (eigenvectors * np.sqrt(eigenvalues)) @ eigenvectors.T
    block_hat = inverse_root @ block_information @ inverse_root
    maximum_leverage = float(np.max(np.linalg.eigvalsh(block_hat)))
    slope_covariance = inverse[dimension:, dimension:]
    eigenvalues, eigenvectors = np.linalg.eigh(slope_covariance)
    standardizer = (eigenvectors / np.sqrt(eigenvalues)) @ eigenvectors.T
    contributions = (inverse @ block_information @ inverse)[:, dimension:, dimension:]
    normalized = standardizer @ contributions @ standardizer
    # The Kronecker moment bounds concentration in ANY standardized slope
    # direction, not just the coordinate axes or average trace information.
    moment = np.einsum("bij,bkl->ikjl", normalized, normalized).reshape(dimension**2, dimension**2)
    concentration = float(np.max(np.linalg.eigvalsh(moment)))
    effective = 1 / concentration if concentration > 0 else 0.0
    information = {"effective_weighted_slope_blocks": effective,
                   "maximum_weighted_block_leverage": maximum_leverage,
                   "observed_weighted_blocks": count, "required_effective_blocks": minimum,
                   "block_slope_information_fraction": (np.trace(normalized, axis1=1, axis2=2) / dimension).tolist(),
                   "information_basis": "actual weighted design, not residual score magnitudes"}
    if effective < minimum:
        return None, information, "insufficient_effective_weighted_temporal_blocks"
    if maximum_leverage >= .5:
        return None, information, "weighted_block_leverage_too_concentrated"
    # Exact delete-one-block coefficient differences correct fitted-residual
    # shrinkage. No iid-frame or plug-in known-noise CI is substituted.
    deltas = np.linalg.solve(normal - block_information, block_scores[..., None])[..., 0]
    deltas -= np.mean(deltas, axis=0)
    covariance = ((count - 1) / count) * deltas.T @ deltas
    information["leverage_correction"] = "delete_one_time_block_CR3_jackknife"
    return covariance[dimension:, dimension:] / scale**2, information, None


def _comparison_intervals(slopes, covariance, effective):
    # Approximate finite-block t bounds, never iid-frame normal bounds. SciPy is
    # loaded only for explicitly non-QUICK advanced comparisons.
    from scipy.stats import t as student_t
    critical = float(student_t.ppf(.975, max(1, math.floor(effective) - 2)))
    radius = critical * np.sqrt(np.maximum(0, np.diag(covariance)))
    return np.column_stack([slopes - radius, slopes + radius]).tolist()


def _wls(t, values, covariance, covariance_reason, channels, diagnostics, labels, fit):
    if covariance is None:
        return _result("unavailable", covariance_reason,
                       prerequisites=["credible same-estimator SPD per-row X/Y centroid covariance with source and assumptions"])
    try:
        slopes, residuals, normal, scores, scale, row_information = _weighted_fit(t, values, covariance)
    except np.linalg.LinAlgError:
        return _result("unavailable", "singular_weighted_design")
    if np.linalg.cond(normal) > 1e10:
        return _result("unavailable", "ill_conditioned_weighted_design")
    out = _result("available", "conditional_covariance_weighted_comparison", channel_names=list(channels),
                  slopes=slopes.tolist(), robust_difference=(slopes - fit["slopes"]).tolist(),
                  weighting="full_per_row_centroid_covariance_not_profile_width_or_star_count",
                  covariance_sources=covariance_reason, design_condition_number=float(np.linalg.cond(normal)),
                  nominal_weight_ratio=float(np.max(np.linalg.eigvalsh(covariance)) / np.min(np.linalg.eigvalsh(covariance))),
                  residual_rms=np.sqrt(np.mean(residuals**2, axis=0)).tolist(),
                  covariance=_result("unavailable", "temporal_model_adequacy_not_established"))
    if labels is not None:
        cov, information, failure = _weighted_block_covariance(
            normal, scores, row_information, labels, values.shape[1], scale,
            diagnostics.get("required_effective_blocks", 8.0))
        out["weighted_information"] = information
        if failure:
            out["covariance"] = _result("unavailable", failure, weighted_information=information)
        elif not diagnostics.get("failures"):
            out["covariance"] = _result("available", "joint_temporal_block_sandwich",
                                         slope_covariance=cov.tolist(),
                                         ci95=_comparison_intervals(slopes, cov, information["effective_weighted_slope_blocks"]),
                                         effective_blocks=information["effective_weighted_slope_blocks"],
                                         weighted_information=information,
                                         block_duration_s=diagnostics["block_duration_s"])
    return out


def _ou_whiten(t, values, design, stationary, tau, measurement=None, checkpoint=None):
    """O(N) innovation transform of an OU shared process plus known row noise.

    The same Kalman transformation is applied to observations and the complete
    design, so this is GLS, not subtracting a fitted trajectory from the data.
    """
    n, d = values.shape
    if measurement is None:
        factors = np.exp(-np.diff(t) / tau)
        variance = -np.expm1(-2 * np.diff(t) / tau)
        lower = np.linalg.cholesky(stationary)
        transformed_values = np.empty_like(values)
        transformed_design = np.empty_like(design)
        transformed_values[0] = np.linalg.solve(lower, values[0])
        transformed_design[0] = np.linalg.solve(lower, design[0])
        transformed_values[1:] = np.linalg.solve(lower, ((values[1:] - factors[:, None] * values[:-1]) / np.sqrt(variance)[:, None]).T).T
        raw_design = (design[1:] - factors[:, None, None] * design[:-1]) / np.sqrt(variance)[:, None, None]
        transformed_design[1:] = np.linalg.solve(lower, raw_design.transpose(1, 0, 2).reshape(d, -1)).reshape(d, n - 1, -1).transpose(1, 0, 2)
        logdet = n * 2 * np.sum(np.log(np.diag(lower))) + d * np.sum(np.log(variance))
        return transformed_values, transformed_design, float(logdet)
    transformed_values, transformed_design = np.empty_like(values), np.empty_like(design)
    prediction_y = np.zeros(d)
    prediction_design = np.zeros_like(design[0])
    prediction_covariance = stationary.copy()
    logdet = 0.0
    identity = np.eye(d)
    for i in range(n):
        if checkpoint is not None and i % 256 == 0:
            checkpoint()
        innovation_covariance = prediction_covariance + measurement[i]
        lower = np.linalg.cholesky(innovation_covariance)
        innovation_y = values[i] - prediction_y
        innovation_design = design[i] - prediction_design
        transformed_values[i] = np.linalg.solve(lower, innovation_y)
        transformed_design[i] = np.linalg.solve(lower, innovation_design)
        logdet += 2 * np.sum(np.log(np.diag(lower)))
        gain = np.linalg.solve(innovation_covariance, prediction_covariance.T).T
        filtered_y = prediction_y + gain @ innovation_y
        filtered_design = prediction_design + gain @ innovation_design
        # Joseph form preserves symmetry/positive definiteness without inventing
        # a diagonal covariance floor.
        remainder = identity - gain
        filtered_covariance = remainder @ prediction_covariance @ remainder.T + gain @ measurement[i] @ gain.T
        if i + 1 < n:
            decay = math.exp(-(t[i + 1] - t[i]) / tau)
            prediction_y = decay * filtered_y
            prediction_design = decay * filtered_design
            prediction_covariance = decay**2 * filtered_covariance + (-math.expm1(-2 * (t[i + 1] - t[i]) / tau)) * stationary
    return transformed_values, transformed_design, float(logdet)


def _gls(t, values, covariance, channels, diagnostics, labels, fit, cfg, checkpoint):
    if diagnostics.get("failures") or labels is None:
        return _result("unavailable", "temporal_model_adequacy_not_established")
    from scipy.optimize import minimize_scalar
    n, d = values.shape
    channel_scale = np.std(fit["residuals"], axis=0, ddof=2)
    # Pixels and radians cannot be compared by a raw covariance condition
    # number. Fit dimensionless channels, then restore all reported units.
    unit_outer = channel_scale[:, None] * channel_scale[None, :]
    values = values / channel_scale
    residuals = fit["residuals"] / channel_scale
    if covariance is not None:
        covariance = covariance / unit_outer
    stationary = np.atleast_2d(np.cov(residuals, rowvar=False, ddof=2))
    if covariance is not None:
        stationary -= np.mean(covariance, axis=0)
    eigenvalues = np.linalg.eigvalsh(stationary)
    if eigenvalues[0] <= 0 or eigenvalues[-1] / eigenvalues[0] > 1e8:
        return _result("unavailable", "shared_temporal_covariance_not_identifiable_above_measurement_noise")
    centre, scale = float(np.mean(t)), float(np.std(t))
    u = (t - centre) / scale
    design = np.zeros((n, d, 2 * d))
    design[:, :, :d] = np.eye(d)
    design[:, :, d:] = u[:, None, None] * np.eye(d)
    # Covariance calibration is bounded, representative across the whole run;
    # actual elapsed times/known row variances are retained, including gaps.
    chosen = np.unique(np.linspace(0, n - 1, min(n, cfg["gls_calibration_max_samples"])).round().astype(int))
    ct, cr, cd = t[chosen], residuals[chosen], design[chosen]
    cm = covariance[chosen] if covariance is not None else None
    lower, upper = float(np.median(np.diff(t)) / 4), float((t[-1] - t[0]) / 10)
    if upper <= lower * 2:
        return _result("unavailable", "insufficient_duration_to_identify_temporal_covariance")
    evaluations = 0

    def objective(log_tau):
        nonlocal evaluations
        evaluations += 1
        if checkpoint is not None:
            checkpoint()
        try:
            transformed, _, logdet = _ou_whiten(ct, cr, cd, stationary, math.exp(log_tau), cm)
            return .5 * (logdet + float(np.sum(transformed**2)))
        except (np.linalg.LinAlgError, FloatingPointError, ValueError):
            return float("inf")

    optimization = minimize_scalar(objective, bounds=(math.log(lower), math.log(upper)),
                                   method="bounded", options={"maxiter": cfg["gls_max_evaluations"], "xatol": .02})
    if not optimization.success or not math.isfinite(optimization.fun):
        return _result("unavailable", "temporal_covariance_fit_not_converged", calibration_evaluations=evaluations)
    tau = math.exp(float(optimization.x))
    if tau < lower * 1.5 or tau > upper / 1.5:
        return _result("unavailable", "temporal_correlation_time_not_identifiable_inside_supported_domain",
                       fitted_tau_s=tau, tau_domain_s=[lower, upper], calibration_evaluations=evaluations)
    # A flat profile on either side does not justify a precise plug-in model.
    profile = [objective(math.log(tau) - .4), float(optimization.fun), objective(math.log(tau) + .4)]
    if max(profile[0] - profile[1], profile[2] - profile[1]) < .5:
        return _result("unavailable", "temporal_covariance_profile_too_flat", fitted_tau_s=tau,
                       profile_negative_log_likelihood=profile, calibration_evaluations=evaluations)
    try:
        transformed, transformed_design, _ = _ou_whiten(t, values, design, stationary, tau, covariance, checkpoint)
        flat_design = transformed_design.reshape(n * d, 2 * d)
        coefficients = np.linalg.lstsq(flat_design, transformed.reshape(-1), rcond=None)[0]
        innovations = transformed - np.einsum("ndp,p->nd", transformed_design, coefficients)
    except np.linalg.LinAlgError:
        return _result("unavailable", "singular_generalized_least_squares_design")
    normal = flat_design.T @ flat_design
    if np.linalg.cond(normal) > 1e10:
        return _result("unavailable", "ill_conditioned_generalized_least_squares_design")
    innovations_centre = innovations - np.mean(innovations, axis=0)
    ivar = np.mean(innovations_centre**2, axis=0)
    if not np.isfinite(ivar).all() or np.any(ivar <= np.finfo(float).tiny):
        return _result("unavailable", "unresolved_or_nonfinite_innovation_variance")
    standardized = innovations_centre / np.sqrt(ivar)
    lag_diagnostics = _acf(innovations, t, min(8, cfg["max_acf_lags"]), checkpoint)
    threshold = max(.15, 4 / math.sqrt(n))
    innovation_failures = []
    if max(np.max(np.abs(record["directed_cross_correlation"])) for record in lag_diagnostics) > threshold:
        innovation_failures.append("innovation_temporal_correlation_remains")
    quarters = np.asarray([np.var(standardized[part], axis=0) for part in np.array_split(np.arange(n), 4)])
    if np.max(np.max(quarters, axis=0) / np.maximum(np.min(quarters, axis=0), np.finfo(float).tiny)) > 4:
        innovation_failures.append("innovation_variance_nonstationarity")
    skewness, kurtosis = np.mean(standardized**3, axis=0), np.mean(standardized**4, axis=0)
    if np.max(np.abs(skewness)) > 1 or np.max(kurtosis) > 6:
        innovation_failures.append("gaussian_innovation_shape_not_supported")
    slopes = coefficients[d:] / scale * channel_scale
    score = np.einsum("ndp,nd->np", transformed_design, innovations)
    row_information = np.einsum("ndp,ndq->npq", transformed_design, transformed_design)
    cov, weighted_information, covariance_failure = _weighted_block_covariance(
        normal, score, row_information, labels, d, scale, cfg["min_effective_blocks"])
    if cov is not None:
        cov *= unit_outer
    out = _result("unavailable" if innovation_failures else "available",
                  ";".join(innovation_failures) if innovation_failures else "conditional_fitted_ou_covariance_comparison",
                  channel_names=list(channels), slopes=slopes.tolist(),
                  robust_difference=(slopes - fit["slopes"]).tolist(),
                  model="continuous_time_vector_OU_shared_motion_plus_credible_row_covariance" if covariance is not None else "continuous_time_vector_OU_total_residual",
                  covariance_model={"tau_s": tau, "stationary_covariance": (stationary * unit_outer).tolist(),
                                    "dimensionless_channel_scale": channel_scale.tolist(),
                                    "tau_domain_s": [lower, upper], "calibration_samples": len(chosen),
                                    "calibration_evaluations": evaluations, "calibration_indices": chosen.tolist(),
                                    "profile_log_tau_offsets": [-.4, 0, .4],
                                    "profile_negative_log_likelihood": profile,
                                    "parameter_status": "estimated_from_this_run_not_independently_validated"},
                  innovations={"acf": lag_diagnostics, "screen_threshold": threshold,
                               "variance": ivar.tolist(), "skewness": skewness.tolist(), "kurtosis": kurtosis.tolist(),
                               "failed_diagnostics": innovation_failures},
                  covariance=_result("unavailable", "innovation_covariance_model_not_supported"),
                  weighted_information=weighted_information,
                  memory_complexity="O(N*D**2), no dense N-by-N temporal covariance",
                  applicability="Local stationary short-memory motion; not a mechanical or atmospheric decomposition.")
    if covariance_failure:
        out["covariance"] = _result("unavailable", covariance_failure, weighted_information=weighted_information)
    elif not innovation_failures:
        out["covariance"] = _result("available", "joint_temporal_block_sandwich_not_plugin_white_noise_precision",
                                     slope_covariance=cov.tolist(),
                                     ci95=_comparison_intervals(slopes, cov, weighted_information["effective_weighted_slope_blocks"]),
                                     block_duration_s=diagnostics["block_duration_s"],
                                     effective_blocks=weighted_information["effective_weighted_slope_blocks"],
                                     parameter_uncertainty="block-sandwich sensitivity; not a complete covariance-parameter posterior")
    return out


def _draw_group(t, values, channels, cfg, references):
    digest = hashlib.sha256()
    digest.update(np.asarray(t, dtype="<f8").tobytes())
    digest.update(np.asarray(values, dtype="<f8").tobytes())
    digest.update(json.dumps({"channels": list(channels), "parameters": cfg, "rows": references},
                             sort_keys=True, separators=(",", ":"), default=str).encode())
    return digest.hexdigest()


def _statistical_result(draws, fit, cfg, diagnostics, references, group, rng_seed,
                        cross_trajectory="independent_unless_same_draw_group"):
    count = len(draws)
    correction = math.sqrt(diagnostics["effective_blocks"] / (diagnostics["effective_blocks"] - 2))
    return _result("available", "admitted_joint_short_memory_temporal_block_model",
                   channel_names=list(fit["channel_names"]), estimate=fit["slopes"], slope_draws=draws.tolist(),
                   slope_covariance=np.atleast_2d(np.cov(draws, rowvar=False, ddof=1)).tolist(),
                   ci95=np.quantile(draws, [.025, .975], axis=0).T.tolist(),
                   method="joint_time_block_wild_bootstrap", estimator=fit["estimator"],
                   max_fit_pairs=cfg["max_fit_pairs"], pair_count_per_fit=fit["pair_count"],
                   block_duration_s=diagnostics["block_duration_s"], effective_blocks=diagnostics["effective_blocks"],
                   observed_blocks=diagnostics["observed_blocks"], bootstrap_replicates=count,
                   seed=cfg["seed"], derived_rng_seed=rng_seed, draw_group=group,
                   draw_indices=list(range(count)), accepted_indices=[r["index"] for r in references],
                   accepted_rows=references, resampling_unit="joint_temporal_block",
                   cross_trajectory_draws=cross_trajectory,
                   irregular_cadence_handling="fixed_actual_times_random_origin_duration_blocks",
                   finite_block_scale_correction=correction,
                   interval_scope="marginal_95_percent_not_simultaneous_field_or_both_axis_guarantee",
                   assumptions=["approximately sign-symmetric short-memory residuals",
                                "local linear mean model and sufficient leverage-effective time blocks",
                                "observed variance pattern conditional on the accepted fixed-time design"],
                   statistical_systematic_separation=True)


def _annotate_comparisons(out):
    # Expose disagreement, never select the model with the tightest interval.
    slope_covariance = np.asarray(out["statistical"]["slope_covariance"])
    for name in ("wls", "gls"):
        comparison = out[name]
        if comparison.get("covariance", {}).get("status") == "available":
            model_covariance = np.asarray(comparison["covariance"]["slope_covariance"])
            ratio = np.sqrt(np.maximum(np.diag(model_covariance), 0) / np.maximum(np.diag(slope_covariance), np.finfo(float).tiny))
            comparison["block_se_over_robust_bootstrap_se"] = ratio.tolist()
            comparison["method_disagreement_standardized"] = (np.abs(np.asarray(comparison["slopes"]) - out["fit"]["slopes"]) / np.sqrt(np.maximum(np.diag(model_covariance + slope_covariance), np.finfo(float).tiny))).tolist()
            if name == "gls" and np.min(ratio) < .25:
                comparison["covariance"] = _result("unavailable", "claimed_gls_precision_not_supported_by_robust_block_sensitivity",
                                                   block_se_over_robust_bootstrap_se=ratio.tolist())


def estimate_motion(samples, settings, channels=("x", "y"), checkpoint=None):
    """Estimate joint slope uncertainty without changing any accepted trajectory.

    ``checkpoint`` is a no-argument budget/cancellation callback. QUICK returns
    not_requested before fitting/importing SciPy. Settings may contain the
    documented ``uncertainty`` mapping; all actual parameters/row refs are saved.
    Credible row covariance requires explicit covariance, credibility, source
    and assumptions referring to the actual x/y estimator in that same row.
    """
    cfg = _parameters(settings)
    channels = tuple(channels)
    if not channels or len(set(channels)) != len(channels) or not all(isinstance(c, str) and c for c in channels):
        raise ValueError("channels must be distinct nonempty field names")
    unavailable = _result("not_requested" if cfg["mode"] == "QUICK" else "unavailable",
                          "QUICK_omits_formal_uncertainty" if cfg["mode"] == "QUICK" else "insufficient_accepted_samples")
    out = _result(unavailable["status"], unavailable["reason"], statistical=dict(unavailable),
                  wls=dict(unavailable), gls=dict(unavailable), parameters=cfg,
                  accepted_indices=[], accepted_rows=[], excluded_rows=[], diagnostics={},
                  systematics={"status": "unavailable", "reason": "not_included_in_statistical_covariance",
                               "components": ["centroid_method", "source_identity", "registration", "plate_scale", "coordinate_orientation"],
                               "supplied_evidence": settings.get("systematics", {}),
                               "scope": "No invented Gaussian systematic allowances or automatic quadrature combination."})
    if cfg["mode"] == "QUICK":
        return out
    if checkpoint is not None:
        checkpoint()
    accepted, rejected = _accepted(list(samples), channels, checkpoint)
    references = [{"index": index, "path": str(row["path"]) if row.get("path") is not None else None,
                   "frame_index": row.get("frame_index"), "selected_index": row.get("selected_index"),
                   "time": float(row["time"])} for index, row in accepted]
    out.update(accepted_indices=[index for index, _ in accepted], accepted_rows=references, excluded_rows=rejected)
    if len(accepted) < 2:
        out["diagnostics"] = {"n": len(accepted), "required_samples": cfg["min_samples"]}
        return out
    absolute_t = np.asarray([row["time"] for _, row in accepted], dtype=np.float64)
    if not math.isfinite(float(absolute_t[-1]) - float(absolute_t[0])):
        reason = "accepted_time_span_exceeds_finite_numerical_range"
        out.update(status="unavailable", reason=reason)
        out.update({name: _result("unavailable", reason) for name in ("statistical", "wls", "gls")})
        return out
    t = absolute_t - absolute_t[0]
    if np.any(np.diff(t) <= 0):
        reason = "duplicate_or_nonincreasing_accepted_timestamps"
        out.update(status="unavailable", reason=reason)
        out.update({name: _result("unavailable", reason) for name in ("statistical", "wls", "gls")})
        return out
    values = np.asarray([[row[c] for c in channels] for _, row in accepted], dtype=np.float64)
    try:
        fit = robust_line(t, values, cfg["max_fit_pairs"])
    except ValueError as error:
        reason = f"motion_fit_numerically_unavailable: {error}"
        out.update(status="unavailable", reason=reason)
        out.update({name: _result("unavailable", reason) for name in ("statistical", "wls", "gls")})
        return out
    out["fit"] = {"channel_names": list(channels), "slopes": fit["slopes"],
                  "intercepts": fit["intercepts"], "time_origin": float(absolute_t[0]),
                  "estimator": fit["estimator"], "pair_count": fit["pair_count"]}
    if len(accepted) < cfg["min_samples"]:
        out["diagnostics"] = {"n": len(accepted), "required_samples": cfg["min_samples"],
                              "failures": ["insufficient_accepted_samples"]}
        out["statistical"].update(channel_names=list(channels), estimate=fit["slopes"])
        return out
    covariance, covariance_reason = _row_covariances(accepted, channels)
    flagged = ["accepted_trajectory_contains_flagged_shift_or_regime"] if any(
        row.get("local_shift_flag") is True or row.get("jump_flag") is True or row.get("motion_regime_changed") is True
        for _, row in accepted) else []
    diagnostics, labels = _diagnostics(t, values, fit, cfg, covariance, flagged, checkpoint)
    out["diagnostics"] = diagnostics
    try:
        out["wls"] = _wls(t, values, covariance, covariance_reason, channels, diagnostics, labels, fit)
    except ImportError:
        out["wls"] = _result("unavailable", "SciPy_required_for_finite_block_t_intervals")
    try:
        out["gls"] = _gls(t, values, covariance, channels, diagnostics, labels, fit, cfg, checkpoint)
    except ImportError:
        out["gls"] = _result("unavailable", "SciPy_required_for_temporal_covariance_fitting")
    failures = list(diagnostics["failures"])
    if cfg["bootstrap_replicates"] < 100:
        failures.append("at_least_100_joint_draws_required_for_95_percent_intervals")
    if failures:
        reason = ";".join(failures)
        out.update(status="unavailable", reason=reason, statistical=_result("unavailable", reason,
                   channel_names=list(channels), estimate=fit["slopes"]))
        return out
    group_cfg = dict(cfg, resolved_block_duration_s=diagnostics["block_duration_s"])
    group = _draw_group(absolute_t, values, channels, group_cfg, references)
    rng_seed = int(group[:16], 16) ^ cfg["seed"]
    rng = np.random.default_rng(rng_seed)
    count, dimension = cfg["bootstrap_replicates"], len(channels)
    draws = np.empty((count, dimension))
    duration = diagnostics["block_duration_s"]
    fitted_values = values - fit["residuals"]
    residuals = fit["residuals"] - np.mean(fit["residuals"], axis=0)
    finite_block_correction = math.sqrt(diagnostics["effective_blocks"] / (diagnostics["effective_blocks"] - 2))
    for b in range(count):
        if checkpoint is not None:
            checkpoint()
        # Randomize block origin to avoid a privileged camera/window boundary.
        # A joint Rademacher multiplier retains the observed residual magnitude
        # at every actual timestamp, including unequal precision and all axes.
        offset = rng.uniform(0, duration)
        block_ids = np.floor((t + offset) / duration).astype(np.int64)
        multipliers = rng.choice(np.array([-1.0, 1.0]), size=int(block_ids[-1]) + 1)[block_ids]
        realization = fitted_values + residuals * (finite_block_correction * multipliers[:, None])
        draws[b] = robust_line(t, realization, cfg["max_fit_pairs"])["slopes"]
    statistical = _statistical_result(draws, out["fit"], cfg, diagnostics, references, group, rng_seed)
    out.update(status="available", reason=statistical["reason"], statistical=statistical)
    _annotate_comparisons(out)
    return out


def _family_lag_screen(prepared, cfg, checkpoint):
    """Bounded directed cross-series screening, with exact lag offsets retained."""
    canonical, covering = [], {}
    # A window reusing the same coordinates is covered by its longest observed
    # trajectory, not a new independent source or a shorter covariance clock.
    for key in sorted(prepared, key=lambda k: len(prepared[k]["times"]), reverse=True):
        item = prepared[key]
        parent_key = None
        for candidate in canonical:
            parent = prepared[candidate]
            indices = np.searchsorted(parent["times"], item["times"])
            if (not np.any(indices >= len(parent["times"]))
                    and np.array_equal(parent["times"][indices], item["times"])
                    and np.array_equal(parent["data"][indices], item["data"])):
                parent_key = candidate
                break
        if parent_key is None:
            canonical.append(key)
            parent_key = key
        covering[key] = parent_key
    dimension = 2 * len(canonical)
    product_budget = cfg["family_correlation_max_products_per_lag"]
    maximum_rows = min(512, product_budget // dimension**2)
    if maximum_rows < 128:
        return _result("unavailable", "joint_family_cross_lag_screen_exceeds_explicit_product_budget",
                       canonical_members=canonical, products_per_lag_budget=product_budget,
                       minimum_products_per_lag=128 * dimension**2)
    times = np.unique(np.concatenate([prepared[key]["times"] for key in canonical]))
    matrix = np.full((len(times), dimension), np.nan)
    for i, key in enumerate(canonical):
        item = prepared[key]
        positions = np.searchsorted(times, item["times"])
        residuals = item["residuals"]
        matrix[positions, 2*i:2*i+2] = residuals / np.std(residuals, axis=0)
    records = []
    for lag in range(1, min(cfg["max_acf_lags"], len(times) // 8) + 1):
        if checkpoint is not None:
            checkpoint()
        count = min(len(times) - lag, maximum_rows)
        # Sampling rows AFTER choosing the lag keeps a sharp delayed covariance
        # at that exact lag; decimating the time series would alias it away.
        indices = np.unique(np.linspace(0, len(times) - lag - 1, count).round().astype(int))
        early, late = matrix[indices], matrix[indices + lag]
        valid_early, valid_late = np.isfinite(early), np.isfinite(late)
        pair_counts = valid_early.astype(float).T @ valid_late.astype(float)
        if np.min(pair_counts) < 64:
            return _result("unavailable", "insufficient_overlap_for_directed_cross_series_lag_screen",
                           canonical_members=canonical, covering_members=covering,
                           unsupported_lag_samples=lag, minimum_paired_observations=float(np.min(pair_counts)))
        cross = np.nan_to_num(early).T @ np.nan_to_num(late) / pair_counts
        elapsed = times[indices + lag] - times[indices]
        records.append({"lag_samples": lag, "median_lag_s": float(np.median(elapsed)),
                        "lag_s_p10_p90": np.quantile(elapsed, [.1, .9]).tolist(),
                        "correlation": np.diag(cross).tolist(), "directed_cross_correlation": cross.tolist(),
                        "paired_samples": int(np.min(pair_counts)), "pair_counts": pair_counts.astype(int).tolist()})
    support = _dependence_support(records, float(np.median(np.diff(times))))
    return _result("unavailable" if support["unresolved_at_supported_boundary"] else "available",
                   "joint_cross_series_dependence_unresolved_at_supported_lag_boundary"
                   if support["unresolved_at_supported_boundary"] else "directed_joint_family_lags_screened",
                   canonical_members=canonical, covering_members=covering, channel_names=[
                       f"{key}:{channel}" for key in canonical for channel in ("x", "y")],
                   lag_records=records, dependence_support=support,
                   products_per_lag_budget=product_budget, maximum_sampled_rows_per_lag=maximum_rows,
                   sampling_scope="actual fixed lag offsets; bounded representative products, no temporal interpolation")


def estimate_motion_family(samples_by_key, settings, checkpoint=None):
    """Joint same-capture primary/star/window X/Y ensembles on actual rows.

    The caller owns primary/window/source selection and supplies one capture's
    coordinate trajectories. Overlapping timestamps must name the same frame.
    One time-block multiplier is shared by all observed coordinates and windows,
    including partial membership. No star count is a precision multiplier.
    Missing/unstable/short members remain explicitly unavailable; they cannot be
    silently dropped from a requested worst-star/window confidence guarantee.
    """
    if (not isinstance(samples_by_key, Mapping) or not samples_by_key
            or not all(isinstance(key, str) and key for key in samples_by_key)):
        raise ValueError("motion family requires a nonempty mapping of named row sequences")
    cfg = _parameters(settings)
    rows_by_key = {key: list(rows) for key, rows in samples_by_key.items()}
    base_settings = dict(settings, bootstrap_replicates=0)
    members = {key: estimate_motion(rows, base_settings, checkpoint=checkpoint)
               for key, rows in rows_by_key.items()}
    for member in members.values():
        member["parameters"] = dict(cfg)
        failures = member.get("diagnostics", {}).get("failures")
        if failures and cfg["bootstrap_replicates"] >= 100:
            # The internal no-bootstrap diagnostic pass is not a missing user
            # prerequisite: report only the actual scientific admission failures.
            reason = ";".join(failures)
            member.update(status="unavailable", reason=reason)
            member["statistical"]["reason"] = reason
    family = _result("unavailable", "complete_joint_family_prerequisites_not_met",
                     members=members, requested_members=list(samples_by_key), available_members=[],
                     unavailable_members=list(samples_by_key), complete=False,
                     draw_group=None, draw_indices=[], total_bootstrap_line_fits=0,
                     parameters=cfg, scope="same_capture_actual_frame_shared_temporal_blocks",
                     memory_complexity="O(total member rows + replicates * member channels); no N-by-N matrix")
    if cfg["mode"] == "QUICK":
        family.update(status="not_requested", reason="QUICK_omits_formal_uncertainty")
        return family
    if cfg["bootstrap_replicates"] < 100:
        family["reason"] = "at_least_100_joint_draws_required_for_95_percent_intervals"
        return family
    eligible = {key: member for key, member in members.items()
                if member.get("fit") and not member["diagnostics"].get("failures")
                and member["diagnostics"].get("effective_blocks", 0) >= cfg["min_effective_blocks"]}
    if not eligible:
        return family
    duration = max(member["diagnostics"]["block_duration_s"] for member in eligible.values())
    prepared, frame_identity = {}, {}
    identity_error = None
    for key, member in eligible.items():
        references = member["accepted_rows"]
        times = np.asarray([r["time"] for r in references])
        data = np.asarray([[rows_by_key[key][r["index"]][c] for c in ("x", "y")] for r in references], dtype=float)
        relative = times - times[0]
        _, information = _block_information(relative, duration)
        if information["effective_blocks"] < cfg["min_effective_blocks"]:
            reason = "insufficient_effective_blocks_at_joint_family_dependence_duration"
            member.update(status="unavailable", reason=reason, statistical=_result("unavailable", reason))
            continue
        for reference in references:
            identity = (reference["path"], reference["frame_index"])
            if identity == (None, None):
                identity_error = "same_frame_identity_evidence_required_for_joint_family"
                break
            previous = frame_identity.get(reference["time"])
            if previous is not None and any(a is not None and b is not None and a != b
                                            for a, b in zip(previous, identity)):
                identity_error = "overlapping_member_timestamps_have_inconsistent_frame_identity"
                break
            frame_identity[reference["time"]] = (tuple(a if a is not None else b for a, b in zip(previous, identity))
                                                 if previous is not None else identity)
        fit = member["fit"]
        fitted = np.asarray(fit["intercepts"]) + relative[:, None] * np.asarray(fit["slopes"])
        residuals = data - fitted
        residuals -= np.mean(residuals, axis=0)
        member["diagnostics"].update(joint_family_block_duration_s=duration,
                                     joint_family_block_information=information)
        prepared[key] = {"times": times, "relative": relative, "data": data, "fitted": fitted,
                         "residuals": residuals, "information": information,
                         "correction": math.sqrt(information["effective_blocks"] / (information["effective_blocks"] - 2))}
    if identity_error:
        for member in members.values():
            member.update(status="unavailable", reason=identity_error, statistical=_result("unavailable", identity_error))
        family["reason"] = identity_error
        return family
    if not prepared:
        return family
    origin = min(item["times"][0] for item in prepared.values())
    if not math.isfinite(float(max(item["times"][-1] for item in prepared.values())) - float(origin)):
        family["reason"] = "joint_family_time_span_exceeds_finite_numerical_range"
        for member in members.values():
            reason = family["reason"]
            member.update(status="unavailable", reason=reason, statistical=_result("unavailable", reason))
        return family
    lag_screen = _family_lag_screen(prepared, cfg, checkpoint)
    family["joint_lag_screen"] = lag_screen
    if lag_screen["status"] != "available":
        reason = lag_screen["reason"]
        for member in members.values():
            member.update(status="unavailable", reason=reason, statistical=_result("unavailable", reason))
        family["reason"] = reason
        return family
    duration = max(duration, lag_screen["dependence_support"]["duration_lower_bound_s"])
    family["block_duration_s"] = duration
    for key in list(prepared):
        item = prepared[key]
        _, information = _block_information(item["relative"], duration)
        member = members[key]
        if information["effective_blocks"] < cfg["min_effective_blocks"]:
            reason = "insufficient_effective_blocks_at_joint_cross_series_dependence_duration"
            member.update(status="unavailable", reason=reason, statistical=_result("unavailable", reason))
            del prepared[key]
            continue
        item["information"] = information
        item["correction"] = math.sqrt(information["effective_blocks"] / (information["effective_blocks"] - 2))
        member["diagnostics"].update(joint_family_block_duration_s=duration,
                                     joint_family_block_information=information,
                                     joint_family_lag_dependence_support=lag_screen["dependence_support"])
    if not prepared:
        family["reason"] = "insufficient_effective_blocks_at_joint_cross_series_dependence_duration"
        return family
    digest = hashlib.sha256(json.dumps(sorted(samples_by_key)).encode())
    for key in sorted(prepared):
        item = prepared[key]
        digest.update(key.encode())
        digest.update(_draw_group(item["times"], item["data"], ("x", "y"),
                                  dict(cfg, resolved_family_block_duration_s=duration),
                                  members[key]["accepted_rows"]).encode())
    group = digest.hexdigest()
    rng_seed = int(group[:16], 16) ^ cfg["seed"]
    rng = np.random.default_rng(rng_seed)
    count = cfg["bootstrap_replicates"]
    draws = {key: np.empty((count, 2)) for key in prepared}
    keys = list(prepared)
    for b in range(count):
        if checkpoint is not None:
            checkpoint()
        offset = rng.uniform(0, duration)
        ids = [np.floor((prepared[key]["times"] - origin + offset) / duration).astype(np.int64) for key in keys]
        # Only observed blocks allocate storage; long unobserved gaps do not
        # create a huge array of imaginary frames or independent information.
        unique, inverse = np.unique(np.concatenate(ids), return_inverse=True)
        signs = rng.choice(np.array([-1.0, 1.0]), size=len(unique))
        position = 0
        for key, block_ids in zip(keys, ids):
            if checkpoint is not None:
                checkpoint()
            item = prepared[key]
            multipliers = signs[inverse[position:position + len(block_ids)]]
            position += len(block_ids)
            realization = item["fitted"] + item["residuals"] * (item["correction"] * multipliers[:, None])
            draws[key][b] = robust_line(item["relative"], realization, cfg["max_fit_pairs"])["slopes"]
    for key, item in prepared.items():
        member = members[key]
        draw_diagnostics = dict(member["diagnostics"], block_duration_s=duration, **item["information"])
        statistical = _statistical_result(draws[key], member["fit"], cfg, draw_diagnostics,
                                           member["accepted_rows"], group, rng_seed,
                                           cross_trajectory="same_frame_joint_family")
        statistical.update(family_member=key, family_members=keys,
                           family_time_origin=float(origin),
                           joint_frame_identity="matching_path_or_frame_index_at_overlapping_timestamps",
                           shared_multiplier_scope="all accepted coordinates at the same actual time block")
        member.update(status="available", reason=statistical["reason"], statistical=statistical)
        _annotate_comparisons(member)
    complete = len(prepared) == len(members)
    family.update(status="available" if complete else "unavailable",
                  reason="complete_joint_same_frame_family" if complete else "some_requested_families_have_inadequate_actual_prerequisites",
                  available_members=keys, unavailable_members=[key for key in members if key not in prepared],
                  draw_group=group, draw_indices=list(range(count)), block_duration_s=duration,
                  complete=complete, total_bootstrap_line_fits=count * len(prepared),
                  no_independent_source_precision=True)
    return family


def _projection_input(uncertainty):
    if not isinstance(uncertainty, Mapping):
        return None
    stat = uncertainty.get("statistical", uncertainty)
    if not isinstance(stat, Mapping) or stat.get("status") != "available":
        return None
    names = stat.get("channel_names", [])
    if "x" not in names or "y" not in names:
        return None
    try:
        draws = np.asarray(stat.get("slope_draws"), dtype=np.float64)
        estimate = np.asarray(stat.get("estimate"), dtype=np.float64)
        indices = list(stat.get("draw_indices", range(len(draws))))
    except (ValueError, TypeError):
        return None
    if (draws.ndim != 2 or draws.shape[1] != len(names) or estimate.shape != (len(names),)
            or len(draws) < 100 or not np.isfinite(draws).all() or not np.isfinite(estimate).all()
            or len(indices) != len(draws) or len(set(indices)) != len(indices)):
        return None
    return stat, list(names), draws, estimate, indices


def project_uncertainty(on_unc, off_unc, on_vector, off_vector, *, fixed_f=None):
    """Propagate saved joint draws through P=T-O, f=-O.P/P.P and R=O+fP.

    OFF draws are never generated, shuffled or filtered here. Draw identities
    survive each pair, including reuse of an OFF result across different ONs.
    Independent *runs* are a stated assumption, not inferred from distinct IDs;
    compatibility and intervening conditions remain the caller's responsibility.
    ``fixed_f`` may specify an achievable positive physical-speed multiplier;
    omitted, fixed-trial intervals retain the point-optimum behavior. Optimized
    multiplier/residual draws remain separate and unchanged.
    """
    out = _result("unavailable", "available_joint_ON_and_OFF_uncertainty_required",
                  prerequisites=["compatible local ON/OFF vectors in the same measured basis",
                                 "available saved joint-channel uncertainty for both distinct runs",
                                 "identifiable finite nondegenerate local response"],
                  scope="conditional_local_vector_prediction_not_demonstrated_adjustment_or_full_travel_optimum",
                  systematics="not_included; compatibility, centroid-method, registration and scale require separate evidence",
                  correlation_caveats=["ON/OFF runs assumed conditionally independent; sequential observing changes are not modeled.",
                                       "All pairs reusing this OFF draw_group share the identical OFF realization at each saved index.",
                                       "Matching index across different draw_groups is Monte Carlo pairing, not simultaneous observation."])
    if fixed_f is not None and (not _finite(fixed_f) or fixed_f <= 0):
        out["reason"] = "invalid_fixed_physical_speed_multiplier"
        return out
    on, off = _projection_input(on_unc), _projection_input(off_unc)
    if on is None or off is None:
        return out
    os, on_names, on_draws, on_estimate, on_indices = on
    fs, off_names, off_draws, off_estimate, off_indices = off
    if not os.get("draw_group") or not fs.get("draw_group"):
        out["reason"] = "draw_identity_provenance_required"
        return out
    if os["draw_group"] == fs["draw_group"]:
        out["reason"] = "same_observations_cannot_supply_distinct_ON_OFF_response"
        return out
    try:
        t, o = np.asarray(on_vector, dtype=float), np.asarray(off_vector, dtype=float)
    except (TypeError, ValueError):
        out["reason"] = "invalid_point_vectors"
        return out
    if t.shape != (2,) or o.shape != (2,) or not np.isfinite(t).all() or not np.isfinite(o).all():
        out["reason"] = "invalid_point_vectors"
        return out
    on_columns, off_columns = [on_names.index(c) for c in ("x", "y")], [off_names.index(c) for c in ("x", "y")]
    on_se = np.std(on_draws[:, on_columns], axis=0, ddof=1)
    off_se = np.std(off_draws[:, off_columns], axis=0, ddof=1)
    if (np.any(np.abs(t - on_estimate[on_columns]) > np.maximum(5 * on_se, 1e-9))
            or np.any(np.abs(o - off_estimate[off_columns]) > np.maximum(5 * off_se, 1e-9))):
        out["reason"] = "point_fit_and_uncertainty_estimator_or_coordinate_basis_disagree"
        return out
    count = min(len(on_draws), len(off_draws))
    td = t + on_draws[:count, on_columns] - on_estimate[on_columns]
    od = o + off_draws[:count, off_columns] - off_estimate[off_columns]
    pd, p = td - od, t - o
    norm2, point_norm2 = np.sum(pd**2, axis=1), float(p @ p)
    if point_norm2 <= 1e-9 or np.any(norm2 <= 1e-9) or not math.isfinite(point_norm2):
        out["reason"] = "nonidentifiable_or_degenerate_sampled_motor_response"
        return out
    p_covariance = np.atleast_2d(np.cov(pd, rowvar=False, ddof=1))
    direction = p / math.sqrt(point_norm2)
    along_se = math.sqrt(max(0.0, float(direction @ p_covariance @ direction)))
    if math.sqrt(point_norm2) <= 3 * along_se:
        out["reason"] = "motor_response_not_resolved_from_joint_statistical_uncertainty"
        return out
    f = -np.sum(od * pd, axis=1) / norm2
    residual = od + f[:, None] * pd
    f_point = -float(o @ p) / point_norm2
    fixed_multiplier = f_point if fixed_f is None else float(fixed_f)
    with np.errstate(over="ignore", invalid="ignore"):
        fixed_residual = od + fixed_multiplier * pd
        fixed_point_residual = o + fixed_multiplier * p
    if (not np.isfinite(f).all() or not np.isfinite(residual).all()
            or not np.isfinite(fixed_residual).all() or not np.isfinite(fixed_point_residual).all()):
        out["reason"] = "nonfinite_uncertainty_projection"
        return out
    out.update(status="available", reason="saved_joint_draw_conditional_projection", f_point=f_point,
               residual_point=(o + f_point * p).tolist(), f_draws=f.tolist(),
               residual_draws=residual.tolist(), f_ci95=np.quantile(f, [.025, .975]).tolist(),
               residual_ci95=np.quantile(residual, [.025, .975], axis=0).T.tolist(),
               residual_covariance=np.cov(residual, rowvar=False, ddof=1).tolist(),
               residual_norm_ci95=np.quantile(np.linalg.norm(residual, axis=1), [.025, .975]).tolist(),
               fixed_physical_speed_multiplier=fixed_multiplier,
               fixed_multiplier_basis="point_optimum" if fixed_f is None else "supplied_achievable_trial",
               fixed_f_residual_point=fixed_point_residual.tolist(),
               fixed_f_residual_draws=fixed_residual.tolist(),
               fixed_f_residual_ci95=np.quantile(fixed_residual, [.025, .975], axis=0).T.tolist(),
               fixed_f_residual_covariance=np.cov(fixed_residual, rowvar=False, ddof=1).tolist(),
               physical_positive_fraction=float(np.mean(f > 0)), sampled_motor_covariance=p_covariance.tolist(),
               draws=count, draw_indices=list(range(count)),
               on_draw_group=os["draw_group"], on_draw_indices=on_indices[:count],
               shared_off_draw_group=fs["draw_group"], shared_off_draw_indices=off_indices[:count],
               unused_on_draws=len(on_draws) - count, unused_off_draws=len(off_draws) - count,
               off_draws_reused_without_resampling=True,
               interval_scope="marginal_95_percent; optimized-per-draw residual differs from a fixed physical trial",
               optimized_residual_scope="Each draw chooses its own f; fixed_f_residual intervals use the separately recorded fixed multiplier.")
    common = [name for name in on_names if name in off_names]
    if len(common) > 2:
        tc = on_draws[:count, [on_names.index(c) for c in common]]
        oc = off_draws[:count, [off_names.index(c) for c in common]]
        for column, name in enumerate(("x", "y")):
            tc[:, common.index(name)] = td[:, column]
            oc[:, common.index(name)] = od[:, column]
        all_residual = oc + f[:, None] * (tc - oc)
        out.update(joint_channel_names=common, joint_residual_draws=all_residual.tolist(),
                   joint_residual_ci95=np.quantile(all_residual, [.025, .975], axis=0).T.tolist(),
                   joint_response_scope="Same conditional scalar multiplier applied to named pose channels; no field-wide guarantee.")
    return out
