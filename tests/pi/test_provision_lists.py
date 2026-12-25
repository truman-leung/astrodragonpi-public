"""provision.sh: the REQUIRED_FILES lists, the sequence conffile installer (R11), step 6 (N5) and the
closing reboot/RTC advice (step 19/20), and step 15's uv cache warm-ups.

The block tests run from a throwaway bash harness that extracts the marked block of provision.sh
verbatim (the script itself cannot be sourced: it runs its 20 steps at the top level).  The harness
is not root, so its ``install`` shim drops the ``-o``/``-g`` arguments, and the step-6 harness
stubs the external commands (mkdir/blkid/findmnt/systemctl) it cannot run on a Mac; everything else
is the script's own code.
"""
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

PROVISION = Path(__file__).resolve().parents[2] / "pi" / "provision.sh"
REPO = PROVISION.parent
SEQUENCES = REPO / "sequences"

# The step functions and the harness shims; the block itself follows, extracted from provision.sh.
HARNESS_PRELUDE = """set -euo pipefail
SRC=$1
WORK=$2
SEQ_DIR=$WORK/adp-sequences
STATE_DIR=$WORK/state
SEQ_MANIFEST=$STATE_DIR/adp-sequences.sha256
mkdir -p "$STATE_DIR"
ASTRO_UID=$(id -u)
ASTRO_GID=$(id -g)
STEP_NO=20
STEP_LABEL=app
ok()      { printf '[%02d %s] ok\\n' "$STEP_NO" "$STEP_LABEL"; }
changed() { printf '[%02d %s] changed%s\\n' "$STEP_NO" "$STEP_LABEL" "${1:+ $1}"; }
warn()    { printf '[%02d %s] WARN %s\\n' "$STEP_NO" "$STEP_LABEL" "$1"; }
die()     { printf 'ERROR: %s\\n' "$*" >&2; exit 1; }
if ! command -v sha256sum >/dev/null 2>&1; then sha256sum() { shasum -a 256 "$@"; }; fi
install() {   # the harness is not root: chown targets are dropped, everything else is kept
  local -a argv=()
  while [[ $# -gt 0 ]]; do
    case $1 in
      -o|-g) shift 2 ;;
      *) argv+=("$1"); shift ;;
    esac
  done
  command install "${argv[@]}"
}
"""


def _array(text, name):
    match = re.search(rf"^{name}=\((.*?)\)", text, re.S | re.M)
    if match is None:
        raise AssertionError(f"{name} not found in provision.sh")
    return match.group(1).split()


def _installer_block(text):
    """The verbatim sequence-installer block (provision.sh keeps the markers for this harness)."""
    start = text.index("# >>> sequence installer")
    return text[start:text.index("# <<< sequence installer", start)]


class ProvisionListsTests(unittest.TestCase):
    def setUp(self):
        self.text = PROVISION.read_text()
        self.required = set(_array(self.text, "REQUIRED_FILES"))

    def test_every_installed_file_is_a_required_file(self):
        for name in ("BIN_SCRIPTS", "SHARE_PY", "APP_MODULES"):
            missing = sorted(set(_array(self.text, name)) - self.required)
            self.assertEqual(missing, [], f"{name} entries missing from REQUIRED_FILES")

    def test_required_files_exist_in_the_repo(self):
        missing = sorted(name for name in self.required if not (PROVISION.parent / name).is_file())
        self.assertEqual(missing, [])

    def test_every_file_the_app_loads_is_listed(self):
        """app/help.md and adp_preview_worker.py were missing from their lists (2026-12 review)."""
        static = {f"app/{path.relative_to(REPO / 'app')}" for path in (REPO / "app").rglob("*")
                  if path.is_file() and not path.name.startswith(".")}
        self.assertEqual(sorted(static - self.required), [])
        self.assertIn("adp_catalog.json", self.required)
        modules = {path.name for path in REPO.glob("adp_*.py")} | {"liveview.py"}
        self.assertEqual(set(_array(self.text, "APP_MODULES")), modules)
        self.assertEqual(sorted(modules - set(_array(self.text, "SHARE_PY"))), [])
        # step 9 flags the same set, so that step 20 restarts the service
        restart = re.search(r"^ *(\S+)\)\n *APP_FILES_CHANGED=1", self.text, re.M).group(1)
        self.assertEqual(set(restart.split("|")), modules)

    def test_every_tool_is_installed(self):
        self.assertEqual({path.name for path in REPO.glob("dragon-*")},
                         set(_array(self.text, "BIN_SCRIPTS")))
        self.assertEqual({path.name for path in REPO.glob("*.py")},
                         set(_array(self.text, "SHARE_PY")))


HARNESS_PYTHON_PRELUDE = """set -euo pipefail
NEED_UV_SCRIPT=0
TRAVEL_OPENCV_PIN=5.0.0.93
step()    { STEP_NO=$1; STEP_LABEL=$2; }
ok()      { printf '[%02d %s] ok\\n' "$STEP_NO" "$STEP_LABEL"; }
changed() { printf '[%02d %s] changed%s\\n' "$STEP_NO" "$STEP_LABEL" "${1:+ $1}"; }
warn()    { printf '[%02d %s] WARN %s\\n' "$STEP_NO" "$STEP_LABEL" "$1"; }
die()     { printf 'ERROR: %s\\n' "$*" >&2; exit 1; }
sudo()    { shift 3; "$@"; }     # sudo -u astronaut -H CMD
"""
# The fake uv records the --with set of each successful run; FAKE_BROKEN is a package that fails.
FAKE_UV = """#!/bin/sh
pins=""; prev=""
for arg in "$@"; do
  if [ "$prev" = --with ]; then pins="$pins $arg"; fi
  prev=$arg
done
case "$pins" in *"${FAKE_BROKEN:-nothing}"*) echo "error: no wheel" >&2; exit 1 ;; esac
echo "$pins" >> "$UV_LOG"
case "$pins" in
  *astropy*) echo "2.5.3 8.0.1" ;;
  *opencv*) echo "travel-cv-ok 2.5.3 5.0.0" ;;
  *pillow*) echo "image-pins-ok 2.5.3 12.3.0" ;;
esac
"""


def _python_block(text):
    """The verbatim step-15 block (provision.sh keeps the markers for this harness)."""
    start = text.index("# >>> python step")
    return text[start:text.index("# <<< python step", start)]


class ProvisionPythonStepTests(unittest.TestCase):
    """Step 15 warms every --with set the Pi tools use, and the alpha travel camera's opencv cannot
    take the live view's numpy + pillow down with it."""

    IMAGE_SET = frozenset({"numpy==2.5.3", "pillow==12.3.0"})

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.harness = self.tmp / "harness-python.sh"
        self.harness.write_text(HARNESS_PYTHON_PRELUDE + _python_block(PROVISION.read_text()),
                                encoding="utf-8")
        (self.tmp / "bin").mkdir()
        (self.tmp / "bin" / "uv").write_text(FAKE_UV, encoding="utf-8")
        (self.tmp / "bin" / "uv").chmod(0o755)
        self.log = self.tmp / "uv.log"

    def run_harness(self, broken=""):
        env = dict(os.environ, PATH=f"{self.tmp / 'bin'}:{os.environ['PATH']}", UV_LOG=str(self.log))
        env.pop("FAKE_BROKEN", None)
        if broken:
            env["FAKE_BROKEN"] = broken
        self.log.write_text("", encoding="utf-8")
        return subprocess.run(["bash", str(self.harness)], capture_output=True, text=True,
                              timeout=120, env=env)

    def warmed(self):
        return {frozenset(line.split()) for line in self.log.read_text(encoding="utf-8").splitlines()}

    def test_a_clean_run_prints_one_line_and_warms_every_set_in_use(self):
        proc = self.run_harness()
        self.assertEqual((proc.returncode, proc.stdout), (0, "[15 python] ok\n"), proc.stderr)
        used = set()
        for path in sorted(REPO.iterdir()):
            if not path.is_file() or path.suffix not in ("", ".py"):
                continue
            text = path.read_text(encoding="utf-8")
            for name, value in re.findall(r"^([A-Z]+_PIN)=(\S+)$", text, re.M):
                text = text.replace(f"${name}", value)
            # one command: consecutive --with PIN, as shell words or as a Python argument list
            for run in re.findall(r'(?:"?--with"?,?[\s\\]+"?[\w-]+==[\w.]+"?,?[\s\\]*)+', text):
                used.add(frozenset(re.findall(r"[\w-]+==[\w.]+", run)))
        self.assertIn(self.IMAGE_SET, used)
        self.assertEqual(len(used), 3, used)          # plate solving, live view/previews, travel camera
        self.assertEqual(self.warmed(), used)

    def test_a_failing_travel_camera_leaves_the_live_view_pins_warmed(self):
        proc = self.run_harness(broken="opencv")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn(self.IMAGE_SET, self.warmed())
        lines = proc.stdout.splitlines()
        self.assertEqual(lines[0], "[15 python] ok")
        self.assertEqual(len(lines), 2, lines)
        self.assertTrue(lines[1].startswith("[15 python] WARN travel camera (alpha): could not warm"))

    def test_a_failing_pillow_warns_and_names_the_live_view(self):
        proc = self.run_harness(broken="pillow")
        self.assertEqual(proc.returncode, 0, proc.stderr)      # step 20 decides from the cache
        self.assertIn("[15 python] WARN live view and previews: could not warm numpy==2.5.3 + "
                      "pillow==12.3.0", proc.stdout)

    def test_a_failing_plate_solve_stack_is_still_fatal(self):
        proc = self.run_harness(broken="astropy")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("ERROR: uv offline cache warm-up failed", proc.stderr)


# The step-6 harness: the variables provision.sh sets just before the block, the step functions
# and the external commands.  FAKE_SSD_DEV (empty = the SSD is not attached), FAKE_SSD_MOUNTED_AT
# and FAKE_MOUNT_UNUSABLE=1 are read from the environment by the stubs.
HARNESS_SSD_PRELUDE = """set -euo pipefail
WORK=$1
SSD_PARTUUID=00000000-0000-0000-0000-000000000000
SSD_MOUNT=$WORK/Volumes/DragonSSD
FSTAB=$WORK/fstab
touch "$FSTAB"
ASTRO_UID=$(id -u)
ASTRO_GID=$(id -g)
STEP_NO=6
STEP_LABEL=dragonssd
ok()      { printf '[%02d %s] ok\\n' "$STEP_NO" "$STEP_LABEL"; }
changed() { printf '[%02d %s] changed%s\\n' "$STEP_NO" "$STEP_LABEL" "${1:+ $1}"; }
warn()    { printf '[%02d %s] WARN %s\\n' "$STEP_NO" "$STEP_LABEL" "$1"; }
die()     { printf 'ERROR: %s\\n' "$*" >&2; exit 1; }
mkdir() {   # the stale-autofs case: mkdir on the mount point fails ("No such device")
  if [[ ${1:-} == -p && ${2:-} == "$SSD_MOUNT" && ${FAKE_MOUNT_UNUSABLE:-} == 1 ]]; then
    return 1
  fi
  command mkdir "$@"
}
blkid() {   # find the device, then its TYPE and LABEL, from FAKE_SSD_DEV
  local arg type="" label=""
  for arg in "$@"; do
    case $arg in
      TYPE) type=1 ;;
      LABEL) label=1 ;;
    esac
  done
  [[ -n ${FAKE_SSD_DEV:-} ]] || return 0
  if [[ -n $type ]]; then printf 'exfat\\n'
  elif [[ -n $label ]]; then printf 'DragonSSD\\n'
  else printf '%s\\n' "$FAKE_SSD_DEV"
  fi
}
findmnt() { [[ -n ${FAKE_SSD_MOUNTED_AT:-} ]] && printf '%s\\n' "$FAKE_SSD_MOUNTED_AT"; return 0; }
systemctl() { return 0; }
"""


def _dragonssd_block(text):
    """The verbatim step-6 block (provision.sh keeps the markers for this harness)."""
    start = text.index("# >>> dragonssd step")
    return text[start:text.index("# <<< dragonssd step", start)]


class ProvisionSsdStepTests(unittest.TestCase):
    """Step 6's WARN is worded by case (N5): a mount point that cannot be used while the SSD is
    attached must not claim the SSD is absent, and the fstab entry is written either way."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.mount = self.tmp / "Volumes" / "DragonSSD"
        script = HARNESS_SSD_PRELUDE + _dragonssd_block(PROVISION.read_text())
        self.harness = self.tmp / "harness-ssd.sh"
        self.harness.write_text(script, encoding="utf-8")

    def run_harness(self, **fake) -> str:
        env = dict(os.environ)
        for key in ("FAKE_SSD_DEV", "FAKE_SSD_MOUNTED_AT", "FAKE_MOUNT_UNUSABLE"):
            env.pop(key, None)
        env.update({key: str(value) for key, value in fake.items()})
        result = subprocess.run(["bash", str(self.harness), str(self.tmp)],
                                capture_output=True, text=True, timeout=120, env=env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout

    def fstab_text(self) -> str:
        return (self.tmp / "fstab").read_text(encoding="utf-8")

    def test_a_normal_run_is_silent_and_idempotent(self):
        out = self.run_harness(FAKE_SSD_DEV="/dev/sda1", FAKE_SSD_MOUNTED_AT=str(self.mount))
        self.assertEqual(out.strip(), "[06 dragonssd] changed")
        self.assertTrue(self.mount.is_dir())
        lines = self.fstab_text().splitlines()
        self.assertEqual(lines[0], "# astrodragonpi DragonSSD")
        self.assertTrue(lines[1].startswith(
            f"PARTUUID=00000000-0000-0000-0000-000000000000 {self.mount} exfat "), lines)
        out = self.run_harness(FAKE_SSD_DEV="/dev/sda1", FAKE_SSD_MOUNTED_AT=str(self.mount))
        self.assertEqual(out.strip(), "[06 dragonssd] ok")             # re-run: nothing to do
        self.assertEqual([line for line in self.fstab_text().splitlines()
                          if line.startswith("PARTUUID=")], [lines[1]])

    def test_an_absent_ssd_warns_and_still_writes_the_entry(self):
        out = self.run_harness()                                       # no SSD on blkid
        self.assertIn("[06 dragonssd] WARN SSD not attached; fstab entry written anyway", out)
        self.assertIn("# astrodragonpi DragonSSD", self.fstab_text())
        self.assertTrue(self.mount.is_dir())

    def test_a_stale_mount_point_with_the_ssd_attached_names_the_device(self):
        """The bug N5 names: mkdir fails but blkid finds the SSD, and the WARN said "not attached"."""
        out = self.run_harness(FAKE_MOUNT_UNUSABLE=1, FAKE_SSD_DEV="/dev/sda1")
        self.assertIn("is unusable (stale autofs mount?)", out)
        self.assertIn("(the SSD device /dev/sda1 is attached)", out)
        self.assertNotIn("not attached", out)
        self.assertIn("# astrodragonpi DragonSSD", self.fstab_text())

    def test_a_stale_mount_point_without_the_ssd_says_both(self):
        out = self.run_harness(FAKE_MOUNT_UNUSABLE=1)
        self.assertIn("is unusable (stale autofs mount?)", out)
        self.assertIn("the SSD is not attached either", out)
        self.assertIn("# astrodragonpi DragonSSD", self.fstab_text())


# The closing-block harness: the variables provision.sh sets before it, and nothing else.  CLOCK_GPS
# comes from --clock-gps (or the phase-2 marker) and STATE_DIR is /var/lib/astrodragonpi.
HARNESS_REBOOT_PRELUDE = """set -euo pipefail
WORK=$1
STATE_DIR=$WORK/state
mkdir -p "$STATE_DIR"
CLOCK_GPS=${CLOCK_GPS:-1}
"""


def _reboot_block(text):
    """The verbatim closing block (provision.sh keeps the markers for this harness)."""
    start = text.index("# >>> reboot advice")
    return text[start:text.index("# <<< reboot advice", start)]


class ProvisionRebootAdviceTests(unittest.TestCase):
    """Step 19/20's closing advice: the DS3231 text is for a run that has never set the RTC.

    A phase-2 re-run printed it after every run, even with ``rtc_written`` already present (bench
    2026-11-18, the RTC was set 2026-11-17).  ``Reboot now`` is printed either way.
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        script = HARNESS_REBOOT_PRELUDE + _reboot_block(PROVISION.read_text())
        self.harness = self.tmp / "harness-reboot.sh"
        self.harness.write_text(script, encoding="utf-8")
        (self.tmp / "state").mkdir()
        self.marker = self.tmp / "state" / "rtc_written"

    def run_harness(self, clock_gps=1) -> str:
        env = dict(os.environ)
        env["CLOCK_GPS"] = str(clock_gps)
        result = subprocess.run(["bash", str(self.harness), str(self.tmp)],
                                capture_output=True, text=True, timeout=120, env=env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout

    def test_the_first_phase_2_run_prints_the_reboot_line_and_the_rtc_advice(self):
        out = self.run_harness()
        self.assertEqual(out.splitlines()[0], "Reboot now: sudo reboot")
        self.assertIn("Leap status : Normal", out)
        self.assertIn("sudo hwclock --systohc && sudo touch /var/lib/astrodragonpi/rtc_written", out)

    def test_after_the_rtc_was_set_only_the_reboot_line_remains(self):
        self.marker.write_text("", encoding="utf-8")
        out = self.run_harness()
        self.assertEqual(out.splitlines(), ["Reboot now: sudo reboot"])

    def test_phase_1_never_prints_the_rtc_advice(self):
        out = self.run_harness(clock_gps=0)
        self.assertEqual(out.splitlines(), ["Reboot now: sudo reboot"])


class ProvisionSequenceInstallerTests(unittest.TestCase):
    """The conffile installer: a sequence edited on the Pi is kept -- and says so (R11)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        script = HARNESS_PRELUDE + _installer_block(PROVISION.read_text()) + "\ninstall_sequences\n"
        self.harness = self.tmp / "harness.sh"
        self.harness.write_text(script, encoding="utf-8")

    def run_harness(self) -> str:
        result = subprocess.run(["bash", str(self.harness), str(REPO), str(self.tmp)],
                                capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout

    def test_a_pi_edited_sequence_is_kept_and_named_in_a_warning(self):
        seq = self.tmp / "adp-sequences"
        seq.mkdir()
        edited = (SEQUENCES / "test-5s.esq").read_text(encoding="utf-8") + "\n# edited on the Pi\n"
        (seq / "test-5s.esq").write_text(edited, encoding="utf-8")
        out = self.run_harness()
        self.assertIn("[20 app] WARN kept test-5s.esq: edited on the Pi (differs from the repo, "
                      "not installed by provision)", out)
        self.assertEqual((seq / "test-5s.esq").read_text(encoding="utf-8"), edited)  # untouched
        self.assertEqual(len(list(seq.glob("*.esq"))), 12)          # the rest was installed
        manifest = (self.tmp / "state" / "adp-sequences.sha256").read_text(encoding="utf-8")
        self.assertNotIn("test-5s.esq", manifest)                   # and not recorded

    def test_a_fresh_install_installs_all_twelve_and_warns_about_none(self):
        out = self.run_harness()
        self.assertNotIn("WARN", out)
        seq = self.tmp / "adp-sequences"
        self.assertEqual(sorted(path.name for path in seq.glob("*.esq")),
                         sorted(path.name for path in SEQUENCES.glob("*.esq")))
        self.assertTrue((seq / "quick").is_dir())
        manifest = (self.tmp / "state" / "adp-sequences.sha256").read_text(encoding="utf-8")
        self.assertEqual(len(manifest.splitlines()), 12)


if __name__ == "__main__":
    unittest.main()
