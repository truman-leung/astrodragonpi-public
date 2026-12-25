"""Job runner: exit-code mapping, state machine, console/log, cancel escalation, input, pruning."""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from tests.pi import support
from tests.pi.fakes import fake_tools


class JobTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.scripts = fake_tools.job_scripts(self.tmp / "scripts")
        fake_tools.install(self.tmp / "bin")
        support.clock_marker(self.tmp / "field")
        self.server = support.Server(self.tmp)

    def tearDown(self):
        self.server.app.close()
        self._tmp.cleanup()

    def test_exit_code_mapping(self):
        expected = {0: "succeeded", 1: "failed", 2: "refused", 3: "failed", 130: "cancelled"}
        for code, state in expected.items():
            with self.subTest(code=code):
                job = self.server.app.jobs.start("capture", [str(self.scripts["exit"]), str(code)])
                done = support.wait_for_job(self.server.app, job.id)
                self.assertEqual(done.state, state)
                self.assertEqual(done.exit_code, code)
                self.assertIsNotNone(done.started_at)
                self.assertIsNotNone(done.ended_at)

    def test_console_log_and_job_shape(self):
        with self.server:
            job = self.server.app.jobs.start("capture", [str(self.scripts["prints"]), "3", "0"])
            done = support.wait_for_job(self.server.app, job.id)
            self.assertEqual(done.state, "succeeded")
            console = (Path(done.dir) / "console.txt").read_text(encoding="utf-8")
            self.assertIn("line 0", console)
            self.assertIn("last line on stderr", console)
            record = done.to_dict()
            for key in ("id", "kind", "params", "state", "exit_code", "started_at", "ended_at",
                        "output_dir", "result", "waiting_for"):
                self.assertIn(key, record)
            self.assertEqual(record["kind"], "capture")
            status, body = self.server.get_json(f"/api/jobs/{job.id}")
            self.assertEqual(status, 200)
            self.assertEqual(body["id"], job.id)
            size = (Path(done.dir) / "console.txt").stat().st_size
            status, log = self.server.get_json(f"/api/jobs/{job.id}/log?from=0")
            self.assertEqual(status, 200)
            self.assertIn("line 2", log["text"])
            self.assertEqual(log["next"], size)
            status, empty = self.server.get_json(f"/api/jobs/{job.id}/log?from={log['next']}")
            self.assertEqual(empty, {"text": "", "next": size})
            events = (Path(done.dir) / "events.ndjson").read_text(encoding="utf-8").splitlines()
            self.assertTrue(any(json.loads(line).get("type") == "state" for line in events))
            self.assertTrue(any(json.loads(line).get("type") == "line" for line in events))

    def test_cancel_escalation_to_sigterm(self):
        with self.server:
            job = self.server.app.jobs.start("slew", [str(self.scripts["stubborn"]), "term"])
            support.wait_until(lambda: "ready" in job.console_text(), what="stub ready")
            started = time.monotonic()
            self.assertTrue(job.cancel("test"))
            done = support.wait_for_job(self.server.app, job.id)
            elapsed = time.monotonic() - started
            self.assertEqual(done.state, "cancelled")
            self.assertEqual(done.exit_code, 0)          # SIGTERM handler exits 0
            self.assertGreaterEqual(elapsed, self.server.app.config.job_cancel_grace_s * 0.8)
            self.assertLess(elapsed, 3.0)
            self.assertFalse(job.cancel("again"))        # already cancelled: no-op

    def test_cancel_escalation_to_sigkill(self):
        with self.server:
            job = self.server.app.jobs.start("slew", [str(self.scripts["stubborn"]), "kill"])
            support.wait_until(lambda: "ready" in job.console_text(), what="stub ready")
            started = time.monotonic()
            job.cancel("test")
            done = support.wait_for_job(self.server.app, job.id)
            elapsed = time.monotonic() - started
            self.assertEqual(done.state, "cancelled")
            self.assertEqual(done.exit_code, -9)
            self.assertGreaterEqual(elapsed, self.server.app.config.job_kill_after_s * 0.8)
            self.assertLess(elapsed, 4.0)

    def test_cancel_interruptible(self):
        with self.server:
            job = self.server.app.jobs.start("capture", [str(self.scripts["stubborn"]), "int"])
            support.wait_until(lambda: "ready" in job.console_text(), what="stub ready")
            started = time.monotonic()
            job.cancel("test")
            done = support.wait_for_job(self.server.app, job.id)
            self.assertEqual(done.state, "cancelled")
            self.assertEqual(done.exit_code, 130)
            self.assertLess(time.monotonic() - started, 1.0)

    def test_waiting_input_and_actions(self):
        cycles = []

        def on_cycle(job, payload):
            cycles.append(payload)
            with open(Path(job.dir) / "control.txt", "a", encoding="utf-8") as handle:
                handle.write("cycle\n")
            job.set_result({"cycles": len(cycles), "payload": payload})
            job.waiting("cycle")

        with self.server:
            job = self.server.app.jobs.start("slew", [str(self.scripts["waits"])],
                                             input_actions={"cycle": on_cycle})
            support.wait_until(lambda: "waiting" in job.console_text(), what="tool waiting")
            job.waiting("cycle")
            status, body = self.server.post_json(f"/api/jobs/{job.id}/input",
                                                 {"action": "cycle", "payload": {"n": 1}})
            self.assertEqual(status, 200)
            self.assertEqual(body["state"], "waiting_input")
            self.assertEqual(body["result"], {"cycles": 1, "payload": {"n": 1}})
            status, body = self.server.post_json(f"/api/jobs/{job.id}/input",
                                                 {"action": "cycle", "payload": {"n": 2}})
            self.assertEqual(status, 200)
            self.assertEqual(body["result"]["cycles"], 2)
            status, body = self.server.post_json(f"/api/jobs/{job.id}/input", {"action": "nope"})
            self.assertEqual(status, 400)
            self.assertEqual(body["error"]["code"], "unknown_action")
            status, body = self.server.post_json(f"/api/jobs/{job.id}/cancel")
            self.assertEqual(status, 202)
            done = support.wait_for_job(self.server.app, job.id)
            self.assertEqual(done.state, "cancelled")

    def test_input_only_while_waiting(self):
        with self.server:
            job = self.server.app.jobs.start("capture", [str(self.scripts["slow"])])
            support.wait_until(lambda: job.state == "running", what="job running")
            status, body = self.server.post_json(f"/api/jobs/{job.id}/input", {"action": "cycle"})
            self.assertEqual(status, 409)
            self.assertEqual(body["error"]["code"], "not_waiting")
            self.assertIn("running", body["error"]["message"])

    def test_unknown_kind_and_job(self):
        with self.server:
            status, body = self.server.post_json("/api/jobs", {"kind": "nope", "params": {}})
            self.assertEqual(status, 400)
            self.assertEqual(body["error"]["code"], "unknown_kind")
            self.assertIn("preflight", body["error"]["detail"]["kinds"])
            status, body = self.server.post_json("/api/jobs/nope/cancel")
            self.assertEqual(status, 404)
            self.assertEqual(body["error"]["code"], "job_not_found")

    def test_active_filter_and_status(self):
        with self.server:
            job = self.server.app.jobs.start("capture", [str(self.scripts["slow"])])
            support.wait_until(lambda: job.state == "running", what="job running")
            status, body = self.server.get_json("/api/jobs?active=1")
            self.assertEqual(status, 200)
            self.assertIn(job.id, [item["id"] for item in body["jobs"]])
            status, status_body = self.server.get_json("/api/status")
            self.assertEqual(status, 200)
            self.assertIn({"id": job.id, "kind": "capture", "state": "running"}, status_body["jobs"])
            job.cancel("test")

    def test_prune_keeps_recent_and_never_touches_other_files(self):
        jobs_root = self.server.app.paths.jobs
        old = jobs_root / "20200101T000000-dead"
        old.mkdir()
        (old / "job.json").write_text(json.dumps({"kind": "capture", "state": "succeeded",
                                                  "ended_at": "2020-01-01T00:00:00Z"}))
        fresh = jobs_root / "20990101T000000-live"
        fresh.mkdir()
        (fresh / "job.json").write_text(json.dumps({"kind": "capture", "state": "succeeded",
                                                    "ended_at": support.adp_app.utc_iso()}))
        keep = jobs_root / "notes.txt"
        keep.write_text("not a job")
        removed = self.server.app.jobs.prune()
        self.assertEqual(removed, 1)
        self.assertFalse(old.exists())
        self.assertTrue(fresh.exists())
        self.assertTrue(keep.exists())

    def test_spawn_failure_releases_locks(self):
        with self.server:
            with self.assertRaises(support.adp_app.ApiError) as caught:
                self.server.app.jobs.start("capture", ["/nonexistent/adp-tool"], locks=("camera",))
            self.assertEqual(caught.exception.status, 500)
            self.assertEqual(caught.exception.code, "spawn_failed")
            self.assertIsNone(self.server.app.locks.holder("camera"))
            self.assertEqual(self.server.app.jobs.list()[0].state, "failed")

    def test_log_bad_offset(self):
        with self.server:
            job = self.server.app.jobs.start("capture", [str(self.scripts["exit"]), "0"])
            support.wait_for_job(self.server.app, job.id)
            status, body = self.server.get_json(f"/api/jobs/{job.id}/log?from=abc")
            self.assertEqual(status, 400)
            self.assertEqual(body["error"]["code"], "bad_request")

    def idle_job(self) -> support.adp_app.Job:
        """A job record without a process, to drive its state by hand."""
        jobs = self.server.app.jobs
        job = support.adp_app.Job(jobs, "capture", ["/bin/true"])
        jobs._jobs[job.id] = job
        return job

    @staticmethod
    def on_disk(job) -> dict:
        return json.loads((job.dir / "job.json").read_text(encoding="utf-8"))

    def test_concurrent_updates_leave_the_newest_state_on_disk(self):
        with self.assertNoLogs("adp_app", level="ERROR"):
            for _ in range(15):
                job = self.idle_job()
                start = threading.Barrier(5)

                def results(worker):
                    start.wait()
                    for step in range(8):
                        job.set_result({"worker": worker, "step": step})

                def states():
                    start.wait()
                    job.set_state("running")
                    job.waiting("cycle")
                    job.set_state("succeeded", exit_code=0)

                threads = [threading.Thread(target=results, args=(n,)) for n in range(4)]
                threads.append(threading.Thread(target=states))
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join(20.0)
                self.assertEqual(job.state, "succeeded")
                self.assertEqual(self.on_disk(job), json.loads(json.dumps(job.to_dict(), default=str)))
                self.assertEqual(list(job.dir.glob(".*")), [])
                self.assertEqual((job.dir / "job.json").stat().st_mode & 0o777, 0o600)

    def test_a_slow_older_write_never_replaces_a_newer_state(self):
        job = self.idle_job()
        write = support.adp_app._write_json_atomic
        entered = threading.Event()

        def slow_first(path, obj):
            if not entered.is_set():
                entered.set()
                time.sleep(0.3)              # a slow card: the terminal state arrives meanwhile
            write(path, obj)

        with mock.patch.object(support.adp_app, "_write_json_atomic", slow_first):
            older = threading.Thread(target=job.set_result, args=({"frames": 1},))
            older.start()
            self.assertTrue(entered.wait(5.0))
            job.set_state("succeeded", exit_code=0)
            older.join(5.0)
        self.assertEqual(self.on_disk(job)["state"], "succeeded")
        self.assertEqual(self.on_disk(job)["result"], {"frames": 1})

    def test_a_failed_write_leaves_the_old_file_and_no_temp_file(self):
        job = self.idle_job()
        with mock.patch.object(support.adp_app.os, "fsync", side_effect=OSError("no space")):
            with self.assertLogs("adp_app", level="ERROR"):
                job.set_state("running")
        self.assertEqual(self.on_disk(job)["state"], "queued")
        self.assertEqual(list(job.dir.glob(".*")), [])

    def test_leftover_temp_files_are_removed_at_start(self):
        job = self.idle_job()
        job.set_state("succeeded", exit_code=0)
        root = self.server.app.paths.root
        self.server.app.state.set("keep", 1)
        stale = [job.dir / ".job.json.tmp", job.dir / ".job.json.ab12cd.tmp",
                 root / ".state.json.ab12cd.tmp"]
        for path in stale:
            path.write_text("{", encoding="utf-8")       # a power cut in the middle of the write
        other = root / ".other.tmp"
        other.write_text("not ours", encoding="utf-8")
        again = support.adp_app.App(self.server.config)
        self.addCleanup(again.close)
        self.assertEqual([path for path in stale if path.exists()], [])
        self.assertTrue(other.exists())
        self.assertEqual(again.jobs.get(job.id).state, "succeeded")
        self.assertEqual(again.state.get("keep"), 1)

    def test_the_sse_job_event_is_flat_and_names_what_it_waits_for(self):
        with self.server:
            job = self.idle_job()
            conn, response = self.server.open_sse()
            try:
                support.wait_until(lambda: self.server.app.events.client_count() == 1,
                                   what="the stream")
                job.set_state("running")
                job.waiting("cycle")
                job._publish("solving")
                job.set_state("succeeded", exit_code=0)
                events = support.read_sse_events(response, count=4, event_name="job")
            finally:
                conn.close()
        base = {"id": job.id, "kind": "capture", "exit_code": None, "waiting_for": None}
        self.assertEqual([json.loads(event["data"]) for event in events], [
            {**base, "state": "running"},
            {**base, "state": "waiting_input", "waiting_for": "cycle"},
            {**base, "state": "waiting_input", "waiting_for": "cycle", "line": "solving"},
            {**base, "state": "succeeded", "exit_code": 0},
        ])


if __name__ == "__main__":
    unittest.main()
