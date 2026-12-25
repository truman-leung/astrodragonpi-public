"""Pure, bounded-sample tracking inference in native X-right/Y-down pixels.

No FITS reads, writers, bootstrap draws, controller conversions or registration
are performed here. The caller establishes compatible ON/OFF and repeat states.
Accepted input-row indices and paths, not independently reselected subsets, are
authoritative for every fit. Shared bounded-pair Theil-Sen fits protect dense
inputs; ordinary least squares is a descriptive estimator cross-check only.
"""

import math
from collections.abc import Mapping
from numbers import Real
from tracking_math import robust_line


DEFAULT_SETTINGS = {
    "window_s": 30.0,
    "target_px_s": 0.5,
    "min_samples": 8,
    "min_window_span_s": 25.0,
    "source_velocity_tolerance_px_s": 0.5,
    "max_fit_pairs": 32768,
}
# Same numerical degeneracy threshold as the historical recent pair projection.
MIN_MOTOR_NORM2 = 1e-9




def _finite(value):
    return isinstance(value, Real) and not isinstance(value, bool) and math.isfinite(value)


def _settings(settings):
    out = dict(DEFAULT_SETTINGS)
    if settings is not None:
        if not isinstance(settings, Mapping):
            raise ValueError("settings must be a mapping")
        for key in out:
            if key in settings:
                out[key] = settings[key]
        if "source_velocity_tolerance_px_s" not in settings:
            out["source_velocity_tolerance_px_s"] = out["target_px_s"]
    for key in ("window_s", "target_px_s", "min_window_span_s", "source_velocity_tolerance_px_s"):
        value = out[key]
        if not _finite(value) or value < 0 or (key != "min_window_span_s" and value == 0):
            raise ValueError(f"{key} must be finite and {'nonnegative' if key == 'min_window_span_s' else 'positive'}")
        out[key] = float(value)
    n = out["min_samples"]
    if not _finite(n) or int(n) != n or n < 2:
        raise ValueError("min_samples must be an integer of at least 2")
    out["min_samples"] = int(n)
    cap = out["max_fit_pairs"]
    if not _finite(cap) or int(cap) != cap or cap < 2:
        raise ValueError("max_fit_pairs must be an integer of at least 2")
    out["max_fit_pairs"] = int(cap)
    return out


def target_status(vx, vy, ci=None, target=0.5):
    """Assess strict per-axis limits without inventing uncertainty.

    ``ci`` may contain signed two-element ``ci_x`` / ``ci_y`` intervals. Bounds
    must be finite and ordered. An interval crossing zero is NOT a clear miss
    merely because its endpoints have large absolute values. Missing/invalid
    velocities yield ``meets_point=None``; absent/invalid intervals cannot yield
    a strong pass. ``strong_pass`` / ``clear_miss`` are None when the required
    confidence information is unavailable, rather than white-noise assertions.
    """
    if not _finite(target) or target <= 0:
        raise ValueError("target must be finite and positive")

    def interval(key):
        bounds = ci.get(key) if isinstance(ci, Mapping) else None
        if isinstance(bounds, (str, bytes, Mapping)):
            return None
        try:
            lo, hi = bounds
        except (TypeError, ValueError):
            return None
        if not (_finite(lo) and _finite(hi)) or lo > hi:
            return None
        return float(lo), float(hi)

    def axis(v, bounds):
        if not _finite(v):
            return "unavailable"
        inside = abs(v) < target
        if bounds is not None:
            lo, hi = bounds
            if inside and -target < lo <= hi < target:
                return "in_ci_low"
            if lo >= target or hi <= -target:
                return "out_ci_high"
        return "in_point" if inside else "out_point"

    cx, cy = interval("ci_x"), interval("ci_y")
    sx, sy = axis(vx, cx), axis(vy, cy)
    finite_point = _finite(vx) and _finite(vy)
    meets = bool(abs(vx) < target and abs(vy) < target) if finite_point else None
    strong = (sx == "in_ci_low" and sy == "in_ci_low") if finite_point and cx and cy else None
    if finite_point and (sx == "out_ci_high" or sy == "out_ci_high"):
        clear = True
    elif finite_point and cx is not None and cy is not None:
        clear = False
    else:
        clear = None
    return {"x": sx, "y": sy, "meets_point": meets,
            "strong_pass": strong, "clear_miss": clear}


def _fit(points, min_samples, max_pairs=32768):
    if len(points) < min_samples or points[-1]["time"] - points[0]["time"] <= 1e-9:
        return None
    import numpy as np

    t = np.array([p["time"] - points[0]["time"] for p in points], dtype=np.float64)
    xy = np.array([[p["x"], p["y"]] for p in points], dtype=np.float64)
    fit = robust_line(t, xy, max_pairs=max_pairs)
    vx, vy = fit["slopes"]
    ols = np.linalg.lstsq(np.column_stack([t, np.ones(len(t))]), xy, rcond=None)[0][0]
    result = {
        "n": len(points), "span_s": float(t[-1]),
        "vx_px_s": float(vx), "vy_px_s": float(vy),
        "norm_px_s": math.hypot(vx, vy),
        "residual_rms_px": float(np.sqrt(np.mean(np.sum(fit["residuals"] ** 2, axis=1)))),
        "ols_vx_px_s": float(ols[0]), "ols_vy_px_s": float(ols[1]),
    }
    if not all(_finite(v) for v in result.values()):
        return None
    result.update(estimator=fit["estimator"], pair_count=fit["pair_count"],
                  max_fit_pairs=max_pairs)
    return result


def _velocity(fit):
    if not isinstance(fit, Mapping):
        return None
    v = fit.get("vx_px_s"), fit.get("vy_px_s")
    return [float(x) for x in v] if all(_finite(x) for x in v) else None


def _delta(fit_a, fit_b):
    a, b = _velocity(fit_a), _velocity(fit_b)
    if a is None or b is None:
        return None
    dx, dy = b[0] - a[0], b[1] - a[1]
    norm = math.hypot(dx, dy)
    if not all(_finite(x) for x in (dx, dy, norm)):
        return None
    return {"delta_vx_px_s": dx, "delta_vy_px_s": dy, "delta_vector_norm_px_s": norm}


def summarize_run(samples, settings=None):
    """Summarize explicit sample rows without adding exclusion conventions.

    Each row has epoch ``time``, ``x``, ``y``, boolean ``usable`` and optional
    ``exclusion_reason`` / provenance. Invalid or explicitly excluded rows are
    retained in quality records, never repaired. ``accepted_indices`` are input
    list positions ordered by timestamp; ``accepted_paths`` and optional manifest
    ``accepted_frame_indices`` align with that list. Window/half indices refer to
    the same input rows.

    Relative window times use consistent row ``t_rel_s`` metadata when supplied
    by the capture layer, otherwise the earliest finite selected timestamp. Bins
    are [start,end), except the final bin also includes the last sample on its
    right boundary. A capture ending exactly at 60 s therefore has two 30 s bins,
    not a third one-point bin. Nominal bin widths stay fixed, while actual bounds
    and measured ``span_s`` expose empty/short/partial sampling separately.
    """
    cfg = _settings(settings)
    samples = list(samples)
    accepted, timed, excluded, missing, invalid = [], [], [], [], []
    origin_candidates = []
    for index, row in enumerate(samples):
        if not isinstance(row, Mapping):
            invalid.append(index)
            excluded.append({"index": index, "path": None, "reasons": ["invalid_row"]})
            continue
        absent = [key for key in ("time", "x", "y", "usable") if key not in row]
        if absent:
            missing.append({"index": index, "fields": absent})
        reasons = []
        time = row.get("time")
        if _finite(time):
            time = float(time)
            timed.append((index, time))
            if _finite(row.get("t_rel_s")):
                origin_candidates.append(time - float(row["t_rel_s"]))
        else:
            reasons.append("invalid_time")
        if not (_finite(row.get("x")) and _finite(row.get("y"))):
            reasons.append("invalid_coordinates")
        if not isinstance(row.get("usable"), bool):
            reasons.append("invalid_usable_flag")
        if reasons:
            invalid.append(index)
        if row.get("usable") is not True:
            reasons.append(str(row.get("exclusion_reason") or "unusable"))
        elif row.get("exclusion_reason"):
            reasons.append(str(row["exclusion_reason"]))
        if reasons:
            excluded.append({"index": index, "path": row.get("path"), "reasons": reasons})
        else:
            accepted.append({"index": index, "path": row.get("path"),
                             "frame_index": row.get("frame_index"), "time": time,
                             "x": float(row["x"]), "y": float(row["y"])})
    accepted.sort(key=lambda p: (p["time"], p["index"]))
    local_shift_indices = [p["index"] for p in accepted
                           if samples[p["index"]].get("local_shift_flag") is True]
    origin = origin_candidates[0] if origin_candidates else (min(t for _, t in timed) if timed else None)
    if origin_candidates and not all(math.isclose(v, origin, rel_tol=0, abs_tol=1e-6)
                                     for v in origin_candidates):
        raise ValueError("sample t_rel_s metadata has inconsistent time origins")
    if accepted and accepted[0]["time"] < origin:
        raise ValueError("accepted sample precedes its declared relative-time origin")
    end = max(t for _, t in timed) if timed else None
    duration = max(0.0, end - origin) if end is not None else None
    primary = _fit(accepted, cfg["min_samples"], cfg["max_fit_pairs"])
    velocity = _velocity(primary)
    status = target_status(*(velocity or (None, None)), target=cfg["target_px_s"])

    windows = []
    if duration is not None:
        n_windows = max(1, math.ceil(duration / cfg["window_s"]))
        bins = [[] for _ in range(n_windows)]
        for p in accepted:
            k = min(int((p["time"] - origin) // cfg["window_s"]), n_windows - 1)
            bins[k].append(p)
        for k, points in enumerate(bins):
            fit = _fit(points, cfg["min_samples"], cfg["max_fit_pairs"])
            v = _velocity(fit)
            actual_start = points[0]["time"] - origin if points else None
            actual_end = points[-1]["time"] - origin if points else None
            span = actual_end - actual_start if points else None
            windows.append({
                "nominal_start_s": k * cfg["window_s"],
                "nominal_end_s": (k + 1) * cfg["window_s"],
                "actual_start_s": actual_start, "actual_end_s": actual_end,
                "span_s": span, "n": len(points), "fit": fit,
                "meets_point": target_status(*(v or (None, None)), target=cfg["target_px_s"])["meets_point"],
                "eligible_duration": span is not None and span >= cfg["min_window_span_s"],
                "accepted_indices": [p["index"] for p in points],
            })

    halves = {"first_half": None, "second_half": None, "delta": None,
              "split_s": None, "first_half_indices": [], "second_half_indices": [],
              "note": "Descriptive time-split fits; not a significance test or causal diagnosis."}
    if accepted:
        mid = accepted[0]["time"] + 0.5 * (accepted[-1]["time"] - accepted[0]["time"])
        first = [p for p in accepted if p["time"] < mid]
        second = [p for p in accepted if p["time"] >= mid]
        halves.update(first_half=_fit(first, cfg["min_samples"], cfg["max_fit_pairs"]),
                      second_half=_fit(second, cfg["min_samples"], cfg["max_fit_pairs"]), split_s=mid - origin,
                      first_half_indices=[p["index"] for p in first],
                      second_half_indices=[p["index"] for p in second])
        halves["delta"] = _delta(halves["first_half"], halves["second_half"])

    gaps = [{"from_index": a["index"], "to_index": b["index"],
             "start_s": a["time"] - origin, "end_s": b["time"] - origin,
             "gap_s": b["time"] - a["time"]}
            for a, b in zip(accepted, accepted[1:]) if b["time"] > a["time"]]
    intervals = sorted(g["gap_s"] for g in gaps)
    n_intervals = len(intervals)
    median_gap = ((intervals[n_intervals // 2] + intervals[(n_intervals - 1) // 2]) / 2
                  if intervals else None)
    large_gaps = [g for g in gaps if median_gap is not None and g["gap_s"] > 3 * median_gap]
    duplicates = [[a["index"], b["index"]] for a, b in zip(accepted, accepted[1:])
                  if a["time"] == b["time"]]
    out_of_order = any(b[1] < a[1] for a, b in zip(timed, timed[1:]))
    flags = []
    for present, flag in ((not samples, "no_samples"), (bool(missing), "missing_sample_fields"),
                          (bool(invalid), "invalid_samples"), (not accepted, "no_accepted_samples"),
                          (bool(excluded), "excluded_samples"),
                          (bool(local_shift_indices), "local_source_shift"),
                          (primary is None, "primary_fit_unavailable"),
                          (bool(duplicates), "duplicate_accepted_timestamps"),
                          (out_of_order, "input_not_time_ordered"),
                          (bool(large_gaps), "large_observed_sampling_gaps")):
        if present:
            flags.append(flag)
    if accepted:
        xr = [min(p["x"] for p in accepted), max(p["x"] for p in accepted)]
        yr = [min(p["y"] for p in accepted), max(p["y"] for p in accepted)]
    else:
        xr, yr = None, None
    return {
        "settings": cfg, "time_origin": origin, "capture_sample_span_s": duration,
        "primary_fit": primary, "windows": windows, "target": status,
        "accepted_indices": [p["index"] for p in accepted],
        "accepted_paths": [p["path"] for p in accepted],
        "accepted_frame_indices": [p["frame_index"] for p in accepted],
        "accepted_start_s": accepted[0]["time"] - origin if accepted else None,
        "accepted_end_s": accepted[-1]["time"] - origin if accepted else None,
        "quality": {"flags": flags, "n_samples": len(samples), "n_accepted": len(accepted),
                    "n_excluded": len(excluded), "excluded_samples": excluded,
                    "missing_sample_fields": missing, "invalid_sample_indices": invalid,
                    "local_shift_indices": local_shift_indices,
                    "observed_gaps": gaps, "median_accepted_interval_s": median_gap,
                    "large_observed_gaps": large_gaps, "duplicate_timestamp_indices": duplicates,
                    "gap_note": "Selected accepted-sample intervals, not evidence of missing camera frames or dense coverage."},
        "nonstationarity": halves,
        "sampled_framing": {"x_range_px": xr, "y_range_px": yr,
                            "width_px": xr[1] - xr[0] if xr else None,
                            "height_px": yr[1] - yr[0] if yr else None,
                            "bound_kind": "sampled_lower_bound", "dense_guarantee": False,
                            "note": "Accepted sampled centroids only; unobserved excursions, target extent, edge padding and within-exposure blur are not bounded."},
    }


def _sample_key(row, index):
    if row.get("path") is not None:
        return "path", str(row["path"])
    if _finite(row.get("frame_index")):
        return "frame_index", row["frame_index"]
    if _finite(row.get("time")):
        return "time", float(row["time"])
    return "input_index", index


def _source_velocity_differences(fits):
    ids = list(fits)
    differences = []
    for i, a in enumerate(ids):
        for b in ids[i + 1:]:
            delta = _delta(fits[a], fits[b])
            if delta is not None:
                differences.append({"source_a": a, "source_b": b, **delta})
    complete = len(ids) >= 2 and all(_velocity(fit) is not None for fit in fits.values())
    spread = max((d["delta_vector_norm_px_s"] for d in differences), default=None)
    return differences, spread, complete


def _source_point_pass(fits, target):
    point_pass = {s: target_status(*(_velocity(fit) or (None, None)), target=target)["meets_point"]
                  for s, fit in fits.items()}
    all_pass = (all(point_pass.values())
                if point_pass and all(v is not None for v in point_pass.values()) else None)
    return point_pass, all_pass


def summarize_sources(source_samples, settings=None):
    """Summarize single- or multi-star samples with fixed source membership.

    ``source_samples`` maps caller-validated independent source IDs to rows in
    the ``summarize_run`` contract. Frames join by path, manifest frame index,
    or exact epoch, in that priority order. Multi-star frames are accepted only
    when ALL declared stars are usable (at least two); incomplete frames remain
    excluded records. Each star's reference coordinate is fixed at the first
    simultaneously usable frame. Translation is the mean displacement from
    these fixed per-star references, anchored to the first star's reference
    coordinate, NOT an average of raw positions with changing membership.

    The result has the ordinary run-summary shape plus ``aggregate_samples``,
    ``per_source`` summaries, and ``multi_star`` diagnostics. Shared per-star
    fits use exactly the aggregate's accepted rows, including for each window.
    ``projection_eligible`` requires complete selected-frame coverage, a shared
    fit and no global/window velocity disagreement above the configured
    ``source_velocity_tolerance_px_s`` (defaults to the per-axis target).
    This tolerance is descriptive, not a significance test. The caller must
    honor the gate for pairs/repeats. ``target.meets_point`` additionally
    requires every shared-time source fit to pass; the mean-only result remains
    ``target.common_translation_point_pass``. Window point statuses use the same
    conjunction. Neither status certifies unsampled/field-wide performance.
    No rotation correction, source independence, or registration is inferred.
    """
    if not isinstance(source_samples, Mapping):
        raise ValueError("source_samples must map source IDs to sample lists")
    cfg = _settings(settings)
    if any(not isinstance(k, str) or not k for k in source_samples):
        raise ValueError("source IDs must be nonempty strings")
    sources = {source_id: list(rows) for source_id, rows in source_samples.items()}
    per_source = {source_id: summarize_run(rows, cfg) for source_id, rows in sources.items()}
    ids = list(sources)
    if len(ids) < 2:
        rows = sources[ids[0]] if ids else []
        result = dict(per_source[ids[0]]) if ids else summarize_run([], cfg)
        result.update(aggregate_samples=rows, per_source=per_source,
                      multi_star={"mode": "single_star" if ids else "no_sources",
                                  "source_ids": ids, "fixed_membership": True,
                                  "projection_eligible": bool(result["primary_fit"]),
                                  "flags": [] if ids else ["no_sources"],
                                  "note": "Single-star inference; no independent multi-star agreement evidence."})
        return result

    frames = {}
    accepted_by_source = {s: set(per_source[s]["accepted_indices"]) for s in ids}
    for source_id, rows in sources.items():
        for index, original in enumerate(rows):
            row = original if isinstance(original, Mapping) else {}
            key = _sample_key(row, index)
            entries = frames.setdefault(key, {})
            if source_id in entries:
                raise ValueError(f"duplicate frame identity for source {source_id}: {key}")
            entries[source_id] = (index, row)

    def base_row(entries):
        return next(iter(entries.values()))[1]

    ordered = sorted(frames.values(),
                     key=lambda entries: (float(base_row(entries)["time"])
                                          if _finite(base_row(entries).get("time")) else math.inf))
    complete = []
    active_sets = []
    for index, entries in enumerate(ordered):
        active = [s for s in ids if s in entries and entries[s][0] in accepted_by_source[s]]
        active_sets.append(active)
        times = [entries[s][1]["time"] for s in active]
        coherent_time = bool(times) and max(times) - min(times) <= 1e-6
        if len(active) == len(ids) and coherent_time:
            complete.append(index)
    reference_rows = ordered[complete[0]] if complete else None
    references = {s: {"x": float(reference_rows[s][1]["x"]), "y": float(reference_rows[s][1]["y"])}
                  for s in ids} if reference_rows else None
    anchor = references[ids[0]] if references else None
    aggregates = []
    dispersion = []
    complete_set = set(complete)
    for index, entries in enumerate(ordered):
        base = base_row(entries)
        row = {k: base[k] for k in ("path", "time", "t_rel_s", "frame_index", "selected_index",
                                   "window_index", "window_start_s", "window_end_s", "sampling_role") if k in base}
        row.update(x=None, y=None, usable=False, measurement_kind="shared_translation",
                   source_ids=ids, valid_source_ids=active_sets[index],
                   source_count=len(active_sets[index]), anchor_source_id=ids[0],
                   local_shift_flag=any(r.get("local_shift_flag") is True for _, r in entries.values()))
        exposures = [entries[source][1].get("exposure") for source in ids if source in entries]
        if (len(exposures) == len(ids) and all(_finite(value) and value > 0 for value in exposures)
                and all(value == exposures[0] for value in exposures)):
            row["exposure"] = float(exposures[0])
            row["exposure_basis"] = "identical_recorded_duration_for_every_declared_source_in_this_frame"
        if index not in complete_set:
            row["exclusion_reason"] = ("incomplete_fixed_source_set" if len(active_sets[index]) < len(ids)
                                       else "source_timestamp_disagreement")
        else:
            displacements = [(float(entries[s][1]["x"]) - references[s]["x"],
                              float(entries[s][1]["y"]) - references[s]["y"]) for s in ids]
            dx = sum(v[0] for v in displacements) / len(ids)
            dy = sum(v[1] for v in displacements) / len(ids)
            radii = [math.hypot(x - dx, y - dy) for x, y in displacements]
            rms = math.hypot(*radii) / math.sqrt(len(ids))
            x, y = anchor["x"] + dx, anchor["y"] + dy
            if all(_finite(v) for v in (x, y, rms)):
                row.update(x=x, y=y, usable=True, exclusion_reason=None,
                           translation_dispersion_rms_px=rms)
                dispersion.append(rms)
            else:
                row["exclusion_reason"] = "nonfinite_shared_translation"
        aggregates.append(row)

    result = summarize_run(aggregates, cfg)
    shared_indices = result["accepted_indices"]
    result["sampled_framing"].update(
        coordinate_basis="common_translation_anchored_to_reference_source",
        note=("Constructed sampled common-translation path only; see per_source for individual native centroid envelopes. "
              "No dense, full-field, within-exposure blur or physical-travel guarantee."))

    def source_fits(indices):
        return {s: _fit([{"time": aggregates[i]["time"], "x": float(ordered[i][s][1]["x"]),
                         "y": float(ordered[i][s][1]["y"])} for i in indices], cfg["min_samples"], cfg["max_fit_pairs"])
                for s in ids}

    shared_fits = source_fits(shared_indices)
    differences, spread, complete_fits = _source_velocity_differences(shared_fits)
    source_point_pass, all_sources_pass = _source_point_pass(shared_fits, cfg["target_px_s"])
    threshold = cfg["source_velocity_tolerance_px_s"]
    window_diagnostics = []
    for window in result["windows"]:
        fits = source_fits(window["accepted_indices"])
        _, window_spread, fitted = _source_velocity_differences(fits)
        per_source_pass, all_window_sources_pass = _source_point_pass(fits, cfg["target_px_s"])
        translation_pass = window["meets_point"]
        window.update(common_translation_point_pass=translation_pass,
                      per_source_point_pass=per_source_pass,
                      all_sources_point_pass=all_window_sources_pass,
                      meets_point=(translation_pass and all_window_sources_pass)
                                  if translation_pass is not None and all_window_sources_pass is not None else None)
        window_diagnostics.append({"nominal_start_s": window["nominal_start_s"],
                                   "nominal_end_s": window["nominal_end_s"],
                                   "actual_start_s": window["actual_start_s"],
                                   "actual_end_s": window["actual_end_s"],
                                   "span_s": window["span_s"], "n": window["n"],
                                   "per_source_fits": fits,
                                   "max_velocity_difference_px_s": window_spread,
                                   "velocity_agreement": window_spread <= threshold if fitted else None})
    disagreement = (spread is not None and spread > threshold
                    or any(w["velocity_agreement"] is False for w in window_diagnostics))
    flags = []
    full_coverage = len(shared_indices) == len(aggregates)
    if not full_coverage:
        flags.append("source_loss_or_invalid_common_samples")
    if not complete_fits or result["primary_fit"] is None:
        flags.append("insufficient_shared_translation_fit")
    if disagreement:
        flags.extend(["source_velocity_disagreement", "possible_field_dependent_motion"])
    result["quality"]["flags"].extend(flags)
    translation_pass = result["target"]["meets_point"]
    result["target"].update(assessment_basis="common_translation_and_all_shared_time_sources",
                            common_translation_point_pass=translation_pass,
                            per_source_point_pass=source_point_pass,
                            all_sources_point_pass=all_sources_pass,
                            source_velocity_agreement=not disagreement if complete_fits else None,
                            meets_point=(translation_pass and all_sources_pass)
                                        if translation_pass is not None and all_sources_pass is not None else None)
    result.update(aggregate_samples=aggregates, per_source=per_source,
                  multi_star={
                      "mode": "multi_star", "source_ids": ids, "fixed_membership": True,
                      "n_shared_samples": len(shared_indices), "n_selected_frames": len(aggregates),
                      "membership_changes_observed": len({tuple(a) for a in active_sets}) > 1,
                      "reference": {"time": base_row(reference_rows).get("time"),
                                    "path": base_row(reference_rows).get("path"),
                                    "anchor_source_id": ids[0], "per_source_positions": references}
                                   if reference_rows else None,
                      "shared_per_source_fits": shared_fits,
                      "shared_source_indices": {s: [ordered[i][s][0] for i in shared_indices] for s in ids},
                      "shared_fit_interval": {"actual_start_s": result["accepted_start_s"],
                                              "actual_end_s": result["accepted_end_s"],
                                              "accepted_indices": shared_indices},
                      "all_sources_point_pass": all_sources_pass,
                      "pairwise_velocity_differences": differences,
                      "max_velocity_difference_px_s": spread,
                      "source_velocity_tolerance_px_s": threshold,
                      "window_velocity_diagnostics": window_diagnostics,
                      "translation_dispersion_rms_px": math.hypot(*dispersion) / math.sqrt(len(dispersion)) if dispersion else None,
                      "translation_dispersion_max_px": max(dispersion) if dispersion else None,
                      "projection_eligible": bool(result["primary_fit"]) and full_coverage and complete_fits and not disagreement,
                      "flags": flags,
                      "note": ("Fixed-membership, anchored common translation only. Dispersion and velocity differences are descriptive, "
                               "not independent sqrt(N) confidence or a significance test. Differential motion may reflect field-dependent "
                               "motion, source identity or measurement errors; no rotation correction or registration proof is assumed. "
                               "Incomplete frames are excluded, not replaced by a different source mix. A mean-vector target pass does "
                               "not establish all-star or field-wide target attainment."),
                  })
    return result


def _feasible_multiplier(o, p, target):
    lo, hi = 0.0, math.inf
    for oi, pi in zip(o, p):
        if pi == 0:
            if abs(oi) >= target:
                return None
        else:
            a, b = (-target - oi) / pi, (target - oi) / pi
            lo, hi = max(lo, min(a, b)), min(hi, max(a, b))
    return [lo, hi] if _finite(lo) and _finite(hi) and lo < hi else None


def project_pair(on_summary, off_summary):
    """Conditional, time/local-travel-state response ``R(f)=O+f*(T-O)``.

    The caller checks explicit state/field/scale/orientation/epoch compatibility.
    ``f_opt`` is the unconstrained mathematical vector-norm optimum; it is NOT
    a physical speed correction when nonpositive. All feasible multipliers must
    satisfy f>0 and strict per-axis target bounds: the returned two-element
    interval is open at both ends. No controller number is inferred.
    For multi-star summaries, predictions and the feasible interval apply only
    to common translation, not individual-star or field-wide residuals.
    """
    t = _velocity(on_summary.get("primary_fit"))
    o = _velocity(off_summary.get("primary_fit"))
    target = _settings(on_summary.get("settings"))["target_px_s"]
    prediction_basis = ("common_translation" if on_summary.get("multi_star") or off_summary.get("multi_star")
                        else "single_star")
    out = {"T": t, "O": o, "P": None, "f_opt": None, "R_opt": None,
           "residual_norm": None, "orthogonality": None, "f_y": None,
           "f_y_is_physical": None, "both_axis_feasible_multiplier": None,
           "feasible_interval_kind": "open", "target_px_s": target,
           "prediction_basis": prediction_basis,
           "identifiable_physical_correction": False, "reason": "missing_or_nonfinite_primary_fit",
           "caveat": ("Conditional compatible ON/OFF pixel-vector comparison; time/local-travel-state linear response only. "
                      "Not a demonstrated correction, constant full-travel optimum, physical azimuth law or mechanical certification. "
                      "Reiner Vogel VNS required drive speed varies with travel; a quoted paper-design bound is not a bound on this build. "
                      "No ellipse/P1 sector model is assumed to match the built sectors; no confidence intervals are generated.")}
    if prediction_basis == "common_translation":
        out["caveat"] += (" Multi-star predicted residuals and feasible multipliers apply ONLY to common translation, "
                          "not individual-star residuals or the field; source-specific responses can diverge after multiplication.")
    if t is None or o is None:
        return out
    p = [ti - oi for ti, oi in zip(t, o)]
    if not all(_finite(v) for v in p):
        out["reason"] = "nonfinite_motor_vector"
        return out
    out["P"] = p
    motor_norm = math.hypot(*p)
    norm2 = motor_norm * motor_norm
    if not _finite(norm2) or norm2 <= MIN_MOTOR_NORM2:
        out["reason"] = "degenerate_motor_vector"
        return out
    f = -(o[0] * p[0] + o[1] * p[1]) / norm2
    r = [oi + f * pi for oi, pi in zip(o, p)]
    residual_norm = math.hypot(*r)
    orthogonality = r[0] * p[0] + r[1] * p[1]
    if not all(_finite(v) for v in (f, *r, residual_norm, orthogonality)):
        out["reason"] = "nonfinite_projection"
        return out
    fy = -o[1] / p[1] if p[1] != 0 else None
    out.update(f_opt=f, R_opt=r, residual_norm=residual_norm, orthogonality=orthogonality,
               f_y=fy if _finite(fy) else None,
               f_y_is_physical=fy > 0 if _finite(fy) else None,
               both_axis_feasible_multiplier=_feasible_multiplier(o, p, target),
               identifiable_physical_correction=f > 0,
               reason="conditional_local_projection" if f > 0 else "nonpositive_mathematical_optimum")
    return out


def compare_repeats(summary_a, summary_b):
    """Describe B-minus-A slopes, never significance or causal repeat success.

    Matching windows have identical nominal relative-time bounds. Their measured
    spans and duration eligibility are kept separately; sparse/partial matches
    are not evidence of uninterrupted performance. State/field compatibility is
    an explicit caller assertion, not inferred registration or same-target proof.
    """
    delta = _delta(summary_a.get("primary_fit"), summary_b.get("primary_fit"))
    b_windows = {(w["nominal_start_s"], w["nominal_end_s"]): w
                 for w in summary_b.get("windows", [])}
    matching = []
    for a in summary_a.get("windows", []):
        key = a["nominal_start_s"], a["nominal_end_s"]
        b = b_windows.get(key)
        if b is None:
            continue
        change = _delta(a.get("fit"), b.get("fit"))
        matching.append({"nominal_start_s": key[0], "nominal_end_s": key[1],
                         "actual_start_s_a": a.get("actual_start_s"), "actual_end_s_a": a.get("actual_end_s"),
                         "actual_start_s_b": b.get("actual_start_s"), "actual_end_s_b": b.get("actual_end_s"),
                         "span_s_a": a.get("span_s"), "span_s_b": b.get("span_s"),
                         "eligible_duration_a": a.get("eligible_duration"),
                         "eligible_duration_b": b.get("eligible_duration"),
                         "delta": change})
    return {"delta_vx_px_s": delta["delta_vx_px_s"] if delta else None,
            "delta_vy_px_s": delta["delta_vy_px_s"] if delta else None,
            "delta_vector_norm_px_s": delta["delta_vector_norm_px_s"] if delta else None,
            "matching_windows": matching,
            "note": "Descriptive B-minus-A sample-fit comparison only; no uncertainty, significance, causal-success or registration claim."}
