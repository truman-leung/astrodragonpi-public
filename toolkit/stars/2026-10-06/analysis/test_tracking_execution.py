"""Execution/cache regressions; all captures and artifacts are temporary fixtures.

No archived observation is written. Cancellation and elapsed-time boundaries use
injected deterministic clocks/checkpoints rather than sleep or timing races.
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import numpy as np

from tracking_capture import capture_manifest, measure_capture, select_frames
from tracking_execution import (BudgetExceeded, CacheValidationError, ExecutionCancelled,
                                ExecutionMonitor, ExecutionStopped, mark_partial,
                                measurement_cached, normalize_execution)
from test_tracking_session import fits_frame


class ManualClock:
    def __init__(self, value=0.0):
        self.value = value

    def __call__(self):
        return self.value

    def advance(self, seconds):
        self.value += seconds


class ModePolicies(unittest.TestCase):
    def test_all_modes_have_explicit_budget_and_selection(self):
        expected = {"QUICK": (256, 0, False), "STANDARD": (512, 200, False),
                    "DEEP": (10000, 500, True), "CAMPAIGN": (512, 200, False)}
        for mode, (frames, replicates, dense) in expected.items():
            with self.subTest(mode=mode):
                normalized = normalize_execution(mode.lower())
                self.assertEqual(normalized["mode"], mode)
                self.assertEqual(normalized["budget"]["max_frames"], frames)
                self.assertEqual(normalized["settings"]["bootstrap_replicates"], replicates)
                self.assertEqual(normalized["settings"]["dense"], dense)
                self.assertEqual(normalized["settings"]["samples_per_window"], 16 if mode == "QUICK" else 64)
                for name in ("max_seconds", "max_input_mb", "max_memory_mb"):
                    self.assertGreater(normalized["budget"][name], 0)
                self.assertFalse(normalized["policy"]["implicit_escalation"])

    def test_model_settings_are_preserved_and_base_defaults_filled(self):
        settings = dict(time_series={"allan": True}, field_min_spread_px=25,
                        max_fit_pairs=127, target_px_s=.3)
        result = normalize_execution("STANDARD", settings=settings)
        self.assertEqual(result["settings"]["time_series"], {"allan": True})
        self.assertEqual(result["settings"]["field_min_spread_px"], 25)
        self.assertEqual(result["settings"]["max_fit_pairs"], 127)
        self.assertEqual(result["settings"]["source_velocity_tolerance_px_s"], .3)
        self.assertEqual(result["settings"]["min_window_span_s"], 25)
        self.assertNotIn("mode", settings)

    def test_quick_does_not_escalate_under_explicit_requests(self):
        cases = [(dict(max_frames=257), {}), ({}, dict(dense=True)),
                 ({}, dict(centroid_method="compare")),
                 (dict(bootstrap_replicates=1), {})]
        for budget, settings in cases:
            with self.subTest(budget=budget, settings=settings), self.assertRaises(ValueError):
                normalize_execution("QUICK", budget, settings)

    def test_quick_cap_is_derived_and_recorded_only_when_unsupplied(self):
        derived = normalize_execution("QUICK")
        self.assertEqual(derived["budget"]["max_frames"], 256)
        self.assertEqual(derived["settings"]["max_samples"], 256)
        self.assertTrue(derived["policy"]["sample_cap_derived"])
        self.assertIn("derived", derived["policy"]["sample_cap_basis"])
        explicit_samples = normalize_execution("QUICK", settings={"max_samples": 128})
        self.assertEqual(explicit_samples["settings"]["max_samples"], 128)
        self.assertFalse(explicit_samples["policy"]["sample_cap_derived"])
        explicit_frames = normalize_execution("QUICK", budget={"max_frames": 100})
        self.assertEqual(explicit_frames["budget"]["max_frames"], 100)
        self.assertEqual(explicit_frames["settings"]["max_samples"], 100)
        self.assertFalse(explicit_frames["policy"]["sample_cap_derived"])
        for mode in ("STANDARD", "DEEP", "CAMPAIGN"):
            self.assertFalse(normalize_execution(mode)["policy"]["sample_cap_derived"])

    def test_quick_hard_maximum_still_refuses_a_larger_explicit_cap(self):
        with self.assertRaisesRegex(ValueError, "hard maximum of 256"):
            normalize_execution("QUICK", budget={"max_frames": 257})

    def test_dense_standard_is_explicit_and_deep_cannot_hide_sampling(self):
        self.assertTrue(normalize_execution("STANDARD", settings={"dense": True})["settings"]["dense"])
        with self.assertRaisesRegex(ValueError, "complete dense"):
            normalize_execution("DEEP", settings={"dense": False})
        with self.assertRaisesRegex(ValueError, "exceeds budget"):
            normalize_execution("STANDARD", dict(max_frames=100), dict(max_samples=101))

    def test_stochastic_settings_are_one_authoritative_budget(self):
        result = normalize_execution("STANDARD", dict(seed=91, bootstrap_replicates=23),
                                     dict(seed=91, bootstrap_replicates=23))
        self.assertEqual(result["settings"]["seed"], 91)
        self.assertEqual(result["settings"]["bootstrap_replicates"], 23)
        with self.assertRaisesRegex(ValueError, "must match"):
            normalize_execution("STANDARD", dict(seed=91), dict(seed=90))

    def test_invalid_budget_is_not_silently_coerced(self):
        for budget in ({"max_seconds": float("nan")}, {"max_frames": True},
                       {"seed": 1.2}, {"max_input_mb": 0}, {"unknown_limit": 7}):
            with self.subTest(budget=budget), self.assertRaises(ValueError):
                normalize_execution("STANDARD", budget)


class ExecutionFixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.capture = self.root / "capture"
        self.capture.mkdir()
        y, x = np.mgrid[:128, :128]
        start = datetime(2027, 4, 5, 23, 0, tzinfo=timezone.utc)
        rng = np.random.default_rng(431)
        self.images = []
        for index in range(13):
            image = (1800 + rng.normal(0, 3, x.shape)
                     + 14000 * np.exp(-((x - 64 - .15 * index) ** 2
                                       + (y - 64 + .08 * index) ** 2) / 8))
            self.images.append(image)
            fits_frame(self.capture / f"frame__{index + 1:06d}__data.fits", image,
                       (start + timedelta(seconds=index)).isoformat(), exposure=.1)
        (self.capture / "capture_log.txt").write_text(
            "AstroDMx Capture Log\nApplication = AstroDMx Capture\nFrames Captured = 13\n"
            "Capture Started = 2027/04/05 at 23:00:00\nCapture Ended = 2027/04/05 at 23:00:12\n"
            "Exposure = 0.1 Seconds\nGain = 100\n", encoding="utf-8")
        self.manifest = capture_manifest(self.capture)
        self.run = dict(id="fixture", seed_xy=[64, 64], source_radius_px=8, search_radius_px=24)
        self.settings = dict(mode="QUICK", dense=False, samples_per_window=4, window_s=6.,
                             max_samples=64, min_samples=3, min_window_span_s=3.,
                             target_px_s=.5, source_velocity_tolerance_px_s=.5,
                             max_fit_pairs=64, bootstrap_replicates=0, seed=17,
                             centroid_method="moment")
        self.budget = normalize_execution("QUICK", dict(max_frames=64, max_memory_mb=4096,
                                                        seed=17), self.settings)["budget"]
        self.cache = self.root / "measurement-cache"
        self.signatures = {"producer": "fixture-implementation-v1"}
        self.calls = []

    def tearDown(self):
        self.temp.cleanup()

    def producer(self, *, run=None, settings=None, manifest=None, fail_after=None, before_frame=None):
        """Complete row fixture for testing journals/cache protocol, not inference."""
        run, settings, manifest = run or self.run, settings or self.settings, manifest or self.manifest

        def produce(*, progress=None, checkpoint=None):
            self.calls.append("produce")
            selected, selection = select_frames(manifest, settings)
            seeds = {"primary": run["seed_xy"]} if "seed_xy" in run else {
                source["id"]: source["seed_xy"] for source in run["sources"]}
            samples = {source: [] for source in seeds}
            logical_input_bytes = 0
            for index, (frame, window) in enumerate(selected):
                if before_frame:
                    before_frame(index)
                if checkpoint:
                    checkpoint()
                if fail_after is not None and index >= fail_after:
                    raise RuntimeError("injected producer failure")
                rows = {}
                for source, seed in seeds.items():
                    row = dict(path=frame["path"], frame_index=frame["frame_index"],
                               selected_index=index, window_index=window, time=frame["time"],
                               t_rel_s=frame["time"] - selection["time_origin"],
                               date_obs=frame["date_obs"], exposure=frame["exposure"], gain=frame["gain"],
                               usable=index % 3 != 1, exclusion_reason="fixture_cloud" if index % 3 == 1 else "",
                               x=seed[0] + .1 * index, y=seed[1] - .2 * index,
                               read_pixels=False)
                    samples[source].append(row)
                    rows[source] = row
                logical_input_bytes += frame["size_bytes"]
                if progress:
                    progress(dict(frame_index=frame["frame_index"], selected_index=index,
                                  total=len(selected), rows=rows, input_bytes=logical_input_bytes,
                                  frame_input_bytes=frame["size_bytes"]))
            result = dict(mode="single" if "seed_xy" in run else "multi", source_ids=list(seeds),
                          selection=selection, warnings=["temporary cache protocol row fixture"],
                          source_previews=[dict(pixels=np.arange(99, dtype=np.float32).reshape(9, 11),
                                                source_id=source, frame_index=selected[0][0]["frame_index"])
                                           for source in seeds])
            if "seed_xy" in run:
                result["samples"] = samples["primary"]
            else:
                result["source_samples"] = samples
            return result
        return produce

    def cached(self, *, cache=None, producer=None, run=None, settings=None, manifest=None,
               signatures=None, environment=None, progress=None, monitor=None, checkpoint=None):
        return measurement_cached(self.cache if cache is None else cache,
                                  manifest or self.manifest, run or self.run, settings or self.settings,
                                  signatures or self.signatures,
                                  producer or self.producer(run=run, settings=settings, manifest=manifest),
                                  environment=environment, progress=progress, monitor=monitor,
                                  checkpoint=checkpoint, protected_dirs=(self.capture,))

    def monitor(self, *, name="execution", budget=None, clock=None, started_at=None):
        return ExecutionMonitor(budget or self.budget, self.root / name, clock=clock or ManualClock(),
                                protected_dirs=(self.capture,), started_at=started_at)

    def mutate_selected_pixel(self):
        selected, _ = select_frames(self.manifest, self.settings)
        frame = selected[0][0]
        path = Path(frame["path"])
        stat = path.stat()
        with path.open("r+b") as handle:
            handle.seek(frame["header_bytes"])
            byte = handle.read(1)
            handle.seek(frame["header_bytes"])
            handle.write(bytes([byte[0] ^ 1]))
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        self.assertEqual(path.stat().st_size, frame["size_bytes"])
        self.assertEqual(path.stat().st_mtime_ns, frame["mtime_ns"])

    def journal(self, monitor):
        return [json.loads(line) for line in Path(monitor.snapshot()["artifacts"]["rows"]).read_text().splitlines()]


class ResourceAndPartial(ExecutionFixture):
    def test_frame_coverage_has_terminal_window_and_conservative_memory(self):
        monitor = self.monitor()
        plan = monitor.preflight_capture(self.manifest, self.run, self.settings)
        selected, _ = select_frames(self.manifest, self.settings)
        self.assertEqual(plan["selected_frame_indices"], [frame["frame_index"] for frame, _ in selected])
        self.assertEqual(plan["selected_frame_indices"][0], 0)
        self.assertEqual(plan["selected_frame_indices"][-1], 12)
        self.assertEqual(len(plan["sampling"]["windows"]), 2)
        memory = plan["memory_plan"]
        self.assertEqual(memory["mapped_single_frame_bytes"], 128 * 128 * 2)
        self.assertLess(memory["mapped_single_frame_bytes"], len(selected) * 128 * 128 * 2)
        self.assertGreaterEqual(memory["retained_preview_bound_bytes"], 4 * 129 * 129 * 4)
        self.assertIn("not measured", memory["basis"])
        monitor.finish("partial")

    def test_dense_frame_cap_fails_whole_capture_before_pixels(self):
        budget = dict(self.budget, max_frames=5)
        settings = dict(self.settings, dense=True, max_samples=64)
        monitor = self.monitor(budget=budget)
        with patch("tracking_capture.np.memmap", side_effect=AssertionError("pixel read")):
            with self.assertRaisesRegex(BudgetExceeded, "Whole capture.*no tail truncated"):
                monitor.preflight_capture(self.manifest, self.run, settings)
        self.assertEqual(monitor.snapshot()["status"], "partial")
        self.assertEqual(monitor.snapshot()["accounting"]["accounted_full_source_bytes"], 0)
        self.assertEqual(self.journal(monitor), [])

    def test_selector_cap_refusal_is_partial_not_a_short_success(self):
        monitor = self.monitor()
        with self.assertRaisesRegex(ValueError, "max_samples"):
            monitor.preflight_capture(self.manifest, self.run, dict(self.settings, dense=True, max_samples=5))
        self.assertEqual(monitor.snapshot()["status"], "partial")
        self.assertEqual(self.journal(monitor), [])

    def test_source_byte_cap_is_entire_capture_and_cumulative_session(self):
        selected, _ = select_frames(self.manifest, self.settings)
        extent = sum(frame["size_bytes"] for frame, _ in selected)
        monitor = self.monitor(budget=dict(self.budget, max_input_mb=.75 * extent / 1024 ** 2))
        with self.assertRaisesRegex(BudgetExceeded, "Whole capture source-byte"):
            monitor.preflight_capture(self.manifest, self.run, self.settings)
        self.assertEqual(monitor.snapshot()["accounting"]["hash_stream_bytes"], 0)
        self.assertEqual(self.journal(monitor), [])
        second = self.monitor(name="two-run-execution", budget=dict(self.budget, max_input_mb=1.5 * extent / 1024 ** 2))
        second.preflight_capture(self.manifest, self.run, self.settings)
        with self.assertRaises(BudgetExceeded):
            second.preflight_capture(self.manifest, dict(self.run, id="second"), self.settings)
        self.assertIn("fixture", second.snapshot()["plans"])
        self.assertNotIn("second", second.snapshot()["plans"])

    def test_memory_budget_refuses_before_map_or_source_buffers(self):
        with patch("tracking_execution._peak_rss_bytes", return_value=0):
            monitor = self.monitor(budget=dict(self.budget, max_memory_mb=100))
            with patch("tracking_capture.np.memmap", side_effect=AssertionError("pixel read")):
                with self.assertRaisesRegex(BudgetExceeded, "Conservative memory plan"):
                    monitor.preflight_capture(self.manifest, self.run, self.settings)
            self.assertEqual(monitor.snapshot()["status"], "partial")
            self.assertEqual(self.journal(monitor), [])

    def test_retained_campaign_reservations_join_capture_memory_plan(self):
        with patch("tracking_execution._peak_rss_bytes", return_value=0):
            plain = self.monitor(name="plain-memory")
            plain_plan = plain.preflight_capture(self.manifest, self.run, self.settings)
            reserved = self.monitor(name="campaign-memory")
            bytes_reserved = 64 * 1024 ** 2
            reserved.reserve_memory("campaign_inputs", bytes_reserved, scope="16x validated imported JSON extents")
            plan = reserved.preflight_capture(self.manifest, self.run, self.settings)
            self.assertEqual(plan["memory_plan"]["planned_session_peak_bytes"],
                             plain_plan["memory_plan"]["planned_session_peak_bytes"] + bytes_reserved)
            self.assertEqual(plan["memory_plan"]["additional_retained_reservations_bytes"], bytes_reserved)
            self.assertEqual(reserved.snapshot()["memory_reservations"]["campaign_inputs"]["bytes"], bytes_reserved)
            with self.assertRaisesRegex(ValueError, "unique"):
                reserved.reserve_memory("campaign_inputs", 1)
            plain.finish("partial")
            reserved.finish("partial")

    def test_retained_memory_refusal_marks_partial_before_next_allocation(self):
        with patch("tracking_execution._peak_rss_bytes", return_value=0):
            monitor = self.monitor(budget=dict(self.budget, max_memory_mb=100))
            with self.assertRaisesRegex(BudgetExceeded, "Retained memory reservation"):
                monitor.reserve_memory("oversized_import", 5 * 1024 ** 2)
            self.assertEqual(monitor.snapshot()["status"], "partial")
            self.assertEqual(monitor.snapshot()["memory_reservations"], {})
            self.assertEqual(self.journal(monitor), [])

    def test_injected_cancel_preserves_completed_and_excluded_rows(self):
        monitor = self.monitor()
        monitor.preflight_capture(self.manifest, self.run, self.settings, source_passes=3)
        monitor.cancelled = lambda: monitor.runs["fixture"]["completed_frame_count"] >= 2
        with self.assertRaises(ExecutionCancelled):
            self.cached(monitor=monitor, progress=lambda event: monitor.progress("fixture", event))
        records = self.journal(monitor)
        self.assertEqual(len(records), 2)
        self.assertTrue(records[0]["rows"]["primary"]["usable"])
        self.assertFalse(records[1]["rows"]["primary"]["usable"])
        status = json.loads((monitor.output_dir / "status.json").read_text())
        self.assertEqual(status["status"], "partial")
        self.assertEqual(status["error"]["type"], "ExecutionCancelled")
        self.assertEqual(status["runs"]["fixture"]["completed_frame_count"], 2)
        self.assertFalse(status["runs"]["fixture"]["complete"])
        self.assertEqual(len([path for path in self.cache.iterdir() if path.is_dir()]), 0)
        with self.assertRaises(ExecutionStopped):
            monitor.checkpoint()

    def test_injected_clock_stops_before_next_frame_and_retains_progress(self):
        clock = ManualClock()
        monitor = self.monitor(clock=clock, budget=dict(self.budget, max_seconds=1.))
        monitor.preflight_capture(self.manifest, self.run, self.settings)
        def advance(index):
            if index == 2:
                clock.advance(1.)
        with self.assertRaises(BudgetExceeded):
            measurement_cached(None, self.manifest, self.run, self.settings, {},
                               self.producer(before_frame=advance), monitor=monitor,
                               progress=lambda event: monitor.progress("fixture", event))
        self.assertEqual(len(self.journal(monitor)), 2)
        self.assertEqual(monitor.snapshot()["elapsed_s"], 1.)
        self.assertEqual(monitor.snapshot()["status"], "partial")

    def test_model_checkpoint_can_stop_after_complete_measurement(self):
        clock = ManualClock()
        monitor = self.monitor(clock=clock, budget=dict(self.budget, max_seconds=2.))
        plan = monitor.preflight_capture(self.manifest, self.run, self.settings)
        measurement, _ = measurement_cached(None, self.manifest, self.run, self.settings, {},
                                           self.producer(), monitor=monitor,
                                           progress=lambda event: monitor.progress("fixture", event))
        clock.advance(2.)
        with self.assertRaises(BudgetExceeded) as context:
            monitor.checkpoint()
        result = {"runs": {"fixture": {"measurement": measurement}}, "models": {"completed_model": {"status": "available"}}}
        same = mark_partial(result, context.exception, monitor.snapshot())
        self.assertIs(same, result)
        self.assertIs(result["runs"]["fixture"]["measurement"], measurement)
        self.assertEqual(result["status"], "partial")
        self.assertTrue(result["completion"]["success_claims_withheld"])
        self.assertEqual(len(self.journal(monitor)), plan["selected_frame_count"])
        self.assertTrue(monitor.snapshot()["runs"]["fixture"]["complete"])
        self.assertEqual(monitor.snapshot()["status"], "partial")

    def test_producer_failure_and_incomplete_finish_are_not_success(self):
        monitor = self.monitor()
        monitor.preflight_capture(self.manifest, self.run, self.settings)
        with self.assertRaisesRegex(RuntimeError, "injected producer failure"):
            measurement_cached(None, self.manifest, self.run, self.settings, {},
                               self.producer(fail_after=2), monitor=monitor,
                               progress=lambda event: monitor.progress("fixture", event))
        self.assertEqual(len(self.journal(monitor)), 2)
        self.assertEqual(monitor.snapshot()["error"]["type"], "RuntimeError")
        second = self.monitor(name="incomplete")
        second.preflight_capture(self.manifest, self.run, self.settings)
        self.assertEqual(second.finish()["status"], "partial")
        self.assertEqual(self.journal(second), [])

    def test_late_export_failure_downgrades_saved_completion_without_reopening_rows(self):
        monitor = self.monitor()
        plan = monitor.preflight_capture(self.manifest, self.run, self.settings)
        self.producer()(progress=lambda event: monitor.progress("fixture", event), checkpoint=monitor.checkpoint)
        self.assertEqual(monitor.finish()["status"], "complete")
        completed_rows = (monitor.output_dir / "rows.ndjson").read_bytes()
        self.assertEqual(len(self.journal(monitor)), plan["selected_frame_count"])
        # A downgrade requires an actual error, not a silent state rewrite.
        self.assertEqual(monitor.finish("partial")["status"], "complete")
        failure = RuntimeError("audit export failed after scientific completion")
        partial = monitor.finish("partial", error=failure)
        self.assertEqual(partial["status"], "partial")
        self.assertEqual(partial["error"]["type"], "RuntimeError")
        self.assertEqual(partial["reason"], str(failure))
        saved = json.loads((monitor.output_dir / "status.json").read_text())
        self.assertEqual(saved["status"], "partial")
        self.assertEqual(saved["error"]["message"], str(failure))
        self.assertEqual((monitor.output_dir / "rows.ndjson").read_bytes(), completed_rows)
        events = [json.loads(line) for line in (monitor.output_dir / "progress.ndjson").read_text().splitlines()]
        self.assertEqual(events[-1]["event"], "execution_failure_after_completion")
        self.assertEqual(events[-1]["status"], "partial")
        self.assertEqual(monitor.finish("complete")["status"], "partial")
        self.assertEqual(monitor.finish("partial")["error"], saved["error"])
        with self.assertRaises(ExecutionStopped):
            monitor.checkpoint()
        self.assertEqual((monitor.output_dir / "rows.ndjson").read_bytes(), completed_rows)

    def test_metadata_time_is_included_with_started_at(self):
        clock = ManualClock(30.)
        monitor = self.monitor(clock=clock, started_at=0., budget=dict(self.budget, max_seconds=20.))
        with self.assertRaises(BudgetExceeded):
            monitor.preflight_capture(self.manifest, self.run, self.settings)
        self.assertEqual(monitor.snapshot()["elapsed_s"], 30.)
        self.assertEqual(monitor.snapshot()["plans"], {})
        with self.assertRaisesRegex(ValueError, "started_at"):
            ExecutionMonitor(self.budget, clock=clock, started_at=31.)

    def test_early_monitor_without_output_creates_no_artifacts(self):
        before = {path.relative_to(self.root) for path in self.root.rglob("*")}
        monitor = ExecutionMonitor(self.budget, output_dir=None, clock=ManualClock(),
                                   protected_dirs=(self.capture,))
        monitor.checkpoint()
        self.assertEqual(monitor.snapshot()["artifacts"], {})
        self.assertIsNone(monitor.output_dir)
        monitor.finish("partial")
        self.assertEqual({path.relative_to(self.root) for path in self.root.rglob("*")}, before)

    def test_logical_accounting_never_claims_disk_io(self):
        monitor = self.monitor()
        plan = monitor.preflight_capture(self.manifest, self.run, self.settings)
        self.producer()(progress=lambda event: monitor.progress("fixture", event), checkpoint=monitor.checkpoint)
        state = monitor.finish()
        self.assertEqual(state["status"], "complete")
        self.assertEqual(state["accounting"]["accounted_full_source_bytes"], plan["source_bytes_per_pass"])
        self.assertIsNone(state["accounting"]["physical_disk_read_bytes"])
        self.assertFalse(state["accounting"]["metadata_scan_accounted"])
        self.assertEqual(len(self.journal(monitor)), plan["selected_frame_count"])

    def test_progress_rejects_duplicates_and_missing_source_rows(self):
        monitor = self.monitor()
        plan = monitor.preflight_capture(self.manifest, self.run, self.settings)
        selected, _ = select_frames(self.manifest, self.settings)
        frame = selected[0][0]
        event = dict(frame_index=frame["frame_index"], selected_index=0, total=plan["selected_frame_count"],
                     rows={"primary": dict(frame_index=frame["frame_index"], selected_index=0, usable=True)}, input_bytes=0)
        monitor.progress("fixture", event)
        with self.assertRaisesRegex(ValueError, "duplicate"):
            monitor.progress("fixture", event)
        self.assertEqual(len(self.journal(monitor)), 1)
        monitor.finish("partial")

    def test_execution_never_adopts_capture_or_old_output(self):
        with self.assertRaisesRegex(ValueError, "separate"):
            ExecutionMonitor(self.budget, self.capture / "execution", protected_dirs=(self.capture,))
        self.assertFalse((self.capture / "execution").exists())
        existing = self.root / "historical-output"
        existing.mkdir()
        (existing / "status.json").write_text("preserved history")
        with self.assertRaises(FileExistsError):
            ExecutionMonitor(self.budget, existing)
        self.assertEqual((existing / "status.json").read_text(), "preserved history")


class StrongMeasurementCache(ExecutionFixture):
    def test_opt_out_calls_streaming_producer_without_fingerprints(self):
        events = []
        with patch("tracking_execution._fingerprints", side_effect=AssertionError("unexpected hashing")):
            result, info = measurement_cached(None, self.manifest, self.run, self.settings, {},
                                             self.producer(), progress=events.append)
        self.assertEqual(info["status"], "disabled")
        self.assertEqual(len(result["samples"]), len(events))
        self.assertFalse(self.cache.exists())

    def test_cache_hit_preserves_real_measurement_and_numeric_previews(self):
        def produce(*, progress=None, checkpoint=None):
            self.calls.append("actual_measurement")
            return measure_capture(self.manifest, self.run, self.settings,
                                   progress=progress, checkpoint=checkpoint)
        original, miss = self.cached(producer=produce)
        self.assertEqual(miss["status"], "miss")
        self.assertTrue(any(row["usable"] for row in original["samples"]))
        self.assertGreater(len(original["source_previews"]), 0)
        events = []
        loaded, hit = self.cached(producer=produce, progress=events.append)
        self.assertEqual(hit["status"], "hit")
        self.assertEqual(self.calls, ["actual_measurement"])
        self.assertEqual(loaded["samples"], original["samples"])
        self.assertEqual(loaded["selection"], original["selection"])
        self.assertEqual(len(events), len(original["samples"]))
        self.assertTrue(all(event["cached"] and event["input_bytes"] == 0 for event in events))
        for first, second in zip(original["source_previews"], loaded["source_previews"]):
            np.testing.assert_array_equal(first["pixels"], second["pixels"])
            self.assertEqual(first["pixels"].dtype, second["pixels"].dtype)
        with np.load(hit["artifacts"]["arrays.npz"]["path"], allow_pickle=False) as arrays:
            self.assertTrue(all(not arrays[name].dtype.hasobject for name in arrays.files))
        self.assertFalse(hit["data_integrity"]["unselected_pixels_verified"])
        self.assertFalse(hit["data_integrity"]["physical_disk_io_measured"])

    def test_prediction_math_change_invalidates_real_measurement_without_caller_version_change(self):
        import tracking_math
        helper_path = self.root / "prediction-helper.py"
        original_source = Path(tracking_math.__file__).read_bytes()
        helper_path.write_bytes(original_source)
        original_fit = tracking_math.robust_line

        def produce(*, progress=None, checkpoint=None):
            self.calls.append("actual_measurement")
            return measure_capture(self.manifest, self.run, self.settings,
                                   progress=progress, checkpoint=checkpoint)

        def altered_prediction_fit(t, values, max_pairs=32768):
            fit = dict(original_fit(t, values, max_pairs=max_pairs))
            fit["slopes"] = list(fit["slopes"])
            fit["slopes"][0] += 100.0  # deliberately changed numerical prediction
            return fit

        # Only temporary helper bytes and an injected numerical implementation
        # change. Input pixels/settings/caller signatures remain identical.
        with patch.object(tracking_math, "__file__", str(helper_path)):
            original, first = self.cached(producer=produce)
            self.assertGreaterEqual(sum(row["usable"] for row in original["samples"]), 4)
            _, unchanged = self.cached(producer=produce)
            self.assertEqual(unchanged["status"], "hit")
            helper_path.write_bytes(original_source + b"\n# injected prediction-helper revision B\n")
            with patch.object(tracking_math, "robust_line", altered_prediction_fit):
                changed, second = self.cached(producer=produce)
                reused, third = self.cached(producer=produce)
            self.assertEqual(second["status"], "miss")
            self.assertNotEqual(second["key"], first["key"])
            self.assertEqual(third["status"], "hit")
            self.assertEqual(self.calls, ["actual_measurement", "actual_measurement"])
            self.assertEqual(reused["samples"], changed["samples"])
            self.assertLess(sum(row["usable"] for row in changed["samples"]),
                            sum(row["usable"] for row in original["samples"]))
            differences = [abs(after["predicted_xy"][0] - before["predicted_xy"][0])
                           for before, after in zip(original["samples"], changed["samples"])]
            self.assertGreater(max(differences), 10.)

    def test_same_size_mtime_pixel_mutation_invalidates_cache(self):
        _, first = self.cached()
        entry = Path(first["entry_path"])
        preserved = {path.name: path.read_bytes() for path in entry.parent.iterdir()}
        self.mutate_selected_pixel()
        _, changed = self.cached()
        self.assertEqual(changed["status"], "miss")
        self.assertNotEqual(changed["key"], first["key"])
        self.assertNotEqual(changed["selected_inputs"][0]["sha256"], first["selected_inputs"][0]["sha256"])
        self.assertEqual(len(self.calls), 2)
        for name, value in preserved.items():
            self.assertEqual((entry.parent / name).read_bytes(), value)

    def test_unselected_pixels_are_explicitly_outside_hash_scope(self):
        _, first = self.cached()
        selected, _ = select_frames(self.manifest, self.settings)
        indices = {frame["frame_index"] for frame, _ in selected}
        frame = next(row for row in self.manifest["frames"] if row["frame_index"] not in indices)
        path = Path(frame["path"])
        stat = path.stat()
        with path.open("r+b") as handle:
            handle.seek(frame["header_bytes"])
            byte = handle.read(1)
            handle.seek(frame["header_bytes"])
            handle.write(bytes([byte[0] ^ 1]))
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        _, reused = self.cached()
        self.assertEqual(reused["status"], "hit")
        self.assertEqual(reused["key"], first["key"])
        self.assertFalse(reused["data_integrity"]["unselected_pixels_verified"])
        self.assertEqual(len(self.calls), 1)

    def test_actual_measurement_sources_are_hashed_in_identity(self):
        _, info = self.cached()
        identity = json.loads(Path(info["entry_path"]).read_text())["identity"]
        snapshots = identity["implementation"]["actual_measurement"]
        self.assertTrue({"tracking_capture.py", "tracking_execution.py", "check_oct09.py",
                         "tracking_psf.py", "tracking_math.py"}
                        <= {Path(path).name for path in snapshots})
        for path, digest in snapshots.items():
            self.assertEqual(hashlib.sha256(Path(path).read_bytes()).hexdigest(), digest)

    def test_settings_seed_source_version_environment_and_selection_change_key(self):
        _, first = self.cached()
        changes = [dict(settings=dict(self.settings, seed=18)),
                   dict(settings=dict(self.settings, source_velocity_tolerance_px_s=.6)),
                   dict(settings=dict(self.settings, samples_per_window=3)),
                   dict(run=dict(self.run, seed_xy=[65, 64])),
                   dict(signatures={"producer": "fixture-implementation-v2"}),
                   dict(environment={"numeric_library_build": "independent-runtime-B"})]
        keys = {first["key"]}
        for change in changes:
            with self.subTest(change=change):
                _, info = self.cached(**change)
                self.assertEqual(info["status"], "miss")
                self.assertNotIn(info["key"], keys)
                keys.add(info["key"])
        self.assertEqual(len(keys), len(changes) + 1)

    def test_canonical_object_order_does_not_change_identity(self):
        _, first = self.cached()
        _, second = self.cached(settings=dict(reversed(list(self.settings.items()))),
                                run=dict(reversed(list(self.run.items()))))
        self.assertEqual(first["key"], second["key"])
        self.assertEqual(second["status"], "hit")
        self.assertEqual(len(self.calls), 1)
        identity = json.loads(Path(second["entry_path"]).read_text())["identity"]
        encoded = json.dumps(identity, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                             allow_nan=False).encode("utf-8")
        self.assertEqual(hashlib.sha256(encoded).hexdigest(), second["key"])

    def test_header_and_midpoint_changes_require_new_validated_manifest(self):
        _, first = self.cached()
        frame = self.manifest["frames"][0]
        fits_frame(Path(frame["path"]), self.images[0], frame["date_obs"], exposure=.2)
        with self.assertRaises(ValueError):
            self.cached()
        fresh = capture_manifest(self.capture)
        self.assertNotEqual(fresh["frames"][0]["time"], frame["time"])
        _, changed = self.cached(manifest=fresh)
        self.assertEqual(changed["status"], "miss")
        self.assertNotEqual(changed["key"], first["key"])

    def test_multi_source_rows_membership_and_previews_survive_reuse(self):
        run = dict(id="fixture", sources=[dict(id="left", seed_xy=[40, 64]),
                                         dict(id="right", seed_xy=[88, 64])],
                   source_radius_px=8, search_radius_px=24)
        original, _ = self.cached(run=run)
        loaded, info = self.cached(run=run)
        self.assertEqual(info["status"], "hit")
        self.assertEqual(loaded["source_samples"], original["source_samples"])
        self.assertEqual(loaded["source_ids"], ["left", "right"])
        self.assertEqual(len(loaded["source_previews"]), 2)
        for preview in loaded["source_previews"]:
            np.testing.assert_array_equal(preview["pixels"], np.arange(99, dtype=np.float32).reshape(9, 11))

    def test_reuse_rechecks_selected_bytes_and_reports_cache_accounting(self):
        self.cached()
        monitor = self.monitor()
        plan = monitor.preflight_capture(self.manifest, self.run, self.settings, source_passes=3)
        _, info = self.cached(monitor=monitor, progress=lambda event: monitor.progress("fixture", event))
        state = monitor.finish()
        self.assertEqual(info["status"], "hit")
        self.assertEqual(state["status"], "complete")
        self.assertEqual(state["accounting"]["hash_stream_bytes"], plan["source_bytes_per_pass"])
        self.assertEqual(state["accounting"]["accounted_full_source_bytes"], 0)
        self.assertGreater(state["accounting"]["cache_artifact_bytes_read"], 0)
        self.assertEqual(state["runs"]["fixture"]["cached_frames"], plan["selected_frame_count"])
        self.assertIsNone(state["accounting"]["physical_disk_read_bytes"])

    def test_enabled_cache_requires_complete_three_pass_preflight(self):
        monitor = self.monitor()
        monitor.preflight_capture(self.manifest, self.run, self.settings)
        with self.assertRaisesRegex(ValueError, "source_passes=3"):
            self.cached(monitor=monitor)
        self.assertFalse(self.cache.exists())
        self.assertEqual(monitor.snapshot()["status"], "partial")
        self.assertEqual(monitor.snapshot()["accounting"]["hash_stream_bytes"], 0)

    def test_no_capture_historical_or_legacy_cache_writes(self):
        with self.assertRaisesRegex(ValueError, "separate"):
            self.cached(cache=self.capture / "cache")
        self.assertFalse((self.capture / "cache").exists())
        legacy = self.root / "legacy-cache"
        legacy.mkdir()
        old = legacy / "old-measurements.json"
        old.write_bytes(b"preserved old evidence")
        with self.assertRaisesRegex(CacheValidationError, "legacy"):
            self.cached(cache=legacy)
        self.assertEqual(old.read_bytes(), b"preserved old evidence")
        self.assertFalse((legacy / "cache-format.json").exists())
        historical = self.root / "historical-analysis"
        historical.mkdir()
        historical_result = historical / "results.json"
        historical_result.write_bytes(b"preserved historical results")
        with self.assertRaisesRegex(CacheValidationError, "historical output trees"):
            self.cached(cache=historical / "new-cache")
        self.assertFalse((historical / "new-cache").exists())
        self.assertEqual(historical_result.read_bytes(), b"preserved historical results")

    def test_corrupt_canonical_key_and_artifact_fail_closed_without_repair(self):
        _, info = self.cached()
        path = Path(info["entry_path"])
        metadata = json.loads(path.read_text())
        metadata["identity"]["settings"]["seed"] += 1
        tampered = json.dumps(metadata).encode()
        path.write_bytes(tampered)
        with self.assertRaisesRegex(CacheValidationError, "identity/key"):
            self.cached()
        self.assertEqual(path.read_bytes(), tampered)
        self.assertEqual(len(self.calls), 1)
        # Separate fresh cache isolates artifact corruption from identity damage.
        _, valid = self.cached(cache=self.root / "artifact-cache")
        artifact = Path(valid["artifacts"]["measurement.json"]["path"])
        altered = b" " + artifact.read_bytes()
        artifact.write_bytes(altered)
        with self.assertRaisesRegex(CacheValidationError, "extent validation"):
            self.cached(cache=self.root / "artifact-cache")
        self.assertEqual(artifact.read_bytes(), altered)

    def test_npz_header_is_validated_before_any_array_allocation(self):
        _, info = self.cached()
        entry_path = Path(info["entry_path"])
        metadata = json.loads(entry_path.read_text())
        array_path = Path(info["artifacts"]["arrays.npz"]["path"])
        # A modified artifact checksum alone cannot authorize a mismatched NPY
        # header. Its bounded JSON shape must match before np.load is reached.
        np.savez(array_path, a000000=np.zeros((12, 12), dtype=np.float32))
        metadata["artifacts"]["arrays.npz"] = dict(size_bytes=array_path.stat().st_size,
                                                   sha256=hashlib.sha256(array_path.read_bytes()).hexdigest())
        entry_path.write_text(json.dumps(metadata))
        with patch("tracking_execution.np.load", side_effect=AssertionError("array allocation occurred")):
            with self.assertRaisesRegex(CacheValidationError, "NPY header/extent"):
                self.cached()

    def test_object_arrays_are_never_pickled(self):
        produce = self.producer()
        def unsafe(*, progress=None, checkpoint=None):
            result = produce(progress=progress, checkpoint=checkpoint)
            result["source_previews"][0]["pixels"] = np.array([[{"unsafe": "object"}]], dtype=object)
            return result
        with self.assertRaisesRegex(CacheValidationError, "no object/pickle"):
            self.cached(producer=unsafe)
        self.assertEqual([path for path in self.cache.iterdir() if path.is_dir()], [])

    def test_changed_during_producer_preserves_rows_but_publishes_no_cache(self):
        monitor = self.monitor()
        plan = monitor.preflight_capture(self.manifest, self.run, self.settings, source_passes=3)
        produce = self.producer()
        def changing(*, progress=None, checkpoint=None):
            result = produce(progress=progress, checkpoint=checkpoint)
            self.mutate_selected_pixel()
            return result
        with self.assertRaisesRegex(CacheValidationError, "changed during measurement"):
            self.cached(producer=changing, monitor=monitor,
                        progress=lambda event: monitor.progress("fixture", event))
        self.assertEqual(monitor.snapshot()["status"], "partial")
        self.assertEqual(len(self.journal(monitor)), plan["selected_frame_count"])
        self.assertEqual([path for path in self.cache.iterdir() if path.is_dir()], [])

    def test_partial_rows_cannot_be_published_as_complete_cache(self):
        produce = self.producer()
        def incomplete(*, progress=None, checkpoint=None):
            result = produce(progress=progress, checkpoint=checkpoint)
            result["samples"].pop()
            return result
        with self.assertRaisesRegex(CacheValidationError, "complete selection"):
            self.cached(producer=incomplete)
        self.assertEqual([path for path in self.cache.iterdir() if path.is_dir()], [])


def synthetic_manifest(directory, width, height, count, span_s):
    """Metadata-only manifest shaped like a real large-frame capture.

    Preflight selects and plans from metadata alone, so no FITS file needs to
    exist and no pixel map is ever opened. Timestamps span the requested capture.
    """
    frames = [dict(path=f"{directory}/frame_{index:06d}.fits", frame_index=index,
                   size_bytes=width * height * 2, width=width, height=height,
                   time=span_s * index / max(1, count - 1),
                   date_obs=f"2027-05-01T00:00:{index:02d}+00:00", exposure=.05,
                   gain=100, usable_time=True) for index in range(count)]
    return dict(directory=str(directory), frames=frames)


class SequentialQuickBudget(unittest.TestCase):
    """QUICK derived reads and the per-run memory plan for sequential runs."""

    WIDTH, HEIGHT = 3856, 2180
    RADII = dict(source_radius_px=80, search_radius_px=160)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        normalized = normalize_execution("QUICK")
        self.settings = normalized["settings"]
        self.budget = normalized["budget"]

    def tearDown(self):
        self.temp.cleanup()

    def manifest(self, name, count=20, span_s=60.0):
        return synthetic_manifest(self.root / name, self.WIDTH, self.HEIGHT, count, span_s)

    def monitor(self, *, name="execution", budget=None, peak=0):
        with patch("tracking_execution._peak_rss_bytes", return_value=peak):
            return ExecutionMonitor(budget or self.budget, self.root / name,
                                    clock=lambda: 0.0, cancelled=lambda: False)

    def test_quick_default_derives_reads_for_a_multi_window_recording(self):
        manifest = self.manifest("long", count=168, span_s=300.3)
        selected, _ = select_frames(manifest, self.settings)
        # The recording needs more than the old 128 default but within the 256 hard cap.
        self.assertGreater(len(selected), 128)
        self.assertLessEqual(len(selected), 256)
        monitor = self.monitor()
        with patch("tracking_capture.np.memmap", side_effect=AssertionError("pixel read")):
            plan = monitor.preflight_capture(manifest, dict(id="long", seed_xy=[1000, 1000], **self.RADII),
                                             self.settings)
        self.assertEqual(plan["selected_frame_count"], len(selected))
        self.assertEqual(monitor.snapshot()["status"], "running")
        monitor.finish("partial")

    def test_recording_needing_more_than_the_hard_maximum_errors_without_truncation(self):
        manifest = self.manifest("huge", count=640, span_s=960.0)
        monitor = self.monitor()
        with patch("tracking_capture.np.memmap", side_effect=AssertionError("pixel read")):
            with self.assertRaisesRegex(ValueError, "max_samples=256"):
                monitor.preflight_capture(manifest, dict(id="huge", seed_xy=[1000, 1000], **self.RADII),
                                          self.settings)
        self.assertEqual(monitor.snapshot()["status"], "partial")
        self.assertEqual(monitor.snapshot()["accounting"]["accounted_full_source_bytes"], 0)

    def test_explicit_quick_cap_still_refuses_insufficient_reads(self):
        manifest = self.manifest("long", count=168, span_s=300.3)
        monitor = self.monitor()
        with patch("tracking_capture.np.memmap", side_effect=AssertionError("pixel read")):
            with self.assertRaisesRegex(ValueError, "max_samples"):
                monitor.preflight_capture(manifest, dict(id="long", seed_xy=[1000, 1000], **self.RADII),
                                          dict(self.settings, max_samples=128))
        self.assertEqual(monitor.snapshot()["status"], "partial")
        self.assertEqual(monitor.snapshot()["accounting"]["accounted_full_source_bytes"], 0)

    def test_tiny_budget_refuses_before_any_pixel_read(self):
        manifest = self.manifest("tiny", count=20, span_s=60.0)
        monitor = self.monitor(budget=dict(self.budget, max_memory_mb=64))
        with patch("tracking_capture.np.memmap", side_effect=AssertionError("pixel read")):
            with self.assertRaisesRegex(BudgetExceeded, "Conservative memory plan|Observed process peak RSS"):
                monitor.preflight_capture(manifest, dict(id="tiny", seed_xy=[1000, 1000], **self.RADII),
                                          self.settings)
        self.assertEqual(monitor.snapshot()["status"], "partial")
        self.assertEqual(monitor.snapshot()["accounting"]["accounted_full_source_bytes"], 0)

    def test_sequential_runs_do_not_accumulate_transient_memory(self):
        manifests = {f"cap{index}": self.manifest(f"cap{index}", count=20, span_s=60.0) for index in range(8)}
        monitor = self.monitor(peak=0)
        peaks, retained, transients = [], [], []
        # A large live peak RSS must not inflate later plans: only the fixed
        # construction baseline and genuinely retained data belong in the plan.
        with patch("tracking_execution._peak_rss_bytes", return_value=300 * 1024 * 1024):
            for name, manifest in manifests.items():
                plan = monitor.preflight_capture(manifest, dict(id=name, seed_xy=[1000, 1000], **self.RADII),
                                                 self.settings)
                memory = plan["memory_plan"]
                self.assertEqual(memory["baseline_process_peak_rss_bytes"], 0)
                peaks.append(memory["planned_session_peak_bytes"])
                retained.append(memory["retained_session_bytes"])
                transients.append(memory["current_run_transient_bytes"])
        self.assertEqual(len(peaks), 8)
        self.assertLess(max(peaks), self.budget["max_memory_mb"] * 1024 * 1024)
        self.assertEqual(len(set(transients)), 1)  # transient work is per run, never summed
        for index in range(1, 8):
            self.assertEqual(peaks[index] - peaks[index - 1], retained[index] - retained[index - 1])
        monitor.finish("partial")

    def test_small_radius_run_plans_less_roi_than_large_radius(self):
        manifest = self.manifest("radii", count=20, span_s=60.0)
        small_monitor = self.monitor(name="small")
        small = small_monitor.preflight_capture(
            manifest, dict(id="small", seed_xy=[1000, 1000], source_radius_px=10,
                           search_radius_px=40), self.settings)
        large_monitor = self.monitor(name="large")
        large = large_monitor.preflight_capture(
            manifest, dict(id="large", seed_xy=[1000, 1000], **self.RADII), self.settings)
        self.assertLess(small["memory_plan"]["bounded_roi_work_bytes"],
                        large["memory_plan"]["bounded_roi_work_bytes"])
        small_monitor.finish("partial")
        large_monitor.finish("partial")


if __name__ == "__main__":
    unittest.main()
