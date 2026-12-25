"""Explicit local-window inference and context-separated campaign descriptions.

No captures or imported artifacts are read or written here. Window mappings are
operator-supplied observational assertions, not inferred registration or travel
matches. Campaign angular vectors require a sourced native-pixel -> tangent
East/North 2x2 matrix in arcsec/pixel. Native comparisons require known matching
camera/optics and orientation: a common local setup epoch, an explicitly shared
``context.native_basis_id``, or an explicitly justified local repeat mapping.

Optional ``context.cross_run_uncertainty={kind: 'independent'|'joint_draws',
basis: <source/justification>}`` declares the additional covariance prerequisite
for campaign differences. Joint draws also require a shared saved draw_group and
identical draw_indices. Otherwise differences remain point descriptions, not
significance claims. Calibration uncertainty_note is provenance, not a numeric
scale/orientation error model, so angular statistical uncertainty is conditional
on the supplied matrix. No pooled causal, mechanical, or full-travel model is fit.

``settings.campaign_max_comparisons`` bounds all-pairs output (default4096).
Exceeding it withholds every comparison rather than silently selecting a prefix;
per-run evidence and context records remain available. checkpoint() is invoked
between imports, records and comparisons for cancellation/resource monitoring.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Mapping
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import math
from numbers import Real

import numpy as np

from tracking_inference import project_pair, summarize_run, summarize_sources
from tracking_uncertainty import estimate_motion, project_uncertainty


PREREQUISITES = [
    "Explicit justified window mappings or compatible descriptive campaign coordinates",
    "Stable source identity, usable saved rows and known measurement coordinate conventions",
    "Sourced 2x2 angular calibration for numerical cross-camera comparisons",
    "Joint statistical draws/covariance and justified cross-run dependence for difference uncertainty",
]
LIMITATIONS = [
    "Sequential ON/OFF observations are not simultaneous; compatibility is an explicit observational assertion.",
    "Elapsed time, UTC separation and commanded drive time are not measured travel position.",
    "Descriptions across epochs, revisions, loads or alignment states are confounded, not causal effects.",
    "No pooling, controller conversion, full-travel guarantee or mechanical certification is performed.",
]
GEOMETRY_KEYS = ("width", "height", "bin_x", "bin_y", "bayer", "roworder")
CONTEXT_KEYS = ("camera_id", "optics_id", "platform_revision", "load", "alignment",
                "controller", "native_basis_id", "field_id", "travel", "reset")
NATIVE_BASES = {"native_image", "native_image_x_right_y_down",
                "zero-based native X right, Y down; TOP-DOWN"}


def _finite(value):
    return isinstance(value, Real) and not isinstance(value, bool) and math.isfinite(value)


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode()).hexdigest()


def _unavailable(reason, **extra):
    return {"status": "unavailable", "reason": reason, **extra}


def _row_key(row):
    if row.get("path") is not None:
        return ("path", str(row["path"]))
    if _finite(row.get("frame_index")):
        return ("frame_index", row["frame_index"])
    return ("time", row.get("time"))


def _geometry(run):
    frames = run.get("manifest", {}).get("frames", [])
    usable = [f for f in frames if isinstance(f, Mapping) and f.get("usable_time", True)]
    if not usable or any(any(f.get(k) is None for k in ("width", "height", "bin_x", "bin_y", "roworder"))
                         for f in usable):
        return None
    signatures = {tuple(f.get(k) for k in GEOMETRY_KEYS) for f in usable}
    return next(iter(signatures)) if len(signatures) == 1 else None


def _coordinate_reason(run):
    config, summary, manifest = (run.get(k, {}) for k in ("config", "summary", "manifest"))
    context = config.get("context", {})
    for frame in manifest.get("frames", []):
        if isinstance(frame, Mapping) and frame.get("roworder") is not None and frame["roworder"] != "TOP-DOWN":
            return "unsupported_native_image_row_orientation"
    for owner in (context, summary, manifest):
        basis = owner.get("coordinate_basis", owner.get("coordinates"))
        if basis is not None and basis not in NATIVE_BASES:
            return "unsupported_or_mismatched_native_coordinate_basis"
        unit = owner.get("coordinate_unit")
        if unit is not None and unit not in ("pixel", "pixels", "px"):
            return "unsupported_native_coordinate_units"
        velocity_unit = owner.get("velocity_unit")
        if velocity_unit is not None and velocity_unit not in ("px/s", "pixel/s", "pixels/s"):
            return "unsupported_native_velocity_units"
    return None


def _source_ids(run):
    measured = run.get("measurement", {}).get("source_samples")
    if isinstance(measured, Mapping):
        return sorted(measured)
    declared = run.get("config", {}).get("sources")
    if declared:
        return sorted(s["id"] for s in declared)
    return ["primary"]


def _local_compatibility(on, off):
    a, b = on.get("config", {}), off.get("config", {})
    if a.get("state") != "ON" or b.get("state") != "OFF":
        return "window_comparison_requires_ON_and_OFF_states"
    if not _text(a.get("epoch")) or a.get("epoch") != b.get("epoch"):
        return "different_or_unknown_setup_epochs"
    if a.get("platform_id") != b.get("platform_id"):
        return "different_or_unknown_platform_identity"
    if _source_ids(on) != _source_ids(off):
        return "different_source_identity_or_membership"
    for run in (on, off):
        reason = _coordinate_reason(run)
        if reason:
            return reason
        context = run.get("config", {}).get("context", {})
        if context.get("conditions_acceptable") is False:
            return "observing_conditions_explicitly_unacceptable"
        if context.get("camera_moved") is True or context.get("recentered") is True:
            return "camera_or_field_change_invalidates_native_local_response"
    ga, gb = _geometry(on), _geometry(off)
    if ga is None or gb is None or ga != gb:
        return "missing_or_mismatched_image_geometry_binning_orientation"
    ca, cb = a.get("context", {}), b.get("context", {})
    for key in ("camera_id", "optics_id", "platform_revision", "load", "alignment", "controller", "native_basis_id", "field_id"):
        if ca.get(key) is not None and cb.get(key) is not None and ca[key] != cb[key]:
            return f"incompatible_{key}"
    return None


def _interval(times):
    if not times:
        return None
    start, end = min(times), max(times)
    return {"start_epoch_s": start, "end_epoch_s": end,
            "start_utc": datetime.fromtimestamp(start, timezone.utc).isoformat(),
            "end_utc": datetime.fromtimestamp(end, timezone.utc).isoformat(),
            "span_s": end - start}


def _remap_summary(summary, indices, source_indices=None):
    """Restore original measurement-list indices after a local core fit."""
    result = deepcopy({k: v for k, v in summary.items() if k != "aggregate_samples"})
    per_source = result.pop("per_source", None)
    shared = result.get("multi_star", {}).pop("shared_source_indices", None)
    index_lists = {"accepted_indices", "invalid_sample_indices", "local_shift_indices",
                   "first_half_indices", "second_half_indices"}
    visited = set()

    def remap(value):
        if isinstance(value, (dict, list)):
            if id(value) in visited:
                return
            visited.add(id(value))
        if isinstance(value, dict):
            for key, item in value.items():
                if key in index_lists:
                    value[key] = [indices[i] for i in item]
                elif key in ("index", "from_index", "to_index"):
                    value[key] = indices[item]
                elif key == "duplicate_timestamp_indices":
                    value[key] = [[indices[i] for i in pair] for pair in item]
                else:
                    remap(item)
        elif isinstance(value, list):
            for item in value:
                remap(item)
    remap(result)
    if per_source is not None:
        result["per_source"] = {sid: _remap_summary(s, source_indices[sid])
                                for sid, s in per_source.items()}
    if shared is not None:
        result["multi_star"]["shared_source_indices"] = {
            sid: [source_indices[sid][i] for i in values] for sid, values in shared.items()}
    return result


def _window_evidence(run_id, run, window_index, settings):
    windows = run.get("summary", {}).get("windows", [])
    if type(window_index) is not int or not 0 <= window_index < len(windows):
        return _unavailable("unknown_window_index"), None
    saved = windows[window_index]
    origin = run.get("summary", {}).get("time_origin")
    start, end = saved.get("nominal_start_s"), saved.get("nominal_end_s")
    if not all(_finite(v) for v in (origin, start, end)) or end <= start:
        return _unavailable("missing_saved_window_time_basis"), None
    rows = run.get("measurement", {}).get("samples")
    if not isinstance(rows, list) or not rows:
        return _unavailable("saved_measurement_rows_required_not_summary_only"), None
    if any(not isinstance(r, Mapping) or not _finite(r.get("time")) for r in rows):
        return _unavailable("untimed_measurements_cannot_be_assigned_to_clean_windows"), None
    last = window_index == len(windows) - 1

    def belongs(row):
        relative = row["time"] - origin
        return start <= relative and (relative < end or last and relative == end)

    def select(original):
        selected = [(i, r) for i, r in enumerate(original) if belongs(r)]
        return ([i for i, _ in selected],
                [{**r, "t_rel_s": r["time"] - (origin + start)} for _, r in selected])

    aggregate_indices, aggregate_rows = select(rows)
    cfg = {**run.get("summary", {}).get("settings", {}), **settings, "window_s": end - start}
    source_rows = run.get("measurement", {}).get("source_samples")
    source_indices = None
    if isinstance(source_rows, Mapping):
        if not source_rows or any(not _text(s) or not isinstance(rs, list) for s, rs in source_rows.items()):
            return _unavailable("invalid_saved_source_membership"), None
        declared = run.get("config", {}).get("sources")
        if declared and sorted(s["id"] for s in declared) != sorted(source_rows):
            return _unavailable("declared_and_measured_source_identity_mismatch"), None
        source_indices, selected_sources = {}, {}
        for sid, original in source_rows.items():
            if any(not isinstance(r, Mapping) or not _finite(r.get("time"))
                   or r.get("source_id", sid) != sid for r in original):
                return _unavailable("source_identity_or_timestamp_inconsistent"), None
            source_indices[sid], selected_sources[sid] = select(original)
        summary = summarize_sources(selected_sources, cfg)
        fit_rows = summary["aggregate_samples"]
        original_by_key = {_row_key(r): i for i, r in zip(aggregate_indices, aggregate_rows)}
        if len(original_by_key) != len(aggregate_rows) or any(_row_key(r) not in original_by_key for r in fit_rows):
            return _unavailable("saved_aggregate_and_source_row_identity_mismatch"), None
        aggregate_indices = [original_by_key[_row_key(r)] for r in fit_rows]
        if len(fit_rows) != len(aggregate_rows):
            return _unavailable("saved_aggregate_and_source_coverage_mismatch"), None
    else:
        if run.get("config", {}).get("sources"):
            return _unavailable("per_source_rows_required_for_field_window"), None
        if any(r.get("source_id", "primary") != "primary" for r in aggregate_rows):
            return _unavailable("source_identity_inconsistent"), None
        summary = summarize_run(aggregate_rows, cfg)
        fit_rows = aggregate_rows
    remapped = _remap_summary(summary, aggregate_indices, source_indices)
    if remapped["accepted_indices"] != saved.get("accepted_indices"):
        return _unavailable("saved_window_accepted_rows_do_not_reproduce"), None
    accepted = [rows[i] for i in remapped["accepted_indices"]]
    record = {"status": "available", "reason": "recomputed_explicit_window",
              "run": run_id, "window": window_index, "source_ids": _source_ids(run),
              "nominal_start_s": start, "nominal_end_s": end,
              "actual_start_s": accepted[0]["time"] - origin if accepted else None,
              "actual_end_s": accepted[-1]["time"] - origin if accepted else None,
              "utc_interval": _interval([r["time"] for r in accepted]),
              "span_s": accepted[-1]["time"] - accepted[0]["time"] if accepted else None,
              "accepted_indices": remapped["accepted_indices"],
              "accepted_paths": remapped["accepted_paths"],
              "accepted_frame_indices": remapped["accepted_frame_indices"],
              "input_indices": aggregate_indices, "summary": remapped,
              "travel_context": deepcopy(run.get("config", {}).get("context", {}).get("travel")),
              "reset_context": deepcopy(run.get("config", {}).get("context", {}).get("reset")),
              "operating_state": deepcopy(run.get("config", {}).get("operating_state")),
              "selection_scope": "All selected rows in this saved nominal window, not a clipped whole-run fit"}
    quality = remapped["quality"]
    temporal = run.get("models", {}).get("time_series", {})
    events = list(temporal.get("events", []))
    for segment in temporal.get("segments", []):
        for boundary in segment.get("unresolved_boundaries", []):
            events.append({**boundary, "kind": "unresolved_change", "segment_id": segment.get("id")})
    overlapping_events = []
    if record["utc_interval"] is not None:
        lower, upper = (record["utc_interval"][key] for key in ("start_epoch_s", "end_epoch_s"))
        for event in events:
            bracket = event.get("time_interval") if isinstance(event, Mapping) else None
            if isinstance(bracket, (list, tuple)) and len(bracket) == 2 and all(_finite(t) for t in bracket):
                if (bracket[0] < upper and bracket[1] > lower
                        or bracket[0] == bracket[1] and lower <= bracket[0] <= upper):
                    overlapping_events.append(deepcopy(event))
    record["overlapping_motion_events"] = overlapping_events
    reason = None
    if remapped.get("primary_fit") is None:
        reason = "insufficient_clean_window_samples_or_span"
    elif quality["n_excluded"]:
        reason = "excluded_measurements_inside_requested_window"
    elif quality["local_shift_indices"]:
        reason = "source_position_shift_inside_requested_window"
    elif quality["duplicate_timestamp_indices"]:
        reason = "duplicate_timestamps_inside_requested_window"
    elif remapped.get("multi_star", {}).get("projection_eligible") is False:
        reason = "local_sources_do_not_support_common_translation"
    elif overlapping_events:
        reason = "motion_regime_event_inside_requested_window"
    elif record["span_s"] < cfg.get("min_window_span_s", 25.0):
        reason = "actual_window_span_below_required_minimum"
    if reason:
        record.update(status="unavailable", reason=reason)
    return record, fit_rows


def _window_seed(settings, key):
    payload = f"{settings.get('seed', 0)}:{key[0]}:{key[1]}".encode()
    return int.from_bytes(hashlib.sha256(payload).digest()[:8], "big") % (2 ** 32)

def _window_uncertainty(run, key, record, fit_rows, settings, checkpoint):
    """Reuse parent joint ensembles; never redraw a saved family member."""
    family = run.get("models", {}).get("motion_family")
    member_key = f"window:{key[1]}"
    if isinstance(family, Mapping):
        member = family.get("members", {}).get(member_key)
        if not isinstance(member, Mapping):
            return _unavailable("saved_motion_family_window_member_missing",
                                cross_comparison_covariance=_unavailable("matching_joint_family_member_required"))
        statistical = member.get("statistical", {})
        if statistical.get("status") == "available":
            originals = run["measurement"]["samples"]
            expected = [originals[i] for i in record["accepted_indices"]]

            def signatures(rows):
                if not isinstance(rows, list) or any(not isinstance(row, Mapping) for row in rows):
                    return None
                return [(row.get("time"), str(row["path"]) if row.get("path") is not None else None,
                         row.get("frame_index"), row.get("selected_index")) for row in rows]

            identity = signatures(expected)
            if signatures(member.get("accepted_rows")) != identity or signatures(statistical.get("accepted_rows")) != identity:
                return _unavailable("saved_motion_family_window_accepted_row_identity_mismatch",
                                    cross_comparison_covariance=_unavailable("saved_joint_ensemble_does_not_match_requested_rows"))
            local_indices = list(range(len(expected)))
            if (member.get("accepted_indices") != local_indices or statistical.get("accepted_indices") != local_indices
                    or any(row.get("index") != i for i, row in enumerate(member["accepted_rows"]))
                    or any(row.get("index") != i for i, row in enumerate(statistical["accepted_rows"]))):
                return _unavailable("saved_motion_family_window_row_indices_invalid",
                                    cross_comparison_covariance=_unavailable("saved_joint_ensemble_provenance_invalid"))
            if (not _text(family.get("draw_group")) or statistical.get("draw_group") != family["draw_group"]
                    or statistical.get("draw_indices") != family.get("draw_indices")
                    or statistical.get("family_member") != member_key):
                return _unavailable("saved_motion_family_joint_draw_provenance_mismatch",
                                    cross_comparison_covariance=_unavailable("saved_joint_ensemble_identity_required"))
        index_map = record["accepted_indices"]
        try:
            uncertainty = _remap_summary(member, index_map)
        except (IndexError, KeyError, TypeError):
            return _unavailable("saved_motion_family_window_row_indices_invalid",
                                cross_comparison_covariance=_unavailable("saved_joint_ensemble_provenance_invalid"))
        uncertainty["ensemble_source"] = "saved_motion_family"
        uncertainty["family_member"] = member_key
        if statistical.get("status") == "available":
            uncertainty["cross_comparison_covariance"] = {
                "status": "available", "scope": "Saved same-capture family members at aligned draw indices only",
                "draw_group": statistical.get("draw_group"), "draw_indices": statistical.get("draw_indices"),
                "available_members": family.get("available_members", [])}
        else:
            uncertainty["cross_comparison_covariance"] = _unavailable("saved_window_family_member_has_no_available_joint_ensemble")
        identity_scope = "Reuses the parent family window selection after accepted-frame identity checks; original measurement indices restored"
    else:
        local_settings = {**settings, "seed": _window_seed(settings, key)}
        uncertainty = estimate_motion(fit_rows, local_settings, checkpoint=checkpoint)
        index_map = record["input_indices"]
        uncertainty = _remap_summary(uncertainty, index_map)
        uncertainty["ensemble_source"] = "standalone_window_estimate"
        uncertainty["cross_comparison_covariance"] = _unavailable(
            "no_joint_family_for_whole_run_or_overlapping_window_statistics",
            scope="Local shared-OFF mappings reuse this cached ensemble; independence from other statistics of overlapping rows is not established")
        uncertainty["statistical"]["cross_trajectory_draws"] = (
            "Different standalone draw groups do not establish independence of overlapping observations; cross-comparison covariance unavailable")
        identity_scope = "Generated on exact local rows; no joint covariance claim with whole-run or overlapping-window ensembles"
    uncertainty.update(reference_key=list(key), original_accepted_indices=record["accepted_indices"],
                       input_index_map=index_map, draw_identity_scope=identity_scope)
    return uncertainty



def analyse_window_pairs(result, settings, checkpoint=None):
    """Project only explicit compatible mappings; cache every run/window draw set."""
    mappings = [(pair, mapping) for pair in result.get("pairs", [])
                for mapping in pair.get("window_pairs", [])]
    reuse = Counter((p.get("off"), m.get("off_window")) for p, m in mappings
                    if isinstance(m, Mapping) and type(m.get("off_window")) is int)
    cache, output = {}, []
    runs = result.get("runs", {})

    def evidence(key):
        if key not in cache:
            if checkpoint:
                checkpoint()
            record, fit_rows = _window_evidence(key[0], runs[key[0]], key[1], settings)
            if record["status"] == "available":
                record["uncertainty"] = _window_uncertainty(runs[key[0]], key, record, fit_rows, settings, checkpoint)
            cache[key] = record
        return cache[key]

    for pair, mapping in mappings:
        if checkpoint:
            checkpoint()
        row = {"on": pair.get("on"), "off": pair.get("off"),
               "mapping": deepcopy(mapping), "status": "unavailable", "projection": None,
               "prerequisites": PREREQUISITES[:2], "limitations": LIMITATIONS,
               "inference_scope": "conditional_local_window_not_demonstrated_correction"}
        output.append(row)
        if not isinstance(mapping, Mapping) or mapping.get("compatible") is not True or not _text(mapping.get("basis")):
            row["reason"] = "window_compatibility_and_observational_basis_not_explicit"
            continue
        if pair.get("on") not in runs or pair.get("off") not in runs:
            row["reason"] = "unknown_ON_or_OFF_run"
            continue
        reason = _local_compatibility(runs[pair["on"]], runs[pair["off"]])
        if reason:
            row["reason"] = reason
            continue
        on_key = (pair["on"], mapping.get("on_window"))
        off_key = (pair["off"], mapping.get("off_window"))
        if any(type(k[1]) is not int for k in (on_key, off_key)):
            row["reason"] = "window_indices_must_be_integers"
            continue
        on, off = evidence(on_key), evidence(off_key)
        row.update(on_evidence=on, off_evidence=off, off_reference_key=list(off_key),
                   off_reference_uses=reuse[off_key], reference_reused=reuse[off_key] > 1,
                   travel_context=deepcopy(mapping.get("travel_context")),
                   travel_position_inferred_from_time=False)
        if on["status"] != "available" or off["status"] != "available":
            row["reason"] = "on_or_off_window_unavailable"
            row["failed_window_reasons"] = {name: evidence_row["reason"] for name, evidence_row in (("on", on), ("off", off))
                                            if evidence_row["status"] != "available"}
            continue
        ai, bi = on["utc_interval"], off["utc_interval"]
        midpoint_difference = (ai["start_epoch_s"] + ai["end_epoch_s"] - bi["start_epoch_s"] - bi["end_epoch_s"]) / 2
        row["temporal_separation"] = {"on_minus_off_midpoint_s": midpoint_difference,
                                      "absolute_midpoint_separation_s": abs(midpoint_difference),
                                      "interval_gap_s": max(0.0, max(ai["start_epoch_s"], bi["start_epoch_s"]) -
                                                            min(ai["end_epoch_s"], bi["end_epoch_s"])),
                                      "simultaneous": False}
        projection = project_pair(on["summary"], off["summary"])
        row["projection"] = projection
        if projection.get("f_opt") is None:
            row["reason"] = projection["reason"]
            continue
        row.update(status="available", reason=projection["reason"],
                   physical_correction_identifiable=projection["identifiable_physical_correction"],
                   uncertainty=project_uncertainty(on["uncertainty"], off["uncertainty"],
                                                   projection["T"], projection["O"]))
        row["uncertainty"].update(off_reference_key=list(off_key), off_reference_uses=reuse[off_key],
                                  correlation_scope="Shared OFF draw indices are reused across all mappings; pairs are not independent trials")
        source_projections = {}
        for sid in on["summary"].get("per_source", {}):
            if sid in off["summary"].get("per_source", {}):
                source_projections[sid] = project_pair(on["summary"]["per_source"][sid],
                                                       off["summary"]["per_source"][sid])
        row["per_source_projections"] = source_projections
        row["per_source_projection_scope"] = "Separate source optima, not predictions at the common-translation optimum or an all-star guarantee"
    return output


def _statistical(uncertainty, native_vector):
    """Extract the joint native X/Y distribution without assuming channel order."""
    stat = uncertainty.get("statistical", {}) if isinstance(uncertainty, Mapping) else {}
    if not isinstance(stat, Mapping):
        return _unavailable("saved_joint_XY_statistical_uncertainty_unavailable")
    names = stat.get("channel_names", [])
    if stat.get("status") != "available" or not isinstance(names, (list, tuple)) or "x" not in names or "y" not in names:
        return _unavailable("saved_joint_XY_statistical_uncertainty_unavailable")
    ix = [names.index("x"), names.index("y")]
    covariance = stat.get("slope_covariance")
    draws = stat.get("slope_draws")
    if not all(_finite(v) for v in native_vector):
        return _unavailable("finite_native_point_estimate_required")
    try:
        covariance = np.asarray(covariance, dtype=np.float64)
        if covariance.shape != (len(names), len(names)) or not np.isfinite(covariance).all():
            return _unavailable("invalid_saved_joint_slope_covariance")
        covariance = covariance[np.ix_(ix, ix)]
        if not np.allclose(covariance, covariance.T, rtol=1e-8, atol=1e-12) or np.linalg.eigvalsh(covariance).min() < -1e-10:
            return _unavailable("invalid_saved_joint_slope_covariance")
        draws = np.asarray(draws, dtype=np.float64) if draws is not None else None
        if draws is not None and (draws.ndim != 2 or draws.shape[1] != len(names) or len(draws) < 2 or not np.isfinite(draws).all()):
            return _unavailable("invalid_saved_joint_slope_draws")
        estimate = np.asarray(stat.get("estimate"), dtype=np.float64)
        if estimate.shape != (len(names),) or not np.isfinite(estimate).all():
            return _unavailable("saved_uncertainty_estimator_identity_required")
        estimate = estimate[ix]
        if np.any(np.abs(estimate - native_vector) > np.maximum(5 * np.sqrt(np.maximum(np.diag(covariance), 0)), 1e-9)):
            return _unavailable("point_fit_and_uncertainty_estimator_or_basis_disagree")
    except (TypeError, ValueError, IndexError):
        return _unavailable("invalid_saved_joint_statistical_uncertainty")
    selected_draws = draws[:, ix] + np.asarray(native_vector) - estimate if draws is not None else None
    return {"status": "available", "channel_names": ["x", "y"],
            "saved_estimate": estimate.tolist(), "point_estimate": list(native_vector),
            "slope_covariance": covariance.tolist(),
            "slope_draws": selected_draws.tolist() if selected_draws is not None else None,
            "ci95": np.percentile(selected_draws, [2.5, 97.5], axis=0).T.tolist() if selected_draws is not None and len(selected_draws) >= 100 else None,
            "method": stat.get("method"), "draw_group": stat.get("draw_group"),
            "draw_indices": deepcopy(stat.get("draw_indices")), "seed": stat.get("seed"),
            "scope": "Saved joint statistical uncertainty only; no registration, method, scale or physical systematics inferred"}


def _angular(native_vector, native_uncertainty, calibration):
    if not isinstance(calibration, Mapping):
        return _unavailable("explicit_2x2_angular_calibration_missing")
    if calibration.get("unit") != "arcsec_per_pixel":
        return _unavailable("angular_calibration_unit_must_be_arcsec_per_pixel")
    if calibration.get("basis") != "tangent_east_north":
        return _unavailable("angular_calibration_basis_must_be_tangent_east_north")
    if not _text(calibration.get("source")):
        return _unavailable("angular_calibration_source_missing")
    raw_matrix = calibration.get("matrix")
    try:
        if (not isinstance(raw_matrix, (list, tuple, np.ndarray)) or len(raw_matrix) != 2
                or any(not isinstance(row, (list, tuple, np.ndarray)) or len(row) != 2
                       or not all(_finite(value) for value in row) for row in raw_matrix)):
            return _unavailable("angular_calibration_matrix_invalid")
        matrix = np.asarray(raw_matrix, dtype=np.float64)
        if matrix.shape != (2, 2) or not np.isfinite(matrix).all():
            return _unavailable("angular_calibration_matrix_invalid")
        singular = np.linalg.svd(matrix, compute_uv=False)
        if singular[-1] <= np.finfo(np.float64).eps * singular[0] or singular[0] == 0:
            return _unavailable("angular_calibration_matrix_singular")
        vector = matrix @ np.asarray(native_vector, dtype=np.float64)
        if not np.isfinite(vector).all():
            return _unavailable("nonfinite_angular_velocity")
    except (TypeError, ValueError, np.linalg.LinAlgError):
        return _unavailable("angular_calibration_matrix_invalid")
    uncertainty = _unavailable("native_joint_statistical_uncertainty_unavailable")
    if native_uncertainty["status"] == "available":
        covariance = matrix @ np.asarray(native_uncertainty["slope_covariance"]) @ matrix.T
        saved_draws = native_uncertainty.get("slope_draws")
        draws = np.asarray(saved_draws) @ matrix.T if saved_draws is not None else None
        uncertainty = {**deepcopy(native_uncertainty), "channel_names": ["east", "north"],
                       "saved_estimate": (matrix @ np.asarray(native_uncertainty["saved_estimate"])).tolist(),
                       "point_estimate": vector.tolist(),
                       "slope_covariance": covariance.tolist(),
                       "slope_draws": draws.tolist() if draws is not None else None,
                       "ci95": np.percentile(draws, [2.5, 97.5], axis=0).T.tolist() if draws is not None and len(draws) >= 100 else None,
                       "unit": "arcsec/s", "scope": "Statistical only, conditional on supplied angular matrix; numeric scale/orientation systematic uncertainty unavailable"}
    return {"status": "available", "reason": "sourced_matrix_conversion",
            "vector": vector.tolist(), "norm": float(np.linalg.norm(vector)),
            "unit": "arcsec/s", "basis": "tangent_east_north", "matrix": matrix.tolist(),
            "source": calibration["source"], "uncertainty_note": calibration.get("uncertainty_note"),
            "uncertainty": uncertainty, "calibration_systematic_uncertainty": _unavailable("no_numeric_calibration_error_model_supplied")}


def _record(source, run_id, run, references):
    config, summary = run.get("config", {}), run.get("summary", {})
    context = deepcopy(config.get("context", {}))
    geometry = _geometry(run)
    camera_rows = run.get("manifest", {}).get("frames", [])
    if not any(_finite(row.get("exposure")) for row in camera_rows):
        camera_rows = run.get("measurement", {}).get("samples", [])
    if not any(_finite(row.get("exposure")) for row in camera_rows):
        source_rows = run.get("measurement", {}).get("source_samples", {})
        camera_rows = next(iter(source_rows.values()), []) if isinstance(source_rows, Mapping) else []
    camera_settings = {key: sorted({float(row[key]) for row in camera_rows if _finite(row.get(key))}) or None
                       for key in ("exposure", "gain")}
    camera_settings["scope"] = "Known capture header/selected measurement snapshots, not unrecorded observing conditions"
    facts = {"session_id": source["session_id"], "epoch": config.get("epoch"),
             "platform_id": config.get("platform_id"), "platform_definition": source.get("platforms", {}).get(config.get("platform_id")),
             **{key: context.get(key) for key in CONTEXT_KEYS},
             "operating_state": deepcopy(config.get("operating_state")),
             "image_geometry": list(geometry) if geometry else None,
             "angular_calibration": deepcopy(config.get("angular_calibration")),
             "camera_settings": camera_settings,
             "other_reported_context": {key: value for key, value in context.items()
                                        if key not in CONTEXT_KEYS and key != "cross_run_uncertainty"},
             "measurement_method": run.get("measurement", {}).get("measurement_method"),
             "state": config.get("state"), "source_ids": _source_ids(run)}
    method = summary.get("multi_star", {}).get("mode")
    basis = "common_translation" if method == "multi_star" or len(facts["source_ids"]) > 1 else "single_star"
    record_id = f"{source['id']}:{run_id}"
    fit = summary.get("primary_fit") or {}
    vector = [fit.get("vx_px_s"), fit.get("vy_px_s")]
    native_uncertainty = _statistical(run.get("models", {}).get("uncertainty", {}), vector)
    reason = _coordinate_reason(run)
    if not all(_finite(v) for v in vector):
        reason = reason or "finite_saved_primary_velocity_unavailable"
    native = _unavailable(reason) if reason else {"status": "available", "vector": vector,
                                                "norm": math.hypot(*vector), "unit": "px/s",
                                                "basis": "native_image", "uncertainty": native_uncertainty}
    angular = (_angular(vector, native_uncertainty, config.get("angular_calibration"))
               if native["status"] == "available" else _unavailable("native_motion_basis_unavailable"))
    accepted = {"indices": deepcopy(summary.get("accepted_indices", [])),
                "paths": deepcopy(summary.get("accepted_paths", [])),
                "frame_indices": deepcopy(summary.get("accepted_frame_indices", []))}
    identity = {"directory": run.get("manifest", {}).get("directory", config.get("path")),
                "time_origin": summary.get("time_origin"), **accepted}
    evidence_key = _hash(identity) if identity["directory"] or any(p is not None for p in accepted["paths"]) else None
    start, end = summary.get("accepted_start_s"), summary.get("accepted_end_s")
    origin = summary.get("time_origin")
    times = [origin + start, origin + end] if all(_finite(v) for v in (origin, start, end)) else []
    return {"id": record_id, "run": run_id, "source": {k: v for k, v in source.items() if k != "platforms"},
            "status": native["status"], "reason": native.get("reason", "saved_native_motion_description"),
            "context": facts, "context_id": _hash(facts)[:20], "declared_context": context,
            "unknown_context": [key for key, value in facts.items() if value is None],
            "measurement_basis": basis, "native": native, "angular": angular,
            "accepted_rows": accepted, "utc_interval": _interval(times), "evidence_key": evidence_key,
            "quality": deepcopy(summary.get("quality", {})),
            "coverage": {"capture_sample_span_s": summary.get("capture_sample_span_s"),
                         "accepted_span_s": fit.get("span_s"), "n": fit.get("n"),
                         "selected_frames": run.get("measurement", {}).get("selection", {}).get("selected_frame_count"),
                         "dense_guarantee": False},
            "shared_reference_keys": sorted(references),
            "scope": "Saved run fit and actual accepted-row evidence; no raw remeasurement, causal effect or uninterrupted-performance claim"}


def _references(dataset, source_id):
    by_run, uses = defaultdict(set), defaultdict(list)
    for pair in dataset.get("pairs", []):
        if not _text(pair.get("on")) or not _text(pair.get("off")):
            continue
        if pair.get("projection") is not None:
            key = f"{source_id}:{pair['off']}:whole"
            by_run[pair["on"]].add(key)
            uses[key].append({"on": f"{source_id}:{pair['on']}", "scope": "whole_run"})
    for window in dataset.get("models", {}).get("window_pairs", []):
        if window.get("status") != "available" or not _text(window.get("on")) or not _text(window.get("off")):
            continue
        reference = window.get("off_reference_key")
        if not isinstance(reference, (list, tuple)) or len(reference) != 2 or type(reference[1]) is not int:
            continue
        key = f"{source_id}:{window['off']}:window:{reference[1]}"
        by_run[window["on"]].add(key)
        uses[key].append({"on": f"{source_id}:{window['on']}",
                          "on_window": window.get("mapping", {}).get("on_window"),
                          "scope": "evaluated_explicit_window"})
    return by_run, uses


def _delta_uncertainty(a, b, coordinate):
    ua, ub = a[coordinate].get("uncertainty", {}), b[coordinate].get("uncertainty", {})
    if ua.get("status") != "available" or ub.get("status") != "available":
        return _unavailable("joint_statistical_uncertainty_missing_in_one_or_both_runs")
    ma, mb = (r["declared_context"].get("cross_run_uncertainty", {}) for r in (a, b))
    if not isinstance(ma, Mapping) or not isinstance(mb, Mapping) or ma != mb or not _text(ma.get("basis")):
        return _unavailable("cross_run_statistical_dependence_not_established",
                            prerequisite="Matching sourced context.cross_run_uncertainty declarations; disjoint times alone do not prove independence")
    kind = ma.get("kind")
    da, db = ua.get("slope_draws"), ub.get("slope_draws")
    delta_draws = None
    if kind == "joint_draws":
        if (da is None or db is None or len(da) != len(db) or not _text(ua.get("draw_group"))
                or ua.get("draw_group") != ub.get("draw_group") or ua.get("draw_indices") is None
                or ua.get("draw_indices") != ub.get("draw_indices")):
            return _unavailable("aligned_joint_cross_run_draws_required")
        delta_draws = np.asarray(db) - np.asarray(da)
        covariance = np.cov(delta_draws, rowvar=False)
    elif kind == "independent":
        shared_paths = set(p for p in a["accepted_rows"]["paths"] if p is not None) & set(p for p in b["accepted_rows"]["paths"] if p is not None)
        if shared_paths or ua.get("draw_group") is not None and ua.get("draw_group") == ub.get("draw_group"):
            return _unavailable("independence_declaration_contradicted_by_shared_measurements_or_draw_group")
        covariance = np.asarray(ua["slope_covariance"]) + np.asarray(ub["slope_covariance"])
        if da is not None and db is not None:
            seed = int(_hash([a["id"], b["id"], coordinate])[:8], 16)
            rng = np.random.default_rng(seed)
            count = min(len(da), len(db))
            delta_draws = np.asarray(db)[rng.integers(len(db), size=count)] - np.asarray(da)[rng.integers(len(da), size=count)]
    else:
        return _unavailable("unsupported_cross_run_dependence_declaration")
    return {"status": "available", "method": f"saved_joint_axis_distributions_{kind}",
            "basis": ma["basis"], "unit": a[coordinate]["unit"],
            "delta_covariance": covariance.tolist(),
            "delta_draws": delta_draws.tolist() if delta_draws is not None else None,
            "ci95": np.percentile(delta_draws, [2.5, 97.5], axis=0).T.tolist() if delta_draws is not None and len(delta_draws) >= 100 else None,
            "scope": "Conditional statistical difference only; context changes and calibration/method systematics are not causal or included"}


def _compare(a, b, explicit_repeat=False):
    out = {"a": a["id"], "b": b["id"], "status": "unavailable",
           "interpretation": "descriptive_B_minus_A_not_causal", "pooled": False,
           "context_a": a["context_id"], "context_b": b["context_id"],
           "context_differences": {k: {"a": a["context"].get(k), "b": b["context"].get(k)}
                                   for k in a["context"] if a["context"].get(k) != b["context"].get(k)},
           "shared_reference_keys": sorted(set(a["shared_reference_keys"]) & set(b["shared_reference_keys"]))}
    if a["status"] != "available" or b["status"] != "available":
        return {**out, "reason": "one_or_both_motion_records_unavailable"}
    if a["context"].get("state") not in ("ON", "OFF") or a["context"].get("state") != b["context"].get("state"):
        return {**out, "reason": "campaign_difference_requires_matching_known_tracking_states"}
    if a["measurement_basis"] != b["measurement_basis"]:
        return {**out, "reason": "single_source_and_common_translation_are_different_measurement_bases"}
    if a["evidence_key"] is not None and a["evidence_key"] == b["evidence_key"]:
        return {**out, "reason": "same_measurement_evidence_not_an_independent_repeat"}
    ca, cb = a["context"], b["context"]
    if a["angular"]["status"] == b["angular"]["status"] == "available":
        coordinate = "angular"
    else:
        known_camera = _text(ca.get("camera_id")) and ca.get("camera_id") == cb.get("camera_id")
        known_optics = _text(ca.get("optics_id")) and ca.get("optics_id") == cb.get("optics_id")
        same_local_epoch = ca["session_id"] == cb["session_id"] and _text(ca.get("epoch")) and ca["epoch"] == cb.get("epoch")
        marked_basis = _text(ca.get("native_basis_id")) and ca["native_basis_id"] == cb.get("native_basis_id")
        explicit_local = explicit_repeat and same_local_epoch
        geometry_known = ca["image_geometry"] is not None and ca["image_geometry"] == cb["image_geometry"]
        known_basis_conflict = (ca.get("native_basis_id") is not None and cb.get("native_basis_id") is not None
                                and ca["native_basis_id"] != cb["native_basis_id"])
        camera_conflict = (ca.get("camera_id") is not None and cb.get("camera_id") is not None
                           and ca["camera_id"] != cb["camera_id"])
        optics_conflict = (ca.get("optics_id") is not None and cb.get("optics_id") is not None
                           and ca["optics_id"] != cb["optics_id"])
        if not geometry_known or known_basis_conflict or camera_conflict or optics_conflict or not ((known_camera and known_optics and (same_local_epoch or marked_basis)) or explicit_local):
            return {**out, "reason": "compatible_native_camera_optics_orientation_not_established_and_angular_calibration_missing",
                    "angular_unavailable": {"a": a["angular"].get("reason"), "b": b["angular"].get("reason")}}
        coordinate = "native"
    av, bv = np.asarray(a[coordinate]["vector"]), np.asarray(b[coordinate]["vector"])
    difference = bv - av
    travel_a, travel_b = ca.get("travel"), cb.get("travel")
    travel_status = ("matched_explicit_observed_context" if travel_a == travel_b else "different_explicit_observed_contexts") if travel_a is not None and travel_b is not None else "unavailable_unknown_physical_travel"
    out.update(status="available", reason="compatible_descriptive_motion_vectors",
               coordinate_basis=a[coordinate]["basis"], unit=a[coordinate]["unit"],
               vector_a=av.tolist(), vector_b=bv.tolist(), delta_vector=difference.tolist(),
               delta_vector_norm=float(np.linalg.norm(difference)),
               norm_change=b[coordinate]["norm"] - a[coordinate]["norm"],
               worst_absolute_axis_change=float(np.max(np.abs(bv)) - np.max(np.abs(av))),
               uncertainty=_delta_uncertainty(a, b, coordinate),
               repeatability_scope="descriptive_within_recorded_context_only" if not out["context_differences"] else "between_context_difference_not_controlled_repeatability",
               travel_assessment={"status": travel_status, "a": travel_a, "b": travel_b, "elapsed_time_is_position": False},
               independent_trials=False if out["shared_reference_keys"] else None)
    return out


def analyse_campaign(result, imported_results, settings, checkpoint=None):
    """Describe compatible saved motion without pooling heterogeneous contexts."""
    if str(settings.get("mode", result.get("mode", "QUICK"))).upper() != "CAMPAIGN":
        return {"status": "not_requested", "reason": "campaign_mode_not_requested",
                "prerequisites": PREREQUISITES, "limitations": LIMITATIONS}
    maximum = settings.get("campaign_max_comparisons", 4096)
    if type(maximum) is not int or maximum < 0:
        raise ValueError("campaign_max_comparisons must be a nonnegative integer")
    datasets = [("current", result, None, None)]
    withheld, seen_hashes = [], set()
    for index, imported in enumerate(imported_results):
        if checkpoint:
            checkpoint()
        if not isinstance(imported, Mapping) or not isinstance(imported.get("result"), Mapping):
            withheld.append({"source": index, "reason": "invalid_imported_result_wrapper"})
            continue
        digest = imported.get("sha256")
        if not _text(imported.get("path")) or not isinstance(digest, str) or len(digest) != 64 or any(c not in "0123456789abcdefABCDEF" for c in digest):
            withheld.append({"source": index, "reason": "import_identity_path_and_sha256_required"})
            continue
        digest = digest.lower()
        if digest in seen_hashes:
            withheld.append({"source": index, "reason": "duplicate_imported_result_hash_not_independent_evidence", "sha256": digest})
            continue
        if imported["result"].get("status") != "complete":
            withheld.append({"source": index, "reason": "imported_result_not_complete"})
            continue
        seen_hashes.add(digest)
        datasets.append((f"import_{index}", imported["result"], imported["path"], digest))
    records, contexts, reference_uses, explicit_repeats = [], {}, defaultdict(list), set()
    for source_id, dataset, path, digest in datasets:
        if checkpoint:
            checkpoint()
        source = {"id": source_id, "session_id": dataset.get("session_id"), "path": path, "sha256": digest,
                  "imported": source_id != "current", "input_status": dataset.get("status"),
                  "integrity_scope": "Parent-supplied completed result identity; raw data not re-read" if path else "Current pipeline saved measurement evidence",
                  "platforms": dataset.get("platforms", {})}
        run_references, uses = _references(dataset, source_id)
        for key, values in uses.items():
            reference_uses[key].extend(values)
        for repeat in dataset.get("repeats", []):
            if repeat.get("compatible") is True and _text(repeat.get("basis")):
                explicit_repeats.add(frozenset((f"{source_id}:{repeat.get('a')}", f"{source_id}:{repeat.get('b')}")))
        for run_id, run in dataset.get("runs", {}).items():
            if checkpoint:
                checkpoint()
            record = _record(source, run_id, run, run_references[run_id])
            records.append(record)
            entry = contexts.setdefault(record["context_id"], {"id": record["context_id"], "facts": record["context"],
                                                               "unknowns": record["unknown_context"], "records": []})
            entry["records"].append(record["id"])
    requested = len(records) * (len(records) - 1) // 2
    comparisons = []
    if requested > maximum:
        coverage = _unavailable("campaign_pair_count_exceeds_explicit_budget",
                                requested_comparisons=requested, maximum_comparisons=maximum,
                                computed_comparisons=0, truncated=False)
        withheld.append(dict(coverage))
    else:
        for i, a in enumerate(records):
            for b in records[i + 1:]:
                if checkpoint:
                    checkpoint()
                comparisons.append(_compare(a, b, frozenset((a["id"], b["id"])) in explicit_repeats))
        coverage = {"status": "available", "requested_comparisons": requested,
                    "maximum_comparisons": maximum, "computed_comparisons": len(comparisons),
                    "truncated": False}
    withheld.extend({"a": c["a"], "b": c["b"], "reason": c["reason"]}
                    for c in comparisons if c["status"] != "available")
    available = any(r["status"] == "available" for r in records)
    return {"status": "available" if available else "unavailable",
            "reason": "context_separated_descriptive_campaign" if available else "no_usable_saved_motion_records",
            "prerequisites": PREREQUISITES, "limitations": LIMITATIONS,
            "contexts": list(contexts.values()), "records": records, "comparisons": comparisons,
            "comparison_coverage": coverage,
            "withheld_reasons": withheld,
            "reference_reuse": [{"key": key, "uses": len(values), "used_by": values,
                                 "independent_trials": False if len(values) > 1 else None}
                                for key, values in reference_uses.items()],
            "identifiability": {"causal_effects": "not_identified_no_causal_pooling",
                                "adjustment_response": "See the separate controlled-intervention model; no duplicate fit here",
                                "repeatability": "Only compatible descriptive vectors and explicitly recorded context/travel matches",
                                "independent_trial_count": None,
                                "unresolved_context": [r["id"] for r in records if r["unknown_context"]]},
            "parameters": {"mode": "CAMPAIGN", "cross_run_uncertainty_requires_explicit_basis": True,
                           "campaign_max_comparisons": maximum,
                           "angular_calibration_unit": "arcsec_per_pixel", "angular_basis": "tangent_east_north"}}
