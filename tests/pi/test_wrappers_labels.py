"""B1 regression: the dragon-* wrappers refuse a path-escaping --label (review 2026-11-08).

A wrapper builds ``$VALIDATION_ROOT/<date>_<prefix>_<label>`` and removes that directory again when
the tool exits 2, so a label like ``x/../../../Astrophotography`` used to let the ``rm -rf`` reach
outside the validation root. These tests run the real wrappers against scratch ``ADP_VALIDATION``
roots, with a non-empty sentinel directory the attack resolves to and stubs for the python/uv step,
so nothing touches a real SSD, capture tree or uv environment.

The Pi runs GNU tools; on a host whose realpath/dirname/basename/mkdir lack the GNU ``--`` option
terminator the wrapper tests skip (with that reason) -- run them in the Arch container instead:

``docker run --rm --platform linux/arm64 -v "$PWD":/repo -w /repo adp-test python3 -m unittest -v
tests.pi.test_wrappers_labels``
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
PI = REPO / "pi"
BASH = shutil.which("bash")

# the review's label: <root>/<date>_<prefix>_x/../../../Astrophotography -> <tmp>/Astrophotography
ATTACK = "x/../../../Astrophotography"
BAD_LABELS = (ATTACK, "..", ".hidden", "-dash", "a\tb", "a/b", "a..b")

FAKE_UV = """\
import os
import sys

args = sys.argv[1:]
try:
    index = args.index("python")
except ValueError:
    sys.exit(3)
os.execv({python!r}, [{python!r}] + args[index + 1:])
"""

TOOL_STUB = """\
import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
target = os.environ.get("ADP_OUTPUT")
if target is None and "--output" in args:
    target = args[args.index("--output") + 1]
if os.environ.get("STUB_MODE") == "refuse":
    print("refused: %s exists; pass --label <new name>" % (target or "?"), file=sys.stderr)
    sys.exit(2)
if target is not None:
    path = Path(target)
    path.mkdir(parents=True, exist_ok=True)
    (path / "latest.json").write_text(json.dumps({"argv": args}), encoding="utf-8")
print("tool stub: %s" % (target or "no output"))
"""


def _write_executable(path: Path, body: str) -> None:
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)


def _gnu_tools_available(bin_dir: Path) -> bool:
    """True when the wrappers' realpath/dirname/basename/mkdir accept ``--`` on this host."""
    if BASH is None:
        return False
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin"}
    probe = bin_dir / "probe"
    probe.mkdir()
    checks = (["realpath", "--", str(probe)],
              ["dirname", "--", str(probe / "x")],
              ["basename", "--", str(probe / "x")],
              ["mkdir", "--", str(probe / "made")])
    for command in checks:
        try:
            if subprocess.run(command, env=env, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL).returncode != 0:
                return False
        except OSError:
            return False
    return True


class WrapperLabelTests(unittest.TestCase):
    SENTINEL_FILE = "keep.fits"

    @classmethod
    def setUpClass(cls):
        cls._probe = tempfile.TemporaryDirectory()
        if not _gnu_tools_available(Path(cls._probe.name)):
            cls._probe.cleanup()
            raise unittest.SkipTest(
                "realpath/dirname/basename/mkdir with the GNU '--' option terminator are required "
                "(this host lacks them; run these tests in the adp-test container)")

    @classmethod
    def tearDownClass(cls):
        cls._probe.cleanup()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.scratch = self.tmp / "scratch"
        self.root = self.scratch / "validation"
        self.root.mkdir(parents=True)
        (self.tmp / "tmp").mkdir()
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.watch = self.scratch / "watch"
        self.watch.mkdir()
        self.raw = self.scratch / "raw"
        self.raw.mkdir()
        self.analysis = self.scratch / "analysis"
        self.analysis.mkdir()
        for name in ("tracking_platesolve.py", "tracking_polarwatch.py", "platesolve_alignment.py",
                     "solve_timelapse.py", "where_am_i.py"):
            (self.analysis / name).write_text("# stub: presence is all the wrappers check\n",
                                              encoding="utf-8")
        _write_executable(self.analysis / "polar_watch.py", "#!" + sys.executable + "\n" + TOOL_STUB)
        self.stub = self.scratch / "tool_stub.py"
        _write_executable(self.stub, "#!" + sys.executable + "\n" + TOOL_STUB)
        self.bin = self.scratch / "bin"
        self.bin.mkdir()
        _write_executable(self.bin / "uv",
                          "#!" + sys.executable + "\n" + FAKE_UV.format(python=sys.executable))
        # x/../../../Astrophotography resolves here: <root>/<date>_<prefix>_x/../../../Astrophotography
        self.sentinel = self.tmp / "Astrophotography"
        self.sentinel.mkdir()
        (self.sentinel / self.SENTINEL_FILE).write_bytes(b"precious")
        self.env = {
            "PATH": f"{self.bin}:/usr/bin:/bin",
            "HOME": str(self.home),
            "LC_ALL": "C",
            "TMPDIR": str(self.tmp / "tmp"),
            "ADP_VALIDATION": str(self.root),
            "ADP_ANALYSIS": str(self.analysis),
            "ADP_TEMPLATE": str(self.stub),
            "ADP_SLEW_SCRIPT": str(self.stub),
            "ADP_SSD_ROOT": str(self.tmp / "ssd"),
            "ADP_BUFFER": str(self.tmp / "buffer"),
        }

    def tearDown(self):
        self._tmp.cleanup()

    # helpers
    def wrapper_args(self):
        # --first=west / --blind keep PASS non-empty: bash 3.2 with set -u rejects an empty
        # "${PASS[@]}" (the Pi's bash 5 does not need them, but the Mac smoke run uses bash 3.2).
        return {"dragon-slew": [str(self.watch), "--first=west"],
                "dragon-align": [str(self.raw), "--blind"],
                "dragon-watch": [str(self.watch)],
                "dragon-whereami": []}

    def run_wrapper(self, name, *args, mode="ok"):
        env = dict(self.env)
        env["STUB_MODE"] = mode
        return subprocess.run([BASH, str(PI / name), *args], env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True, timeout=120)

    def assert_sentinel_intact(self):
        self.assertTrue((self.sentinel / self.SENTINEL_FILE).is_file())

    def today(self):
        return time.strftime("%Y-%m-%d", time.localtime())

    # the B1 attack
    def test_attack_label_is_refused_and_the_sentinel_survives(self):
        for name, args in self.wrapper_args().items():
            with self.subTest(wrapper=name):
                proc = self.run_wrapper(name, *args, f"--label={ATTACK}")
                self.assertEqual(proc.returncode, 2, proc.stderr)
                self.assertIn("--label", proc.stderr)
                self.assert_sentinel_intact()
                self.assertEqual(list(self.root.iterdir()), [])   # nothing was created in the root

    def test_every_wrapper_rejects_unsafe_labels(self):
        for name, args in self.wrapper_args().items():
            for label in BAD_LABELS:
                with self.subTest(wrapper=name, label=label):
                    proc = self.run_wrapper(name, *args, f"--label={label}")
                    self.assertEqual(proc.returncode, 2, proc.stderr)
                    self.assertIn("error: --label", proc.stderr)
        self.assert_sentinel_intact()
        self.assertEqual(list(self.root.iterdir()), [])

    # a normal label still runs, and a refusal removes only this run's fresh directory
    def test_normal_label_runs_the_tool_and_keeps_the_output(self):
        older = self.root / f"{self.today()}_slew_older"
        older.mkdir()
        (older / "console.txt").write_text("previous night\n", encoding="utf-8")
        proc = self.run_wrapper("dragon-slew", str(self.watch), "--first=west", "--label=ok-1")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = self.root / f"{self.today()}_slew_ok-1"
        self.assertTrue(out.is_dir())
        self.assertTrue((out / "console.txt").is_file())
        argv = json.loads((out / "latest.json").read_text(encoding="utf-8"))["argv"]
        self.assertEqual(argv[argv.index("--watch") + 1], os.path.realpath(self.watch))
        self.assertEqual(argv[argv.index("--output") + 1], str(out))
        self.assertIn(f"latest: {out / 'latest.json'}", proc.stdout)
        self.assertTrue((older / "console.txt").is_file())
        self.assert_sentinel_intact()

    def test_exit2_refusal_removes_only_the_fresh_output(self):
        older = self.root / f"{self.today()}_slew_older"
        older.mkdir()
        (older / "console.txt").write_text("kept\n", encoding="utf-8")
        cases = {"dragon-slew": ("_slew_", "removed"),
                 "dragon-align": ("_field_", "removed"),
                 "dragon-whereami": ("_whereami_", "removed"),
                 "dragon-watch": ("_polarwatch_", "no output written")}
        for name, (prefix, marker) in cases.items():
            with self.subTest(wrapper=name):
                out = self.root / f"{self.today()}{prefix}refuse-me"
                proc = self.run_wrapper(name, *self.wrapper_args()[name], "--label=refuse-me",
                                        mode="refuse")
                self.assertEqual(proc.returncode, 2, proc.stderr)
                self.assertFalse(out.exists(), f"{out} survived a refusal")
                self.assertIn(marker, proc.stdout + proc.stderr)
                if marker == "removed":
                    self.assertIn(f"removed {out}", proc.stdout + proc.stderr)
        self.assertTrue((older / "console.txt").is_file())
        self.assert_sentinel_intact()
        self.assertEqual(sorted(entry.name for entry in self.root.iterdir()),
                         [older.name])


if __name__ == "__main__":
    unittest.main()
