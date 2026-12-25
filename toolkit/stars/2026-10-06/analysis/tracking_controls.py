"""Recorded local interventions, control-resolution-aware trials, and design advice.

No image-axis to compass/tilt conversion is made. The response is learned only
from repeated, explicitly compatible interventions. Bounds and confirmations
are independent operator evidence; this module neither establishes mechanical
safety nor actuates anything. The convex support domain is stricter than a box:
untested combinations of separately tested adjustments are not extrapolated.
"""
from __future__ import annotations

import hashlib
import itertools
import math
from collections import Counter
from collections.abc import Mapping
from numbers import Real

import numpy as np


CONTROL_FIELDS = frozenset(("unit", "increment", "current_value", "current_confirmed",
    "min_value", "max_value", "safe_limits_confirmed", "positive_direction", "source",
    "max_trial_change", "measurement_uncertainty", "capture_cost_s", "reset_cost_s"))
INTERVENTION_FIELDS = frozenset(("id", "baseline_runs", "changed_runs", "changes",
    "compatible", "basis", "settled", "travel_matched", "nuisance_unchanged"))
MAPPING_FIELDS = frozenset(("control", "confirmed", "source", "current_physical_speed",
    "physical_speed_per_control_unit", "unit", "min_value", "max_value"))
LIMITATIONS = [
    "Local measured response only; not a universal alignment law or full-travel optimum.",
    "Image drift cannot distinguish atmospheric, optical, structural, or mechanical causes.",
    "Reported compatibility, active state, safe limits, marks and settling are external evidence, not software certification.",
    "No automatic actuation, compass inference, cure prescription, or structural-safety claim.",
    "Observed repeat/method envelopes are not confidence intervals; incomplete joint draws do not justify worst-field uncertainty.",
]


def _number(value):
    if isinstance(value, bool) or not isinstance(value, Real):
        return None
    value = float(value)
    return value if math.isfinite(value) else None


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _map(value):
    return value if isinstance(value, Mapping) else {}


def _fields(value, allowed, where):
    if not isinstance(value, Mapping):
        raise ValueError(f"{where}: expected an object")
    unknown = set(value) - allowed
    if unknown:
        raise ValueError(f"{where}: unknown fields {sorted(unknown)}")


def _optional_number(value, where, *, positive=False, nonnegative=False):
    if value is None:
        return None
    number = _number(value)
    if number is None or positive and number <= 0 or nonnegative and number < 0:
        raise ValueError(f"{where}: expected finite {'positive ' if positive else 'nonnegative ' if nonnegative else ''}number or null")
    return number


def _confirmation(value, where):
    if value is not None and type(value) is not bool:
        raise ValueError(f"{where}: expected true, false or null")
    return value


def validate_controls(config):
    """Return normalized controls/interventions/mapping; never infer confirmations.

    Unknown scientific prerequisites may be omitted/null. Malformed values or
    run references are configuration errors. Scientifically insufficient repeat
    counts are retained and explicitly withheld by analyse_controls.
    """
    config = _map(config)
    raw = config.get("controls", {})
    if not isinstance(raw, Mapping):
        raise ValueError("controls: expected an object")
    controls = {}
    for name, control in raw.items():
        if not _text(name):
            raise ValueError("controls: nonempty control names required")
        _fields(control, CONTROL_FIELDS, f"controls.{name}")
        if not _text(control.get("unit")):
            raise ValueError(f"controls.{name}.unit: explicit unit required")
        normalized = {"unit": control["unit"]}
        for key in ("increment", "current_value", "min_value", "max_value", "max_trial_change",
                    "measurement_uncertainty", "capture_cost_s", "reset_cost_s"):
            normalized[key] = _optional_number(control.get(key), f"controls.{name}.{key}",
                positive=key in ("increment", "max_trial_change"),
                nonnegative=key in ("measurement_uncertainty", "capture_cost_s", "reset_cost_s"))
        for key in ("current_confirmed", "safe_limits_confirmed"):
            normalized[key] = _confirmation(control.get(key), f"controls.{name}.{key}")
        for key in ("positive_direction", "source"):
            if control.get(key) is not None and not _text(control[key]):
                raise ValueError(f"controls.{name}.{key}: nonempty text or null required")
            normalized[key] = control.get(key)
        lo, hi = normalized["min_value"], normalized["max_value"]
        if lo is not None and hi is not None and lo >= hi:
            raise ValueError(f"controls.{name}: min_value must be less than max_value")
        controls[name] = normalized
    raw_interventions = config.get("interventions", [])
    if not isinstance(raw_interventions, list):
        raise ValueError("interventions: expected a list")
    runs = config.get("runs")
    known_runs = set(runs) if isinstance(runs, Mapping) else {
        r.get("id") for r in runs if isinstance(r, Mapping) and _text(r.get("id"))
    } if isinstance(runs, list) else None
    interventions, seen = [], set()
    for index, intervention in enumerate(raw_interventions):
        root = f"interventions.{index}"
        _fields(intervention, INTERVENTION_FIELDS, root)
        iid = intervention.get("id")
        if not _text(iid) or iid.casefold() in seen:
            raise ValueError(f"{root}: distinct nonempty id required")
        seen.add(iid.casefold())
        item = {"id": iid}
        for key in ("baseline_runs", "changed_runs"):
            ids = intervention.get(key)
            if not isinstance(ids, list) or not all(_text(rid) for rid in ids) or len(set(ids)) != len(ids):
                raise ValueError(f"{root}.{key}: distinct run ids required")
            if known_runs is not None and any(rid not in known_runs for rid in ids):
                raise ValueError(f"{root}.{key}: unknown run id")
            item[key] = list(ids)
        if set(item["baseline_runs"]) & set(item["changed_runs"]):
            raise ValueError(f"{root}: baseline and changed captures must be distinct")
        changes = intervention.get("changes")
        if not isinstance(changes, Mapping) or not changes:
            raise ValueError(f"{root}.changes: recorded control deltas required")
        item["changes"] = {}
        for name, change in changes.items():
            if name not in controls:
                raise ValueError(f"{root}.changes: unknown control {name!r}")
            _fields(change, frozenset(("value", "unit", "uncertainty")), f"{root}.changes.{name}")
            delta = _optional_number(change.get("value"), f"{root}.changes.{name}.value")
            if delta is None or delta == 0 or change.get("unit") != controls[name]["unit"]:
                raise ValueError(f"{root}.changes.{name}: nonzero actual delta in the control's exact unit required")
            item["changes"][name] = {"value": delta, "unit": change["unit"],
                "uncertainty": _optional_number(change.get("uncertainty"), f"{root}.changes.{name}.uncertainty", nonnegative=True)}
        for key in ("compatible", "settled", "travel_matched", "nuisance_unchanged"):
            item[key] = _confirmation(intervention.get(key), f"{root}.{key}")
        if intervention.get("basis") is not None and not _text(intervention["basis"]):
            raise ValueError(f"{root}.basis: nonempty text or null required")
        item["basis"] = intervention.get("basis")
        interventions.append(item)
    mapping = config.get("physical_speed_mapping")
    if mapping is not None:
        _fields(mapping, MAPPING_FIELDS, "physical_speed_mapping")
        name = mapping.get("control")
        if not isinstance(name, str) or name not in controls or mapping.get("unit") != controls[name]["unit"]:
            raise ValueError("physical_speed_mapping: known control and matching control unit required")
        normalized = {"control": name, "unit": mapping["unit"],
            "confirmed": _confirmation(mapping.get("confirmed"), "physical_speed_mapping.confirmed"),
            "source": mapping.get("source")}
        if normalized["source"] is not None and not _text(normalized["source"]):
            raise ValueError("physical_speed_mapping.source: nonempty text or null required")
        for key in ("current_physical_speed", "physical_speed_per_control_unit", "min_value", "max_value"):
            normalized[key] = _optional_number(mapping.get(key), f"physical_speed_mapping.{key}", positive=key == "current_physical_speed")
        if normalized["physical_speed_per_control_unit"] == 0:
            raise ValueError("physical_speed_mapping.physical_speed_per_control_unit: nonzero signed slope required")
        lo, hi = normalized["min_value"], normalized["max_value"]
        if lo is not None and hi is not None and lo >= hi:
            raise ValueError("physical_speed_mapping: min_value must be less than max_value")
        mapping = normalized
    return {"controls": controls, "interventions": interventions, "physical_speed_mapping": mapping}


def _guard(name, passed, evidence, paths):
    return {"name": name, "status": "unknown" if passed is None else "passed" if passed else "failed",
            "evidence": evidence, "paths": paths}


def stopping_rules(target=None):
    return {
        "proceed_with_imaging": ["Compatible unchanged-state repeats and every observed source/window meet the stated per-axis target; available uncertainty bounds must also pass.",
            "Inspect one intended imaging exposure for actual sharpness/framing, at independently confirmed safe marked travel. Sparse drift samples do not prove exposure sharpness."],
        "insufficient_evidence_to_adjust": ["Withhold numeric changes when current state, increment, response/mapping range, units, compatibility, rank, noise, or independent safe limits are unknown or failed.",
            "Use one feasible discriminating experiment, not a guessed compass direction or a mechanical repair."],
        "conditions_too_poor": ["Pause calibration for unresolved identity loss, clouds/transparency change, saturation bias, excessive profile changes, wind/seeing variation, or too few usable timed samples.",
            "Resume only after one unchanged marked interval yields eligible sources and stable conditions; never tune against excluded or changing-condition samples."],
        "stop_or_revert_trial": ["Stop before a confirmed travel boundary, any unsafe contact/traction/load behavior, or loss of the safe marked interval; software does not establish those limits.",
            "Stop for source loss, poor conditions, camera/recentering changes, failed settling or an unlogged reset; do not reinterpret these as an adjustment response.",
            "Revert manually to the confirmed baseline if any tracked out-of-target axis worsens, repeat variation exceeds the predeclared tolerance, or predictions fail the verification captures.",
            "After reversion, allow recorded settling/reset procedure and verify the baseline rather than assuming backlash-free return."],
        "target_px_s": target, "actuation": "none; only explicitly permitted recorded control changes are applied manually, preferably one variable at a time"}


def _control_prerequisites(name, control):
    needed = []
    for field in ("increment", "current_value", "min_value", "max_value", "source", "positive_direction"):
        if control.get(field) is None:
            needed.append(f"controls.{name}.{field}")
    for field in ("current_confirmed", "safe_limits_confirmed"):
        if control.get(field) is not True:
            needed.append(f"controls.{name}.{field}=true")
    current, lo, hi = (control.get(k) for k in ("current_value", "min_value", "max_value"))
    if all(v is not None for v in (current, lo, hi)) and not lo <= current <= hi:
        needed.append(f"controls.{name}.current_value within independent safe limits")
    return needed


def _psf_comparison_comparable(run, sid, comparison):
    """A PSF-vs-moment motion check vetoes only when it describes the same rows.

    PSF fits are refused on saturated profiles, so on saturated stars the PSF
    subset is a brightness-selected minority (often cloud-dimmed frames over a
    sub-second baseline). Comparing that slope with the full-run moment slope
    measures local wander, not method disagreement. Require an available
    comparison covering at least half of the primary usable rows and half of
    their time span; otherwise the comparison is unavailable, never a veto.
    """
    if comparison.get("status") != "available" or _map(comparison.get("diagnostics")).get("failures"):
        return False
    measurement = _map(run.get("measurement"))
    groups = _map(measurement.get("source_samples"))
    rows = groups.get(sid) if groups and sid is not None else measurement.get("samples", [])
    if not isinstance(rows, list):
        return False
    usable = [index for index, row in enumerate(rows) if isinstance(row, Mapping) and row.get("usable")]
    accepted = [index for index in comparison.get("accepted_indices", []) if isinstance(index, int)
                and 0 <= index < len(rows)]
    if len(usable) < 2 or len(accepted) < 2 or len(accepted) < 0.5 * len(usable):
        return False
    def span(indices):
        times = [_number(_map(rows[i]).get("time")) for i in indices]
        times = [t for t in times if t is not None]
        return max(times) - min(times) if len(times) >= 2 else 0.0
    full = span(usable)
    return full > 0 and span(accepted) >= 0.5 * full


def advanced_motion_failures(run, target, *, scalar=False):
    """Return concrete advanced-model contradictions, never infer a cause."""
    run, failures = _map(run), []
    models = _map(run.get("models"))
    per_source = _map(models.get("per_source"))
    for sid, entry in [(None, models), *per_source.items()]:
        entry = _map(entry)
        series = _map(entry.get("time_series"))
        if series.get("events"):
            failures.append({"source_id": sid, "kind": "motion_events", "evidence": series["events"]})
        if _map(series.get("sampling")).get("gaps"):
            failures.append({"source_id": sid, "kind": "unobserved_motion_gaps", "evidence": series["sampling"]["gaps"]})
        unresolved = _map(_map(series.get("segmentation")).get("detection_limits")).get("unresolved_boundary_indices")
        if unresolved:
            failures.append({"source_id": sid, "kind": "unresolved_motion_boundaries", "evidence": unresolved})
        comparison = _map(entry.get("psf_motion_comparison"))
        alternate = _map(comparison.get("fit")) if _psf_comparison_comparable(run, sid, comparison) else {}
        channels, slopes = alternate.get("channel_names"), alternate.get("slopes")
        summary = _map(run.get("summary"))
        if sid is not None:
            source_summary = _map(_map(summary.get("per_source")).get(sid))
            declared = _map(run.get("config")).get("sources")
            single_primary = sid == "primary" and not (
                isinstance(declared, list) and len(declared) >= 2)
            summary = summary if single_primary and not source_summary else source_summary
        primary = _map(summary.get("primary_fit"))
        if isinstance(channels, list) and isinstance(slopes, list) and "x" in channels and "y" in channels and len(channels) == len(slopes):
            before = [_number(primary.get(k)) for k in ("vx_px_s", "vy_px_s")]
            after = [_number(slopes[channels.index(k)]) for k in ("x", "y")]
            if all(value is not None for value in before + after) and target is not None:
                difference = max(abs(a - b) for a, b in zip(before, after))
                if difference > target / 2:
                    failures.append({"source_id": sid, "kind": "centroid_method_motion_disagreement",
                                     "axis_difference_px_s": difference, "threshold_px_s": target / 2})
    measurement = _map(run.get("measurement"))
    row_groups = _map(measurement.get("source_samples")) or {"primary": measurement.get("samples", [])}
    for sid, samples in row_groups.items():
        if not isinstance(samples, list):
            continue
        # Saturated moment rows veto unless this source's saturation-sensitivity
        # evidence passed. Residual flags from a PSF fit that was itself refused
        # because a Gaussian cannot describe the clipped core are not blend
        # evidence on those rows; candidate-detected blends always veto.
        saturation_ok = _map(_map(per_source.get(sid)).get("saturation_sensitivity")).get("status") == "passed"
        def row_flagged(row):
            flags = row.get("measurement_flags", [])
            if row.get("method_disagreement") is True or "multiple_source_candidates_or_blend" in flags:
                return True
            refused_saturated_psf = saturation_ok and "saturation_model_inconsistent_with_clipped_core" in flags
            if not refused_saturated_psf and any(flag in flags for flag in (
                    "blend_or_profile_substructure", "poor_spatial_profile_fit", "spatially_correlated_fit_residuals")):
                return True
            return (row.get("primary_method") != "psf" and "saturated_moment_possible_bias" in flags
                    and not saturation_ok)
        flagged = [row.get("frame_index", index) for index, row in enumerate(samples)
                   if isinstance(row, Mapping) and row.get("usable") and row_flagged(row)]
        if flagged:
            failures.append({"source_id": sid, "kind": "centroid_method_or_saturation_bias", "frame_indices": flagged,
                             "saturation_sensitivity": _map(_map(per_source.get(sid)).get("saturation_sensitivity")).get("status")})
    field = _map(models.get("field_motion"))
    if _map(field.get("quality")).get("complete_source_coverage") is False or any(
            _map(window).get("coverage_complete") is False for window in field.get("windows", [])):
        failures.append({"kind": "incomplete_observed_field_coverage"})
    if scalar and field.get("status") == "available":
        quality = _map(field.get("quality"))
        declared = _map(run.get("config")).get("sources")
        is_multi = isinstance(declared, list) and len(declared) >= 2
        if is_multi and quality.get("rigid_model_adequate_for_all_sources") is False:
            failures.append({"kind": "unmodeled_field_specific_motion", "evidence": quality})
        # A point omega alone has no detection significance. Instead require
        # exact observed-location derivative ranges to agree with the measured
        # individual source response within an exported descriptive tolerance.
        tolerance = target / 10 if target is not None else None
        fits = _map(_map(_map(run.get("summary")).get("multi_star")).get("shared_per_source_fits"))
        if fits:
            locations = _map(field.get("observed_locations"))
            for sid, fit in fits.items():
                predicted = _map(_map(locations.get(sid)).get("predicted_motion"))
                for axis, key in (("vx", "vx_px_s"), ("vy", "vy_px_s")):
                    bounds, measured = predicted.get(axis + "_range_px_s"), _number(_map(fit).get(key))
                    if isinstance(bounds, list) and len(bounds) == 2 and all(_number(v) is not None for v in bounds) and measured is not None:
                        mismatch = max(abs(v - measured) for v in bounds)
                        if tolerance is not None and mismatch > tolerance:
                            failures.append({"source_id": sid, "kind": "field_rotation_response_not_bounded_by_local_source_fits",
                                "axis": axis, "range_px_s": bounds, "measured_px_s": measured,
                                "axis_mismatch_px_s": mismatch, "descriptive_tolerance_px_s": tolerance})
    return failures


def advanced_target_pass(run, target):
    """Known field/CI failures veto imaging advice; missing CIs remain unknown."""
    models = _map(_map(run).get("models"))
    field_target = _map(_map(models.get("field_motion")).get("target"))
    if field_target and field_target.get("meets_point") is not True:
        return False
    members = _map(_map(models.get("motion_family")).get("members"))
    entries = [models, *_map(models.get("per_source")).values()]
    uncertainties = [_map(_map(entry).get("uncertainty")) for entry in entries]
    # The persisted family contains actual primary, star, window and star-window
    # estimates. A passing whole-run interval cannot hide a failing window CI.
    uncertainties.extend(_map(member) for member in members.values())
    for uncertainty in uncertainties:
        statistical = _map(uncertainty.get("statistical"))
        channels, intervals = statistical.get("channel_names"), statistical.get("ci95")
        if statistical.get("status") == "available" and isinstance(channels, list) and isinstance(intervals, list):
            for channel in ("x", "y"):
                if channel in channels and channels.index(channel) < len(intervals):
                    interval = intervals[channels.index(channel)]
                    if isinstance(interval, list) and len(interval) == 2 and all(_number(v) is not None for v in interval):
                        if max(abs(v) for v in interval) >= target:
                            return False
    return True


def quantize_speed_trial(result, multiplier, max_relative_change=.02):
    """Map a scalar prediction to a reachable local increment, or withhold it.

    The mapping is supplied, verified physical-speed calibration, not controller
    defaults. Its recorded domain (or the learned experimental domain) limits
    the trial separately from independently stated safe operating bounds.
    """
    try:
        normalized = validate_controls(result)
    except ValueError as error:
        return {"status": "unavailable", "reason": str(error), "prerequisites": ["valid controls/mapping schema"]}
    mapping = normalized["physical_speed_mapping"]
    if mapping is None:
        return {"status": "unavailable", "reason": "No independently verified active physical-speed control mapping.",
                "prerequisites": ["physical_speed_mapping", "achievable increment", "confirmed active state", "independent safe limits", "supported mapping range"]}
    name = mapping["control"]
    control = normalized["controls"][name]
    missing = _control_prerequisites(name, control)
    for key in ("current_physical_speed", "physical_speed_per_control_unit", "source"):
        if mapping.get(key) is None:
            missing.append(f"physical_speed_mapping.{key}")
    if mapping["confirmed"] is not True:
        missing.append("physical_speed_mapping.confirmed=true")
    lo, hi = mapping["min_value"], mapping["max_value"]
    model = _map(_map(result.get("models")).get("controls"))
    support = None
    if lo is None or hi is None:
        domain = _map(model.get("supported_range"))
        values = _map(_map(domain.get("absolute_bounds")).get(name))
        if model.get("status") == "available":
            lo, hi = values.get("min_value"), values.get("max_value")
            domain_names = _map(model.get("jacobian")).get("control_names", [])
            points = np.asarray(domain.get("absolute_control_points"), dtype=float)
            if (not isinstance(domain_names, list) or name not in domain_names or points.ndim != 2
                    or points.shape[1] != len(domain_names) or len(points) < 2 or not np.isfinite(points).all()
                    or any(control_name not in normalized["controls"]
                           or normalized["controls"][control_name]["current_value"] is None
                           or normalized["controls"][control_name]["current_confirmed"] is not True for control_name in domain_names)):
                missing.append("confirmed active state in every experimentally supported control dimension")
            else:
                span = np.ptp(points, axis=0)
                if np.any(span <= 0):
                    missing.append("full-dimensional experimental support")
                else:
                    origin = points[0]
                    inside, reason = _support_simplices((points - origin) / span, int(_map(model.get("parameters")).get("max_simplices", 4096)))
                    if inside is None:
                        missing.append(reason)
                    else:
                        active = np.array([normalized["controls"][control_name]["current_value"] for control_name in domain_names])
                        control_index = domain_names.index(name)
                        def support(value):
                            trial = active.copy()
                            trial[control_index] = value
                            return inside((trial - origin) / span)
    if lo is None or hi is None:
        missing.append("verified mapping domain or experimentally supported absolute range")
    constraints = _map(result.get("observing_constraints"))
    for key in ("conditions_acceptable", "safe_marked_interval_confirmed"):
        if constraints.get(key) is not True:
            missing.append(f"observing_constraints.{key}=true")
    if missing:
        return {"status": "unavailable", "reason": "Control application prerequisites are missing or failed.", "prerequisites": missing}
    current, increment = control["current_value"], control["increment"]
    if not lo <= current <= hi:
        return {"status": "unavailable", "reason": "Confirmed active state is outside the verified mapping/experiment range.", "prerequisites": ["supported active state"]}
    speed, slope = mapping["current_physical_speed"], mapping["physical_speed_per_control_unit"]
    limit = max_relative_change * speed / abs(slope)
    if control["max_trial_change"] is not None:
        limit = min(limit, control["max_trial_change"])
    low = max(control["min_value"], lo, current - limit)
    high = min(control["max_value"], hi, current + limit)
    desired = (multiplier - 1) * speed / slope
    steps = desired / increment
    candidates = sorted(set((math.floor(steps), math.ceil(steps))))
    feasible = [(abs(1 + n * increment * slope / speed - multiplier), n) for n in candidates
                if n != 0 and low - 1e-12 <= current + n * increment <= high + 1e-12
                and 1 + n * increment * slope / speed > 0
                and (support is None or support(current + n * increment))]
    if not feasible:
        return {"status": "unavailable", "reason": "No nonzero achievable increment near the local optimum satisfies the verified range, safe bounds and trial limit.",
                "prerequisites": ["a reachable safe local control increment"]}
    _, n = min(feasible)
    delta = n * increment
    if control["measurement_uncertainty"] is not None and abs(delta) <= 2 * control["measurement_uncertainty"]:
        return {"status": "unavailable", "reason": "Candidate increment is finer than confirmed control measurement/repeatability uncertainty.", "prerequisites": ["resolvable control change"]}
    verification_plan = _trial_verification_plan(result, normalized, _map(result.get("settings")), (name,))
    if verification_plan["status"] == "unavailable":
        return {"status": "unavailable", "reason": "The stated acquisition/time constraints cannot support the trial verification.",
                "prerequisites": verification_plan["prerequisites"], "verification_plan": verification_plan}
    return {"status": "available", "physical_speed_multiplier": 1 + delta * slope / speed,
        "control": name, "unit": control["unit"], "current_value": current,
        "control_increment": delta, "increment_steps": n, "proposed_value": current + delta,
        "verified_mapping_source": mapping["source"], "safe_limits_source": control["source"],
        "application": "manual only; supplied local physical-speed mapping, no command emitted",
        "verification_plan": verification_plan,
        "mapping_domain": {"min_value": lo, "max_value": hi}}


def _fit_vector(fit, settings):
    fit = _map(fit)
    vector = [_number(fit.get(key)) for key in ("vx_px_s", "vy_px_s")]
    n, span = _number(fit.get("n")), _number(fit.get("span_s"))
    if any(v is None for v in vector) or n is None or not n.is_integer() or n < settings.get("min_samples", 3) or span is None or span <= 0 or span < settings.get("min_window_span_s", 0):
        return None
    return np.asarray(vector, dtype=float)


def _outcomes(rid, run, settings):
    config, summary = _map(run.get("config")), _map(run.get("summary"))
    quality = _map(summary.get("quality"))
    if advanced_motion_failures(run, _number(settings.get("target_px_s"))):
        return None, "Advanced motion/method diagnostics contradict a steady trustworthy intervention outcome."
    if config.get("state") != "ON" or not _text(config.get("state_source")) or not _text(config.get("epoch")):
        return None, "Explicit ON state/source and setup epoch are required."
    descriptive_source_flags = {"source_velocity_disagreement", "possible_field_dependent_motion",
                                "window_source_velocity_disagreement"}
    flags = quality.get("flags")
    if (not quality or not isinstance(flags, list) or any(flag not in descriptive_source_flags for flag in flags)
            or quality.get("local_shift_indices") != [] or quality.get("n_excluded") != 0):
        return None, "Flagged, excluded, or shifted measurements do not support a controlled response."
    n_selected, n_accepted = (_number(quality.get(key)) for key in ("n_samples", "n_accepted"))
    if n_selected is None or n_accepted is None or n_selected <= 0 or n_accepted != n_selected:
        return None, "Complete accepted repeated-run measurement counts are required."
    if any(quality.get(k) for k in ("large_observed_gaps", "duplicate_timestamp_indices", "invalid_sample_indices", "missing_sample_fields")):
        return None, "Timing or measurement validity is incomplete."
    selection = _map(_map(run.get("measurement")).get("selection"))
    if selection.get("excluded_time_frame_indices") or selection.get("empty_window_count"):
        return None, "The sampled intervention has timing exclusions or missing windows."
    rows = []
    def add(key, fit, path, accepted=None):
        vector = _fit_vector(fit, settings)
        if vector is None:
            return False
        rows.append({"key": key, "vector": vector, "fit": fit, "path": path,
                     "accepted_indices": accepted if isinstance(accepted, list) else _map(fit).get("accepted_indices", [])})
        return True
    root = f"/runs/{rid}/summary"
    if not add(("primary", None), summary.get("primary_fit"), root + "/primary_fit", summary.get("accepted_indices")):
        return None, "Primary timed fit does not meet the supplied sampling prerequisites."
    windows = summary.get("windows")
    duration, window_s = _number(summary.get("capture_sample_span_s")), _number(settings.get("window_s"))
    if not isinstance(windows, list) or not windows or duration is None or window_s is None or window_s <= 0 or len(windows) != math.ceil(duration / window_s):
        return None, "Every nominal sampled window must be represented."
    for index, window in enumerate(windows):
        window = _map(window)
        start, end, span = (_number(window.get(k)) for k in ("actual_start_s", "actual_end_s", "span_s"))
        if (window.get("eligible_duration") is not True or any(v is None for v in (start, end, span))
                or not math.isclose(end - start, span, abs_tol=1e-6)
                or span < settings.get("min_window_span_s", 0)
                or window.get("nominal_start_s") != index * window_s or window.get("nominal_end_s") != (index + 1) * window_s
                or not add((f"window:{index}", None), window.get("fit"), root + f"/windows/{index}/fit", window.get("accepted_indices"))):
            return None, "A sampled window has inadequate real accepted span or fit."
    multi = _map(summary.get("multi_star"))
    declared = config.get("sources")
    if declared is not None:
        if not isinstance(declared, list) or len(declared) < 2:
            return None, "Declared source identities are incomplete."
        ids = [s.get("id") for s in declared if isinstance(s, Mapping)]
        fits = _map(multi.get("shared_per_source_fits"))
        diagnostics = multi.get("window_velocity_diagnostics")
        if (not all(_text(sid) for sid in ids) or len(set(ids)) != len(declared) or set(ids) != set(fits)
                or multi.get("fixed_membership") is not True or multi.get("membership_changes_observed") is not False
                or multi.get("n_shared_samples") != multi.get("n_selected_frames")
                or not isinstance(diagnostics, list) or len(diagnostics) != len(windows)):
            return None, "All declared sources require fixed complete shared-time membership."
        for sid in sorted(ids):
            source_quality = _map(_map(_map(summary.get("per_source")).get(sid)).get("quality"))
            if (not source_quality or source_quality.get("flags") != [] or source_quality.get("local_shift_indices") != []
                    or source_quality.get("n_excluded") != 0
                    or source_quality.get("n_accepted") != source_quality.get("n_samples")):
                return None, "An individual source has unresolved exclusions, identity, timing, or motion quality flags."
            if not add(("primary", sid), fits[sid], root + f"/multi_star/shared_per_source_fits/{sid}", summary.get("accepted_indices")):
                return None, "An individual-source primary response is unavailable."
        for index, diagnostic in enumerate(diagnostics):
            fits = _map(_map(diagnostic).get("per_source_fits"))
            if set(fits) != set(ids):
                return None, "An individual source is absent from a response window."
            for sid in sorted(ids):
                if not add((f"window:{index}", sid), fits[sid], root + f"/multi_star/window_velocity_diagnostics/{index}/per_source_fits/{sid}", windows[index].get("accepted_indices")):
                    return None, "An individual-source window response is unavailable."
    return rows, None


def _nuisance_signature(run, controlled):
    """Compare CLI-supported context and actual image metadata, not guessed keys."""
    def without_controls(value):
        if isinstance(value, Mapping):
            return {key: without_controls(item) for key, item in value.items() if key not in controlled}
        if isinstance(value, list):
            return [without_controls(item) for item in value]
        return value
    config, manifest = _map(run.get("config")), _map(run.get("manifest"))
    geometry_keys = ("width", "height", "bin_x", "bin_y", "bayer", "roworder",
                     "exposure", "gain", "bscale", "bzero")
    geometry = list(dict.fromkeys(tuple(frame.get(key) for key in geometry_keys)
        for frame in manifest.get("frames", []) if isinstance(frame, Mapping) and frame.get("usable_time", True)))
    return {"operating_state": without_controls(_map(config.get("operating_state"))),
            "context": without_controls(_map(config.get("context"))),
            "image_geometry_and_capture_settings": sorted(geometry, key=repr)}


def _state_coordinate(run, names, controls):
    state = _map(_map(run.get("config")).get("operating_state"))
    values = []
    for name in names:
        value = state.get(name)
        if isinstance(value, Mapping):
            if value.get("unit") != controls[name]["unit"]:
                return None
            value = value.get("value")
        value = _number(value)
        if value is None:
            return None
        values.append(value)
    return np.asarray(values)


def _statistical_for(run, key, fit):
    fit = _map(fit)
    scope, sid = key
    family_key = scope if sid is None else f"star:{sid}" if scope == "primary" else f"star:{sid}:{scope}"
    member = _map(_map(_map(_map(run.get("models")).get("motion_family")).get("members")).get(family_key))
    statistical = _map(member.get("statistical"))
    if not statistical:
        statistical = _map(_map(fit.get("uncertainty")).get("statistical")) or _map(fit.get("statistical"))
    if not statistical and key == ("primary", None):
        statistical = _map(_map(_map(run.get("models")).get("uncertainty")).get("statistical"))
    return statistical


def _draw_statistical(run, row):
    statistical = _statistical_for(run, row["key"], row["fit"])
    channels = statistical.get("channel_names")
    if statistical.get("status") not in (None, "available") or not isinstance(channels, (list, tuple)) or "x" not in channels or "y" not in channels:
        return None
    try:
        draws = np.asarray(statistical.get("slope_draws"), dtype=float)
    except (ValueError, TypeError):
        return None
    if draws.ndim != 2 or draws.shape[1] != len(channels) or len(draws) < 100 or not np.isfinite(draws).all():
        return None
    return {"draws": draws[:, [channels.index("x"), channels.index("y")]],
            "group": statistical.get("draw_group"), "indices": statistical.get("draw_indices"),
            "statistical": statistical}


def _group_permutation(group, count, seed):
    # Run streams are independent, while one group's realization selection is
    # canonical across reused baselines and across separately evaluated pairs.
    identity = hashlib.sha256(f"{seed}:{group}".encode()).digest()
    return np.random.default_rng(int.from_bytes(identity[:8], "big")).permutation(count)


def _joint_response_draws(runs, outcomes, references, coefficient_map, settings):
    """Reuse one realization per run and one index per supplied joint ensemble."""
    supplied, groups, counts = {}, {}, []
    for rid in references:
        for row in outcomes[rid]:
            stat = _draw_statistical(runs[rid], row)
            if stat is not None:
                statistical = stat["statistical"]
                estimate = statistical.get("estimate")
                channels = statistical["channel_names"]
                if isinstance(estimate, list) and len(estimate) == len(channels) and all(_number(value) is not None for value in estimate):
                    center = np.asarray([estimate[channels.index(axis)] for axis in ("x", "y")])
                    error = np.std(stat["draws"], axis=0, ddof=1)
                    if np.any(np.abs(row["vector"] - center) > np.maximum(5 * error, 1e-9)):
                        return {"status": "unavailable", "known_failure": True,
                            "reason": "Point outcome and saved uncertainty estimator/basis disagree.",
                            "run": rid, "family": list(row["key"])}, None
                    stat["draws"] = row["vector"] + stat["draws"] - center
            if stat is None or not _text(stat["group"]) or not isinstance(stat["indices"], list):
                return {"status": "unavailable", "reason": "Complete provenance-bearing joint outcome draws are not available for every source/window/run.",
                        "limitations": ["Independent per-source/window bootstrap indices cannot represent shared image motion."]}, None
            supplied[(rid, row["key"])] = stat
        run_groups = {supplied[(rid, row["key"])]["group"] for row in outcomes[rid]}
        if len(run_groups) != 1:
            return {"status": "unavailable", "reason": "Separately fitted source/window draws are not joint realizations; worst-source/window confidence is withheld."}, None
        group = next(iter(run_groups))
        rows = [supplied[(rid, row["key"])] for row in outcomes[rid]]
        if any(row["indices"] != rows[0]["indices"] for row in rows) or any(len(row["draws"]) != len(rows[0]["draws"]) for row in rows):
            return {"status": "unavailable", "reason": "Joint outcome draw indices/lengths disagree."}, None
        groups[rid] = group
        counts.append(len(rows[0]["draws"]))
    requested = int(settings.get("bootstrap_replicates", 200) or 0)
    if requested < 100:
        return {"status": "unavailable", "reason": "The requested mode/budget does not support at least 100 propagated realizations for 95-percent intervals."}, None
    count = min(min(counts), requested)
    group_indices = {}
    values = {}
    for rid in references:
        group = groups[rid]
        row0 = supplied[(rid, outcomes[rid][0]["key"])]
        ids = row0["indices"]
        if len(ids) != len(set(ids)) or len(ids) != len(row0["draws"]):
            return {"status": "unavailable", "reason": "Draw indices must uniquely identify every supplied realization."}, None
        if group not in group_indices:
            chosen = _group_permutation(group, len(ids), int(settings.get("seed", 0)))[:count]
            group_indices[group] = [ids[i] for i in chosen]
        if not all(draw_id in ids for draw_id in group_indices[group]):
            return {"status": "unavailable", "reason": "Shared draw-group realization IDs disagree."}, None
        lookup = {draw_id: i for i, draw_id in enumerate(ids)}
        index = [lookup[draw_id] for draw_id in group_indices[group]]
        values[rid] = np.stack([supplied[(rid, row["key"])] ["draws"][index] for row in outcomes[rid]], axis=1)
    # Shape B x interventions x outcomes x native axes. Every reused baseline
    # and changed run uses the same values[rid], never an independent redraw.
    differences = np.stack([sum(weight * values[rid] for rid, weight in weights.items())
                            for weights in coefficient_map], axis=1)
    return {"status": "available", "method": "propagated supplied joint slope draws with unique-run reuse",
            "draw_count": count, "run_draw_groups": groups, "draw_indices_by_group": group_indices,
            "shared_baseline_covariance_preserved": True,
            "limitations": ["Conditional on supplied statistical ensembles; control, registration and centroid-method systematics remain separate."]}, {"run_values": values, "differences": differences}


def _record_fit(run, scope, sid):
    summary = _map(run.get("summary"))
    multi = _map(summary.get("multi_star"))
    if scope == "primary":
        return _map(summary.get("primary_fit")) if sid is None else _map(_map(multi.get("shared_per_source_fits")).get(sid))
    index = int(scope.split(":")[1])
    windows = summary.get("windows", []) if sid is None else multi.get("window_velocity_diagnostics", [])
    if index >= len(windows):
        return {}
    row = _map(windows[index])
    return _map(row.get("fit")) if sid is None else _map(_map(row.get("per_source_fits")).get(sid))


def assess_speed_uncertainty(result, records, off_id, multiplier, target, minimum_reduction, pair_uncertainty=None):
    """Evaluate one achievable fixed trial, never optimized-per-draw residuals.

    Same-frame families retain their joint realization; a reused OFF always
    retains its canonical saved index. Distinct run groups use deterministic
    independent Monte Carlo pairing. Nonjoint complete families use a union
    bound, not a fictitious independent-star confidence gain.
    """
    saved = _map(pair_uncertainty)
    decisive = {"nonidentifiable_or_degenerate_sampled_motor_response",
        "motor_response_not_resolved_from_joint_statistical_uncertainty",
        "point_fit_and_uncertainty_estimator_or_coordinate_basis_disagree",
        "same_observations_cannot_supply_distinct_ON_OFF_response", "nonfinite_uncertainty_projection"}
    out = {"status": "unavailable", "supports_trial": None,
        "reason": "Saved fixed-trial uncertainty is not available; point evidence is not confidence.",
        "physical_speed_multiplier": multiplier, "families": [], "missing_families": [],
        "limitations": ["Conditional on compatible local runs and supplied uncertainty; centroid/control/optical/atmospheric systematics and unobserved travel remain separate."]}
    if saved.get("status") == "unavailable" and saved.get("reason") in decisive:
        out.update(supports_trial=False, reason=saved["reason"], saved_pair_failure=saved)
        return out
    runs = _map(result.get("runs"))
    supplied, known = {}, []
    for record in records:
        key = record["scope"], record["source_id"]
        for rid in (record["run"], off_id):
            identity = rid, key
            if identity not in supplied:
                run = _map(runs.get(rid))
                fit = _record_fit(run, *key)
                supplied[identity] = _draw_statistical(run, {"key": key, "fit": fit})
        on, off = supplied[(record["run"], key)], supplied[(off_id, key)]
        if on is None or off is None:
            out["missing_families"].append({"run": record["run"], "scope": key[0], "source_id": key[1]})
        else:
            known.append((record, on, off))
    if not known:
        if saved.get("status") == "available":
            out.update(supports_trial=False,
                reason="Known pair uncertainty cannot be recomputed at the achievable increment without the saved ON/OFF member ensembles; retain state rather than ignore it.")
        return out
    from tracking_uncertainty import project_uncertainty
    count = min(len(stat["draws"]) for _, on, off in known for stat in (on, off))
    seed = int(_map(result.get("settings")).get("seed", 0))
    transformed, groups_by_run, indices_by_run = {}, {}, {}
    evaluated = []
    joint = not out["missing_families"]
    for record, on, off in known:
        key = record["scope"], record["source_id"]
        inputs = []
        for rid, stat in ((record["run"], on), (off_id, off)):
            identity = rid, key
            if identity not in transformed:
                original = stat["statistical"]
                ids = stat["indices"]
                if (not _text(stat["group"]) or not isinstance(ids, list)
                        or len(ids) != len(stat["draws"]) or len(set(ids)) != len(ids)):
                    out.update(supports_trial=False, reason="Known uncertainty lacks valid realization identity/provenance.")
                    return out
                selection = np.arange(count) if rid == off_id else _group_permutation(stat["group"], len(ids), seed)[:count]
                raw = np.asarray(original["slope_draws"], dtype=float)
                transformed[identity] = {**original, "slope_draws": raw[selection].tolist(),
                    "draw_indices": [ids[index] for index in selection]}
                groups_by_run.setdefault(rid, set()).add(stat["group"])
                indices_by_run.setdefault(rid, set()).add(tuple(transformed[identity]["draw_indices"]))
            inputs.append({"statistical": transformed[identity]})
        projection = project_uncertainty(*inputs, record["current_velocity_px_s"],
                                         record["off_velocity_px_s"], fixed_f=multiplier)
        family = {"run": record["run"], "scope": key[0], "source_id": key[1],
            "status": projection["status"], "reason": projection["reason"], "paths": record["paths"]}
        out["families"].append(family)
        if projection["status"] != "available":
            out.update(supports_trial=False, reason=projection["reason"])
            return out
        on_stat = inputs[0]["statistical"]
        channels = on_stat["channel_names"]
        columns = [channels.index(channel) for channel in ("x", "y")]
        current = np.asarray(record["current_velocity_px_s"]) + np.asarray(on_stat["slope_draws"])[:, columns] - np.asarray(on_stat["estimate"])[columns]
        predicted = np.asarray(projection["fixed_f_residual_draws"])
        family.update(fixed_multiplier=multiplier, predicted_ci95_px_s=projection["fixed_f_residual_ci95"])
        evaluated.append((current, predicted))
    joint = joint and all(len(groups) == 1 for groups in groups_by_run.values()) and all(
        len(indices) == 1 for indices in indices_by_run.values())
    if joint:
        current = np.stack([values[0] for values in evaluated], axis=1)
        predicted = np.stack([values[1] for values in evaluated], axis=1)
        current_worst, future_worst = np.max(np.abs(current), axis=(1, 2)), np.max(np.abs(predicted), axis=(1, 2))
        lower = float(np.quantile(current_worst - future_worst, .05))
        upper = float(np.quantile(future_worst, .95))
        degradation = float(np.mean(np.any((np.abs(predicted) >= target) & (
            np.abs(predicted) > np.abs(current) + 1e-9), axis=(1, 2))))
        scope = "joint worst native axis across every matching star/window/current-repeat, with canonical shared-OFF reuse"
        supports = lower >= minimum_reduction and degradation <= .05
        out["probability_out_of_target_axis_degradation"] = degradation
        out["shared_off_draw_groups"] = sorted(groups_by_run[off_id])
        out["shared_off_draw_indices"] = list(next(iter(indices_by_run[off_id])))
    else:
        # Bonferroni bounds are valid without unknown within-run correlations:
        # one current-family lower bound and every future-family upper bound.
        alpha = .05 / (len(out["families"]) + 1)
        anchor = max(range(len(known)), key=lambda index: max(abs(value) for value in known[index][0]["current_velocity_px_s"]))
        lower_current = float(np.quantile(np.max(np.abs(evaluated[anchor][0]), axis=1), alpha))
        upper = max(float(np.quantile(np.max(np.abs(values[1]), axis=1), 1 - alpha)) for values in evaluated)
        lower = lower_current - upper
        supports = lower >= minimum_reduction
        scope = "conservative union-bound worst-axis envelope over available families; no within-run independence assumed"
        out["family_tail_probability"] = alpha
    out.update(status="available" if not out["missing_families"] else "partial",
        reason="Known fixed achievable-trial uncertainty supports reduction." if supports else "Known fixed achievable-trial uncertainty does not establish the required worst-axis reduction without degradation.",
        supports_trial=supports, draw_count=count, joint_family_propagation=joint,
        credible_reduction_lower_px_s=lower, predicted_worst_axis_95_upper_px_s=upper,
        all_tracked_joint_target_95_pass=bool(upper < target) if joint else None,
        interval_scope=scope, shared_off_covariance_preserved=True)
    if out["missing_families"]:
        out["limitations"].append("Incomplete families leave whole-field uncertainty unknown; available contradictory statistical evidence still vetoes a point-only trial.")
    return out


def _support_simplices(points, max_simplices):
    dimensions = points.shape[1]
    if dimensions == 1:
        low, high = float(points[:, 0].min()), float(points[:, 0].max())
        return lambda point: low - 1e-9 <= point[0] <= high + 1e-9, None
    count = math.comb(len(points), dimensions + 1) if len(points) >= dimensions + 1 else 0
    if count == 0 or count > max_simplices:
        return None, "Exact convex-support enumeration exceeds the declared simplex budget or lacks full-dimensional support."
    inverses = []
    for indices in itertools.combinations(range(len(points)), dimensions + 1):
        matrix = np.vstack((points[list(indices)].T, np.ones(dimensions + 1)))
        if np.linalg.matrix_rank(matrix) == dimensions + 1:
            inverses.append(np.linalg.inv(matrix))
    if not inverses:
        return None, "The absolute experiment domain is rank deficient."
    def inside(point):
        augmented = np.append(point, 1.)
        return any(np.all(inverse @ augmented >= -1e-9) for inverse in inverses)
    return inside, None


def _capture_plan(result, settings):
    """Check acquisition duration separately from cost, without extending either."""
    constraints = _map(result.get("observing_constraints"))
    duration = _number(constraints.get("capture_duration_s"))
    window = _number(settings.get("window_s"))
    span = _number(settings.get("min_window_span_s"))
    minimum = _number(settings.get("min_samples"))
    failures = []
    if duration is None or duration <= 0:
        failures.append("explicit positive capture_duration_s, separate from capture_cost_s")
    if window is None or window <= 0 or span is None or span < 0 or minimum is None or minimum < 2:
        failures.append("explicit valid window/sample/span requirements")
    if failures:
        return {"status": "unavailable", "prerequisites": failures}
    if duration < span:
        failures.append("capture duration at least the minimum accepted window span")
    cadence = _number(constraints.get("frame_cadence_s"))
    exposure = _number(constraints.get("exposure_s"))
    basis = "explicit planned acquisition cadence/exposure"
    if cadence is None or exposure is None:
        observed_cadences, observed_exposures = [], []
        for run in _map(result.get("runs")).values():
            frames = _map(_map(run).get("manifest")).get("frames", [])
            times = sorted(value for frame in frames if isinstance(frame, Mapping)
                           and (value := _number(frame.get("time"))) is not None)
            observed_cadences.extend(b - a for a, b in zip(times, times[1:]) if b > a)
            observed_exposures.extend(value for frame in frames if isinstance(frame, Mapping)
                                     and (value := _number(frame.get("exposure"))) is not None and value > 0)
        if cadence is None and observed_cadences:
            cadence = max(observed_cadences)
        if exposure is None and observed_exposures:
            exposure = max(observed_exposures)
        basis = "explicit values where supplied, otherwise conservative maximum observed manifest cadence/exposure; future timing must be verified"
    if cadence is None or cadence <= 0 or exposure is None or exposure <= 0 or cadence < exposure:
        failures.append("positive acquisition frame_cadence_s >= exposure_s, explicitly planned or evidenced by manifest timing")
    if failures:
        return {"status": "unavailable", "prerequisites": failures,
                "capture_duration_s": duration, "cadence_basis": basis}
    frame_count = max(0, math.floor((duration - exposure) / cadence + 1e-10) + 1)
    elapsed = (frame_count - 1) * cadence
    windows = max(1, math.ceil(elapsed / window))
    planned = []
    samples_per_window = settings.get("samples_per_window", 16)
    max_samples = settings.get("max_samples", 128)
    dense = settings.get("dense") is True
    if type(samples_per_window) is not int or samples_per_window < minimum or type(max_samples) is not int or max_samples < minimum:
        failures.append("configured selection budget supports min_samples")
    if type(max_samples) is int and windows * minimum > max_samples:
        failures.append("complete planned windows within the accepted sample budget")
    if failures:
        return {"status": "unavailable", "prerequisites": failures, "capture_duration_s": duration,
                "frame_count": frame_count, "planned_window_count": windows, "cadence_basis": basis}
    selected_count = 0
    for index in range(windows):
        start = math.ceil(index * window / cadence - 1e-10)
        end = min(frame_count - 1, math.floor((index + 1) * window / cadence + 1e-10) if index == windows - 1
                  else math.ceil((index + 1) * window / cadence - 1e-10) - 1)
        count = max(0, end - start + 1)
        actual_span = (count - 1) * cadence if count else 0.
        selected = count if dense else min(count, samples_per_window) if type(samples_per_window) is int else 0
        selected_count += selected
        eligible = selected >= minimum and actual_span >= span
        planned.append({"index": index, "frame_count": count, "selected_count": selected,
            "planned_midpoint_span_s": actual_span, "eligible_before_quality_exclusions": eligible})
        if not eligible:
            failures.append(f"planned window {index} must meet accepted sample count and actual midpoint span")
    # Endpoint-spread selection may add up to four early initialization reads.
    # This bound cannot silently truncate the acquisition tail.
    selection_upper_bound = min(frame_count, selected_count + (0 if dense else min(4, max(0, math.floor(1. / cadence)))))
    if type(max_samples) is int and selection_upper_bound > max_samples:
        failures.append("complete planned windows and early source initialization within max_samples")
    return {"status": "unavailable" if failures else "available", "prerequisites": failures,
        "capture_duration_s": duration, "frame_cadence_s": cadence, "exposure_s": exposure,
        "frame_count": frame_count, "midpoint_span_s": max(0., elapsed), "windows": planned,
        "selection_count_upper_bound": selection_upper_bound, "cadence_basis": basis,
        "acceptance_condition": "Every actual capture must still meet the accepted sample/span, source identity and quality requirements; scheduling is not a promise of usable future samples."}


def _trial_verification_plan(result, normalized, settings, changed_names):
    """Respect known acquisition/cost/time constraints for two repeats + return."""
    constraints = _map(result.get("observing_constraints"))
    changed = [normalized["controls"][name] for name in changed_names]
    cost_keys = ("available_time_s", "capture_duration_s", "frame_cadence_s", "exposure_s",
                 "settling_time_s", "reset_required", "setup_change_cost_s")
    if not any(key in constraints for key in cost_keys) and not any(
            control.get("capture_cost_s") is not None for control in changed):
        return {"status": "unknown", "reason": "No acquisition/time cost constraints were supplied.",
                "prerequisites": ["Record actual capture/settling/reset costs and ensure time for two verification repeats plus return check."]}
    plan = _capture_plan(result, settings)
    missing = list(plan["prerequisites"])
    duration = _number(constraints.get("capture_duration_s"))
    captures = [control.get("capture_cost_s") if control.get("capture_cost_s") is not None else duration for control in changed]
    if not captures or any(cost is None or duration is None or cost < duration for cost in captures):
        missing.append("capture acquisition costs include the declared duration")
    settling, setup = (_number(constraints.get(key)) for key in ("settling_time_s", "setup_change_cost_s"))
    reset = constraints.get("reset_required")
    if settling is None or settling < 0 or setup is None or setup < 0:
        missing.append("recorded nonnegative settling/setup costs")
    if type(reset) is not bool or reset and any(control.get("reset_cost_s") is None for control in changed):
        missing.append("recorded reset requirement and required reset costs")
    if missing:
        return {"status": "unavailable", "prerequisites": missing, "capture_plan": plan}
    total = 3 * (max(captures) + settling + (max(control["reset_cost_s"] for control in changed) if reset else 0.)) + 2 * setup
    available = _number(constraints.get("available_time_s"))
    if "available_time_s" in constraints and (available is None or available < total):
        return {"status": "unavailable", "prerequisites": ["sufficient stated available time for complete trial verification"],
                "estimated_cost_s": total, "capture_plan": plan}
    return {"status": "available", "prerequisites": [], "estimated_cost_s": total,
        "new_capture_count": 3, "capture_plan": plan,
        "cost_basis": "two changed-state repetitions plus one settled return-to-baseline check; recorded acquisition, settling, reset and setup costs"}


def _experiment_design(result, normalized, settings, design=None, scales=None, references=None):
    controls, constraints = normalized["controls"], _map(result.get("observing_constraints"))
    names = list(controls)
    candidates, failures = [], []
    capture_plan = _capture_plan(result, settings)
    for index, name in enumerate(names):
        control = controls[name]
        missing = _control_prerequisites(name, control)
        if constraints.get("conditions_acceptable") is not True:
            missing.append("observing_constraints.conditions_acceptable=true")
        if constraints.get("safe_marked_interval_confirmed") is not True:
            missing.append("observing_constraints.safe_marked_interval_confirmed=true")
        capture = control["capture_cost_s"]
        duration = _number(constraints.get("capture_duration_s"))
        if capture is None:
            capture = duration
        if capture_plan["status"] != "available":
            missing.extend(capture_plan["prerequisites"])
        if capture is not None and duration is not None and capture < duration:
            missing.append("capture_cost_s includes the complete declared acquisition duration")
        settling = _number(constraints.get("settling_time_s"))
        setup = _number(constraints.get("setup_change_cost_s"))
        reset_required = constraints.get("reset_required")
        reset_cost = control["reset_cost_s"]
        if capture is None or capture <= 0:
            missing.append("positive capture cost/duration")
        if settling is None or settling < 0 or setup is None or setup < 0:
            missing.append("recorded nonnegative settling/setup-change costs")
        if type(reset_required) is not bool or reset_required and reset_cost is None:
            missing.append("recorded reset requirement and, when needed, reset cost")
        if missing:
            failures.append({"control": name, "prerequisites": missing})
            continue
        increment, current = control["increment"], control["current_value"]
        uncertainty = control["measurement_uncertainty"]
        steps = 1 if uncertainty is None else max(1, math.floor(2 * uncertainty / increment) + 1)
        delta = steps * increment
        if control["max_trial_change"] is not None and delta > control["max_trial_change"] + 1e-12:
            failures.append({"control": name, "prerequisites": ["a resolvable increment within max_trial_change"]})
            continue
        feasible_delta = next((sign * delta for sign in (1, -1) if control["min_value"] <= current + sign * delta <= control["max_value"]), None)
        if feasible_delta is None:
            failures.append({"control": name, "prerequisites": ["a safe reversible control increment"]})
            continue
        vector = np.zeros(len(names))
        vector[index] = feasible_delta
        reuse = []
        for rid in references or []:
            coordinate = _state_coordinate(_map(_map(result.get("runs")).get(rid)), names, controls)
            if coordinate is not None and np.allclose(coordinate, [controls[n]["current_value"] for n in names], rtol=0, atol=1e-9):
                reuse.append(rid)
        # Two changed repetitions plus one return-to-baseline check. Reuse only
        # explicitly compatible current-state baselines already in this model.
        baseline_new = max(0, 2 - len(reuse))
        captures = baseline_new + 2 + 1
        total = captures * capture + captures * settling + 2 * setup
        if reset_required:
            total += captures * reset_cost
        time_limit = _number(constraints.get("available_time_s"))
        if time_limit is not None and total > time_limit:
            failures.append({"control": name, "prerequisites": ["sufficient available clear-sky time"], "required_time_s": total})
            continue
        gain = 1.
        rank_gain = 1
        if design is not None and scales is not None:
            old = design / scales
            new = np.vstack((old, vector / scales))
            rank_gain = int(np.linalg.matrix_rank(new) - np.linalg.matrix_rank(old))
            old_s = np.linalg.svd(old, compute_uv=False)
            new_s = np.linalg.svd(new, compute_uv=False)
            old_min = float(old_s[-1]) if len(old_s) == len(names) else 0.
            new_min = float(new_s[-1]) if len(new_s) == len(names) else 0.
            gain = new_min - old_min
        candidates.append({"control": name, "unit": control["unit"], "increment": feasible_delta,
            "increment_steps": int(round(feasible_delta / increment)), "baseline_value": current,
            "changed_value": current + feasible_delta, "estimated_cost_s": total,
            "new_capture_count": captures, "baseline_runs_reused": reuse[:2], "rank_gain": rank_gain,
            "scaled_design_information_gain": gain,
            "capture_plan": capture_plan,
            "sequence": [f"{baseline_new} new unchanged baseline captures" if baseline_new else "reuse compatible unchanged baseline captures",
                         "two settled captures after one recorded control change", "manually return to baseline, settle/reset as recorded, one return check"],
            "expected_effect": None, "effect_reason": "No unvalidated response magnitude/direction is assumed; this measures an effect, not a correction.",
            "verification": "Match physically marked travel, sources, camera/optics, load, epoch and other controls. Record actual delta/units and conditions; preserve complete trajectories."})
    useful = [candidate for candidate in candidates if candidate["rank_gain"] > 0] or candidates
    useful = [candidate for candidate in useful if candidate["scaled_design_information_gain"] > 1e-12] or useful
    if useful:
        best = min(useful, key=lambda c: (c["estimated_cost_s"], -c["scaled_design_information_gain"], c["control"]))
        return {"status": "available", "reason": "Shortest feasible one-variable repeated experiment among supplied controls/costs; not a global optimal-design claim.",
                "next_experiment": best, "considered": candidates, "failed_candidates": failures,
                "prerequisites": [], "stopping_rules": stopping_rules(settings.get("target_px_s"))}
    return {"status": "unavailable", "reason": "No feasible costed controlled experiment satisfies the recorded operational prerequisites.",
            "next_diagnostic": "Confirm the missing control/conditions/safe-mark/acquisition/cost prerequisites; otherwise record one clean unchanged marked interval, without adjustment.",
            "next_experiment": None, "capture_plan": capture_plan, "failed_candidates": failures,
            "prerequisites": ["feasible independently safe controls, eligible acquisition plan and actual observing costs"]}


def _optimize(result, normalized, settings, names, points, outcomes, references, jacobian, noise, propagated, checkpoint, control_response_sensitivity=0.):
    controls = normalized["controls"]
    missing = [item for name in names for item in _control_prerequisites(name, controls[name])]
    constraints = _map(result.get("observing_constraints"))
    max_controls = constraints.get("max_controls_per_trial", 1)
    if type(max_controls) is not int or max_controls < 1:
        missing.append("positive integer observing_constraints.max_controls_per_trial")
    for key in ("conditions_acceptable", "safe_marked_interval_confirmed"):
        if constraints.get(key) is not True:
            missing.append(f"observing_constraints.{key}=true")
    if points is None:
        missing.append("recorded absolute control states for all repeated intervention captures")
    if missing:
        return {"status": "unavailable", "reason": "Numeric trial lacks active-state, achievable-control, safety or absolute-range evidence.", "prerequisites": missing}
    current = np.asarray([controls[n]["current_value"] for n in names])
    runs = _map(result.get("runs"))
    current_ids = [rid for rid in references if np.allclose(_state_coordinate(runs[rid], names, controls), current, rtol=0, atol=1e-9)]
    if len(current_ids) < 2:
        return {"status": "unavailable", "reason": "At least two compatible measured runs at the confirmed active state are required; the model cannot invent a current baseline.", "prerequisites": ["repeated outcomes at current active state"]}
    max_candidates = int(settings.get("controls_max_candidates", 4096))
    max_simplices = int(settings.get("controls_max_simplices", 4096))
    # Normalize support coordinates to avoid unit-dependent conditioning.
    domain_scale = np.ptp(points, axis=0)
    if np.any(domain_scale <= 0):
        return {"status": "unavailable", "reason": "An experiment-control range is degenerate.", "prerequisites": ["full-rank supported range"]}
    origin = points[0]
    contains, reason = _support_simplices((points - origin) / domain_scale, max_simplices)
    if contains is None:
        return {"status": "unavailable", "reason": reason, "prerequisites": ["within support-computation budget"]}
    if not contains((current - origin) / domain_scale):
        return {"status": "unavailable", "reason": "Confirmed active state is outside the experimental convex support.", "prerequisites": ["within experimentally supported range"]}
    grid = []
    for index, name in enumerate(names):
        control = controls[name]
        lower = max(control["min_value"], float(points[:, index].min()))
        upper = min(control["max_value"], float(points[:, index].max()))
        if control["max_trial_change"] is not None:
            lower, upper = max(lower, current[index] - control["max_trial_change"]), min(upper, current[index] + control["max_trial_change"])
        low_step = math.ceil((lower - current[index]) / control["increment"] - 1e-10)
        high_step = math.floor((upper - current[index]) / control["increment"] + 1e-10)
        if high_step < low_step:
            return {"status": "unavailable", "reason": "Independent safe bounds and supported ranges have no reachable intersection.", "prerequisites": ["reachable supported state"]}
        grid.append(range(low_step, high_step + 1))
    count = math.prod(len(values) for values in grid)
    if count > max_candidates:
        return {"status": "unavailable", "reason": "The complete quantized local grid exceeds the declared candidate budget; no silent truncation or continuous-control substitute.",
                "candidate_count": count, "max_candidates": max_candidates, "prerequisites": ["a smaller independently justified local range or explicit larger candidate budget"]}
    baseline = np.stack([[row["vector"] for row in outcomes[rid]] for rid in current_ids])
    repeat_envelope = np.max(np.abs(baseline - baseline.mean(axis=0)), axis=0)
    baseline_worst = float(np.max(np.abs(baseline)))
    target = _number(settings.get("target_px_s"))
    if target is None or target <= 0:
        return {"status": "unavailable", "reason": "An explicit positive per-axis target is required for a trial decision.", "prerequisites": ["target_px_s"]}
    if (baseline_worst < target and float(np.max(np.ptp(baseline, axis=0))) <= target / 2
            and all(advanced_target_pass(runs[rid], target) for rid in current_ids)):
        return {"status": "unavailable", "decision": "keep_state_check_imaging",
            "reason": "The compatible current repeats and all tracked sources/windows already meet the target without a known uncertainty veto; retain state and inspect the intended imaging exposure, rather than optimize a needless adjustment.",
            "baseline_runs": current_ids, "current_worst_absolute_axis_px_s": baseline_worst,
            "prerequisites": [], "stopping_rules": stopping_rules(target)}
    minimum_reduction = .1 * target
    apply_uncertainty = np.array([controls[name]["measurement_uncertainty"] or 0. for name in names])
    draws = None
    if propagated is not None:
        draws = np.stack([propagated["run_values"][rid] for rid in current_ids], axis=1)
    best, evaluated, unsupported = None, 0, 0
    baseline_draw_objective = np.max(np.abs(draws), axis=(1, 2, 3)) if draws is not None else None
    increments = np.asarray([controls[name]["increment"] for name in names])
    verification_plans, cost_rejected = {}, 0
    for steps in itertools.product(*grid):
        if checkpoint:
            checkpoint()
        delta = np.asarray(steps) * increments
        changed_count = np.count_nonzero(delta)
        if changed_count == 0 or changed_count > max_controls:
            continue
        if any(delta[i] != 0 and controls[name]["measurement_uncertainty"] is not None
               and abs(delta[i]) <= 2 * controls[name]["measurement_uncertainty"] for i, name in enumerate(names)):
            continue
        if not contains((current + delta - origin) / domain_scale):
            unsupported += 1
            continue
        changed_names = tuple(name for index, name in enumerate(names) if delta[index] != 0)
        if changed_names not in verification_plans:
            verification_plans[changed_names] = _trial_verification_plan(result, normalized, settings, changed_names)
        verification_plan = verification_plans[changed_names]
        if verification_plan["status"] == "unavailable":
            cost_rejected += 1
            continue
        evaluated += 1
        predicted = baseline + np.einsum("fak,k->fa", jacobian, delta)
        if np.any((np.abs(predicted) >= target) & (np.abs(predicted) > np.abs(baseline) + 1e-9)):
            continue
        point_worst = float(np.max(np.abs(predicted)))
        # Complete supplied joint ensembles may support statistical propagation.
        # Otherwise use an explicit nonprobabilistic empirical adequacy envelope.
        sensitivity = np.einsum("fak,k->fa", np.abs(jacobian),
            np.abs(delta) * control_response_sensitivity + apply_uncertainty * (delta != 0))
        envelope = repeat_envelope + noise + sensitivity
        candidate_draws = None
        if draws is not None:
            candidate_draws = draws + np.einsum("bfak,k->bfa", propagated["jacobian_draws"], delta)[:, None, :, :]
            objective_draws = np.max(np.abs(candidate_draws) + envelope, axis=(1, 2, 3))
            objective = float(np.quantile(objective_draws, .95))
            improvement_lower = float(np.quantile(baseline_draw_objective - objective_draws, .05))
            if improvement_lower < minimum_reduction:
                continue
            ci = np.quantile(candidate_draws, [.025, .975], axis=0).transpose(1, 2, 3, 0)
        else:
            # No division by sqrt(N): temporal/source correlations are not
            # independently calibrated. This is observed adequacy, not a CI.
            improvement_lower = baseline_worst - point_worst - 2 * float(np.max(envelope))
            objective = float(np.max(np.abs(predicted) + envelope))
            ci = None
            if improvement_lower < minimum_reduction:
                continue
        score = (objective, int(changed_count), int(sum(abs(n) for n in steps)))
        if best is None or score < best["score"]:
            best = {"score": score, "steps": list(steps), "delta": delta, "predicted": predicted,
                    "point_worst": point_worst, "objective": objective, "improvement_lower": improvement_lower,
                    "ci": ci, "model_sensitivity_envelope": envelope, "verification_plan": verification_plan}
    if best is None:
        return {"status": "unavailable", "reason": "No supported achievable permitted increment credibly improves the worst tracked native axis without degrading an out-of-target source/window.",
                "evaluated_candidates": evaluated, "unsupported_candidates_rejected": unsupported,
                "candidate_grid_count": count, "max_candidates": max_candidates, "prerequisites": ["resolvable supported improvement"]}
    prediction_rows = []
    for run_index, rid in enumerate(current_ids):
        for index, row in enumerate(outcomes[rid]):
            prediction_rows.append({"run": rid, "scope": row["key"][0], "source_id": row["key"][1],
                "current_velocity_px_s": baseline[run_index, index].tolist(),
                "predicted_velocity_px_s": best["predicted"][run_index, index].tolist(),
                "ci95_px_s": best["ci"][run_index, index].tolist() if best["ci"] is not None else None,
                "model_sensitivity_envelope_px_s": best["model_sensitivity_envelope"][index].tolist(),
                "point_pass": bool(np.max(np.abs(best["predicted"][run_index, index])) < target),
                "evidence_paths": [row["path"]]})
    changes = {name: {"value": float(best["delta"][i]), "unit": controls[name]["unit"],
                "increment_steps": best["steps"][i], "current_value": float(current[i]),
                "proposed_value": float(current[i] + best["delta"][i]),
                "positive_direction": controls[name]["positive_direction"], "safe_limits_source": controls[name]["source"]}
               for i, name in enumerate(names) if best["delta"][i] != 0}
    return {"status": "available", "kind": "local_control_trial", "changes": changes,
        "prediction_kind": "conditional local controlled-response trial, not demonstrated improvement",
        "objective": "worst absolute native axis across every tracked source and sampled window",
        "current_worst_absolute_axis_px_s": baseline_worst, "predicted_worst_absolute_axis_px_s": best["point_worst"],
        "robust_objective_px_s": best["objective"], "minimum_supported_reduction_px_s": best["improvement_lower"],
        "uncertainty_kind": "joint propagated supplied draws" if draws is not None else "observed repeat/method/model-adequacy envelope, not confidence",
        "baseline_runs": current_ids, "predictions": prediction_rows,
        "verification_plan": best["verification_plan"], "cost_infeasible_candidates_rejected": cost_rejected,
        "all_tracked_point_pass": all(row["point_pass"] for row in prediction_rows),
        "all_tracked_ci95_pass": all(np.max(np.abs(row["ci95_px_s"])) < target for row in prediction_rows) if draws is not None else None,
        "joint_worst_axis_95_upper_px_s": best["objective"] if draws is not None else None,
        "joint_target_95_pass": bool(best["objective"] < target) if draws is not None else None,
        "ci_interpretation": "per-prediction statistical marginal CI; joint target uses 95th percentile of maximum over all runs/sources/windows/axes plus reported systematic sensitivity",
        "evaluated_candidates": evaluated, "unsupported_candidates_rejected": unsupported,
        "candidate_grid_count": count, "max_candidates": max_candidates, "max_simplices": max_simplices,
        "max_controls_per_trial": max_controls, "single_control_preferred_at_equal_worst_axis": True,
        "support_rule": "inside observed absolute control-state convex hull, independent safe bounds and reachable increment grid",
        "verification": {"sequence": "Two settled changed-state repeats at the same marked interval, then manually return to baseline and verify return",
            "conditions": ["Change only the named permitted control(s); hold camera, sources, all other controls, load and travel marks fixed.",
                "Apply recorded settling and reset procedure; inspect all native axes/stars/windows and actual intended exposure."],
            "minimum_samples_per_window": settings.get("min_samples"), "minimum_accepted_window_span_s": settings.get("min_window_span_s")},
        "stopping_rules": stopping_rules(target), "prerequisites": []}


def analyse_controls(result, settings, checkpoint=None):
    """Fit local intervention differences and assess a supported discrete trial."""
    result, settings = _map(result), _map(settings)
    parameters = {"maximum_design_condition": float(settings.get("controls_max_condition", 100.)),
        "minimum_effect_to_noise_ratio": float(settings.get("controls_min_signal_ratio", 2.)),
        "max_candidates": int(settings.get("controls_max_candidates", 4096)),
        "max_simplices": int(settings.get("controls_max_simplices", 4096)),
        "seed": int(settings.get("seed", 0)), "max_relative_model_error": .25}
    output = {"status": "unavailable", "reason": "Recorded controlled repeated interventions are required.",
        "prerequisites": ["actual control deltas/units", "at least two baseline and two changed captures per intervention",
            "compatible setup/source/window evidence", "settled physically matched travel and unchanged nuisance variables"],
        "applicability": "local observed image motion in one compatible setup/field/travel interval",
        "limitations": list(LIMITATIONS), "parameters": parameters, "guards": [],
        "jacobian": None, "optimization": {"status": "unavailable", "reason": "Response model prerequisites are not established."},
        "stopping_rules": stopping_rules(settings.get("target_px_s"))}
    try:
        normalized = validate_controls(result)
    except ValueError as error:
        output["reason"] = str(error)
        output["experimental_design"] = {"status": "unavailable", "reason": str(error), "next_experiment": None}
        return output
    controls, interventions = normalized["controls"], normalized["interventions"]
    output["controls"] = controls
    output["interventions"] = interventions
    output["physical_speed_mapping"] = normalized["physical_speed_mapping"]
    output["experimental_design"] = _experiment_design(result, normalized, settings)
    if not controls or not interventions:
        return output
    names, runs = list(controls), _map(result.get("runs"))
    design = np.asarray([[item["changes"].get(name, {}).get("value", 0.) for name in names] for item in interventions])
    scales = np.max(np.abs(design), axis=0)
    safe_scales = np.where(scales > 0, scales, 1.)
    singular = np.linalg.svd(design / safe_scales, compute_uv=False)
    rank = int(np.linalg.matrix_rank(design / safe_scales))
    condition = float(singular[0] / singular[-1]) if rank == len(names) else None
    output["identifiability"] = {"control_names": names, "control_units": [controls[n]["unit"] for n in names],
        "design_matrix": design.tolist(), "column_scale": safe_scales.tolist(), "rank": rank,
        "required_rank": len(names), "condition_number": condition, "singular_values": singular.tolist(),
        "condition_basis": "actual intervention columns scaled to observed maximum deltas, not arbitrary unit magnitudes",
        "confounded_columns": [name for name, scale in zip(names, scales) if scale == 0]}
    guards = output["guards"]
    guards.append(_guard("full_rank_well_conditioned_intervention_design", rank == len(names) and condition <= parameters["maximum_design_condition"],
        output["identifiability"], ["/interventions", "/controls"]))
    references = list(dict.fromkeys(rid for item in interventions for key in ("baseline_runs", "changed_runs") for rid in item[key]))
    output["experimental_design"] = _experiment_design(result, normalized, settings, design, safe_scales)
    confounding = [item["id"] for item in interventions if not _text(item["basis"]) or any(item[k] is not True for k in ("compatible", "settled", "travel_matched", "nuisance_unchanged"))]
    repeats_missing = [item["id"] for item in interventions if len(item["baseline_runs"]) < 2 or len(item["changed_runs"]) < 2]
    guards.append(_guard("explicit_unconfounded_repeated_interventions", not confounding and not repeats_missing,
        {"confounded_or_unconfirmed": confounding, "insufficient_repeat_groups": repeats_missing}, ["/interventions"]))
    if confounding or repeats_missing:
        output["reason"] = "Interventions are confounded/unconfirmed or lack distinct repeated baseline/changed captures."
        return output
    outcomes, errors = {}, []
    capture_owners = {}
    for rid in references:
        if checkpoint:
            checkpoint()
        run = _map(runs.get(rid))
        frames = _map(run.get("manifest")).get("frames") or _map(run.get("measurement")).get("samples") or []
        paths = tuple(sorted({frame["path"] for frame in frames
                              if isinstance(frame, Mapping) and _text(frame.get("path"))}))
        if paths:
            if paths in capture_owners:
                errors.append({"run": rid, "reason": "Recorded frame paths duplicate another named repetition.",
                               "same_capture_as": capture_owners[paths]})
            else:
                capture_owners[paths] = rid
        rows, reason = _outcomes(rid, run, settings)
        if rows is None:
            errors.append({"run": rid, "reason": reason})
        else:
            outcomes[rid] = rows
    guards.append(_guard("all_repeated_outcomes_eligible", not errors, {"failures": errors}, [f"/runs/{rid}/summary" for rid in references]))
    if errors:
        output["reason"] = "Repeated intervention outcomes have missing, poor-quality, or unsupported sample/source/window evidence."
        return output
    first = references[0]
    keys = [row["key"] for row in outcomes[first]]
    config = _map(runs[first].get("config"))
    compatible = all([row["key"] for row in outcomes[rid]] == keys
        and _map(runs[rid].get("config")).get("epoch") == config.get("epoch")
        and _map(runs[rid].get("config")).get("platform_id") == config.get("platform_id") for rid in references)
    # An explicit nuisance assertion is required but cannot contradict snapshots.
    controlled = set(name for item in interventions for name in item["changes"])
    nuisance = [_nuisance_signature(runs[rid], controlled) for rid in references]
    known_movement = any(_map(_map(runs[rid].get("config")).get("context")).get(key) is True
                         for rid in references for key in ("camera_moved", "recentered"))
    same_nuisance = all(value == nuisance[0] for value in nuisance) and not known_movement
    compatible = compatible and same_nuisance
    guards.append(_guard("matching_epochs_families_and_recorded_nuisance_state", compatible,
        {"outcome_families": [[scope, sid] for scope, sid in keys],
         "same_recorded_nuisance_state": same_nuisance, "reported_camera_movement_or_recentering": known_movement,
         "compared_nuisance_signatures": {rid: signature for rid, signature in zip(references, nuisance)}},
        [path for rid in references for path in (f"/runs/{rid}/config/context", f"/runs/{rid}/config/operating_state", f"/runs/{rid}/manifest/frames")]))
    if not compatible:
        output["reason"] = "Source/window families, epochs/platforms, or recorded nuisance states are confounded."
        return output
    coefficient_map, differences, noise_bounds, method_bounds = [], [], [], []
    coordinates = {rid: _state_coordinate(runs[rid], names, controls) for rid in references}
    absolute = all(value is not None for value in coordinates.values())
    mismatches = []
    for index, item in enumerate(interventions):
        weights = {rid: -1 / len(item["baseline_runs"]) for rid in item["baseline_runs"]}
        weights.update({rid: 1 / len(item["changed_runs"]) for rid in item["changed_runs"]})
        coefficient_map.append(weights)
        difference = sum(weight * np.stack([row["vector"] for row in outcomes[rid]]) for rid, weight in weights.items())
        differences.append(difference)
        bound = np.zeros_like(difference)
        method = np.zeros_like(difference)
        for group in (item["baseline_runs"], item["changed_runs"]):
            values = np.stack([[row["vector"] for row in outcomes[rid]] for rid in group])
            bound += np.max(np.abs(values - values.mean(axis=0)), axis=0)
            for rid in group:
                for family, row in enumerate(outcomes[rid]):
                    fit = _map(row["fit"])
                    ols = [_number(fit.get(k)) for k in ("ols_vx_px_s", "ols_vy_px_s")]
                    if all(v is not None for v in ols):
                        method[family] = np.maximum(method[family], np.abs(np.asarray(ols) - row["vector"]))
        noise_bounds.append(bound)
        method_bounds.append(method)
        for column, name in enumerate(names):
            state_groups = []
            for group in (item["baseline_runs"], item["changed_runs"]):
                values = []
                for rid in group:
                    value = _map(_map(runs[rid].get("config")).get("operating_state")).get(name)
                    if isinstance(value, Mapping):
                        if value.get("unit") != controls[name]["unit"]:
                            mismatches.append(item["id"] + ":state_unit_mismatch")
                        value = value.get("value")
                    values.append(_number(value))
                state_groups.append(values)
            if all(value is not None for group in state_groups for value in group):
                baseline_values, changed_values = state_groups
                if (any(not math.isclose(value, baseline_values[0], rel_tol=0, abs_tol=1e-9) for value in baseline_values)
                        or any(not math.isclose(value, changed_values[0], rel_tol=0, abs_tol=1e-9) for value in changed_values)
                        or not math.isclose(changed_values[0] - baseline_values[0], design[index, column], rel_tol=1e-9, abs_tol=1e-9)):
                    mismatches.append(item["id"] + ":state_delta_mismatch")
        for name, change in item["changes"].items():
            uncertainties = [value for value in (change["uncertainty"], controls[name]["measurement_uncertainty"]) if value is not None]
            if uncertainties and abs(change["value"]) <= 2 * sum(uncertainties):
                mismatches.append(item["id"] + ":unresolved_control_delta")
    guards.append(_guard("actual_delta_units_and_recorded_state_consistent", not mismatches,
        {"mismatched_interventions": mismatches, "absolute_states_recorded": absolute}, ["/controls", "/interventions", *[f"/runs/{rid}/config/operating_state" for rid in references]]))
    if mismatches:
        output["reason"] = "Recorded deltas contradict actual repeated states or are unresolved at control measurement uncertainty."
        return output
    reuse = Counter(rid for item in interventions for rid in item["baseline_runs"] + item["changed_runs"])
    output["reference_reuse"] = {"unique_run_count": len(references), "run_uses": dict(reuse),
        "shared_run_ids": [rid for rid, count in reuse.items() if count > 1],
        "independent_trial_count_claimed": False, "contrast_weights": coefficient_map}
    output["experimental_design"] = _experiment_design(result, normalized, settings, design, safe_scales, references)
    if rank != len(names) or condition > parameters["maximum_design_condition"]:
        output["reason"] = "Control effects are rank deficient or poorly conditioned; causal adjustment parameters are not identifiable."
        return output
    differences = np.asarray(differences)
    if not np.isfinite(differences).all():
        output["reason"] = "Nonfinite repeated outcome differences cannot identify a response."
        return output
    scaled_coefficients = np.linalg.lstsq(design / safe_scales, differences.reshape(len(interventions), -1), rcond=None)[0]
    jacobian = (scaled_coefficients / safe_scales[:, None]).T.reshape(len(keys), 2, len(names))
    predicted = np.einsum("ik,fak->ifa", design, jacobian)
    residual = differences - predicted
    noise = np.max(np.asarray(noise_bounds) + np.asarray(method_bounds) + np.abs(residual), axis=0)
    signal = np.max(np.abs(differences), axis=(1, 2))
    noise_per_trial = np.max(np.asarray(noise_bounds) + np.asarray(method_bounds), axis=(1, 2))
    ratios = [float(s / n) if n > 1e-12 else None for s, n in zip(signal, noise_per_trial)]
    inadequate = [interventions[i]["id"] for i, (s, n) in enumerate(zip(signal, noise_per_trial))
                  if s <= 1e-12 or s < parameters["minimum_effect_to_noise_ratio"] * n
                  or np.max(np.abs(residual[i])) > max(n, parameters["max_relative_model_error"] * s, 1e-9)]
    response_singular = np.linalg.svd(jacobian.reshape(-1, len(names)) * safe_scales, compute_uv=False)
    response_rank = int(np.linalg.matrix_rank(jacobian.reshape(-1, len(names)) * safe_scales))
    response_condition = float(response_singular[0] / response_singular[-1]) if response_rank == len(names) else None
    response_good = response_rank == len(names) and response_condition <= parameters["maximum_design_condition"]
    output["adequacy"] = {"intervention_effect_to_observed_noise_ratios": ratios,
        "observed_noise_bounds_px_s": np.asarray(noise_bounds).tolist(), "method_bounds_px_s": np.asarray(method_bounds).tolist(),
        "residuals_px_s": residual.tolist(), "response_rank": response_rank, "response_condition_number": response_condition,
        "failed_interventions": inadequate, "envelope_px_s": noise.tolist(),
        "interpretation": "Repeated-run/method/linearity diagnostics, not confidence or a mechanical cause."}
    guards.append(_guard("resolved_well_conditioned_response_and_local_model_adequacy", not inadequate and response_good,
        output["adequacy"], ["/interventions", *[row["path"] for rid in references for row in outcomes[rid]]]))
    # Estimates are retained for audit even when adequacy withholds their use.
    output["jacobian"] = {"control_names": names, "control_units": [controls[n]["unit"] for n in names],
        "outcome_families": [{"scope": scope, "source_id": sid} for scope, sid in keys],
        "values": jacobian.tolist(), "shape": "outcome_family x native_xy_axis x control",
        "units": [f"px/s per {controls[n]['unit']}" for n in names],
        "equation": "mean(changed motion) - mean(baseline motion) = J @ recorded actual control delta",
        "estimator": "unit-scaled least squares of repeated intervention outcome differences",
        "accepted_row_references": [{"run": rid, "fit_path": row["path"], "accepted_indices": row["accepted_indices"]} for rid in references for row in outcomes[rid]]}
    point_array = np.unique(np.stack(list(coordinates.values())), axis=0) if absolute else None
    output["supported_range"] = {"absolute_states_recorded": absolute,
        "absolute_control_points": point_array.tolist() if absolute else None,
        "absolute_bounds": {name: {"min_value": float(point_array[:, i].min()), "max_value": float(point_array[:, i].max()), "unit": controls[name]["unit"]} for i, name in enumerate(names)} if absolute else {},
        "recorded_delta_bounds": {name: {"min_delta": float(min(0, design[:, i].min())), "max_delta": float(max(0, design[:, i].max())), "unit": controls[name]["unit"]} for i, name in enumerate(names)},
        "rule": "convex hull of actually measured absolute control states; box bounds alone do not authorize combinations"}
    uncertainty, propagated = _joint_response_draws(runs, outcomes, references, coefficient_map, settings)
    output["uncertainty"] = uncertainty
    statistical_response_good = not uncertainty.get("known_failure", False)
    if propagated is not None:
        inverse_design = np.linalg.pinv(design / safe_scales)
        draws = propagated["differences"]
        coefficients = np.einsum("ki,bifa->bfak", inverse_design, draws) / safe_scales
        propagated["jacobian_draws"] = coefficients
        output["jacobian"]["ci95"] = np.quantile(coefficients, [.025, .975], axis=0).transpose(1, 2, 3, 0).tolist()
        output["jacobian"]["joint_draws"] = coefficients.tolist()
        output["uncertainty"]["contrast_covariance"] = np.cov(
            propagated["differences"].reshape(len(coefficients), -1), rowvar=False).tolist()
        unresolved = []
        for column, name in enumerate(names):
            anchor = np.unravel_index(np.argmax(np.abs(jacobian[:, :, column])), jacobian[:, :, column].shape)
            signal = abs(float(jacobian[anchor[0], anchor[1], column]))
            error = float(np.std(coefficients[:, anchor[0], anchor[1], column], ddof=1))
            if signal <= 3 * error:
                unresolved.append(name)
        statistical_response_good = not unresolved
        guards.append(_guard("control_response_resolved_from_available_joint_statistics",
            statistical_response_good, {"unresolved_controls": unresolved,
                "criterion": "Largest observed per-control response component exceeds three supplied propagated standard deviations; no independent-star averaging."},
            ["/models/controls/jacobian/ci95", "/interventions"]))
    if inadequate or not response_good or not statistical_response_good:
        output["reason"] = "Observed repeat noise, estimator/linearity disagreement, statistical nonidentifiability or rank/conditioning prevents a trustworthy local response."
        return output
    control_response_sensitivity = max((2 * sum(value for value in (
        change["uncertainty"], controls[name]["measurement_uncertainty"]) if value is not None)
        / (abs(change["value"]) - 2 * sum(value for value in (
            change["uncertainty"], controls[name]["measurement_uncertainty"]) if value is not None))
        for item in interventions for name, change in item["changes"].items()), default=0.)
    output["control_uncertainty"] = {
        "relative_response_sensitivity": control_response_sensitivity,
        "missing_measurement_uncertainty": [name for name in names if controls[name]["measurement_uncertainty"] is None],
        "interpretation": "Sensitivity allowance at twice the supplied control uncertainty; not a stochastic confidence interval or certified bound. Unknown control systematic errors remain unknown."}
    output.update(status="available", reason="Controlled repeated intervention differences identify an adequate local response within the observed domain.", prerequisites=[])
    known_statistics = any(_statistical_for(runs[rid], row["key"], row["fit"]).get("status") == "available"
                           for rid in references for row in outcomes[rid])
    if propagated is None and known_statistics:
        output["optimization"] = {"status": "unavailable",
            "reason": "Known outcome uncertainty cannot supply a complete joint current/response family. Do not discard it in favor of an uncertainty-free point optimization.",
            "prerequisites": ["supported joint source/window/current-repeat response ensembles"],
            "all_tracked_ci95_pass": None}
    else:
        output["optimization"] = _optimize(result, normalized, settings, names, point_array, outcomes, references, jacobian, noise, propagated, checkpoint, control_response_sensitivity)
    return output


def apply_advanced_guards(advice, result):
    """Integrate precomputed models into the existing sole recommendation API."""
    result = _map(result)
    model = _map(_map(result.get("models")).get("controls"))
    constraints = _map(result.get("observing_constraints"))
    target = _map(result.get("settings")).get("target_px_s")
    advice["stopping_rules"] = stopping_rules(target)
    advice["advanced_controls"] = {"status": model.get("status", "unavailable"),
        "reason": model.get("reason", "No controlled repeated response analysis is available."),
        "model_path": "/models/controls", "optimization_path": "/models/controls/optimization"}
    if result.get("status") == "partial":
        for pair in advice.get("per_pair", []):
            pair.pop("trial", None)
            if pair.get("status") == "conditional_trial":
                pair.update(status="withheld", decision="withhold_partial", reason="Requested evidence is incomplete; numeric trial withheld.")
        advice["next_action"] = {"kind": "complete_requested_evidence",
            "title": "Keep state unchanged; complete or review the requested evidence",
            "reason": "Partial analysis cannot authorize an adjustment.", "priority": 5, "run_ids": [],
            "verification": {"sequence": "Review preserved completed evidence and resolve the recorded partial/cancellation reason"},
            "stopping_rules": advice["stopping_rules"]}
        return advice
    if constraints.get("conditions_acceptable") is False:
        for pair in advice.get("per_pair", []):
            pair.pop("trial", None)
            if pair.get("status") == "conditional_trial":
                pair.update(status="withheld", decision="pause_conditions", reason="Reported observing conditions are too poor for a meaningful adjustment.")
        advice["next_action"] = {"kind": "pause_conditions", "title": "Pause calibration; keep the confirmed state unchanged",
            "reason": "Reported conditions are too poor for meaningful calibration. Resolve conditions/identity before measuring a response; no trial is authorized.",
            "priority": 5, "run_ids": [], "verification": {"sequence": "One clean unchanged marked interval after conditions recover"},
            "stopping_rules": advice["stopping_rules"]}
        return advice
    optimization = _map(model.get("optimization"))
    existing = _map(advice.get("next_action"))
    quality_first = existing.get("kind") in ("check_sources", "check_state", "measure_eligible_windows", "check_local_stability", "describe_session")
    model_inputs_current = False
    if model:
        try:
            normalized = validate_controls(result)
            model_inputs_current = all(normalized[key] == model.get(key)
                                       for key in ("controls", "interventions", "physical_speed_mapping"))
        except ValueError:
            model_inputs_current = False
    if existing.get("kind") == "check_sources" and model.get("status") == "available" and model_inputs_current:
        admitted = _map(_map(model.get("reference_reuse")).get("run_uses"))
        run_ids = existing.get("run_ids", [])
        if run_ids and all(rid in admitted and _outcomes(rid, _map(_map(result.get("runs")).get(rid)),
                                                      _map(result.get("settings")))[0] is not None for rid in run_ids):
            quality_first = False
            advice["advanced_controls"]["legacy_source_guard_superseded"] = {
                "run_ids": run_ids,
                "reason": "Descriptive differential motion is explicitly learned and checked per source/window by the admitted controls model; it is not assumed to be identity loss."}
    current_operation_ok = model_inputs_current
    for key in ("conditions_acceptable", "safe_marked_interval_confirmed"):
        current_operation_ok = current_operation_ok and constraints.get(key) is True
    if optimization.get("status") == "available" and model_inputs_current:
        for name, change in _map(optimization.get("changes")).items():
            control = _map(normalized["controls"].get(name))
            current_operation_ok = current_operation_ok and not _control_prerequisites(name, control)
            current_operation_ok = current_operation_ok and change.get("unit") == control.get("unit") and change.get("current_value") == control.get("current_value")
        names = _map(model.get("jacobian")).get("control_names", [])
        expected = [normalized["controls"][name]["current_value"] for name in names]
        for rid in optimization.get("baseline_runs", []):
            state = _state_coordinate(_map(_map(result.get("runs")).get(rid)), names, normalized["controls"])
            current_operation_ok = current_operation_ok and state is not None and np.allclose(state, expected, rtol=0, atol=1e-9)
        current_plan = _trial_verification_plan(result, normalized, _map(result.get("settings")),
                                               tuple(_map(optimization.get("changes"))))
        current_operation_ok = current_operation_ok and current_plan["status"] != "unavailable"
        advice["advanced_controls"]["current_trial_verification_plan"] = current_plan
    advice["guards"].append(_guard("current_advanced_control_inputs_match_evaluated_trial",
        current_operation_ok if model else None, {"model_inputs_current": model_inputs_current,
            "conditions_and_active_controls_confirmed": current_operation_ok},
        ["/controls", "/observing_constraints", "/models/controls"]))
    if (model.get("status") == "available" and optimization.get("status") == "available"
            and current_operation_ok and not quality_first and existing.get("kind") != "keep_speed"):
        advice["next_action"] = {"kind": "local_control_trial", "title": "Verify one achievable LOCAL controlled-response trial manually",
            "reason": "Repeated controlled interventions support this increment-local worst-axis/source/window prediction within tested range and independent operating bounds; improvement remains unverified.",
            "priority": 45, "run_ids": optimization.get("baseline_runs", []), "trial": optimization,
            "verification": optimization.get("verification"), "stopping_rules": advice["stopping_rules"]}
    elif model and model_inputs_current and not quality_first and existing.get("kind") not in ("keep_speed", "local_small_speed_trial"):
        # Recompute the cheap acquisition/design decision against current
        # controls, safe marks, conditions and time/costs; cached advice cannot
        # authorize a changed observation plan.
        identity = _map(model.get("identifiability"))
        design_matrix = identity.get("design_matrix")
        scales = identity.get("column_scale")
        references = list(_map(_map(model.get("reference_reuse")).get("run_uses")))
        if design_matrix is not None and scales is not None:
            design_matrix, scales = np.asarray(design_matrix), np.asarray(scales)
        else:
            design_matrix, scales = None, None
        design = _experiment_design(result, normalized, _map(result.get("settings")),
                                    design_matrix, scales, references)
        advice["advanced_controls"]["current_experimental_design"] = design
        experiment = _map(design.get("next_experiment"))
        if current_operation_ok and design.get("status") == "available" and experiment:
            advice["next_action"] = {"kind": "controlled_response_experiment", "title": "Measure one feasible discriminating control response",
                "reason": design.get("reason"), "priority": 35,
                "run_ids": experiment.get("baseline_runs_reused", []), "experiment": experiment,
                "verification": {"sequence": experiment.get("sequence"), "assessment": experiment.get("verification")},
                "stopping_rules": advice["stopping_rules"]}
        elif existing.get("kind") == "alignment_tilt_response":
            advice["next_action"] = {"kind": "confirm_control_prerequisites", "title": "Establish a feasible controlled-response experiment before adjustment",
                "reason": design.get("reason", "No independently safe achievable controlled intervention is established; do not guess a direction or amount."),
                "priority": 25, "run_ids": existing.get("run_ids", []),
                "prerequisites": design.get("failed_candidates", []),
                "verification": {"sequence": design.get("next_diagnostic", "Confirm control resolution, active state, independent limits, marks and actual capture/reset costs")},
                "stopping_rules": advice["stopping_rules"]}
    advice["next_action"]["stopping_rules"] = advice["stopping_rules"]
    return advice
