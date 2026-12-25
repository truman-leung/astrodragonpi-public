"""Pure, descriptive observing advice; never a controller command or actuation.

``recommend_session(result)`` consumes the supported session-result dictionaries
without fitting, reading files, mutating inputs, or assuming a platform design.
A speed trial needs complete eligible sampled windows, clean fixed identities,
within-run variation and an explicitly compatible same-operating-state ON repeat.
Variation is the largest native per-axis difference between descriptive fits;
its limit is target/2, NOT a confidence interval. Scalar mathematical predictions
retain the positive local vector-norm optimum clipped to [0.98, 1.02]. An action
additionally requires verified active mapping, reachable increments, independent
safety limits and supported range; predictions use the quantized multiplier.
The candidate must reduce the primary and sampled worst-axis drift by target/10.
Every matching shared-time star is predicted separately, including sampled windows
and the supporting repeat; a worsening axis outside the target vetoes a trial.

All numerical policy constants are exported. Settings such as the target,
window duration and minimum sample count come only from the supplied result.
Point predictions, even repeated sampled point-passes, never certify continuous
tracking, exposure sharpness, full travel, mechanical safety or runtime settings.
"""
from __future__ import annotations

import math
from collections.abc import Mapping
from numbers import Real

from tracking_controls import (advanced_motion_failures, advanced_target_pass,
                               apply_advanced_guards, assess_speed_uncertainty,
                               quantize_speed_trial)


MAX_RELATIVE_SPEED_CHANGE = 0.02
VARIATION_TARGET_FRACTION = 0.5
MIN_REDUCTION_TARGET_FRACTION = 0.1
MIN_MOTOR_NORM2_PX2_S2 = 1e-9
ARITHMETIC_TOLERANCE = 1e-9
TIME_TOLERANCE_S = 1e-6


def _mapping(value):
    return value if isinstance(value, Mapping) else {}


def _number(value):
    if isinstance(value, bool) or not isinstance(value, Real):
        return None
    try:
        value = float(value)
    except (OverflowError, ValueError):
        return None
    return value if math.isfinite(value) else None


def _vector(fit):
    fit = _mapping(fit)
    v = [_number(fit.get(k)) for k in ("vx_px_s", "vy_px_s")]
    return v if all(x is not None for x in v) else None


def _json(value):
    """Keep invalid observed numbers auditable without emitting JSON NaN/Infinity."""
    if isinstance(value, Mapping):
        return {str(k): _json(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json(v) for v in value]
    if value is None or isinstance(value, (str, bool, int)):
        return value
    n = _number(value)
    return n if n is not None else repr(value)


def _path(*parts):
    return "/" + "/".join(str(p).replace("~", "~0").replace("/", "~1") for p in parts)


def _guard(guards, name, passed, evidence, paths):
    status = "unknown" if passed is None else "passed" if passed else "failed"
    guards.append({"name": name, "status": status, "evidence": _json(evidence), "paths": paths})
    return passed is True


def _nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def _context(contexts, value):
    return contexts.get(value) if _nonempty(value) else None


def _close(a, b, *, time=False):
    a, b = _number(a), _number(b)
    return a is not None and b is not None and math.isclose(
        a, b, rel_tol=0 if time else ARITHMETIC_TOLERANCE,
        abs_tol=TIME_TOLERANCE_S if time else ARITHMETIC_TOLERANCE)


def _worst(v):
    return max(abs(x) for x in v)


def _delta_size(a, b):
    d = [abs(x - y) for x, y in zip(a, b)]
    return max(d) if all(math.isfinite(x) for x in d) else None


def _fit_eligible(fit, cfg):
    fit = _mapping(fit)
    n, span = _number(fit.get("n")), _number(fit.get("span_s"))
    return (_vector(fit) is not None and n is not None and n.is_integer()
            and n >= cfg["min_samples"] and span is not None and span > 0
            and span >= cfg["min_window_span_s"])


def _quality(summary):
    quality = _mapping(summary.get("quality"))
    required = ("flags", "n_samples", "n_accepted", "n_excluded", "local_shift_indices")
    if not all(k in quality for k in required):
        return None, quality
    n, accepted, excluded = (_number(quality[k]) for k in required[1:4])
    lists = (quality["flags"], quality["local_shift_indices"])
    if not all(isinstance(v, list) for v in lists) or any(v is None for v in (n, accepted, excluded)):
        return None, quality
    clean = (n.is_integer() and accepted.is_integer() and excluded.is_integer()
             and n > 0 and accepted == n and excluded == 0 and not any(lists))
    for key in ("excluded_samples", "missing_sample_fields", "invalid_sample_indices",
                "large_observed_gaps", "duplicate_timestamp_indices"):
        if quality.get(key):
            clean = False
    return clean, quality


def _run_context(rid, run, cfg):
    run = _mapping(run)
    config, summary = _mapping(run.get("config")), _mapping(run.get("summary"))
    root = _path("runs", rid)
    guards = []
    state = config.get("state")
    state_ok = _guard(guards, "explicit_observing_state",
                      state in ("ON", "OFF") if state is not None and _nonempty(config.get("state_source")) else None,
                      {"state": state, "state_source": config.get("state_source")},
                      [root + "/config/state", root + "/config/state_source"])
    quality_ok, quality = _quality(summary)
    selection = _mapping(_mapping(run.get("measurement")).get("selection"))
    time_exclusions = selection.get("excluded_time_frame_indices", [])
    if time_exclusions:
        quality_ok = False
    elif not isinstance(time_exclusions, list):
        quality_ok = None
    clean = _guard(guards, "clean_selected_measurements", quality_ok,
                   {"summary_quality": quality, "excluded_time_frame_indices": time_exclusions},
                   [root + "/summary/quality", root + "/measurement/selection/excluded_time_frame_indices"])
    advanced_failures = advanced_motion_failures(run, cfg["target_px_s"] if cfg else None)
    advanced_ok = _guard(guards, "no_known_advanced_motion_or_method_contradictions", not advanced_failures,
                         {"failures": advanced_failures, "models_present": list(_mapping(run.get("models")))},
                         [root + "/models", root + "/measurement/source_samples", root + "/measurement/samples"])
    settings_ok = _guard(guards, "explicit_finite_objective_and_sampling", bool(cfg) if cfg is not None else None,
                         cfg, ["/settings"])
    fit = _mapping(summary.get("primary_fit"))
    fit_ok = _guard(guards, "eligible_primary_fit", _fit_eligible(fit, cfg) if cfg else None,
                    fit, [root + "/summary/primary_fit"])
    windows = summary.get("windows")
    windows = windows if isinstance(windows, list) else []
    window_rows = [_mapping(w) for w in windows]
    duration = _number(summary.get("capture_sample_span_s"))
    complete = None
    if cfg and duration is not None and duration > 0:
        # Compare in float arithmetic instead of constructing a potentially huge
        # range from malformed durations. No window is silently dropped.
        expected = max(1, math.ceil(duration / cfg["window_s"])) if math.isfinite(duration / cfg["window_s"]) else None
        complete = expected == len(window_rows) and bool(window_rows)
        for i, w in enumerate(window_rows):
            start, end, span = (_number(w.get(k)) for k in ("actual_start_s", "actual_end_s", "span_s"))
            complete = complete and (
                _close(w.get("nominal_start_s"), i * cfg["window_s"], time=True)
                and _close(w.get("nominal_end_s"), (i + 1) * cfg["window_s"], time=True)
                and w.get("eligible_duration") is True and _fit_eligible(w.get("fit"), cfg)
                and span is not None and span >= cfg["min_window_span_s"]
                and start is not None and end is not None and _close(end - start, span, time=True)
                and _close(_mapping(w.get("fit")).get("span_s"), span, time=True)
                and _close(_mapping(w.get("fit")).get("n"), w.get("n")))
    if selection.get("empty_window_count"):
        complete = False
    if "window_count" in selection and not _close(selection["window_count"], len(window_rows)):
        complete = False
    windows_ok = _guard(guards, "all_sampled_windows_fit_and_duration_eligible", complete,
                        {"capture_sample_span_s": duration, "windows": window_rows, "selection": selection},
                        [root + "/summary/capture_sample_span_s", root + "/summary/windows", root + "/measurement/selection", "/settings"])

    multi = _mapping(summary.get("multi_star"))
    declared = config.get("sources")
    is_multi = declared is not None or bool(multi) and multi.get("mode") != "single_star"
    declared_ids = [s.get("id") if isinstance(s, Mapping) else None for s in declared] if isinstance(declared, list) else []
    source_ids = list(dict.fromkeys(s for s in declared_ids if _nonempty(s)))
    source_fits = _mapping(multi.get("shared_per_source_fits"))
    diagnostics = multi.get("window_velocity_diagnostics")
    diagnostics = diagnostics if isinstance(diagnostics, list) else []
    shared_ok = identity_ok = True
    if is_multi:
        identity_ok = (len(source_ids) >= 2 and len(source_ids) == len(declared_ids)
                       and isinstance(multi.get("source_ids"), list)
                       and all(_nonempty(s) for s in multi["source_ids"])
                       and len(set(multi["source_ids"])) == len(multi["source_ids"])
                       and set(source_ids) == set(multi["source_ids"]) == set(source_fits)
                       and multi.get("fixed_membership") is True
                       and multi.get("projection_eligible") is True and multi.get("flags") == []
                       and multi.get("n_shared_samples") == multi.get("n_selected_frames")
                       and _number(multi.get("n_shared_samples")) is not None
                       and multi.get("membership_changes_observed") is False)
        shared_ok = (identity_ok and _close(multi.get("n_shared_samples"), fit.get("n"))
                     and len(diagnostics) == len(window_rows))
        per_source = _mapping(summary.get("per_source"))
        identity_ok = identity_ok and set(per_source) == set(source_ids)
        shared_ok = shared_ok and identity_ok
        for sid in source_ids:
            sf = _mapping(source_fits.get(sid))
            sq, _ = _quality(_mapping(per_source.get(sid)))
            identity_ok = identity_ok and sq is True
            shared_ok = shared_ok and sq is True and _vector(sf) is not None
            shared_ok = shared_ok and _close(sf.get("n"), fit.get("n")) and _close(sf.get("span_s"), fit.get("span_s"), time=True)
        for w, d in zip(window_rows, diagnostics):
            d = _mapping(d)
            fits = _mapping(d.get("per_source_fits"))
            # A missing short-window fit is missing temporal evidence, not an
            # observed source loss or velocity disagreement. Fixed IDs still
            # have to match, and an explicit disagreement always takes priority.
            identity_ok = identity_ok and set(fits) == set(source_ids) and d.get("velocity_agreement") is not False
            shared_ok = shared_ok and d.get("velocity_agreement") is True and set(fits) == set(source_ids)
            for key in ("nominal_start_s", "nominal_end_s", "actual_start_s", "actual_end_s", "span_s"):
                shared_ok = shared_ok and _close(w.get(key), d.get(key), time=True)
            for sid in source_ids:
                sf = _mapping(fits.get(sid))
                shared_ok = shared_ok and _vector(sf) is not None and _close(sf.get("n"), w.get("n"))
                shared_ok = shared_ok and _close(sf.get("span_s"), w.get("span_s"), time=True)
    _guard(guards, "fixed_source_membership_without_reported_disagreement", identity_ok,
           {"mode": "multi_star" if is_multi else "single_star", "declared_source_ids": source_ids,
            "fixed_membership": multi.get("fixed_membership"), "flags": multi.get("flags"),
            "n_shared_samples": multi.get("n_shared_samples"), "n_selected_frames": multi.get("n_selected_frames"),
            "membership_changes_observed": multi.get("membership_changes_observed"),
            "max_velocity_difference_px_s": multi.get("max_velocity_difference_px_s"),
            "window_velocity_agreement": [_mapping(d).get("velocity_agreement") for d in diagnostics]},
           [root + "/config/sources", root + "/summary/multi_star", root + "/summary/per_source"])
    sources_ok = _guard(guards, "fixed_complete_agreeing_shared_time_sources", shared_ok,
                        {"mode": "multi_star" if is_multi else "single_star", "declared_source_ids": source_ids,
                         "multi_star": multi}, [root + "/config/sources", root + "/summary/multi_star", root + "/summary/per_source"])

    # Each scope stores existing fits, not newly fitted/reselected measurements.
    scopes = {"primary": {None: (fit, root + "/summary/primary_fit")}}
    for i, w in enumerate(window_rows):
        scopes[f"window:{i}"] = {None: (_mapping(w.get("fit")), root + f"/summary/windows/{i}/fit")}
    if is_multi:
        for sid in source_ids:
            scopes["primary"][sid] = (_mapping(source_fits.get(sid)), root + "/summary/multi_star/shared_per_source_fits/" + _path(sid)[1:])
        for i, d in enumerate(diagnostics[:len(window_rows)]):
            for sid in source_ids:
                scopes[f"window:{i}"][sid] = (_mapping(_mapping(_mapping(d).get("per_source_fits")).get(sid)),
                                               root + f"/summary/multi_star/window_velocity_diagnostics/{i}/per_source_fits/" + _path(sid)[1:])
    halves = _mapping(summary.get("nonstationarity"))
    first, second = _vector(halves.get("first_half")), _vector(halves.get("second_half"))
    independent_estimates = len(window_rows) >= 2 or first is not None and second is not None
    variation, variation_paths = [], []
    if fit_ok and windows_ok and sources_ok:
        for sid in (None, *source_ids):
            entries = [scope[sid] for scope in scopes.values() if sid in scope]
            split = halves if sid is None else _mapping(_mapping(_mapping(summary.get("per_source")).get(sid)).get("nonstationarity"))
            split_path = root + "/summary/nonstationarity/" if sid is None else root + "/summary/per_source/" + _path(sid)[1:] + "/nonstationarity/"
            independent_estimates = independent_estimates and (
                len(window_rows) >= 2 or all(_vector(split.get(k)) is not None for k in ("first_half", "second_half")))
            entries.extend((_mapping(split[k]), split_path + k)
                           for k in ("first_half", "second_half") if _vector(split.get(k)) is not None)
            velocities = [_vector(f) for f, _ in entries]
            variation_paths.extend(p for _, p in entries)
            if velocities and all(v is not None for v in velocities):
                spread = max(max(v[j] for v in velocities) - min(v[j] for v in velocities) for j in (0, 1))
                variation.append(spread)
            for f, _ in entries:
                ols = _vector({"vx_px_s": f.get("ols_vx_px_s"), "vy_px_s": f.get("ols_vy_px_s")})
                if ols is not None:
                    variation.append(_delta_size(_vector(f), ols))
        within = (independent_estimates and bool(variation) and all(v is not None and math.isfinite(v) for v in variation)
                  and max(variation) <= cfg["target_px_s"] * VARIATION_TARGET_FRACTION)
    else:
        within = None
    stable = _guard(guards, "small_descriptive_within_run_variation", within,
                    {"independent_time_estimates_available": independent_estimates,
                     "maximum_axis_variation_px_s": max(variation) if variation and all(v is not None for v in variation) else None,
                     "threshold_px_s": cfg["target_px_s"] * VARIATION_TARGET_FRACTION if cfg else None,
                     "includes": "primary/windows, available half fits and robust-vs-OLS differences; not CI"},
                    variation_paths or [root + "/summary/windows", root + "/summary/nonstationarity"])
    usable = state_ok and clean and settings_ok and fit_ok and windows_ok and sources_ok and stable and advanced_ok
    point_pass, known_bounds_pass, all_pass = None, None, None
    if usable:
        point_pass = all(_worst(_vector(f)) < cfg["target_px_s"] for scope in scopes.values() for f, _ in scope.values())
        point_pass = point_pass and all(_worst(v) < cfg["target_px_s"] for v in (first, second) if v is not None)
        known_bounds_pass = advanced_target_pass(run, cfg["target_px_s"])
        all_pass = point_pass and known_bounds_pass
    _guard(guards, "every_tracked_primary_and_window_point_inside_target", point_pass,
           {"meets_sampled_points": point_pass, "reported_target": summary.get("target"), "strict": True},
           [root + "/summary/target", root + "/summary/primary_fit", root + "/summary/windows", root + "/summary/multi_star"])
    _guard(guards, "no_known_field_or_uncertainty_target_failure", known_bounds_pass,
           {"known_bounds_and_field_points_do_not_veto": known_bounds_pass,
            "missing_uncertainty_is_not_a_confidence_pass": True},
           [root + "/models/field_motion/target", root + "/models/motion_family/members",
            root + "/models/uncertainty", root + "/models/per_source"])
    evidence = {"state": state, "primary_velocity_px_s": _vector(fit), "all_sampled_point_pass": point_pass,
                "all_available_bounds_and_field_points_pass": known_bounds_pass,
                "scope": "bounded accepted samples only", "platform_id": config.get("platform_id")}
    return {"id": rid, "config": config, "summary": summary, "guards": guards, "usable": usable,
            "all_pass": all_pass, "scopes": scopes, "source_ids": source_ids if is_multi else [],
            "evidence": evidence, "stable_repeats": [], "repeat_rows": []}


def _compatibility(left, right, row, *, repeat=False):
    if left is None or right is None:
        return None
    a, b = left["config"], right["config"]
    expected = "descriptive" if repeat else "conditional"
    if row.get("status") != expected or row.get("compatible") is False:
        return False if row.get("status") is not None else None
    if not _nonempty(row.get("basis")) or not _nonempty(a.get("epoch")) or not _nonempty(b.get("epoch")):
        return None
    good = (left["id"] != right["id"] and a.get("state") == "ON"
            and b.get("state") == ("ON" if repeat else "OFF")
            and a["epoch"] == b["epoch"] and a.get("platform_id") == b.get("platform_id")
            and set(left["source_ids"]) == set(right["source_ids"]))
    if repeat:
        sa, sb = a.get("operating_state"), b.get("operating_state")
        if not isinstance(sa, Mapping) or not sa or not isinstance(sb, Mapping) or not sb:
            return None
        good = good and sa == sb
    return good


def _matching_scopes(a, b):
    aw, bw = a["summary"].get("windows"), b["summary"].get("windows")
    if not isinstance(aw, list) or not isinstance(bw, list) or len(aw) != len(bw):
        return False
    return all(all(_close(_mapping(x).get(k), _mapping(y).get(k), time=True)
                   for k in ("nominal_start_s", "nominal_end_s")) for x, y in zip(aw, bw))


def _repeat_check(index, row, contexts, cfg):
    row = _mapping(row)
    a, b = _context(contexts, row.get("a")), _context(contexts, row.get("b"))
    guards = []
    root = _path("repeats", index)
    compatible = _guard(guards, "explicit_compatible_same_operating_state_repeat", _compatibility(a, b, row, repeat=True),
                        {"status": row.get("status"), "basis": row.get("basis"),
                         "operating_state_a": a["config"].get("operating_state") if a else None,
                         "operating_state_b": b["config"].get("operating_state") if b else None},
                        [root, _path("runs", row.get("a"), "config", "operating_state"), _path("runs", row.get("b"), "config", "operating_state")])
    usable = bool(a and b and a["usable"] and b["usable"])
    _guard(guards, "both_repeat_runs_fully_eligible", usable if a and b else None,
           {"a_eligible": a["usable"] if a else None, "b_eligible": b["usable"] if b else None},
           [_path("runs", row.get("a"), "summary"), _path("runs", row.get("b"), "summary")])
    same_windows = bool(a and b and _matching_scopes(a, b))
    _guard(guards, "all_repeat_windows_match", same_windows if a and b else None,
           {"all_nominal_windows_match": same_windows}, [root + "/comparison/matching_windows",
                                                        _path("runs", row.get("a"), "summary", "windows"), _path("runs", row.get("b"), "summary", "windows")])
    changes, paths = [], []
    if compatible and usable and same_windows and cfg:
        for scope, entries in a["scopes"].items():
            for sid, (fit, path) in entries.items():
                other, other_path = b["scopes"][scope][sid]
                changes.append(_delta_size(_vector(fit), _vector(other)))
                paths.extend((path, other_path))
    difference = max(changes) if changes and all(v is not None for v in changes) else None
    stable = _guard(guards, "small_descriptive_repeat_variation",
                    difference <= cfg["target_px_s"] * VARIATION_TARGET_FRACTION if difference is not None else None,
                    {"maximum_axis_difference_px_s": difference,
                     "threshold_px_s": cfg["target_px_s"] * VARIATION_TARGET_FRACTION if cfg else None,
                     "includes": "primary and every matching window, including each shared-time star; not CI"}, paths or [root + "/comparison"])
    supported = compatible and usable and same_windows and stable
    out = {"a": row.get("a"), "b": row.get("b"), "status": "stable_descriptive" if supported else "withheld",
           "reason": "Compatible sampled repeat differences are within the descriptive policy threshold; not verified success." if supported
                     else "Repeat state, complete windows, clean identities or vector stability do not establish an eligible local repeat.",
           "evidence": {"maximum_axis_difference_px_s": difference, "basis": row.get("basis")}, "guards": guards}
    for left, right in ((a, b), (b, a)):
        if left:
            left["repeat_rows"].append(index)
            if supported:
                left["stable_repeats"].append(right["id"])
    return out


def _projection(t, o):
    if t is None or o is None:
        return None
    p = [x - y for x, y in zip(t, o)]
    norm2 = p[0] * p[0] + p[1] * p[1]
    if not all(math.isfinite(v) for v in (*p, norm2)) or norm2 <= MIN_MOTOR_NORM2_PX2_S2:
        return None
    f = -(o[0] * p[0] + o[1] * p[1]) / norm2
    r = [x + f * y for x, y in zip(o, p)]
    return {"T": t, "O": o, "P": p, "f_opt": f, "R_opt": r} if all(math.isfinite(x) for x in (f, *r)) else None


def _interval(t, o, target):
    """Open positive-speed box constraints; None means proven empty, not missing."""
    lo, hi = 0.0, None
    for ti, oi in zip(t, o):
        pi = ti - oi
        if pi == 0:
            if abs(oi) >= target:
                return None
            continue
        a, b = (-target - oi) / pi, (target - oi) / pi
        if not all(math.isfinite(v) for v in (a, b)):
            raise ArithmeticError("Nonfinite local target interval")
        lo = max(lo, min(a, b))
        bound = max(a, b)
        hi = bound if hi is None else min(hi, bound)
    return [lo, hi] if hi is None or lo < hi else None


def _verification(cfg, sequence):
    return {"sequence": sequence,
            "conditions": ["Use an independently confirmed safe, physically marked travel interval; pixels and the 2% cap do not establish safety.",
                           "Keep identified sources, pointing, camera/optics, alignment/tilt and other operating conditions fixed; log resets and the actual active state.",
                           "Apply at most one deliberate change manually; do not infer a controller setting from this advice."],
            "minimum_accepted_window_span_s": cfg["min_window_span_s"] if cfg else None,
            "minimum_samples_per_window": cfg["min_samples"] if cfg else None,
            "assessment": "Compare native X/Y primary and every eligible sampled window, each declared source and same-state repeat. Point predictions are not verified success or exposure-sharpness evidence."}


def _action(kind, title, reason, priority, run_ids, cfg, sequence="ON repeat at unchanged state", trial=None):
    out = {"kind": kind, "title": title, "reason": reason, "priority": priority, "run_ids": run_ids,
           "verification": _verification(cfg, sequence)}
    if trial is not None:
        out["trial"] = trial
    return out


def _run_action(context, contexts, cfg):
    rid, guards = context["id"], context["guards"]
    bad = {g["name"] for g in guards if g["status"] != "passed"}
    if "explicit_observing_state" in bad:
        return _action("check_state", "Confirm the capture's actual tracking state", "Record ON/OFF, setup epoch and the state source before comparing vectors.", 10, [rid], cfg, "Check capture notes/logs; do not guess state from drift")
    if "clean_selected_measurements" in bad or "fixed_source_membership_without_reported_disagreement" in bad:
        return _action("check_sources", "Check source identity and the flagged samples first", "Inspect the selected-frame source previews/exclusions and establish fixed identities; if unresolved, record one short clean interval at unchanged state. Do not adjust speed from a partial or disagreeing source set.", 10, [rid], cfg, "Source/trajectory check, then one clean unchanged-state capture only if needed")
    if "no_known_advanced_motion_or_method_contradictions" in bad:
        return _action("check_local_stability", "Resolve advanced motion or method disagreement before adjustment",
                       "Jumps/regimes, missing field coverage or centroid-method/saturation diagnostics contradict a steady usable response; inspect the preserved complete trajectories and methods, then measure one clean unchanged marked interval.",
                       20, [rid], cfg, "Inspect advanced diagnostics; one unchanged marked interval only after the flagged conditions are resolved")
    if not context["usable"]:
        if "small_descriptive_within_run_variation" in bad and not bad.intersection({"eligible_primary_fit", "all_sampled_windows_fit_and_duration_eligible", "explicit_finite_objective_and_sampling", "fixed_complete_agreeing_shared_time_sources"}):
            return _action("check_local_stability", "Repeat one unchanged marked interval to check variable motion", "Window/half-fit or estimator variation exceeds the descriptive target/2 policy, or independent time estimates are unavailable; a steady adjustment is withheld.", 20, [rid], cfg)
        return _action("measure_eligible_windows", "Obtain one fully eligible unchanged marked interval", "Supply the explicit target/sampling settings and enough accepted samples and actual elapsed span for every sampled window and two within-run time estimates; nominal duration or a whole-run average is insufficient.", 15, [rid], cfg)
    if context["config"].get("state") == "OFF":
        return _action("measure_on", "Record ON at the same safe marked interval", "An OFF reference alone does not show tracking residuals or repeated target attainment.", 70, [rid], cfg, "ON with a logged operating state at the same marked interval")
    stable = context["stable_repeats"]
    if not stable:
        return _action("repeat_same_interval", "Repeat ON at the same marked interval, unchanged", "No eligible explicitly compatible same-operating-state ON repeat supports stable vectors. A point-pass alone is not repeat success; withhold numerical adjustment.", 30, [rid], cfg)
    if context["all_pass"] and all(contexts[s]["all_pass"] for s in stable):
        return _action("keep_speed", "Keep speed unchanged; check one intended imaging exposure", "Every tracked primary/window point and the compatible stable repeat meet the target locally. Begin imaging if a representative intended exposure is acceptable; this is repeated sampled evidence, not continuous or full-travel success.", 60, [rid, *stable], cfg, "One representative intended imaging exposure at the confirmed safe mark; inspect sharpness and framing")
    return _action("obtain_local_pair", "Obtain or confirm a compatible local OFF reference", "Stable ON repeats alone do not identify the local physical-speed response; use the same marked interval and fixed sources/state.", 35, [rid, *stable], cfg, "ON/OFF/ON at the same marked travel, unchanged ON operating state")


def _pair_decision(index, row, contexts, cfg, run_actions, result):
    row = _mapping(row)
    on, off = _context(contexts, row.get("on")), _context(contexts, row.get("off"))
    root = _path("pairs", index)
    guards, evidence = [], {"basis": row.get("basis"), "off_reference_uses": row.get("off_reference_uses"),
                             "off_reuse_note": "A reused OFF reference does not make independent trials."}
    out = {"on": row.get("on"), "off": row.get("off"), "decision": "withhold_adjustment", "status": "withheld", "evidence": evidence, "guards": guards}
    compatible = _guard(guards, "explicit_compatible_local_on_off", _compatibility(on, off, row),
                        {"status": row.get("status"), "basis": row.get("basis"), "reason": row.get("reason")},
                        [root, _path("runs", row.get("on"), "config"), _path("runs", row.get("off"), "config")])
    eligible = bool(on and off and on["usable"] and off["usable"])
    _guard(guards, "both_pair_runs_fully_eligible", eligible if on and off else None,
           {"on_eligible": on["usable"] if on else None, "off_eligible": off["usable"] if off else None},
           [_path("runs", row.get("on"), "summary"), _path("runs", row.get("off"), "summary")])
    repeated = bool(on and on["stable_repeats"])
    _guard(guards, "eligible_same_state_stable_on_repeat", repeated if on and on["repeat_rows"] else None,
           {"supporting_run_ids": on["stable_repeats"] if on else [], "repeat_indices": on["repeat_rows"] if on else []},
           ([_path("repeats", i) for i in on["repeat_rows"]] if on else []) or ["/repeats"])
    if on and run_actions[on["id"]]["kind"] == "keep_speed":
        action = run_actions[on["id"]]
        out.update(decision="keep_speed", status="unchanged", reason=action["reason"])
        return out, None
    if not compatible or not eligible or not repeated or not cfg:
        if on and not on["usable"]:
            action = run_actions[on["id"]]
        elif off and not off["usable"]:
            action = _run_action(off, contexts, cfg)
        elif on and not repeated:
            action = run_actions[on["id"]]
        else:
            action = _action("check_pair_compatibility", "Check the local ON/OFF comparison before adjustment", "Confirm the same identified field, image scale/orientation, setup epoch, platform and marked travel conditions; use a fresh local ON/OFF/ON if compatibility is unknown.", 25, [v for v in (row.get("on"), row.get("off")) if isinstance(v, str)], cfg, "Check comparison provenance; a local ON/OFF/ON only if the reference is not compatible")
        out["reason"] = action["reason"]
        return out, action

    scalar_failures = [failure for rid in (on["id"], off["id"], *on["stable_repeats"])
                       for failure in advanced_motion_failures(_mapping(_mapping(result.get("runs")).get(rid)),
                                                               cfg["target_px_s"], scalar=True)]
    scalar_ok = _guard(guards, "advanced_field_response_supported_by_individual_scalar_predictions",
                       not scalar_failures, {"failures": scalar_failures},
                       [_path("runs", rid, "models") for rid in (on["id"], off["id"], *on["stable_repeats"])])
    if not scalar_ok:
        action = _action("check_local_response", "Check the source/field response before a scalar speed trial",
                         "Observed-location derivative ranges or field-specific motion are not represented adequately by the local per-source constant scalar response. Use a controlled response experiment, not a center-only speed change or a guessed compass correction.",
                         25, [on["id"], off["id"]], cfg, "Keep state unchanged; inspect field/source/window motion and establish a controlled response at matched safe travel")
        out["reason"] = action["reason"]
        return out, action
    projection = _mapping(row.get("projection"))
    calculated = _projection(_vector(on["summary"].get("primary_fit")), _vector(off["summary"].get("primary_fit")))
    valid = (calculated is not None and calculated["f_opt"] > 0
             and projection.get("identifiable_physical_correction") is True
             and _close(projection.get("f_opt"), calculated["f_opt"]))
    for key in ("T", "O", "P", "R_opt"):
        observed = projection.get(key)
        valid = valid and isinstance(observed, (list, tuple)) and len(observed) == 2
        if valid:
            valid = all(_close(x, y) for x, y in zip(observed, calculated[key]))
    identifiable = _guard(guards, "finite_consistent_positive_local_projection", valid,
                          {"reported_projection": projection, "arithmetic_projection": calculated},
                          [root + "/projection", _path("runs", on["id"], "summary", "primary_fit"), _path("runs", off["id"], "summary", "primary_fit")])
    window_match = _matching_scopes(on, off) and all(_matching_scopes(contexts[s], off) for s in on["stable_repeats"])
    _guard(guards, "all_prediction_windows_match_local_reference", window_match,
           {"all_nominal_windows_match": window_match}, [_path("runs", r, "summary", "windows") for r in (on["id"], off["id"], *on["stable_repeats"])])
    if not identifiable or not window_match:
        action = _action("check_local_response", "Measure one unchanged local ON/OFF/ON response", "A degenerate, nonpositive, inconsistent projection or unmatched windows cannot authorize a positive local speed trial. Check state/source provenance and the same marked interval, not a guessed controller change.", 25, [on["id"], off["id"]], cfg, "ON/OFF/ON at the same marked travel and unchanged ON operating state")
        out["reason"] = action["reason"]
        return out, action

    f = min(1 + MAX_RELATIVE_SPEED_CHANGE, max(1 - MAX_RELATIVE_SPEED_CHANGE, calculated["f_opt"]))
    application = quantize_speed_trial(result, f, MAX_RELATIVE_SPEED_CHANGE)
    if application.get("status") == "available":
        name, current = application["control"], application["current_value"]
        matched = True
        for rid in (on["id"], *on["stable_repeats"]):
            observed = _mapping(contexts[rid]["config"].get("operating_state")).get(name)
            if isinstance(observed, Mapping):
                matched = matched and observed.get("unit") == application["unit"]
                observed = observed.get("value")
            matched = matched and _close(observed, current)
        if not matched:
            application = {"status": "unavailable",
                           "reason": "Mapped confirmed active state is not recorded consistently in the measured ON/repeat states.",
                           "prerequisites": ["same-unit mapped control value in measured ON/repeat operating_state"]}
    application_ok = _guard(guards, "achievable_active_safe_supported_speed_control",
                            application.get("status") == "available",
                            application, ["/controls", "/physical_speed_mapping", "/models/controls/supported_range"])
    if application_ok:
        f = application["physical_speed_multiplier"]
    records, paths, infeasible = [], [], []
    try:
        for rid in (on["id"], *on["stable_repeats"]):
            current = contexts[rid]
            for scope, entries in current["scopes"].items():
                for sid, (fit, fit_path) in entries.items():
                    off_fit, off_path = off["scopes"][scope][sid]
                    t, o = _vector(fit), _vector(off_fit)
                    p = [x - y for x, y in zip(t, o)]
                    residual = [x + f * y for x, y in zip(o, p)]
                    if not all(math.isfinite(x) for x in (*p, *residual)):
                        raise ArithmeticError("Nonfinite per-source prediction")
                    interval = _interval(t, o, cfg["target_px_s"])
                    if interval is None:
                        infeasible.append({"run": rid, "scope": scope, "source_id": sid})
                    records.append({"run": rid, "scope": scope, "source_id": sid,
                                    "current_velocity_px_s": t, "off_velocity_px_s": o,
                                    "motor_response_px_s": p, "predicted_velocity_px_s": residual,
                                    "predicted_point_pass": _worst(residual) < cfg["target_px_s"],
                                    "positive_speed_target_interval_open": interval, "paths": [fit_path, off_path]})
                    paths.extend((fit_path, off_path))
    except (ArithmeticError, OverflowError):
        _guard(guards, "finite_all_source_predictions", False, {"reason": "Nonfinite per-source arithmetic; no numerical adjustment."}, paths)
        action = _action("check_local_response", "Check the invalid local response inputs", "Nonfinite per-source arithmetic prevents a numerical physical-speed recommendation.", 25, [on["id"], off["id"]], cfg)
        out["reason"] = action["reason"]
        return out, action
    _guard(guards, "finite_all_source_predictions", True, {"prediction_records": len(records)}, paths)
    common_interval = [0.0, None]
    for record in records:
        interval = record["positive_speed_target_interval_open"]
        if interval is None:
            common_interval = None
            break
        common_interval[0] = max(common_interval[0], interval[0])
        if interval[1] is not None:
            common_interval[1] = interval[1] if common_interval[1] is None else min(common_interval[1], interval[1])
        if common_interval[1] is not None and common_interval[0] >= common_interval[1]:
            common_interval = None
            break
    feasible = _guard(guards, "speed_only_can_meet_all_local_sampled_axis_targets", common_interval is not None,
                       {"infeasible_individual_predictions": infeasible,
                        "all_tracked_sources_windows_repeats_interval_open": common_interval,
                        "primary_speed_invariant_remainder_px_s": calculated["R_opt"],
                        "note": "The aggregate projection interval is not used as per-star feasibility."}, paths)
    evidence["point_predictions"] = records
    if not feasible:
        action = _action("alignment_tilt_response", "Measure a controlled local alignment/tilt response", "Speed-only is insufficient locally under the conditional model: a speed-invariant remainder or incompatible per-source/window responses prevents the strict two-axis target at a shared positive speed. Try one logged alignment OR tilt change and return to baseline; no physical direction/degrees or mechanical diagnosis is inferred.", 40, [on["id"], off["id"], *on["stable_repeats"]], cfg, "Baseline ON/OFF/ON, one manual alignment-or-tilt response trial, then return-to-baseline ON/OFF/ON at the same confirmed safe marked interval")
        out.update(decision="speed_only_insufficient_locally", status="conditional_diagnostic", reason=action["reason"])
        return out, action

    violations = [r for r in records if any(abs(after) >= cfg["target_px_s"] and abs(after) > abs(before) + ARITHMETIC_TOLERANCE
                                           for before, after in zip(r["current_velocity_px_s"], r["predicted_velocity_px_s"]))]
    no_degradation = _guard(guards, "no_tracked_source_axis_degradation_outside_target", not violations,
                            {"violations": violations, "applies_to": "common translation AND each matched shared-time source, primary/windows/repeats"}, paths)
    baseline = max(_worst(r["current_velocity_px_s"]) for r in records)
    predicted = max(_worst(r["predicted_velocity_px_s"]) for r in records)
    reduction = baseline - predicted
    primary_reductions = [_worst(r["current_velocity_px_s"]) - _worst(r["predicted_velocity_px_s"])
                          for r in records if r["scope"] == "primary" and r["source_id"] is None]
    minimum = cfg["target_px_s"] * MIN_REDUCTION_TARGET_FRACTION
    reduces = _guard(guards, "demonstrable_worst_absolute_axis_reduction", reduction >= minimum
                      and all(d >= minimum for d in primary_reductions),
                      {"current_sampled_worst_absolute_axis_px_s": baseline,
                       "predicted_sampled_worst_absolute_axis_px_s": predicted, "reduction_px_s": reduction,
                       "primary_reductions_px_s": primary_reductions, "minimum_reduction_px_s": minimum,
                       "objective": "worst absolute native-axis drift, not vector norm"}, paths)
    _guard(guards, "local_physical_speed_trial_within_two_percent", abs(f - 1) <= MAX_RELATIVE_SPEED_CHANGE + ARITHMETIC_TOLERANCE,
           {"relative_change_percent": 100 * (f - 1), "cap_percent": 100 * MAX_RELATIVE_SPEED_CHANGE,
            "mechanical_safety_established": False}, [root + "/projection/f_opt"])
    if not no_degradation or not reduces:
        action = _action("check_local_response", "Keep speed unchanged; check the local response", "The capped candidate does not demonstrably reduce worst absolute-axis drift without worsening an out-of-target tracked-source axis. Do not treat a vector-norm or aggregate improvement as a cure; obtain a clean local ON/OFF/ON at the same marked interval.", 25, [on["id"], off["id"]], cfg, "Unchanged-state ON/OFF/ON at the same confirmed safe marked interval")
        out["reason"] = action["reason"]
        return out, action
    if not application_ok:
        action = _action("confirm_control_mapping", "Confirm an achievable safe physical-speed control before adjustment",
                         "The local mathematical projection is retained, but no numeric action is authorized without verified physical-speed mapping, confirmed active state, an achievable increment, independent operating limits and supported range.",
                         35, [on["id"], off["id"], *on["stable_repeats"]], cfg,
                         "Confirm missing control/mapping/range prerequisites; otherwise keep state unchanged and obtain one clean marked diagnostic interval")
        action["prerequisites"] = application.get("prerequisites", [])
        evidence["mathematical_candidate"] = {"physical_speed_multiplier": f,
                                              "predicted_worst_absolute_axis_px_s": predicted,
                                              "actionable": False}
        out.update(reason=action["reason"], status="withheld_control_prerequisites",
                   decision="withhold_adjustment")
        return out, action
    uncertainty = assess_speed_uncertainty(result, records, off["id"], f,
        cfg["target_px_s"], minimum, row.get("uncertainty"))
    evidence["fixed_achievable_trial_uncertainty"] = uncertainty
    _guard(guards, "no_known_uncertainty_veto_for_achievable_fixed_trial",
        uncertainty.get("supports_trial"), uncertainty,
        [root + "/uncertainty", *[_path("runs", rid, "models", "motion_family")
                                    for rid in (on["id"], off["id"], *on["stable_repeats"])]])
    if uncertainty.get("supports_trial") is False:
        action = _action("check_response_uncertainty", "Keep state unchanged; resolve the uncertain local response",
            "Available saved statistical evidence does not support the required reduction at the achievable fixed control increment. Do not substitute optimized-per-draw residuals or a QUICK point estimate; inspect the conditional response uncertainty and obtain one clean unchanged matched interval only after its prerequisites are resolved.",
            25, [on["id"], off["id"], *on["stable_repeats"]], cfg,
            "Inspect the saved response/method/conditions diagnostics; unchanged-state matched ON/OFF/ON if additional eligible evidence is needed")
        out.update(reason=action["reason"], status="withheld_known_uncertainty", decision="withhold_adjustment")
        return out, action
    trial = {"physical_speed_multiplier": f, "reference": "current measured ON physical speed = 1",
             "relative_change_percent": 100 * (f - 1), "application": "manual only, using the independently supplied verified active physical-speed mapping and achievable control_application; no command or actuation",
             "prediction_kind": "conditional local point prediction, not verified success",
             "formula": "R(f) = O + f * (T - O)", "target_px_s": cfg["target_px_s"],
             "current_worst_absolute_axis_px_s": baseline, "predicted_worst_absolute_axis_px_s": predicted,
             "predicted_reduction_px_s": reduction,
             "all_sampled_tracked_predictions_meet_point": all(r["predicted_point_pass"] for r in records),
             "control_application": application,
             "uncertainty": uncertainty}
    action = _action("local_small_speed_trial", "Try one LOCAL SMALL physical-speed change manually", "Clean complete sampled windows and a compatible same-state stable repeat support this capped local point prediction. Confirm a safe marked interval and the physical-speed control before applying it; change speed only, then verify rather than claim success. No full-travel optimum is inferred.", 50, [on["id"], off["id"], *on["stable_repeats"]], cfg, "After the one manual speed change, record ON/OFF/ON at the same confirmed safe marked travel and fixed sources/alignment; compare with the unchanged-state baseline", trial)
    out.update(decision="local_small_speed_trial", status="conditional_trial", reason=action["reason"], trial=trial)
    return out, action


def recommend_session(result):
    """Return prioritized advice and auditable guards, without mutation or I/O.

    Paths are RFC 6901 JSON pointers into the supplied session result. Missing or
    invalid evidence is unknown/failed and never authorizes a numeric adjustment.
    Lowest action priority wins; quality/window/stability/provenance/repeat checks
    precede adjustments. Each run/pair remains scoped to its own platform/epoch.
    The fixed 2%, target/2 and target/10 policy thresholds are descriptive limits,
    not confidence, mechanical-safety or controller-mapping claims. No controller
    command is emitted, even if the input includes reported controller settings.
    """
    result = _mapping(result)
    settings = _mapping(result.get("settings"))
    cfg = {k: _number(settings.get(k)) for k in ("target_px_s", "window_s", "min_samples", "min_window_span_s")}
    cfg_valid = (all(v is not None for v in cfg.values()) and cfg["target_px_s"] > 0 and cfg["window_s"] > 0
                 and cfg["min_samples"].is_integer() and cfg["min_samples"] >= 2
                 and 0 <= cfg["min_window_span_s"] <= cfg["window_s"])
    cfg = cfg if cfg_valid else None
    guards = []
    _guard(guards, "explicit_session_target_and_sampling", cfg_valid if settings else None, settings, ["/settings"])
    runs = _mapping(result.get("runs"))
    contexts = {rid: _run_context(rid, run, cfg) for rid, run in runs.items() if _nonempty(rid)}
    repeats = result.get("repeats")
    repeats = repeats if isinstance(repeats, list) else []
    repeat_checks = [_repeat_check(i, row, contexts, cfg) for i, row in enumerate(repeats)]
    for context in contexts.values():
        if context["config"].get("state") == "ON":
            _guard(context["guards"], "eligible_same_state_stable_on_repeat",
                   bool(context["stable_repeats"]) if context["repeat_rows"] else None,
                   {"supporting_run_ids": context["stable_repeats"], "repeat_indices": context["repeat_rows"]},
                   [_path("repeats", i) for i in context["repeat_rows"]] or ["/repeats"])
    run_actions = {rid: _run_action(context, contexts, cfg) for rid, context in contexts.items()}
    per_run = {rid: {"decision": run_actions[rid]["kind"], "status": "descriptive" if c["usable"] else "withheld",
                     "reason": run_actions[rid]["reason"], "evidence": c["evidence"], "guards": c["guards"],
                     "supporting_repeat_run_ids": c["stable_repeats"]} for rid, c in contexts.items()}
    pairs = result.get("pairs")
    pairs = pairs if isinstance(pairs, list) else []
    per_pair, pair_actions = [], []
    for index, row in enumerate(pairs):
        decision, action = _pair_decision(index, row, contexts, cfg, run_actions, result)
        per_pair.append(decision)
        if action:
            pair_actions.append(action)
    # Two competing OFF-derived numerical trials for the same ON run are not a
    # uniquely supported adjustment. Resolve the local reference, not list order.
    conflicted = set()
    for rid in contexts:
        trials = [p for p in per_pair if p["on"] == rid and p.get("trial")]
        if len(trials) > 1 and not all(_close(p["trial"]["physical_speed_multiplier"], trials[0]["trial"]["physical_speed_multiplier"]) for p in trials[1:]):
            conflicted.add(rid)
            for p in trials:
                p.pop("trial")
                p.update(decision="withhold_adjustment", status="withheld", reason="Compatible local OFF references produce different capped trials; establish one contemporaneous local reference before adjustment.")
                _guard(p["guards"], "agreement_between_local_off_reference_trials", False,
                       {"on_run": rid, "pair_indices": [i for i, entry in enumerate(per_pair) if entry["on"] == rid]}, ["/pairs"])
            pair_actions.append(_action("check_local_reference", "Resolve the differing local OFF references", "Different local reference pairs propose different physical-speed trials; record one contemporaneous same-mark ON/OFF/ON without adjustment.", 25, [rid], cfg, "Unchanged-state ON/OFF/ON at the same safe marked interval"))
    pair_actions = [a for a in pair_actions if not (a["kind"] == "local_small_speed_trial" and a["run_ids"][0] in conflicted)]
    paired_ons = {p["on"] for p in per_pair if _nonempty(p["on"]) and p["on"] in contexts}
    # An explicitly same-state repeat already predicted against a validated
    # pair's OFF is not an unrelated run still needing its own OFF acquisition.
    # Suppress only that missing-reference action; every genuine diagnostic and
    # every unrelated run retains its ordinary priority.
    covered_repeats = {}
    for index, pair in enumerate(per_pair):
        if pair["status"] in ("conditional_trial", "conditional_diagnostic", "withheld_control_prerequisites", "withheld_known_uncertainty") and pair["on"] in paired_ons:
            for rid in contexts[pair["on"]]["stable_repeats"]:
                covered_repeats.setdefault(rid, []).append(index)
    actions = pair_actions + [a for rid, a in run_actions.items()
                              if not (rid in covered_repeats and a["kind"] == "obtain_local_pair")
                              and (rid not in paired_ons or a["kind"] in ("keep_speed", "check_sources", "check_state", "measure_eligible_windows", "check_local_stability", "repeat_same_interval"))]
    if actions:
        next_action = min(actions, key=lambda a: a["priority"])
    else:
        next_action = _action("describe_session", "Supply one completed, explicitly described capture", "No usable run decision is available. Record actual tracking state, target/sampling settings and identified sources; do not infer an adjustment from missing measurements.", 10, [], cfg, "Inspect one completed capture and choose fixed source identities before measurement")
    for rid in contexts:
        candidates = [a for a in pair_actions if a["run_ids"] and a["run_ids"][0] == rid]
        if candidates and run_actions[rid]["kind"] == "obtain_local_pair":
            best = min(candidates, key=lambda a: a["priority"])
            per_run[rid].update(decision=best["kind"], reason=best["reason"])
    for rid, indices in covered_repeats.items():
        if per_run[rid]["decision"] == "obtain_local_pair":
            per_run[rid].update(decision="supports_evaluated_local_pair",
                                reason="This explicitly compatible same-state ON repeat is already evaluated against the local pair's OFF reference. Reusing that OFF supports the conditional comparison, not an independent trial.")
            per_run[rid]["evidence"]["shared_local_off_references"] = [
                {"pair_index": i, "on": per_pair[i]["on"], "off": per_pair[i]["off"],
                 "paths": [_path("pairs", i), *[_path("repeats", j) for j in contexts[rid]["repeat_rows"]]]}
                for i in indices]
    policy = {"version": 2, "max_relative_speed_trial": MAX_RELATIVE_SPEED_CHANGE,
              "max_relative_speed_trial_percent": 100 * MAX_RELATIVE_SPEED_CHANGE,
              "variation_target_fraction": VARIATION_TARGET_FRACTION,
              "variation_threshold_px_s": cfg["target_px_s"] * VARIATION_TARGET_FRACTION if cfg else None,
              "minimum_predicted_reduction_target_fraction": MIN_REDUCTION_TARGET_FRACTION,
              "minimum_predicted_reduction_px_s": cfg["target_px_s"] * MIN_REDUCTION_TARGET_FRACTION if cfg else None,
              "minimum_motor_norm2_px2_s2": MIN_MOTOR_NORM2_PX2_S2,
              "arithmetic_tolerance": ARITHMETIC_TOLERANCE, "time_comparison_tolerance_s": TIME_TOLERANCE_S,
              "variation_kind": "descriptive maximum per-axis fit spread/difference; not CI",
              "candidate_rule": "positive vector-norm optimum clipped to 1 +/- 2%, quantized using supplied verified mapping and independent bounds/range, then worst-absolute-axis and individual-source vetoes",
              "complete_window_rule": "every nominal sampled bin has a finite fit and sufficient actual accepted span/sample count",
              "repeat_rule": "explicit compatible ON/ON, identical nonempty operating_state, all matching eligible windows and each source within target/2",
              "priority_order": ["source/state check", "eligible windows", "within-run stability", "comparison/response check", "same-state repeat", "local OFF", "alignment/tilt response", "local small speed trial", "keep speed/imaging", "ON measurement"]}
    return _json(apply_advanced_guards({"schema_version": 1, "status": "advisory_only", "policy": policy,
                  "objective": {"metric": "minimize worst absolute native-axis drift", "target_px_s": cfg["target_px_s"] if cfg else None,
                                "criterion": "abs(vx) < target AND abs(vy) < target for every tracked source and eligible sampled window",
                                "coordinates": "native FITS X right / Y down", "speed_multiplier_unit": "dimensionless relative physical speed"},
                  "next_action": next_action, "per_run": per_run, "per_pair": per_pair, "repeat_checks": repeat_checks, "guards": guards,
                  "controller_conversion": {"available": False, "scope": "unsupplied hardware-specific controller mapping",
                      "reason": "No hardware-specific conversion or runtime readback is inferred from reported settings or defaults. An authorized control_application uses only the supplied verified active mapping; no controller command or actuation is emitted."},
                  "assumptions": ["Explicit compatibility/basis and operating-state snapshots are observer assertions, not registration or runtime readback proof.",
                                  "Local R(f)=O+f*(T-O) assumes unchanged identified field, camera/optics, alignment and marked travel conditions.",
                                  "A manually applied physical-speed or alignment/tilt trial requires independent confirmation of a safe marked interval and suitable controls."],
                  "limitations": ["Point predictions and repeated sampled point-passes are not confidence-confirmed or uninterrupted success.",
                                  "No untracked-source, whole-field, full-travel, exposure-blur or safe mechanical-limit guarantee.",
                                  "No platform-design, controller, compass heading, sky direction, adjustment degrees or mechanical cause is inferred.",
                                  "Shared OFF references are correlated evidence, not independent trials; deep analysis is not launched."]}, result))
