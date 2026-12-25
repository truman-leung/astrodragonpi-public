"""--site-gps refusal: one line, exit 2, no output directory (bench 2026-11-17, V18 nit).

The V18 case-2 transcript showed the "no GPS 3D fix" line twice, but the bench script ran
``dragon-gps`` on its own line *and* inside ``dragon-align … --site-gps`` in one ssh session, and
the harness merged the remote stdout and stderr out of order — so the first invocation's line
looked like part of case 2. Each invocation prints exactly once; these tests pin that down for the
four wrappers that expand ``--site-gps``: a failing ``dragon-gps`` (and the real ``dragon-gps``
against a stubbed gpsd/gpspipe) must give one refusal line, exit 2 and no output directory, while a
fix still passes the ``--site-*`` flags through to the tool.

The refusal happens before any GNU-tool use, so these tests run on the Mac as well as in the
adp-test container (no ``realpath --`` needed).
"""
from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
PI = REPO / "pi"
BASH = shutil.which("bash")

# pi/dragon-gps's no-fix line, verbatim (test_the_refusal_line_is_the_one_dragon_gps_prints keeps
# this copy honest).
NO_FIX = ("no GPS 3D fix (check cgps -s); pass --site-lat/--site-lon/--site-height, "
          "or omit them for the balcony default")
FIX_LINE = "--site-lat 45.4123 --site-lon -75.7523 --site-height 250.5"

# A failing dragon-gps: the refusal line on stderr, exit 2, and a marker so a test can prove the
# wrapper did (or did not) ask the GPS at all.
FAKE_DRAGON_GPS = """\
#!/bin/sh
: > "$ADP_GPS_CALLED"
printf '%s\\n' {message!r} >&2
exit 2
"""

# A dragon-gps with a 3D fix: the flags on stdout, exit 0.
FAKE_DRAGON_GPS_OK = """\
#!/bin/sh
: > "$ADP_GPS_CALLED"
printf '%s\\n' {line!r}
"""

# Stands in for the wrapper's `uv run … python <tool>`: it just reports the argv it was handed.
FAKE_UV = """\
#!/bin/sh
printf '%s\\n' "$@"
"""


def _write_executable(path: Path, body: str) -> None:
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)


class WrapperGpsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if BASH is None:
            raise unittest.SkipTest("bash is required")

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.scratch = self.tmp / "scratch"
        self.validation = self.scratch / "validation"
        self.raw = self.scratch / "2026-10-24" / "north-align"
        self.raw.mkdir(parents=True)
        self.watch = self.scratch / "watch"
        self.watch.mkdir()
        self.analysis = self.scratch / "analysis"
        self.analysis.mkdir()
        (self.analysis / "platesolve_alignment.py").write_text("# stub\n", encoding="utf-8")
        self.called = self.tmp / "gps-called"
        self.env = {"PATH": f"{self.bin}:/usr/bin:/bin", "HOME": str(self.home), "LC_ALL": "C",
                    "TMPDIR": str(self.tmp), "ADP_VALIDATION": str(self.validation),
                    "ADP_ANALYSIS": str(self.analysis), "ADP_SSD_ROOT": str(self.tmp / "ssd"),
                    "ADP_BUFFER": str(self.tmp / "buffer"), "ADP_GPS_CALLED": str(self.called)}

    # helpers
    def stub_dragon_gps(self, body: str) -> None:
        _write_executable(self.bin / "dragon-gps", body)

    def run_wrapper(self, name, *args, merge=False):
        """Run one wrapper; ``merge`` puts stderr on the same pipe as stdout (what a terminal sees)."""
        kwargs = {"stdout": subprocess.PIPE, "text": True, "timeout": 60, "env": dict(self.env)}
        kwargs["stderr"] = subprocess.STDOUT if merge else subprocess.PIPE
        return subprocess.run([BASH, str(PI / name), *args], **kwargs)

    def assert_no_output(self):
        self.assertEqual(list(self.validation.iterdir()) if self.validation.exists() else [], [])

    def wrapper_args(self):
        # Non-empty PASS arrays: bash 3.2 (the Mac smoke run) rejects an empty "${PASS[@]}" with
        # set -u, where the Pi's bash 5 is happy.
        return {"dragon-align": [str(self.raw), "--hint-ra", "5.2917", "--hint-dec", "45.943"],
                "dragon-slew": [str(self.watch), "--first=west"],
                "dragon-watch": [str(self.watch)],
                "dragon-solve": ["--mode", "tracking"]}

    # the contract the stub copies
    def test_the_refusal_line_is_the_one_dragon_gps_prints(self):
        self.assertIn(NO_FIX, (PI / "dragon-gps").read_text(encoding="utf-8"))

    # one line per wrapper, exit 2, nothing written
    def test_every_wrapper_prints_the_refusal_once(self):
        self.stub_dragon_gps(FAKE_DRAGON_GPS.format(message=NO_FIX))
        for name, args in self.wrapper_args().items():
            with self.subTest(wrapper=name):
                proc = self.run_wrapper(name, *args, "--site-gps", "--label", "v18case2")
                self.assertEqual(proc.returncode, 2, proc.stderr)
                self.assertEqual(proc.stdout, "")                  # the refusal is a stderr line
                self.assertEqual(proc.stderr, NO_FIX + "\n")
                self.assert_no_output()

    # the same, seen through one pipe: the merged stream carries one line, not two
    def test_the_merged_stream_shows_the_refusal_once(self):
        self.stub_dragon_gps(FAKE_DRAGON_GPS.format(message=NO_FIX))
        proc = self.run_wrapper("dragon-align", *self.wrapper_args()["dragon-align"],
                                "--site-gps", "--label", "v18case2", merge=True)
        self.assertEqual(proc.returncode, 2, proc.stdout)
        self.assertEqual(proc.stdout.count(NO_FIX), 1)
        self.assertEqual(proc.stdout.strip(), NO_FIX)
        self.assert_no_output()

    # the real dragon-gps, with gpsd "up" but no 3D fix on the wire
    def test_no_fix_through_the_real_dragon_gps_prints_once(self):
        shutil.copy2(PI / "dragon-gps", self.bin / "dragon-gps")
        _write_executable(self.bin / "systemctl", "#!/bin/sh\nexit 0\n")
        _write_executable(self.bin / "gpspipe",
                          '#!/bin/sh\nprintf \'%s\\n\' \'{"class":"TPV","mode":2,"lat":45.4}\'\n')
        _write_executable(self.bin / "timeout", '#!/bin/sh\nshift\nexec "$@"\n')   # no GNU timeout
        proc = self.run_wrapper("dragon-align", *self.wrapper_args()["dragon-align"],
                                "--site-gps", "--label", "v18case2")
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertEqual(proc.stdout, "")
        self.assertEqual(proc.stderr.count(NO_FIX), 1)
        self.assert_no_output()

    # --site-gps mixed with --site-*: refused before the GPS is asked at all
    def test_site_gps_with_explicit_site_flags_never_asks_the_gps(self):
        self.stub_dragon_gps(FAKE_DRAGON_GPS_OK.format(line=FIX_LINE))
        proc = self.run_wrapper("dragon-align", *self.wrapper_args()["dragon-align"], "--site-gps",
                                "--site-lat", "1", "--site-lon", "1", "--site-height", "1")
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertEqual(proc.stdout, "")
        self.assertEqual(proc.stderr, "use either --site-gps or --site-*\n")
        self.assertFalse(self.called.exists(), "the wrapper asked the GPS despite the conflict")
        self.assert_no_output()

    # with a fix the flags reach the tool and no refusal line appears
    def test_a_fix_passes_the_site_flags_through(self):
        self.stub_dragon_gps(FAKE_DRAGON_GPS_OK.format(line=FIX_LINE))
        _write_executable(self.bin / "uv", FAKE_UV)
        proc = self.run_wrapper("dragon-solve", *self.wrapper_args()["dragon-solve"], "--site-gps")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(self.called.exists())
        self.assertNotIn(NO_FIX, proc.stdout + proc.stderr)
        argv = proc.stdout.split()
        for flag, value in (("--site-lat", "45.4123"), ("--site-lon", "-75.7523"),
                            ("--site-height", "250.5")):
            self.assertEqual(argv[argv.index(flag) + 1], value, proc.stdout)


if __name__ == "__main__":
    unittest.main()
