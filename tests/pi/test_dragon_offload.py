"""dragon-offload: a file that may still be being written is never copied, verified and deleted, and an
interrupted, failed or concurrent run never leaves a truncated file under its final name on the SSD.

The Pi has GNU stat and util-linux flock.  A Mac has neither, so shims stand in there (the flock one
takes a real flock(2) on the descriptor it is given); in a container and on the Pi the real tools run.
"""
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

OFFLOAD = Path(__file__).resolve().parents[2] / "pi" / "dragon-offload"

STAT_SHIM = """#!{python}
import os, sys                       # stat -c '%s %Y' -- FILE
try:
    info = os.stat(sys.argv[-1])
except OSError:
    sys.exit(1)
print(info.st_size, int(info.st_mtime))
"""
FLOCK_SHIM = """#!{python}
import fcntl, sys                    # flock -n FD: the lock belongs to the caller's open file
try:
    fcntl.flock(int(sys.argv[-1]), fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    sys.exit(1)
"""
# Fault injection around the real tools: FAKE_CP, FAKE_MV and FAKE_SYNC pick the fault.
CP_SHIM = """#!/bin/sh
src=$2; dst=$3                       # cp -- SRC DST
case "${FAKE_CP:-}" in
  fail) printf half > "$dst"; echo "cp: Input/output error" >&2; exit 1 ;;
  hang) printf half > "$dst"; : > "$FAKE_MARKER"; exec sleep 60 ;;
  change) "@REAL@" "$@"; printf ' more' >> "$src"; exit 0 ;;
esac
exec "@REAL@" "$@"
"""
MV_SHIM = """#!/bin/sh
# FAKE_MV: these bytes appear under the destination name just before the rename
if [ -n "${FAKE_MV:-}" ]; then printf '%s' "$FAKE_MV" > "$4"; fi
exec "@REAL@" "$@"
"""
SYNC_SHIM = """#!/bin/sh
case "${FAKE_SYNC:-}" in
  fail) if [ $# -gt 0 ]; then exit 1; fi ;;                      # fsync of the copy: EIO
  drop) if [ $# -eq 0 ]; then rm -rf "$ADP_SSD_ROOT"; fi ;;      # the SSD goes before the deletions
esac
exec "@REAL@" "$@"
"""


def _gnu_stat():
    try:
        return subprocess.run(["stat", "-c", "%s %Y", "/"], capture_output=True).returncode == 0
    except OSError:
        return False


@unittest.skipUnless(shutil.which("sha256sum"), "needs sha256sum")
class OffloadTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        tmp = Path(self._tmp.name)
        self.ssd = tmp / "ssd"
        self.buffer = tmp / "buffer" / "Astrophotography"
        (self.ssd / "Astrophotography").mkdir(parents=True)
        (self.buffer / "ekos").mkdir(parents=True)
        self.old = self.buffer / "ekos" / "old.fits"
        self.old.write_bytes(b"old frame")
        past = time.time() - 3600
        os.utime(self.old, (past, past))
        self.ssd_dir = self.ssd / "Astrophotography" / "ekos"
        self.ssd_old = self.ssd_dir / "old.fits"
        self.marker = tmp / "cp-running"
        self.bin = tmp / "bin"
        self.bin.mkdir()
        if not _gnu_stat():
            self.write_shim("stat", STAT_SHIM.replace("{python}", sys.executable))
        if shutil.which("flock") is None:
            self.write_shim("flock", FLOCK_SHIM.replace("{python}", sys.executable))
        for name, body in (("cp", CP_SHIM), ("mv", MV_SHIM), ("sync", SYNC_SHIM)):
            self.write_shim(name, body.replace("@REAL@", shutil.which(name)))

    def write_shim(self, name, body):
        (self.bin / name).write_text(body, encoding="utf-8")
        (self.bin / name).chmod(0o755)

    def environ(self, settle="30", **fake):
        return dict(os.environ, PATH=f"{self.bin}:{os.environ['PATH']}", ADP_SSD_ROOT=str(self.ssd),
                    ADP_BUFFER=str(self.buffer), ADP_OFFLOAD_SETTLE_S=settle,
                    FAKE_MARKER=str(self.marker), **fake)

    def run_offload(self, *args, settle="30", **fake):
        return subprocess.run(["bash", str(OFFLOAD), *args], env=self.environ(settle, **fake),
                              capture_output=True, text=True, timeout=60)

    def start_hanging(self):
        """A run stopped in the middle of its first copy (half the bytes written)."""
        proc = subprocess.Popen(["bash", str(OFFLOAD)], env=self.environ(FAKE_CP="hang"),
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                start_new_session=True)
        self.addCleanup(self.stop, proc, signal.SIGKILL)
        deadline = time.time() + 20
        while not self.marker.exists():
            self.assertLess(time.time(), deadline, "cp never started")
            time.sleep(0.02)
        return proc

    @staticmethod
    def stop(proc, signum):
        try:
            os.killpg(proc.pid, signum)
        except (ProcessLookupError, PermissionError):
            pass
        return proc.communicate(timeout=20)

    def ssd_names(self):
        return sorted(path.name for path in (self.ssd / "Astrophotography").rglob("*")
                      if path.is_file())


class OffloadSettleTests(OffloadTestCase):
    def setUp(self):
        super().setUp()
        self.new = self.buffer / "ekos" / "new.fits"
        self.new.write_bytes(b"half a fra")

    def test_a_recent_file_is_skipped_and_kept(self):
        proc = self.run_offload()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("skipped ekos/new.fits", proc.stdout)
        self.assertIn("skipped: 1 recent files", proc.stdout)
        self.assertTrue(self.new.is_file())                       # still in the buffer
        self.assertFalse((self.ssd / "Astrophotography/ekos/new.fits").exists())
        self.assertFalse(self.old.exists())                       # the settled file was offloaded
        self.assertEqual((self.ssd / "Astrophotography/ekos/old.fits").read_bytes(), b"old frame")

    def test_only_recent_files_changes_nothing(self):
        self.old.unlink()
        proc = self.run_offload()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("nothing offloaded: 1 recent files skipped", proc.stdout)
        self.assertTrue(self.new.is_file())

    def test_a_settled_file_is_offloaded(self):
        proc = self.run_offload(settle="0")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn("skipped", proc.stdout)
        self.assertFalse(self.new.exists())
        self.assertEqual((self.ssd / "Astrophotography/ekos/new.fits").read_bytes(), b"half a fra")


class OffloadPartialTests(OffloadTestCase):
    """The copy lands under a partial name; only a verified file ever gets the final one."""

    def assert_offloaded(self, proc):
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("copied ekos/old.fits", proc.stdout)
        self.assertIn("summary: 1 files verified (1 copied, 0 already on the SSD); 1 buffer files deleted",
                      proc.stdout)
        self.assertEqual(self.ssd_names(), ["old.fits"])
        self.assertEqual(self.ssd_old.read_bytes(), b"old frame")
        self.assertFalse(self.old.exists())

    def test_a_power_cut_during_the_copy_is_retried_not_a_conflict(self):
        proc = self.start_hanging()
        self.stop(proc, signal.SIGKILL)                           # nothing gets to clean up
        names = self.ssd_names()
        self.assertEqual(len(names), 1)
        self.assertRegex(names[0], r"^old\.fits\.adp-partial\.\d+$")
        self.assertEqual(self.old.read_bytes(), b"old frame")
        retry = self.run_offload()
        self.assertNotIn("conflict", retry.stdout + retry.stderr)
        self.assert_offloaded(retry)

    def test_term_during_the_copy_removes_the_partial(self):
        proc = self.start_hanging()
        self.stop(proc, signal.SIGTERM)
        self.assertEqual(proc.returncode, 143)
        self.assertEqual(self.ssd_names(), [])
        self.assertEqual(self.old.read_bytes(), b"old frame")

    def test_only_the_partials_of_offloaded_files_are_removed(self):
        self.ssd_dir.mkdir()
        for name in ("old.fits.adp-partial.12", "old.fits.adp-partial.keep", "other.fits.adp-partial.12"):
            (self.ssd_dir / name).write_bytes(b"x")
        proc = self.run_offload("--dry-run")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(len(self.ssd_names()), 3)                # a dry run changes nothing
        proc = self.run_offload()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.ssd_names(), ["old.fits", "old.fits.adp-partial.keep",
                                            "other.fits.adp-partial.12"])

    def test_a_failed_copy_or_fsync_leaves_nothing_on_the_ssd(self):
        for fake in ({"FAKE_CP": "fail"}, {"FAKE_SYNC": "fail"}):
            with self.subTest(fake=fake):
                proc = self.run_offload(**fake)
                self.assertEqual(proc.returncode, 1)
                self.assertIn("error: could not copy ekos/old.fits", proc.stderr)
                self.assertIn("some files failed", proc.stderr)
                self.assertEqual(self.ssd_names(), [])
                self.assertEqual(self.old.read_bytes(), b"old frame")
        self.assert_offloaded(self.run_offload())

    def test_a_source_that_changes_during_the_copy_is_a_failure_and_kept(self):
        proc = self.run_offload(FAKE_CP="change")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("the file changed during the copy", proc.stderr)
        self.assertNotIn("conflict", proc.stderr)
        self.assertEqual(self.ssd_names(), [])
        self.assertEqual(self.old.read_bytes(), b"old frame more")

    def test_a_source_that_changes_during_the_comparison_is_not_a_conflict(self):
        self.ssd_dir.mkdir()
        self.ssd_old.write_bytes(b"old frame")
        self.write_shim("sha256sum", '#!/bin/sh\n"%s" "$@"\ncase "$2" in "$ADP_BUFFER"/*) '
                        'printf " more" >> "$2" ;; esac\n' % shutil.which("sha256sum"))
        proc = self.run_offload()
        self.assertEqual(proc.returncode, 1)
        self.assertIn("error: ekos/old.fits: the buffer file changed", proc.stderr)
        self.assertNotIn("conflict", proc.stderr)
        self.assertEqual(self.ssd_old.read_bytes(), b"old frame")
        self.assertEqual(self.old.read_bytes(), b"old frame more")

    def test_a_genuine_conflict_keeps_both_copies(self):
        self.ssd_dir.mkdir()
        self.ssd_old.write_bytes(b"old fr")                       # e.g. truncated by an older version
        proc = self.run_offload()
        self.assertEqual(proc.returncode, 1)
        self.assertIn(f"conflict: ekos/old.fits: {self.ssd_old} exists with a different sha256; "
                      "both copies kept", proc.stderr)
        self.assertIn("resolve the conflicts by hand", proc.stderr)
        self.assertNotIn("some files failed", proc.stderr)
        self.assertEqual(self.ssd_old.read_bytes(), b"old fr")
        self.assertEqual(self.old.read_bytes(), b"old frame")
        self.assertEqual(self.ssd_names(), ["old.fits"])

    def test_a_destination_that_appears_during_the_copy_is_not_overwritten(self):
        proc = self.run_offload(FAKE_MV="someone else's frame")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("conflict: ekos/old.fits", proc.stderr)
        self.assertEqual(self.ssd_old.read_bytes(), b"someone else's frame")
        self.assertEqual(self.ssd_names(), ["old.fits"])
        self.assertEqual(self.old.read_bytes(), b"old frame")

    def test_the_same_file_appearing_during_the_copy_counts_as_present(self):
        proc = self.run_offload(FAKE_MV="old frame")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("(0 copied, 1 already on the SSD); 1 buffer files deleted", proc.stdout)
        self.assertEqual(self.ssd_names(), ["old.fits"])

    def test_an_ssd_lost_before_the_deletions_keeps_the_buffer(self):
        proc = self.run_offload(FAKE_SYNC="drop")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("the SSD copy of ekos/old.fits can no longer be reached; buffer copy kept",
                      proc.stderr)
        self.assertEqual(self.old.read_bytes(), b"old frame")


class OffloadLockTests(OffloadTestCase):
    def test_a_second_run_is_refused_while_the_first_copies(self):
        first = self.start_hanging()
        during = self.ssd_names()
        second = self.run_offload()
        self.assertEqual(second.returncode, 1)
        self.assertIn("error: another dragon-offload is running", second.stderr)
        self.assertEqual(self.ssd_names(), during)                # the first run's partial is untouched
        self.assertEqual(self.old.read_bytes(), b"old frame")
        self.stop(first, signal.SIGKILL)
        self.assertEqual(self.run_offload().returncode, 0)        # the lock died with its holder

    def test_without_flock_nothing_is_offloaded(self):
        tools = Path(self._tmp.name) / "tools"
        tools.mkdir()
        for name in ("bash", "ls", "touch", "rm", "mkdir"):
            (tools / name).symlink_to(shutil.which(name))
        proc = subprocess.run([shutil.which("bash"), str(OFFLOAD)], capture_output=True, text=True,
                              env=dict(self.environ(), PATH=str(tools)), timeout=60)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("error: flock not found", proc.stderr)
        self.assertEqual(self.ssd_names(), [])
        self.assertTrue(self.old.is_file())


if __name__ == "__main__":
    unittest.main()
