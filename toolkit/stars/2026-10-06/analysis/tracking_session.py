#!/usr/bin/env python3
"""Evidence-preserving FITS tracking analysis with explicitly budgeted modes.

No historical run discovery, controller defaults, field offsets, or implicit escalation.
Use --inspect to audit completed captures and view the first eligible frame before
selecting seed_xy (one star) or sources (multiple independently tracked stars).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
import time
from importlib.metadata import version, PackageNotFoundError
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, __version__ as PILLOW_VERSION

from tracking_capture import capture_manifest, measure_capture
from tracking_inference import summarize_run, summarize_sources, project_pair, compare_repeats
from platform_context import validate_platforms, validate_operating_state
from tracking_recommendations import recommend_session
from tracking_audit import export_llm_audit
from tracking_execution import normalize_execution, ExecutionMonitor, measurement_cached, ExecutionCancelled, BudgetExceeded
from tracking_field import analyse_field
from tracking_uncertainty import estimate_motion, estimate_motion_family, project_uncertainty
from tracking_timeseries import analyse_timeseries
from tracking_campaign import analyse_window_pairs, analyse_campaign
from tracking_controls import validate_controls, analyse_controls
from tracking_mechanics import analyse_mechanics
from tracking_saturation import assess_saturation, summarize_capture_saturation, capture_guidance

HERE = Path(__file__).resolve().parent
DEFAULTS = dict(samples_per_window=16, window_s=30.0, max_samples=256,
                min_samples=8, min_window_span_s=25.0, target_px_s=0.5,
                source_velocity_tolerance_px_s=0.5)
LIMITS = [
    "Actual sampling and model adequacy are recorded; passing samples do not prove uninterrupted success.",
    "Native FITS coordinates: X right, Y down; no sky/compass adjustment direction inferred.",
    "ON/OFF compatibility and repeat setup are explicit observer assertions, not registration proof.",
    "Speed projections are local in time and travel position, not a full-travel optimum.",
    "No mechanical geometry is assumed. VNS is one design with potentially position-dependent drive speed; other designs need their own verified kinematics.",
    "Sampled framing extrema are lower bounds; residual RMS is not within-exposure blur.",
    "Identifiable rigid rotation and per-source motion remain separate from common-translation speed predictions; none diagnoses a mechanical cause.",
    "No hardware is actuated. Numeric manual control trials require a verified local mapping or identified controlled response, confirmed active state, achievable increments and independent operating limits.",
    "Dimensions retain supplied units, measurement/design basis and provenance. Only explicitly selected mechanical models calculate conditional geometry or rates; no fabrication or as-built certification follows.",
]


def finite_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def clean(value):
    if isinstance(value, dict):
        return {str(k): clean(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [clean(v) for v in value]
    if isinstance(value, np.ndarray):
        return clean(value.tolist())
    if isinstance(value, np.generic):
        return clean(value.item())
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def write_json(path, value):
    path.write_text(json.dumps(clean(value), indent=2, allow_nan=False) + "\n")


def file_sha256(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def partial_action(error):
    return {"kind": "review_partial_evidence", "title": "Do not adjust from this incomplete analysis",
            "reason": error, "verification": {
                "sequence": ["Review preserved frame rows and completed runs.",
                             "Resolve the recorded budget/error before a new output run."],
                "conditions": ["Never interpret partial execution as completed verification."]}}


def checked_keys(value, allowed, where):
    if not isinstance(value, dict):
        raise ValueError(f"{where}: expected an object")
    unknown = set(value) - set(allowed)
    if unknown:
        raise ValueError(f"{where}: unknown keys {sorted(unknown)}")


def load_session(path, *, inspect=False, mode=None):
    """Resolve relative capture paths against the configuration, never the cwd."""
    path = Path(path).resolve()
    config = json.loads(path.read_text())
    checked_keys(config, ("schema_version", "session_id", "provenance", "platforms", "settings", "runs", "pairs", "repeats",
                          "mode", "budget", "cache_dir", "controls", "interventions", "physical_speed_mapping",
                          "observing_constraints", "campaign_inputs"), "session")
    if type(config.get("schema_version")) is not int or config["schema_version"] != 1:
        raise ValueError("schema_version must be 1")
    if not nonempty(config.get("session_id")):
        raise ValueError("session_id must be nonempty")
    if not isinstance(config.get("provenance", {}), dict):
        raise ValueError("session provenance must be an object")
    config["platforms"] = validate_platforms(config.get("platforms", {}))
    supplied = config.get("settings", {})
    checked_keys(supplied, (*DEFAULTS, "max_fit_pairs", "dense", "centroid_method", "time_series", "uncertainty",
                           "field_min_sources", "field_min_baseline_px", "field_residual_threshold_px",
                           "field_max_hypotheses", "field_min_inlier_fraction", "field_max_iterations",
                           "controls_max_condition", "controls_min_signal_ratio",
                           "controls_max_candidates", "controls_max_simplices", "campaign_max_comparisons"), "settings")
    execution = normalize_execution(mode or config.get("mode", "QUICK"), config.get("budget"), supplied)
    config.update(mode=execution["mode"], budget=execution["budget"], execution_policy=execution["policy"])
    settings = dict(DEFAULTS, **execution["settings"])
    if "source_velocity_tolerance_px_s" not in supplied:
        settings["source_velocity_tolerance_px_s"] = settings["target_px_s"]
    for key in DEFAULTS:
        if not finite_number(settings[key]) or settings[key] <= 0:
            raise ValueError(f"settings.{key} must be finite and positive")
    for key in ("samples_per_window", "max_samples", "min_samples"):
        if type(settings[key]) is not int:
            raise ValueError(f"settings.{key} must be an integer")
    if settings["min_samples"] < 3 or settings["samples_per_window"] < settings["min_samples"]:
        raise ValueError("Require samples_per_window >= min_samples >= 3")
    if not settings.get("dense") and settings["max_samples"] < settings["samples_per_window"]:
        raise ValueError("max_samples must be >= samples_per_window")
    if settings.get("time_series") is not None and not isinstance(settings["time_series"], dict):
        raise ValueError("settings.time_series must be an object")
    for key in ("controls_max_condition", "controls_min_signal_ratio", "controls_max_candidates", "controls_max_simplices"):
        if key in settings and (not finite_number(settings[key]) or settings[key] <= 0):
            raise ValueError(f"settings.{key} must be finite and positive")
    for key in ("controls_max_candidates", "controls_max_simplices"):
        if key in settings and type(settings[key]) is not int:
            raise ValueError(f"settings.{key} must be an integer")
    if "campaign_max_comparisons" in settings and (
            type(settings["campaign_max_comparisons"]) is not int or settings["campaign_max_comparisons"] < 0):
        raise ValueError("settings.campaign_max_comparisons must be a nonnegative integer")
    if settings["min_window_span_s"] > settings["window_s"]:
        raise ValueError("min_window_span_s must be <= window_s")
    runs = config.setdefault("runs", [])
    if not isinstance(runs, list) or (not runs and not (config["mode"] == "CAMPAIGN" and config.get("campaign_inputs"))):
        raise ValueError("runs must be a nonempty explicit list, except an imported-only CAMPAIGN")
    ids, folded_ids, directories = set(), set(), set()
    for run in runs:
        checked_keys(run, ("id", "path", "log_path", "state", "state_source", "epoch", "completed", "seed_xy",
                           "sources", "source_radius_px", "search_radius_px", "provenance",
                           "platform_id", "operating_state", "context", "angular_calibration", "exposure_trace"), "run")
        rid = run.get("id")
        if not isinstance(rid, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", rid) or rid.casefold() in folded_ids:
            raise ValueError(f"Run id must be unique and filename-safe: {rid!r}")
        ids.add(rid)
        folded_ids.add(rid.casefold())
        if run.get("state") not in ("ON", "OFF", "UNKNOWN"):
            raise ValueError(f"{rid}: state must be explicitly ON, OFF, or UNKNOWN")
        if not nonempty(run.get("state_source")) or not nonempty(run.get("epoch")):
            raise ValueError(f"{rid}: state_source and setup epoch are required")
        if config["platforms"]:
            if not isinstance(run.get("platform_id"), str) or run["platform_id"] not in config["platforms"]:
                raise ValueError(f"{rid}: platform_id must identify a supplied platform")
        elif "platform_id" in run:
            raise ValueError(f"{rid}: platform_id requires a definition in platforms")
        if "operating_state" in run:
            run["operating_state"] = validate_operating_state(run["operating_state"])
        if run.get("completed") is not True:
            raise ValueError(f"{rid}: explicitly confirm completed=true; running captures are not accepted")
        if not nonempty(run.get("path")):
            raise ValueError(f"{rid}: capture path required")
        directory = (path.parent / run["path"]).resolve()
        if not directory.is_dir() or directory in directories:
            raise ValueError(f"{rid}: capture directory missing or repeated: {directory}")
        directories.add(directory)
        run["path"] = str(directory)
        if run.get("log_path") is not None:
            if not nonempty(run["log_path"]):
                raise ValueError(f"{rid}: log_path must be a path")
            run["log_path"] = str((path.parent / run["log_path"]).resolve())
        if not isinstance(run.get("provenance", {}), dict):
            raise ValueError(f"{rid}: provenance must be an object")
        run.setdefault("provenance", {})
        for key in ("context", "angular_calibration", "exposure_trace"):
            if key in run and not isinstance(run[key], dict):
                raise ValueError(f"{rid}: {key} must be an object")
        sources = run.get("sources")
        if "sources" in run and "seed_xy" in run:
            raise ValueError(f"{rid}: choose seed_xy or sources, not both")
        if sources is not None:
            if not isinstance(sources, list) or len(sources) < 2:
                raise ValueError(f"{rid}: sources requires at least two explicit stars")
            source_ids, seeds = set(), set()
            for source in sources:
                checked_keys(source, ("id", "seed_xy"), f"{rid}.sources")
                sid, seed = source.get("id"), source.get("seed_xy")
                if not isinstance(sid, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", sid) or sid.casefold() in source_ids:
                    raise ValueError(f"{rid}: source ids must be unique and filename-safe")
                if not isinstance(seed, list) or len(seed) != 2 or not all(finite_number(v) and v >= 0 for v in seed):
                    raise ValueError(f"{rid}/{sid}: seed_xy=[native_x,native_y] required")
                if tuple(seed) in seeds:
                    raise ValueError(f"{rid}: duplicate source seeds")
                source_ids.add(sid.casefold()); seeds.add(tuple(seed))
        else:
            seed = run.get("seed_xy")
            if seed is not None or not inspect:
                if not isinstance(seed, list) or len(seed) != 2 or not all(finite_number(v) and v >= 0 for v in seed):
                    raise ValueError(f"{rid}: seed_xy or sources required; use --inspect first")
        for key in ("source_radius_px", "search_radius_px"):
            if key in run and (not finite_number(run[key]) or run[key] <= 0):
                raise ValueError(f"{rid}: {key} must be finite and positive")
    for group, keys in (("pairs", ("on", "off")), ("repeats", ("a", "b"))):
        entries = config.get(group, [])
        if not isinstance(entries, list):
            raise ValueError(f"{group} must be a list")
        seen = set()
        for item in entries:
            checked_keys(item, (*keys, "compatible", "basis", *(("window_pairs",) if group == "pairs" else ())), group)
            names = tuple(item.get(k) for k in keys)
            if not all(isinstance(name, str) and name in ids for name in names) or names[0] == names[1]:
                raise ValueError(f"{group}: requires two distinct known run ids")
            if names in seen:
                raise ValueError(f"{group}: duplicate comparison {names}")
            seen.add(names)
            if item.get("compatible") not in (True, False, None) or ("compatible" in item and item["compatible"] is not None and type(item["compatible"]) is not bool):
                raise ValueError(f"{group}: compatible must be true, false or null")
            if item.get("compatible") is True and not nonempty(item.get("basis")):
                raise ValueError(f"{group}: compatible=true requires an explicit observational basis")
            if not isinstance(item.get("window_pairs", []), list):
                raise ValueError("window_pairs must be a list of explicit mappings")
            for window in item.get("window_pairs", []):
                checked_keys(window, ("on_window", "off_window", "compatible", "basis", "travel_context"), "window pair")
                if any(type(window.get(k)) is not int or window[k] < 0 for k in ("on_window", "off_window")):
                    raise ValueError("Window indices must be nonnegative integers")
                if window.get("compatible") is not True or not nonempty(window.get("basis")):
                    raise ValueError("Window comparisons require compatible=true and a basis")
                if "travel_context" in window and not isinstance(window["travel_context"], dict):
                    raise ValueError("travel_context must be an object")
    config.update(validate_controls(config))
    if not isinstance(config.get("observing_constraints", {}), dict):
        raise ValueError("observing_constraints must be an object")
    if "cache_dir" in config:
        if not nonempty(config["cache_dir"]):
            raise ValueError("cache_dir must be a nonempty path")
        config["cache_dir"] = str((path.parent / config["cache_dir"]).resolve())
    imports = config.get("campaign_inputs", [])
    if not isinstance(imports, list) or any(not nonempty(p) for p in imports):
        raise ValueError("campaign_inputs must be a list of result JSON paths")
    if imports and config["mode"] != "CAMPAIGN":
        raise ValueError("campaign_inputs require explicitly requested CAMPAIGN mode")
    config["campaign_inputs"] = [str((path.parent / p).resolve()) for p in imports]
    config.setdefault("observing_constraints", {})
    config["settings"] = settings
    return config


def output_path(path, config):
    if Path(path).is_symlink():
        raise ValueError(f"Output already exists as a symlink; use a new directory: {path}")
    dest = Path(path).resolve()
    if dest.exists():
        raise ValueError(f"Output already exists; use a new directory (no overwrite): {dest}")
    for run in config["runs"]:
        capture = Path(run["path"])
        if dest.is_relative_to(capture) or capture.is_relative_to(dest):
            raise ValueError(f"Output must be separate from capture directories: {dest}")
    return dest


def image_scale(array):
    a = np.asarray(array, dtype=np.float64)
    finite = a[np.isfinite(a)]
    if not finite.size:
        return Image.new("L", (a.shape[1], a.shape[0]))
    lo, hi = np.percentile(finite, [20, 99.8])
    scaled = np.sqrt(np.clip((a - lo) / max(float(hi - lo), 1.0), 0, 1))
    return Image.fromarray(np.nan_to_num(scaled * 255).astype(np.uint8))


def inspect_image(frame, destination, saturation_level=None):
    # Memory-map only the explicitly selected first eligible frame. FITS storage
    # is signed big-endian with scaling, as in the historical centroid helper.
    # Returns the frame's brightest-pixel saturation evidence (option A): no
    # seeds exist yet, so this is frame-wide, not a chosen source's peak.
    from tracking_capture import c as helper
    header, offset = helper.read_header(frame["path"])
    nx, ny = int(header["NAXIS1"]), int(header["NAXIS2"])
    raw = np.memmap(frame["path"], mode="r", dtype=">i2", offset=offset, shape=(ny, nx))
    scale, zero = float(header.get("BSCALE", 1)), float(header.get("BZERO", 0))
    peak = float(raw.max()) * scale + zero
    saturated = int(np.count_nonzero(raw * scale + zero >= saturation_level)) if saturation_level is not None else None
    stride = max(1, math.ceil(max(nx / 1000, ny / 700)))
    a = raw[::stride, ::stride].astype(np.float64)
    a = a * scale + zero
    pic = image_scale(a).convert("RGB")
    canvas = Image.new("RGB", (pic.width, pic.height + 54), "black")
    canvas.paste(pic, (0, 54))
    draw = ImageDraw.Draw(canvas)
    draw.text((6, 4), f"First eligible frame: {Path(frame['path']).name}", fill="white")
    draw.text((6, 20), f"Native pixels {nx} x {ny}; displayed 1/{stride}. Image origin below header; X right, Y down.", fill="white")
    guidance = capture_guidance(peak, saturation_level, saturated)
    draw.text((6, 36), f"Brightest pixel {peak:.0f} of saturation {saturation_level}; saturated pixels: {saturated} "
                       f"({guidance['status']}, frame-wide)", fill="white")
    canvas.save(destination)
    del raw
    return dict(guidance, scope="Frame-wide brightest pixel of the first eligible frame; seed a source to assess that star")


def preview_sheet(previews, destination):
    if not previews:
        return
    chosen = previews if len(previews) <= 4 else [
        previews[i] for i in sorted(set((0, len(previews) // 2, len(previews) - 1)))]
    canvas = Image.new("RGB", (300 * len(chosen), 330), "black")
    draw = ImageDraw.Draw(canvas)
    for i, row in enumerate(chosen):
        patch = row.get("array", row.get("pixels", row.get("crop")))
        if patch is None:
            continue
        image = image_scale(patch).convert("RGB")
        image.thumbnail((290, 285))
        canvas.paste(image, (300 * i + 5, 40))
        if row.get("usable") and finite_number(row.get("x")) and finite_number(row.get("y")):
            cx = 300 * i + 5 + (row["x"] - row["x0"]) * image.width / patch.shape[1]
            cy = 40 + (row["y"] - row["y0"]) * image.height / patch.shape[0]
            draw.ellipse((cx - 7, cy - 7, cx + 7, cy + 7), outline="red", width=2)
        draw.text((300 * i + 5, 5), Path(row.get("path", "")).name[:40], fill="white")
        draw.text((300 * i + 5, 21), f"{row.get('source_id', 'source')}: origin {row.get('x0')}, {row.get('y0')}", fill="white")
    canvas.save(destination)


def trajectory_plot(samples, destination):
    good = [r for r in samples if r.get("usable") and all(finite_number(r.get(k)) for k in ("time", "x", "y"))]
    if not good:
        return
    canvas = Image.new("RGB", (1000, 590), "white")
    draw = ImageDraw.Draw(canvas)
    ts = np.array([r["time"] for r in good]); ts -= ts.min()
    duration = max(float(ts.max()), 1.0)
    basis = ("Common translation anchored to reference star, not an individual trajectory"
             if any(r.get("measurement_kind") == "shared_translation" for r in good)
             else "Accepted source centroids")
    draw.text((55, 8), f"{basis}; sampled points, no interpolation", fill="black")
    for j, axis in enumerate(("x", "y")):
        top, bottom = 48 + 270 * j, 255 + 270 * j
        values = np.array([r[axis] for r in good])
        lo, hi = float(values.min()), float(values.max())
        margin = max((hi - lo) * .05, 1.0); lo -= margin; hi += margin
        draw.rectangle((70, top, 975, bottom), outline="gray")
        draw.text((5, top), f"{axis.upper()} px", fill="black")
        draw.text((5, top + 16), f"{hi:.1f}", fill="black")
        draw.text((5, bottom - 12), f"{lo:.1f}", fill="black")
        for t, v in zip(ts, values):
            x = 70 + 905 * t / duration; y = bottom - (bottom - top) * (v - lo) / (hi - lo)
            draw.ellipse((x - 3, y - 3, x + 3, y + 3), fill="blue" if j == 0 else "red")
        draw.text((70, bottom + 7), "0 s", fill="black")
        draw.text((890, bottom + 7), f"{duration:.3f} s", fill="black")
    draw.text((300, 565), "Actual UTC mid-exposure elapsed time", fill="black")
    canvas.save(destination)


def model_diagnostic_plot(entry, destination):
    """Plot measured field poses and method differences, never interpolated coverage."""
    poses = entry["models"].get("field_motion", {}).get("poses", [])
    panels = []
    for key, label, factor in (("x", "Fixed field origin X (px)", 1),
                               ("y", "Fixed field origin Y (px)", 1),
                               ("theta_rad", "Proper rotation (mrad; image coordinates)", 1000)):
        points = [(r["time"], r[key] * factor) for r in poses
                  if r.get("usable") and finite_number(r.get("time")) and finite_number(r.get(key))]
        panels.append((label, points))
    measurement = entry["measurement"]
    differences = []
    for rows in measurement.get("source_samples", {"primary": measurement["samples"]}).values():
        for row in rows:
            delta = row.get("method_delta_xy")
            if isinstance(delta, (list, tuple)) and len(delta) == 2 and all(finite_number(v) for v in delta):
                differences.append((row["time"], math.hypot(*delta)))
    panels.append(("Moment versus PSF centroid distance (px; all measured sources)", differences))
    canvas = Image.new("RGB", (1000, 820), "white")
    draw = ImageDraw.Draw(canvas)
    draw.text((60, 8), "Model diagnostics: measured points only; missing poses never imply zero rotation", fill="black")
    for index, (label, points) in enumerate(panels):
        top, bottom = 55 + index * 190, 195 + index * 190
        draw.text((65, top - 20), label, fill="black")
        draw.rectangle((70, top, 970, bottom), outline="gray")
        if not points:
            draw.text((90, top + 50), "Unavailable / not requested: see exact prerequisites in run.json", fill="black")
            continue
        times, values = np.asarray(points, dtype=float).T
        times -= times.min()
        lo, hi = float(values.min()), float(values.max())
        pad = max((hi - lo) * .05, .001)
        lo -= pad; hi += pad
        span = max(float(times.max()), .001)
        draw.text((2, top), f"{hi:.3g}", fill="black")
        draw.text((2, bottom - 12), f"{lo:.3g}", fill="black")
        for time, value in zip(times, values):
            x = 70 + 900 * time / span
            y = bottom - 140 * (value - lo) / (hi - lo)
            draw.ellipse((x - 2, y - 2, x + 2, y + 2), fill="blue")
        draw.text((70, bottom + 3), "0 s", fill="black")
        draw.text((890, bottom + 3), f"{span:.3g} s", fill="black")
    canvas.save(destination)


def time_series_plot(entry, destination):
    """Representative, explicitly labeled per-regime diagnostics; no pooled spectrum."""
    models = entry["models"]["time_series"]
    spectrum = next((s for s in models.get("spectrum", {}).get("segments", [])
                     if s.get("status") == "available"), {})
    allan = next((s for s in models.get("allan", {}).get("segments", [])
                  if s.get("status") == "available"), {})
    spectral_rows = [(frequency, *power) for frequency, power in
                     zip(spectrum.get("frequencies_hz", []), spectrum.get("power_xy", []))]
    allan_rows = [(row["tau_s"], row["adev_x_px"], row["adev_y_px"]) for row in allan.get("rows", [])]
    units = "px^2/Hz" if spectrum.get("psd_density_status") == "available" else "normalized Lomb-Scargle power"
    panels = [
        (f"Spectrum: segment {spectrum.get('segment_id', 'unavailable')}; {units}", "Frequency (Hz)", spectral_rows),
        (f"Allan deviation: segment {allan.get('segment_id', 'unavailable')}; px", "Averaging time (s)", allan_rows)]
    canvas = Image.new("RGB", (1000, 600), "white")
    draw = ImageDraw.Draw(canvas)
    draw.text((60, 8), "Primary motion (multi-star common translation); first eligible regimes. Per-star data in run.json; no causal peak labels.", fill="black")
    for panel, (title, xlabel, rows) in enumerate(panels):
        top, bottom = 65 + 270 * panel, 265 + 270 * panel
        draw.text((65, top - 25), title, fill="black")
        draw.rectangle((80, top, 960, bottom), outline="gray")
        curves = [[(math.log10(row[0]), math.log10(row[axis])) for row in rows
                   if len(row) == 3 and finite_number(row[0]) and finite_number(row[axis])
                   and row[0] > 0 and row[axis] > 0] for axis in (1, 2)]
        points = curves[0] + curves[1]
        if not points:
            draw.text((100, top + 75), "Unavailable or no positive diagnostic values; see prerequisites in run.json.", fill="black")
            continue
        xs, ys = np.asarray(points).T
        xmin, xmax, ymin, ymax = float(xs.min()), float(xs.max()), float(ys.min()), float(ys.max())
        if xmax == xmin:
            xmin -= .05; xmax += .05
        if ymax == ymin:
            ymin -= .05; ymax += .05
        for curve, color in zip(curves, ("blue", "red")):
            for x, y in curve:
                px = 80 + 880 * (x - xmin) / (xmax - xmin)
                py = bottom - 200 * (y - ymin) / (ymax - ymin)
                draw.ellipse((px - 2, py - 2, px + 2, py + 2), fill=color)
        draw.text((4, top), f"{10**ymax:.3g}", fill="black")
        draw.text((4, bottom - 12), f"{10**ymin:.3g}", fill="black")
        draw.text((80, bottom + 4), f"{10**xmin:.3g}", fill="black")
        draw.text((900, bottom + 4), f"{10**xmax:.3g}", fill="black")
        draw.text((330, bottom + 4), f"{xlabel}; logarithmic axes; blue X, red Y", fill="black")
    canvas.save(destination)


def geometry_signature(manifest):
    frame = next(f for f in manifest["frames"] if f.get("usable_time", True))
    return tuple(frame.get(k) for k in ("width", "height", "bin_x", "bin_y", "bayer", "roworder"))


def comparison_reason(spec, left, right, *, repeat=False):
    if spec.get("compatible") is not True:
        return "Compatibility not explicitly confirmed; no vector inference."
    if left["config"]["state"] != "ON" or right["config"]["state"] != ("ON" if repeat else "OFF"):
        return "Comparison states do not match ON/ON repeat or ON/OFF pair."
    if left["config"]["epoch"] != right["config"]["epoch"]:
        return "Different setup epochs; cross-epoch vector comparison withheld."
    if left["config"].get("platform_id") != right["config"].get("platform_id"):
        return "Different platforms; a shared motor-response or repeat comparison is not applicable."
    if bool(left["config"].get("sources")) != bool(right["config"].get("sources")):
        return "Single-star and field-translation estimates are different measurement bases."
    context_keys = ("camera_id", "optics_id", "field_id", "platform_revision", "load", "alignment",
                    "native_basis_id", "recentered", "camera_moved")
    lc, rc = left["config"].get("context", {}), right["config"].get("context", {})
    if any(key in lc and key in rc and lc[key] != rc[key] for key in context_keys):
        return "Recorded camera, observing or mechanical context differs; local vectors are not compatible."
    if any(context.get("conditions_acceptable") is False or context.get("camera_moved") is True
           or context.get("recentered") is True for context in (lc, rc)):
        return "Recorded poor conditions or a coordinate-changing event invalidates this comparison."
    if left["config"].get("sources") and {s["id"] for s in left["config"]["sources"]} != {s["id"] for s in right["config"]["sources"]}:
        return "Multi-star comparisons require the same explicitly identified source set."
    if geometry_signature(left["manifest"]) != geometry_signature(right["manifest"]):
        return "Image geometry/binning/orientation metadata differ."
    if left["summary"].get("primary_fit") is None or right["summary"].get("primary_fit") is None:
        return "One or both runs lack a usable fit."
    for run in (left, right):
        summary = run["summary"]
        if summary.get("quality", {}).get("n_excluded", 0):
            return "Selected measurements were excluded; partial fits remain descriptive, not a full-run speed comparison."
        if summary.get("quality", {}).get("local_shift_indices"):
            return "Detected source-position shifts make the whole-run fit unsuitable for a steady speed/repeat inference."
        if summary.get("multi_star", {}).get("projection_eligible") is False:
            return "Multi-star motion does not support a comparable common translation."
    if repeat:
        a, b = left["config"].get("operating_state"), right["config"].get("operating_state")
        if not a or not b or a != b:
            return "Repeat requires explicitly matching operating_state (controller, alignment and marked travel conditions)."
    return None


def number(v):
    return f"{v:.3f}" if finite_number(v) else "unavailable"


def report_text(result):
    action = result["recommendations"]["next_action"]
    text = [f"# {result['session_id']} — {result.get('mode', 'QUICK')}", "",
            f"Execution: **{result.get('status')}**. Measurements are not a mechanical safety certification.", "",
            "## Current performance", "",
            "| Run | Accepted | Span s | X px/s | Y px/s | Point target |",
            "|---|---:|---:|---:|---:|---|"]
    for rid, run in result["runs"].items():
        fit = run["summary"].get("primary_fit") or {}
        text.append(f"| {rid} | {fit.get('n', 0)} | {number(fit.get('span_s'))} | "
                    f"{number(fit.get('vx_px_s'))} | {number(fit.get('vy_px_s'))} | "
                    f"{run['summary'].get('target', {}).get('meets_point')} |")
    text += ["", "Point target is not repeated, uncertainty-confirmed or uninterrupted imaging success.",
             "", "## Dominant uncertainty", ""]
    for rid, run in result["runs"].items():
        uncertainty = run.get("models", {}).get("uncertainty", {})
        quality = run["summary"].get("quality", {})
        text.append(f"- {rid}: excluded={quality.get('n_excluded', 0)}; "
                    f"uncertainty={uncertainty.get('status', 'unavailable')}; "
                    f"{uncertainty.get('reason') or 'See statistical adequacy and systematic limitations in run models.'}")
    text += ["", "## Capture saturation", ""]
    for rid, run in result["runs"].items():
        for sid, models in run.get("models", {}).get("per_source", {}).items():
            capture = models.get("capture_saturation", {})
            sensitivity = models.get("saturation_sensitivity", {})
            if capture.get("status") in (None, "unavailable"):
                continue
            guidance = capture.get("worst_row_guidance", {})
            text.append(f"- {rid}/{sid}: {capture.get('saturated_rows', 0)}/{capture.get('usable_rows', 0)} usable rows "
                        f"saturated; saturation-sensitivity evidence {sensitivity.get('status', 'unavailable')}. "
                        f"{guidance.get('advice', '')}")
    text += ["", "## One next action", "", f"**{action['title']}**", "", action["reason"], ""]
    trial = action.get("trial") or {}
    changes = dict(trial.get("changes") or {})
    application = trial.get("control_application") or {}
    if application.get("control"):
        changes[application["control"]] = application
    for control, change in changes.items():
        if all(finite_number(change.get(key)) for key in ("current_value", "proposed_value")):
            text.append(f"- Manual trial `{control}`: {change['current_value']:g} → "
                        f"{change['proposed_value']:g} {change.get('unit', '')}.")
    if finite_number(trial.get("predicted_worst_absolute_axis_px_s")):
        text.append(f"- Conditional worst-axis prediction: {number(trial['predicted_worst_absolute_axis_px_s'])} px/s. "
                    f"Uncertainty: {trial.get('uncertainty_kind') or (trial.get('uncertainty') or {}).get('status', 'unavailable')}; "
                    "not demonstrated improvement.")
    experiment = action.get("experiment") or {}
    if finite_number(experiment.get("changed_value")):
        text.append(f"- Proposed experiment: `{experiment.get('control')}` to {experiment['changed_value']:g} "
                    f"{experiment.get('unit', '')}; estimated observing cost {number(experiment.get('estimated_cost_s'))} s.")
    verification = action.get("verification") or {}
    sequence = verification.get("sequence")
    text += ["", "Verify:", ""]
    if isinstance(sequence, str):
        text.append(f"- {sequence}")
    elif isinstance(sequence, list):
        text.extend(f"- {step}" for step in sequence)
    else:
        text.append("- Follow the action's recorded verification protocol in `results.json`; no unlisted adjustment is authorized.")
    text.extend(f"- {condition}" for condition in verification.get("conditions", []))
    text += ["",
             "Do not adjust without independently confirmed safe travel, settled/reset state and achievable controls. "
             "Stop or revert if source identity, conditions, traction, active settings or safety become uncertain.", "",
             "## Evidence", "",
             "Open `llm_audit.md` for independent review. `results.json` contains per-star/window/segment models, "
             "uncertainty, recommendation guards and unsupported interpretations. `execution/status.json` records "
             "actual budget use; preserved frame rows are in `execution/rows.ndjson`.",
             "Completed delivery requires matching `completion.json` hashes; an absent marker means the package is incomplete.",
             "Sampled framing is a lower bound. Sparse exposure-averaged centroids do not identify total intra-exposure blur. "
             "Local speed predictions are not full-travel guarantees; no hardware is actuated.", ""]
    if result.get("error"):
        text += [f"Partial execution reason: {result['error']}", ""]
    return "\n".join(text)


def run_session(config_path, destination, *, inspect=False, mode=None, cancelled=None):
    started_at = time.monotonic()
    config_path = Path(config_path).resolve()
    config = load_session(config_path, inspect=inspect, mode=mode)
    destination = output_path(destination, config)
    preflight = ExecutionMonitor(config["budget"], cancelled=cancelled, started_at=started_at)

    def preflight_checkpoint():
        try:
            preflight.checkpoint()
        except (ExecutionCancelled, BudgetExceeded, KeyboardInterrupt) as exc:
            raise ValueError(f"Metadata preflight stopped before output creation: {type(exc).__name__}: {exc}") from exc

    preflight_checkpoint()
    imported = []
    import_sizes = {}
    for name in config["campaign_inputs"]:
        preflight_checkpoint()
        import_sizes[name] = Path(name).stat().st_size
    imported_input_bytes = sum(import_sizes[name] for name in config["campaign_inputs"])
    import_memory_estimate_mb = 16 * imported_input_bytes / (1024 * 1024)
    if import_memory_estimate_mb > config["budget"]["max_memory_mb"]:
        raise ValueError("Campaign JSON conservative decoded-memory estimate exceeds max_memory_mb; no input was loaded")
    manifests = {}
    manifest_frames = 0
    manifest_frame_cap = int(config["budget"]["max_memory_mb"] * 1024 * 1024 // (4 * 8192))
    for run in config["runs"]:
        preflight_checkpoint()
        remaining = manifest_frame_cap - manifest_frames
        if remaining <= 0:
            raise ValueError("Metadata memory budget exhausted before header processing")
        manifest = capture_manifest(Path(run["path"]), Path(run["log_path"]) if run.get("log_path") else None,
                                    checkpoint=preflight_checkpoint, max_frames=remaining)
        manifests[run["id"]] = manifest
        manifest_frames += len(manifest["frames"])
    preflight_checkpoint()
    protected = {Path(r["path"]).resolve() for r in config["runs"]}
    for manifest in manifests.values():
        for frame in manifest["frames"]:
            preflight_checkpoint()
            protected.add(Path(frame["path"]).resolve().parent)
    protected = sorted(protected)
    if any(destination.is_relative_to(directory) or directory.is_relative_to(destination) for directory in protected):
        raise ValueError("Output must be separate from resolved raw-frame directories, including linked captures")
    destination.mkdir(parents=True, exist_ok=False)
    write_json(destination / "session.json", config)
    write_json(destination / "manifest.json", manifests)
    campaign_sources = []
    if inspect:
        from tracking_capture import _saturation_level
        inspection = {}
        for rid, manifest in manifests.items():
            frame = next(f for f in manifest["frames"] if f.get("usable_time", True))
            run_output = destination / "runs" / rid
            run_output.mkdir(parents=True)
            inspection[rid] = inspect_image(frame, run_output / "first.png",
                                            _saturation_level(frame, manifest["log_fields"]))
            print(f"INSPECT {rid}: {inspection[rid]['status']}; {inspection[rid].get('advice', inspection[rid].get('reason'))}")
        write_json(destination / "inspection.json", inspection)
        print(f"INSPECT: metadata and first-frame overviews saved to {destination}; select native seed_xy or sources for each run.")
        return {"status": "inspection_only", "manifests": manifests, "saturation": inspection}
    monitor = ExecutionMonitor(config["budget"], destination / "execution", cancelled=cancelled,
                               protected_dirs=protected, started_at=started_at)
    result = {"schema_version": 1, "status": "running", "session_id": config["session_id"],
              "settings": config["settings"], "provenance": config.get("provenance", {}),
              "platforms": config["platforms"], "limitations": LIMITS,
              "source_config": str(config_path), "source_config_sha256": hashlib.sha256(config_path.read_bytes()).hexdigest(),
              "environment": {"python": sys.version, "numpy": np.__version__, "pillow": PILLOW_VERSION},
              "runs": {}, "pairs": [], "repeats": [], "models": {},
              "audit_package": {"guide": "llm_audit.md", "index": "llm_audit.json"}}
    result["campaign_sources"] = campaign_sources
    try:
        result["environment"]["scipy"] = version("scipy")
    except PackageNotFoundError:
        result["environment"]["scipy"] = None
    for key in ("mode", "budget", "execution_policy", "controls", "interventions", "physical_speed_mapping",
                "observing_constraints", "campaign_inputs"):
        result[key] = config.get(key)
    implementation_paths = [HERE / name for name in (
        "tracking_session.py", "tracking_capture.py", "tracking_inference.py", "platform_context.py",
        "tracking_recommendations.py", "tracking_audit.py", "tracking_execution.py", "tracking_field.py",
        "tracking_uncertainty.py", "tracking_math.py", "tracking_timeseries.py", "tracking_campaign.py",
        "tracking_controls.py", "tracking_mechanics.py", "tracking_psf.py", "tracking_saturation.py")]
    implementation_paths.append(HERE.parents[1] / "2026-10-09" / "analysis" / "verification" / "check_oct09.py")
    result["implementation_sha256"] = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in implementation_paths}
    settings = config["settings"]
    interrupted = None
    try:
        monitor.reserve_memory("campaign_imports", 16 * imported_input_bytes,
                               scope="Conservative retained decoded input-result JSON estimate")
        monitor.reserve_memory("capture_manifests", 8192 * manifest_frames,
                               scope="Conservative retained header/path metadata estimate, 8192 bytes per frame")
        for index, name in enumerate(config["campaign_inputs"]):
            monitor.checkpoint()
            source = Path(name)
            with source.open("rb") as stream:
                payload = stream.read(import_sizes[name] + 1)
            if len(payload) != import_sizes[name]:
                raise ValueError(f"Campaign input changed size after resource preflight: {source}")
            monitor.checkpoint()
            previous = json.loads(payload)
            monitor.checkpoint()
            if previous.get("status") != "complete" or not isinstance(previous.get("runs"), dict):
                raise ValueError(f"Campaign input must contain completed run evidence: {source}")
            digest = hashlib.sha256(payload).hexdigest()
            marker = json.loads((source.parent / "completion.json").read_text())
            if (marker.get("schema_version") != 1 or marker.get("status") != "complete"
                    or marker.get("results_sha256") != digest
                    or marker.get("audit_sha256") != file_sha256(source.parent / "llm_audit.json")):
                raise ValueError(f"Campaign input lacks matching completed-delivery evidence: {source}")
            imported.append({"path": str(source), "sha256": digest, "result": previous})
            evidence_dir = destination / "campaign_inputs"
            evidence_dir.mkdir(exist_ok=True)
            artifact = evidence_dir / f"{index:04d}.json"
            artifact.write_bytes(payload)
            campaign_sources.append({"path": str(source), "sha256": digest,
                                     "artifact": str(artifact.relative_to(destination))})
            monitor.checkpoint()
        for run in config["runs"]:
            rid = run["id"]; manifest = manifests[rid]
            monitor.checkpoint()
            plan = monitor.preflight_capture(manifest, run, settings, source_passes=3 if config.get("cache_dir") else 1)
            def progress(event):
                monitor.progress(rid, event)
                if event["selected_index"] % 16 == 0:
                    print(f"{rid}: frame {event['selected_index'] + 1}/{event['total']}", flush=True)
            def producer(**callbacks):
                return measure_capture(manifest, run, settings, **callbacks)
            measurement, cache_info = measurement_cached(
                config.get("cache_dir"), manifest, run, settings, result["implementation_sha256"], producer,
                environment=result["environment"], progress=progress, checkpoint=monitor.checkpoint,
                protected_dirs=protected, monitor=monitor)
            previews = measurement.pop("source_previews", [])
            if "source_samples" in measurement:
                summary = summarize_sources(measurement["source_samples"], settings)
                plot_samples = summary.pop("aggregate_samples")
                measurement["samples"] = plot_samples
            else:
                summary = summarize_run(measurement["samples"], settings)
                plot_samples = measurement["samples"]
            entry = {"config": run, "manifest": manifest, "measurement": measurement, "summary": summary,
                     "execution_plan": plan, "cache": cache_info, "models": {}}
            result["runs"][rid] = entry
            run_output = destination / "runs" / rid
            run_output.mkdir(parents=True)
            write_json(run_output / "run.json", entry)
            preview_sheet(previews, run_output / "sources.png")
            trajectory_plot(plot_samples, run_output / "trajectory.png")
            sources = measurement.get("source_samples", {"primary": measurement["samples"]})
            for sid, samples in measurement.get("source_samples", {}).items():
                source_output = run_output / "stars" / sid
                source_output.mkdir(parents=True)
                trajectory_plot(samples, source_output / "trajectory.png")
                preview_sheet([p for p in previews if p.get("source_id") == sid], source_output / "sources.png")
            monitor.checkpoint()
            field = analyse_field(sources, settings, checkpoint=monitor.checkpoint)
            entry["models"]["field_motion"] = field
            family_rows = {"primary": plot_samples}
            for index, window in enumerate(summary.get("windows", [])):
                family_rows[f"window:{index}"] = [plot_samples[i] for i in window["accepted_indices"]]
            if len(sources) > 1:
                for sid, rows in sources.items():
                    family_rows[f"star:{sid}"] = rows
                    for index, window in enumerate(summary["per_source"][sid].get("windows", [])):
                        family_rows[f"star:{sid}:window:{index}"] = [rows[i] for i in window["accepted_indices"]]
            family = estimate_motion_family(family_rows, settings, checkpoint=monitor.checkpoint)
            entry["models"]["motion_family"] = family
            entry["models"]["uncertainty"] = family["members"]["primary"]
            poses = field.get("poses", [])
            if any(p.get("theta_rad") is not None and p.get("usable") for p in poses):
                entry["models"]["field_uncertainty"] = estimate_motion(
                    poses, settings, channels=("x", "y", "theta_rad"), checkpoint=monitor.checkpoint)
            else:
                entry["models"]["field_uncertainty"] = {
                    "status": "not_requested" if config["mode"] == "QUICK" else "unavailable",
                    "reason": "No identifiable rotation poses; a single-source fallback cannot measure rotation.",
                    "prerequisites": ["Adequate same-frame source geometry and usable proper-rotation poses"],
                    "limitations": ["No zero-rotation estimate is substituted."]}
            trace = run.get("exposure_trace")
            trace_source = trace.get("source_id", "primary" if len(sources) == 1 else None) if trace else None
            registered_trace = trace if trace_source in sources else None
            entry["models"]["exposure_trace_registration"] = {
                "status": "not_requested" if trace is None else "available" if registered_trace else "unavailable",
                "source_id": trace_source,
                "reason": "Multi-star traces require an explicit declared source_id; no field-wide transfer is assumed."}
            entry["models"]["time_series"] = analyse_timeseries(
                plot_samples, settings, exposure_trace=registered_trace if len(sources) == 1 else None,
                checkpoint=monitor.checkpoint)
            psf_available = sum(row.get("methods", {}).get("psf", {}).get("status") == "available"
                                for rows in sources.values() for row in rows)
            entry["models"]["centroid_methods"] = {
                "status": ("not_requested" if settings.get("centroid_method") == "moment"
                           else "available" if psf_available else "unavailable"),
                "available_psf_rows": psf_available,
                "reason": "Per-row method diagnostics; availability of a comparison does not certify either centroid.",
                "prerequisites": ["Persistent source identity", "Adequate identifiable PSF for each compared row"],
                "limitations": ["Saturation and blend systematics are not optical resolution.",
                                "Failed PSF rows remain unavailable; selection effects can change fitted motion."],
                "primary_method": "psf" if settings.get("centroid_method") == "psf" else "moment",
                "method_policy": settings.get("centroid_method"),
                "measurement_evidence_ref": f"/runs/{rid}/measurement/centroid_methods",
                "source_evidence_refs": {
                    sid: (f"/runs/{rid}/measurement/source_samples/{sid}" if "source_samples" in measurement
                          else f"/runs/{rid}/measurement/samples")
                    for sid in sources}}
            entry["models"]["per_source"] = {}
            for sid, rows in sources.items():
                monitor.checkpoint()
                source_models = {}
                if len(sources) > 1:
                    source_models["uncertainty"] = family["members"][f"star:{sid}"]
                    source_models["time_series"] = analyse_timeseries(
                        rows, settings, exposure_trace=registered_trace if sid == trace_source else None,
                        checkpoint=monitor.checkpoint)
                if settings.get("centroid_method") in ("compare", "psf"):
                    alternate = []
                    for row in rows:
                        psf = row.get("methods", {}).get("psf", {})
                        alternate.append(dict(
                            row, x=psf.get("x"), y=psf.get("y"), measurement_method="psf", primary_method="psf",
                            usable=row.get("usable", False) and psf.get("status") == "available",
                            centroid_covariance=psf.get("centroid_covariance"),
                            centroid_covariance_credible=psf.get("covariance_status") == "available",
                            centroid_covariance_source=f"{psf.get('method')}: {psf.get('covariance_reason')}",
                            centroid_covariance_assumptions=psf.get("covariance_assumptions")))
                    source_models["psf_motion_comparison"] = estimate_motion(
                        alternate, settings, checkpoint=monitor.checkpoint)
                    source_models["comparison_basis"] = (
                        "Same persistent source identities; only adequate PSF rows. Differences include selection effects; "
                        "neither method is independent evidence or a replacement for the recorded primary.")
                source_models["capture_saturation"] = summarize_capture_saturation(rows)
                source_models["saturation_sensitivity"] = assess_saturation(
                    rows, settings, max_pairs=settings.get("max_fit_pairs", 32768))
                entry["models"]["per_source"][sid] = source_models
            write_json(run_output / "run.json", entry)
            model_diagnostic_plot(entry, run_output / "model_diagnostics.png")
            if config["mode"] == "DEEP":
                time_series_plot(entry, run_output / "time_series.png")
            print(f"{rid}: {json.dumps(clean(summary.get('primary_fit')))}", flush=True)
        for spec in config.get("pairs", []):
            monitor.checkpoint()
            left, right = (result["runs"][spec[k]] for k in ("on", "off"))
            reason = comparison_reason(spec, left, right)
            row = dict(spec, status="withheld" if reason else "conditional", reason=reason,
                       off_reference_uses=sum(p["off"] == spec["off"] for p in config["pairs"]))
            if not reason:
                row["projection"] = project_pair(left["summary"], right["summary"])
                if not row["projection"].get("identifiable_physical_correction"):
                    row["status"] = "withheld"
                    row["reason"] = row["projection"].get("reason") or "Physical speed correction is not identifiable."
                lf, rf = left["summary"]["primary_fit"], right["summary"]["primary_fit"]
                row["uncertainty"] = project_uncertainty(
                    left["models"]["uncertainty"], right["models"]["uncertainty"],
                    [lf["vx_px_s"], lf["vy_px_s"]], [rf["vx_px_s"], rf["vy_px_s"]])
            result["pairs"].append(row)
        for spec in config.get("repeats", []):
            left, right = (result["runs"][spec[k]] for k in ("a", "b"))
            reason = comparison_reason(spec, left, right, repeat=True)
            row = dict(spec, status="withheld" if reason else "descriptive", reason=reason)
            if not reason:
                row["comparison"] = compare_repeats(left["summary"], right["summary"])
            result["repeats"].append(row)
        result["models"]["window_pairs"] = analyse_window_pairs(result, settings, checkpoint=monitor.checkpoint)
        result["models"]["mechanical"] = analyse_mechanics(config["platforms"])
        result["models"]["campaign"] = analyse_campaign(result, imported, settings, checkpoint=monitor.checkpoint)
        result["models"]["controls"] = analyse_controls(result, settings, checkpoint=monitor.checkpoint)
        monitor.checkpoint()
        monitor.finish("complete")
        result["status"] = "complete"
    except (KeyboardInterrupt, Exception) as exc:
        interrupted = exc
        result["status"] = "partial"
        result["error"] = f"{type(exc).__name__}: {exc}"
    if interrupted is not None:
        monitor.finish("partial", error=result.get("error"))
    result["execution"] = monitor.snapshot()
    result["execution"]["campaign_imports"] = {
        "input_bytes": imported_input_bytes, "conservative_decoded_memory_mb": import_memory_estimate_mb,
        "memory_estimate_factor": 16, "scope": "Input result JSON only; not a measured process-RSS limit."}
    result["completion_evidence"] = {"artifact": "completion.json", "required_for_completed_delivery": True}
    marker_created = False
    try:
        if interrupted is None:
            preflight.checkpoint()
        result["recommendations"] = recommend_session(result)
        if interrupted is not None:
            result["recommendations"]["next_action"] = partial_action(result["error"])
        write_json(destination / "results.json", result)
        if interrupted is None:
            preflight.checkpoint()
        (destination / "report.md").write_text(report_text(result))
        export_llm_audit(destination, result, implementation_paths)
        if interrupted is None:
            preflight.checkpoint()
            marker = {"schema_version": 1, "status": "complete",
                      "results_sha256": file_sha256(destination / "results.json"),
                      "audit_sha256": file_sha256(destination / "llm_audit.json"),
                      "elapsed_s": time.monotonic() - started_at}
            with (destination / "completion.json").open("x") as stream:
                marker_created = True
                json.dump(marker, stream, indent=2)
                stream.write("\n")
            preflight.checkpoint()
    except (KeyboardInterrupt, Exception) as exc:
        interrupted = exc
        result["status"] = "partial"
        result["error"] = f"Evidence delivery failed: {type(exc).__name__}: {exc}"
        result["audit_package"]["status"] = "incomplete"
        result.setdefault("recommendations", {"status": "withheld"})["next_action"] = partial_action(result["error"])
        try:
            if marker_created:
                (destination / "completion.json").unlink(missing_ok=True)
            monitor.finish("partial", error=result["error"])
            result["execution"] = monitor.snapshot()
            write_json(destination / "results.json", result)
            (destination / "report.md").write_text(report_text(result))
        except (OSError, KeyboardInterrupt) as persistence_error:
            print(f"Partial evidence could not be fully persisted: {persistence_error}", file=sys.stderr)
    print(f"{result['status'].upper()}: {destination / 'report.md'}")
    if interrupted is not None:
        raise ValueError(f"Partial evidence preserved at {destination}: {result['error']}") from interrupted
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--session", required=True, type=Path, help="Explicit schema_version=1 session JSON; relative paths use its directory")
    parser.add_argument("--output", required=True, type=Path, help="New output directory; existing output is never overwritten")
    parser.add_argument("--inspect", action="store_true", help="Metadata audit and first eligible frame overviews only; seed_xy may be omitted")
    parser.add_argument("--mode", choices=("QUICK", "STANDARD", "DEEP", "CAMPAIGN"), help="Explicit analysis mode override; default QUICK")
    args = parser.parse_args(argv)
    try:
        run_session(args.session, args.output, inspect=args.inspect, mode=args.mode)
    except (ValueError, OSError, KeyError) as exc:
        parser.exit(2, f"tracking_session: {exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
