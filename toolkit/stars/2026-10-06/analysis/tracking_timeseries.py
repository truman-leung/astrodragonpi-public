"""Motion regimes and sampling-limited imaging diagnostics in native pixels.

Nothing here edits a measurement, reacquires a source or identifies a mechanical
cause. Robust bounded-influence losses are used for *detection*, never to clip the
saved trajectory or its framing envelope. All temporal models use the same
explicit usable/nonexcluded rows as the measurement layer.

QUICK: bounded line comparison and lightweight adjacent-step/source flags.
STANDARD/CAMPAIGN: robust, minimum-size piecewise-affine screening and fits.
DEEP: the same analysis plus threshold sensitivity, per-regime spectra/Allan
statistics and independently registered instantaneous-trace exposure integration.
These operations are chosen by mode, not by an apparent problem in the data.
"""
from collections.abc import Mapping
from numbers import Real
import math

import numpy as np

from tracking_math import robust_line


DEFAULT_PARAMETERS = {
    "min_segment_points": 8,
    "max_segments": 16,
    "threshold_sigma": 6.0,
    "min_jump_px": 1.0,
    "min_drift_change_px_s": 0.05,
    "robust_candidates": 8,
    "gap_factor": 3.0,
    "regularity_tolerance": 0.02,
    "spectrum_min_samples": 64,
    "spectrum_min_cycles": 4.0,
    "max_frequency_points": 1024,
    "allan_min_pairs": 8,
    "minimum_trace_intervals": 4,
    "sensitivity_factors": [0.75, 1.25],
}


def _finite(value):
    return isinstance(value, Real) and not isinstance(value, bool) and math.isfinite(value)


def _checkpoint(callback):
    if callback is not None:
        callback()


def _parameters(settings):
    if not isinstance(settings, Mapping):
        raise ValueError("settings must be a mapping")
    mode = str(settings.get("mode", "QUICK")).upper()
    if mode not in ("QUICK", "STANDARD", "DEEP", "CAMPAIGN"):
        raise ValueError("unknown time-series analysis mode")
    supplied = settings.get("time_series", {})
    if not isinstance(supplied, Mapping):
        raise ValueError("settings.time_series must be a mapping")
    unknown = set(supplied) - set(DEFAULT_PARAMETERS)
    if unknown:
        raise ValueError(f"unknown time_series parameters: {sorted(unknown)}")
    cfg = dict(DEFAULT_PARAMETERS)
    cfg.update(supplied)
    for key, minimum in (("min_segment_points", 3), ("max_segments", 1),
                         ("robust_candidates", 1), ("spectrum_min_samples", 8),
                         ("max_frequency_points", 16), ("allan_min_pairs", 4),
                         ("minimum_trace_intervals", 4)):
        value = cfg[key]
        if not _finite(value) or int(value) != value or value < minimum:
            raise ValueError(f"{key} must be an integer >= {minimum}")
        cfg[key] = int(value)
    for key in ("threshold_sigma", "min_jump_px", "min_drift_change_px_s", "gap_factor",
                "regularity_tolerance", "spectrum_min_cycles"):
        if not _finite(cfg[key]) or cfg[key] <= 0:
            raise ValueError(f"{key} must be positive and finite")
        cfg[key] = float(cfg[key])
    if cfg["gap_factor"] <= 1 or cfg["regularity_tolerance"] >= 0.1:
        raise ValueError("gap_factor must exceed 1 and regularity_tolerance must be < 0.1")
    factors = cfg["sensitivity_factors"]
    if (not isinstance(factors, (list, tuple)) or len(factors) > 4
            or any(not _finite(f) or not 0.25 <= f <= 2 for f in factors)):
        raise ValueError("sensitivity_factors requires at most four factors in [0.25,2]")
    cfg["sensitivity_factors"] = list(dict.fromkeys(float(f) for f in factors))
    max_pairs = settings.get("max_fit_pairs", 32768)
    if not _finite(max_pairs) or int(max_pairs) != max_pairs or max_pairs < 2:
        raise ValueError("max_fit_pairs must be an integer >= 2")
    cfg["max_fit_pairs"] = int(max_pairs)
    return mode, cfg


def _result(status, reason, prerequisites, limitations=(), **values):
    return {"status": status, "reason": reason, "prerequisites": list(prerequisites),
            "limitations": list(limitations), **values}


def _accepted(samples):
    accepted, excluded, origins = [], [], []
    for index, row in enumerate(samples):
        if not isinstance(row, Mapping):
            excluded.append({"input_index": index, "reasons": ["invalid_row"]})
            continue
        reasons = []
        if not _finite(row.get("time")):
            reasons.append("invalid_time")
        if not all(_finite(row.get(c)) for c in ("x", "y")):
            reasons.append("invalid_coordinates")
        if row.get("usable") is not True:
            reasons.append(str(row.get("exclusion_reason") or "unusable"))
        elif row.get("exclusion_reason"):
            reasons.append(str(row["exclusion_reason"]))
        if _finite(row.get("time")) and _finite(row.get("t_rel_s")):
            origins.append(float(row["time"]) - float(row["t_rel_s"]))
        if reasons:
            excluded.append({"input_index": index, "path": row.get("path"), "reasons": reasons})
        else:
            accepted.append({**row, "input_index": index})
    accepted.sort(key=lambda row: (row["time"], row["input_index"]))
    origin = origins[0] if origins else (float(accepted[0]["time"]) if accepted else None)
    if origins and any(not math.isclose(v, origin, rel_tol=0, abs_tol=1e-6) for v in origins):
        raise ValueError("sample t_rel_s metadata has inconsistent time origins")
    if accepted and origin > accepted[0]["time"]:
        raise ValueError("accepted sample precedes relative-time origin")
    return accepted, excluded, origin


def _sampling(trajectory, cfg):
    times = np.array([r["time"] for r in trajectory], dtype=np.float64)
    dt = np.diff(times)
    positive = dt[dt > 0]
    cadence = float(np.median(positive)) if len(positive) else None
    duplicates = [[trajectory[i]["input_index"], trajectory[i + 1]["input_index"]]
                  for i in np.flatnonzero(dt == 0)]
    gap_positions = (np.flatnonzero(dt > cfg["gap_factor"] * cadence) + 1
                     if cadence is not None else np.array([], dtype=int))
    gaps = [{"left_index": trajectory[k - 1]["input_index"],
             "right_index": trajectory[k]["input_index"],
             "time_interval": [float(times[k - 1]), float(times[k])],
             "span_s": float(dt[k - 1])} for k in gap_positions]
    return {"n": len(times), "span_s": float(times[-1] - times[0]) if len(times) else None,
            "median_interval_s": cadence,
            "min_interval_s": float(positive.min()) if len(positive) else None,
            "max_interval_s": float(positive.max()) if len(positive) else None,
            "duplicate_timestamp_indices": duplicates, "gaps": gaps,
            "gap_definition": f"accepted-sample interval > {cfg['gap_factor']:g} times median interval",
            "coverage_kind": "accepted_centroid_samples_not_continuous_coverage",
            "note": "Intervals include deliberate sampling and exclusions; they do not prove dropped camera frames."}, gap_positions


def _framing(trajectory):
    if not trajectory:
        return _result("unavailable", "No accepted positions", ["accepted native-image positions"],
                       complete_accepted_trajectory=True, bound_kind="sampled_lower_bound")
    xy = np.array([[r["x"], r["y"]] for r in trajectory], dtype=np.float64)
    lo, hi = xy.min(axis=0), xy.max(axis=0)
    return _result("available", "Envelope of every accepted original position, including changes",
                   ["source identity and native coordinate convention retained"],
                   ["Unobserved excursions, target extent, edge clearance and within-exposure motion are not bounded.",
                    "A sampled envelope is a lower bound even when all available image centroids were measured."],
                   x_range_px=[float(lo[0]), float(hi[0])], y_range_px=[float(lo[1]), float(hi[1])],
                   width_px=float(hi[0] - lo[0]), height_px=float(hi[1] - lo[1]),
                   endpoint_displacement_px=(xy[-1] - xy[0]).tolist(),
                   sampled_path_length_px=float(np.linalg.norm(np.diff(xy, axis=0), axis=1).sum()),
                   accepted_indices=[r["input_index"] for r in trajectory],
                   complete_accepted_trajectory=True, bound_kind="sampled_lower_bound", dense_guarantee=False)


def _noise(residuals):
    if not len(residuals):
        return 0.0
    centred = residuals - np.median(residuals, axis=0)
    return float(np.max(1.4826 * np.median(np.abs(centred), axis=0)))


def _local_noise(t, xy):
    if len(t) < 3:
        return 0.0
    fraction = ((t[1:-1] - t[:-2]) / (t[2:] - t[:-2]))[:, None]
    deviations = xy[1:-1] - ((1 - fraction) * xy[:-2] + fraction * xy[2:])
    # For independent equal-precision positions this is a sigma-scale estimate;
    # candidate segment residual MAD is also required, guarding correlated motion.
    normalizer = np.sqrt(1 + (1 - fraction)**2 + fraction**2)
    return _noise(deviations / normalizer)


def _fit(t, xy, start, stop, cfg, cache, checkpoint):
    key = (start, stop)
    if key in cache:
        return cache[key]
    if stop - start < cfg["min_segment_points"] or t[stop - 1] <= t[start]:
        return None
    _checkpoint(checkpoint)
    model = robust_line(t[start:stop], xy[start:stop], max_pairs=cfg["max_fit_pairs"])
    residuals = model["residuals"]
    v = model["slopes"]
    fit = {"n": stop - start, "span_s": float(t[stop - 1] - t[start]),
           "time_origin_s": float(t[start]), "position_at_origin_px": model["intercepts"],
           "vx_px_s": v[0], "vy_px_s": v[1], "norm_px_s": math.hypot(*v),
           "residual_rms_px": float(np.sqrt(np.mean(np.sum(residuals**2, axis=1)))),
           "robust_noise_scale_px": _noise(residuals),
           "local_interpolation_noise_scale_px": _local_noise(t[start:stop], xy[start:stop]),
           "estimator": model["estimator"], "pair_count": model["pair_count"],
           "possible_pair_count": model["possible_pair_count"]}
    cache[key] = fit
    return fit


def _prediction(fit, t):
    return (np.asarray(fit["position_at_origin_px"])
            + (np.asarray(t)[..., None] - fit["time_origin_s"])
            * np.array([fit["vx_px_s"], fit["vy_px_s"]]))


def _screen_candidates(t, xy, start, stop, parent, cfg):
    """O(N) all-boundary affine screening; bounded robust refinement follows."""
    min_n = cfg["min_segment_points"]
    tt = t[start:stop] - t[start]
    residual = xy[start:stop] - _prediction(parent, t[start:stop])
    cap = max(8 * _noise(residual), 4 * cfg["min_jump_px"],
              cfg["min_drift_change_px_s"] * float(tt[-1]))
    # This bounded-influence copy is never exported as a measured trajectory.
    yy = (_prediction(parent, t[start:stop]) + np.clip(residual, -cap, cap))
    yy = yy - yy[0]
    columns = np.column_stack([tt, tt**2, yy, tt[:, None] * yy, yy**2])
    prefix = np.vstack([np.zeros((1, columns.shape[1])), np.cumsum(columns, axis=0)])
    candidates = np.arange(min_n, len(tt) - min_n + 1)

    def sse(sums, count):
        count = count[:, None]
        sy, sty, sy2 = sums[:, 2:4], sums[:, 4:6], sums[:, 6:8]
        sxx = np.maximum(sums[:, 1:2] - sums[:, 0:1]**2 / count, np.finfo(float).tiny)
        sxy = sty - sums[:, 0:1] * sy / count
        return np.maximum(0, (sy2 - sy**2 / count - sxy**2 / sxx).sum(axis=1))

    score = sse(prefix[candidates], candidates) + sse(prefix[-1] - prefix[candidates], len(tt) - candidates)
    order = np.argsort(score, kind="stable")
    selected = []
    separation = max(1, min_n // 2)
    for index in order:
        boundary = int(candidates[index]) + start
        if all(abs(boundary - previous) >= separation for previous in selected):
            selected.append(boundary)
        if len(selected) == cfg["robust_candidates"]:
            break
    return selected, len(candidates)


def _split_candidate(t, xy, start, stop, cfg, cache, checkpoint, factor=1.0):
    if stop - start < 2 * cfg["min_segment_points"]:
        return None
    parent = _fit(t, xy, start, stop, cfg, cache, checkpoint)
    boundaries, trials = _screen_candidates(t, xy, start, stop, parent, cfg)
    local_noise = parent["local_interpolation_noise_scale_px"]
    parent_residual = xy[start:stop] - _prediction(parent, t[start:stop])
    numerical = 32 * np.finfo(float).eps * max(1., float(np.max(np.abs(xy[start:stop]))))
    selection_cap2 = (4 * max(local_noise, numerical))**2
    selection_before = float(np.minimum(np.sum(parent_residual**2, axis=1), selection_cap2).sum())
    best = None
    sigma_threshold = cfg["threshold_sigma"] * factor
    for boundary in boundaries:
        _checkpoint(checkpoint)
        left = _fit(t, xy, start, boundary, cfg, cache, checkpoint)
        right = _fit(t, xy, boundary, stop, cfg, cache, checkpoint)
        centre = (t[boundary - 1] + t[boundary]) / 2
        jump = _prediction(right, centre) - _prediction(left, centre)
        delta_v = np.array([right["vx_px_s"] - left["vx_px_s"], right["vy_px_s"] - left["vy_px_s"]])
        left_res = xy[start:boundary] - _prediction(left, t[start:boundary])
        right_res = xy[boundary:stop] - _prediction(right, t[boundary:stop])
        sigma = max(local_noise, left["robust_noise_scale_px"], right["robust_noise_scale_px"])
        calc_sigma = max(sigma, numerical)
        cap2 = (4 * calc_sigma)**2
        before = float(np.minimum(np.sum(parent_residual**2, axis=1), cap2).sum())
        after = float(np.minimum(np.sum(left_res**2, axis=1), cap2).sum()
                      + np.minimum(np.sum(right_res**2, axis=1), cap2).sum())
        gain = before - after
        # A conservative multiple-boundary penalty, not a calibrated p value.
        required_gain = calc_sigma**2 * (4 * sigma_threshold**2 + 8 * math.log(max(2, trials)))
        jump_limit = max(cfg["min_jump_px"], sigma_threshold * math.sqrt(2) * sigma)
        drift_limit = max(cfg["min_drift_change_px_s"],
                          4 * sigma_threshold * sigma / min(left["span_s"], right["span_s"]))
        jump_detected = bool(np.linalg.norm(jump) >= jump_limit)
        drift_detected = bool(np.linalg.norm(delta_v) >= drift_limit)
        if gain <= required_gain or not (jump_detected or drift_detected):
            continue
        selection_after = float(np.minimum(np.sum(left_res**2, axis=1), selection_cap2).sum()
                                + np.minimum(np.sum(right_res**2, axis=1), selection_cap2).sum())
        candidate = {"boundary": boundary, "gain_px2": gain,
                     "required_gain_px2": required_gain,
                     "noise_scale_px": sigma, "jump_detection_limit_px": jump_limit,
                     "drift_change_detection_limit_px_s": drift_limit,
                     "screened_boundaries": trials, "robust_boundaries": len(boundaries),
                     "score": selection_before - selection_after}
        if best is None or candidate["score"] > best["score"]:
            best = candidate
    return best


def _segment(t, xy, blocks, cfg, cache, checkpoint, factor=1.0):
    leaves, candidates, selected = [], {}, []
    for block_id, (start, stop) in enumerate(blocks):
        leaf = (block_id, start, stop)
        leaves.append(leaf)
        candidates[leaf] = _split_candidate(t, xy, start, stop, cfg, cache, checkpoint, factor)
    per_block = {i: 1 for i in range(len(blocks))}
    while True:
        eligible = [(leaf, event) for leaf, event in candidates.items()
                    if event is not None and per_block[leaf[0]] < cfg["max_segments"]]
        if not eligible:
            break
        leaf, event = max(eligible, key=lambda item: item[1]["score"])
        block_id, start, stop = leaf
        boundary = event["boundary"]
        selected.append({**event, "block_id": block_id})
        leaves.remove(leaf)
        del candidates[leaf]
        per_block[block_id] += 1
        for a, b in ((start, boundary), (boundary, stop)):
            child = (block_id, a, b)
            leaves.append(child)
            candidates[child] = _split_candidate(t, xy, a, b, cfg, cache, checkpoint, factor)
    unresolved = [event["boundary"] for leaf, event in candidates.items()
                  if event is not None and per_block[leaf[0]] >= cfg["max_segments"]]
    return sorted(leaves, key=lambda leaf: leaf[1]), sorted(selected, key=lambda e: e["boundary"]), unresolved


def _event(candidate, leaves, trajectory, t, xy, cfg, cache, checkpoint):
    boundary = candidate["boundary"]
    before = next(leaf for leaf in leaves if leaf[2] == boundary)
    after = next(leaf for leaf in leaves if leaf[1] == boundary)
    left = _fit(t, xy, before[1], before[2], cfg, cache, checkpoint)
    right = _fit(t, xy, after[1], after[2], cfg, cache, checkpoint)
    centre = (t[boundary - 1] + t[boundary]) / 2
    jump = _prediction(right, centre) - _prediction(left, centre)
    delta_v = np.array([right["vx_px_s"] - left["vx_px_s"], right["vy_px_s"] - left["vy_px_s"]])
    sigma = max(candidate["noise_scale_px"], left["robust_noise_scale_px"], right["robust_noise_scale_px"])
    jump_limit = max(cfg["min_jump_px"], cfg["threshold_sigma"] * math.sqrt(2) * sigma)
    drift_limit = max(cfg["min_drift_change_px_s"],
                      4 * cfg["threshold_sigma"] * sigma / min(left["span_s"], right["span_s"]))
    is_jump, is_drift = np.linalg.norm(jump) >= jump_limit, np.linalg.norm(delta_v) >= drift_limit
    kind = ("jump_and_drift_change" if is_jump and is_drift else "jump" if is_jump
            else "drift_change" if is_drift else "ambiguous")
    a, b = trajectory[boundary - 1], trajectory[boundary]
    envelope = [float(a["time"]), float(b["time"])]
    if all(_finite(r.get("exposure")) and r["exposure"] > 0 for r in (a, b)):
        envelope = [float(a["time"] - a["exposure"] / 2), float(b["time"] + b["exposure"] / 2)]
    return {"kind": kind, "left_index": a["input_index"], "right_index": b["input_index"],
            "time_interval": [float(a["time"]), float(b["time"])],
            "exposure_envelope_time_interval": envelope,
            "temporal_resolution_s": float(b["time"] - a["time"]),
            "model_boundary_time": float((a["time"] + b["time"]) / 2),
            "estimated_jump_px": jump.tolist(), "jump_norm_px": float(np.linalg.norm(jump)),
            "delta_velocity_px_s": delta_v.tolist(),
            "delta_velocity_norm_px_s": float(np.linalg.norm(delta_v)),
            "sampled_displacement_px": (xy[boundary] - xy[boundary - 1]).tolist(),
            "jump_detection_limit_px": jump_limit, "drift_change_detection_limit_px_s": drift_limit,
            "noise_scale_px": sigma, "gain_px2": candidate["gain_px2"],
            "required_gain_px2": candidate["required_gain_px2"],
            "screened_boundaries": candidate["screened_boundaries"],
            "robust_boundaries": candidate["robust_boundaries"],
            "interpretation": "Empirical affine-model boundary; onset is unresolved inside the bracket. No cause is identified.",
            "jump_estimator": "Difference of adjacent segment fits extrapolated to bracket midpoint; not an instantaneous measurement."}


def _quick_flags(trajectory, t, xy, cfg, checkpoint):
    if len(t) < 2 or np.any(np.diff(t) <= 0):
        return []
    _checkpoint(checkpoint)
    model = robust_line(t, xy, max_pairs=min(cfg["max_fit_pairs"], 2048))
    innovations = np.diff(model["residuals"], axis=0)
    sigma = _noise(innovations)
    limit = max(cfg["min_jump_px"], cfg["threshold_sigma"] * math.sqrt(2) * sigma)
    events = []
    for i, innovation in enumerate(innovations, start=1):
        row = trajectory[i]
        if np.linalg.norm(innovation) < limit and row.get("local_shift_flag") is not True:
            continue
        a = trajectory[i - 1]
        events.append({"kind": "possible_step", "left_index": a["input_index"],
                       "right_index": row["input_index"],
                       "time_interval": [float(a["time"]), float(row["time"])],
                       "temporal_resolution_s": float(t[i] - t[i - 1]),
                       "sampled_displacement_px": (xy[i] - xy[i - 1]).tolist(),
                       "detrended_step_px": innovation.tolist(), "flag_threshold_px": limit,
                       "source_shift_flag": row.get("local_shift_flag") is True,
                       "interpretation": "Lightweight ambiguous flag only; no segmented jump amplitude or mechanical cause is inferred."})
    return events


def _cadence(t, cfg):
    dt = np.diff(t)
    median = float(np.median(dt))
    relative = float(np.max(np.abs(dt - median)) / median)
    step = float((t[-1] - t[0]) / (len(t) - 1))
    grid = t[0] + np.arange(len(t), dtype=np.float64) * step
    grid_error = float(np.max(np.abs(t - grid)) / median)
    regular = (relative <= cfg["regularity_tolerance"]
               and grid_error <= cfg["regularity_tolerance"])
    return median, relative, grid_error, regular


def _spectrum(t, residuals, exposures, cfg, checkpoint):
    prerequisites = ["strictly increasing centroid times", "adequate samples and duration in one fitted regime",
                     "trend removed without deleting positions"]
    limitations = ["No peak identifies a mechanical cause, and peak significance/false-alarm probability is not established.",
                   "Exposure-averaged positions attenuate rapid motion; no correction reconstructs unobserved motion.",
                   "Residual stationarity and source identity remain empirical assumptions, not consequences of detrending."]
    if len(t) < cfg["spectrum_min_samples"]:
        return _result("unavailable", "Too few samples for the requested spectral diagnostic", prerequisites,
                       limitations, required_samples=cfg["spectrum_min_samples"], n=len(t))
    span = float(t[-1] - t[0])
    cadence, irregularity, grid_error, regular = _cadence(t, cfg)
    low = cfg["spectrum_min_cycles"] / span
    high = 0.5 / float(np.max(np.diff(t)))
    limits = {"observed_span_s": span, "rayleigh_resolution_hz": 1 / span,
              "minimum_reported_cycles": cfg["spectrum_min_cycles"],
              "search_lower_hz": low, "search_upper_hz": high,
              "median_interval_s": cadence, "max_relative_cadence_deviation": irregularity,
              "max_uniform_grid_error_samples": grid_error,
              "uniform_grid_tolerance_samples": cfg["regularity_tolerance"],
              "nominal_nyquist_hz": 0.5 / cadence if regular else None,
              "alias_note": "Regular cadence aliases above Nyquist; irregular times have no single Nyquist limit. The maximum-gap bound is a conservative search restriction, not an anti-alias guarantee."}
    if high <= low:
        return _result("unavailable", "Insufficient duration relative to cadence to resolve the minimum cycles",
                       prerequisites, limitations, detection_limits=limits)
    _checkpoint(checkpoint)
    if regular:
        step = float((t[-1] - t[0]) / (len(t) - 1))
        window = np.hanning(len(t))
        frequencies = np.fft.rfftfreq(len(t), step)
        powers = np.abs(np.fft.rfft(residuals * window[:, None], axis=0))**2
        powers *= step / float(np.sum(window**2))
        powers[1:-1 if len(t) % 2 == 0 else None] *= 2
        keep = (frequencies >= low) & (frequencies <= high)
        frequencies, powers = frequencies[keep], powers[keep]
        method = "hann_one_sided_fft_psd"
        normalization = "px^2/Hz; Hann energy-normalized one-sided periodogram"
        grid_resolution = 1 / (len(t) * step)
        density_status = "available"
        extra = {"equivalent_noise_bandwidth_hz": float(np.sum(window**2) / np.sum(window)**2 / step),
                 "regular_sampling_approximation_tolerance": cfg["regularity_tolerance"]}
    else:
        try:
            from scipy.signal import lombscargle
        except ImportError:
            return _result("unavailable", "Irregular cadence requires SciPy Lomb-Scargle; SciPy is unavailable",
                           prerequisites, limitations, detection_limits=limits)
        count = min(cfg["max_frequency_points"], max(16, int(math.ceil((high - low) * span * 4)) + 1))
        frequencies = np.linspace(low, high, count)
        powers = np.empty((count, 2), dtype=np.float64)
        for channel in range(2):
            _checkpoint(checkpoint)
            if float(np.sum(residuals[:, channel]**2)) <= np.finfo(float).tiny:
                powers[:, channel] = 0.0  # Observed zero residual variance, not an unavailable model.
            else:
                powers[:, channel] = lombscargle(t - t[0], residuals[:, channel], 2 * np.pi * frequencies,
                                                normalize=True, floating_mean=True)
        method = "generalized_lomb_scargle_periodogram"
        normalization = "dimensionless explained residual sum of squares, not PSD density"
        grid_resolution = float(frequencies[1] - frequencies[0])
        density_status = "unavailable"
        extra = {"psd_density_reason": "Irregular window/noise normalization lacks a calibrated density; normalized Lomb-Scargle power is reported instead.",
                 "frequency_oversampling_target": 4}
    if not len(frequencies):
        return _result("unavailable", "No supported frequency bins", prerequisites, limitations,
                       detection_limits=limits)
    best = int(np.argmax(np.sum(powers, axis=1)))
    peak = {"frequency_hz": float(frequencies[best]), "period_s": float(1 / frequencies[best]),
            "power_x": float(powers[best, 0]), "power_y": float(powers[best, 1])}
    has_variance = bool(np.any(np.var(residuals, axis=0) > np.finfo(float).eps**2))
    # Average neighbouring FFT density bins only for export size; peak selection
    # above uses every supported bin. This is never subsampling away a peak.
    groups = np.array_split(np.arange(len(frequencies)), min(len(frequencies), cfg["max_frequency_points"]))
    exported_f = [float(np.mean(frequencies[g])) for g in groups]
    exported_p = [np.mean(powers[g], axis=0).tolist() for g in groups]
    bands = [[float(frequencies[g[0]]), float(frequencies[g[-1]])] for g in groups]
    limits["frequency_grid_spacing_hz"] = grid_resolution
    limits["resolution_note"] = "Oversampling the frequency grid does not improve the 1/span statistical resolution; Hann main-lobe separation is roughly 2/span."
    known_exposures = [float(e) for e in exposures if _finite(e) and e > 0]
    return _result("available", "Per-regime detrended sampled-position spectrum", prerequisites, limitations,
                   method=method, normalization=normalization, psd_density_status=density_status,
                   frequencies_hz=exported_f, power_xy=exported_p, exported_bin_bounds_hz=bands,
                   peak=peak if has_variance else None, detection_limits=limits,
                   residual_variance_px2=np.var(residuals, axis=0).tolist(),
                   exposure_response={"known_exposure_count": len(known_exposures),
                                      "max_exposure_s": max(known_exposures) if known_exposures else None,
                                      "model": "For a constant rectangular exposure the amplitude response is sinc(pi*f*exposure); variable exposures do not share one transfer function.",
                                      "deconvolution_performed": False}, **extra)


def _allan(t, residuals, cfg, checkpoint):
    prerequisites = ["approximately uniform cadence without missing-sample gaps", "one detrended fitted regime",
                     "enough nonoverlapping pairs of averaging intervals"]
    limitations = ["Allan deviation describes detrended position stability in pixels, not oscillator frequency stability or total exposure blur.",
                   "Overlapping differences are correlated; no confidence interval or independent-frame error is claimed.",
                   "Longer averaging times than the reported range are unsupported by this duration."]
    if len(t) < 2 * cfg["allan_min_pairs"]:
        return _result("unavailable", "Insufficient duration/sample pairs", prerequisites, limitations)
    cadence, irregularity, grid_error, regular = _cadence(t, cfg)
    if not regular:
        return _result("unavailable", "Irregular cadence or accumulated time-grid error: no interpolation or across-gap Allan averages are fabricated",
                       prerequisites, limitations, median_interval_s=cadence,
                       max_relative_cadence_deviation=irregularity,
                       max_uniform_grid_error_samples=grid_error,
                       uniform_grid_tolerance_samples=cfg["regularity_tolerance"])
    prefix = np.vstack([np.zeros((1, 2)), np.cumsum(residuals, axis=0)])
    rows = []
    m = 1
    while len(t) // (2 * m) >= cfg["allan_min_pairs"]:
        _checkpoint(checkpoint)
        means = (prefix[m:] - prefix[:-m]) / m
        differences = means[m:] - means[:-m]
        covariance = differences.T @ differences / (2 * len(differences))
        rows.append({"tau_s": float(m * cadence), "samples_per_average": m,
                     "adev_x_px": math.sqrt(max(0., float(covariance[0, 0]))),
                     "adev_y_px": math.sqrt(max(0., float(covariance[1, 1]))),
                     "joint_allan_covariance_px2": covariance.tolist(),
                     "overlapping_pair_count": len(differences),
                     "disjoint_pair_count": len(t) // (2 * m)})
        m *= 2
    return _result("available", "Overlapping Allan deviation of detrended positions", prerequisites, limitations,
                   method="overlapping_difference_of_sample_averages", rows=rows,
                   cadence_s=cadence, max_relative_cadence_deviation=irregularity,
                   max_uniform_grid_error_samples=grid_error,
                   uniform_grid_tolerance_samples=cfg["regularity_tolerance"],
                   tau_resolution_s=cadence, min_disjoint_pairs=cfg["allan_min_pairs"],
                   ci95=None, ci_reason="Correlated overlapping averages; no validated interval estimator supplied")


def _trace_arrays(trace):
    prerequisites = ["independent calibrated instantaneous positions", "native-image registration with documented basis",
                     "strictly increasing trace times and a declared maximum interpolation gap"]
    if not isinstance(trace, Mapping):
        return None, _result("unavailable", "No independent instantaneous exposure trace supplied", prerequisites)
    source = trace.get("source")
    source_basis = source.get("basis") if isinstance(source, Mapping) else source
    independent = trace.get("independent", source.get("independent") if isinstance(source, Mapping) else None)
    calibrated = trace.get("calibrated", source.get("calibrated") if isinstance(source, Mapping) else None)
    registration = trace.get("registration_basis")
    if (trace.get("instantaneous") is not True or independent is not True or calibrated is not True
            or trace.get("coordinate_basis") != "native_image"
            or not isinstance(source_basis, str) or not source_basis.strip()
            or not isinstance(registration, str) or not registration.strip()):
        return None, _result("unavailable", "Trace independence, calibration, instantaneous sampling or native registration is not established",
                             prerequisites)
    if not _finite(trace.get("max_gap_s")) or trace["max_gap_s"] <= 0:
        return None, _result("unavailable", "Trace maximum interpolation gap must be declared positive", prerequisites)
    rows = trace.get("samples")
    if (not isinstance(rows, (list, tuple)) or len(rows) < 2
            or any(not isinstance(r, Mapping) or not all(_finite(r.get(c)) for c in ("time", "x", "y"))
                   or r.get("usable", True) is not True or r.get("exclusion_reason") for r in rows)):
        return None, _result("unavailable", "Trace requires finite, usable instantaneous positions; excluded samples are not interpolated over", prerequisites)
    times = np.array([r["time"] for r in rows], dtype=np.float64)
    xy = np.array([[r["x"], r["y"]] for r in rows], dtype=np.float64)
    if np.any(np.diff(times) <= 0):
        return None, _result("unavailable", "Trace times are not strictly increasing; duplicate positions are not merged", prerequisites)
    metadata = {"source": source, "registration_basis": registration,
                "max_gap_s": float(trace["max_gap_s"]), "n": len(times),
                "coordinate_basis": "native_image", "instantaneous": True,
                "independent": True, "calibrated": True,
                "provenance_status": "configured_independence_and_calibration_assertions_not_independently_verified"}
    return (times, xy, metadata), None


def _integrate_trace(arrays, start_time, end_time, minimum_intervals=4):
    prerequisites = ["independent calibrated registered instantaneous trace", "entire exposure covered without oversized gaps",
                     f"maximum trace step <= exposure/{minimum_intervals}"]
    limitations = ["Exact for the stated piecewise-linear trace and uniform photon weighting, not unobserved higher-frequency motion.",
                   "Trace calibration/interpolation error is not a statistical blur confidence interval.",
                   "Motion covariance is only the motion-induced additive PSF contribution, not the optical/seeing PSF."]
    if not (_finite(start_time) and _finite(end_time)) or end_time <= start_time:
        return _result("unavailable", "Exposure requires finite ordered positive-duration bounds", prerequisites, limitations)
    times, xy, metadata = arrays
    start, end = float(start_time), float(end_time)
    requested_interval = [start, end]
    left_roundoff = 2 * float(np.max(np.spacing(np.maximum(np.abs([start, times[0]]), 1.))))
    right_roundoff = 2 * float(np.max(np.spacing(np.maximum(np.abs([end, times[-1]]), 1.))))
    if start < times[0] - left_roundoff or end > times[-1] + right_roundoff:
        return _result("unavailable", "Trace does not cover the complete exposure; no extrapolation performed",
                       prerequisites, limitations, exposure_interval=requested_interval,
                       trace_interval=[float(times[0]), float(times[-1])],
                       coverage_roundoff_tolerance_s=[left_roundoff, right_roundoff])
    # Only numerically indistinguishable out-of-support endpoints snap to an
    # observed node. No position is extrapolated and the adjustment is exported.
    start, end = max(start, float(times[0])), min(end, float(times[-1]))
    if end <= start:
        return _result("unavailable", "No positive exposure interval remains at timestamp resolution",
                       prerequisites, limitations, exposure_interval=requested_interval)
    first = max(0, int(np.searchsorted(times, start, side="right")) - 1)
    last = min(len(times) - 1, int(np.searchsorted(times, end, side="left")))
    gaps = np.diff(times[first:last + 1])
    max_gap = float(gaps.max()) if len(gaps) else 0.0
    allowed_gap = min(metadata["max_gap_s"], (end - start) / minimum_intervals)
    # UTC binary64 epochs have a finite time quantum. Difference and exposure
    # endpoint rounding must not turn a nominally valid cadence into a gap.
    time_quantum = float(np.max(np.spacing(np.maximum(np.abs(times[first:last + 1]), 1.))))
    roundoff = 2 * time_quantum + np.finfo(float).eps * allowed_gap
    if max_gap > allowed_gap + roundoff:
        return _result("unavailable", "Trace gap is too large for credible within-exposure integration; no gap filled",
                       prerequisites, limitations, exposure_interval=[start, end],
                       max_gap_s_in_interval=max_gap, allowed_gap_s=allowed_gap,
                       time_roundoff_tolerance_s=roundoff)
    local_t, local_xy = times[first:last + 1], xy[first:last + 1]
    internal = local_t[(local_t > start) & (local_t < end)]
    nodes_t = np.concatenate([[start], internal, [end]])
    nodes_xy = np.column_stack([np.interp(nodes_t, local_t, local_xy[:, c]) for c in range(2)])
    dt = np.diff(nodes_t)
    a, b = nodes_xy[:-1], nodes_xy[1:]
    duration = end - start
    mean = np.sum(dt[:, None] * (a + b) / 2, axis=0) / duration
    # Centred second moments avoid cancellation when absolute detector positions
    # are large relative to subpixel motion.
    aa, bb = a - mean, b - mean
    covariance = np.einsum("i,ij,ik->jk", dt / 3, aa, aa)
    covariance += np.einsum("i,ij,ik->jk", dt / 3, bb, bb)
    covariance += np.einsum("i,ij,ik->jk", dt / 6, aa, bb)
    covariance += np.einsum("i,ij,ik->jk", dt / 6, bb, aa)
    covariance /= duration
    low, high = nodes_xy.min(axis=0), nodes_xy.max(axis=0)
    return _result("available", "Exact piecewise-linear exposure integration", prerequisites, limitations,
                   exposure_interval=[start, end], exposure_s=duration,
                   requested_exposure_interval=requested_interval,
                   endpoint_roundoff_adjustment_s=[start - requested_interval[0], end - requested_interval[1]],
                   coverage_roundoff_tolerance_s=[left_roundoff, right_roundoff],
                   mean_position_px=mean.tolist(), covariance_px2=covariance.tolist(),
                   rms_motion_px=math.sqrt(max(0., float(np.trace(covariance)))),
                   rms_motion_xy_px=np.sqrt(np.maximum(0., np.diag(covariance))).tolist(),
                   x_range_px=[float(low[0]), float(high[0])], y_range_px=[float(low[1]), float(high[1])],
                   path_length_px=float(np.linalg.norm(b - a, axis=1).sum()),
                   max_gap_s_in_interval=max_gap, allowed_gap_s=allowed_gap,
                   time_roundoff_tolerance_s=roundoff,
                   integration_piece_count=len(dt), source=metadata["source"],
                   trace_node_range=[first, last],
                   trace_node_time_interval=[float(times[first]), float(times[last])],
                   registration_basis=metadata["registration_basis"],
                   model="uniform exposure integral of the independently registered piecewise-linear instantaneous trace")


def integrate_exposure_trace(exposure_trace, start_time, end_time):
    """Public numerical API: exact moments/bounds, or an explicit withheld result.

    The trace must explicitly establish independence/calibration (top-level true
    flags, or those flags in ``source`` with its ``basis``). Exposure-averaged
    image centroids are not eligible merely by relabelling their coordinates.
    Four trace intervals per exposure and the declared max_gap_s are required.
    """
    arrays, failure = _trace_arrays(exposure_trace)
    return failure if failure is not None else _integrate_trace(arrays, start_time, end_time)


def _exposure_motion(trajectory, segments, events, mode, trace, cfg, checkpoint):
    prerequisites = ["known actual exposure duration and centroid UTC midpoint"]
    limitations = ["Inter-frame positions/residual scatter do not measure total within-exposure blur.",
                   "Steady-drift contribution assumes the fitted local velocity holds throughout each exposure; other motion remains unknown."]
    conditional = []
    by_index = {index: segment for segment in segments for index in segment["accepted_indices"]}
    for row in trajectory:
        _checkpoint(checkpoint)
        exposure = row.get("exposure")
        base = {"input_index": row["input_index"], "path": row.get("path")}
        if not _finite(exposure) or exposure <= 0:
            conditional.append({**base, "status": "unavailable", "reason": "Exposure duration is unknown"})
            continue
        start, end = row["time"] - exposure / 2, row["time"] + exposure / 2
        segment = by_index.get(row["input_index"])
        overlaps_event = any(e["time_interval"][0] <= end and e["time_interval"][1] >= start for e in events)
        if segment is None or segment.get("steady_model_status") != "available" or overlaps_event:
            conditional.append({**base, "status": "unavailable",
                                "reason": "No adequately supported resolved local steady fit, or exposure overlaps an ambiguous change bracket"})
            continue
        v = np.array([segment["fit"]["vx_px_s"], segment["fit"]["vy_px_s"]])
        conditional.append({**base, "status": "available", "exposure_interval": [float(start), float(end)],
                            "velocity_px_s": v.tolist(), "segment_id": segment["id"],
                            "path_length_px": float(np.linalg.norm(v) * exposure),
                            "axis_extent_px": (np.abs(v) * exposure).tolist(),
                            "motion_covariance_px2": (np.outer(v, v) * exposure**2 / 12).tolist(),
                            "scope": "conditional_steady_drift_contribution_only_not_total_blur"})
    if mode != "DEEP":
        integration = _result("not_requested", f"{mode} does not perform independent-trace exposure integration",
                              ["explicit DEEP mode"], exposures=[])
    else:
        arrays, failure = _trace_arrays(trace)
        if failure is not None:
            integration = {**failure, "exposures": []}
        else:
            integrated = []
            for row in trajectory:
                _checkpoint(checkpoint)
                exposure = row.get("exposure")
                if not _finite(exposure) or exposure <= 0:
                    value = _result("unavailable", "Exposure duration is unknown", prerequisites)
                else:
                    value = _integrate_trace(arrays, row["time"] - exposure / 2,
                                             row["time"] + exposure / 2, cfg["minimum_trace_intervals"])
                integrated.append({"input_index": row["input_index"], "path": row.get("path"), **value})
            available = sum(r["status"] == "available" for r in integrated)
            integration = _result("available" if available else "unavailable",
                                  "Only fully covered exposures are integrated" if available else "No complete eligible exposure has adequate trace coverage",
                                  ["credible independent instantaneous trace", "whole-exposure trace coverage"],
                                  ["Partial trace coverage never bounds unobserved exposures."],
                                  exposures=integrated, n_integrated=available, n_requested=len(trajectory),
                                  partial_coverage=available < len(trajectory), trace=arrays[2])
    conditional_n = sum(r["status"] == "available" for r in conditional)
    return _result("available" if conditional_n or integration["status"] == "available" else "unavailable",
                   "Conditional steady drift and identifiable trace motion kept separate", prerequisites, limitations,
                   conditional_steady_drift=_result("available" if conditional_n else "unavailable",
                                                   "Fitted local drift contribution only" if conditional_n else "No eligible local steady contributions",
                                                   prerequisites, limitations, exposures=conditional),
                   integration=integration,
                   total_blur_status="unavailable",
                   total_blur_reason="Neither sparse centroids nor motion-only trace moments determine the total optical/seeing/measurement PSF.",
                   within_exposure_motion_status=integration["status"])


def analyse_timeseries(samples, settings, exposure_trace=None, checkpoint=None):
    """Analyse complete accepted trajectories without changing their membership.

    Detection thresholds are operational noise/effect gates, not a formal
    familywise significance guarantee under arbitrary correlated noise. Finite
    gaps split analysis support; no temporal model bridges an unobserved gap.
    Each model exposes its prerequisites and actual mode-selected operations.
    """
    mode, cfg = _parameters(settings)
    samples = list(samples)
    trajectory, excluded, origin = _accepted(samples)
    sampling, gap_positions = _sampling(trajectory, cfg)
    framing = _framing(trajectory)
    result = _result("available" if trajectory else "unavailable",
                     "Analysis of explicitly accepted positions" if trajectory else "No accepted positions",
                     ["stable source identity", "native X-right/Y-down pixel coordinates", "actual timestamps"],
                     ["No empirical event identifies recentering, slip, backlash or another physical cause.",
                      "Passing sampled steady segments is not uninterrupted tracking success."],
                     mode=mode, parameters=cfg, accepted_indices=[r["input_index"] for r in trajectory],
                     excluded_samples=excluded, trajectory=trajectory, time_origin=origin,
                     sampling=sampling, framing=framing, events=[], segments=[])
    spectral_reason = f"{mode} does not request time-series spectra or Allan diagnostics"
    unavailable_reason = ("Duplicate accepted timestamps; temporal models cannot identify ordering"
                          if sampling["duplicate_timestamp_indices"] else "Insufficient accepted times/positions")
    temporal_ok = len(trajectory) >= cfg["min_segment_points"] and not sampling["duplicate_timestamp_indices"]
    cache = {}
    quick_pair_count = 0
    segments, events = [], []
    if temporal_ok:
        t = np.array([r["time"] - trajectory[0]["time"] for r in trajectory], dtype=np.float64)
        xy = np.array([[r["x"], r["y"]] for r in trajectory], dtype=np.float64)
        boundaries = [0, *gap_positions.tolist(), len(t)]
        blocks = list(zip(boundaries[:-1], boundaries[1:]))
        if mode == "QUICK":
            events = [event for a, b in blocks
                      for event in _quick_flags(trajectory[a:b], t[a:b], xy[a:b], cfg, checkpoint)]
            quick_pair_count = sum(min((b - a) * (b - a - 1) // 2, min(cfg["max_fit_pairs"], 2048))
                                   for a, b in blocks if b - a >= 2)
            leaves = [(i, a, b) for i, (a, b) in enumerate(blocks)]
            candidates, unresolved = [], []
        else:
            leaves, candidates, unresolved = _segment(t, xy, blocks, cfg, cache, checkpoint)
            events = [_event(c, leaves, trajectory, t, xy, cfg, cache, checkpoint) for c in candidates]
        for segment_id, (block_id, start, stop) in enumerate(leaves):
            fit = _fit(t, xy, start, stop, cfg, cache, checkpoint)
            pending = [boundary for boundary in unresolved if start < boundary < stop]
            pending_events = [{"left_index": trajectory[b - 1]["input_index"],
                               "right_index": trajectory[b]["input_index"],
                               "time_interval": [float(trajectory[b - 1]["time"]), float(trajectory[b]["time"])],
                               "reason": "Detected change not split because the segment budget was exhausted"}
                              for b in pending]
            steady_reason = ("Detected changes remain unresolved at the segment budget"
                             if pending else "Insufficient fitted segment support" if fit is None
                             else "Adequate fitted support without unresolved detected boundaries; not proof of stationarity")
            reference_limits = _result("unavailable", "No fitted segment noise/span reference",
                                       ["minimum-size segment"])
            if fit is not None:
                m = cfg["min_segment_points"]
                shortest_span = float(np.min(t[start + m - 1:stop] - t[start:stop - m + 1]))
                sigma = max(fit["robust_noise_scale_px"], fit["local_interpolation_noise_scale_px"])
                reference_limits = _result("available", "Operational screening reference for this accepted regime",
                                           ["fitted positions and minimum-size accepted spans"],
                                           ["Actual candidate thresholds also use both adjacent fitted-regime noise estimates; these are not confidence bounds."],
                                           noise_scale_px=sigma, shortest_minimum_size_span_s=shortest_span,
                                           jump_limit_px=max(cfg["min_jump_px"], cfg["threshold_sigma"] * math.sqrt(2) * sigma),
                                           drift_change_limit_at_shortest_span_px_s=max(cfg["min_drift_change_px_s"], 4 * cfg["threshold_sigma"] * sigma / shortest_span))
            segments.append({"id": segment_id, "block_id": block_id,
                             "status": "available" if fit else "unavailable",
                             "reason": "Fitted original positions" if fit else "Insufficient segment support",
                             "prerequisites": [f"at least {cfg['min_segment_points']} positions", "positive accepted span"],
                             "limitations": ["Descriptive robust fit, not a blur bound or causal diagnosis."],
                             "steady_model_status": "available" if fit is not None and not pending else "unavailable",
                             "steady_model_reason": steady_reason,
                             "unresolved_boundaries": pending_events,
                             "screening_reference_limits": reference_limits,
                             "accepted_indices": [r["input_index"] for r in trajectory[start:stop]],
                             "n": stop - start, "time_start": float(trajectory[start]["time"]),
                             "time_end": float(trajectory[stop - 1]["time"]),
                             "span_s": float(t[stop - 1] - t[start]), "fit": fit})
        sensitivity = _result("not_requested", f"{mode} does not request threshold-sensitivity analysis",
                              ["explicit DEEP mode"])
        if mode == "DEEP":
            variations = []
            baseline = [c["boundary"] for c in candidates]
            for factor in cfg["sensitivity_factors"]:
                _checkpoint(checkpoint)
                _, changed, limits = _segment(t, xy, blocks, cfg, cache, checkpoint, factor)
                recovered = [c["boundary"] for c in changed]
                matches = [any(abs(a - b) <= 1 for b in recovered) for a in baseline]
                variations.append({"threshold_factor": factor, "threshold_sigma": cfg["threshold_sigma"] * factor,
                                   "event_count": len(recovered),
                                   "right_indices": [trajectory[b]["input_index"] for b in recovered],
                                   "baseline_events_matched_within_one_sample": matches,
                                   "unresolved_boundary_indices": [trajectory[b]["input_index"] for b in limits]})
            sensitivity = _result("available", "Threshold sensitivity with minimum size/effect gates fixed",
                                  ["same complete accepted trajectory"],
                                  ["Agreement is not an event-confidence probability."], variations=variations)
            for k, event in enumerate(events):
                event["stable_under_tested_thresholds"] = all(v["baseline_events_matched_within_one_sample"][k] for v in variations)
        detection_limits = {"minimum_segment_points": cfg["min_segment_points"],
                            "minimum_accepted_jump_px": cfg["min_jump_px"],
                            "minimum_drift_change_px_s": cfg["min_drift_change_px_s"],
                            "threshold_sigma": cfg["threshold_sigma"],
                            "median_temporal_resolution_s": sampling["median_interval_s"],
                            "maximum_temporal_bracket_s": sampling["max_interval_s"],
                            "max_segments_per_continuous_block": cfg["max_segments"],
                            "unresolved_boundary_indices": [trajectory[b]["input_index"] for b in unresolved],
                            "statistical_calibration": "Conservative noise/effect/scan-penalty gates; not a universal false-positive probability under correlated noise.",
                            "power_limit": "Minimum segment size is necessary, not sufficient: short/high-noise regimes can fail the scan-penalty/effect gates even for a large displacement.",
                            "ambiguities": "Changes within a sampling/exposure interval, closely spaced changes, short regimes and unobserved gap motion can be unresolved."}
        result["segmentation"] = _result("available", "Lightweight screening only" if mode == "QUICK" else "Robust affine regime screening",
                                         ["strictly increasing times", "minimum-size neighbouring segments"],
                                         ["Original positions and all event displacements remain in the complete framing envelope."],
                                         method="adjacent_detrended_flags" if mode == "QUICK" else "all_boundary_ols_screen_then_bounded_theil_sen_refinement",
                                         segmented_fits_requested=mode != "QUICK", parameters=cfg,
                                         quick_flag_max_fit_pairs=min(cfg["max_fit_pairs"], 2048) if mode == "QUICK" else None,
                                         detection_limits=detection_limits, sensitivity=sensitivity,
                                         retained_trajectory=True)
        if mode == "DEEP":
            spectral_rows, allan_rows = [], []
            for segment, (_, start, stop) in zip(segments, leaves):
                _checkpoint(checkpoint)
                if segment["steady_model_status"] != "available":
                    spectrum = _result("unavailable", segment["steady_model_reason"],
                                       ["adequately supported regime without unresolved detected boundaries"])
                    allan = _result("unavailable", segment["steady_model_reason"],
                                    ["adequately supported regime without unresolved detected boundaries"])
                else:
                    residual = xy[start:stop] - _prediction(segment["fit"], t[start:stop])
                    spectrum = _spectrum(t[start:stop], residual,
                                         [r.get("exposure") for r in trajectory[start:stop]], cfg, checkpoint)
                    allan = _allan(t[start:stop], residual, cfg, checkpoint)
                refs = {"segment_id": segment["id"], "accepted_indices": segment["accepted_indices"],
                        "unresolved_boundaries": segment["unresolved_boundaries"]}
                spectral_rows.append({**refs, **spectrum})
                allan_rows.append({**refs, **allan})
            for name, rows in (("spectrum", spectral_rows), ("allan", allan_rows)):
                result[name] = _result("available" if any(r["status"] == "available" for r in rows) else "unavailable",
                                       "Separate per-regime diagnostics; no averaging across jumps or gaps",
                                       ["sufficient support in at least one steady fitted regime"],
                                       ["Short/unresolved regimes remain unavailable; no whole-run stationarity is assumed."],
                                       scope="separate_accepted_regimes", segments=rows)
    else:
        result["segmentation"] = _result("unavailable", unavailable_reason,
                                         ["minimum accepted points", "strictly increasing timestamps"],
                                         retained_trajectory=True, parameters=cfg)
    result["events"], result["segments"] = events, segments
    for name in ("spectrum", "allan"):
        if name not in result:
            result[name] = _result("unavailable" if mode == "DEEP" else "not_requested",
                                   unavailable_reason if mode == "DEEP" else spectral_reason,
                                   ["explicit DEEP mode", "adequate temporal support"], segments=[])
    result["exposure_motion"] = _exposure_motion(trajectory, segments, events, mode, exposure_trace, cfg, checkpoint)
    result["work"] = {"unique_segment_fits": len(cache),
                      "segment_fit_pairs_computed": sum(fit["pair_count"] for fit in cache.values()),
                      "quick_flag_pairs_computed": quick_pair_count,
                      "robust_candidate_cap_per_split": cfg["robust_candidates"],
                      "sensitivity_passes": len(cfg["sensitivity_factors"]) if mode == "DEEP" and temporal_ok else 0}
    result["operations"] = ["complete_original_trajectory_and_sampled_framing", "conditional_steady_drift_contribution",
                            "lightweight_flags" if mode == "QUICK" else "robust_regime_screening_and_segment_fits"]
    if mode == "DEEP":
        result["operations"] += ["threshold_sensitivity", "per_regime_spectrum", "per_regime_allan", "independent_trace_exposure_integration_if_identifiable"]
    return result
