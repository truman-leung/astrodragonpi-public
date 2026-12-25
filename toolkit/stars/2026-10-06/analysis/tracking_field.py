"""Matched-identity image motion with a fixed reference and proper rigid poses.

The model is q_it = origin + d_t + R(theta_t)(p_i-origin) + e_it.
Reference positions p_i come from ONE simultaneous frame and never change when
members disappear. Rotation is positive from native +X toward +Y (clockwise on
an X-right/Y-down display). Source IDs are supplied identities, not registration
proof. All individual measurements survive robust spatial fitting unchanged.
Point classifications use native True/False/None so unavailable evidence stays
distinct from a passing or failing observed-location assessment.
"""
from __future__ import annotations

import math
from collections.abc import Mapping
from itertools import combinations

import numpy as np

from tracking_inference import _finite, _sample_key, _settings, target_status
from tracking_math import robust_line


FIELD_DEFAULTS = {
    "field_min_sources": 2,
    "field_min_baseline_px": 10.0,
    "field_residual_threshold_px": 1.0,
    "field_min_inlier_fraction": 0.6,
    "field_max_hypotheses": 128,
    "field_max_iterations": 8,
    "max_fit_pairs": 32768,
}
LIMITATIONS = [
    "Explicit source IDs must identify the same objects; fitting is not independent identity verification.",
    "Proper rigid image motion cannot describe scale changes, reflection, optical distortion or differential source motion.",
    "Two separated sources identify rotation algebraically but provide no robust source-outlier redundancy; collinearity does not itself destroy 2-D rigid identifiability.",
    "Reference-centroid errors are shared across frames. Spatial residuals and fitted covariance comparisons are not independent measurement noise or confidence intervals.",
    "Atmospheric, optical, camera and mechanical contributions to shared motion or source residuals remain indistinguishable without external evidence.",
    "Channelwise robust line fits describe sampled trends, not stationarity, uninterrupted success, within-exposure blur, safe travel or a causal adjustment.",
    "Rotation unwrapping assumes less than pi radians of unresolved rotation between accepted poses; sparse samples cannot establish that bound.",
    "Observed-location predictions are conditional on steady fitted translation/rotation; neither unobserved locations nor unobserved time excursions are certified.",
]


def _config(settings):
    cfg = _settings(settings)
    for key, default in FIELD_DEFAULTS.items():
        cfg[key] = settings.get(key, default) if settings is not None else default
    for key, minimum in (("field_min_sources", 2), ("field_max_hypotheses", 2),
                         ("field_max_iterations", 1), ("max_fit_pairs", 2)):
        value = cfg[key]
        if not _finite(value) or int(value) != value or value < minimum:
            raise ValueError(f"{key} must be an integer of at least {minimum}")
        cfg[key] = int(value)
    for key in ("field_min_baseline_px", "field_residual_threshold_px"):
        if not _finite(cfg[key]) or cfg[key] <= 0:
            raise ValueError(f"{key} must be finite and positive")
        cfg[key] = float(cfg[key])
    fraction = cfg["field_min_inlier_fraction"]
    if not _finite(fraction) or not .5 < fraction <= 1:
        raise ValueError("field_min_inlier_fraction must be greater than .5 and at most 1")
    cfg["field_min_inlier_fraction"] = float(fraction)
    cfg["mode"] = str(settings.get("mode", "QUICK")).upper() if settings is not None else "QUICK"
    if cfg["mode"] not in ("QUICK", "STANDARD", "DEEP", "CAMPAIGN"):
        raise ValueError("mode must be QUICK, STANDARD, DEEP or CAMPAIGN")
    return cfg


def _check(checkpoint):
    if checkpoint is not None:
        checkpoint()


def _row_ref(source_id, index, row):
    return {"source_id": source_id, "row_index": index,
            **{key: row.get(key) for key in ("path", "frame_index", "selected_index", "time")}}


def _prepare(source_samples, checkpoint):
    if not isinstance(source_samples, Mapping):
        raise ValueError("source_samples must map explicit source IDs to sample lists")
    if any(not isinstance(s, str) or not s for s in source_samples):
        raise ValueError("source IDs must be nonempty strings")
    sources, frames, origins, times = {}, {}, [], []
    for source_id, rows in source_samples.items():
        _check(checkpoint)
        if isinstance(rows, (str, bytes, Mapping)):
            raise ValueError(f"samples for {source_id} must be a sequence of rows")
        trajectory, accepted, excluded = [], [], []
        for index, original in enumerate(rows):
            _check(checkpoint)
            row = dict(original) if isinstance(original, Mapping) else {"original_row": original}
            reasons = []
            if not isinstance(original, Mapping):
                reasons.append("invalid_row")
            if not all(_finite(row.get(k)) for k in ("time", "x", "y")):
                reasons.append("nonfinite_time_or_coordinates")
            if row.get("usable") is not True or row.get("exclusion_reason"):
                reasons.append(str(row.get("exclusion_reason") or "unusable"))
            if row.get("source_id", source_id) != source_id:
                reasons.append("source_identity_disagrees_with_explicit_map")
            if _finite(row.get("time")):
                times.append(float(row["time"]))
                if _finite(row.get("t_rel_s")):
                    origins.append(float(row["time"]) - float(row["t_rel_s"]))
            row.update(input_row_index=index, field_usable=not reasons,
                       field_exclusion_reasons=reasons)
            trajectory.append(row)
            if reasons:
                excluded.append({**_row_ref(source_id, index, row), "reasons": reasons})
            else:
                accepted.append(index)
            key = _sample_key(row, index)
            entries = frames.setdefault(key, {})
            if source_id in entries:
                raise ValueError(f"duplicate frame identity for source {source_id}: {key}")
            entries[source_id] = (index, row)
        sources[source_id] = {"trajectory": trajectory, "accepted_indices": accepted,
                              "excluded_rows": excluded}
    origin = origins[0] if origins else (min(times) if times else None)
    if origins and any(not math.isclose(v, origin, abs_tol=1e-6, rel_tol=0) for v in origins):
        raise ValueError("sample t_rel_s metadata has inconsistent time origins")
    if times and origin is not None and min(times) < origin - 1e-6:
        raise ValueError("sample precedes its declared relative-time origin")
    ordered = []
    for entries in frames.values():
        _check(checkpoint)
        timed = [r for _, r in entries.values() if _finite(r.get("time"))]
        base = timed[0] if timed else next(iter(entries.values()))[1]
        active = [s for s, (_, r) in entries.items() if r["field_usable"]]
        frame_times = [float(r["time"]) for r in timed]
        coherent = bool(frame_times) and max(frame_times) - min(frame_times) <= 1e-6
        indices = [r["frame_index"] for _, r in entries.values() if r.get("frame_index") is not None]
        coherent_indices = not indices or all(i == indices[0] for i in indices)
        ordered.append({"entries": entries, "base": base, "active": active,
                        "coherent": coherent and coherent_indices})
    ordered.sort(key=lambda f: float(f["base"]["time"]) if _finite(f["base"].get("time")) else math.inf)
    return sources, ordered, origin, (max(times) - origin if times else None)


def _geometry(points, cfg, origin=None):
    points = np.asarray(points, dtype=np.float64).reshape(-1, 2)
    n = len(points)
    if not n:
        return {"n_sources": 0, "rotation_identifiable": False,
                "reason": "no_simultaneous_reference_sources", "rank": 0}
    center = points.mean(axis=0)
    centered = points - center
    eigenvalues = np.linalg.eigvalsh(centered.T @ centered / n)
    # A bounded set of coordinate extrema gives a conservative diameter lower
    # bound; no all-pairs N x N distance allocation is needed for dense fields.
    extrema = np.unique(np.concatenate((points.argmin(axis=0), points.argmax(axis=0))))
    baseline = max((float(np.linalg.norm(points[i] - points[j]))
                    for i, j in combinations(extrema.tolist(), 2)), default=0.0)
    identifiable = n >= cfg["field_min_sources"] and baseline >= cfg["field_min_baseline_px"]
    reason = ("adequate_rigid_baseline" if identifiable else
              "insufficient_source_count" if n < cfg["field_min_sources"] else "insufficient_spatial_baseline")
    result = {"n_sources": n, "centroid_px": center.tolist(),
              "max_baseline_lower_bound_px": baseline,
              "rms_rotation_lever_px": float(np.sqrt(eigenvalues.sum())),
              "spatial_eigenvalues_px2": eigenvalues.tolist(),
              "rank": int(np.count_nonzero(eigenvalues > max(float(eigenvalues[-1]), 1.0) * 1e-10)),
              "minor_major_spread_ratio": float(eigenvalues[0] / eigenvalues[-1]) if eigenvalues[-1] > 0 else None,
              "rotation_identifiable": identifiable, "reason": reason,
              "source_outlier_redundancy": n >= 3,
              "spatial_scope": "observed_source_locations_only"}
    if origin is not None:
        result["origin_to_active_centroid_px"] = float(np.linalg.norm(center - origin))
        result["origin_in_active_bounding_box"] = bool(np.all(origin >= points.min(axis=0)) and np.all(origin <= points.max(axis=0)))
    return result


def _rotation(theta):
    c, s = math.cos(theta), math.sin(theta)
    return np.array([[c, -s], [s, c]], dtype=np.float64)


def _proper_fit(reference, current, origin):
    pc, qc = reference.mean(axis=0), current.mean(axis=0)
    p, q = reference - pc, current - qc
    cross = float(np.sum(p[:, 0] * q[:, 1] - p[:, 1] * q[:, 0]))
    dot = float(np.sum(p * q))
    if math.hypot(cross, dot) <= 1e-12:
        return None
    theta = math.atan2(cross, dot)
    displacement = qc - origin - _rotation(theta) @ (pc - origin)
    return theta, displacement


def _pairs(n, cap):
    total = n * (n - 1) // 2
    if total <= cap:
        return combinations(range(n), 2)
    if cap == 1:
        return iter(((0, n - 1),))
    starts = np.arange(n, dtype=np.int64)
    starts = starts * (2 * n - starts - 1) // 2
    ranks = np.fromiter((k * (total - 1) // (cap - 1) for k in range(cap)), dtype=np.int64, count=cap)
    first = np.searchsorted(starts, ranks, side="right") - 1
    second = first + 1 + ranks - starts[first]
    return zip(first.tolist(), second.tolist())


def _robust_pose(reference, current, origin, cfg, checkpoint):
    geometry = _geometry(reference, cfg, origin)
    current_geometry = _geometry(current, cfg)
    if not geometry["rotation_identifiable"] or not current_geometry["rotation_identifiable"]:
        return {"status": "unavailable", "reason": geometry["reason"] if not geometry["rotation_identifiable"] else "current_source_geometry_collapsed",
                "geometry": geometry}
    threshold = cfg["field_residual_threshold_px"]
    required = max(cfg["field_min_sources"], math.ceil(len(reference) * cfg["field_min_inlier_fraction"]))
    best, best_score, hypothesis_count = None, None, 0

    def consider(theta, displacement):
        nonlocal best, best_score, hypothesis_count
        _check(checkpoint)
        hypothesis_count += 1
        residuals = current - (origin + displacement + (reference - origin) @ _rotation(theta).T)
        distances = np.linalg.norm(residuals, axis=1)
        inliers = distances <= threshold
        score = (int(inliers.sum()), -float(np.median(distances)), -float(np.minimum(distances, threshold).sum()))
        if best_score is None or score > best_score:
            best_score = score
            best = theta, displacement, inliers

    full = _proper_fit(reference, current, origin)
    if full is not None:
        consider(*full)
    pair_cap = cfg["field_max_hypotheses"] - hypothesis_count
    for i, j in _pairs(len(reference), pair_cap):
        _check(checkpoint)
        p, q = reference[j] - reference[i], current[j] - current[i]
        if np.linalg.norm(p) < cfg["field_min_baseline_px"] or np.linalg.norm(q) < cfg["field_min_baseline_px"]:
            continue
        theta = math.atan2(float(p[0] * q[1] - p[1] * q[0]), float(p @ q))
        displacement = np.median(current - origin - (reference - origin) @ _rotation(theta).T, axis=0)
        consider(theta, displacement)
    if best is None or best[2].sum() < required:
        return {"status": "unavailable", "reason": "no_majority_rigid_consensus", "geometry": geometry,
                "hypothesis_count": hypothesis_count, "required_inliers": required}
    theta, displacement, inliers = best
    for _ in range(cfg["field_max_iterations"]):
        _check(checkpoint)
        if not _geometry(reference[inliers], cfg)["rotation_identifiable"]:
            return {"status": "unavailable", "reason": "consensus_geometry_unidentifiable", "geometry": geometry}
        refined = _proper_fit(reference[inliers], current[inliers], origin)
        if refined is None:
            return {"status": "unavailable", "reason": "consensus_geometry_collapsed", "geometry": geometry}
        next_theta, next_displacement = refined
        residuals = current - (origin + next_displacement + (reference - origin) @ _rotation(next_theta).T)
        next_inliers = np.linalg.norm(residuals, axis=1) <= threshold
        if next_inliers.sum() < required:
            break
        theta, displacement = next_theta, next_displacement
        unchanged = np.array_equal(inliers, next_inliers)
        inliers = next_inliers
        if unchanged:
            break
    residuals = current - (origin + displacement + (reference - origin) @ _rotation(theta).T)
    return {"status": "available", "theta": theta, "displacement": displacement,
            "residuals": residuals, "inliers": inliers, "geometry": geometry,
            "hypothesis_count": hypothesis_count, "required_inliers": required,
            "rotation_determinant": 1.0}


def _credible_covariance(row):
    if (row.get("centroid_covariance_credible") is not True
            or not isinstance(row.get("centroid_covariance_source"), str)
            or not row["centroid_covariance_source"].strip()
            or not isinstance(row.get("centroid_covariance_assumptions"), (list, tuple))
            or not row["centroid_covariance_assumptions"]
            or not all(isinstance(v, str) and v.strip() for v in row["centroid_covariance_assumptions"])):
        return None
    try:
        matrix = np.asarray(row.get("centroid_covariance"), dtype=np.float64)
    except (TypeError, ValueError):
        return None
    if (matrix.shape != (2, 2) or not np.isfinite(matrix).all()
            or not np.allclose(matrix, matrix.T, rtol=1e-8, atol=1e-12)
            or np.linalg.eigvalsh(matrix)[0] <= 0):
        return None
    return matrix


def _weighted_pose(reference, current, origin, model, reference_rows, current_rows, cfg, checkpoint):
    inliers = np.flatnonzero(model["inliers"])
    pairs = [(_credible_covariance(reference_rows[i]), _credible_covariance(current_rows[i])) for i in inliers]
    if any(a is None or b is None for a, b in pairs):
        return {"status": "unavailable", "reason": "credible_covariance_missing_for_reference_or_current_inlier"}
    if all(reference_rows[i] is current_rows[i] for i in inliers):
        return {"status": "unavailable", "reason": "self_reference_displacements_not_independent_measurements"}
    theta, displacement = model["theta"], model["displacement"].copy()
    converged = False
    for iteration in range(cfg["field_max_iterations"]):
        _check(checkpoint)
        rotation = _rotation(theta)
        normal, rhs = np.zeros((3, 3)), np.zeros(3)
        for i, (ref_cov, cur_cov) in zip(inliers, pairs):
            r = rotation @ (reference[i] - origin)
            covariance = cur_cov + rotation @ ref_cov @ rotation.T
            precision = np.linalg.inv(covariance)
            jacobian = np.array([[1., 0., -r[1]], [0., 1., r[0]]])
            residual = current[i] - origin - displacement - r
            normal += jacobian.T @ precision @ jacobian
            rhs += jacobian.T @ precision @ residual
        try:
            step = np.linalg.solve(normal, rhs)
        except np.linalg.LinAlgError:
            return {"status": "unavailable", "reason": "weighted_rigid_normal_matrix_singular"}
        if not np.isfinite(step).all():
            return {"status": "unavailable", "reason": "weighted_rigid_iteration_nonfinite"}
        displacement += step[:2]
        theta += float(step[2])
        if np.linalg.norm(step[:2]) < 1e-8 and abs(step[2]) < 1e-10:
            converged = True
            break
    if not converged:
        return {"status": "unavailable", "reason": "weighted_rigid_fit_not_converged_within_budget",
                "iterations": cfg["field_max_iterations"]}
    residuals = current[inliers] - origin - displacement - (reference[inliers] - origin) @ _rotation(theta).T
    delta_theta = math.atan2(math.sin(theta - model["theta"]), math.cos(theta - model["theta"]))
    return {"status": "available", "reason": "conditional_marginal_precision_comparison_only",
            "theta_rad": theta, "x": float(origin[0] + displacement[0]), "y": float(origin[1] + displacement[1]),
            "delta_from_unweighted_translation_px": (displacement - model["displacement"]).tolist(),
            "delta_from_unweighted_theta_rad": delta_theta,
            "source_count": len(inliers), "parameter_covariance": None, "converged": True,
            "iterations": iteration + 1,
            "inlier_residual_rms_px": float(np.sqrt(np.mean(np.sum(residuals ** 2, axis=1)))),
            "inlier_residual_max_px": float(np.max(np.linalg.norm(residuals, axis=1))),
            "assumptions": ["Individual supplied reference/current covariance is credible for its selected centroid method.",
                            "Comparison objective assumes independent source errors and independent reference/current errors; these are NOT established by this fit.",
                            "Reference reuse, temporal correlation, common seeing and registration/model errors are not included; no confidence or sqrt(N) precision claim."],
            "primary_estimator_changed": False}


def _fit_rows(points, cfg, rotation=False, checkpoint=None):
    _check(checkpoint)
    points = sorted(points, key=lambda p: p["time"])
    if len(points) < cfg["min_samples"]:
        return None, "insufficient_accepted_samples"
    times = np.array([float(p["time"]) for p in points])
    if np.any(np.diff(times) <= 0):
        return None, "duplicate_or_nonincreasing_accepted_timestamps"
    if times[-1] - times[0] <= 1e-9:
        return None, "insufficient_time_span"
    channels = ["x", "y"] + (["theta_rad"] if rotation else [])
    values = np.array([[float(p[k]) for k in channels] for p in points])
    fitted = robust_line(times, values, max_pairs=cfg["max_fit_pairs"])
    _check(checkpoint)
    slopes, intercepts = fitted["slopes"], fitted["intercepts"]
    relative = times - times[0]
    ols = np.linalg.lstsq(np.column_stack((relative, np.ones(len(times)))), values, rcond=None)[0][0]
    residuals = fitted["residuals"]
    result = {"n": len(points), "span_s": float(relative[-1]), "fit_start_time": float(times[0]),
              "fit_end_time": float(times[-1]), "vx_px_s": slopes[0], "vy_px_s": slopes[1],
              "omega_rad_s": slopes[2] if rotation else None,
              "x_at_fit_start_px": intercepts[0], "y_at_fit_start_px": intercepts[1],
              "theta_at_fit_start_rad": intercepts[2] if rotation else None,
              "norm_px_s": math.hypot(slopes[0], slopes[1]),
              "residual_rms_px": float(np.sqrt(np.mean(np.sum(residuals[:, :2] ** 2, axis=1)))),
              "theta_residual_rms_rad": float(np.sqrt(np.mean(residuals[:, 2] ** 2))) if rotation else None,
              "ols_vx_px_s": float(ols[0]), "ols_vy_px_s": float(ols[1]),
              "ols_omega_rad_s": float(ols[2]) if rotation else None,
              "channel_names": channels, "estimator": fitted["estimator"], "pair_count": fitted["pair_count"],
              "accepted_pose_indices": [p["pose_index"] for p in points if "pose_index" in p],
              "accepted_row_indices": [p["input_row_index"] for p in points if "input_row_index" in p],
              "statistical_uncertainty": {"status": "unavailable", "reason": "robust_point_fit_not_a_correlated_confidence_interval"}}
    return result, "sampled_robust_motion_fit"


def _velocity_bounds(base, a, b, lo, hi):
    if hi - lo >= 2 * math.pi:
        amplitude = math.hypot(a, b)
        return [base - amplitude, base + amplitude]
    angles = [lo, hi]
    phase = math.atan2(b, a)
    first, last = math.ceil((lo - phase) / math.pi), math.floor((hi - phase) / math.pi)
    angles.extend(phase + k * math.pi for k in range(first, last + 1))
    values = [base + a * math.cos(t) + b * math.sin(t) for t in angles]
    return [min(values), max(values)]


def _predicted_motion(position, origin, fit, cfg):
    if position is None or fit is None or fit["omega_rad_s"] is None:
        return {"status": "unavailable", "reason": "identifiable_rigid_fit_and_simultaneous_reference_location_required",
                "vx_px_s": None, "vy_px_s": None, "meets_point": None}
    r = np.asarray(position) - origin
    omega, start = fit["omega_rad_s"], fit["theta_at_fit_start_rad"]
    end = start + omega * fit["span_s"]
    lo, hi = sorted((start, end))
    vx = _velocity_bounds(fit["vx_px_s"], -omega * r[1], -omega * r[0], lo, hi)
    vy = _velocity_bounds(fit["vy_px_s"], omega * r[0], -omega * r[1], lo, hi)
    mid_r = _rotation((start + end) / 2) @ r
    max_axis = max(abs(v) for v in vx + vy)
    return {"status": "available", "reason": "conditional_steady_rigid_motion_at_observed_reference_location",
            "vx_px_s": float(fit["vx_px_s"] - omega * mid_r[1]),
            "vy_px_s": float(fit["vy_px_s"] + omega * mid_r[0]),
            "evaluation_time": fit["fit_start_time"] + fit["span_s"] / 2,
            "vx_range_px_s": vx, "vy_range_px_s": vy, "max_abs_axis_px_s": max_axis,
            "meets_point": bool(max_axis < cfg["target_px_s"]),
            "assumptions": "Constant fitted origin velocity and angular velocity only; bounds describe the model, not actual unsampled excursions or within-exposure motion."}


def _locations(ids, references, origin, fit, source_fits, cfg, fallback):
    locations = {}
    for source_id in ids:
        measured = source_fits[source_id]
        point = target_status(measured["vx_px_s"] if measured else None,
                              measured["vy_px_s"] if measured else None, target=cfg["target_px_s"])["meets_point"]
        prediction = _predicted_motion(references.get(source_id), origin, fit, cfg)
        if fallback and source_id == fallback and measured is not None:
            prediction = {"status": "available", "reason": "single_source_observed_translation_only_rotation_unavailable",
                          "vx_px_s": measured["vx_px_s"], "vy_px_s": measured["vy_px_s"],
                          "omega_rad_s": None, "meets_point": point,
                          "max_abs_axis_px_s": max(abs(measured["vx_px_s"]), abs(measured["vy_px_s"]))}
        statuses = (point, prediction["meets_point"])
        combined = False if False in statuses else True if all(v is True for v in statuses) else None
        locations[source_id] = {"reference_position_px": references.get(source_id), "fit": measured,
                                "measured_point_pass": point, "predicted_motion": prediction, "meets_point": combined,
                                "scope": "this_explicitly_observed_source_only"}
    return locations


def _target(locations, fit, cfg, eligible, fallback, single):
    center = target_status(fit["vx_px_s"] if fit else None, fit["vy_px_s"] if fit else None,
                           target=cfg["target_px_s"])["meets_point"]
    statuses = [loc["meets_point"] for loc in locations.values()]
    all_sources = False if False in statuses else True if statuses and all(v is True for v in statuses) else None
    point = False if all_sources is False else True if all_sources is True and eligible else None
    return {"meets_point": point, "center_point_pass": center, "all_observed_sources_point_pass": all_sources,
            "per_source_point_pass": {s: loc["meets_point"] for s, loc in locations.items()},
            "assessment_eligible": eligible, "target_px_s": cfg["target_px_s"], "strong_pass": None,
            "field_wide_pass": None,
            "assessment_basis": "single_observed_source_only" if single else "all_declared_sources_and_observed_location_rigid_predictions",
            "reason": "observed_location_point_estimates_only" if point is not None else
                      "insufficient_geometry_coverage_or_individual_motion_evidence",
            "rotation_unavailable": bool(fallback),
            "limitations": "No center-only, unobserved-field, confidence-confirmed, uninterrupted or repeated success claim."}


def _joint_diagnostic(per_source, poses, reference_ids, cfg, checkpoint):
    if len(reference_ids) < 2 or not any(p["usable"] and p["theta_rad"] is not None for p in poses):
        return {"status": "unavailable", "reason": "single_source_cannot_separate_shared_motion_from_source_error",
                "identifiable": ["native individual-source trajectory"], "causal_separation": False}
    source_diagnostics = {}
    for source_id, data in per_source.items():
        _check(checkpoint)
        residuals = [r for r in data["residuals"] if r["status"] == "available"]
        points = [{"time": r["time"], "x": r["dx_px"], "y": r["dy_px"],
                   "input_row_index": r["row_index"]} for r in residuals]
        fit, reason = _fit_rows(points, cfg, checkpoint=checkpoint)
        distances = [r["norm_px"] for r in residuals]
        source_diagnostics[source_id] = {"n_residual_frames": len(residuals), "residual_motion_fit": fit,
                                         "fit_reason": reason,
                                         "residual_rms_px": math.sqrt(sum(v * v for v in distances) / len(distances)) if distances else None,
                                         "residual_max_px": max(distances) if distances else None,
                                         "residual_velocity_exceeds_tolerance": fit["norm_px_s"] > cfg["source_velocity_tolerance_px_s"] if fit else None}
    covariance = {"status": "unavailable", "reason": "insufficient_complete_residual_frames", "max_sources": 16}
    if len(reference_ids) <= 16:
        rows, pose_indices = [], []
        for pose in poses:
            _check(checkpoint)
            residuals = pose["per_source_residuals"]
            if all(s in residuals for s in reference_ids):
                rows.append([v for s in reference_ids for v in (residuals[s]["dx_px"], residuals[s]["dy_px"])])
                pose_indices.append(pose["pose_index"])
        if len(rows) >= cfg["min_samples"]:
            covariance = {"status": "available", "n_frames": len(rows), "max_sources": 16,
                          "accepted_pose_indices": pose_indices,
                          "channel_names": [f"{s}.{axis}" for s in reference_ids for axis in ("x", "y")],
                          "matrix_px2": np.cov(np.asarray(rows), rowvar=False, ddof=1).tolist(),
                          "interpretation": "Descriptive post-rigid-fit residual covariance only; shared fitted parameters constrain residuals, so this is NOT an independent centroid-noise covariance or GLS weighting model."}
    else:
        covariance["reason"] = "bounded_diagnostic_source_covariance_dimension_exceeded"
    return {"status": "available", "reason": "empirical_shared_rigid_motion_plus_source_residual_decomposition",
            "equation": "q_it = origin + d_t + R(theta_t)(p_i-origin) + e_it",
            "identifiable": ["shared proper rigid image transform on adequate simultaneous source geometry",
                             "field-position-dependent rotation contribution at observed reference locations",
                             "remaining source/frame residuals relative to that image model"],
            "unidentifiable": ["true platform motion versus common atmospheric/camera/optical displacement",
                               "source-specific optical/atmospheric motion versus centroid error",
                               "absolute sky orientation, physical controller response or mechanical cause"],
            "causal_separation": False, "source_error_is_measurement_noise": False,
            "source_diagnostics": source_diagnostics, "empirical_residual_covariance": covariance,
            "nominal_frame_residual_dof": "2 * inlier_source_count - 3; residual degrees of freedom do not establish independent source noise",
            "precision_gain_from_source_count": None}


def analyse_field(source_samples: dict[str, list[dict]], settings: dict | None, checkpoint=None) -> dict:
    """Return guarded empirical rigid motion and unchanged individual trajectories.

    All spatial hypotheses and frame/window loops honor ``checkpoint``. The
    robust unweighted fit is primary; covariance-weighted poses are comparisons
    only and require credible covariances for both reference and current rows.
    """
    cfg = _config(settings)
    sources, frames, time_origin, duration = _prepare(source_samples, checkpoint)
    ids = list(sources)
    _check(checkpoint)
    candidates = [f for f in frames if f["coherent"] and f["active"]]
    reference = max(candidates, key=lambda f: len(f["active"]), default=None)
    reference_ids = list(reference["active"]) if reference else []
    references = {s: [float(reference["entries"][s][1]["x"]), float(reference["entries"][s][1]["y"])] for s in reference_ids}
    reference_rows = {s: reference["entries"][s][1] for s in reference_ids} if reference else {}
    reference_points = np.array(list(references.values()), dtype=np.float64).reshape(-1, 2)
    geometry = _geometry(reference_points, cfg)
    rigid = geometry["rotation_identifiable"]
    fallback = None
    if not rigid and reference_ids:
        fallback = max(reference_ids, key=lambda s: len(sources[s]["accepted_indices"]))
    origin = reference_points.mean(axis=0) if rigid else np.asarray(references[fallback]) if fallback else np.zeros(2)
    geometry.update(status="available" if rigid else "unavailable",
                    reference_origin_px=origin.tolist() if reference_ids else None,
                    reference_positions=references, reference_source_ids=reference_ids,
                    unreferenced_source_ids=[s for s in ids if s not in references],
                    reference_frame_index=reference["base"].get("frame_index") if reference else None,
                    reference_time=reference["base"].get("time") if reference else None,
                    reference_path=reference["base"].get("path") if reference else None,
                    reference_row_refs={s: _row_ref(s, reference["entries"][s][0], reference_rows[s]) for s in reference_ids},
                    reference_selection="earliest simultaneous frame with the largest usable source set; never independently timed per-star references",
                    origin_fixed=True, reflection_allowed=False,
                    coordinate_basis="native_X_right_Y_down",
                    fallback_source_id=fallback)
    poses = []
    per_source = {}
    for source_id, data in sources.items():
        _check(checkpoint)
        accepted = [data["trajectory"][i] for i in data["accepted_indices"]]
        fit, reason = _fit_rows(accepted, cfg, checkpoint=checkpoint)
        per_source[source_id] = {**data, "fit": fit, "fit_reason": reason,
                                 "reference_position_px": references.get(source_id),
                                 "accepted_row_refs": [_row_ref(source_id, i, data["trajectory"][i]) for i in data["accepted_indices"]],
                                 "residuals": [{**_row_ref(source_id, i, row), "status": "unavailable", "reason": "no_identifiable_rigid_pose"}
                                               for i, row in enumerate(data["trajectory"])]}
    weighted_available = 0
    for pose_index, frame in enumerate(frames):
        _check(checkpoint)
        base, entries = frame["base"], frame["entries"]
        pose = {key: base.get(key) for key in ("path", "time", "frame_index", "selected_index", "exposure")}
        pose.update(pose_index=pose_index, t_rel_s=float(base["time"]) - time_origin if _finite(base.get("time")) and time_origin is not None else None,
                    x=None, y=None, theta_rad=None, usable=False, exclusion_reason=None,
                    source_ids=[s for s in reference_ids if s in frame["active"]],
                    valid_source_ids=frame["active"], source_row_refs={s: _row_ref(s, i, r) for s, (i, r) in entries.items()},
                    per_source_residuals={}, local_shift_flag=any(r.get("local_shift_flag") is True for _, r in entries.values()),
                    measurement_kind="proper_rigid_fixed_reference" if rigid else "fixed_single_source_fallback")
        for source_id, (index, _) in entries.items():
            per_source[source_id]["trajectory"][index]["field_pose_index"] = pose_index
        if not frame["coherent"]:
            pose["exclusion_reason"] = "source_frame_time_or_index_disagreement"
        elif fallback and fallback in frame["active"]:
            row = entries[fallback][1]
            pose.update(x=float(row["x"]), y=float(row["y"]), usable=True,
                        source_ids=[fallback], rotation_status="unavailable",
                        rotation_reason=geometry["reason"], single_source_id=fallback)
        elif rigid:
            active = pose["source_ids"]
            p = np.array([references[s] for s in active], dtype=np.float64).reshape(-1, 2)
            q = np.array([[entries[s][1]["x"], entries[s][1]["y"]] for s in active], dtype=np.float64).reshape(-1, 2)
            model = _robust_pose(p, q, origin, cfg, checkpoint)
            pose.update(geometry=model["geometry"], rigid_status=model["status"],
                        hypothesis_count=model.get("hypothesis_count", 0))
            if model["status"] == "available":
                position = origin + model["displacement"]
                distances = np.linalg.norm(model["residuals"], axis=1)
                pose.update(x=float(position[0]), y=float(position[1]), theta_rad=model["theta"], usable=True,
                            rotation_status="available", rotation_determinant=model["rotation_determinant"],
                            inlier_source_ids=[s for i, s in enumerate(active) if model["inliers"][i]],
                            outlier_source_ids=[s for i, s in enumerate(active) if not model["inliers"][i]],
                            residual_rms_px=float(np.sqrt(np.mean(distances ** 2))), residual_max_px=float(distances.max()),
                            inlier_residual_rms_px=float(np.sqrt(np.mean(distances[model["inliers"]] ** 2))))
                weighted = _weighted_pose(p, q, origin, model, [reference_rows[s] for s in active],
                                          [entries[s][1] for s in active], cfg, checkpoint)
                pose["weighted_comparison"] = weighted
                weighted_available += weighted["status"] == "available"
                rotation = _rotation(model["theta"])
                for i, source_id in enumerate(active):
                    index, row = entries[source_id]
                    rotated = rotation @ (p[i] - origin)
                    residual = model["residuals"][i]
                    diagnostic = {**_row_ref(source_id, index, row), "status": "available", "pose_index": pose_index,
                                  "dx_px": float(residual[0]), "dy_px": float(residual[1]), "norm_px": float(distances[i]),
                                  "included_in_pose": bool(model["inliers"][i]),
                                  "predicted_position_px": (position + rotated).tolist(),
                                  "shared_translation_px": model["displacement"].tolist(),
                                  "rotation_displacement_px": (rotated - (p[i] - origin)).tolist()}
                    pose["per_source_residuals"][source_id] = diagnostic
                    per_source[source_id]["residuals"][index] = diagnostic
                    per_source[source_id]["trajectory"][index]["field_model"] = diagnostic
            else:
                pose["exclusion_reason"] = model["reason"]
                if len(active) == 1:
                    row = entries[active[0]][1]
                    pose["single_source_fallback"] = {"source_id": active[0], "x": float(row["x"]), "y": float(row["y"]),
                                                       "theta_rad": None, "coordinate_basis": "this_source_native_position_not_fixed_origin_motion",
                                                       "reason": "one_current_member_cannot_identify_fixed_origin_translation_and_rotation"}
        else:
            pose["exclusion_reason"] = "no_usable_fixed_reference_source" if not fallback else "fixed_fallback_source_unavailable_no_source_switch"
        poses.append(pose)
    accepted_poses = [p for p in poses if p["usable"]]
    if rigid and accepted_poses:
        angles = np.unwrap(np.array([p["theta_rad"] for p in accepted_poses], dtype=np.float64))
        for pose, angle in zip(accepted_poses, angles):
            _check(checkpoint)
            pose["theta_wrapped_rad"] = pose["theta_rad"]
            pose["theta_rad"] = float(angle)
        geometry["angle_branch"] = "nearest continuous branch from first accepted pose; assumes no unresolved half-turn between accepted poses"
    fit, fit_reason = _fit_rows(accepted_poses, cfg, rotation=rigid, checkpoint=checkpoint)
    if fit is not None:
        fit.update(coordinate_basis="native_position_of_fixed_reference_origin" if rigid else "native_position_of_fixed_fallback_source",
                   reference_origin_px=geometry["reference_origin_px"])
    source_fits = {s: data["fit"] for s, data in per_source.items()}
    locations = _locations(ids, references, origin, fit, source_fits, cfg, fallback)
    complete = bool(frames) and all(f["coherent"] and set(f["active"]) == set(ids) for f in frames)
    adequate = bool(poses) and all(p["usable"] and not p.get("outlier_source_ids") for p in poses)
    eligible = (bool(fit) and complete and adequate and not any(p["local_shift_flag"] for p in poses)
                and (rigid and len(references) == len(ids) or len(ids) == 1 and fallback is not None))
    target = _target(locations, fit, cfg, eligible, fallback, len(ids) == 1)
    windows = []
    if duration is not None:
        count = max(1, math.ceil(duration / cfg["window_s"]))
        bins = [[] for _ in range(count)]
        for i, pose in enumerate(poses):
            if _finite(pose["t_rel_s"]):
                bins[min(int(max(0.0, pose["t_rel_s"]) // cfg["window_s"]), count - 1)].append(i)
        for k, indices in enumerate(bins):
            _check(checkpoint)
            window_poses = [poses[i] for i in indices if poses[i]["usable"]]
            window_fit, reason = _fit_rows(window_poses, cfg, rotation=rigid, checkpoint=checkpoint)
            individual_fits, row_indices = {}, {}
            for source_id in ids:
                _check(checkpoint)
                rows = [frames[i]["entries"][source_id][1] for i in indices
                        if source_id in frames[i]["entries"] and frames[i]["entries"][source_id][1]["field_usable"]]
                individual_fits[source_id], _ = _fit_rows(rows, cfg, checkpoint=checkpoint)
                row_indices[source_id] = [r["input_row_index"] for r in rows]
            window_locations = _locations(ids, references, origin, window_fit, individual_fits, cfg, fallback)
            coverage = bool(indices) and all(frames[i]["coherent"] and set(frames[i]["active"]) == set(ids) for i in indices)
            model_adequate = bool(indices) and all(poses[i]["usable"] and not poses[i].get("outlier_source_ids") for i in indices)
            window_eligible = (bool(window_fit) and coverage and model_adequate
                               and not any(poses[i]["local_shift_flag"] for i in indices)
                               and (rigid and len(references) == len(ids) or len(ids) == 1 and fallback is not None))
            start = window_poses[0]["t_rel_s"] if window_poses else None
            end = window_poses[-1]["t_rel_s"] if window_poses else None
            span = end - start if start is not None else None
            assessment = _target(window_locations, window_fit, cfg, window_eligible, fallback, len(ids) == 1)
            windows.append({"window_index": k, "nominal_start_s": k * cfg["window_s"], "nominal_end_s": (k + 1) * cfg["window_s"],
                            "actual_start_s": start, "actual_end_s": end, "span_s": span, "n": len(window_poses),
                            "eligible_duration": span is not None and span >= cfg["min_window_span_s"],
                            "fit": window_fit, "fit_reason": reason, "observed_locations": window_locations,
                            "per_source_fits": individual_fits, "accepted_row_indices": row_indices,
                            "accepted_pose_indices": [p["pose_index"] for p in window_poses],
                            "coverage_complete": coverage, "rigid_model_adequate_for_all_sources": model_adequate,
                            "target": assessment, "meets_point": assessment["meets_point"]})
    window_statuses = [w["meets_point"] for w in windows]
    all_windows = False if False in window_statuses else True if window_statuses and all(v is True for v in window_statuses) else None
    target["whole_run_observed_point_pass"] = target["meets_point"]
    target["all_sampled_windows_point_pass"] = all_windows
    target["criterion"] = "whole_run_and_every_sampled_window_at_each_declared_observed_source"
    if all_windows is False:
        target["meets_point"] = False
        target["reason"] = "observed_source_or_window_point_target_failure"
    elif target["meets_point"] is True and all_windows is not True:
        target["meets_point"] = None
        target["reason"] = "incomplete_window_level_field_evidence"
    flags = []
    for condition, flag in ((not rigid, "rotation_unavailable"), (fallback is not None, "fixed_single_source_fallback"),
                            (not complete, "incomplete_declared_source_coverage"), (not adequate, "rigid_model_not_adequate_for_all_frames_or_sources"),
                            (fit is None, "motion_fit_unavailable"), (bool(geometry["unreferenced_source_ids"]), "sources_without_simultaneous_fixed_reference"),
                            (rigid and not geometry["source_outlier_redundancy"], "two_source_rotation_no_outlier_redundancy"),
                            (any(p.get("outlier_source_ids") for p in poses), "source_frame_rigid_residual_outliers_preserved"),
                            (all_windows is False, "observed_window_motion_failure"),
                            (any(w["target"]["assessment_eligible"] is False for w in windows), "incomplete_window_field_evidence"),
                            (any(p["local_shift_flag"] for p in poses), "source_position_shift_preserved")):
        if condition:
            flags.append(flag)
    joint = _joint_diagnostic(per_source, poses, reference_ids if rigid else [], cfg, checkpoint)
    if any(d.get("residual_velocity_exceeds_tolerance") for d in joint.get("source_diagnostics", {}).values()):
        flags.append("source_specific_residual_motion")
    available = fit is not None
    reason = (f"fixed_single_source_fallback_rotation_unavailable:{geometry['reason']}" if available and fallback
              else "partial_rigid_pose_motion_only" if available and not adequate
              else fit_reason)
    return {"status": "available" if available else "unavailable", "reason": reason,
            "method": "robust_proper_rigid_fixed_reference" if rigid else "fixed_single_source_fallback" if fallback else "unavailable",
            "settings": cfg, "time_origin": time_origin, "capture_sample_span_s": duration,
            "geometry": geometry, "poses": poses, "fit": fit, "fit_reason": fit_reason,
            "observed_locations": locations, "per_source": per_source, "windows": windows, "target": target,
            "joint_model": joint,
            "weighting": {"status": "available" if weighted_available else "unavailable", "n_weighted_comparison_poses": weighted_available,
                          "reason": "credible_per_source_covariance_comparison_only" if weighted_available else "no_independent_reference_current_frames_with_complete_credible_covariance",
                          "primary": "robust_unweighted", "parameter_covariance": None},
            "quality": {"flags": flags, "n_frames": len(poses), "n_accepted_poses": len(accepted_poses),
                        "n_withheld_poses": len(poses) - len(accepted_poses), "complete_source_coverage": complete,
                        "rigid_model_adequate_for_all_sources": adequate and rigid,
                        "field_assessment_eligible": eligible and rigid,
                        "accepted_pose_indices": [p["pose_index"] for p in accepted_poses],
                        "excluded_poses": [{"pose_index": p["pose_index"], "path": p["path"], "reason": p["exclusion_reason"]} for p in poses if not p["usable"]]},
            "prerequisites": {"explicit_matched_identities": "supplied_by_caller_not_independently_verified",
                              "simultaneous_fixed_reference": bool(reference_ids), "adequate_rotation_geometry": rigid,
                              "adequate_temporal_samples": available, "credible_covariance_for_weighted_comparison": weighted_available > 0},
            "applicability": "Native image motion at declared observed source locations; no inherited target, optics, sky orientation, controller or platform geometry.",
            "statistical_limits": ["Robust point fits and empirical spatial residuals do not provide correlated uncertainty intervals.",
                                   "Sources and reference errors may be correlated; no independent-frame or sqrt(N)-source precision assumption.",
                                   "Unweighted motion remains primary; marginal-covariance comparisons do not establish temporal/cross-source GLS covariance."],
            "systematic_limits": ["Fixed reference centroid and source identity errors; rigid model mismatch; centroid-method differences; unknown pixel-to-sky scale and registration."],
            "limitations": LIMITATIONS}
