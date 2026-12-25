"""adp_align: the alignment job kinds (capture/slew/watch/align) and the read-only helpers."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import urlencode

from tests.pi import support
from tests.pi.fakes import align_tools
from tests.pi.fakes.fake_indi import FakeIndiServer

import adp_align

OFF = {"MOTION_WEST": "Off", "MOTION_EAST": "Off"}
ATTACK = "x/../../../Astrophotography"      # the review's B1 label (escapes the validation root)


def _today() -> str:
    return time.strftime("%Y-%m-%d", time.localtime())


class AlignModuleTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        align_tools.install(self.tmp / "bin")
        support.clock_marker(self.tmp / "field")
        self.server = support.Server(self.tmp, feature_modules=("adp_align",))
        self.app = self.server.app
        self.watch = self.tmp / "watch"
        self.watch.mkdir()

    def tearDown(self):
        self.server.app.close()
        self._tmp.cleanup()

    # helpers
    def _start(self, kind, params):
        status, body = self.server.post_json("/api/jobs", {"kind": kind, "params": params})
        self.assertEqual(status, 202, body)
        return body["job_id"]

    def _wait_state(self, job_id, state, timeout=10.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            job = self.app.jobs.get(job_id)
            if job is not None and job.state == state:
                return job
            time.sleep(0.02)
        job = self.app.jobs.get(job_id)
        raise AssertionError(f"job {job_id} is {job and job.state}, wanted {state}")

    def _validation_root(self) -> Path:
        return self.tmp / "buffer" / "validation"

    def _capture_burst(self, root, date: str, obj: str, burst: str) -> Path:
        """One ``<date>/<object>/<HHhMMmSSs>`` capture folder with a single frame."""
        burst_dir = Path(root) / date / obj / burst
        burst_dir.mkdir(parents=True, exist_ok=True)
        (burst_dir / f"{obj}__000001__00-00-01__data.fits").write_bytes(b"fits")
        return burst_dir

    # presets
    def test_presets_defaults_and_roundtrip(self):
        with self.server:
            status, body = self.server.get_json("/api/align/presets")
            self.assertEqual(status, 200)
            self.assertEqual(body["presets"]["watch"]["interval"], 240.0)
            self.assertEqual(body["presets"]["align"]["bursts"], 2)

            status, body = self.server.post_json("/api/align/presets", {"preset": "slew", "gain": 300})
            self.assertEqual(status, 200, body)
            self.assertEqual(body["values"]["gain"], 300)

            _, body = self.server.get_json("/api/align/presets")
            self.assertEqual(body["presets"]["slew"]["gain"], 300)
            # other presets keep their own remembered values
            self.assertEqual(body["presets"]["watch"]["gain"], 260)

    def test_presets_unknown_name(self):
        with self.server:
            status, body = self.server.post_json("/api/align/presets", {"preset": "nope"})
            self.assertEqual(status, 400)
            self.assertEqual(body["error"]["code"], "bad_request")

    # capture
    def test_capture_records_result_and_remembers_values(self):
        with self.server:
            job_id = self._start("capture", {"object": "north-1", "preset": "slew", "frames": 4})
            job = support.wait_for_job(self.app, job_id)
            self.assertEqual(job.state, "succeeded")
            self.assertIn("--json", job.argv)
            self.assertEqual(job.argv[1], "north-1")
            self.assertIn("4", job.argv[job.argv.index("--frames") + 1])
            self.assertEqual(len(job.result["bursts"]), 1)
            self.assertEqual(job.result["summary"]["watch_dir"], "/tmp/watch/north-1")
            self.assertEqual(job.params["interval"], 15.0)
            self.assertTrue(job.params["object_dir"].endswith(f"{_today()}/north-1"))
            self.assertTrue(str(job.output_dir).endswith(f"{_today()}/north-1"))
            self.assertTrue(job.params["ledger"].endswith("capture.ndjson"))
            self.assertEqual(self.app.locks.holder("camera"), None)

            _, presets = self.server.get_json("/api/align/presets")
            self.assertEqual(presets["presets"]["slew"]["frames"], 4)

    def test_capture_refusal_passthrough(self):
        align_tools.set_mode(self.tmp / "bin", "capture", "refuse")
        with self.server:
            job_id = self._start("capture", {"object": "north-1"})
            job = support.wait_for_job(self.app, job_id)
            self.assertEqual(job.state, "refused")
            self.assertEqual(job.result["refused"], "refused: /tmp/capture exists")

    def test_capture_unknown_preset(self):
        with self.server:
            status, body = self.server.post_json("/api/jobs", {"kind": "capture",
                                                               "params": {"object": "x", "preset": "zz"}})
            self.assertEqual(status, 400)
            self.assertEqual(body["error"]["code"], "bad_request")

    # labels
    def test_label_proposal_checks_validation_root(self):
        root = self._validation_root()
        (root / f"{_today()}_slew_north-1").mkdir(parents=True)
        (root / f"{_today()}_slew_north-1-2").mkdir()
        with self.server:
            status, body = self.server.get_json("/api/align/labels?preset=slew&object=north-1")
            self.assertEqual(status, 200)
            self.assertEqual(body["label"], "north-1-3")
            self.assertEqual(body["next_label"], "north-1-4")
            self.assertEqual(body["existing"], ["north-1", "north-1-2"])
            self.assertEqual(body["prefix"], "slew")
            self.assertTrue(body["root"].endswith("validation"))

    def test_label_proposal_free_name(self):
        with self.server:
            _, body = self.server.get_json("/api/align/labels?preset=align&object=M57")
            self.assertEqual(body["label"], "M57")
            self.assertEqual(body["next_label"], "M57-2")

    def test_label_proposal_is_always_label_shaped(self):
        # object names may contain spaces, '#' and dots: the proposal must still pass check_label,
        # because the front end posts it straight back as the label of the next job
        with self.server:
            long_name = "L" * 70 + " #1"
            _, body = self.server.get_json(
                "/api/align/labels?" + urlencode({"preset": "slew", "object": long_name}))
            label = body["label"]
            self.assertEqual(adp_align.check_label(label), label)
            self.assertLessEqual(len(label), 64)
            _, body = self.server.get_json(
                "/api/align/labels?" + urlencode({"preset": "slew", "object": ATTACK}))
            self.assertEqual(adp_align.check_label(body["label"]), body["label"])
            # a collision adds -2 without breaking the shape either
            (self._validation_root() / f"{_today()}_slew_{label}").mkdir(parents=True)
            _, body = self.server.get_json(
                "/api/align/labels?" + urlencode({"preset": "slew", "object": long_name}))
            self.assertEqual(adp_align.check_label(body["label"]), body["label"])
            self.assertTrue(body["label"].endswith("-2"))

    # B1: a label is one path segment of the validation directory, so it is checked at every entry
    def test_job_label_must_be_a_safe_path_segment(self):
        raw = self.tmp / "raw"
        raw.mkdir()
        bad = (ATTACK, "..", ".hidden", "-dash", "a\tb", "a/b", "a..b")
        with self.server:
            for kind, params in (("slew", {"watch_dir": str(self.watch)}),
                                 ("watch", {"watch_dir": str(self.watch)}),
                                 ("align", {"raw_dir": str(raw), "blind": True})):
                for label in bad:
                    with self.subTest(kind=kind, label=label):
                        status, body = self.server.post_json(
                            "/api/jobs", {"kind": kind, "params": {**params, "label": label}})
                        self.assertEqual(status, 400, body)
                        self.assertEqual(body["error"]["code"], "bad_request")
                        self.assertEqual(body["error"]["detail"]["label"], label)
            # label-shaped names still work: dots, dashes and plus signs are one path segment
            status, body = self.server.post_json(
                "/api/jobs", {"kind": "slew",
                              "params": {"watch_dir": str(self.watch), "label": "M57-2.1_a+b"}})
            self.assertEqual(status, 202, body)
            job = self._wait_state(body["job_id"], "waiting_input")
            self.assertEqual(job.params["label"], "M57-2.1_a+b")
            self.server.post_json(f"/api/jobs/{job.id}/input", {"action": "quit"})
            support.wait_for_job(self.app, job.id)

    def test_trend_label_reads_stay_inside_the_validation_root(self):
        # The review's attack label resolves to <tmp>/Astrophotography (outside validation_root).
        outside = self.tmp / "Astrophotography"
        outside.mkdir()
        (outside / "latest.json").write_text(json.dumps({"cycle": 99}), encoding="utf-8")
        with self.server:
            for label in (ATTACK, "../..", ".."):
                with self.subTest(label=label):
                    query = urlencode({"preset": "slew", "label": label})
                    status, body = self.server.get_json(f"/api/align/trend?{query}")
                    self.assertEqual(status, 400, body)
                    self.assertEqual(body["error"]["code"], "bad_request")

    # slew
    def test_slew_states_inputs_and_travel(self):
        with self.server:
            self.app.travel.reset()          # only a reset places moves: the START tap comes first
            job_id = self._start("slew", {"watch_dir": str(self.watch), "label": "cyc"})
            job = self._wait_state(job_id, "waiting_input")
            self.assertEqual(job.waiting_for, "cycle")
            # the motion lock is free while the tool waits for a cycle
            self.assertIsNone(self.app.locks.holder("motion"))

            status, body = self.server.post_json(f"/api/jobs/{job_id}/input", {"action": "cycle"})
            self.assertEqual(status, 200, body)
            support.wait_until(lambda: isinstance(job.result, dict)
                               and bool(job.result.get("cycles")), timeout=5.0)
            self.assertEqual(job.result["cycles"][0]["cycle"], 1)
            self.assertEqual(job.result["cycles"][0]["pole_error_deg"], 2.5)
            self.assertEqual(self.app.state.get("travel")["moves_deg"], 6.0)

            job = self._wait_state(job_id, "waiting_input")
            self.assertEqual(job.waiting_for, "cycle")
            self.assertEqual(job.result["position_deg"], 6.0)
            self.server.post_json(f"/api/jobs/{job_id}/input", {"action": "quit"})
            job = support.wait_for_job(self.app, job_id)
            self.assertEqual(job.state, "succeeded")

    def test_slew_input_names_are_exact(self):
        with self.server:
            job_id = self._start("slew", {"watch_dir": str(self.watch), "label": "n2"})
            self._wait_state(job_id, "waiting_input")
            status, body = self.server.post_json(f"/api/jobs/{job_id}/input", {"action": "nope"})
            self.assertEqual(status, 400)
            self.assertEqual(body["error"]["code"], "unknown_action")
            self.assertEqual(body["error"]["detail"]["actions"], ["cycle", "quit"])

    def test_slew_refusal_verbatim_and_next(self):
        align_tools.set_mode(self.tmp / "bin", "slew", "refuse")
        with self.server:
            job_id = self._start("slew", {"watch_dir": str(self.watch), "label": "dup"})
            job = support.wait_for_job(self.app, job_id)
            self.assertEqual(job.state, "refused")
            self.assertEqual(job.result["refused"],
                             "refused: /tmp/slew-out exists; pass --label <new name>")
            self.assertEqual(job.result["next_label"], "watch")
            self.assertEqual(job.result["message"],
                             "refused: /tmp/slew-out exists; pass --label <new name> -- use watch")

    def test_motion_lock_only_while_slewing(self):
        with self.server:
            self.app.travel.reset()          # only a reset places moves: the START tap comes first
            job = self.app.jobs.start("slew", [sys.executable, "-c", "import time; time.sleep(30)"], {})
            control = self.tmp / "ctl"
            events = self.tmp / "ev.ndjson"
            controller = adp_align.SlewController(self.app, job, control, events)

            controller.handle_event({"event": "waiting_cycle", "cycle": 1})
            self.assertEqual(job.state, "waiting_input")
            self.assertEqual(job.waiting_for, "cycle")
            self.assertIsNone(self.app.locks.holder("motion"))

            controller.handle_event({"event": "slewing", "cycle": 1, "direction": "west", "deg": 6.0})
            self.assertEqual(self.app.locks.holder("motion"), f"slew {job.id}")
            self.assertEqual(job.locks, ("motion",))
            self.assertEqual(job.waiting_for, "slewing")

            controller.handle_event({"event": "settling", "cycle": 1})
            self.assertIsNone(self.app.locks.holder("motion"))
            self.assertEqual(job.locks, ())
            self.assertEqual(job.waiting_for, "settling")

            controller.handle_event({"event": "solving", "cycle": 1})
            self.assertEqual(job.waiting_for, "solving")

            controller.handle_event({"event": "cycle_result", "cycle": 1,
                                     "record": {"cycle": 1, "pos_before_deg": 0.0, "pos_after_deg": 6.0,
                                                "reading": {"pole_error_deg": 3.0}, "advice": {"status": "move"}}})
            self.assertEqual(job.result["cycles"][0]["pole_error_deg"], 3.0)
            self.assertEqual(self.app.state.get("travel")["moves_deg"], 6.0)
            # night.alignment (3.2): the Tonight checklist's alignment step gets the reading
            record = self.app.state.get(adp_align.NIGHT_ALIGN_STATE_KEY)
            self.assertEqual(record["pole_error_deg"], 3.0)
            self.assertEqual(record["advice"], "move")
            self.assertEqual(record["job_id"], job.id)
            self.assertEqual(record["boot_id"], support.TEST_BOOT_ID)

            controller.handle_event({"event": "abort", "cycle": 2, "reason": "no fresh A frames"})
            self.assertEqual(job.result["abort"]["reason"], "no fresh A frames")

            controller.cycle()
            controller.quit()
            written = control.read_text(encoding="utf-8").splitlines()
            self.assertEqual(written, ['{"cmd": "cycle"}', '{"cmd": "quit"}'])

            job.cancel("test")
            controller.stop()

    def test_a_failing_alignment_record_does_not_break_the_tailer(self):
        with self.server:
            job = self.app.jobs.start("slew", [sys.executable, "-c", "import time; time.sleep(30)"], {})
            control, events = self.tmp / "ctl-fail", self.tmp / "ev-fail.ndjson"
            controller = adp_align.SlewController(self.app, job, control, events)
            with mock.patch.object(adp_align, "record_alignment", side_effect=RuntimeError("boom")):
                controller.handle_event({"event": "cycle_result", "cycle": 1,
                                         "record": {"cycle": 1, "pos_before_deg": 0.0,
                                                    "pos_after_deg": 0.0,
                                                    "reading": {"pole_error_deg": 2.0},
                                                    "advice": {"status": "move"}}})
            self.assertEqual(job.result["cycles"][0]["pole_error_deg"], 2.0)
            self.assertIsNone(self.app.state.get(adp_align.NIGHT_ALIGN_STATE_KEY))
            job.cancel("test")
            controller.stop()

    def test_record_last_alignment_from_trend_points(self):
        # the watch/align exits use the newest usable reading their run wrote
        adp_align._record_last_alignment(self.app, [
            {"pole_error_deg": None}, {"pole_error_deg": 1.5, "advice": "move"},
            {"pole_error_deg": 0.8, "advice": "aligned"}], "watch-1")
        record = self.app.state.get(adp_align.NIGHT_ALIGN_STATE_KEY)
        self.assertEqual(record["pole_error_deg"], 0.8)
        self.assertEqual(record["advice"], "aligned")
        self.assertEqual(record["job_id"], "watch-1")
        adp_align._record_last_alignment(self.app, [{"pole_error_deg": None}], "watch-2")
        self.assertEqual(self.app.state.get(adp_align.NIGHT_ALIGN_STATE_KEY)["pole_error_deg"], 0.8)
        adp_align._record_last_alignment(self.app, [], "watch-3")
        self.assertEqual(self.app.state.get(adp_align.NIGHT_ALIGN_STATE_KEY)["job_id"], "watch-1")
        self.assertTrue(adp_align.record_alignment(self.app, 0.5, "no_move", "align-1"))
        self.assertEqual(self.app.state.get(adp_align.NIGHT_ALIGN_STATE_KEY)["pole_error_deg"], 0.5)

    def test_watch_exit_records_tonights_alignment(self):
        # the watch preset's cycles.ndjson is the newest reading; the exit writes it for Tonight
        with self.server:
            job_id, _marks = self._watch("w-night")
            out = Path(self.app.jobs.get(job_id).output_dir)
            out.mkdir(parents=True, exist_ok=True)
            (out / "cycles.ndjson").write_text("\n".join([
                json.dumps({"cycle": 1, "started_utc": "2026-11-18T21:50:00Z",
                            "reading": {"pole_error_deg": 1.9, "pole_sigma_deg": 0.1},
                            "advice": {"status": "move", "move": {"heading": {}, "tilt": {}}}}),
                json.dumps({"cycle": 2, "started_utc": "2026-11-18T21:55:00Z",
                            "reading": {"pole_error_deg": 0.6, "pole_sigma_deg": 0.1},
                            "advice": {"status": "aligned"}}),
                json.dumps({"cycle": 3, "started_utc": "2026-11-18T21:56:00Z",
                            "reading": {"pole_error_deg": None}, "advice": {"status": "unavailable"}}),
            ]) + "\n", encoding="utf-8")
            status, _body = self._mark(job_id, "quit")
            self.assertEqual(status, 200)
            job = support.wait_for_job(self.app, job_id)
            self.assertEqual(job.state, "cancelled")            # quit ends a watch job
            record = self.app.state.get(adp_align.NIGHT_ALIGN_STATE_KEY)
            self.assertEqual(record["pole_error_deg"], 0.6)     # the newest usable reading
            self.assertEqual(record["advice"], "aligned")
            self.assertEqual(record["job_id"], job.id)
            self.assertEqual(record["boot_id"], support.TEST_BOOT_ID)
            self.assertTrue(record["at"])

    def test_alignment_record_is_stale_after_a_reboot(self):
        # last night's record must not count tonight: a fresh reading replaces it
        self.assertTrue(adp_align.record_alignment(self.app, 0.9, "aligned", "slew-1"))
        stale = dict(self.app.state.get(adp_align.NIGHT_ALIGN_STATE_KEY), boot_id="an-older-boot")
        self.app.state.set(adp_align.NIGHT_ALIGN_STATE_KEY, stale)
        self.assertTrue(adp_align.record_alignment(self.app, 0.4, "move", "slew-2"))
        record = self.app.state.get(adp_align.NIGHT_ALIGN_STATE_KEY)
        self.assertEqual(record["boot_id"], support.TEST_BOOT_ID)
        self.assertEqual(record["pole_error_deg"], 0.4)
        self.assertEqual(record["advice"], "move")
        self.assertEqual(record["job_id"], "slew-2")
        # no usable reading: nothing written, the previous record stays
        self.assertFalse(adp_align.record_alignment(self.app, None))
        self.assertFalse(adp_align.record_alignment(self.app, float("nan")))
        self.assertEqual(self.app.state.get(adp_align.NIGHT_ALIGN_STATE_KEY), record)

    def test_slew_unknown_watch_dir(self):
        with self.server:
            status, body = self.server.post_json("/api/jobs", {"kind": "slew",
                                                               "params": {"watch_dir": "/no/such/dir"}})
            self.assertEqual(status, 400)
            self.assertEqual(body["error"]["code"], "bad_request")

    def test_slew_unknown_capture_job(self):
        with self.server:
            status, body = self.server.post_json("/api/jobs",
                                                 {"kind": "slew", "params": {"capture_job_id": "nope"}})
            self.assertEqual(status, 404)
            self.assertEqual(body["error"]["code"], "job_not_found")

    def test_slew_cycle_active_tracks_only_a_running_slew_job(self):
        with self.server:
            self.assertFalse(adp_align.slew_cycle_active(self.app))
            watch_id = self._start("watch", {"watch_dir": str(self.watch), "label": "w-act"})
            self._wait_state(watch_id, "waiting_input")
            self.assertFalse(adp_align.slew_cycle_active(self.app))   # a watch job is not a cycle
            self.server.post_json(f"/api/jobs/{watch_id}/input", {"action": "quit"})
            support.wait_for_job(self.app, watch_id)

            job_id = self._start("slew", {"watch_dir": str(self.watch), "label": "s-act"})
            self._wait_state(job_id, "waiting_input")
            self.assertTrue(adp_align.slew_cycle_active(self.app))    # true while the job is alive
            self.server.post_json(f"/api/jobs/{job_id}/input", {"action": "quit"})
            support.wait_for_job(self.app, job_id)
            self.assertFalse(adp_align.slew_cycle_active(self.app))

    def test_slew_controller_does_not_start_a_tailer_after_the_job_ended(self):
        with self.server:
            job = self.app.jobs.start("slew", [sys.executable, "-c", "pass"], {})
            support.wait_for_job(self.app, job.id)
            control, events = self.tmp / "ctl", self.tmp / "ev.ndjson"

            finished = adp_align.SlewController(self.app, job, control, events)
            finished.start()                             # a terminal job gets no tailer thread
            self.assertIsNone(finished._thread)

            stopped = adp_align.SlewController(self.app, job, control, events)
            stopped.stop()                               # a stop before start must stay stopped
            stopped.start()
            self.assertIsNone(stopped._thread)
            stopped.handle_event({"event": "slewing", "cycle": 1})
            self.assertIsNone(self.app.locks.holder("motion"))   # a late event cannot re-acquire it

    # watch
    def test_watch_marks_and_quit(self):
        with self.server:
            job_id = self._start("watch", {"watch_dir": str(self.watch), "label": "w1"})
            job = self._wait_state(job_id, "waiting_input")
            self.assertEqual(job.waiting_for, "marks")
            marks = Path(job.params["marks"])

            self.server.post_json(f"/api/jobs/{job_id}/input", {"action": "mark_slew"})
            support.wait_until(lambda: marks.exists() and "slew" in marks.read_text())
            self.server.post_json(f"/api/jobs/{job_id}/input", {"action": "mark_move"})
            support.wait_until(lambda: len(marks.read_text().splitlines()) == 2)
            self.assertEqual(marks.read_text().splitlines(), ["slew", "move"])
            # the job stayed waiting for marks after each input
            self.assertEqual(job.state, "waiting_input")

            self.server.post_json(f"/api/jobs/{job_id}/input", {"action": "quit"})
            job = support.wait_for_job(self.app, job_id)
            self.assertEqual(job.state, "cancelled")

    def _watch(self, label):
        """Start a watch job waiting for marks; return (job_id, marks path)."""
        job_id = self._start("watch", {"watch_dir": str(self.watch), "label": label})
        job = self._wait_state(job_id, "waiting_input")
        return job_id, Path(job.params["marks"])

    def _mark(self, job_id, action, **body):
        return self.server.post_json(f"/api/jobs/{job_id}/input", {"action": action, **body})

    def _lines(self, marks):
        return marks.read_text().splitlines() if marks.exists() else []

    def test_watch_mark_id_is_idempotent(self):
        with self.server:
            job_id, marks = self._watch("w-idem")
            status, body = self._mark(job_id, "mark_slew", mark_id="tap-1")
            self.assertEqual(status, 200, body)
            self.assertFalse(body["duplicate"])
            self.assertEqual(self._lines(marks), ["slew"])
            # the same mark_id arriving again (a reload, a retry, two phones) appends nothing
            status, body = self._mark(job_id, "mark_slew", mark_id="tap-1")
            self.assertEqual(status, 200, body)
            self.assertTrue(body["duplicate"])
            self.assertEqual(self._lines(marks), ["slew"])
            # the id is remembered per job, whichever kind repeats it
            status, body = self._mark(job_id, "mark_move", mark_id="tap-1")
            self.assertEqual(status, 200, body)
            self.assertTrue(body["duplicate"])
            self.assertEqual(self._lines(marks), ["slew"])
            # a fresh id still records
            status, body = self._mark(job_id, "mark_move", mark_id="tap-2")
            self.assertEqual(status, 200, body)
            self.assertFalse(body["duplicate"])
            self.assertEqual(self._lines(marks), ["slew", "move"])
            self.server.post_json(f"/api/jobs/{job_id}/input", {"action": "quit"})
            support.wait_for_job(self.app, job_id)

    def test_watch_marks_without_id_are_deduped_within_the_window(self):
        with self.server:
            job_id, marks = self._watch("w-nowin")
            status, body = self._mark(job_id, "mark_slew")
            self.assertEqual(status, 200, body)
            self.assertFalse(body["duplicate"])
            status, body = self._mark(job_id, "mark_slew")   # a double tap: same kind, < 2 s
            self.assertEqual(status, 200, body)
            self.assertTrue(body["duplicate"])
            self.assertEqual(self._lines(marks), ["slew"])
            # a different kind is a different mark, even inside the window
            status, body = self._mark(job_id, "mark_move")
            self.assertEqual(status, 200, body)
            self.assertFalse(body["duplicate"])
            self.assertEqual(self._lines(marks), ["slew", "move"])
            # marks minutes apart (window patched away, the real 2 s never lasts a test) both record
            with mock.patch.object(adp_align, "MARK_DUP_WINDOW_S", 0.0):
                status, body = self._mark(job_id, "mark_slew")
                self.assertEqual(status, 200, body)
                self.assertFalse(body["duplicate"])
            self.assertEqual(self._lines(marks), ["slew", "move", "slew"])
            self.server.post_json(f"/api/jobs/{job_id}/input", {"action": "quit"})
            support.wait_for_job(self.app, job_id)

    def test_watch_mark_id_memory_is_bounded(self):
        with self.server:
            job_id, marks = self._watch("w-evict")
            with mock.patch.object(adp_align, "MARK_ID_MEMORY", 1):
                self._mark(job_id, "mark_slew", mark_id="old")
                status, body = self._mark(job_id, "mark_move", mark_id="new")
                self.assertFalse(body["duplicate"])
                # "old" was evicted, so it is no longer seen as a duplicate
                status, body = self._mark(job_id, "mark_slew", mark_id="old")
                self.assertEqual(status, 200, body)
                self.assertFalse(body["duplicate"])
            self.assertEqual(self._lines(marks), ["slew", "move", "slew"])
            self.server.post_json(f"/api/jobs/{job_id}/input", {"action": "quit"})
            support.wait_for_job(self.app, job_id)

    def test_watch_mark_id_format_is_validated(self):
        with self.server:
            job_id, marks = self._watch("w-badid")
            for bad in ("bad id", "x" * 65, "slew/../etc", 7):
                status, body = self._mark(job_id, "mark_slew", mark_id=bad)
                self.assertEqual(status, 400, (bad, body))
                self.assertEqual(body["error"]["code"], "bad_request")
            self.assertEqual(self._lines(marks), [], "a bad mark_id must not append")
            self.server.post_json(f"/api/jobs/{job_id}/input", {"action": "quit"})
            support.wait_for_job(self.app, job_id)

    # align
    def test_align_holds_solver_and_reads_summary(self):
        raw = self.tmp / "raw"
        raw.mkdir()
        out = self._validation_root() / f"{_today()}_field_a1"
        out.mkdir(parents=True)
        (out / "summary.json").write_text(json.dumps({"pairs": {"a->b": {"pole_error_deg": [4.5, 0.1]}}}),
                                          encoding="utf-8")
        align_tools.set_mode(self.tmp / "bin", "align", "sleep")
        with self.server:
            job_id = self._start("align", {"raw_dir": str(raw), "label": "a1", "blind": True})
            support.wait_until(lambda: self.app.locks.holder("solver") is not None, timeout=5.0)
            job = self.app.jobs.get(job_id)
            self.assertEqual(self.app.locks.holder("solver"), f"align {job.id}")
            self.assertIn("--blind", job.argv)
            job = support.wait_for_job(self.app, job_id)
            self.assertEqual(job.state, "succeeded")
            self.assertIsNone(self.app.locks.holder("solver"))
            self.assertEqual(job.result["summary"]["pairs"]["a->b"]["pole_error_deg"], [4.5, 0.1])
            self.assertTrue(any(line.startswith("correction a->b") for line in job.result["corrections"]))
            # night.alignment (3.2): the pair's pole error, as the trend endpoint reads it
            record = self.app.state.get(adp_align.NIGHT_ALIGN_STATE_KEY)
            self.assertEqual(record["pole_error_deg"], 4.5)
            self.assertIsNone(record["advice"])                  # summary pairs carry no advice
            self.assertEqual(record["job_id"], job.id)

    def test_align_needs_hint_or_blind(self):
        raw = self.tmp / "raw"
        raw.mkdir()
        with self.server:
            status, body = self.server.post_json("/api/jobs", {"kind": "align",
                                                               "params": {"raw_dir": str(raw)}})
            self.assertEqual(status, 400)
            self.assertEqual(body["error"]["code"], "bad_request")

    def test_align_hint_argv(self):
        raw = self.tmp / "raw"
        raw.mkdir()
        align_tools.set_mode(self.tmp / "bin", "align", "sleep")
        with self.server:
            job_id = self._start("align", {"raw_dir": str(raw), "label": "h1",
                                           "hint_ra": 5.2917, "hint_dec": 45.943})
            job = self.app.jobs.get(job_id)
            self.assertIn("5.2917", job.argv)
            self.assertIn("45.943", job.argv)
            job.cancel("test")
            support.wait_for_job(self.app, job_id)

    # trend
    def test_trend_from_cycles_ndjson(self):
        out = self._validation_root() / f"{_today()}_slew_tr"
        out.mkdir(parents=True)
        records = [
            {"cycle": 1, "reading": {"pole_error_deg": 4.0, "pole_sigma_deg": 0.1},
             "advice": {"status": "move", "move": {"mm": 4}}, "pos_before_deg": 0.0, "pos_after_deg": 6.0},
            {"cycle": 2, "reading": {"pole_error_deg": 2.0, "pole_sigma_deg": 0.1},
             "advice": {"status": "aligned", "move": None}, "pos_before_deg": 6.0, "pos_after_deg": 12.0},
        ]
        (out / "cycles.ndjson").write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")
        (out / "latest.json").write_text(json.dumps(records[-1]), encoding="utf-8")
        with self.server:
            status, body = self.server.get_json("/api/align/trend?preset=slew&label=tr")
            self.assertEqual(status, 200)
            self.assertTrue(body["exists"])
            self.assertEqual(body["count"], 2)
            self.assertEqual([p["pole_error_deg"] for p in body["points"]], [4.0, 2.0])
            self.assertEqual(body["latest"]["cycle"], 2)

    def test_trend_missing_run_is_empty_not_error(self):
        with self.server:
            status, body = self.server.get_json("/api/align/trend?preset=slew&label=nope")
            self.assertEqual(status, 200)
            self.assertFalse(body["exists"])
            self.assertEqual(body["points"], [])
            # and a missing label is a bad request
            status, body = self.server.get_json("/api/align/trend?preset=slew")
            self.assertEqual(status, 400)

    # hint
    def test_hint_prefill_from_whereami(self):
        with self.server:
            status, body = self.server.get_json("/api/align/hint")
            self.assertEqual(status, 200)
            self.assertIsNone(body["hint"])
            self.app.state.set("whereami.last_solve",
                               {"ra_h": 5.2917, "dec_deg": 45.943, "solved_at": "2026-11-08T05:00:00Z",
                                "mono_s": 123.4})
            status, body = self.server.get_json("/api/align/hint")
            self.assertEqual(body["hint"]["ra_h"], 5.2917)
            self.assertEqual(body["hint"]["dec_deg"], 45.943)
            self.assertIn("stale", body["hint"])

    # folders (GET /api/align/folders, the Timelapse picker)
    def test_folders_lists_objects_newest_first(self):
        root = self.tmp / "buffer"
        self._capture_burst(root, "2026-11-07", "north-1", "21h38m02s")
        self._capture_burst(root, "2026-11-08", "north-2", "00h25m41s")
        newest = self._capture_burst(root, "2026-11-08", "north-2", "00h26m10s")
        self._capture_burst(root, "2026-11-08", "north-3", "01h02m03s")
        # newest_at is the burst folder's mtime: pin it so the result does not depend on today's date
        pinned = 1794115570.0                              # 2026-11-08T05:26:10Z
        os.utime(newest, (pinned, pinned))
        with self.server:
            status, body = self.server.get_json("/api/align/folders")
            self.assertEqual(status, 200)
            folders = body["folders"]
            self.assertEqual([item["object"] for item in folders], ["north-3", "north-2", "north-1"])
            top, second, last = folders
            self.assertEqual(top["date"], "2026-11-08")
            self.assertEqual(top["bursts"], 1)
            self.assertEqual(top["path"], str(root / "2026-11-08" / "north-3"))
            self.assertTrue(top["newest_at"].endswith("Z"))
            self.assertEqual(second["bursts"], 2)          # both burst folders counted
            self.assertEqual(second["newest_at"][:19], "2026-11-08T05:26:10")
            self.assertEqual(last["path"], str(root / "2026-11-07" / "north-1"))

    def test_folders_skips_non_capture_entries(self):
        root = self.tmp / "buffer"
        date_dir = root / "2026-11-08"
        for name in (".dragon-capture-staging", "validation", "ekos", "._meta", ".hidden"):
            (date_dir / name / "whatever").mkdir(parents=True)
        self._capture_burst(root, "2026-11-08", "north-1", "21h38m02s")
        (date_dir / "notes.txt").write_text("x", encoding="utf-8")     # a file, not an object dir
        (root / "2026-11-08_file").mkdir()                             # not a date directory
        (root / ".DS_Store").write_text("x", encoding="utf-8")
        with self.server:
            _, body = self.server.get_json("/api/align/folders")
            self.assertEqual([item["object"] for item in body["folders"]], ["north-1"])

    def test_folders_counts_only_burst_directories_and_nulls_newest_at(self):
        root = self.tmp / "buffer"
        obj = root / "2026-11-08" / "north-1"
        (obj / "21h38m02s").mkdir(parents=True)
        (obj / "21h39m02s").mkdir()
        (obj / "notes").mkdir()                                        # not a burst folder
        (root / "2026-11-08" / "empty" / "staging").mkdir(parents=True)  # no bursts yet
        with self.server:
            _, body = self.server.get_json("/api/align/folders")
            first, second = body["folders"]
            self.assertEqual(first["object"], "north-1")
            self.assertEqual(first["bursts"], 2)
            self.assertTrue(first["newest_at"].endswith("Z"))
            self.assertEqual(second["object"], "empty")
            self.assertEqual(second["bursts"], 0)
            self.assertIsNone(second["newest_at"])

    def test_folders_scans_only_the_most_recent_date_dirs(self):
        root = self.tmp / "buffer"
        for day in range(1, 18):
            self._capture_burst(root, f"2026-11-{day:02d}", "north", "21h00m00s")
        with self.server:
            _, body = self.server.get_json("/api/align/folders?limit=100")
            dates = [item["date"] for item in body["folders"]]
            self.assertEqual(len(dates), 14)
            self.assertEqual(dates[0], "2026-11-17")
            self.assertEqual(dates[-1], "2026-11-04")

    def test_folders_limit_is_clamped(self):
        root = self.tmp / "buffer"
        for day in (7, 8, 9):
            self._capture_burst(root, f"2026-11-0{day}", f"obj-{day}", "21h00m00s")
        with self.server:
            _, body = self.server.get_json("/api/align/folders?limit=0")
            self.assertEqual([item["object"] for item in body["folders"]], ["obj-9"])
            _, body = self.server.get_json("/api/align/folders?limit=1000")
            self.assertEqual(len(body["folders"]), 3)
            _, body = self.server.get_json("/api/align/folders?limit=abc")
            self.assertEqual(len(body["folders"]), 3)                  # the default 20
            _, body = self.server.get_json("/api/align/folders")
            self.assertEqual(len(body["folders"]), 3)

    def test_folders_follow_the_ssd_root_override(self):
        self._capture_burst(self.tmp / "ssd" / "Astrophotography", "2026-11-08", "ssd-obj", "05h00m00s")
        self._capture_burst(self.tmp / "buffer", "2026-11-08", "buffer-obj", "05h00m00s")
        server = support.Server(self.tmp, feature_modules=("adp_align",), ssd_override=True)
        try:
            with server:
                _, body = server.get_json("/api/align/folders")
                self.assertEqual([item["object"] for item in body["folders"]], ["ssd-obj"])
                self.assertTrue(body["folders"][0]["path"].endswith("Astrophotography/2026-11-08/ssd-obj"))
        finally:
            server.app.close()

    def test_routes_registered(self):
        with self.server:
            status, _ = self.server.get_json("/api/align/presets")
            self.assertEqual(status, 200)
            status, _ = self.server.get_json("/api/align/labels?preset=watch&object=x")
            self.assertEqual(status, 200)
            status, _ = self.server.get_json("/api/align/trend?preset=watch&label=zz")
            self.assertEqual(status, 200)
            status, _ = self.server.get_json("/api/align/folders")
            self.assertEqual(status, 200)
            status, _ = self.server.get_json("/api/align/hint")
            self.assertEqual(status, 200)


class HungSsdTests(unittest.TestCase):
    """H12: an SSD that stops answering blocks every access to it; no Align request may touch it."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        align_tools.install(self.tmp / "bin")
        support.clock_marker(self.tmp / "field")
        self.ssd = self.tmp / "ssd"
        self.watch = self.ssd / "Astrophotography" / _today() / "north-1" / "21h00m00s"
        self.watch.mkdir(parents=True)
        self.root = self.ssd / "Astrophotography" / "validation"
        (self.root / f"{_today()}_slew_north-1").mkdir(parents=True)
        self.server = support.Server(self.tmp, feature_modules=("adp_align",), ssd_override=True)
        self.app = self.server.app
        self.addCleanup(self.app.close)
        self.release = threading.Event()
        self.addCleanup(self.release.set)       # before close(): no probe thread is left blocked
        self.touched = []

    def _hang(self):
        """From now on every access under the SSD blocks until ``release``, as on the wedged disk."""
        def guard(real):
            def call(path, *args, **kwargs):
                if Path(os.path.normpath(path)).is_relative_to(self.ssd):
                    self.touched.append(threading.current_thread().name)
                    self.release.wait(30.0)
                return real(path, *args, **kwargs)
            return call

        for owner, names in ((Path, ("is_dir", "iterdir", "stat", "read_text", "open", "mkdir")),
                             (os.path, ("ismount",))):
            for name in names:
                patcher = mock.patch.object(owner, name, guard(getattr(owner, name)))
                patcher.start()
                self.addCleanup(patcher.stop)

    def _assert_only_the_probe_touched_it(self):
        self.assertEqual({name for name in self.touched if name != "probe-storage"}, set())

    def test_every_align_endpoint_answers_while_the_ssd_hangs(self):
        with self.server:
            _, body = self.server.get_json("/api/align/labels?preset=slew&object=north-1")
            self.assertEqual((body["label"], body["root"]), ("north-1-2", str(self.root)))
            self._hang()
            watch = {"watch_dir": str(self.watch), "label": "north-9"}
            raw = {"raw_dir": str(self.watch), "blind": True}
            buffered = {"watch_dir": str(self.tmp / "buffer"), "label": "north-9"}
            calls = [("GET", "/api/align/labels?preset=slew&object=north-1", None),
                     ("GET", "/api/align/folders", None),
                     ("GET", "/api/align/trend?preset=slew&label=north-1", None)]
            calls += [("POST", "/api/jobs", {"kind": kind, "params": params}) for kind, params in
                      (("slew", watch), ("watch", watch), ("align", raw), ("slew", buffered),
                       ("watch", buffered), ("capture", {"object": "north-1"}))]
            for method, path, body in calls:
                with self.subTest(path=path, body=body):
                    began = time.monotonic()
                    status, answer, _, _ = self.server.request(method, path, body)
                    self.assertLess(time.monotonic() - began, 4.0)
                    self.assertEqual((status, answer["error"]["code"]), (503, "storage_stale"), answer)
                    self.assertIn("the SSD is not answering", answer["error"]["message"])
            # what does not need the SSD still works
            for path in ("/api/align/presets", "/api/align/hint"):
                self.assertEqual(self.server.get_json(path)[0], 200)
            self._assert_only_the_probe_touched_it()
            self.assertEqual(self.app.jobs.active(), [])
            align_dir = self.app.paths.root / "align"           # a refused start leaves no control dir
            self.assertEqual(list(align_dir.iterdir()) if align_dir.is_dir() else [], [])
            # the disk answers again: the same labels as before, from the SSD
            self.release.set()
            support.wait_until(lambda: self.app.storage.ssd_state() == "ok", what="the SSD")
            _, body = self.server.get_json("/api/align/labels?preset=slew&object=north-1")
            self.assertEqual((body["label"], body["root"]), ("north-1-2", str(self.root)))

    def test_a_trend_in_the_buffer_is_read_while_the_ssd_hangs(self):
        out = self.tmp / "buffer" / "validation" / "run"
        out.mkdir(parents=True)
        (out / "cycles.ndjson").write_text(
            json.dumps({"cycle": 1, "reading": {"pole_error_deg": 2.0}}) + "\n", encoding="utf-8")
        with self.server:
            self.app.storage.ssd_state()
            job = self.app.jobs.start("slew", ["/bin/echo", "x"], {"label": "run"}, output_dir=out)
            support.wait_for_job(self.app, job.id)
            self._hang()
            status, body = self.server.get_json(f"/api/align/trend?job_id={job.id}")
            self.assertEqual((status, body["exists"], body["count"]), (200, True, 1))
            self._assert_only_the_probe_touched_it()

    def test_a_job_that_ends_while_the_ssd_hangs_still_ends(self):
        with self.server, mock.patch.object(adp_align, "EXIT_SSD_WAIT_S", 0.2):
            status, body = self.server.post_json(
                "/api/jobs", {"kind": "watch", "params": {"watch_dir": str(self.watch), "label": "w1"}})
            self.assertEqual(status, 202, body)
            job_id = body["job_id"]
            support.wait_until(lambda: self.app.jobs.get(job_id).state == "waiting_input", what="marks")
            self._hang()
            self.server.post_json(f"/api/jobs/{job_id}/input", {"action": "quit"})
            job = support.wait_for_job(self.app, job_id)
            self.assertEqual(job.result["output_dir"], str(self.root / f"{_today()}_polarwatch_w1"))
            self._assert_only_the_probe_touched_it()

    def test_a_refusal_keeps_its_line_when_the_next_label_is_unknown(self):
        job = mock.Mock(exit_code=2, id="slew-1")
        job.console_text.return_value = "refused: /x exists\n"
        with mock.patch.object(self.app.storage, "ssd_state", return_value="stale"):
            self.assertEqual(adp_align.refusal_result(self.app, job, "slew", {"object": "north-1"}),
                             {"refused": "refused: /x exists", "next_label": None,
                              "message": "refused: /x exists"})

    def test_an_absent_ssd_means_the_buffer_and_is_not_touched(self):
        # Unplugged: every access to the automount point waits its 10 s device timeout, so a path on
        # it must not be tried either. ssd_state() says "absent" while such a slow probe runs.
        with self.server:
            self._hang()
            for state in ("absent", "no_tree"):
                with mock.patch.object(self.app.storage, "ssd_state", return_value=state):
                    _, body = self.server.get_json("/api/align/labels?preset=slew&object=north-1")
                    self.assertEqual(body["label"], "north-1")
                    self.assertEqual(body["root"], str(self.tmp / "buffer" / "validation"))
                    self.assertEqual(self.server.get_json("/api/align/folders"), (200, {"folders": []}))
            with mock.patch.object(self.app.storage, "ssd_state", return_value="absent"):
                status, body = self.server.post_json(
                    "/api/jobs", {"kind": "slew", "params": {"watch_dir": str(self.watch)}})
                self.assertEqual((status, body["error"]["message"]),
                                 (400, f"{self.watch}: not a directory"))
                job = mock.Mock(kind="slew", params={"label": "old"},
                                output_dir=self.root / f"{_today()}_slew_north-1")
                with mock.patch.object(self.app.jobs, "get", return_value=job):
                    _, body = self.server.get_json("/api/align/trend?job_id=old")
                self.assertEqual((body["exists"], body["points"]), (False, []))
            self._assert_only_the_probe_touched_it()


class SlewStopTests(unittest.TestCase):
    """B4/C9 regression: STOP cancels a slew job while it waits for frames, without any lock held."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        support.clock_marker(self.tmp / "field")
        self.fake = FakeIndiServer().start()
        self.server = support.Server(self.tmp, feature_modules=("adp_align",), indi_port=self.fake.port)
        self.app = self.server.app
        self.watch = self.tmp / "watch"
        self.watch.mkdir()
        align_tools.install(self.tmp / "bin")

    def tearDown(self):
        self.server.app.close()
        self.fake.stop()
        self._tmp.cleanup()

    def test_stop_cancels_a_slew_job_waiting_for_frames(self):
        align_tools.set_mode(self.tmp / "bin", "slew", "frames")
        with self.server:
            support.wait_until(lambda: bool(self.fake.motion_commands()), timeout=5.0,
                               what="startup STOP")
            status, body = self.server.post_json(
                "/api/jobs", {"kind": "slew", "params": {"watch_dir": str(self.watch), "label": "stop"}})
            self.assertEqual(status, 202, body)
            job = self.app.jobs.get(body["job_id"])
            self.assertTrue(job.motion, "a slew job must be a motion job (STOP must cancel it)")
            support.wait_until(lambda: job.state == "waiting_input", timeout=5.0,
                               what="slew waiting for a cycle")
            status, body = self.server.post_json(f"/api/jobs/{job.id}/input", {"action": "cycle"})
            self.assertEqual(status, 200, body)
            support.wait_until(lambda: job.state == "running" and job.waiting_for == "frames A",
                               timeout=5.0, what="waiting for A frames")
            self.assertIsNone(self.app.locks.holder("motion"))   # no lock while waiting for frames

            status, body = self.server.post_json("/api/stop")
            self.assertEqual(status, 200, body)
            self.assertIn(job.id, body["cancelled_jobs"])
            support.wait_until(lambda: job.state == "cancelled", timeout=5.0, what="slew cancelled")
            self.assertEqual(self.fake.last_motion(), OFF)


if __name__ == "__main__":
    unittest.main()
