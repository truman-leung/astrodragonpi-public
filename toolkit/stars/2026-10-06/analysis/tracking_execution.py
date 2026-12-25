"""Mode policy, bounded execution and opt-in, verified measurement intermediates.

Source accounting is deliberately conservative: one measured frame is charged
its complete FITS extent even when the measurement uses a read-only mapped ROI.
Hashing is streamed separately. Neither quantity measures physical disk traffic
or OS page-cache misses. Preflight never loads image frame buffers.

Cache roots must be new/empty or carry this module's format marker. Entries are
immutable JSON plus numeric NPZ (never pickle), keyed by canonical input identity
and the SHA256 of every selected complete FITS file, including its pixels.
"""
from __future__ import annotations

import hashlib
import importlib.metadata
import json
import math
import os
import platform
import shutil
import sys
import tempfile
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import numpy as np


CACHE_FORMAT = "tracking-selected-pixel-measurement-v1"
CACHE_SCHEMA = 1
_HASH_CHUNK = 1024 * 1024
_MB = 1024 * 1024
# Nominal annulus/background reach outside the source aperture, matching the
# capture ROI producer; used only for the conservative memory plan.
_ROI_ANNULUS_FACTOR = 1.875
_ARRAY_TAG = "__tracking_execution_array__"
_FLOAT_TAG = "__tracking_execution_float__"
_TUPLE_TAG = "__tracking_execution_tuple__"
# With neither settings.max_samples nor budget.max_frames supplied, a QUICK
# session derives its sampled-read cap from the recording itself (populated
# windows plus initialization), bounded by the QUICK hard maximum of 256; a
# larger requirement errors with no truncation. When either value is supplied,
# the table default below and the current explicit-cap behaviour are unchanged.
_MODE_DEFAULTS = {
    "QUICK": dict(max_frames=128, max_seconds=300.0, max_input_mb=16384.0,
                  max_memory_mb=512.0, bootstrap_replicates=0, seed=0),
    "STANDARD": dict(max_frames=512, max_seconds=1800.0, max_input_mb=65536.0,
                     max_memory_mb=1024.0, bootstrap_replicates=200, seed=0),
    "DEEP": dict(max_frames=10000, max_seconds=7200.0, max_input_mb=1048576.0,
                 max_memory_mb=2048.0, bootstrap_replicates=500, seed=0),
    "CAMPAIGN": dict(max_frames=512, max_seconds=14400.0, max_input_mb=262144.0,
                     max_memory_mb=2048.0, bootstrap_replicates=200, seed=0),
}


class ExecutionStopped(RuntimeError):
    """Completed evidence is retained, but execution did not finish."""


class ExecutionCancelled(ExecutionStopped):
    pass


class BudgetExceeded(ExecutionStopped):
    pass


class CacheValidationError(ValueError):
    pass


def _positive(value, name, *, integer=False, zero=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{name} must be a finite {'integer' if integer else 'number'}")
    if value < 0 or (not zero and value == 0) or (integer and type(value) is not int):
        raise ValueError(f"{name} must be {'nonnegative' if zero else 'positive'}{' integer' if integer else ''}")
    return value


def normalize_execution(mode="QUICK", budget=None, settings=None):
    """Return normalized mode/budget/settings without resolving config paths.

    Limits in MB are binary MiB. max_frames is per capture; seconds and logical
    source bytes are session-wide. Explicit sampling remains explicit: a cap is
    a refusal boundary, not permission to drop later windows. DEEP alone implies
    dense selection; STANDARD/CAMPAIGN may explicitly request dense selection.
    QUICK forbids dense selection, PSF campaigns and formal bootstrap work.

    When a QUICK session supplies neither ``settings.max_samples`` nor
    ``budget.max_frames``, the sampled-read cap is derived from the recording
    itself: exactly the reads its populated nominal windows plus initialization
    require, bounded by the QUICK hard maximum of 256. More than 256 required
    reads error with no truncation. Any explicit value is honoured unchanged and
    keeps refusing an insufficient budget. Other modes are unchanged.
    """
    if not isinstance(mode, str) or mode.upper() not in _MODE_DEFAULTS:
        raise ValueError("mode must be QUICK, STANDARD, DEEP or CAMPAIGN")
    mode = mode.upper()
    if budget is not None and not isinstance(budget, dict):
        raise ValueError("budget must be an object")
    if settings is not None and not isinstance(settings, dict):
        raise ValueError("settings must be an object")
    supplied = dict(budget or {})
    supplied_settings = dict(settings or {})
    # QUICK records whether its effective frame cap is derived from the recording
    # rather than an explicit user value or the mode default.
    derived_cap = (mode == "QUICK" and "max_frames" not in supplied
                   and "max_samples" not in supplied_settings)
    unknown = set(supplied) - set(_MODE_DEFAULTS[mode])
    if unknown:
        raise ValueError(f"Unknown budget fields: {sorted(unknown)}")
    limits = dict(_MODE_DEFAULTS[mode], **supplied)
    if derived_cap:
        # Neither an explicit sampled-read cap nor an explicit frame budget was
        # given, so the effective QUICK cap is the recording's required reads
        # bounded by the hard maximum of 256. _select_frames refuses (no
        # truncation) when the recording needs more than 256 sampled reads.
        limits["max_frames"] = 256
    for name, value in limits.items():
        _positive(value, f"budget.{name}", integer=name in {"max_frames", "bootstrap_replicates", "seed"},
                  zero=name in {"bootstrap_replicates", "seed"})
    if mode == "QUICK" and limits["max_frames"] > 256:
        raise ValueError("QUICK has a hard maximum of 256 frames per run")
    options = supplied_settings
    if "mode" in options and str(options["mode"]).upper() != mode:
        raise ValueError("settings.mode disagrees with the explicit analysis mode")
    options["mode"] = mode
    options.setdefault("samples_per_window", 16 if mode == "QUICK" else 64)
    options.setdefault("window_s", 30.0)
    options.setdefault("min_samples", 8)
    options.setdefault("min_window_span_s", 25.0)
    options.setdefault("target_px_s", 0.5)
    options.setdefault("source_velocity_tolerance_px_s", options["target_px_s"])
    options.setdefault("max_samples", limits["max_frames"])
    options.setdefault("max_fit_pairs", 32768)
    options.setdefault("dense", mode == "DEEP")
    options.setdefault("centroid_method", "moment" if mode == "QUICK" else "compare")
    if type(options["dense"]) is not bool:
        raise ValueError("settings.dense must be boolean")
    if mode == "DEEP" and not options["dense"]:
        raise ValueError("DEEP requests complete dense selection; use STANDARD for bounded sampling")
    for name in ("samples_per_window", "max_samples", "min_samples", "max_fit_pairs"):
        _positive(options[name], f"settings.{name}", integer=True)
    for name in ("window_s", "min_window_span_s", "target_px_s", "source_velocity_tolerance_px_s"):
        _positive(options[name], f"settings.{name}")
    if options["samples_per_window"] < options["min_samples"] or options["min_samples"] < 3:
        raise ValueError("Require samples_per_window >= min_samples >= 3")
    if options["max_samples"] > limits["max_frames"]:
        raise ValueError("settings.max_samples exceeds budget.max_frames; no frame selection was truncated")
    if options["max_samples"] < options["samples_per_window"] and not options["dense"]:
        raise ValueError("settings.max_samples must cover at least samples_per_window")
    if options["min_window_span_s"] > options["window_s"]:
        raise ValueError("settings.min_window_span_s must be <= window_s")
    if options["centroid_method"] not in {"moment", "compare", "psf"}:
        raise ValueError("settings.centroid_method must be moment, compare or psf")
    # These are budget-authoritative stochastic/model settings, not two competing
    # random seeds or replicate limits. Accept an identical explicit setting.
    for name in ("bootstrap_replicates", "seed"):
        if name in options:
            _positive(options[name], f"settings.{name}", integer=True, zero=True)
        if name in options and options[name] != limits[name]:
            raise ValueError(f"settings.{name} must match budget.{name}")
        options[name] = limits[name]
    if mode == "QUICK" and (options["dense"] or options["centroid_method"] != "moment"
                            or limits["bootstrap_replicates"] != 0):
        raise ValueError("QUICK forbids dense selection, PSF comparisons and bootstrap campaigns")
    policy = dict(selection="dense" if options["dense"] else "representative_every_populated_window",
                  frame_limit_scope="per run, all initialization frames included",
                  time_limit_scope="whole session, monotonic elapsed time",
                  input_limit_scope="whole session, conservative complete-source-byte passes",
                  memory_limit_scope="conservative planned process working set and observed process peak RSS",
                  mb_basis="MiB (1048576 bytes)", implicit_escalation=False,
                  sample_cap_basis=("QUICK derived the sampled-read cap from this recording's populated "
                                    "windows plus initialization (hard maximum 256); a larger requirement "
                                    "errors with no truncation" if derived_cap else
                                    "sampled-read cap is an explicit settings.max_samples/budget.max_frames "
                                    "or the mode default; an insufficient cap errors with no truncation"),
                  sample_cap_derived=derived_cap,
                  sampling_limitation="Sampled windows cannot certify unobserved excursions or uninterrupted tracking",
                  operations=("drift, source quality, lightweight field/jump checks and explicitly compatible local pairs"
                              if mode == "QUICK" else
                              "method comparisons, field/window/regime analysis and justified uncertainty; advanced diagnostics obey prerequisites"))
    return dict(mode=mode, budget=limits, settings=options, policy=policy)


def _canonical(value):
    if isinstance(value, np.generic):
        return _canonical(value.item())
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        if any(not isinstance(key, str) for key in value):
            raise ValueError("Canonical identity requires string object keys")
        return {key: _canonical(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_canonical(item) for item in value]
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return value
    raise ValueError(f"Unsupported/nonfinite canonical value: {type(value).__name__}")


def _json_bytes(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False).encode("utf-8")


def _read_json(path):
    def invalid(value):
        raise CacheValidationError(f"Nonstandard JSON constant {value} in {path}")
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle, parse_constant=invalid)


def _separate(destination, protected_dirs):
    original = Path(destination).expanduser()
    if original.is_symlink():
        raise ValueError(f"Writable destination cannot be a symlink: {original}")
    resolved = original.resolve()
    for directory in protected_dirs:
        protected = Path(directory).resolve()
        if resolved.is_relative_to(protected) or protected.is_relative_to(resolved):
            raise ValueError(f"Writable destination must be separate from captures/historical evidence: {resolved}")
    return resolved


def _capture_directories(manifest, protected_dirs=()):
    # A declared capture can contain links to frames in another physical raw
    # directory. That directory is immutable too, not just the declared root.
    return tuple({manifest["directory"], *map(str, protected_dirs),
                  *(str(Path(frame["path"]).parent) for frame in manifest["frames"])})


def _peak_rss_bytes():
    try:
        import resource
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return int(peak if sys.platform == "darwin" else peak * 1024)
    except (ImportError, OSError):
        return None


def _selection(manifest, settings):
    from tracking_capture import select_frames
    return select_frames(manifest, settings)


def _memory_plan(manifest, run_config, settings, count):
    sources = len(run_config.get("sources", [])) if "sources" in run_config else 1
    if sources < 1:
        raise ValueError("Memory planning requires at least one explicit source")
    aperture = _positive(run_config.get("source_radius_px", 40), "source_radius_px")
    search = _positive(run_config.get("search_radius_px", 160), "search_radius_px")
    width = max(frame["width"] for frame in manifest["frames"])
    height = max(frame["height"] for frame in manifest["frames"])
    # One mapped raw image, never count times full images. Treat every mapped
    # page as resident even though the ROI producer generally reads fewer pages.
    raw = width * height * 2
    # The ROI bound is the run's own source_radius_px/search_radius_px plus the
    # nominal annulus factor and mapping padding, clipped to the full frame. It is
    # not a fixed worst case, so a small-radius run reserves less than an 80 px one.
    side = math.ceil(2 * (search + _ROI_ANNULUS_FACTOR * aperture + 4)) + 63
    patch_pixels = min(width + 62, side) * min(height + 62, side)
    patch = patch_pixels * 8 * 64  # local float64 sums, masks, PSF residual/Jacobian work
    previews = sources * 4 * 129 * 129 * 4
    rows = count * sources * 32768  # dicts, two centroid methods, candidate diagnostics
    metadata = len(_json_bytes(_canonical(manifest))) * 8
    pairs = settings.get("max_fit_pairs", 32768)
    draws = settings.get("bootstrap_replicates", 0)
    model = sources * (pairs * 64 + count * 128 + draws * 64)
    return dict(source_count=sources, mapped_single_frame_bytes=raw,
                bounded_roi_work_bytes=patch, roi_source_radius_px=aperture,
                roi_search_radius_px=search, roi_annulus_factor=_ROI_ANNULUS_FACTOR,
                retained_row_bound_bytes=rows,
                retained_preview_bound_bytes=previews, manifest_workspace_bytes=metadata,
                model_workspace_bytes=model, hash_buffer_bytes=_HASH_CHUNK,
                transient_cache_serialization_bytes=rows + 3 * previews,
                basis="Conservative explicit bounds, not measured RAM or nframes full-image buffers; "
                      "bounded_roi_work uses this run's source_radius_px/search_radius_px and annulus factor, "
                      "and one run's ROI/frame work is live at a time")


class ExecutionMonitor:
    """Cooperative cancellation/resource checks and durable completed-row journal.

    clock and cancelled are injected callables for deterministic cancellation.
    output_dir, if supplied, is a NEW dedicated execution directory. Files are
    flushed/fsynced before the atomic status snapshot; existing output/evidence
    directories are never adopted or overwritten.
    """
    def __init__(self, budget, output_dir=None, *, clock=time.monotonic,
                 cancelled=None, protected_dirs=(), started_at=None):
        unknown = set(budget) - set(_MODE_DEFAULTS["QUICK"])
        if unknown or set(budget) != set(_MODE_DEFAULTS["QUICK"]):
            raise ValueError("ExecutionMonitor requires a normalized budget")
        self.budget = dict(budget)
        for name, value in self.budget.items():
            _positive(value, f"budget.{name}", integer=name in {"max_frames", "bootstrap_replicates", "seed"},
                      zero=name in {"bootstrap_replicates", "seed"})
        self.clock, self.cancelled = clock, cancelled
        now = float(clock())
        self.started = now if started_at is None else float(started_at)
        if not math.isfinite(self.started) or not math.isfinite(now) or self.started > now:
            raise ValueError("started_at must be a finite monotonic time at or before construction")
        self.status, self.reason, self.error = "running", None, None
        self.checkpoint_count = 0
        self.plans, self.runs = {}, {}
        self.memory_reservations = {}
        self.accounting = dict(accounted_full_source_bytes=0, hash_stream_bytes=0,
                               cache_artifact_bytes_read=0, physical_disk_read_bytes=None,
                               metadata_scan_accounted=False,
                               cache_artifact_bytes_read_scope="Python streamed SHA256 validation passes only; JSON/NPZ parsing and physical OS reads not measured",
                               scope="Complete selected source extents charged per measurement; streamed selected-source hash bytes counted separately; header scans/log checks and OS/cache/disk traffic are not measured")
        self.output_dir = None
        self._protected_dirs = tuple(protected_dirs)
        self._progress_handle = self._rows_handle = None
        self._baseline_rss = _peak_rss_bytes()
        if output_dir is not None:
            directory = _separate(output_dir, self._protected_dirs)
            directory.mkdir(parents=True, exist_ok=False)
            self.output_dir = directory
            self._progress_handle = (directory / "progress.ndjson").open("x", encoding="utf-8")
            self._rows_handle = (directory / "rows.ndjson").open("x", encoding="utf-8")
            self._persist()

    def _elapsed(self):
        elapsed = float(self.clock()) - self.started
        if not math.isfinite(elapsed) or elapsed < 0:
            raise ValueError("Execution clock must be finite and monotonic")
        return elapsed

    def _persist(self):
        if self.output_dir is None:
            return
        value = self.snapshot()
        descriptor, name = tempfile.mkstemp(prefix=".status-", suffix=".json", dir=self.output_dir)
        path = Path(name)
        try:
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(_json_bytes(value) + b"\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(path, self.output_dir / "status.json")
        finally:
            path.unlink(missing_ok=True)

    def _append(self, handle, value):
        if handle is not None:
            handle.write(_json_bytes(_canonical(value)).decode("utf-8") + "\n")
            handle.flush()
            os.fsync(handle.fileno())

    def _stop(self, exception):
        self.finish("partial", error=exception)
        raise exception

    def checkpoint(self):
        if self.status != "running":
            raise ExecutionStopped(f"Execution is {self.status}: {self.reason or 'already finalized'}")
        self.checkpoint_count += 1
        if self.cancelled is not None and self.cancelled():
            self._stop(ExecutionCancelled("Execution cancelled at a cooperative checkpoint"))
        elapsed = self._elapsed()
        if elapsed >= self.budget["max_seconds"]:
            self._stop(BudgetExceeded(f"Session time budget exceeded ({elapsed:g}s >= {self.budget['max_seconds']:g}s)"))
        rss = _peak_rss_bytes()
        if rss is not None and rss > self.budget["max_memory_mb"] * _MB:
            self._stop(BudgetExceeded("Observed process peak RSS exceeds max_memory_mb; completed evidence retained"))

    def reserve_memory(self, name, byte_count, scope="retained imported result estimate"):
        """Reserve explicit long-lived non-frame data before capture/model work.

        This is an estimate, not observed allocation. Reservations intentionally
        add to observed peak-RSS/headroom bounds even when some imported data is
        already resident; a conservative overlap is preferable to unbounded
        campaign inputs silently consuming frame/model workspace.
        """
        self.checkpoint()
        _positive(byte_count, "reserved memory bytes", integer=True, zero=True)
        if not isinstance(name, str) or not name or name in self.memory_reservations:
            raise ValueError("Memory reservation requires a unique nonempty name")
        if not isinstance(scope, str) or not scope:
            raise ValueError("Memory reservation requires an explicit estimate scope")
        prior = sum(item["bytes"] for item in self.memory_reservations.values())
        baseline = max(self._baseline_rss or 0, _peak_rss_bytes() or 0)
        existing = max((plan["memory_plan"]["planned_session_peak_bytes"]
                        for plan in self.plans.values()), default=0)
        proposed = max(existing, baseline + 96 * _MB + prior) + byte_count
        if proposed > self.budget["max_memory_mb"] * _MB:
            self._stop(BudgetExceeded(f"Retained memory reservation {name} exceeds max_memory_mb before further allocation"))
        self.memory_reservations[name] = dict(bytes=byte_count, scope=scope, basis="conservative retained-data estimate")
        for plan in self.plans.values():
            plan["memory_plan"]["planned_session_peak_bytes"] = proposed
            plan["memory_plan"]["additional_retained_reservations_bytes"] = prior + byte_count
        self._append(self._progress_handle, dict(event="memory_reservation", name=name,
                                                reservation=self.memory_reservations[name],
                                                planned_session_peak_bytes=proposed))
        self._persist()
        return dict(self.memory_reservations[name])

    def preflight_capture(self, manifest, run_config, settings, *, source_passes=1):
        """Reserve the complete exact selection before its first pixel/hash read.

        Cache misses need source_passes=3: prehash, measurement, unchanged-input
        posthash. A hit uses fewer passes but never spends beyond this plan.
        Multiple run plans reserve a session-wide source-byte/memory bound.
        """
        self.checkpoint()
        _positive(source_passes, "source_passes", integer=True)
        rid = run_config.get("id")
        if not isinstance(rid, str) or not rid:
            raise ValueError("Execution preflight requires run_config.id")
        if rid in self.plans:
            raise ValueError(f"Run {rid} already has a resource plan")
        if self.output_dir is not None:
            _separate(self.output_dir, _capture_directories(manifest, self._protected_dirs))
        try:
            selected, sampling = _selection(manifest, settings)
            from tracking_capture import _source_seeds
            _source_seeds(run_config, selected[0][0],
                          run_config.get("source_radius_px", 40), rid)
        except (ValueError, OSError) as exc:
            self.finish("partial", error=exc)
            raise
        if len(selected) > self.budget["max_frames"]:
            self._stop(BudgetExceeded(f"Whole capture selection for {rid} needs {len(selected)} frames, exceeding max_frames={self.budget['max_frames']}; no tail truncated"))
        source_bytes = sum(frame["size_bytes"] for frame, _ in selected)
        reserved = source_bytes * source_passes
        already = sum(plan["reserved_source_bytes"] for plan in self.plans.values())
        if already + reserved > self.budget["max_input_mb"] * _MB:
            self._stop(BudgetExceeded(f"Whole capture source-byte preflight for {rid} exceeds session max_input_mb; no frames read or tail truncated"))
        memory = _memory_plan(manifest, run_config, settings, len(selected))
        memories = [plan["memory_plan"] for plan in self.plans.values()] + [memory]
        # Runs execute sequentially, so only this run's transient ROI/frame work
        # is live at once. Earlier runs contribute only data that stays resident:
        # their row/preview/manifest bounds plus explicit retained reservations.
        # The process baseline is fixed at monitor construction, so an earlier
        # run's transient peak can never inflate a later run's plan; the live
        # peak RSS guard in checkpoint() still enforces the real budget.
        retained_rows_previews_manifests = sum(
            item["retained_row_bound_bytes"] + item["retained_preview_bound_bytes"]
            + item["manifest_workspace_bytes"] for item in memories)
        extra_retained = sum(item["bytes"] for item in self.memory_reservations.values())
        retained = retained_rows_previews_manifests + extra_retained
        transient = (memory["mapped_single_frame_bytes"] + memory["bounded_roi_work_bytes"]
                     + memory["model_workspace_bytes"] + memory["hash_buffer_bytes"]
                     + memory["transient_cache_serialization_bytes"])
        baseline = self._baseline_rss or 0
        # Interpreter/NumPy/SciPy import and allocator headroom is explicitly
        # charged, not described as an observed memory measurement.
        planned_peak = baseline + 96 * _MB + retained + transient
        memory["planned_session_peak_bytes"] = planned_peak
        memory["baseline_process_peak_rss_bytes"] = baseline
        memory["allocator_import_headroom_bytes"] = 96 * _MB
        memory["additional_retained_reservations_bytes"] = extra_retained
        memory["retained_session_bytes"] = retained
        memory["retained_rows_previews_manifests_bytes"] = retained_rows_previews_manifests
        memory["current_run_transient_bytes"] = transient
        memory["baseline_basis"] = ("peak RSS at monitor construction; a later run's transient peak is not "
                                    "carried into subsequent plans, and observed RSS is enforced live")
        if planned_peak > self.budget["max_memory_mb"] * _MB:
            self._stop(BudgetExceeded(f"Conservative memory plan for {rid} exceeds max_memory_mb before loading pixels"))
        plan = dict(selected_frame_count=len(selected),
                    selected_frame_indices=[frame["frame_index"] for frame, _ in selected],
                    selected_source_sizes_bytes=[frame["size_bytes"] for frame, _ in selected],
                    source_ids=(["primary"] if "seed_xy" in run_config
                                else [source["id"] for source in run_config["sources"]]),
                    sampling=_canonical(sampling), source_bytes_per_pass=source_bytes,
                    source_passes=source_passes, reserved_source_bytes=reserved,
                    memory_plan=memory)
        self.plans[rid] = plan
        self.runs[rid] = dict(selected_frame_count=len(selected), completed_frame_count=0,
                             completed_frame_indices=[], accepted_rows_by_source={},
                             excluded_rows_by_source={}, cached_frames=0, complete=False)
        self._append(self._progress_handle, dict(event="capture_preflight", run_id=rid, plan=plan))
        self._persist()
        return plan

    def _input_guard(self):
        used = self.accounting["accounted_full_source_bytes"] + self.accounting["hash_stream_bytes"]
        if used > self.budget["max_input_mb"] * _MB:
            self._stop(BudgetExceeded("Actual conservative source accounting exceeds max_input_mb; completed rows retained"))

    def account_hash_bytes(self, count):
        _positive(count, "hash bytes", integer=True, zero=True)
        self.accounting["hash_stream_bytes"] += count
        self._input_guard()

    def account_cache_bytes(self, count):
        _positive(count, "cache artifact bytes", integer=True, zero=True)
        self.accounting["cache_artifact_bytes_read"] += count

    def ensure_memory(self, additional_bytes):
        _positive(additional_bytes, "additional memory", integer=True, zero=True)
        baseline = _peak_rss_bytes() or self._baseline_rss or 0
        if baseline + additional_bytes > self.budget["max_memory_mb"] * _MB:
            self._stop(BudgetExceeded("Cache/model workspace would exceed max_memory_mb before allocation"))

    def progress(self, run_id, event):
        """Commit an entire completed frame BEFORE another time/cancel check.

        A cancellation between frames therefore cannot discard its completed
        source rows. The durable journal is authoritative if status persistence
        is interrupted. input_bytes is logical full-source bytes, not disk I/O.
        """
        if self.status != "running":
            raise ExecutionStopped("Cannot add progress to finalized execution")
        if run_id not in self.plans or not isinstance(event, dict):
            raise ValueError("Progress requires a preflighted run and an event object")
        run, plan = self.runs[run_id], self.plans[run_id]
        expected = run["completed_frame_count"]
        if (expected >= plan["selected_frame_count"] or event.get("selected_index") != expected
                or event.get("frame_index") != plan["selected_frame_indices"][expected]):
            raise ValueError("Frame progress is duplicate, out of order or outside complete planned selection")
        if (event.get("total") != plan["selected_frame_count"] or not isinstance(event.get("rows"), dict)
                or set(event["rows"]) != set(plan["source_ids"])):
            raise ValueError("Frame progress must include total selection and all completed source rows")
        for source_id, row in event["rows"].items():
            if (not isinstance(row, dict) or row.get("frame_index") != event["frame_index"]
                    or row.get("selected_index") != expected or type(row.get("usable")) is not bool):
                raise ValueError("Completed row does not match its frame progress/quality reference")
        reported_bytes = event.get("input_bytes", 0)
        _positive(reported_bytes, "progress.input_bytes", integer=True, zero=True)
        cached = bool(event.get("cached", False))
        if cached and reported_bytes:
            raise ValueError("Cached row replay cannot claim a new measurement pixel read")
        charged_bytes = 0 if cached else plan["selected_source_sizes_bytes"][expected]
        payload = dict(event, event="frame_complete", run_id=run_id,
                       accounted_full_source_bytes=charged_bytes,
                       accounting_basis="Conservative full selected FITS extent; not observed physical disk I/O")
        # One JSON object per frame provides atomic row grouping in the journal;
        # even excluded rows are retained, never just a fitted/accepted subset.
        self._append(self._rows_handle, dict(run_id=run_id, selected_index=expected,
                                            frame_index=event["frame_index"], rows=event["rows"]))
        self._append(self._progress_handle, payload)
        run["completed_frame_count"] += 1
        run["completed_frame_indices"].append(event["frame_index"])
        for source_id, row in event["rows"].items():
            counts = run["accepted_rows_by_source"] if row.get("usable") else run["excluded_rows_by_source"]
            counts[source_id] = counts.get(source_id, 0) + 1
        run["cached_frames"] += int(cached)
        run["complete"] = run["completed_frame_count"] == plan["selected_frame_count"]
        self.accounting["accounted_full_source_bytes"] += charged_bytes
        self._persist()
        self._input_guard()
        self.checkpoint()

    def snapshot(self):
        artifacts = {} if self.output_dir is None else {
            name: str(self.output_dir / filename) for name, filename in
            (("status", "status.json"), ("progress", "progress.ndjson"), ("rows", "rows.ndjson"))}
        return dict(status=self.status, elapsed_s=self._elapsed(), budget=dict(self.budget),
                    reason=self.reason, error=self.error, checkpoint_count=self.checkpoint_count,
                    plans=_canonical(self.plans), runs=_canonical(self.runs),
                    memory_reservations=_canonical(self.memory_reservations),
                    accounting=dict(self.accounting), observed_process_peak_rss_bytes=_peak_rss_bytes(),
                    artifacts=artifacts, cooperative_cancellation=True,
                    limitation="A running native-library call cannot be preempted; checks bound work between frames/model steps")

    def finish(self, status="complete", error=None):
        """Finalize execution; explicit late errors may only downgrade complete.

        Delivery/audit failure after scientific completion still makes the
        overall execution partial. Previously completed rows remain immutable;
        neither partial execution nor measurement work can be reopened.
        """
        if status not in {"complete", "partial"}:
            raise ValueError("Execution final status must be complete or partial")
        if self.status != "running":
            if self.status == "complete" and error is not None:
                self.status = "partial"
                self.reason = str(error)
                self.error = dict(type=type(error).__name__, message=str(error))
                self._persist()
                if self.output_dir is not None:
                    path = self.output_dir / "progress.ndjson"
                    if path.is_symlink():
                        raise ValueError("Refusing late progress append through a changed artifact symlink")
                    with path.open("a", encoding="utf-8") as handle:
                        self._append(handle, dict(event="execution_failure_after_completion", status="partial",
                                                  reason=self.reason, error=self.error))
            return self.snapshot()
        if status == "complete" and error is None:
            self.checkpoint()
        if error is not None:
            status = "partial"
        if status == "complete" and any(not run["complete"] for run in self.runs.values()):
            status = "partial"
            error = ExecutionStopped("Requested frame coverage is incomplete; session cannot be called complete")
        self.status = status
        if error is not None:
            self.reason = str(error)
            self.error = dict(type=type(error).__name__, message=str(error))
        self._append(self._progress_handle, dict(event="execution_finished", status=status,
                                                reason=self.reason, error=self.error))
        self._persist()
        for handle in (self._progress_handle, self._rows_handle):
            if handle is not None and not handle.closed:
                handle.close()
        return self.snapshot()

    def __enter__(self):
        return self

    def __exit__(self, kind, value, traceback):
        self.finish("partial" if kind else "complete", error=value)
        return False


def mark_partial(result, error, execution=None):
    """Mark a caller's existing result in place without discarding completed data."""
    result["status"] = "partial"
    result["completion"] = dict(status="partial", reason=str(error),
                                error_type=type(error).__name__, completed_evidence_preserved=True,
                                success_claims_withheld=True)
    if execution is not None:
        result["execution"] = execution
    return result


def _environment():
    versions, records = {}, {}
    for package in ("numpy", "pillow", "scipy"):
        try:
            distribution = importlib.metadata.distribution(package)
            versions[package] = distribution.version
            record = distribution.read_text("RECORD")
            records[package] = hashlib.sha256(record.encode("utf-8")).hexdigest() if record is not None else None
        except importlib.metadata.PackageNotFoundError:
            versions[package], records[package] = None, None
    return dict(python=sys.version, implementation=platform.python_implementation(),
                platform=platform.platform(), machine=platform.machine(),
                byteorder=sys.byteorder, packages=versions, distribution_record_sha256=records,
                numpy_runtime=dict(version=np.__version__, build=np.show_config(mode="dicts")),
                thread_environment={name: os.environ.get(name) for name in
                                    ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS",
                                     "VECLIB_MAXIMUM_THREADS", "NUMEXPR_NUM_THREADS",
                                     "NPY_BLAS_ORDER", "NPY_LAPACK_ORDER")})


def _hash_file(path, checkpoint=None, account=None):
    digest, count = hashlib.sha256(), 0
    with Path(path).open("rb") as handle:
        while True:
            if checkpoint is not None:
                checkpoint()
            chunk = handle.read(_HASH_CHUNK)
            if not chunk:
                break
            digest.update(chunk)
            count += len(chunk)
            if account is not None:
                account(len(chunk))
    return digest.hexdigest(), count


def _implementation_fingerprints(checkpoint):
    # Fingerprint the actual shared measurement engine and helper in addition to
    # caller snapshots/algorithm IDs. Looking at modules never imports SciPy.
    import tracking_capture
    import tracking_math
    modules = [tracking_capture, tracking_capture.c, tracking_math, sys.modules[__name__]]
    fit_psf = getattr(tracking_capture, "fit_psf", None)
    if fit_psf is not None:
        modules.append(sys.modules[fit_psf.__module__])
    return {str(Path(module.__file__).resolve()): _hash_file(module.__file__, checkpoint)[0]
            for module in modules}


def _fingerprints(manifest, selected, checkpoint, monitor):
    from tracking_capture import _assert_log, _assert_signature, _header
    if checkpoint is not None:
        checkpoint()
    _assert_log(manifest)
    values = []
    for frame, _ in selected:
        if checkpoint is not None:
            checkpoint()
        path = Path(frame["path"])
        _assert_signature(path, frame)
        current = _header(path)
        if any(current[key] != value for key, value in frame.items()
               if key in current and key not in {"usable_time", "exclusion_reason"}):
            raise CacheValidationError(f"{path}: current FITS header differs from manifest")
        digest, count = _hash_file(path, checkpoint, monitor.account_hash_bytes if monitor else None)
        _assert_signature(path, frame)
        if count != frame["size_bytes"]:
            raise CacheValidationError(f"{path}: complete source hash extent changed")
        values.append(dict(path=str(path.resolve()), frame_index=frame["frame_index"],
                           sha256=digest, size_bytes=count,
                           scope="Complete selected FITS bytes: header, raw pixels and padding"))
    _assert_log(manifest)
    return values


def _cache_root(cache_dir, protected_dirs):
    root = _separate(cache_dir, protected_dirs)
    output_markers = ("results.json", "llm_audit.json", "manifest.json", "run.json",
                      "combined_results.json", "motion_summary.json")
    for ancestor in (root, *root.parents):
        if any((ancestor / name).is_file() for name in output_markers):
            raise CacheValidationError("cache_dir must be outside existing analysis/historical output trees")
    if not root.exists():
        root.mkdir(parents=True, exist_ok=False)
    if not root.is_dir():
        raise CacheValidationError("cache_dir must be a dedicated directory")
    marker = root / "cache-format.json"
    expected = dict(format=CACHE_FORMAT, schema_version=CACHE_SCHEMA,
                    purpose="immutable selected-pixel measurement intermediates")
    if not marker.exists():
        if any(root.iterdir()):
            raise CacheValidationError("Unmarked/legacy cache or historical output cannot be reused as cache_dir")
        with marker.open("xb") as handle:
            handle.write(_json_bytes(expected) + b"\n")
    elif marker.is_symlink() or _read_json(marker) != expected:
        raise CacheValidationError("cache_dir has an unsupported cache format; no legacy cache reuse")
    return root


def _pack(value, arrays):
    if isinstance(value, np.ndarray):
        if value.dtype.hasobject or value.dtype.fields or value.dtype.kind not in "biufc":
            raise CacheValidationError("Only plain numeric preview/measurement arrays can be cached; no object/pickle payloads")
        key = f"a{len(arrays):06d}"
        arrays[key] = value
        return {_ARRAY_TAG: key}
    if isinstance(value, np.generic):
        return _pack(value.item(), arrays)
    if isinstance(value, dict):
        if any(not isinstance(key, str) for key in value) or {_ARRAY_TAG, _FLOAT_TAG, _TUPLE_TAG} & set(value):
            raise CacheValidationError("Measurement has nonstring/reserved cache object keys")
        return {key: _pack(item, arrays) for key, item in value.items()}
    if isinstance(value, tuple):
        return {_TUPLE_TAG: [_pack(item, arrays) for item in value]}
    if isinstance(value, list):
        return [_pack(item, arrays) for item in value]
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, float) and not math.isfinite(value):
        return {_FLOAT_TAG: "nan" if math.isnan(value) else "inf" if value > 0 else "-inf"}
    return _canonical(value)


def _unpack(value, arrays, used):
    if isinstance(value, list):
        return [_unpack(item, arrays, used) for item in value]
    if isinstance(value, dict):
        if set(value) == {_ARRAY_TAG}:
            key = value[_ARRAY_TAG]
            if key not in arrays:
                raise CacheValidationError("Cached array reference is unavailable")
            used.add(key)
            return arrays[key]
        if set(value) == {_FLOAT_TAG}:
            if value[_FLOAT_TAG] not in {"nan", "inf", "-inf"}:
                raise CacheValidationError("Invalid cached nonfinite scalar")
            return float(value[_FLOAT_TAG])
        if set(value) == {_TUPLE_TAG}:
            return tuple(_unpack(item, arrays, used) for item in value[_TUPLE_TAG])
        if {_ARRAY_TAG, _FLOAT_TAG, _TUPLE_TAG} & set(value):
            raise CacheValidationError("Invalid cached tagged object")
        return {key: _unpack(item, arrays, used) for key, item in value.items()}
    return value


def _validate_measurement(measurement, run_config, selected, sampling):
    if (not isinstance(measurement, dict) or measurement.get("status") == "partial"
            or measurement.get("complete") is False):
        raise CacheValidationError("Only completed measurement dictionaries may be cached")
    single = "seed_xy" in run_config
    source_ids = ["primary"] if single else [source["id"] for source in run_config["sources"]]
    if measurement.get("mode") != ("single" if single else "multi") or measurement.get("source_ids") != source_ids:
        raise CacheValidationError("Cached source membership/measurement mode differs from declared identities")
    if _canonical(measurement.get("selection")) != _canonical(sampling):
        raise CacheValidationError("Cached measurement selection differs from exact requested coverage")
    sources = {"primary": measurement.get("samples")} if single else measurement.get("source_samples", {})
    if set(sources) != set(source_ids):
        raise CacheValidationError("Completed source trajectories are missing or mismatched")
    for source_id, rows in sources.items():
        if not isinstance(rows, list) or len(rows) != len(selected):
            raise CacheValidationError(f"Cached {source_id} rows do not cover the complete selection")
        for index, (row, (frame, window_index)) in enumerate(zip(rows, selected)):
            if not isinstance(row, dict) or row.get("selected_index") != index or row.get("window_index") != window_index:
                raise CacheValidationError("Cached row selection/window references are inconsistent")
            for key in ("path", "frame_index", "time", "exposure", "gain"):
                if row.get(key) != frame[key]:
                    raise CacheValidationError(f"Cached row {key} differs from current selected metadata")
            if type(row.get("usable")) is not bool:
                raise CacheValidationError("Cached rows require explicit usable/exclusion state")
    if len(measurement.get("source_previews", [])) > 4 * len(source_ids):
        raise CacheValidationError("Cached preview count exceeds conservative source bounds")
    for preview in measurement.get("source_previews", []):
        if not isinstance(preview, dict) or not isinstance(preview.get("pixels"), np.ndarray):
            raise CacheValidationError("Cached preview pixels must remain numeric arrays")
        if preview["pixels"].ndim != 2 or max(preview["pixels"].shape, default=0) > 129:
            raise CacheValidationError("Cached preview exceeds bounded producer dimensions")
    return measurement


def _load_entry(entry, key, identity, checkpoint, monitor):
    try:
        if entry.is_symlink() or not entry.is_dir():
            raise CacheValidationError("Cache entry is not an immutable directory")
        metadata_path = entry / "entry.json"
        if metadata_path.is_symlink() or metadata_path.stat().st_size > 64 * _MB:
            raise CacheValidationError("Unsafe/oversized cache metadata")
        if monitor:
            monitor.ensure_memory(metadata_path.stat().st_size * 8)
        metadata = _read_json(metadata_path)
        if (not isinstance(metadata, dict) or metadata.get("schema_version") != CACHE_SCHEMA or metadata.get("format") != CACHE_FORMAT
                or metadata.get("key") != key or metadata.get("identity") != identity
                or hashlib.sha256(_json_bytes(_canonical(metadata.get("identity")))).hexdigest() != key):
            raise CacheValidationError("Cache canonical identity/key validation failed")
        for name in ("measurement.json", "arrays.npz"):
            path = entry / name
            spec = metadata["artifacts"][name]
            if path.is_symlink() or path.stat().st_size != spec["size_bytes"]:
                raise CacheValidationError(f"Cache {name} extent validation failed")
            digest, count = _hash_file(path, checkpoint, monitor.account_cache_bytes if monitor else None)
            if digest != spec["sha256"]:
                raise CacheValidationError(f"Cache {name} SHA256 validation failed")
        specs = metadata["arrays"]
        total = 0
        for name, spec in specs.items():
            if not name.startswith("a") or not name[1:].isdigit() or len(name) != 7:
                raise CacheValidationError("Unsafe NPZ member identifier")
            dtype = np.dtype(spec["dtype"])
            shape = spec["shape"]
            if (dtype.hasobject or dtype.fields or dtype.kind not in "biufc"
                    or not isinstance(shape, list) or any(type(n) is not int or n < 0 for n in shape)
                    or math.prod(shape) * dtype.itemsize != spec["nbytes"]):
                raise CacheValidationError("Unsafe/invalid NPZ array specification")
            total += spec["nbytes"]
        json_size = metadata["artifacts"]["measurement.json"]["size_bytes"]
        allocation = total * 2 + json_size * 8 + metadata_path.stat().st_size * 8
        if monitor:
            monitor.ensure_memory(allocation)
        elif allocation > 512 * _MB:
            raise CacheValidationError("Cache allocation exceeds default bounded workspace; supply an explicit monitor budget")
        # Only uncompressed numeric NPY members produced by np.savez are valid;
        # their ZIP extents must agree with the JSON bounds before any load.
        with zipfile.ZipFile(entry / "arrays.npz") as archive:
            members = archive.infolist()
            expected = {name + ".npy" for name in specs}
            if len(members) != len(expected) or {member.filename for member in members} != expected:
                raise CacheValidationError("NPZ member list differs from validated array references")
            if any(member.compress_type != zipfile.ZIP_STORED or member.file_size > specs[member.filename[:-4]]["nbytes"] + 65536
                   for member in members):
                raise CacheValidationError("NPZ compression/extent exceeds bounded numeric-array format")
            for member in members:
                spec = specs[member.filename[:-4]]
                with archive.open(member) as handle:
                    version = np.lib.format.read_magic(handle)
                    if version == (1, 0):
                        shape, fortran, dtype = np.lib.format.read_array_header_1_0(handle)
                    elif version == (2, 0):
                        shape, fortran, dtype = np.lib.format.read_array_header_2_0(handle)
                    else:
                        raise CacheValidationError("Unsupported numeric NPY header version")
                    if (list(shape) != spec["shape"] or dtype.str != spec["dtype"]
                            or dtype.hasobject or handle.tell() + spec["nbytes"] != member.file_size):
                        raise CacheValidationError("NPY header/extent differs from bounded array identity")
        arrays = {}
        with np.load(entry / "arrays.npz", allow_pickle=False) as archive:
            for name, spec in specs.items():
                if checkpoint:
                    checkpoint()
                array = archive[name]
                if array.dtype.str != spec["dtype"] or list(array.shape) != spec["shape"] or array.nbytes != spec["nbytes"]:
                    raise CacheValidationError("Loaded NPZ array differs from validated dtype/shape")
                arrays[name] = array
        used = set()
        measurement = _unpack(_read_json(entry / "measurement.json"), arrays, used)
        if used != set(arrays):
            raise CacheValidationError("Unreferenced NPZ arrays are not valid cache evidence")
        return measurement, metadata
    except ExecutionStopped:
        raise
    except (OSError, KeyError, TypeError, ValueError, OverflowError, zipfile.BadZipFile) as exc:
        if isinstance(exc, CacheValidationError):
            raise
        raise CacheValidationError(f"Invalid cache entry {entry}: {exc}") from exc


def _publish_entry(root, key, identity, measurement, checkpoint):
    arrays = {}
    packed = _pack(measurement, arrays)
    stage = Path(tempfile.mkdtemp(prefix=".pending-", dir=root))
    try:
        with (stage / "measurement.json").open("xb") as handle:
            handle.write(_json_bytes(packed) + b"\n")
            handle.flush()
            os.fsync(handle.fileno())
        if checkpoint:
            checkpoint()
        with (stage / "arrays.npz").open("xb") as handle:
            np.savez(handle, **arrays)
            handle.flush()
            os.fsync(handle.fileno())
        artifacts = {}
        for name in ("measurement.json", "arrays.npz"):
            digest, count = _hash_file(stage / name, checkpoint)
            artifacts[name] = dict(sha256=digest, size_bytes=count)
        metadata = dict(format=CACHE_FORMAT, schema_version=CACHE_SCHEMA, key=key,
                        identity=identity, created_utc=datetime.now(timezone.utc).isoformat(),
                        artifacts=artifacts,
                        arrays={name: dict(dtype=array.dtype.str, shape=list(array.shape), nbytes=array.nbytes)
                                for name, array in arrays.items()})
        with (stage / "entry.json").open("xb") as handle:
            handle.write(_json_bytes(metadata) + b"\n")
            handle.flush()
            os.fsync(handle.fileno())
        if checkpoint:
            checkpoint()
        entry = root / key
        try:
            entry.mkdir(exist_ok=False)
        except FileExistsError:
            return entry, False
        # Exclusive directory claim + exclusive hard links: neither an existing
        # file nor a concurrent complete entry is overwritten. entry.json is the
        # final commit marker; interruption is a validation failure, not a hit.
        for name in ("measurement.json", "arrays.npz", "entry.json"):
            os.link(stage / name, entry / name)
        return entry, True
    finally:
        shutil.rmtree(stage)


def _replay_progress(measurement, selected, progress, checkpoint):
    if progress is None:
        return
    sources = measurement.get("source_samples") or {"primary": measurement["samples"]}
    for index, (frame, _) in enumerate(selected):
        if checkpoint:
            checkpoint()
        progress(dict(frame_index=frame["frame_index"], selected_index=index, total=len(selected),
                      rows={source_id: rows[index] for source_id, rows in sources.items()},
                      input_bytes=0, cached=True))


def measurement_cached(cache_dir, manifest, run_config, settings, implementation_signatures,
                       producer, *, environment=None, progress=None, checkpoint=None,
                       protected_dirs=(), monitor=None):
    """Return (measurement, cache_info), streaming producer/replayed row events.

    producer(progress=callback, checkpoint=callback) performs the existing
    measurement pipeline. Caching is strong opt-in: None bypasses cache/hash
    work. An enabled cache requires explicit nonempty implementation signatures
    and verifies all selected complete FITS bytes before every hit. A miss is
    published only after successful measurement and unchanged-input rehash.
    Corrupt entries fail closed and are preserved, never repaired/overwritten.
    """
    if checkpoint is None and monitor is not None:
        checkpoint = monitor.checkpoint
    try:
        if checkpoint:
            checkpoint()
        if cache_dir is None:
            measurement = producer(progress=progress, checkpoint=checkpoint)
            if not isinstance(measurement, dict) or measurement.get("status") == "partial" or measurement.get("complete") is False:
                raise ExecutionStopped("Producer returned partial measurement; completed rows retained")
            if checkpoint:
                checkpoint()
            return measurement, dict(status="disabled", key=None,
                                      scope="No measurement cache requested; no selected-pixel integrity hashes performed here")
        if not isinstance(implementation_signatures, dict) or not implementation_signatures:
            raise ValueError("Opt-in measurement caching requires exact implementation signatures")
        if any(not isinstance(key, str) or not isinstance(value, str) or not value
               for key, value in implementation_signatures.items()):
            raise ValueError("Implementation signatures must be nonempty named version/hash strings")
        selected, sampling = _selection(manifest, settings)
        if monitor is not None:
            plan = monitor.plans.get(run_config.get("id"))
            if plan is None or plan["source_passes"] < 3:
                raise ValueError("Enabled cache requires whole-capture preflight with source_passes=3 before hashing/measurement")
        root = _cache_root(cache_dir, _capture_directories(manifest, protected_dirs))
        fingerprints = _fingerprints(manifest, selected, checkpoint, monitor)
        actual_implementation = _implementation_fingerprints(checkpoint)
        identity = _canonical(dict(format=CACHE_FORMAT, schema_version=CACHE_SCHEMA,
                                   manifest=manifest, run_config=run_config, settings=settings,
                                   selection=sampling, selected_inputs=fingerprints,
                                   implementation=dict(supplied=implementation_signatures,
                                                       actual_measurement=actual_implementation),
                                   environment=dict(runtime=_environment(), supplied=environment or {}),
                                   conventions=dict(coordinates=manifest.get("coordinates"),
                                                    time_basis=manifest.get("time_basis"),
                                                    no_source_reacquisition=True)))
        key = hashlib.sha256(_json_bytes(identity)).hexdigest()
        entry = root / key
        hit = entry.exists()
        if hit:
            measurement, metadata = _load_entry(entry, key, identity, checkpoint, monitor)
            _validate_measurement(measurement, run_config, selected, sampling)
            _replay_progress(measurement, selected, progress, checkpoint)
        else:
            if checkpoint:
                checkpoint()
            measurement = producer(progress=progress, checkpoint=checkpoint)
            _validate_measurement(measurement, run_config, selected, sampling)
            if checkpoint:
                checkpoint()
            if _fingerprints(manifest, selected, checkpoint, monitor) != fingerprints:
                raise CacheValidationError("Selected source content changed during measurement; no cache entry published")
            entry, published = _publish_entry(root, key, identity, measurement, checkpoint)
            if published:
                metadata = _read_json(entry / "entry.json")
            else:
                # A concurrent completed entry must pass the same checks. Keep
                # this producer's completed result/events; never overwrite it.
                _, metadata = _load_entry(entry, key, identity, checkpoint, monitor)
        if checkpoint:
            checkpoint()
        info = dict(status="hit" if hit else "miss", key=key, identity_sha256=key,
                    format=CACHE_FORMAT, selected_inputs=fingerprints,
                    data_integrity=dict(scope="SHA256 of every selected complete FITS file, including raw pixels/header/padding, plus exact manifest/selection/settings/source/algorithm/environment identity",
                                        unselected_pixels_verified=False, physical_disk_io_measured=False),
                    artifacts={name: dict(path=str(entry / name), **spec)
                               for name, spec in metadata["artifacts"].items()},
                    entry_path=str(entry / "entry.json"), previews_preserved=True,
                    accounting_scope="Full source/hash bytes are logical process accounting, not physical OS disk reads")
        return measurement, info
    except BaseException as exc:
        if monitor is not None:
            monitor.finish("partial", error=exc)
        raise
