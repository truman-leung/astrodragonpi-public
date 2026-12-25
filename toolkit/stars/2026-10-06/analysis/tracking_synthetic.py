"""Seeded, bounded AstroDMx/FITS injections for the existing tracking pipeline.

Native coordinates are zero-based X right/Y down. ``DATE-OBS`` is the UTC
exposure *start*, never its midpoint. Stars are photon-rate profiles integrated
through the exposure and over pixel areas, followed by sky/source Poisson noise,
read noise, ADC clipping and quantization. Truth describes those same photons,
not a separately fabricated list of ideal centroids.

Only explicitly requested, newly created capture directories are written. This
module has no analysis, controller, historical-data, or SciPy dependency.
"""
from __future__ import annotations

import math
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

MAX_FRAMES = 256
MAX_SOURCES = 16
MAX_TRACE_SAMPLES = 4096


def _finite(value, name, *, positive=False, nonnegative=False):
    if isinstance(value, (bool, np.bool_)):
        raise ValueError(f"{name} must be a finite number")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{name} must be a finite number") from exc
    if not math.isfinite(number) or (positive and number <= 0) or (nonnegative and number < 0):
        raise ValueError(f"Invalid {name}: {value!r}")
    return number


def _integer(value, name, low, high):
    number = _finite(value, name)
    if number != int(number) or not low <= number <= high:
        raise ValueError(f"{name} must be an integer in [{low}, {high}]")
    return int(number)


def _vector(value, name):
    if not isinstance(value, (tuple, list, np.ndarray)) or len(value) != 2:
        raise ValueError(f"{name} must have two finite coordinates")
    return np.array([_finite(v, name) for v in value], dtype=np.float64)


def _at(value, time_s, name, *, positive=False, nonnegative=False):
    return _finite(value(time_s) if callable(value) else value, name,
                   positive=positive, nonnegative=nonnegative)


def _card(key, value):
    if isinstance(value, str):
        escaped = value.replace("'", "''")
        field = ("'" + escaped + "'").ljust(20)
    elif isinstance(value, bool):
        field = ("T" if value else "F").rjust(20)
    else:
        field = str(value).rjust(20)
    text = f"{key:<8}= {field}"
    if len(key) > 8 or len(text) > 80 or not text.isascii():
        raise ValueError(f"Unsupported FITS card {key!r}")
    return text.ljust(80).encode("ascii")


def write_fits_frame(path, image, date_obs, exposure, *, gain=100, bayer=None):
    """Write one new unsigned-16 primary image with exact standard FITS padding.

    Shared by the fixture tests; no duplicate test-file FITS writer is needed.
    Bayer metadata, when requested, describes a flat-response mono star field
    sampled by a Bayer sensor; no unsupported RGB cube/demosaic is invented.
    """
    path = Path(path)
    values = [("SIMPLE", True), ("BITPIX", 16), ("NAXIS", 2),
              ("NAXIS1", image.shape[1]), ("NAXIS2", image.shape[0]),
              ("BSCALE", 1), ("BZERO", 32768),
              ("EXPTIME", float(exposure)), ("GAIN", float(gain)),
              ("XBINNING", 1), ("YBINNING", 1), ("ROWORDER", "TOP-DOWN")]
    if date_obs is not None:
        values.append(("DATE-OBS", date_obs))
    if bayer is not None:
        values.append(("BAYERPAT", bayer))
    header = b"".join(_card(key, value) for key, value in values) + b"END".ljust(80)
    header = header.ljust(((len(header) + 2879) // 2880) * 2880, b" ")
    pixels = (np.clip(np.rint(image), 0, 65535).astype(np.int32) - 32768).astype(">i2").tobytes()
    padding = b"\0" * ((-len(pixels)) % 2880)
    with path.open("xb") as handle:
        handle.write(header)
        handle.write(pixels)
        handle.write(padding)


def _star_specs(stars, shape, seeing_sigma_px, *, prefix="star"):
    result, identifiers = [], set()
    for index, entry in enumerate(stars):
        if isinstance(entry, (tuple, list, np.ndarray)):
            entry = {"xy": entry}
        if not isinstance(entry, dict):
            raise ValueError("Stars must be positions or dictionaries")
        sid = entry.get("id", f"{prefix}{index + 1}")
        if not isinstance(sid, str) or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", sid) is None:
            raise ValueError("Source ids must be safe strings")
        if sid.casefold() in identifiers:
            raise ValueError("Source ids must be unique")
        identifiers.add(sid.casefold())
        xy = _vector(entry.get("xy"), f"{sid}.xy")
        if not (0 <= xy[0] < shape[1] and 0 <= xy[1] < shape[0]):
            raise ValueError(f"{sid}: initial position outside image")
        profile = entry.get("profile", "gaussian")
        if profile not in {"gaussian", "moffat"}:
            raise ValueError("profile must be gaussian or moffat")
        ratio = _finite(entry.get("axis_ratio", 1), f"{sid}.axis_ratio", positive=True)
        if ratio > 1:
            raise ValueError("axis_ratio is minor/major and cannot exceed 1")
        beta = _finite(entry.get("beta", 3.5), f"{sid}.beta", positive=True)
        if profile == "moffat" and beta <= 2:
            raise ValueError("Moffat beta must exceed 2 for finite second moments")
        result.append(dict(id=sid, xy=xy,
                           flux_e_per_s=_finite(entry.get("flux_e_per_s", 2_000_000), f"{sid}.flux", positive=True),
                           sigma_px=_finite(entry.get("sigma_px", seeing_sigma_px), f"{sid}.sigma", positive=True),
                           axis_ratio=ratio, angle_rad=_finite(entry.get("angle_rad", 0), f"{sid}.angle"),
                           profile=profile, beta=beta,
                           velocity_px_s=_vector(entry.get("velocity_px_s", (0, 0)), f"{sid}.velocity"),
                           motion=entry.get("motion"), visibility=entry.get("visibility", 1)))
        if result[-1]["motion"] is not None and not callable(result[-1]["motion"]):
            raise ValueError(f"{sid}.motion must be a displacement function")
    return result


def _deposit(image, xy, sigma, spec, electrons, pixel_subsamples):
    """Integrate a normalized continuous profile over bounded unit pixel areas."""
    if electrons == 0:
        return 0.0
    sx, sy = sigma, sigma * spec["axis_ratio"]
    radius = math.ceil((7 if spec["profile"] == "gaussian" else 16) * max(sx, sy)) + 2
    x0, x1 = max(0, math.floor(xy[0] - radius)), min(image.shape[1], math.ceil(xy[0] + radius) + 1)
    y0, y1 = max(0, math.floor(xy[1] - radius)), min(image.shape[0], math.ceil(xy[1] + radius) + 1)
    if x0 >= x1 or y0 >= y1:
        return 0.0
    yy, xx = np.ogrid[y0:y1, x0:x1]
    cosine, sine = math.cos(spec["angle_rad"]), math.sin(spec["angle_rad"])
    patch = np.zeros((y1 - y0, x1 - x0), dtype=np.float64)
    offsets = (np.arange(pixel_subsamples) + 0.5) / pixel_subsamples - 0.5
    for oy in offsets:
        for ox in offsets:
            dx, dy = xx + ox - xy[0], yy + oy - xy[1]
            u, v = cosine * dx + sine * dy, -sine * dx + cosine * dy
            radial = (u / sx) ** 2 + (v / sy) ** 2
            if spec["profile"] == "gaussian":
                patch += np.exp(-0.5 * radial) / (2 * math.pi * sx * sy)
            else:
                patch += (spec["beta"] - 1) / (math.pi * sx * sy) * (1 + radial) ** (-spec["beta"])
    patch *= electrons / pixel_subsamples ** 2
    image[y0:y1, x0:x1] += patch
    return float(np.sum(patch))


def create_capture(root, name, *, stars=None, count=48, shape=(256, 256),
                   cadence_s=1.0, times_s=None, exposure_s=0.2,
                   start_utc="2027-02-03T22:00:00+00:00",
                   velocity_px_s=(0.15, -0.1), rotation_rad_s=0.0,
                   rotation_origin_xy=None, motion=None, rotation=None, jumps=(),
                   seeing_sigma_px=2.3, seeing=None, jitter_px=0.0,
                   correlated_jitter_px=0.0, correlation_time_s=3.0,
                   jitter_xy_correlation=0.0, transparency=1.0, clouds=None,
                   sky_e_per_s=2000.0, read_noise_e=4.0, electrons_per_adu=1.0,
                   bias_adu=1200.0, saturation_adu=65535, blends=(),
                   missing_frames=(), missing_timestamps=(), source_loss=None, pixel_subsamples=2,
                   exposure_subsamples=7, seed=731, gain=100, bayer=None):
    """Create a new, reproducible capture and return ``{path, seeds, truth}``.

    ``shape`` is (height,width), 128..512 each; at most 256 frames/16 total
    sources are allowed. Defaults have four widely separated unsaturated stars.
    Stars accept ``id,xy,flux_e_per_s,sigma_px,axis_ratio,angle_rad,profile,beta``;
    optional per-star ``velocity_px_s,motion(t),visibility(t)`` describe genuine
    differential motion and disappearance. ``sigma_px`` is Gaussian sigma or
    Moffat alpha; no saturated width is optical-resolution truth.

    ``times_s`` contains strictly increasing exposure starts (count is inferred).
    Missing frame indices omit entire acquisitions, not invented interpolated
    timestamps. ``missing_timestamps`` omits DATE-OBS on acquired frames to
    exercise the pipeline's missing-metadata guard; their simulated UTC truth
    is kept separately, never substituted into an observation.
    ``source_loss={id:t_s}`` removes photons permanently at that instant.
    Exposure may be scalar or per-frame. Callable ``motion(t)`` adds
    shared displacement to velocity*t; ``rotation(t)`` adds an angle about the
    fixed origin; ``jumps=[(t_s,(dx,dy)),...]`` are discontinuous displacements.
    Seeing(t) multiplies widths, clouds(t) multiplies transparency. Both are
    evaluated during integration, not painted onto a detached centroid table.

    Jitter is common image motion, not independent per-star measurement error.
    ``correlated_jitter_px`` is stationary OU standard deviation with specified
    time constant; independent jitter has the same explicitly saved lattice.
    The combined XY processes have the requested cross-axis correlation.

    Exposure integration uses Gauss-Legendre quadrature, split exactly at known
    jumps/losses; arbitrary callable variability is resolved only to the saved
    quadrature/lattice resolution. Truth includes photon-weighted centroids,
    instantaneous midpoints, motion covariance, incoming/in-frame electrons,
    saturation counts, exact UTC times, dropped indices, and calibrated
    instantaneous per-source traces. Pixel noise is independent by original
    acquisition index, so dropping frames never changes retained pixel noise.
    """
    if not isinstance(name, str) or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", name) is None:
        raise ValueError("name must be one safe new directory component")
    if not isinstance(shape, (tuple, list)) or len(shape) != 2:
        raise ValueError("shape must be (height,width)")
    shape = tuple(_integer(v, "shape", 128, 512) for v in shape)
    if times_s is None:
        count = _integer(count, "count", 2, MAX_FRAMES)
        cadence_s = _finite(cadence_s, "cadence_s", positive=True)
        starts = np.arange(count, dtype=np.float64) * cadence_s
    else:
        starts = np.asarray(times_s, dtype=np.float64)
        if starts.ndim != 1:
            raise ValueError("times_s must be a one-dimensional schedule")
        count = _integer(len(starts), "times_s count", 2, MAX_FRAMES)
    if not np.all(np.isfinite(starts)) or starts[0] < 0 or np.any(np.diff(starts) <= 0):
        raise ValueError("Exposure starts must be finite, nonnegative, strictly increasing")
    exposures = np.full(count, exposure_s, dtype=np.float64) if np.isscalar(exposure_s) else np.asarray(exposure_s, dtype=np.float64)
    if exposures.shape != (count,) or not np.all(np.isfinite(exposures)) or np.any(exposures <= 0):
        raise ValueError("exposure_s must be positive scalar or one value per exposure")
    if np.any(starts[1:] < starts[:-1] + exposures[:-1]):
        raise ValueError("A single-camera fixture cannot overlap consecutive exposures")
    if np.any(np.diff(starts + exposures / 2) <= 0):
        raise ValueError("Exposure midpoints must increase")
    if float(starts[-1] + exposures[-1]) > 86400:
        raise ValueError("Fixture duration is bounded to one day")
    try:
        utc = datetime.fromisoformat(start_utc.replace("Z", "+00:00")) if isinstance(start_utc, str) else start_utc
        if not isinstance(utc, datetime) or utc.tzinfo is None:
            raise ValueError("start_utc must specify a timezone")
        utc = utc.astimezone(timezone.utc)
    except (TypeError, ValueError) as exc:
        raise ValueError("start_utc must be an ISO time with timezone") from exc
    seed = _integer(seed, "seed", 0, 2 ** 32 - 1)
    pixel_subsamples = _integer(pixel_subsamples, "pixel_subsamples", 1, 4)
    exposure_subsamples = _integer(exposure_subsamples, "exposure_subsamples", 1, 16)
    velocity = _vector(velocity_px_s, "velocity_px_s")
    rotation_rate = _finite(rotation_rad_s, "rotation_rad_s")
    seeing_sigma_px = _finite(seeing_sigma_px, "seeing_sigma_px", positive=True)
    if seeing_sigma_px > 12:
        raise ValueError("seeing_sigma_px must not exceed 12 for compact fixtures")
    jitter_px = _finite(jitter_px, "jitter_px", nonnegative=True)
    correlated_jitter_px = _finite(correlated_jitter_px, "correlated_jitter_px", nonnegative=True)
    tau = _finite(correlation_time_s, "correlation_time_s", positive=True)
    rho = _finite(jitter_xy_correlation, "jitter_xy_correlation")
    if not -1 < rho < 1:
        raise ValueError("jitter_xy_correlation must be strictly between -1 and 1")
    sky = _finite(sky_e_per_s, "sky_e_per_s", nonnegative=True)
    read_noise = _finite(read_noise_e, "read_noise_e", nonnegative=True)
    conversion = _finite(electrons_per_adu, "electrons_per_adu", positive=True)
    bias = _finite(bias_adu, "bias_adu", nonnegative=True)
    gain = _finite(gain, "gain")
    ceiling = _integer(saturation_adu, "saturation_adu", 255, 65535)
    adc_bits = int(math.log2(ceiling + 1))
    if 2 ** adc_bits - 1 != ceiling:
        raise ValueError("saturation_adu must be an unsigned ADC ceiling (2**bits-1)")
    if bias >= ceiling:
        raise ValueError("bias_adu must be below the ADC ceiling")
    if bayer is not None and bayer not in {"RGGB", "GRBG", "GBRG", "BGGR"}:
        raise ValueError("Unsupported Bayer pattern")
    for function, key in ((motion, "motion"), (rotation, "rotation"), (seeing, "seeing"), (clouds, "clouds")):
        if function is not None and not callable(function):
            raise ValueError(f"{key} must be callable")
    if stars is None:
        stars = [dict(id=f"star{i + 1}", xy=(x * shape[1], y * shape[0]))
                 for i, (x, y) in enumerate(((.28, .28), (.72, .28), (.28, .72), (.72, .72)))]
    primary = _star_specs(stars, shape, seeing_sigma_px)
    companions = _star_specs(blends, shape, seeing_sigma_px, prefix="blend")
    primary_ids = {star["id"] for star in primary}
    all_stars = primary + companions
    if not primary or len(all_stars) > MAX_SOURCES:
        raise ValueError(f"Require 1..{MAX_SOURCES} total stars including blends")
    ids = [star["id"].casefold() for star in all_stars]
    if len(set(ids)) != len(ids):
        raise ValueError("Primary and blend ids must be distinct")
    origin = np.mean([star["xy"] for star in primary], axis=0) if rotation_origin_xy is None else _vector(rotation_origin_xy, "rotation_origin_xy")
    losses = {sid: _finite(t, f"source_loss.{sid}", nonnegative=True) for sid, t in (source_loss or {}).items()}
    if set(losses) - {star["id"] for star in all_stars}:
        raise ValueError("source_loss contains an unknown source id")
    missing = {_integer(index, "missing frame", 0, count - 1) for index in missing_frames}
    missing_times = {_integer(index, "missing timestamp", 0, count - 1) for index in missing_timestamps}
    if count - len(missing) < 2:
        raise ValueError("At least two acquired frames must remain")
    jump_specs = sorted(((_finite(t, "jump time", nonnegative=True), _vector(offset, "jump offset"))
                         for t, offset in jumps), key=lambda event: event[0])
    if len({t for t, _ in jump_specs}) != len(jump_specs):
        raise ValueError("Use one combined displacement at each jump time")

    finish = float(starts[-1] + exposures[-1])
    requested_dt = min(float(np.median(np.diff(starts))), float(np.min(exposures)) / max(2, exposure_subsamples), .25)
    trace_dt = max(requested_dt, finish / (MAX_TRACE_SAMPLES - 1))
    lattice = np.linspace(0, finish, min(MAX_TRACE_SAMPLES, max(2, math.ceil(finish / trace_dt) + 1)))
    motion_rng = np.random.default_rng(np.random.SeedSequence([seed, 0]))
    innovations = motion_rng.normal(size=(len(lattice), 2))
    innovations[:, 1] = rho * innovations[:, 0] + math.sqrt(1 - rho * rho) * innovations[:, 1]
    correlated = np.empty_like(innovations)
    correlated[0] = correlated_jitter_px * innovations[0]
    for index in range(1, len(lattice)):
        persistence = math.exp(-(lattice[index] - lattice[index - 1]) / tau)
        correlated[index] = persistence * correlated[index - 1] + correlated_jitter_px * math.sqrt(1 - persistence ** 2) * innovations[index]
    white = motion_rng.normal(size=(len(lattice), 2))
    white[:, 1] = rho * white[:, 0] + math.sqrt(1 - rho * rho) * white[:, 1]
    image_jitter = correlated + jitter_px * white

    def pose(time_s, star):
        angle = rotation_rate * time_s + (0 if rotation is None else _finite(rotation(time_s), "rotation(t)"))
        cosine, sine = math.cos(angle), math.sin(angle)
        delta = star["xy"] - origin
        rotated = np.array([cosine * delta[0] - sine * delta[1], sine * delta[0] + cosine * delta[1]])
        displacement = velocity * time_s + np.array([np.interp(time_s, lattice, image_jitter[:, axis]) for axis in range(2)])
        if motion is not None:
            displacement += _vector(motion(time_s), "motion(t)")
        for event_time, offset in jump_specs:
            if time_s >= event_time:
                displacement += offset
        local = star["velocity_px_s"] * time_s
        if star["motion"] is not None:
            local += _vector(star["motion"](time_s), f"{star['id']}.motion(t)")
        return origin + rotated + displacement + local

    nodes, weights = np.polynomial.legendre.leggauss(exposure_subsamples)
    discontinuities = sorted({t for t, _ in jump_specs} | set(losses.values()))
    frames, paths = [], {star["id"]: [] for star in all_stars}
    directory = Path(root) / name
    directory.mkdir(parents=True, exist_ok=False)
    for original_index, (start, exposure) in enumerate(zip(starts, exposures)):
        if original_index in missing:
            continue
        start, exposure = float(start), float(exposure)
        # Serialize at FITS microsecond precision and use exactly that same time
        # for photons and truth, avoiding a nominal/header timing discrepancy.
        start = round(start, 6)
        date_obs = (utc + timedelta(seconds=start)).isoformat(timespec="microseconds")
        boundaries = [start] + [t for t in discontinuities if start < t < start + exposure] + [start + exposure]
        integration = [(float((a + b) / 2 + (b - a) / 2 * node), float((b - a) / 2 * weight))
                       for a, b in zip(boundaries, boundaries[1:]) for node, weight in zip(nodes, weights)]
        expected_e = np.full(shape, sky * exposure, dtype=np.float64)
        frame_sources = {}
        for star in all_stars:
            positions, photon_weights, widths = [], [], []
            received = 0.0
            for time_s, duration_weight in integration:
                xy = pose(time_s, star)
                visible = 0.0 if star["id"] in losses and time_s >= losses[star["id"]] else _at(star["visibility"], time_s, "visibility(t)", nonnegative=True)
                attenuation = _at(transparency, time_s, "transparency", nonnegative=True) * (1 if clouds is None else _at(clouds, time_s, "clouds(t)", nonnegative=True))
                sigma = star["sigma_px"] * (1 if seeing is None else _at(seeing, time_s, "seeing(t)", positive=True))
                if sigma > 24:
                    raise ValueError("Variable seeing exceeds the compact-profile limit of 24 pixels")
                photons = star["flux_e_per_s"] * duration_weight * attenuation * visible
                positions.append(xy)
                photon_weights.append(photons)
                widths.append(sigma)
                received += _deposit(expected_e, xy, sigma, star, photons, pixel_subsamples)
            positions, photon_weights = np.array(positions), np.array(photon_weights)
            incoming = float(np.sum(photon_weights))
            midpoint_xy = pose(start + exposure / 2, star)
            if incoming > 0:
                photon_mean = np.average(positions, axis=0, weights=photon_weights)
                centered = positions - photon_mean
                motion_covariance = (centered.T * photon_weights) @ centered / incoming
            else:
                photon_mean, motion_covariance = None, None
            source_truth = dict(id=star["id"], x=None if photon_mean is None else float(photon_mean[0]),
                                y=None if photon_mean is None else float(photon_mean[1]),
                                photon_mean_xy=None if photon_mean is None else photon_mean.tolist(),
                                instantaneous_midpoint_xy=midpoint_xy.tolist(),
                                exposure_motion_covariance_px2=None if motion_covariance is None else motion_covariance.tolist(),
                                incoming_electrons=incoming, in_frame_electrons=received,
                                visible=bool(incoming > 0), seeing_sigma_range_px=[min(widths), max(widths)],
                                primary=star["id"] in primary_ids)
            frame_sources[star["id"]] = source_truth
        pixel_rng = np.random.default_rng(np.random.SeedSequence([seed, 1, original_index]))
        image = pixel_rng.poisson(expected_e).astype(np.float64)
        if read_noise:
            image += pixel_rng.normal(0, read_noise, shape)
        image /= conversion
        image += bias
        np.clip(image, 0, ceiling, out=image)
        np.rint(image, out=image)
        saturation_count = int(np.count_nonzero(image >= ceiling))
        for star in all_stars:
            row = frame_sources[star["id"]]
            center = row["instantaneous_midpoint_xy"]
            radius = math.ceil(7 * max(row["seeing_sigma_range_px"]))
            x0, x1 = max(0, math.floor(center[0] - radius)), min(shape[1], math.ceil(center[0] + radius) + 1)
            y0, y1 = max(0, math.floor(center[1] - radius)), min(shape[0], math.ceil(center[1] + radius) + 1)
            row["saturated_pixel_count"] = int(np.count_nonzero(image[y0:y1, x0:x1] >= ceiling)) if x0 < x1 and y0 < y1 else 0
        path = directory / f"frame__{original_index + 1:06d}__data.fits"
        recorded_date = None if original_index in missing_times else date_obs
        write_fits_frame(path, image, recorded_date, exposure, gain=gain, bayer=bayer)
        midpoint = utc.timestamp() + start + exposure / 2
        frame = dict(frame_index=len(frames), acquisition_index=original_index, path=str(path.resolve()),
                     date_obs=recorded_date, timestamp_recorded=recorded_date is not None,
                     simulated_date_obs=date_obs, start_time=utc.timestamp() + start, time=midpoint,
                     start_s=start, midpoint_s=start + exposure / 2, exposure=exposure,
                     saturation_pixel_count=saturation_count, sources=frame_sources)
        frames.append(frame)
        for sid, source in frame_sources.items():
            paths[sid].append(dict(source, path=frame["path"], frame_index=frame["frame_index"],
                                   time=midpoint, t_rel_s=midpoint - frames[0]["time"],
                                   exposure=exposure, usable=source["visible"] and recorded_date is not None,
                                   exclusion_reason=("injected_missing_timestamp" if recorded_date is None else
                                                     "" if source["visible"] else "injected_source_absence")))
    log_start = utc + timedelta(seconds=frames[0]["start_s"])
    log_end = utc + timedelta(seconds=frames[-1]["start_s"] + frames[-1]["exposure"])
    log = ("AstroDMx Capture Log\nApplication = AstroDMx Capture\n"
           f"Frames Captured = {len(frames)}\nCapture Started = {log_start:%Y/%m/%d at %H:%M:%S}\n"
           f"Capture Ended = {log_end:%Y/%m/%d at %H:%M:%S}\nExposure = {float(exposures[0]):.9g} Seconds\n"
           f"Gain = {gain:g}\nBit Depth = {adc_bits}-Bit ADC (Mapped to LOWER)\n"
           "Flip Position = NOT ACTIVE\nSynthetic = SEEDED PHOTON INJECTION; NOT AN OBSERVATION\n")
    with (directory / "capture_log.txt").open("x", encoding="utf-8") as handle:
        handle.write(log)
    trace_times = sorted(set(lattice.tolist()) | {float(t) for t in starts} |
                         {float(t) for t in starts + exposures} |
                         {max(0., t - 1e-6) for t, _ in jump_specs if t <= finish} |
                         {t for t, _ in jump_specs if t <= finish})
    traces = {}
    for star in primary:
        samples = []
        for time_s in trace_times:
            xy = pose(time_s, star)
            samples.append(dict(time=utc.timestamp() + time_s, x=float(xy[0]), y=float(xy[1])))
        traces[star["id"]] = dict(samples=samples, coordinate_basis="native_image", instantaneous=True,
                                  independent=True, calibrated=True,
                                  source="synthetic generator instantaneous injected photon path",
                                  registration_basis="known native image coordinates of injected source",
                                  max_gap_s=float(max(np.diff(trace_times))) + 2e-6)
    seeds = []
    for star in primary:
        source = frames[0]["sources"][star["id"]]
        seeds.append(dict(id=star["id"], seed_xy=source["photon_mean_xy"] or source["instantaneous_midpoint_xy"]))
    truth = dict(seed=seed, rng="NumPy PCG64; SeedSequence [seed,0] motion; [seed,1,acquisition_index] pixels",
                 shape=list(shape), coordinates="zero-based native X right/Y down; TOP-DOWN",
                 time_basis="UTC DATE-OBS exposure start + individual EXPTIME/2",
                 start_utc=utc.isoformat(), velocity_px_s=velocity.tolist(), rotation_rad_s=rotation_rate,
                 rotation_origin_xy=origin.tolist(), missing_frame_indices=sorted(missing),
                 missing_timestamp_indices=sorted(missing_times),
                 source_loss=losses, frames=frames, source_samples=paths, exposure_traces=traces,
                 injected_motion=dict(
                     shared_displacement_function=motion is not None,
                     nonlinear_rotation_function=rotation is not None,
                     jumps=[dict(time_s=t, time=utc.timestamp() + t, displacement_px=offset.tolist())
                            for t, offset in jump_specs],
                     source_displacement_functions=[star["id"] for star in all_stars if star["motion"] is not None]),
                 observing_variability=dict(seeing_function=seeing is not None,
                                            cloud_function=clouds is not None,
                                            transparency_function=callable(transparency),
                                            source_visibility_functions=[star["id"] for star in all_stars
                                                                         if callable(star["visibility"])]),
                 position_truth="Isolated full-profile photon-weighted centres before ADC clipping; blends, truncation and clipping can bias a recovered estimator",
                 jitter=dict(independent_lattice_std_px=jitter_px, ou_std_px=correlated_jitter_px,
                             ou_time_constant_s=tau, xy_correlation=rho,
                             lattice_max_gap_s=float(max(np.diff(lattice))),
                             interpolation="piecewise linear instantaneous common image displacement"),
                 integration=dict(method="Gauss-Legendre, split at recorded jumps and source loss",
                                  exposure_order=exposure_subsamples, pixel_subsamples=pixel_subsamples,
                                  limitation="Arbitrary functions resolved only at quadrature nodes; trace resolution is explicit"),
                 noise=dict(sky_e_per_s=sky, read_noise_e=read_noise, electrons_per_adu=conversion,
                            bias_adu=bias, saturation_adu=ceiling),
                 source_profiles=[{key: (value.tolist() if isinstance(value, np.ndarray) else value)
                                   for key, value in star.items() if key not in {"motion", "visibility"}}
                                  for star in all_stars])
    return dict(path=directory.resolve(), seeds=seeds, truth=truth)
