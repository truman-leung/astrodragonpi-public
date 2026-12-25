"""adp_preview: sequence-frame preview endpoints (list + JPEG render, fake worker, stdlib).

The worker itself is exercised by ``test_liveview.py``-style pins; the cost test at the bottom
runs the real ``adp_preview_worker.py`` on a full-size 3856x2180 synthetic frame when numpy is
available (skipped otherwise, so the plain stdlib discovery still passes).
"""
from __future__ import annotations

import json
import os
import resource
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import quote

from tests.pi import support

PI_DIR = support.PI_DIR
if str(PI_DIR) not in sys.path:
    sys.path.insert(0, str(PI_DIR))

import adp_preview  # noqa: E402

FAKE_WORKER = Path(__file__).resolve().parent / "fakes" / "preview_fake_worker.py"
TOOLKIT = Path(__file__).resolve().parents[2] / "toolkit" / "stars" / "2026-10-06" / "analysis"

try:
    import numpy as np

    HAVE_NUMPY = True
except ImportError:  # pragma: no cover - depends on how the suite is invoked
    HAVE_NUMPY = False


def _card(key, value):
    if isinstance(value, str):
        text = f"{key:<8}= '{value}'"
    elif isinstance(value, bool):
        text = f"{key:<8}= {'T' if value else 'F'}"
    else:
        text = f"{key:<8}= {value}"
    return text.ljust(80).encode("ascii")


def write_fits(path, **cards):
    """A minimal but real FITS: header cards + END, padded to 2880-byte blocks, tiny payload."""
    header = b"".join(_card(key, value) for key, value in cards.items()) + b"END".ljust(80)
    header = header.ljust(((len(header) + 2879) // 2880) * 2880, b" ")
    payload = b"\0" * 32
    path.write_bytes(header + payload.ljust(((len(payload) + 2879) // 2880) * 2880, b"\0"))
    return path


def write_pixel_fits(path, pixels, **cards):
    """A camera-style 16-bit FITS (BZERO=32768, big-endian payload) with real pixels.

    ``pixels`` is a numpy uint16 array; ``parse_fits`` (and so the worker) recovers it exactly.
    """
    import numpy as _np

    height, width = pixels.shape
    header = b"".join(_card(key, value) for key, value in {
        "SIMPLE": True, "BITPIX": 16, "NAXIS": 2, "NAXIS1": width, "NAXIS2": height,
        "BZERO": 32768, "EXPTIME": 1.0, "DATE-OBS": "2026-11-14T02:00:00", "ROWORDER": "TOP-DOWN",
        **cards,
    }.items()) + b"END".ljust(80)
    header = header.ljust(((len(header) + 2879) // 2880) * 2880, b" ")
    payload = (_np.asarray(pixels, dtype=_np.int32) - 32768).astype(">i2").tobytes()
    payload = payload.ljust(((len(payload) + 2879) // 2880) * 2880, b"\0")
    path.write_bytes(header + payload)
    return path


def run_worker(path, out, color=0):
    """Run the real preview worker (this interpreter; needs numpy+pillow) and return its metadata."""
    proc = subprocess.run(
        [sys.executable, str(PI_DIR / "adp_preview_worker.py"),
         "--path", str(path), "--out", str(out), "--color", str(color)],
        capture_output=True, text=True, timeout=180)
    if proc.returncode != 0:
        raise AssertionError(f"worker failed: {proc.stderr}")
    return json.loads(proc.stdout)


def _child_cpu():
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return usage.ru_utime + usage.ru_stime


class PreviewApiTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        support.clock_marker(self.tmp / "field")
        self.buffer = self.tmp / "buffer"
        self.ekos = self.buffer / "ekos" / "bright-core" / "Light"
        self.ekos.mkdir(parents=True)
        self.astrodmx = self.buffer / "2026-11-11" / "bench" / "21h00m00s"
        self.astrodmx.mkdir(parents=True)
        common = dict(SIMPLE=True, BITPIX=16, NAXIS=2, NAXIS1=4, NAXIS2=4, ROWORDER="TOP-DOWN")
        self.frame1 = write_fits(self.ekos / "bright-core_Light_0001.fits", EXPTIME=2.0, GAIN=260,
                                 OBJECT="bright-core", IMAGETYP="Light",
                                 **{"DATE-OBS": "2026-11-11T01:00:00"}, **common)
        self.frame2 = write_fits(self.ekos / "bright-core_Light_0002.fits", EXPTIME=3.0, GAIN=300,
                                 OBJECT="bright-core", IMAGETYP="Light",
                                 **{"DATE-OBS": "2026-11-11T01:01:00"}, **common)
        self.dmx = write_fits(self.astrodmx / "bench__000001__21-00-00__data.fits", EXPTIME=1.0,
                              GAIN=100, OBJECT="bench",
                              **{"DATE-OBS": "2026-11-11T02:00:00"}, **common)
        self.outside = write_fits(self.tmp / "outside.fits", EXPTIME=1.0, OBJECT="outside", **common)
        self.skip = write_fits(self.ekos / "r_bright-core_Light_0003.fits", EXPTIME=1.0,
                               OBJECT="bright-core", **common)
        os.utime(self.frame1, (1000, 1000))
        os.utime(self.skip, (1500, 1500))
        os.utime(self.frame2, (2000, 2000))
        os.utime(self.dmx, (3000, 3000))
        self.set_env("ADP_PREVIEW_CMD", f"{sys.executable} {FAKE_WORKER}")
        self.set_env("PREVIEW_FAKE_JPEG_SIZE", "64")
        self.server = support.Server(self.tmp, feature_modules=("adp_preview",))
        self.server.__enter__()
        self.addCleanup(self._cleanup)

    def set_env(self, key, value):
        if not hasattr(self, "_env"):
            self._env = {}
        if key not in self._env:
            self._env[key] = os.environ.get(key)
        os.environ[key] = value

    def _cleanup(self):
        try:
            self.server.__exit__(None, None, None)
        finally:
            for key, old in getattr(self, "_env", {}).items():
                if old is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = old
            self._tmp.cleanup()

    def get_frame(self, path, color=0, expect=200):
        query = f"path={quote(str(path), safe='')}"
        if color is not None:
            query += f"&color={color}"
        status, parsed, raw, headers = self.server.request("GET", f"/api/preview/frame?{query}")
        self.assertEqual(status, expect, raw[:200])
        return raw, headers

    # --- listing
    def test_lists_the_newest_frames_with_header_facts(self):
        status, body = self.server.get_json("/api/preview/frames?limit=2")
        self.assertEqual(status, 200, body)
        names = [frame["name"] for frame in body["frames"]]
        self.assertEqual(names, ["bench__000001__21-00-00__data.fits",
                                 "bright-core_Light_0002.fits"])
        self.assertNotIn("r_bright-core_Light_0003.fits", names)
        newest = body["frames"][0]
        self.assertEqual(newest["object"], "bench")
        self.assertEqual(newest["exposure"], "1.0")
        self.assertEqual(newest["gain"], "100")
        self.assertEqual(newest["date_obs"], "2026-11-11T02:00:00")
        self.assertEqual(newest["size"], self.dmx.stat().st_size)
        second = body["frames"][1]
        self.assertEqual(second["object"], "bright-core")
        self.assertEqual(second["exposure"], "3.0")
        self.assertEqual(second["frame_type"], "Light")
        self.assertIn(str(self.buffer.resolve()), body["roots"])
        status, body = self.server.get_json("/api/preview/frames")
        self.assertEqual(status, 200)
        self.assertEqual(len(body["frames"]), 3)                  # default limit 10
        self.assertTrue(body["frames"][0]["mtime"] >= body["frames"][1]["mtime"])

    def test_limit_is_clamped_and_validated(self):
        status, body = self.server.get_json("/api/preview/frames?limit=1")
        self.assertEqual(len(body["frames"]), 1)
        status, body = self.server.get_json("/api/preview/frames?limit=0")
        self.assertEqual(len(body["frames"]), 1)                  # clamped to 1
        status, body = self.server.get_json("/api/preview/frames?limit=999")
        self.assertLessEqual(len(body["frames"]), 50)             # clamped to 50
        status, body = self.server.get_json("/api/preview/frames?limit=x")
        self.assertEqual((status, body["error"]["code"]), (400, "bad_request"))

    def test_listing_skips_the_archive_and_older_date_folders(self):
        # The Pi's capture root holds ~27k FITS in Siril/stack and other archive folders; the listing
        # must open the date folders (and Ekos) only, newest day first, and stop once it holds enough.
        # The newest day gives 1 frame of the 2, so one older day is opened (the Ekos frames do not
        # count: they may be older than that day), and the one before it is not.
        junk = ("Siril", "combine-sep-oct", "Ring_2026", "stars", "nebula", "astro",
                "validation", "indoor_runs", ".pi")
        for name in junk:
            stack = self.buffer / name / "stack"
            stack.mkdir(parents=True)
            misfit = write_fits(stack / "junk.fits", EXPTIME=1.0, OBJECT="junk")
            os.utime(misfit, (9_000_000, 9_000_000))       # newer than every real frame
        older_days = []
        for day in ("2025-06-15", "2025-01-01"):
            shot = self.buffer / day / "old" / "00h00m00s"
            shot.mkdir(parents=True)
            stale = write_fits(shot / "old.fits", EXPTIME=1.0, OBJECT="old")
            os.utime(stale, (100, 100))
            older_days.append(str(self.buffer / day))
        names, opened = self._listing(2)
        self.assertEqual(names,
                         ["bench__000001__21-00-00__data.fits",            # AstroDMx, newest
                          "bright-core_Light_0002.fits"])                  # then Ekos, next newest
        for path in opened:
            for name in junk:
                self.assertFalse(path.startswith(str(self.buffer / name) + os.sep),
                                 f"the archive folder {name} was opened: {path}")
            self.assertFalse(path.startswith(older_days[1]),
                             f"an older date folder was opened: {path}")

    def _shot(self, day, shot, mtimes, dir_mtime=None, obj="m57"):
        """One AstroDMx shot folder with a frame per mtime; the folder is as old as its last frame."""
        folder = self.buffer / day / obj / shot
        folder.mkdir(parents=True)
        for index, mtime in enumerate(mtimes):
            os.utime(write_fits(folder / f"{shot}_{index:04d}.fits", OBJECT=obj), (mtime, mtime))
        dir_mtime = max(mtimes) if dir_mtime is None else dir_mtime
        os.utime(folder, (dir_mtime, dir_mtime))
        return folder

    def _listing(self, limit):
        """``(names, directories opened)`` for one request.

        The storage probe walks the same buffer on its own thread to count frames: not counted."""
        opened = []
        real_scandir = os.scandir

        def recording(path=".", *args, **kwargs):
            if threading.current_thread().name != "probe-storage":
                opened.append(str(path))
            return real_scandir(path, *args, **kwargs)

        with mock.patch("os.scandir", side_effect=recording):
            status, body = self.server.get_json(f"/api/preview/frames?limit={limit}")
        self.assertEqual(status, 200, body)
        return [frame["name"] for frame in body["frames"]], opened

    def test_one_old_folder_does_not_stop_the_pruning(self):
        # os.scandir gives no order, so the folder that is read first is made the one holding both
        # an old frame and enough new ones; every other folder is older than the newest ``limit``.
        day = "2026-11-12"
        base = 1_800_000_000
        for index in range(12):
            self._shot(day, f"20h{index:02d}m00s", [base + index * 60])
        real = adp_preview._child_dirs
        first = self._shot(day, "23h00m00s", [500, base + 90_000, base + 90_001])
        with mock.patch.object(adp_preview, "_child_dirs",
                               side_effect=lambda path: sorted(real(path), key=lambda e: e.name,
                                                               reverse=True)):
            names, opened = self._listing(2)
        self.assertEqual(names, ["23h00m00s_0002.fits", "23h00m00s_0001.fits"])
        listed = [path for path in opened if path.startswith(str(self.buffer / day / "m57") + os.sep)]
        self.assertEqual([Path(path).name for path in listed], [first.name])   # 12 folders pruned

    def test_the_newest_frames_are_found_whatever_the_folder_order(self):
        import random

        rng = random.Random(11)
        base = 1_800_000_000
        real = adp_preview._child_dirs
        expected = []
        for index in range(20):
            mtimes = [base + rng.randrange(0, 40) * 30 for _ in range(rng.randrange(1, 6))]
            shot = f"20h{index:02d}m00s"
            self._shot("2026-11-12", shot, mtimes)
            expected += mtimes
        expected.sort(reverse=True)
        for limit in (1, 3, 10, 50):
            for seed in range(4):
                def shuffled(path, order=random.Random(seed)):
                    entries = real(path)
                    order.shuffle(entries)
                    return entries

                with self.subTest(limit=limit, seed=seed), \
                        mock.patch.object(adp_preview, "_child_dirs", side_effect=shuffled):
                    status, body = self.server.get_json(f"/api/preview/frames?limit={limit}")
                    got = [frame["mtime"] for frame in body["frames"]]
                    # ties on the cutoff may name either file, never an older one
                    self.assertEqual(got[:len(expected)], expected[:limit])

    def test_a_frame_that_finished_writing_after_its_folder_changed_is_found(self):
        # Creating the file sets the folder's mtime; the frame's own mtime is its last write.
        base = 1_800_000_000
        self._shot("2026-11-12", "20h00m00s", [base, base + 2])
        self._shot("2026-11-12", "21h00m00s", [base + 1], dir_mtime=base - 1)
        real = adp_preview._child_dirs
        with mock.patch.object(adp_preview, "_child_dirs",
                               side_effect=lambda path: sorted(real(path), key=lambda e: e.name)):
            names, _opened = self._listing(2)
        self.assertEqual(names, ["20h00m00s_0001.fits", "21h00m00s_0000.fits"])

    def test_old_ekos_frames_do_not_hide_an_older_day(self):
        # Enough Ekos frames from weeks ago, one frame today and three yesterday: yesterday's are next.
        base = 1_800_000_000
        self._shot("2026-11-13", "20h00m00s", [base])
        self._shot("2026-11-12", "20h00m00s", [base - 86_400 - n for n in (2, 1, 0)], obj="m13")
        far = self._shot("2026-11-10", "20h00m00s", [base - 3 * 86_400])
        names, opened = self._listing(3)
        self.assertEqual(names, ["20h00m00s_0000.fits", "20h00m00s_0002.fits", "20h00m00s_0001.fits"])
        self.assertNotIn(str(far), opened)

    # --- rendering
    def test_grey_and_colour_renders_do_not_share_the_cache(self):
        raw0, headers0 = self.get_frame(self.frame1, color=0)
        self.assertEqual(headers0.get("X-Preview-Cache"), "0")
        self.assertEqual(headers0.get("X-Preview-Color"), "0")
        raw1, headers1 = self.get_frame(self.frame1, color=1)
        self.assertEqual(headers1.get("X-Preview-Cache"), "0")     # not the grey render (F: cache key)
        self.assertEqual(headers1.get("X-Preview-Color"), "1")
        raw0b, headers0b = self.get_frame(self.frame1, color=0)    # each option still caches itself
        self.assertEqual(headers0b.get("X-Preview-Cache"), "1")
        self.assertEqual(raw0b, raw0)
        _, headers1b = self.get_frame(self.frame1, color=1)
        self.assertEqual(headers1b.get("X-Preview-Cache"), "1")

    def test_frame_renders_and_caches_by_path_mtime_size(self):
        raw, headers = self.get_frame(self.frame1)
        self.assertTrue(raw.startswith(b"\xff\xd8"))
        self.assertEqual(headers.get("Content-Type"), "image/jpeg")
        self.assertEqual(headers.get("X-Frame-Name"), "bright-core_Light_0001.fits")
        self.assertEqual(headers.get("X-Frame-Object"), "bright-core")
        self.assertEqual(headers.get("X-Frame-Exposure"), "2.0")
        self.assertEqual(headers.get("X-Frame-Gain"), "260")
        self.assertEqual(headers.get("X-Frame-Date-Obs"), "2026-11-11T02:00:00")
        self.assertEqual(headers.get("X-Frame-Type"), "Light")
        self.assertEqual(headers.get("X-Frame-Size"), str(self.frame1.stat().st_size))
        self.assertEqual(headers.get("X-Preview-Color"), "0")
        self.assertEqual(headers.get("X-Preview-Cache"), "0")
        self.assertGreater(float(headers.get("X-Preview-Ms")), 0.0)
        raw2, headers2 = self.get_frame(self.frame1)
        self.assertEqual(raw2, raw)
        self.assertEqual(headers2.get("X-Preview-Cache"), "1")
        os.utime(self.frame1, (5000, 5000))                       # a changed file must miss the cache
        _, headers3 = self.get_frame(self.frame1)
        self.assertEqual(headers3.get("X-Preview-Cache"), "0")
        _, headers4 = self.get_frame(self.frame1, color=1)
        self.assertEqual(headers4.get("X-Preview-Color"), "1")

    def test_frame_carries_the_raw_frame_statistics_and_caches_them(self):
        # the worker measures the sky on the raw pixels, so the numbers do not depend on the render
        self.set_env("PREVIEW_FAKE_SKY_ADU", "32000")
        self.set_env("PREVIEW_FAKE_SKY_PCT", "48.82")
        self.set_env("PREVIEW_FAKE_SATURATED_PCT", "1.5")
        raw, headers = self.get_frame(self.frame2, color=0)
        self.assertEqual(headers.get("X-Frame-Sky-ADU"), "32000.0")
        self.assertEqual(headers.get("X-Frame-Sky-Pct"), "48.82")
        self.assertEqual(headers.get("X-Frame-Saturated-Pct"), "1.5")
        _, headers = self.get_frame(self.frame2, color=1)          # the colour render agrees
        self.assertEqual(headers.get("X-Frame-Sky-ADU"), "32000.0")
        self.assertEqual(headers.get("X-Frame-Sky-Pct"), "48.82")
        self.assertEqual(headers.get("X-Preview-Color"), "1")
        raw_again, headers_again = self.get_frame(self.frame2, color=0)   # cached numbers stay
        self.assertEqual(headers_again.get("X-Preview-Cache"), "1")
        self.assertEqual(headers_again.get("X-Frame-Sky-ADU"), "32000.0")
        self.assertEqual(headers_again.get("X-Frame-Saturated-Pct"), "1.5")
        self.assertEqual(raw_again, raw)

    def test_frame_without_statistics_leaves_those_headers_empty(self):
        self.set_env("PREVIEW_FAKE_NO_STATS", "1")
        _, headers = self.get_frame(self.dmx)
        self.assertEqual(headers.get("X-Frame-Sky-ADU"), "")
        self.assertEqual(headers.get("X-Frame-Sky-Pct"), "")
        self.assertEqual(headers.get("X-Frame-Saturated-Pct"), "")
        self.assertEqual(headers.get("X-Frame-Name"), "bench__000001__21-00-00__data.fits")

    # --- N3: one render at a time
    def _parallel(self, requests):
        results = [None] * len(requests)

        def run(index, path, color):
            results[index] = self.get_frame(path, color=color)

        threads = [threading.Thread(target=run, args=(index, path, color))
                   for index, (path, color) in enumerate(requests)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30.0)
        return results

    def _runs(self, log):
        return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line]

    def test_identical_parallel_requests_render_once(self):
        log = self.tmp / "worker.ndjson"
        self.set_env("PREVIEW_FAKE_LOG", str(log))
        self.set_env("PREVIEW_FAKE_DELAY_S", "0.4")
        results = self._parallel([(self.frame1, 0)] * 4)
        self.assertEqual(len(self._runs(log)), 1)                  # one worker, not four
        flags = sorted(headers.get("X-Preview-Cache") for _, headers in results)
        self.assertEqual(flags, ["0", "1", "1", "1"])
        self.assertEqual(len({raw for raw, _ in results}), 1)

    def test_different_parallel_requests_never_overlap(self):
        log = self.tmp / "worker.ndjson"
        self.set_env("PREVIEW_FAKE_LOG", str(log))
        self.set_env("PREVIEW_FAKE_DELAY_S", "0.3")
        self._parallel([(self.frame1, 0), (self.frame1, 1), (self.frame2, 0), (self.dmx, 0)])
        runs = sorted(self._runs(log), key=lambda run: run["start"])
        self.assertEqual(len(runs), 4)
        for earlier, later in zip(runs, runs[1:]):
            self.assertGreaterEqual(later["start"], earlier["end"], runs)

    def test_a_request_that_cannot_get_the_render_slot_times_out(self):
        self.assertTrue(self.server.app.preview._render_lock.acquire(timeout=1.0))
        try:
            with mock.patch.object(adp_preview, "PREVIEW_TIMEOUT_S", 0.2):
                query = f"path={quote(str(self.frame1), safe='')}"
                status, body, _, _ = self.server.request("GET", f"/api/preview/frame?{query}")
        finally:
            self.server.app.preview._render_lock.release()
        self.assertEqual(status, 504)
        self.assertEqual(body["error"]["code"], "timeout")
        self.get_frame(self.frame1)                                # the slot is free again

    def test_frame_refusals(self):
        status, parsed, raw, _ = self.server.request("GET", "/api/preview/frame")
        self.assertEqual((status, parsed["error"]["code"]), (400, "bad_request"))
        status, parsed, raw, _ = self.server.request(
            "GET", f"/api/preview/frame?path={quote(str(self.outside), safe='')}")
        self.assertEqual((status, parsed["error"]["code"]), (400, "bad_path"))
        missing = self.ekos / "does-not-exist.fits"
        status, parsed, raw, _ = self.server.request(
            "GET", f"/api/preview/frame?path={quote(str(missing), safe='')}")
        self.assertEqual((status, parsed["error"]["code"]), (404, "not_found"))
        self.set_env("PREVIEW_FAKE_ERROR", "boom")
        status, parsed, raw, _ = self.server.request(
            "GET", f"/api/preview/frame?path={quote(str(self.frame1), safe='')}")
        self.assertEqual((status, parsed["error"]["code"]), (503, "render_failed"))
        self.assertIn("boom", parsed["error"]["message"])

    def test_a_timed_out_render_kills_the_whole_worker_group(self):
        # `uv run` starts Python as a child; killing only the parent would leave the worker running.
        pid_file = self.tmp / "grandchild.pid"
        wrapper = self.tmp / "slow_worker.py"
        wrapper.write_text(
            "import subprocess, sys, time\n"
            "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
            f"open({str(pid_file)!r}, 'w').write(str(child.pid))\n"
            "time.sleep(60)\n")
        self.set_env("ADP_PREVIEW_CMD", f"{sys.executable} {wrapper}")
        with mock.patch.object(adp_preview, "PREVIEW_TIMEOUT_S", 1.5):
            status, body, _, _ = self.server.request(
                "GET", f"/api/preview/frame?path={quote(str(self.frame1), safe='')}")
        self.assertEqual((status, body["error"]["code"]), (504, "timeout"))
        pid = int(pid_file.read_text())

        def gone():
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return True
            return False
        deadline = time.monotonic() + 5.0
        while not gone() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(gone(), "the worker's child survived the timeout")

    # --- worker plumbing
    def test_worker_command_uses_the_pinned_uv_command(self):
        instance = self.server.app.preview
        old = os.environ.pop("ADP_PREVIEW_CMD", None)
        try:
            argv = instance._worker_command(self.frame1, self.tmp / "out.jpg", False, 84)
        finally:
            if old is not None:
                os.environ["ADP_PREVIEW_CMD"] = old
        self.assertEqual(argv[1:6], ["run", "--offline", "--no-project", "--python", "3.14"])
        self.assertIn("numpy==2.5.3", argv)
        self.assertIn("pillow==12.3.0", argv)
        self.assertTrue(any(str(item).endswith("adp_preview_worker.py") for item in argv), argv)
        self.assertIn("--path", argv)
        self.assertIn("--out", argv)
        self.assertEqual(argv[argv.index("--color") + 1], "0")
        self.assertEqual(argv[argv.index("--quality") + 1], "84")


@unittest.skipUnless(HAVE_NUMPY, "needs numpy for the synthetic frames")
class PreviewStatisticsTests(unittest.TestCase):
    """The worker's exposure numbers (review §4): green sky level and saturation on the raw frame."""

    def setUp(self):
        import liveview

        self.liveview = liveview
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def test_uniform_sky_reports_the_green_level(self):
        pixels = np.full((64, 64), 21120, dtype=np.uint16)
        stats = self.liveview.frame_statistics(pixels)
        self.assertEqual(stats["sky_adu"], 21120.0)
        self.assertAlmostEqual(stats["sky_pct"], 32.23, places=2)     # 21120 of the 65520 full scale
        self.assertEqual(stats["saturated_pct"], 0.0)

    def test_the_sky_is_the_green_median_not_the_frame_mean(self):
        # a strong red/blue imbalance must not move the green sky reading (white balance is not
        # applied yet: this is what the raw frame holds after I1)
        block = np.array([[8000, 65520], [100, 8000]], dtype=np.uint16)    # GRBG: G R / B G
        pixels = np.tile(block, (32, 32))
        stats = self.liveview.frame_statistics(pixels)
        self.assertEqual(stats["sky_adu"], 8000.0)

    def test_a_known_saturated_fraction(self):
        pixels = np.full((100, 100), 1000, dtype=np.uint16)
        flat = pixels.ravel()
        flat[:7] = 65520                       # the SV705C's full scale (4095 x 16)
        self.assertEqual(self.liveview.frame_statistics(pixels)["saturated_pct"], 0.07)
        flat[:7] = 65519                       # one ADU below: not clipped
        self.assertEqual(self.liveview.frame_statistics(pixels)["saturated_pct"], 0.0)
        flat[:7] = 65535                       # the 16-bit clamp is clipped too
        self.assertEqual(self.liveview.frame_statistics(pixels)["saturated_pct"], 0.07)

    def test_a_dark_frame_reads_the_black_level(self):
        pixels = np.full((64, 64), 160, dtype=np.uint16)               # offset 10 = 160 (16-bit)
        stats = self.liveview.frame_statistics(pixels)
        self.assertEqual(stats["sky_adu"], 160.0)
        self.assertAlmostEqual(stats["sky_pct"], 0.24, places=2)
        self.assertEqual(stats["saturated_pct"], 0.0)

    def test_the_worker_metadata_matches_a_known_synthetic_frame(self):
        # the whole worker path (parse_fits -> frame_statistics -> JSON); grey and colour agree
        pixels = np.full((64, 64), 21120, dtype=np.uint16)
        pixels[0, 0] = 65520                                          # 1 of 4096 pixels saturated
        path = write_pixel_fits(self.tmp / "sky.fits", pixels)
        first = run_worker(path, self.tmp / "preview-0.jpg", color=0)
        second = run_worker(path, self.tmp / "preview-1.jpg", color=1)
        self.assertEqual(first["sky_adu"], 21120.0)
        self.assertAlmostEqual(first["sky_pct"], 32.23, places=2)
        self.assertAlmostEqual(first["saturated_pct"], round(100.0 / 4096, 4), places=4)
        self.assertEqual(first["sky_adu"], second["sky_adu"])
        self.assertEqual(first["sky_pct"], second["sky_pct"])
        self.assertEqual(first["saturated_pct"], second["saturated_pct"])
        self.assertTrue((self.tmp / "preview-0.jpg").read_bytes().startswith(b"\xff\xd8"))


@unittest.skipUnless(HAVE_NUMPY, "needs numpy for the synthetic FITS")
class PreviewRenderCostTests(unittest.TestCase):
    """The real worker on a realistic frame: reports the CPU/time cost of one preview."""

    def test_preview_cost_on_a_full_size_frame(self):
        if not (TOOLKIT / "tracking_synthetic.py").is_file():
            self.skipTest("toolkit tracking_synthetic.py is not in this checkout")
        if str(TOOLKIT) not in sys.path:
            sys.path.insert(0, str(TOOLKIT))
        import tracking_synthetic
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        rng = np.random.default_rng(3)
        image = rng.normal(1500.0, 120.0, (2180, 3856))
        for x, y, peak in ((900, 500, 5000.0), (2400, 1200, 8000.0), (3300, 1800, 3000.0)):
            yy, xx = np.mgrid[max(0, y - 12):y + 12, max(0, x - 12):x + 12]
            image[yy, xx] += peak * np.exp(-((xx - x) ** 2 + (yy - y) ** 2) / (2 * 1.4 ** 2))
        path = root / "frame.fits"
        tracking_synthetic.write_fits_frame(path, image, "2026-11-11T02:00:00", 2.0,
                                            gain=260, bayer="GRBG")
        out = root / "preview.jpg"
        cpu_before = _child_cpu()
        wall_start = time.monotonic()
        proc = subprocess.run(
            [sys.executable, str(PI_DIR / "adp_preview_worker.py"),
             "--path", str(path), "--out", str(out), "--color", "1"],
            capture_output=True, text=True, timeout=180)
        wall_s = time.monotonic() - wall_start
        cpu_s = _child_cpu() - cpu_before
        self.assertEqual(proc.returncode, 0, proc.stderr)
        meta = json.loads(proc.stdout)
        jpeg = out.read_bytes()
        self.assertTrue(jpeg.startswith(b"\xff\xd8"))
        self.assertLessEqual(len(jpeg), adp_preview.PREVIEW_MAX_BYTES)
        self.assertEqual(meta["size"], path.stat().st_size)
        # the exposure numbers are in the metadata (H7-adjacent, review §4) ...
        for key in ("sky_adu", "sky_pct", "saturated_pct"):
            self.assertIn(key, meta)
        self.assertGreater(meta["sky_adu"], 0.0)
        # ... and the sampled median is what keeps them cheap; time both here (this machine)
        import liveview

        frame = np.clip(np.rint(image), 0, 65535).astype(np.uint16)

        def timed(call):
            start = time.monotonic()
            call()
            return (time.monotonic() - start) * 1000

        sampled = timed(lambda: liveview.frame_statistics(frame))
        full = timed(lambda: np.median(np.concatenate((frame[0::2, 0::2].ravel(),
                                                       frame[1::2, 1::2].ravel()))))
        count = timed(lambda: np.count_nonzero(frame >= liveview.SATURATION_ADU))
        print(f"preview statistics on this machine: stride-{liveview.STATS_STRIDE} {sampled:.1f} ms "
              f"(every green pixel would be {full:.1f} ms; the full-frame saturation count "
              f"{count:.1f} ms)")
        print(f"preview cost: worker {wall_s:.2f} s wall, {cpu_s:.2f} s child CPU "
              f"(render_ms {meta['render_ms']} ms), {len(jpeg)} B JPEG from a "
              f"{meta['size'] / 1e6:.1f} MB 3856x2180 frame, quality {meta['quality']}")


if __name__ == "__main__":
    unittest.main()
