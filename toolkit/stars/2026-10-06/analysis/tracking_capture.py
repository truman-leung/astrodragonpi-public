"""Read-only, bounded capture measurement for explicitly configured future sessions.

Times are UTC epoch seconds from FITS DATE-OBS + each frame's EXPTIME/2.
Native coordinates are zero-based X right/Y down; only TOP-DOWN raw images
are supported. No filenames, local clocks, historical source offsets or
ON/OFF labels determine timestamps or source identity.
"""
from __future__ import annotations

import bisect
import hashlib
import importlib.util
import math
import re
from datetime import datetime, timezone
from pathlib import Path
from statistics import median

import numpy as np

from tracking_psf import PSF_VERSION, fit_psf

# Identity-continuity policy from the 2026-10-12 real-data validation. A
# saturated seed profile split into ambiguous fragments at 40px (moment FWHM
# 20-25px per axis, sub-peaks 10-15px away) while 80px tracked every reviewed
# run. The preflight pins the seed-frame width to a fixed reference aperture,
# never to the source_radius_px it is sizing: the moment width of a saturated
# profile grows with the aperture it is measured in (B_off 18.0px@40,
# 48.1@80, 65.6@97), so a rule that compared the configured aperture against
# a width measured inside that same aperture was non-monotone and its
# suggestion unattainable. A profile clipping at least
# RADIUS_PREFLIGHT_MIN_SATURATED_PIXELS (20) pixels in the fixed reference
# aperture requires source_radius_px >= RADIUS_PREFLIGHT_WIDTH_FACTOR (2.5)
# times its larger moment fwhm axis there: the requirement is a property of
# the frame, so passing is monotone in radius and the suggested radius always
# passes. The floor keeps the cloud-faded B_off speck out (13 clipped pixels,
# ~2% of its signal pixels, no halo beyond 30px) while every reviewed profile
# with recorded split/ambiguity evidence clips 24-636. Typical unsaturated
# FWHM ~8px still passes at 40px. Pieces of one bloated profile within 1.5x
# the tracked width are fragments of the stronger candidate, not similar
# sources. An isolated ambiguity excludes only that frame; the next two
# selected frames must re-verify identity or the source is lost permanently as
# before.
RADIUS_PREFLIGHT_REFERENCE_APERTURE = 40.0
RADIUS_PREFLIGHT_WIDTH_FACTOR = 2.5
RADIUS_PREFLIGHT_MIN_SATURATED_PIXELS = 20
FRAGMENT_MERGE_FWHM_FACTOR = 1.5
IDENTITY_VERIFICATION_FRAMES = 2
IDENTITY_VERIFICATION_FLUX_BAND = (0.8, 1.25)


class RadiusPreflightError(ValueError):
    """A saturated seeded profile does not fit inside source_radius_px.

    Raised on the first selected frame, before any row is measured and before
    any further frame is read, so a run never proceeds with a radius that would
    split one profile into ambiguous fragments. The requirement comes from the
    fixed reference aperture, never from the configured radius, so the
    suggestion always passes and passing is monotone in radius.
    """


def _load_helper():
    path = Path(__file__).resolve().parents[2] / "2026-10-09/analysis/verification/check_oct09.py"
    spec = importlib.util.spec_from_file_location("_tracking_capture_check_oct09", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load measurement helper: {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# The historical helper guards its writer with __main__; importing it measures
# nothing. Expose it so the session's metadata-only inspection can reuse it too.
c = _load_helper()


def _number(value, name, context, *, positive=False):
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{context}: invalid {name}={value!r}") from exc
    if not math.isfinite(result) or (positive and result <= 0):
        raise ValueError(f"{context}: invalid {name}={value!r}")
    return result


def _integer(value, name, context, *, positive=False):
    number = _number(value, name, context, positive=positive)
    if number != int(number):
        raise ValueError(f"{context}: {name} must be an integer, got {value!r}")
    return int(number)


def _utc_start(value, path):
    try:
        if "T" not in value:
            raise ValueError("expected an ISO date and time")
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        # FITS DATE-OBS without a suffix is UTC by definition, not host local time.
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc).timestamp()
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{path}: invalid UTC DATE-OBS={value!r}") from exc


def _signature(path):
    try:
        stat = path.stat()
    except OSError as exc:
        raise ValueError(f"Cannot stat source {path}: {exc}") from exc
    return stat.st_size, stat.st_mtime_ns


def _assert_signature(path, row):
    actual = _signature(path)
    expected = row["size_bytes"], row["mtime_ns"]
    if actual != expected:
        raise ValueError(f"{path}: source changed since manifest; size/mtime {actual}, expected {expected}")


def _header(path, checkpoint=None):
    if checkpoint is not None:
        checkpoint()
    try:
        hdr, header_bytes = c.read_header(path)
    except (OSError, KeyError, TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"FITS metadata error for {path}: {exc}") from exc
    if checkpoint is not None:
        checkpoint()
    try:
        if hdr.get("SIMPLE") != "T" or hdr.get("ZIMAGE") == "T":
            raise ValueError("only uncompressed SIMPLE primary images are supported")
        if _integer(hdr.get("NAXIS"), "NAXIS", path) != 2:
            raise ValueError("only raw two-dimensional primary images are supported")
        if _integer(hdr.get("BITPIX"), "BITPIX", path) != 16:
            raise ValueError("only BITPIX=16 raw images are supported")
        width = _integer(hdr.get("NAXIS1"), "NAXIS1", path, positive=True)
        height = _integer(hdr.get("NAXIS2"), "NAXIS2", path, positive=True)
        scale = _number(hdr.get("BSCALE", 1), "BSCALE", path, positive=True)
        zero = _number(hdr.get("BZERO", 0), "BZERO", path)
        if not all(math.isfinite(v * scale + zero) for v in (-32768, 32767)):
            raise ValueError("unsupported nonfinite scaled pixel range")
        if "BLANK" in hdr:
            raise ValueError("BLANK/null raw pixels are unsupported by the centroid helper")
        roworder = hdr.get("ROWORDER", "").upper()
        if roworder != "TOP-DOWN":
            raise ValueError(f"unsupported ROWORDER={hdr.get('ROWORDER')!r}; require TOP-DOWN")
        bayer = hdr.get("BAYERPAT") or None
        if bayer is not None:
            bayer = bayer.upper()
            if bayer not in {"RGGB", "GRBG", "GBRG", "BGGR"}:
                raise ValueError(f"unsupported BAYERPAT={bayer!r}")
        colour_type = hdr.get("COLORTYP", "").upper()
        if colour_type in {"RGGB", "GRBG", "GBRG", "BGGR"} and colour_type != bayer:
            raise ValueError("COLORTYP and BAYERPAT disagree")
        if hdr.get("COLRCCD") == "1" and bayer is None:
            raise ValueError("colour raw frame lacks a supported BAYERPAT")
        bin_x = _integer(hdr.get("XBINNING"), "XBINNING", path, positive=True)
        bin_y = _integer(hdr.get("YBINNING"), "YBINNING", path, positive=True)
        exposure = _number(hdr.get("EXPTIME"), "EXPTIME", path, positive=True)
        gain = _number(hdr.get("GAIN"), "GAIN", path)
        date_obs = hdr.get("DATE-OBS")
        start = _utc_start(date_obs, path)
        data_bytes = width * height * 2
        size_bytes, mtime_ns = _signature(path)
        padded_size = header_bytes + ((data_bytes + 2879) // 2880) * 2880
        if size_bytes < header_bytes + data_bytes:
            raise ValueError(f"truncated pixels: {size_bytes} bytes, need at least {header_bytes + data_bytes}")
        if size_bytes != padded_size:
            raise ValueError(f"unsupported FITS extent/padding: {size_bytes} bytes, expected {padded_size}; single primary image required")
        return dict(path=str(path), date_obs=date_obs, start_time=start,
                    time=start + exposure / 2, exposure=exposure, gain=gain,
                    width=width, height=height, bitpix=16, bscale=scale, bzero=zero,
                    bin_x=bin_x, bin_y=bin_y, bayer=bayer, roworder=roworder,
                    size_bytes=size_bytes, mtime_ns=mtime_ns, header_bytes=header_bytes,
                    usable_time=True, exclusion_reason="")
    except (OSError, KeyError, TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"FITS metadata error for {path}: {exc}") from exc


def _log(directory, log_path, checkpoint=None):
    if checkpoint is not None:
        checkpoint()
    if log_path is None:
        candidate_count = 0
        candidate = None
        for path in directory.iterdir():
            if checkpoint is not None:
                checkpoint()
            if not path.name.startswith("._") and path.name.lower().endswith("_log.txt") and path.is_file():
                candidate_count += 1
                candidate = path
        if candidate_count != 1:
            raise ValueError(f"{directory}: require one explicit completed AstroDMx log; found {candidate_count} candidates, supply log_path")
        log_path = candidate
    else:
        log_path = Path(log_path)
        if not log_path.is_absolute():
            log_path = directory / log_path
    log_path = log_path.resolve()
    if log_path.name.startswith("._"):
        raise ValueError(f"{log_path}: AppleDouble is not a capture log")
    before = _signature(log_path)
    if checkpoint is not None:
        checkpoint()
    try:
        raw = log_path.read_bytes()
        text = raw.decode("utf-8-sig")
    except (OSError, UnicodeError) as exc:
        raise ValueError(f"Cannot read AstroDMx capture log {log_path}: {exc}") from exc
    if checkpoint is not None:
        checkpoint()
    if _signature(log_path) != before:
        raise ValueError(f"{log_path}: capture log changed while reading")
    if not text.startswith("AstroDMx Capture Log"):
        raise ValueError(f"{log_path}: not an AstroDMx Capture Log")
    fields = {}
    for line in text.splitlines():
        if checkpoint is not None:
            checkpoint()
        if "=" not in line:
            continue
        key, value = (part.strip() for part in line.split("=", 1))
        if key in fields and fields[key] != value:
            raise ValueError(f"{log_path}: conflicting duplicate field {key!r}")
        fields[key] = value
    if fields.get("Application") != "AstroDMx Capture":
        raise ValueError(f"{log_path}: unsupported capture application")
    count = _integer(fields.get("Frames Captured"), "Frames Captured", log_path, positive=True)
    try:
        started, ended = (datetime.strptime(fields[key], "%Y/%m/%d at %H:%M:%S")
                          for key in ("Capture Started", "Capture Ended"))
        if ended < started:
            raise ValueError("capture end precedes start")
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"{log_path}: completed capture requires valid Capture Started/Ended fields: {exc}") from exc
    return dict(log_path=str(log_path), log_fields=fields,
                log_sha256=hashlib.sha256(raw).hexdigest(), log_size_bytes=before[0],
                log_mtime_ns=before[1]), count


def _natural_key(path):
    return tuple((1, int(part)) if part.isdigit() else (0, part.lower())
                 for part in re.split(r"(\d+)", path.name))


def capture_manifest(directory: Path, log_path: Path | None = None, checkpoint=None, max_frames=None) -> dict:
    """Validate a completed capture using headers/stat only; never read pixels.

    An omitted log_path is permitted only for a unique *_log.txt in directory.
    An explicit relative log_path is relative to directory. Log wall-clock times
    establish completion only; no local/UTC offset is inferred from them.
    Frames retain capture filename-counter order, so sorting times cannot hide
    duplicate/reversed UTC timestamps. Unsupported metadata fails closed.
    Optional checkpoints bracket each header/log read and run during directory
    enumeration. ``max_frames`` is an independent metadata-memory count limit,
    not an analysis sampling budget; no excessive path/header list is retained.
    """
    if checkpoint is not None:
        checkpoint()
    if max_frames is not None:
        max_frames = _integer(max_frames, "max_frames", str(directory))
        if max_frames < 0:
            raise ValueError(f"{directory}: metadata max_frames must be nonnegative")
    directory = Path(directory).resolve()
    if not directory.is_dir():
        raise ValueError(f"Capture directory is unavailable: {directory}")
    log, count = _log(directory, log_path, checkpoint=checkpoint)
    if checkpoint is not None:
        checkpoint()
    if max_frames is not None and count > max_frames:
        raise ValueError(f"{directory}: completed log declares {count} frames, exceeding metadata max_frames={max_frames}; no FITS headers were read")
    files = []
    for path in directory.iterdir():
        if checkpoint is not None:
            checkpoint()
        if not path.name.startswith("._") and path.suffix.lower() in {".fits", ".fit", ".fts"} and path.is_file():
            if max_frames is not None and len(files) >= max_frames:
                raise ValueError(f"{directory}: FITS enumeration exceeds metadata max_frames={max_frames}; no excessive headers or paths were retained")
            files.append(path)
    if checkpoint is not None:
        checkpoint()
    files.sort(key=_natural_key)
    if checkpoint is not None:
        checkpoint()
    if len(files) != count:
        raise ValueError(f"{directory}: completed log has {count} frames, found {len(files)} FITS files")
    frames = []
    for index, path in enumerate(files):
        if checkpoint is not None:
            checkpoint()
        before = _signature(path)
        row = _header(path.resolve(), checkpoint=checkpoint)
        if _signature(path) != before or (row["size_bytes"], row["mtime_ns"]) != before:
            raise ValueError(f"{path}: frame changed while manifesting metadata")
        row["frame_index"] = index
        frames.append(row)
        if checkpoint is not None:
            checkpoint()
    consistent = ("width", "height", "bitpix", "bscale", "bzero", "bin_x", "bin_y", "bayer", "roworder")
    for previous, row in zip(frames, frames[1:]):
        if checkpoint is not None:
            checkpoint()
        if row["start_time"] <= previous["start_time"] or row["time"] <= previous["time"]:
            raise ValueError(f"{directory}: nonmonotonic/duplicate DATE-OBS or exposure midpoint between {previous['path']} and {row['path']}")
        for key in consistent:
            if row[key] != frames[0][key]:
                raise ValueError(f"{row['path']}: {key} changed within capture ({frames[0][key]!r} -> {row[key]!r})")
    warnings = []
    if checkpoint is not None:
        checkpoint()
    gaps = [b["time"] - a["time"] for a, b in zip(frames, frames[1:])]
    cadence = median(gaps) if gaps else None
    # Only an isolated first interval can identify a suspect first timestamp.
    # Later irregular cadence is reported, never repaired or motion-clipped.
    if len(gaps) >= 3:
        later = gaps[1:]
        later_cadence = median(later)
        later_mad = median(abs(value - later_cadence) for value in later)
        tolerance = max(0.5 * later_cadence, 8 * 1.4826 * later_mad)
        if (abs(gaps[0] - later_cadence) > tolerance
                and all(abs(value - later_cadence) <= tolerance for value in later)):
            reason = (f"isolated_first_interval_anomaly: first interval {gaps[0]:.6g}s "
                      f"versus subsequent median {later_cadence:.6g}s; timestamp preserved, not repaired")
            frames[0].update(usable_time=False, exclusion_reason=reason)
            warnings.append(reason)
            cadence = later_cadence
    if cadence is not None:
        irregular = [i for i, gap in enumerate(gaps) if gap > 1.5 * cadence
                     and not (i == 0 and not frames[0]["usable_time"])]
        if irregular:
            warnings.append(f"Cadence gaps >1.5 median after frame indices {irregular}; full time axis retained")
    if checkpoint is not None:
        checkpoint()
    for key, log_key in (("gain", "Gain"), ("exposure", "Exposure")):
        if checkpoint is not None:
            checkpoint()
        values = sorted({row[key] for row in frames})
        if len(values) > 1:
            warnings.append(f"Per-frame {key} varies: {values}; individual headers are used")
        log_value = log["log_fields"].get(log_key)
        if log_value is not None and key == "gain":
            try:
                agrees = len(values) == 1 and float(log_value) == values[0]
            except ValueError:
                agrees = False
            if not agrees:
                warnings.append(f"Log Gain={log_value!r} does not match every header; no gain override applied")
        if log_value is not None and key == "exposure":
            match = re.fullmatch(r"([\d.eE+-]+)\s+(Seconds?|Milliseconds?|Microseconds?)", log_value, re.I)
            if match:
                unit = match[2].lower()
                factor = 1e-3 if unit.startswith("milli") else 1e-6 if unit.startswith("micro") else 1.0
                logged = _number(match[1], "log Exposure", log["log_path"], positive=True) * factor
                if not all(math.isclose(value, logged, rel_tol=1e-9, abs_tol=1e-12) for value in values):
                    warnings.append(f"Log Exposure={log_value!r} disagrees with headers; individual EXPTIME used")
            else:
                warnings.append(f"Log Exposure={log_value!r} is not cross-checked; individual EXPTIME used")
    good = [row for row in frames if row["usable_time"]]
    manifest = dict(directory=str(directory), **log, frames=frames,
                    full_span_s=frames[-1]["time"] - frames[0]["time"],
                    usable_span_s=good[-1]["time"] - good[0]["time"],
                    cadence_s=cadence, warnings=warnings,
                    coordinates="zero-based native X right, Y down; TOP-DOWN",
                    time_basis="UTC FITS DATE-OBS + individual EXPTIME/2",
                    integrity="header metadata and size/mtime snapshots; no full-pixel hashes")
    manifest["metadata_frame_limit"] = max_frames
    if checkpoint is not None:
        checkpoint()
    _assert_log(manifest)
    if checkpoint is not None:
        checkpoint()
    return manifest


def _assert_log(manifest):
    path = Path(manifest["log_path"])
    before = _signature(path)
    expected = manifest["log_size_bytes"], manifest["log_mtime_ns"]
    try:
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError as exc:
        raise ValueError(f"Cannot reread capture log {path}: {exc}") from exc
    if before != expected or _signature(path) != before or digest != manifest["log_sha256"]:
        raise ValueError(f"{path}: completed capture log changed since manifest")


def _select_frames(manifest, samples_per_window, window_s, max_samples, *, dense=False):
    eligible = [row for row in manifest["frames"] if row["usable_time"]]
    if not eligible:
        raise ValueError(f"{manifest['directory']}: no usable timed frames")
    if dense and len(eligible) > max_samples:
        raise ValueError(f"{manifest['directory']}: dense selection requires ALL {len(eligible)} timing-eligible frames, exceeding max_samples={max_samples}; no pixels were read and no tail was discarded")
    origin = eligible[0]["time"]
    span = eligible[-1]["time"] - origin
    n_windows = max(1, math.ceil(span / window_s))
    groups = {}
    for row in eligible:
        index = min(int((row["time"] - origin) // window_s), n_windows - 1)
        groups.setdefault(index, []).append(row)
    selected, windows = [], []
    for window_index, rows in groups.items():
        if dense:
            chosen = rows
        else:
            count = min(samples_per_window, len(rows))
            times = [row["time"] for row in rows]
            picks = []
            for j in range(count):
                target = times[0] if count == 1 else times[0] + (times[-1] - times[0]) * j / (count - 1)
                low = picks[-1] + 1 if picks else 0
                high = len(rows) - (count - j)
                insertion = bisect.bisect_left(times, target, low, high + 1)
                candidates = {min(high, max(low, insertion)), min(high, max(low, insertion - 1))}
                picks.append(min(candidates, key=lambda i: (abs(times[i] - target), i)))
            chosen = [rows[i] for i in picks]
        selected.extend((row, window_index) for row in chosen)
        windows.append(dict(window_index=window_index, t_start_s=window_index * window_s,
                            t_end_s=(window_index + 1) * window_s, eligible_count=len(rows),
                            selected_frame_indices=[row["frame_index"] for row in chosen],
                            selected_span_s=chosen[-1]["time"] - chosen[0]["time"]))
    # Five time-spread points over the first <=1s establish a useful motion
    # baseline before the widely spaced uniform samples. Two adjacent camera
    # frames can be dominated by centroid jitter when extrapolated for seconds.
    # Initialization is explicit, retained and counted against the frame cap.
    initialization = []
    initialization_span = 0.0
    if not dense and len(selected) > 1:
        initialization_span = min(1.0, selected[1][0]["time"] - origin)
        times = [row["time"] for row in eligible]
        selected_indices = {row["frame_index"] for row, _ in selected}
        for j in range(5):
            target = origin + initialization_span * j / 4
            insertion = bisect.bisect_left(times, target)
            candidates = {min(len(times) - 1, insertion), max(0, insertion - 1)}
            nearest = min(candidates, key=lambda i: (abs(times[i] - target), i))
            row = eligible[nearest]
            if row["frame_index"] in selected_indices:
                continue
            index = min(int((row["time"] - origin) // window_s), n_windows - 1)
            selected.append((row, index))
            selected_indices.add(row["frame_index"])
            initialization.append(row["frame_index"])
            window = next(window for window in windows if window["window_index"] == index)
            window["selected_frame_indices"].append(row["frame_index"])
            window["selected_frame_indices"].sort()
        selected.sort(key=lambda item: item[0]["frame_index"])
    if len(selected) > max_samples:
        raise ValueError(f"{manifest['directory']}: {len(groups)} populated {window_s:g}s windows plus five-point early source-motion initialization require {len(selected)} sampled reads at samples_per_window={samples_per_window}, exceeding max_samples={max_samples}; increase the explicit cap or choose an explicitly coarser sampling configuration, no tail was discarded")
    method = ("dense: every timing-eligible frame, no tail truncation; final window includes terminal boundary" if dense else
              "uniform-in-UTC-time within each populated window, endpoints included, plus up to five time-spread initialization points over the first <=1s; final window includes terminal boundary")
    return selected, dict(method=method, dense=dense,
                         time_origin=origin, window_s=window_s,
                         samples_per_window=None if dense else samples_per_window, max_samples=max_samples,
                         eligible_frame_count=len(eligible), selected_frame_count=len(selected),
                         selected_frame_indices=[row["frame_index"] for row, _ in selected],
                         initialization_frame_indices=initialization,
                         initialization_span_s=initialization_span,
                         initialization_target_count=0 if dense else 5,
                         prediction_min_baseline_s=0.5,
                         excluded_time_frame_indices=[row["frame_index"] for row in manifest["frames"] if not row["usable_time"]],
                         window_count=n_windows, empty_window_count=n_windows - len(groups), windows=windows)


def select_frames(manifest: dict, settings: dict):
    """Shared metadata-only selection for capture, preflight and cache identity.

    Dense selection is complete or fails before opening any pixel map. In sampled
    mode every populated nominal window retains its requested representative
    coverage; budgets never silently truncate the final windows.
    """
    context = manifest.get("directory", "capture")
    dense = settings.get("dense", False)
    if not isinstance(dense, bool):
        raise ValueError(f"{context}: dense must be a boolean")
    per_window = _integer(settings.get("samples_per_window", 16), "samples_per_window", context, positive=True)
    if not dense and per_window < 2:
        raise ValueError(f"{context}: samples_per_window must be at least 2 to cover window endpoints")
    window_s = _number(settings.get("window_s", 30), "window_s", context, positive=True)
    max_samples = _integer(settings.get("max_samples", settings.get("max_frames", 128)),
                           "max_samples", context, positive=True)
    if "max_frames" in settings:
        max_samples = min(max_samples, _integer(settings["max_frames"], "max_frames", context, positive=True))
    selected, selection = _select_frames(manifest, per_window, window_s, max_samples, dense=dense)
    planned_bytes = sum(frame["size_bytes"] for frame, _ in selected)
    selection["selected_input_bytes"] = planned_bytes
    selection["input_byte_basis"] = "conservative complete selected source-file sizes; not measured physical disk I/O"
    if settings.get("max_input_mb") is not None:
        max_input_bytes = _number(settings["max_input_mb"], "max_input_mb", context, positive=True) * 1024 ** 2
        if planned_bytes > max_input_bytes:
            raise ValueError(f"{context}: complete selection requires {planned_bytes} logical source bytes, exceeding max_input_mb={settings['max_input_mb']}; no pixels were read")
    return selected, selection


def _scaled_patch(raw, x, y, radius, frame):
    x0, x1 = max(0, math.floor(x - radius)), min(frame["width"], math.ceil(x + radius) + 1)
    y0, y1 = max(0, math.floor(y - radius)), min(frame["height"], math.ceil(y + radius) + 1)
    if x1 <= x0 or y1 <= y0:
        return None, x0, y0
    patch = raw[y0:y1, x0:x1].astype(np.float64)
    patch *= frame["bscale"]
    patch += frame["bzero"]
    return patch, x0, y0


def _saturation_level(frame, log_fields):
    # FITS storage ceiling is always known. AstroDMx's ADC mapping can supply
    # the lower actual ceiling, unlike the historical helper's camera constant.
    stored_max = 32767
    match = re.search(r"(\d+)[- ]Bit ADC \(Mapped to (UPPER|LOWER)\)", log_fields.get("Bit Depth", ""), re.I)
    if match and frame["bzero"] == 32768 and frame["bscale"] == 1:
        bits = int(match[1])
        if 1 <= bits <= 16:
            unsigned_max = (2 ** bits - 1) * (2 ** (16 - bits) if match[2].upper() == "UPPER" else 1)
            stored_max = unsigned_max - 32768
    return stored_max * frame["bscale"] + frame["bzero"]


def _profile_width(row):
    """Tracked profile width: hypot of the moment fwhm axes, as association uses."""
    return math.hypot(row["fwhm_x"], row["fwhm_y"])


def _bloat_width(row):
    """Larger moment fwhm axis: the saturation-bloat scale used by the radius
    preflight and the fragment-merge radius. The hypot of both axes would
    double-count a two-axis bloat and demand radii beyond the validated ones."""
    return max(row["fwhm_x"], row["fwhm_y"])


def _merge_candidate_fragments(candidates, merge_radius):
    """Fold pieces of one stronger candidate profile into that candidate.

    Candidates are visited strongest aperture flux first; a candidate whose
    centre lies within ``merge_radius`` of an already-kept stronger candidate is
    a fragment of the same bloated/saturated profile, not an independent similar
    source. The kept candidate records every fragment for diagnostics; genuine
    separate stars beyond the radius remain independent candidates and still
    trigger the existing ambiguity guard.
    """
    order = sorted(range(len(candidates)), key=lambda index: (-candidates[index]["flux"], index))
    kept, fragments = [], []
    for index in order:
        candidate = candidates[index]
        parent, distance = None, None
        for other in kept:
            separation = math.hypot(candidate["x"] - other["x"], candidate["y"] - other["y"])
            if separation <= merge_radius:
                parent, distance = other, separation
                break
        if parent is None:
            kept.append(candidate)
            continue
        fragment = {key: value for key, value in candidate.items() if key != "merged_fragments"}
        fragment.update(merged_fragment=True, merged_into_xy=[parent["x"], parent["y"]],
                        merge_distance_px=distance, merge_radius_px=merge_radius,
                        reason="merged_fragment_of_stronger_candidate")
        parent.setdefault("merged_fragments", []).append(fragment)
        fragments.append(fragment)
    if fragments:
        retained = {id(candidate) for candidate in kept}
        candidates[:] = [candidate for candidate in candidates if id(candidate) in retained]
    return fragments


def _candidate_sources(raw, frame, prediction, radius, aperture, saturation_level, merge_radius=None):
    r_in, r_out = 1.375 * aperture, 1.875 * aperture
    patch, x0, y0 = _scaled_patch(raw, *prediction, radius + r_out + 4, frame)
    if patch is None:
        return [], [], "predicted_source_outside_frame"
    smooth = c.box_sum(patch, 5) / 25.0
    score = smooth - c.box_sum(patch, 61) / (61 * 61)
    yy, xx = np.ogrid[y0:y0 + patch.shape[0], x0:x0 + patch.shape[1]]
    distance2 = (xx - prediction[0]) ** 2 + (yy - prediction[1]) ** 2
    search = distance2 <= radius ** 2
    if not np.any(search):
        return [], [], "predicted_source_outside_frame"
    # Estimate the detection noise from surrounding background, not the
    # source/search core: a bright star can fill a small acquisition radius.
    background = score[distance2 > (radius + aperture) ** 2]
    if background.size < 50:
        return [], [], "insufficient_local_background_for_source_detection"
    if not np.all(np.isfinite(background)) or not np.all(np.isfinite(score[search])):
        raise ValueError("nonfinite local detection scores; unsupported scaled pixel range")
    baseline = float(np.median(background))
    score_noise = 1.4826 * float(np.median(np.abs(background - baseline)))
    threshold = baseline + max(6 * score_noise, np.finfo(np.float64).eps)
    score[~search] = -np.inf
    candidates, rejected = [], []
    separation = max(5.0, aperture / 2)
    exhausted = False
    for attempt in range(32):
        iy, ix = np.unravel_index(int(np.argmax(score)), score.shape)
        value = float(score[iy, ix])
        if not math.isfinite(value) or value <= threshold:
            break
        score[(xx - (ix + x0)) ** 2 + (yy - (iy + y0)) ** 2 <= separation ** 2] = -np.inf
        measured = c.measure(patch, float(iy), float(ix), r_ap=aperture, r_in=r_in, r_out=r_out)
        if measured is None:
            rejected.append(dict(x=float(ix + x0), y=float(iy + y0), reason="centroid_no_positive_flux"))
            continue
        measured = c.py(measured)
        if any(not math.isfinite(value) for value in measured.values()
               if isinstance(value, (int, float))):
            rejected.append(dict(x=float(ix + x0), y=float(iy + y0), reason="nonfinite_centroid_or_photometry"))
            continue
        measured["x"] += x0
        measured["y"] += y0
        if math.hypot(measured["x"] - prediction[0], measured["y"] - prediction[1]) > radius:
            rejected.append(dict(x=measured["x"], y=measured["y"], reason="centroid_outside_search_radius"))
            continue
        # Match the helper's initial-centre photometry cut for diagnostics.
        cut_radius = math.ceil(r_out) + 2
        cut_y0, cut_y1 = max(0, iy - cut_radius), min(patch.shape[0], iy + cut_radius + 1)
        cut_x0, cut_x1 = max(0, ix - cut_radius), min(patch.shape[1], ix + cut_radius + 1)
        cut = patch[cut_y0:cut_y1, cut_x0:cut_x1]
        cut_y, cut_x = np.ogrid[cut_y0:cut_y1, cut_x0:cut_x1]
        aperture_mask = ((cut_x + x0 - measured["x"]) ** 2
                         + (cut_y + y0 - measured["y"]) ** 2 <= aperture ** 2)
        measured["sat_count"] = int(np.count_nonzero(cut >= saturation_level))
        measured["signal_pixel_count"] = int(np.count_nonzero(
            (cut > measured["bg"] + 5 * measured["noise"]) & aperture_mask))
        source_peak = float(np.max(cut[aperture_mask])) if np.any(aperture_mask) else measured["bg"]
        measured["peak_flux_fraction"] = max(0, source_peak - measured["bg"]) / measured["flux"]
        measured["snr_aperture"] = measured["flux"] / (max(measured["noise"], np.finfo(float).eps) * math.sqrt(math.pi * aperture ** 2))
        measured["detection_score"] = value
        measured["saturation_level"] = saturation_level
        measured["near_edge"] = bool(measured["near_edge"] or
                                     min(measured["x"], measured["y"],
                                         frame["width"] - 1 - measured["x"],
                                         frame["height"] - 1 - measured["y"]) < r_out + 2)
        reason = ("source_near_frame_edge" if measured["near_edge"] else
                  "low_snr_or_cloud" if not measured["valid"] else
                  "not_resolved_star_signal" if measured["signal_pixel_count"] < 4 or measured["peak_flux_fraction"] > 0.5 else
                  "centroid_did_not_converge" if measured["final_step"] >= 0.01 else None)
        if reason:
            rejected.append({**measured, "reason": reason})
            continue
        candidates.append(measured)
    else:
        exhausted = True
    # A crowded/noisy patch must not be reduced to an arbitrary first 32 peaks.
    if exhausted and np.max(score) > threshold:
        return candidates, rejected, "candidate_limit_exceeded_or_crowded_field"
    # Coincident duplicates and (when a tracked width is supplied) fragments of
    # one bloated/saturated profile merge into the stronger candidate instead of
    # counting as separate similar sources; they remain in diagnostics.
    _merge_candidate_fragments(candidates, max(merge_radius or 0.0, max(2.0, aperture / 4)))
    return candidates, rejected, None


def _predict(history, time, max_pairs=32768):
    if len(history) < 3 or history[-1]["time"] - history[0]["time"] < 0.5:
        return history[-1]["x"], history[-1]["y"]
    start = max(0, len(history) - 8)
    if history[-1]["time"] - history[start]["time"] < .5:
        start = max(0, bisect.bisect_right(
            history, history[-1]["time"] - .5, key=lambda row: row["time"]) - 1)
    recent = history[start:]
    origin = recent[0]["time"]
    t = np.array([row["time"] - origin for row in recent], dtype=np.float64)
    from tracking_math import robust_line
    fit = robust_line(t, np.array([[row["x"], row["y"]] for row in recent], dtype=np.float64),
                      max_pairs=max_pairs)
    return tuple(intercept + slope * (time - origin)
                 for intercept, slope in zip(fit["intercepts"], fit["slopes"]))


def _choose_source(candidates, rejected, detection_error, prediction, history, aperture):
    if detection_error:
        return None, detection_error
    if not candidates:
        if rejected:
            nearest = min(rejected, key=lambda row: math.hypot(row["x"] - prediction[0], row["y"] - prediction[1]))
            return None, nearest["reason"]
        return None, "seed_source_absent_or_cloud" if not history else "predicted_source_absent_or_cloud"
    if history:
        flux = median(row["flux"] for row in history[-5:])
        width = median(_profile_width(row) for row in history[-5:])
        compatible = [row for row in candidates if 0.25 <= row["flux"] / flux <= 4
                      and 0.5 <= _profile_width(row) / max(width, 1e-12) <= 2]
        if not compatible:
            return None, "source_flux_or_profile_changed_possible_cloud_or_different_star"
        compatible = [row for row in compatible
                      if math.hypot(row["x"] - prediction[0], row["y"] - prediction[1]) <= aperture]
        if not compatible:
            return None, "source_motion_association_failed_possible_shift_or_different_star"
    else:
        compatible = candidates
    chosen = min(compatible, key=lambda row: math.hypot(row["x"] - prediction[0], row["y"] - prediction[1]))
    # An equally plausible source is not resolved by choosing the brightest.
    similar = [row for row in compatible if row is not chosen and 0.25 <= row["flux"] / chosen["flux"] <= 4]
    if similar:
        return None, "ambiguous_similar_source_candidates"
    # When a rejected source is where the target was predicted, a more distant
    # valid star must not replace it (notably cloud/edge/convergence failures).
    distance = math.hypot(chosen["x"] - prediction[0], chosen["y"] - prediction[1])
    if history and any(math.hypot(row["x"] - prediction[0], row["y"] - prediction[1]) + aperture / 4 < distance
                       for row in rejected):
        return None, "predicted_source_failed_quality_not_replaced_by_another_star"
    return chosen, None


def _source_seeds(run_config, frame, aperture, context):
    single = "seed_xy" in run_config
    if single == ("sources" in run_config):
        raise ValueError(f"{context}: supply exactly one seed_xy or a sources list, not both")
    if single:
        sources = [dict(id="primary", seed_xy=run_config["seed_xy"])]
    else:
        sources = run_config["sources"]
        if not isinstance(sources, list) or len(sources) < 2:
            raise ValueError(f"{context}: multi-source mode requires at least two explicitly seeded sources")
    seeds, identifiers = {}, set()
    for source in sources:
        if not isinstance(source, dict):
            raise ValueError(f"{context}: each source must contain id and seed_xy")
        source_id = source.get("id")
        if (not isinstance(source_id, str)
                or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", source_id) is None
                or source_id.casefold() in identifiers):
            raise ValueError(f"{context}: source ids must be unique safe strings, got {source_id!r}")
        identifiers.add(source_id.casefold())
        seed = source.get("seed_xy")
        if not isinstance(seed, (list, tuple)) or len(seed) != 2:
            raise ValueError(f"{context}/{source_id}: seed_xy=[x,y] is required on the first usable timed frame")
        seed = tuple(_number(value, "seed_xy", f"{context}/{source_id}") for value in seed)
        if not (0 <= seed[0] < frame["width"] and 0 <= seed[1] < frame["height"]):
            raise ValueError(f"{context}/{source_id}: seed_xy={seed} is outside {frame['path']}")
        for other_id, other_seed in seeds.items():
            distance = math.hypot(seed[0] - other_seed[0], seed[1] - other_seed[1])
            if distance <= 2 * aperture:
                raise ValueError(f"{context}: overlapping/duplicate seed regions for {other_id} and {source_id} ({distance:g}px <= 2*source_radius_px); use distinct non-overlapping source apertures")
        seeds[source_id] = seed
    return single, seeds


def _centroid_mode(settings, context):
    mode = str(settings.get("mode", "QUICK")).upper()
    method = settings.get("centroid_method", "moment" if mode == "QUICK" else "compare")
    if method not in {"moment", "compare", "psf"}:
        raise ValueError(f"{context}: centroid_method must be moment, compare or psf")
    if mode == "QUICK" and method != "moment":
        raise ValueError(f"{context}: QUICK uses the bounded moment method without SciPy; explicitly choose STANDARD or DEEP for PSF comparison")
    return method


def _moment_method(candidate, reason=None):
    if candidate is None:
        return dict(status="unavailable", reason=reason or "no_associated_moment_centroid",
                    method="check_oct09.measure iterative positive-flux moment",
                    x=None, y=None, centroid_covariance=None)
    return {**candidate, "status": "unavailable" if reason else "available",
            "reason": reason or "", "method": "check_oct09.measure iterative positive-flux moment",
            "centroid_covariance": None,
            "limitations": ["positive-flux aperture centre; saturation/blends/background can bias it",
                            "profile widths are not centroid uncertainty or optical resolution"]}


def _same_psf(first, second):
    """Require stable independently adequate fits, not nearby detection peaks."""
    distance = math.hypot(first["x"] - second["x"], first["y"] - second["y"])
    variance = sum(max(np.linalg.eigvalsh(item["centroid_covariance"]))
                   for item in (first, second) if item.get("centroid_covariance") is not None)
    tolerance = max(.35, min(1., 3 * math.sqrt(variance)))
    shape_difference = max(abs(math.log(first[key] / second[key]))
                           for key in ("sigma_x_px", "sigma_y_px", "amplitude"))
    return (distance <= tolerance and shape_difference < .15
            and abs(first["profile_correlation"] - second["profile_correlation"]) < .1), dict(
                centre_distance_px=distance, centre_tolerance_px=tolerance,
                maximum_log_shape_difference=shape_difference,
                log_shape_agreement_limit=.15, profile_correlation_agreement_limit=.1,
                shared_pixels_are_not_independent_trials=True,
                basis="independent unsaturated-wing fits converge to the same adequate single profile; not peak-distance suppression")


def _measure_methods(raw, frame, prediction, search_radius, aperture, saturation_level,
                     candidates, rejected, detection_error, history, method, checkpoint):
    moment, moment_reason = _choose_source(
        candidates, rejected, detection_error, prediction, history, aperture)
    # Fragments merged into a stronger candidate stay visible as diagnostics
    # but are not independent candidates for either method (their reason keeps
    # them out of PSF fitting and ambiguity checks).
    fragments = [fragment for candidate in candidates
                 for fragment in candidate.get("merged_fragments", [])]
    moments = [dict(item) for item in candidates + rejected + fragments]
    methods = dict(moment=_moment_method(moment, moment_reason),
                   psf=dict(status="not_requested", reason="moment-only measurement",
                            method=PSF_VERSION, x=None, y=None, centroid_covariance=None))
    diagnostics = [{**item, "moment": _moment_method(item, item.get("reason")),
                    "detection_accepted": index < len(candidates)}
                   for index, item in enumerate(moments)]
    if method == "moment":
        return moment, moment_reason, methods, diagnostics
    if detection_error:
        methods["psf"] = dict(status="unavailable", reason=detection_error, method=PSF_VERSION,
                              x=None, y=None, centroid_covariance=None)
        return moment if method == "compare" else None, moment_reason or detection_error, methods, diagnostics
    groups = []
    psf_rejected = []
    for diagnostic in diagnostics:
        original = diagnostic["moment"]
        original_reason = original["reason"]
        if original_reason and original_reason != "centroid_did_not_converge":
            diagnostic["psf"] = dict(status="unavailable", reason=f"original_candidate_quality:{original_reason}",
                                      method=PSF_VERSION, x=None, y=None, centroid_covariance=None)
            # A merged fragment belongs to its stronger parent; it is not an
            # independent failed source and must not veto the parent's proposal.
            if not original.get("merged_fragment"):
                psf_rejected.append(original)
            continue
        if checkpoint is not None:
            checkpoint()
        patch, x0, y0 = _scaled_patch(raw, original["x"], original["y"], 1.875 * aperture + 4, frame)
        if patch is None:
            psf = dict(status="unavailable", reason="candidate_outside_frame", method=PSF_VERSION,
                       x=None, y=None, centroid_covariance=None)
        else:
            psf = fit_psf(patch, (original["x"], original["y"]), origin_xy=(x0, y0),
                          aperture_radius=aperture, saturation_level=saturation_level,
                          checkpoint=checkpoint)
        diagnostic["psf"] = psf
        if psf["status"] != "available":
            psf_rejected.append({**original, "reason": f"psf_unavailable:{psf['reason']}"})
            continue
        if math.hypot(psf["x"] - prediction[0], psf["y"] - prediction[1]) > search_radius:
            diagnostic["psf_association_reason"] = "fitted_centre_outside_identity_search_radius"
            psf_rejected.append({**original, "reason": diagnostic["psf_association_reason"]})
            continue
        matched = None
        for group in groups:
            same, evidence = _same_psf(group["psf"], psf)
            if same:
                matched = group
                group["convergence_evidence"].append(evidence)
                break
        if matched is None:
            groups.append(dict(psf=psf, originals=[original], diagnostics=[diagnostic],
                               convergence_evidence=[]))
        else:
            matched["originals"].append(original)
            matched["diagnostics"].append(diagnostic)
    proposals = []
    for group in groups:
        representative = group["originals"][0]
        proposal = {**representative, "x": group["psf"]["x"], "y": group["psf"]["y"],
                    "psf_group": group}
        proposals.append(proposal)
    if moment is not None:
        # A different method is not a new source acquisition. Even on the first
        # frame, failure of the seeded moment identity's PSF cannot authorize
        # choosing another (possibly much brighter) star from the search region.
        anchor_xy = (moment["x"], moment["y"])
        anchored = [proposal for proposal in proposals
                    if any((original["x"], original["y"]) == anchor_xy
                           for original in proposal["psf_group"]["originals"])]
        if anchored:
            psf_choice, psf_reason = _choose_source(
                anchored, psf_rejected, None, prediction, history, aperture)
        else:
            psf_choice = None
            psf_reason = "chosen_moment_identity_psf_unavailable_no_source_substitution"
            chosen_psf = next((diagnostic.get("psf", {}) for diagnostic in diagnostics
                               if (diagnostic["moment"]["x"], diagnostic["moment"]["y"]) == anchor_xy), {})
            if chosen_psf.get("reason"):
                psf_reason = f"{psf_reason}:{chosen_psf['reason']}"
    else:
        psf_choice, psf_reason = _choose_source(
            proposals, psf_rejected, None, prediction, history, aperture)
    if psf_choice is not None and moment_reason == "ambiguous_similar_source_candidates":
        group_centres = {(item["x"], item["y"]) for item in psf_choice["psf_group"]["originals"]}
        unresolved = [item for item in candidates
                      if .25 <= item["flux"] / psf_choice["flux"] <= 4
                      and (not history or math.hypot(item["x"] - prediction[0], item["y"] - prediction[1]) <= aperture)
                      and (item["x"], item["y"]) not in group_centres]
        if unresolved:
            psf_choice = None
            psf_reason = "ambiguous_candidate_psf_evidence_incomplete_or_inconsistent"
    if psf_choice is not None:
        group = psf_choice["psf_group"]
        methods["psf"] = {**group["psf"],
                          "association": dict(original_candidate_count=len(group["originals"]),
                              original_centroids=[[item["x"], item["y"]] for item in group["originals"]],
                              convergence_evidence=group["convergence_evidence"],
                              identity_anchor=("chosen_original_moment" if moment is not None else
                                               "convergent_original_candidates" if len(group["originals"]) > 1
                                               else "unique_seed_local_candidate"),
                              source_identity_basis="same seed/history photometry and motion-association guards; independently adequate wing-fit evidence")}
        if moment is None and len(group["originals"]) == 1:
            methods["moment"] = _moment_method(group["originals"][0],
                                               group["originals"][0].get("reason") or moment_reason)
        elif moment is None and len(group["originals"]) > 1:
            methods["moment"].update(reason="ambiguous_original_centroids_for_one_supported_psf_profile",
                                      original_candidates=group["originals"])
        comparison_only = {"psf_group", "status", "method", "reason", "limitations", "centroid_covariance"}
        chosen = {key: value for key, value in psf_choice.items() if key not in comparison_only}
    else:
        # Keep every unsuccessful candidate fit and its numerical solution.
        methods["psf"] = dict(status="unavailable", reason=psf_reason or "no_adequate_associated_psf",
                              method=PSF_VERSION, x=None, y=None, centroid_covariance=None,
                              candidate_fit_count=sum("psf" in item for item in diagnostics))
        chosen = None
    if method == "compare":
        return moment, moment_reason, methods, diagnostics
    return chosen, (None if chosen is not None else f"requested_psf_unavailable:{methods['psf']['reason']}"), methods, diagnostics


def _attach_method_evidence(row, methods, diagnostics, method, disagreement_px):
    row["methods"] = methods
    row["primary_method"] = "psf" if method == "psf" else "moment"
    row["centroid_method_requested"] = method
    row["candidate_diagnostics"] = diagnostics
    row["original_centroids"] = [
        dict(x=item["moment"]["x"], y=item["moment"]["y"],
             status=item["moment"]["status"], reason=item["moment"]["reason"])
        for item in diagnostics]
    psf, moment = methods["psf"], methods["moment"]
    associated = set()
    for original in [moment] + moment.get("original_candidates", []):
        if original.get("x") is not None and original.get("y") is not None:
            associated.add((original["x"], original["y"]))
    associated.update(tuple(xy) for xy in psf.get("association", {}).get("original_centroids", []))
    prediction, radius = row.get("predicted_xy"), row.get("identity_radius_px")
    relevant = []
    for diagnostic in diagnostics:
        original = diagnostic["moment"]
        xy = (original["x"], original["y"])
        # A successful association scopes evidence to that identity/group.
        # With no association, retain genuinely local competing/failing sources,
        # not every independent star inside the wider prediction search radius.
        local_unresolved = (not associated and prediction is not None and radius is not None
                            and math.hypot(xy[0] - prediction[0], xy[1] - prediction[1]) <= radius)
        diagnostic["decision_relevant"] = xy in associated or local_unresolved
        if diagnostic["decision_relevant"]:
            relevant.append(diagnostic)
    row["associated_candidate_count"] = len(relevant)
    flags = []
    reason = row.get("exclusion_reason", "")
    if not row["usable"] and any(word in reason for word in ("absent", "lost", "ambiguous", "association", "different_star")):
        flags.append("source_loss_or_unresolved_identity")
    if any(item["moment"].get("sat_count", 0) for item in relevant):
        flags.append("saturated_moment_possible_bias")
    flags.extend(psf.get("flags", []))
    for diagnostic in relevant:
        flags.extend(diagnostic.get("psf", {}).get("flags", []))
    if sum(item["detection_accepted"] for item in relevant) > 1:
        flags.append("multiple_source_candidates_or_blend")
    if psf["status"] == "unavailable" and method != "moment":
        flags.append("psf_fit_unavailable")
    delta = None
    disagreement = False
    if (moment.get("x") is not None and moment.get("y") is not None
            and psf["status"] == "available"):
        delta = [psf["x"] - moment["x"], psf["y"] - moment["y"]]
        disagreement = math.hypot(*delta) > disagreement_px
    if moment.get("original_candidates") and psf["status"] == "available":
        disagreement = True
        flags.append("original_moment_candidates_disagree")
    if disagreement:
        flags.append("centroid_method_disagreement")
    row.update(method_delta_xy=delta, method_disagreement=disagreement,
               method_disagreement_threshold_px=disagreement_px,
               measurement_flags=list(dict.fromkeys(flags)),
               centroid_covariance_credible=False,
               profile_width_interpretation="moment diagnostic, not optical resolution or centroid uncertainty")
    if (row["usable"] and method == "psf" and psf["status"] == "available"
            and psf.get("covariance_status") == "available"):
        row.update(centroid_covariance=psf["centroid_covariance"], centroid_covariance_credible=True,
                   centroid_covariance_source=f"{PSF_VERSION} local Jacobian + full nuisance marginalization + residual inflation",
                   centroid_covariance_assumptions=psf["covariance_assumptions"])


def _aperture_sensitivity(raw, frame, x, y, aperture, saturation_level):
    """Moment centroids of one chosen source at 0.75x/1.25x the source aperture.

    Computed on the already-mapped raw frame from the chosen position; the
    primary centroid is never modified. Aperture-dependent displacement is
    saturation/blend sensitivity evidence, not a new identity or a correction.
    Each entry is valid exactly when a finite centroid was obtained; a failed
    variant keeps valid=False with an explicit reason. sat_count counts raw
    pixels at the storage ceiling inside that variant's aperture.
    """
    positions = []
    for factor in (0.75, 1.25):
        radius = factor * aperture
        r_in, r_out = 1.375 * radius, 1.875 * radius
        entry = dict(factor=factor, radius_px=radius, x=None, y=None, valid=False, sat_count=None)
        try:
            patch, x0, y0 = _scaled_patch(raw, x, y, r_out + 4, frame)
            if patch is None:
                entry["reason"] = "chosen_source_outside_frame"
            else:
                measured = c.measure(patch, y - y0, x - x0, r_ap=radius, r_in=r_in, r_out=r_out)
                if measured is None:
                    entry["reason"] = "centroid_no_positive_flux"
                else:
                    measured = c.py(measured)
                    if not all(math.isfinite(measured[key]) for key in ("x", "y")):
                        entry["reason"] = "nonfinite_centroid"
                    else:
                        measured["x"] += x0
                        measured["y"] += y0
                        cut_radius = math.ceil(r_out) + 2
                        cut_y0, cut_y1 = max(0, math.floor(y - y0) - cut_radius), min(patch.shape[0], math.ceil(y - y0) + cut_radius + 1)
                        cut_x0, cut_x1 = max(0, math.floor(x - x0) - cut_radius), min(patch.shape[1], math.ceil(x - x0) + cut_radius + 1)
                        cut = patch[cut_y0:cut_y1, cut_x0:cut_x1]
                        cut_y, cut_x = np.ogrid[cut_y0:cut_y1, cut_x0:cut_x1]
                        inside = ((cut_x + x0 - measured["x"]) ** 2
                                  + (cut_y + y0 - measured["y"]) ** 2 <= radius ** 2)
                        entry.update(x=measured["x"], y=measured["y"], valid=True,
                                     sat_count=int(np.count_nonzero(cut[inside] >= saturation_level)))
        except (OSError, ValueError, OverflowError) as exc:
            entry["reason"] = f"{type(exc).__name__}: {exc}"
        positions.append(entry)
    return dict(factors=[0.75, 1.25], positions=positions)


def _radius_preflight(raw, frame, seeds, aperture, saturation_level, context, checkpoint=None):
    """Fail fast when source_radius_px cannot contain a saturated seed profile.

    Runs on the first selected frame's already-open pixel map, before any row is
    measured and before any further frame is read. The width that sizes the
    radius is measured in the fixed RADIUS_PREFLIGHT_REFERENCE_APERTURE (40px),
    independent of the configured source_radius_px, because a saturated
    profile's moment width grows with the aperture it is measured in (B_off
    18.0px@40 -> 48.1@80 -> 65.6@97): a profile clipping at least
    RADIUS_PREFLIGHT_MIN_SATURATED_PIXELS (20) pixels there requires
    source_radius_px >= RADIUS_PREFLIGHT_WIDTH_FACTOR (2.5) times its larger
    moment fwhm axis in that reference aperture. The requirement depends only
    on the frame, so the decision is monotone in radius, the suggested radius
    is exactly that requirement and always passes, and the cloud-faded B_off
    speck (13 clipped pixels, ~2% of its signal pixels) cannot block while
    every profile with recorded split/ambiguity evidence (24-636 clipped
    pixels at 40px) is guarded. 2026-10-12 validation: acting on the
    suggestions (42-70px) and the validated 80px configuration pass every
    reviewed October 5-11 run. Returns per-source seed-frame widths/fluxes
    measured in the configured aperture for the first-frame fragment radius
    and identity re-verification; a source with no measurable reference profile
    is recorded but not judged here (its explicit failure row is the
    measurement evidence).
    """
    profiles = {}
    reference = RADIUS_PREFLIGHT_REFERENCE_APERTURE

    def nearest_row(radius):
        candidates, rejected, detection_error = _candidate_sources(
            raw, frame, seed, radius, radius, saturation_level)
        pool = candidates or [
            row for row in rejected
            if all(isinstance(row.get(key), (int, float)) and math.isfinite(row[key])
                   for key in ("x", "y", "fwhm_x", "fwhm_y"))]
        if not pool:
            return None, detection_error
        return min(pool, key=lambda row: math.hypot(row["x"] - seed[0], row["y"] - seed[1])), detection_error

    for source_id, seed in seeds.items():
        if checkpoint is not None:
            checkpoint()
        configured, configured_error = nearest_row(aperture)
        if aperture == reference:
            # The configured radius already is the pinned reference radius;
            # the two measurements are identical, not an approximation.
            pinned, pinned_error = configured, configured_error
        else:
            pinned, pinned_error = nearest_row(reference)
        reference_width = _bloat_width(pinned) if pinned is not None else None
        reference_sat_count = int(pinned.get("sat_count", 0)) if pinned is not None else None
        required = RADIUS_PREFLIGHT_WIDTH_FACTOR * reference_width if reference_width is not None else None
        if configured is None:
            profiles[source_id] = dict(status="seed_frame_profile_unavailable",
                                       detection_error=configured_error, width_px=None,
                                       sat_count=None, flux=None, frame_index=frame["frame_index"],
                                       reference_aperture_px=reference,
                                       reference_status="ok" if pinned is not None else "unavailable",
                                       reference_detection_error=pinned_error,
                                       reference_width_px=reference_width,
                                       reference_sat_count=reference_sat_count,
                                       required_radius_px=None if required is None else math.ceil(required))
        else:
            profiles[source_id] = dict(status="ok", width_px=_bloat_width(configured),
                                       sat_count=int(configured.get("sat_count", 0)),
                                       flux=configured["flux"], x=configured["x"], y=configured["y"],
                                       frame_index=frame["frame_index"],
                                       reference_aperture_px=reference,
                                       reference_status="ok" if pinned is not None else "unavailable",
                                       reference_detection_error=pinned_error,
                                       reference_width_px=reference_width,
                                       reference_sat_count=reference_sat_count,
                                       required_radius_px=None if required is None else math.ceil(required))
        if (required is not None and reference_sat_count >= RADIUS_PREFLIGHT_MIN_SATURATED_PIXELS
                and required > aperture):
            suggested = math.ceil(required)
            raise RadiusPreflightError(
                f"{context}/{source_id}: seed-frame profile measured in the fixed "
                f"{reference:g}px reference aperture has FWHM={reference_width:.2f}px with "
                f"{reference_sat_count} pixels at the storage ceiling and requires "
                f"source_radius_px>={suggested}px ({RADIUS_PREFLIGHT_WIDTH_FACTOR:g}x the "
                f"reference-aperture width, independent of the configured radius); configured "
                f"source_radius_px={aperture:g} would split it into ambiguous fragments; "
                f"suggested source_radius_px={suggested}")
    return profiles


def measure_capture(manifest: dict, run_config: dict, settings: dict, progress=None, checkpoint=None) -> dict:
    """Stream selected frames with independent seed-locked sources and methods.

    Supply seed_xy for single-source mode, or sources=[{id, seed_xy}, ...] for
    multi-source mode. Seeds refer to the first usable timed frame. Shared
    source_radius_px (default 40) is both the maximum acquisition offset and
    photometry aperture; annuli scale the existing 40/55/75 configuration.
    search_radius_px (default 160) bounds local searches around each source's
    recent Theil-Sen prediction. Lost sources never automatically relock.
    Up to five initialization targets span the first min(1s, uniform interval);
    extra frames are retained and count toward the cap. Prediction uses the
    last position until at least three measurements span 0.5s, then a recent
    robust slope. This learns fast OFF motion without a wide-radius relock.
    A position inconsistent with the prediction by more than source_radius_px
    is identity-unresolved; broad search radius alone is not identity proof.

    The first selected frame is measured per seeded source, before any further
    frame is read, as a radius preflight: a seed-frame profile clipping at least
    RADIUS_PREFLIGHT_MIN_SATURATED_PIXELS (20) pixels is measured in the fixed
    RADIUS_PREFLIGHT_REFERENCE_APERTURE (40px), never in the configured radius
    it is sizing, and requires source_radius_px >= RADIUS_PREFLIGHT_WIDTH_FACTOR
    (2.5) times its larger moment fwhm axis there, else ValueError names the
    run/source, the pinned FWHM, the clipped-pixel extent and a suggested
    radius. The pinned requirement is a property of the frame: the decision is
    monotone in radius, the suggestion is exact and acting on it passes, and the
    cloud-faded B_off speck (13 clipped pixels) cannot block. 2026-10-12
    validation: suggestions for the previously splitting seeds are 42-70px and
    80px passes every reviewed October 5-11 run. No radius is ever chosen
    automatically, and metadata-only inspection does not run this path.

    Candidates whose centres lie within 1.5x the tracked width (larger fwhm
    axis; recent five-row median, seed-frame width before history) of a
    stronger candidate are fragments of one bloated/saturated profile: they
    merge into the stronger candidate and stay recorded in candidate diagnostics
    rather than competing as similar sources. Genuine separate stars beyond that
    distance still trigger the existing ambiguity guard. An isolated ambiguous
    frame excludes only that frame (reason retained); the next two selected
    frames must each be unambiguous, within aperture/4 of the prediction
    (history excludes the ambiguous frame) and within [0.8, 1.25]x the recent
    history-median flux. If both pass, identity continues and those rows are
    usable; any failure or another ambiguity during verification is permanent
    loss exactly as before. Rows and warnings record identity_continuity
    evidence.

    Every usable row also carries aperture_sensitivity: moment centroids of the
    chosen position at 0.75x and 1.25x the source aperture, computed on the
    same already-mapped frame. These are saturation/blend sensitivity evidence,
    not a correction; the primary centroid is never changed and unusable rows
    carry None.

    Each selected FITS pixel map is opened once, regardless of source count;
    max_samples limits frames, not stars. All selected rows, including failures,
    are retained per source. Overlapping seeds fail configuration; coincident
    or overlapping measured apertures invalidate both identities. Previews are
    at most three small in-memory crops per source, never output files.

    ``dense=True`` retains every timing-eligible frame or raises before pixel
    reads; ``select_frames`` is the same preflight used by cache/budget consumers.
    ``centroid_method`` is moment (QUICK default), compare (other-mode default,
    moment primary), or explicitly psf (no moment fallback). Full original
    centroids and every candidate fit remain in each row, including failures.
    A progress event follows each completed selected frame; checkpoint() is
    called before reads, inside PSF fitting, and after progress so cancellation
    never fabricates a completed frame. Callbacks are optional in the base API.
    """
    context = run_config.get("id", manifest.get("directory", "capture"))
    method = _centroid_mode(settings, context)
    disagreement_px = _number(settings.get("centroid_disagreement_px", 1),
                              "centroid_disagreement_px", context, positive=True)
    max_fit_pairs = _integer(settings.get("max_fit_pairs", 32768), "max_fit_pairs", context, positive=True)
    if max_fit_pairs < 2:
        raise ValueError(f"{context}: max_fit_pairs must be at least 2 for the bounded robust predictor")
    aperture = _number(run_config.get("source_radius_px", 40), "source_radius_px", context, positive=True)
    search_radius = _number(run_config.get("search_radius_px", 160), "search_radius_px", context, positive=True)
    selected, selection = select_frames(manifest, settings)
    single, seeds = _source_seeds(run_config, selected[0][0], aperture, context)
    if checkpoint is not None:
        checkpoint()
    _assert_log(manifest)
    seed_profiles = {}
    warnings = list(manifest.get("warnings", []))
    if selection["empty_window_count"]:
        warnings.append(f"{selection['empty_window_count']} nominal windows contain no eligible frames; their motion is unobserved")
    source_samples = {source_id: [] for source_id in seeds}
    histories = {source_id: [] for source_id in seeds}
    lost = set()
    verification = {}
    previews = []
    preview_counts = {source_id: 0 for source_id in seeds}
    input_bytes = 0
    preview_indices = {0, len(selected) // 2, len(selected) - 1}
    for selected_index, (frame, window_index) in enumerate(selected):
        if checkpoint is not None:
            checkpoint()
        path = Path(frame["path"])
        _assert_signature(path, frame)
        current = _header(path, checkpoint=checkpoint)
        if any(current[key] != value for key, value in frame.items()
               if key in current and key not in {"usable_time", "exclusion_reason"}):
            raise ValueError(f"{path}: header metadata changed since manifest")
        rows = {}
        sensitivity = {}
        for source_id, seed in seeds.items():
            history = histories[source_id]
            prediction = _predict(history, frame["time"], max_fit_pairs) if history else seed
            rows[source_id] = dict(path=frame["path"], time=frame["time"], date_obs=frame["date_obs"],
                                   t_rel_s=frame["time"] - selection["time_origin"], exposure=frame["exposure"],
                                   gain=frame["gain"], frame_index=frame["frame_index"], selected_index=selected_index,
                                   window_index=window_index, usable_time=frame["usable_time"], usable=False,
                                   exclusion_reason="", x=None, y=None, flux=None, noise=None, sat_count=None,
                                   read_pixels=False, predicted_xy=list(prediction),
                                   search_radius_px=search_radius if history else aperture,
                                   identity_radius_px=aperture, aperture_sensitivity=None)
            rows[source_id]["sampling_role"] = (
                "dense" if selection["dense"] else
                "tracking_initialization" if frame["frame_index"] in selection["initialization_frame_indices"]
                else "uniform_window")
            if not single:
                rows[source_id]["source_id"] = source_id
            if source_id in lost:
                rows[source_id]["exclusion_reason"] = "source_identity_lost_after_prior_failure_no_automatic_reacquisition"
            _attach_method_evidence(rows[source_id],
                dict(moment=_moment_method(None, rows[source_id]["exclusion_reason"] or "not_yet_measured"),
                     psf=dict(status="not_requested" if method == "moment" else "unavailable",
                              reason=rows[source_id]["exclusion_reason"] or "not_yet_measured",
                              method=PSF_VERSION, x=None, y=None, centroid_covariance=None)),
                [], method, disagreement_px)
        raw = None
        try:
            if len(lost) < len(seeds):
                if checkpoint is not None:
                    checkpoint()
                raw = np.memmap(path, dtype=">i2", mode="r", offset=frame["header_bytes"],
                                shape=(frame["height"], frame["width"]))
                saturation_level = _saturation_level(frame, manifest["log_fields"])
                if selected_index == 0:
                    # Radius preflight on the first selected frame's open map:
                    # a saturated seed profile must fit inside source_radius_px,
                    # sized from the fixed reference aperture, or the run fails
                    # before any row is measured or further read.
                    seed_profiles = _radius_preflight(raw, frame, seeds, aperture,
                                                      saturation_level, context, checkpoint=checkpoint)
                for source_id, row in rows.items():
                    if source_id in lost:
                        continue
                    row["read_pixels"] = True
                    prediction = row["predicted_xy"]
                    history = histories[source_id]
                    # The tracked saturation-bloat width sets the fragment-merge
                    # radius: recent five-row median, or the seed-frame width
                    # before any history exists. The aperture/4 floor keeps
                    # coincident duplicates merged as the previous dedup did.
                    width = (median(_bloat_width(item) for item in history[-5:]) if history
                             else (seed_profiles.get(source_id) or {}).get("width_px"))
                    candidates, rejected, detection_error = _candidate_sources(
                        raw, frame, prediction, row["search_radius_px"], aperture, saturation_level,
                        merge_radius=FRAGMENT_MERGE_FWHM_FACTOR * width if width else None)
                    chosen, reason, methods, diagnostics = _measure_methods(
                        raw, frame, prediction, row["search_radius_px"], aperture, saturation_level,
                        candidates, rejected, detection_error, history, method, checkpoint)
                    row["candidate_count"] = len(candidates)
                    if chosen is not None:
                        row.update(chosen)
                        row.update(usable=True, exclusion_reason="",
                                   prediction_offset_px=math.hypot(chosen["x"] - prediction[0], chosen["y"] - prediction[1]))
                        sensitivity[source_id] = _aperture_sensitivity(
                            raw, frame, row["x"], row["y"], aperture, saturation_level)
                    else:
                        row["exclusion_reason"] = reason
                    _attach_method_evidence(row, methods, diagnostics, method, disagreement_px)
                    if row["method_disagreement"]:
                        warnings.append(f"{source_id}, selected frame {selected_index}: centroid methods disagree; original positions retained, chosen primary={row['primary_method']}")
                proposed = [(source_id, row) for source_id, row in rows.items() if row["usable"]]
                # Validate all proposals before advancing any source history.
                collisions = {}
                for i, (source_id, row) in enumerate(proposed):
                    for other_id, other in proposed[i + 1:]:
                        if math.hypot(row["x"] - other["x"], row["y"] - other["y"]) <= 2 * aperture:
                            collisions.setdefault(source_id, []).append(other_id)
                            collisions.setdefault(other_id, []).append(source_id)
                for source_id, others in collisions.items():
                    rows[source_id].update(
                        usable=False, centroid_covariance_credible=False,
                        exclusion_reason=f"source_identity_collision_or_overlapping_apertures_with:{','.join(others)}")
                for source_id, row in rows.items():
                    if source_id in lost:
                        continue
                    history = histories[source_id]
                    state = verification.get(source_id)
                    lost_now = False
                    if state is not None and not row["usable"]:
                        # Any failure while re-verifying is permanent loss, as
                        # for every non-ambiguity failure reason.
                        verification.pop(source_id)
                        lost_now = True
                        row["identity_continuity"] = dict(
                            state="verification_failed", verified_frames=state["verified_frames"],
                            required_frames=IDENTITY_VERIFICATION_FRAMES, reason=row["exclusion_reason"],
                            reference_flux=state["reference_flux"], reference_basis=state["reference_basis"],
                            basis="a failure in a re-verification frame after an isolated ambiguity is permanent identity loss")
                        warnings.append(f"{source_id}, selected frame {selected_index} ({path.name}): identity verification failed ({row['exclusion_reason']}); source is lost permanently rather than switching stars")
                    elif state is not None:
                        offset = row["prediction_offset_px"]
                        reference = state["reference_flux"]
                        ratio = None if not reference else row["flux"] / reference
                        failure = None
                        if offset > aperture / 4:
                            failure = f"prediction_offset_px={offset:.3f} exceeds aperture/4={aperture / 4:g}"
                        elif ratio is not None and not (IDENTITY_VERIFICATION_FLUX_BAND[0] <= ratio
                                                        <= IDENTITY_VERIFICATION_FLUX_BAND[1]):
                            failure = (f"flux_ratio={ratio:.3f} outside "
                                       f"[{IDENTITY_VERIFICATION_FLUX_BAND[0]:g},{IDENTITY_VERIFICATION_FLUX_BAND[1]:g}] "
                                       "of the recent history median")
                        if failure is not None:
                            verification.pop(source_id)
                            lost_now = True
                            row.update(usable=False, centroid_covariance_credible=False,
                                       exclusion_reason=f"identity_verification_failed_after_ambiguous_frame:{failure}")
                            row["identity_continuity"] = dict(
                                state="verification_failed", verified_frames=state["verified_frames"],
                                required_frames=IDENTITY_VERIFICATION_FRAMES, reason=failure,
                                reference_flux=reference, reference_basis=state["reference_basis"],
                                basis="a re-verification frame outside the identity bounds after an isolated ambiguity is permanent identity loss")
                            warnings.append(f"{source_id}, selected frame {selected_index} ({path.name}): identity verification failed after the isolated ambiguous frame ({failure}); source is lost permanently rather than switching stars")
                        else:
                            state["verified_frames"] += 1
                            row["identity_continuity"] = dict(
                                state="verified_frame", verified_frames=state["verified_frames"],
                                required_frames=IDENTITY_VERIFICATION_FRAMES, prediction_offset_px=offset,
                                flux_ratio=ratio, reference_flux=reference, reference_basis=state["reference_basis"],
                                basis="unambiguous candidate within aperture/4 of the prediction (excluding the ambiguous frame) and within the history-median flux band")
                            if state["verified_frames"] >= IDENTITY_VERIFICATION_FRAMES:
                                verification.pop(source_id)
                                warnings.append(f"{source_id}: identity continuity verified after the isolated ambiguous frame at selected index {state['started_index']}; tracking continues with that frame excluded")
                    if not lost_now:
                        if row["usable"]:
                            if len(history) >= 2 and row["prediction_offset_px"] > max(3.0, aperture / 4):
                                row["local_shift_flag"] = True
                                warnings.append(f"{source_id}, selected frame {selected_index}: unique locally compatible source is {row['prediction_offset_px']:.2f}px from prediction; possible camera/platform shift, not a steady-motion claim")
                            history.append(row)
                        elif state is None and row["exclusion_reason"] == "ambiguous_similar_source_candidates":
                            # An isolated ambiguity excludes only this frame.
                            # Prediction for the re-verification frames comes
                            # from history, which excludes this frame.
                            reference = (median(item["flux"] for item in history[-5:]) if history
                                         else (seed_profiles.get(source_id) or {}).get("flux"))
                            reference_basis = ("recent_history_median" if history
                                               else "seed_frame_measurement" if reference else None)
                            verification[source_id] = dict(verified_frames=0, reference_flux=reference,
                                                           reference_basis=reference_basis,
                                                           started_index=selected_index,
                                                           started_frame_index=frame["frame_index"])
                            row["identity_continuity"] = dict(
                                state="verification_started", reason=row["exclusion_reason"],
                                required_frames=IDENTITY_VERIFICATION_FRAMES, reference_flux=reference,
                                reference_basis=reference_basis, offset_limit_px=aperture / 4,
                                flux_band=list(IDENTITY_VERIFICATION_FLUX_BAND),
                                basis="an isolated ambiguity excludes only this frame; the next selected frames must re-verify identity or the source is lost permanently")
                            warnings.append(f"{source_id}, selected frame {selected_index} ({path.name}): isolated ambiguous candidate; frame excluded, identity requires the next {IDENTITY_VERIFICATION_FRAMES} selected frames unambiguous within {aperture / 4:g}px of prediction and flux within [{IDENTITY_VERIFICATION_FLUX_BAND[0]:g},{IDENTITY_VERIFICATION_FLUX_BAND[1]:g}]x the recent history median")
                        else:
                            lost_now = True
                            warnings.append(f"{source_id}, selected frame {selected_index} ({path.name}): {row['exclusion_reason']}; subsequent rows for this source remain unusable rather than switching stars")
                    if lost_now:
                        lost.add(source_id)
                    row["aperture_sensitivity"] = sensitivity.get(source_id) if row["usable"] else None
                    if (selected_index in preview_indices or not row["usable"]) and preview_counts[source_id] < 3:
                        center = (row["x"], row["y"]) if row["x"] is not None else row["predicted_xy"]
                        patch, x0, y0 = _scaled_patch(raw, *center, min(64, math.ceil(1.875 * aperture) + 4), frame)
                        if patch is not None:
                            preview = dict(path=str(path), frame_index=frame["frame_index"],
                                           selected_index=selected_index, x0=x0, y0=y0,
                                           x=row["x"], y=row["y"], usable=row["usable"],
                                           exclusion_reason=row["exclusion_reason"],
                                           pixels=patch.astype(np.float32))
                            if not single:
                                preview["source_id"] = source_id
                            previews.append(preview)
                            preview_counts[source_id] += 1
        except RadiusPreflightError:
            # Fail-fast radius guard keeps its own run/source/FWHM/suggestion
            # message instead of the generic per-frame pixel-read wrapper.
            raise
        except (OSError, ValueError, OverflowError) as exc:
            raise ValueError(f"Sampled pixel-read error for {path}: {exc}") from exc
        finally:
            if raw is not None:
                raw._mmap.close()
            _assert_signature(path, frame)
        for source_id, row in rows.items():
            source_samples[source_id].append(row)
        input_bytes += frame["size_bytes"]
        if progress is not None:
            progress(dict(frame_index=frame["frame_index"], selected_index=selected_index,
                          total=len(selected), rows=rows, input_bytes=input_bytes,
                          frame_input_bytes=frame["size_bytes"],
                          input_byte_basis=selection["input_byte_basis"],
                          pixels_opened=any(row["read_pixels"] for row in rows.values())))
        if checkpoint is not None:
            checkpoint()
    for source_id in sorted(verification):
        state = verification[source_id]
        warnings.append(f"{source_id}: identity verification after the isolated ambiguous frame at selected index {state['started_index']} remained incomplete when the capture ended ({state['verified_frames']}/{IDENTITY_VERIFICATION_FRAMES} re-verification frames); no further rows for this source")
    _assert_log(manifest)
    if checkpoint is not None:
        checkpoint()
    warnings.append("Saturation counts are diagnostics of raw-value ceilings; moment-derived widths and sampled inter-frame motion are not within-exposure blur measurements")
    result = dict(warnings=warnings, source_previews=previews, selection=selection,
                  mode="single" if single else "multi", source_ids=list(seeds),
                  measurement_method="check_oct09.measure iterative positive-flux centroid, local float64 box-sum detection, bounded tracking_math.robust_line recent prediction",
                  source_identity="explicit first-usable-frame seeds; local compatible candidates only; no brightest-field fallback or relock after identity loss; fragments of one saturated profile within 1.5x the tracked width merge into the stronger candidate; an isolated ambiguity excludes only that frame and requires two clean re-verification frames before tracking continues")
    result["identity_policy"] = dict(
        radius_preflight_reference_aperture_px=RADIUS_PREFLIGHT_REFERENCE_APERTURE,
        radius_preflight_width_factor=RADIUS_PREFLIGHT_WIDTH_FACTOR,
        radius_preflight_min_saturated_pixels=RADIUS_PREFLIGHT_MIN_SATURATED_PIXELS,
        radius_preflight_basis="a seed-frame profile clipping >=20 pixels is measured in the fixed 40px reference aperture, independent of the configured source_radius_px it is sizing, and requires source_radius_px >= 2.5x its larger moment fwhm axis there; the pinned requirement makes passing monotone in radius and the suggested radius always passes; never auto-picked",
        fragment_merge_fwhm_factor=FRAGMENT_MERGE_FWHM_FACTOR,
        fragment_merge_basis="recent five-row median larger-axis width, seed-frame width before history, floor max(2px, aperture/4) for coincident duplicates",
        verification_frames=IDENTITY_VERIFICATION_FRAMES,
        verification_offset_fraction=0.25,
        verification_flux_band=list(IDENTITY_VERIFICATION_FLUX_BAND),
        verification_basis="unambiguous candidate within aperture/4 of the history prediction excluding the ambiguous frame and flux within the band of the recent history median; any other outcome is permanent loss")
    result["source_preflight"] = seed_profiles
    result["preview_count"] = len(previews)
    result["input_bytes"] = input_bytes
    result["prediction_pair_cap"] = max_fit_pairs
    result["primary_method"] = "psf" if method == "psf" else "moment"
    result["centroid_method_requested"] = method
    if method != "moment":
        result["measurement_method"] += f"; alternative {PSF_VERSION}, primary={result['primary_method']}"
    result["centroid_methods"] = dict(
        status="not_requested" if method == "moment" else "available",
        reason="moment-only measurement; alternative not requested" if method == "moment" else "per-frame original and alternative outcomes retained; no primary-method fallback",
        primary_method=result["primary_method"], requested_method=method,
        parameters=dict(centroid_disagreement_px=disagreement_px, psf_version=PSF_VERSION,
                        maximum_psf_evaluations_per_candidate=180, prediction_pair_cap=max_fit_pairs),
        prerequisites=["explicit seeded source identity", "PSF requires unsaturated informative wings and adequate single-profile model"],
        limitations=["method discrepancies are systematic evidence, not independent precision",
                     "failed candidate fits retain numbers for diagnosis, not usable measurements",
                     "ambiguous original moments do not become usable in compare mode merely because PSF agrees"],
        sources={source_id: dict(
            moment_available_indices=[row["selected_index"] for row in rows if row["methods"]["moment"]["status"] == "available"],
            psf_available_indices=[row["selected_index"] for row in rows if row["methods"]["psf"]["status"] == "available"],
            disagreement_indices=[row["selected_index"] for row in rows if row["method_disagreement"]],
            accepted_row_references=[dict(path=row["path"], frame_index=row["frame_index"], selected_index=row["selected_index"])
                                     for row in rows if row["usable"]],
            comparisons=[dict(selected_index=row["selected_index"], frame_index=row["frame_index"],
                              path=row["path"], time=row["time"], usable=row["usable"],
                              primary_method=row["primary_method"], methods=row["methods"],
                              method_delta_xy=row["method_delta_xy"], flags=row["measurement_flags"])
                         for row in rows])
                 for source_id, rows in source_samples.items()})
    if single:
        result["samples"] = source_samples["primary"]
    else:
        result["source_samples"] = source_samples
    return result
