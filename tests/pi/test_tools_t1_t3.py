"""Tests for the wave-1 tool changes: dragon-preflight --json/--only (T1), dragon-shutdown --check
(T3), the provision hotspot marker plus the preflight hotspot line (T9) and the INDI client that moved
to adp_indi.py (T7).

Stdlib unittest, no hardware and no root:
- the preflight runs put a stub bin directory first on PATH (chronyc, vcgencmd, lsusb, findmnt, df,
  swapon, uv, systemctl, fuser), so the same checks, statuses and details come out on macOS, in an
  Arch ARM container and on the Pi;
- dragon-shutdown --check runs against a fake exfat mount (a stub findmnt) with a fake holder (a stub
  fuser naming a real process), so it needs no SSD, no root and no Linux;
- the INDI round trip talks to a tiny in-process INDI server, so the moved client is exercised without
  the camera;
- `dragon-sync --check` runs against a throwaway toolkit tree (the lock is stubbed; only --check is
  used, so no self-test and no uv), so an installed push must PASS and a real difference is named.
The test that needs the real GNU df -BG is skipped on macOS (BSD tools).
"""
import base64
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PREFLIGHT = ROOT / "pi" / "dragon-preflight"
SHUTDOWN = ROOT / "pi" / "dragon-shutdown"
SYNC = ROOT / "pi" / "dragon-sync"
ADP_INDI = ROOT / "pi" / "adp_indi.py"
BURST_CAPTURE = ROOT / "pi" / "burst_capture.py"
BASH = shutil.which("bash") or "/bin/bash"

# the module under test (pi/adp_indi.py imports only the standard library)
sys.path.insert(0, str(ROOT / "pi"))
import adp_indi  # noqa: E402
from adp_indi import Camera, IndiClient, fits_check, switch_values  # noqa: E402

CHECK_LINE = re.compile(r"^(PASS|WARN|FAIL)  ([a-z0-9_]+): (.*)$")
ALL_CHECKS = ("clock hotspot power usb e4 guide_cam main_cam main_cam_link ssd swap rootfs platesolve "
              "toolkit travel rtc gps").split()
GNU_TOOL_REASON = "needs GNU df -BG/findmnt: macOS ships BSD df (no -BG/--output) and no findmnt"

STUB_SCRIPTS = {
    "chronyc": """#!/bin/sh
if [ "$1" = "-n" ] && [ "$2" = "tracking" ]; then
  echo "Reference ID    : C0A80201 (192.168.2.1)"
  echo "Leap status     : ${FAKE_LEAP_STATUS:-Normal}"
fi
exit 0
""",
    "vcgencmd": """#!/bin/sh
case "$1" in
  get_throttled) echo "throttled=0x0" ;;
  measure_temp) echo "temp=46.3'C" ;;
esac
exit 0
""",
    "lsusb": """#!/bin/sh
echo "Bus 001 Device 005: ID 03c3:120c ZWO ASI120MM Mini"
printf '%s\n' "${FAKE_MAIN_CAM_LINE:-Bus 002 Device 004: ID f266:9a0a SVBONY SV705C}"
exit 0
""",
    "findmnt": """#!/bin/sh
# The real findmnt prints two lines for an x-systemd.automount whose filesystem is mounted; FAKE_FSTYPE
# picks the case: exfat (mounted), autofs (attached but idle) or none (nothing attached).
if [ "${FAKE_FSTYPE:-exfat}" = "none" ]; then exit 0; fi
if [ "${FAKE_FSTYPE:-exfat}" = "exfat" ]; then echo "autofs"; fi
echo "${FAKE_FSTYPE:-exfat}"
exit 0
""",
    "df": """#!/bin/sh
printf 'Avail\n%sG\n' "${FAKE_FREE_GB:-90}"
exit 0
""",
    "swapon": """#!/bin/sh
printf 'NAME TYPE SIZE USED PRIO\n/swapfile file 2G 0B -2\n'
exit 0
""",
    "uv": """#!/bin/sh
printf '2000a stale-ok 2026-11-01 7\n'
exit 0
""",
    "systemctl": """#!/bin/sh
# the marker proves nothing reached `systemctl poweroff`
if [ -n "${FAKE_SYSTEMCTL_MARKER:-}" ]; then : > "$FAKE_SYSTEMCTL_MARKER"; fi
# FAKE_CHRONYD_ACTIVE=0 models the INDI GPSD driver having disabled NTP (the chronyd unit is
# inactive); every other unit (gpsd) stays active. --quiet prints nothing, like the real one.
if [ "$1" = "is-active" ]; then
  unit=$2; case "$unit" in --quiet) unit=$3 ;; esac
  if [ "$unit" = "chronyd" ] && [ "${FAKE_CHRONYD_ACTIVE:-1}" != "1" ]; then
    case " $* " in *" --quiet "*) ;; *) echo inactive ;; esac
    exit 3
  fi
  case " $* " in *" --quiet "*) ;; *) echo active ;; esac
  exit 0
fi
exit 0
""",
    "fuser": """#!/bin/sh
# fuser -m <mount> prints the holder PIDs on stdout; an unmounted mount point has none
if [ "${FAKE_FSTYPE:-exfat}" = "none" ]; then exit 0; fi
if [ -n "${FAKE_FUSER_PIDS:-}" ]; then printf ' %s' $FAKE_FUSER_PIDS; fi
exit 0
""",
}


HEALTHY_USB = ("usb1", "usb2", "1-0:1.0", "2-0:1.0", "1-1", "1-1:1.0", "1-1.3", "1-1.4", "2-2",
               "2-2:1.0", "2-2.1", "2-2.2")
DEAD_USB = ("usb1", "usb2", "1-0:1.0", "2-0:1.0")          # H12: only the two root hubs left


def make_usb_sysfs(directory, names):
    """A /sys/bus/usb/devices stand-in: one empty directory per entry."""
    shutil.rmtree(directory, ignore_errors=True)
    directory.mkdir(parents=True)
    for name in names:
        (directory / name).mkdir()
    return directory


def write_stubs(directory):
    directory.mkdir(parents=True, exist_ok=True)
    for name, body in STUB_SCRIPTS.items():
        path = directory / name
        path.write_text(body)
        path.chmod(0o755)
    return directory


def gnu_df_available():
    """Does the df this test would run accept dragon-preflight's `-BG --output=avail`?"""
    try:
        run = subprocess.run(["df", "-BG", "--output=avail", "/"], capture_output=True, text=True,
                             timeout=30)
    except OSError:
        return False
    return run.returncode == 0


def parse_lines(stdout):
    rows = []
    for line in stdout.splitlines():
        match = CHECK_LINE.match(line)
        if match is None:
            raise AssertionError(f"not a dragon-preflight line: {line!r}")
        rows.append((match.group(1), match.group(2), match.group(3)))
    return rows


class ToolTestCase(unittest.TestCase):
    """Scratch dirs, a stub PATH and the runner shared by the preflight and shutdown tests."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="adp-tools-test-"))
        cls.stubs = write_stubs(cls.tmp / "bin")
        # the same stubs without df, so the real df (and its -BG support) is used
        cls.stubs_no_df = cls.tmp / "bin-nodf"
        cls.stubs_no_df.mkdir()
        for path in cls.stubs.iterdir():
            if path.name != "df":
                (cls.stubs_no_df / path.name).symlink_to(path)
        cls.home = cls.tmp / "home"
        cls.home.mkdir()
        cls.state = cls.tmp / "state"
        cls.state.mkdir()
        cls.ssd = cls.tmp / "ssd"
        (cls.ssd / "Astrophotography").mkdir(parents=True)
        cls.buffer = cls.tmp / "buffer"
        cls.buffer.mkdir()
        # a healthy Pi 4 USB tree (two root hubs, the VL805's hub, an external hub, SSD, both
        # cameras, the E4) and a clean kernel log: the usb check reads these, never the host's
        cls.usb = cls.tmp / "usb-sysfs"
        make_usb_sysfs(cls.usb, HEALTHY_USB)
        cls.klog = cls.tmp / "kernel.log"
        cls.klog.write_text("usb 2-2.1: new SuperSpeed USB device number 3 using xhci_hcd\n")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def environ(self, stubs=None, **overrides):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("ADP_", "FAKE_", "UV"))}
        env.update(PATH=f"{stubs or self.stubs}:{os.environ.get('PATH', '')}",
                   HOME=str(self.home),
                   UV=str(self.stubs / "uv"),
                   ADP_SSD_ROOT=str(self.ssd),
                   ADP_BUFFER=str(self.buffer),
                   ADP_STATE_DIR=str(self.state),
                   ADP_USB_SYSFS=str(self.usb),
                   ADP_USB_KERNEL_LOG=str(self.klog),
                   FAKE_FSTYPE="exfat",
                   FAKE_FREE_GB="90",
                   FAKE_LEAP_STATUS="Normal")
        env.update({key: str(value) for key, value in overrides.items()})
        return env

    def run_tool(self, script, *args, stubs=None, **overrides):
        return subprocess.run([BASH, str(script), *args], capture_output=True, text=True,
                              env=self.environ(stubs=stubs, **overrides), timeout=120)


class PreflightTests(ToolTestCase):
    """T1 (--json, --only) and T9 (the hotspot line) for dragon-preflight."""

    def preflight(self, *args, **overrides):
        return self.run_tool(PREFLIGHT, *args, **overrides)

    def assert_parity(self, *args, **overrides):
        """Run the tool in text and in JSON mode with one environment and compare the two."""
        text = self.preflight(*args, **overrides)
        payload_run = self.preflight("--json", *args, **overrides)
        rows = parse_lines(text.stdout)
        self.assertEqual(payload_run.stdout.count("\n"), 1, "--json prints one line only")
        payload = json.loads(payload_run.stdout)
        self.assertEqual(list(payload), ["checks", "exit_code"])
        self.assertEqual([(c["status"], c["check"], c["detail"]) for c in payload["checks"]], rows)
        self.assertEqual(payload["exit_code"], text.returncode)
        self.assertEqual(payload_run.returncode, text.returncode)
        self.assertEqual(payload_run.stderr, text.stderr)
        return rows, payload, text

    def test_every_check_agrees_between_text_and_json(self):
        names = list(ALL_CHECKS)
        rows, payload, text = self.assert_parity("--only", ",".join(names))
        # check_travel stays silent without a calibration file, so it prints no line at all
        self.assertEqual([row[1] for row in rows], [name for name in names if name != "travel"])
        status = {row[1]: row[0] for row in rows}
        detail = {row[1]: row[2] for row in rows}
        # the stub environment: a synchronized clock, no power fault, both cameras on USB, an exfat
        # SSD, swap and root space. The hotspot password has never been set (T9), and the D80
        # database and a Pi toolkit are not on a dev box.
        for name in ("clock", "power", "usb", "guide_cam", "main_cam", "ssd", "swap", "rootfs"):
            self.assertEqual(status[name], "PASS", f"{name}: {detail[name]}")
        self.assertEqual(status["hotspot"], "WARN")
        self.assertIn("default hotspot password", detail["hotspot"])
        # hardware-optional and alpha checks must never FAIL (AGENTS.md)
        for name in ("hotspot", "ssd", "swap", "rootfs", "platesolve", "toolkit", "main_cam_link"):
            if name in status:
                self.assertNotEqual(status[name], "FAIL", f"{name}: {detail[name]}")
        # exit 1 exactly when some line is FAIL (e4 has no hardware attached here)
        self.assertEqual(text.returncode, 1 if "FAIL" in {row[0] for row in rows} else 0)
        self.assertIn({row[0] for row in rows}, [{"PASS", "WARN"}, {"PASS", "WARN", "FAIL"}])

    def test_a_fail_is_exit_1_in_both_modes(self):
        rows, payload, text = self.assert_parity(
            "--only", "clock,main_cam", FAKE_LEAP_STATUS="None",
            FAKE_MAIN_CAM_LINE="Bus 002 Device 004: ID 0000:0000 Generic Webcam")
        self.assertEqual([(row[0], row[1]) for row in rows],
                         [("FAIL", "clock"), ("FAIL", "main_cam")])
        self.assertEqual(text.returncode, 1)
        self.assertEqual(payload["exit_code"], 1)
        self.assertIn("run time sync", payload["checks"][0]["detail"])

    def test_clock_warns_when_chrony_is_off(self):
        """The INDI GPSD driver disables NTP on connect: an RTC clock must not read as a quiet PASS."""
        rtc_dev = self.tmp / "rtc0"
        rtc_dev.write_text("x", encoding="ascii")
        rtc_since = self.tmp / "rtc-since"
        rtc_since.write_text(str(int(time.time())), encoding="ascii")
        (self.state / "rtc_written").touch()
        self.addCleanup(lambda: (self.state / "rtc_written").unlink(missing_ok=True))
        rows, payload, text = self.assert_parity(
            "--only", "clock", FAKE_LEAP_STATUS="None", FAKE_CHRONYD_ACTIVE="0",
            ADP_RTC_DEV=str(rtc_dev), ADP_RTC_SINCE=str(rtc_since))
        self.assertEqual([(row[0], row[1]) for row in rows], [("WARN", "clock")])
        self.assertIn("chrony is off (inactive)", payload["checks"][0]["detail"])
        self.assertIn("timedatectl set-ntp true", payload["checks"][0]["detail"])
        self.assertEqual(text.returncode, 0)                       # WARN never fails
        rows, payload, text = self.assert_parity(
            "--only", "clock", FAKE_LEAP_STATUS="None",
            ADP_RTC_DEV=str(rtc_dev), ADP_RTC_SINCE=str(rtc_since))
        self.assertEqual([(row[0], row[1]) for row in rows], [("PASS", "clock")])
        self.assertIn("from DS3231", payload["checks"][0]["detail"])

    def test_only_runs_a_subset_in_the_canonical_order(self):
        for args, expected in ((("--only", "ssd,swap"), ["ssd", "swap"]),
                               (("--only", "swap,ssd"), ["ssd", "swap"]),
                               (("--only=hotspot",), ["hotspot"]),
                               (("--only", "rtc,gps"), ["rtc", "gps"]),
                               (("--only", " gps , rtc "), ["rtc", "gps"]),
                               (("--only", "clock,clock"), ["clock"]),
                               (("--only", "travel"), [])):
            with self.subTest(args=args):
                rows, payload, text = self.assert_parity(*args)
                self.assertEqual([row[1] for row in rows], expected)
                self.assertEqual([check["check"] for check in payload["checks"]], expected)
        # --only names the phase-2 checks even without the clock_gps_enabled marker, and they WARN
        # without the hardware (never FAIL)
        rows, payload, _ = self.assert_parity("--only", "rtc,gps")
        self.assertEqual({row[0] for row in rows}, {"WARN"})

    def test_usb_line_for_each_state(self):
        """H12: PASS on a healthy tree; FAIL only for root hubs alone plus "HC died" this boot."""
        dead = make_usb_sysfs(self.tmp / "usb-dead", DEAD_USB)
        died = self.tmp / "kernel-died.log"
        died.write_text("usb 2-2.2: device not accepting address 5, error -71\n"
                        "xhci_hcd 0000:01:00.0: WARNING: Host System Error\n"
                        "xhci_hcd 0000:01:00.0: HC died; cleaning up\n")
        enum = self.tmp / "kernel-71.log"
        enum.write_text("usb 2-2.2: device descriptor read/64, error -71\n"
                        "usb 2-2.2: device not accepting address 5, error -71\n")
        cases = (
            ({}, "PASS", "6 USB devices on 2 root hubs, no USB errors in this boot's kernel log", 0),
            ({"ADP_USB_KERNEL_LOG": self.tmp / "no-such-log"}, "PASS",
             "6 USB devices on 2 root hubs (kernel log not readable)", 0),
            ({"ADP_USB_SYSFS": dead, "ADP_USB_KERNEL_LOG": died}, "FAIL",
             "the USB controller died this boot (kernel: HC died)", 1),
            ({"ADP_USB_SYSFS": dead}, "WARN", "no HC died in this boot's kernel log", 0),
            ({"ADP_USB_SYSFS": dead, "ADP_USB_KERNEL_LOG": self.tmp / "no-such-log"}, "WARN",
             "(kernel log not readable): if anything is plugged in, the Pi's USB controller has "
             "stopped; reboot the Pi", 0),
            ({"ADP_USB_KERNEL_LOG": died}, "WARN", "kernel logged HC died earlier this boot", 0),
            ({"ADP_USB_KERNEL_LOG": enum}, "WARN", "2 USB errors this boot (error -71", 0),
            ({"ADP_USB_SYSFS": self.tmp / "no-such-sysfs"}, "WARN", "USB state unknown", 0),
            ({"ADP_USB_SYSFS": make_usb_sysfs(self.tmp / "usb-empty", ())}, "WARN",
             "no USB root hub", 0),
        )
        for overrides, status, fragment, code in cases:
            with self.subTest(overrides=overrides):
                rows, payload, text = self.assert_parity("--only", "usb", **overrides)
                self.assertEqual(len(rows), 1)
                self.assertEqual((rows[0][0], rows[0][1]), (status, "usb"), rows[0][2])
                self.assertIn(fragment, rows[0][2])
                self.assertEqual(text.returncode, code)

    def test_details_survive_json_escaping(self):
        # the buffer path reaches the ssd detail and carries a quote and a backslash (json_escape)
        quirky = Path(str(self.tmp / 'buf"q') + chr(92) + 'b')
        quirky.mkdir(exist_ok=True)
        rows, payload, _ = self.assert_parity("--only", "ssd", FAKE_FSTYPE="none",
                                              ADP_BUFFER=str(quirky))
        detail = payload["checks"][0]["detail"]
        self.assertIn(str(quirky), detail)
        self.assertIn('"', detail)
        self.assertIn(chr(92), detail)

    def test_a_multi_line_detail_stays_one_line_in_both_modes(self):
        """findmnt printing two lines used to break the text line in two and corrupt the JSON."""
        rows, payload, text = self.assert_parity("--only", "ssd", FAKE_FSTYPE="vfat\next4")
        self.assertEqual([(row[0], row[1]) for row in rows], [("FAIL", "ssd")])
        self.assertTrue(rows[0][2].endswith("is not an exfat mount (findmnt: vfat ext4)"), rows[0][2])
        self.assertEqual(text.returncode, 1)
        rows, _, _ = self.assert_parity("--only", "ssd", FAKE_FSTYPE="vfat\r\n\tnt\x1b[0m\x01fs")
        self.assertTrue(rows[0][2].endswith("(findmnt: vfat   nt [0m fs)"), rows[0][2])

    def test_rtc_and_main_cam_link_honour_their_overrides(self):
        rtc_dev = self.tmp / "rtc-override"
        rtc_dev.write_text("", encoding="ascii")
        rows, _, text = self.assert_parity("--only", "rtc", ADP_RTC_DEV=self.tmp / "no-such-rtc")
        self.assertEqual((rows[0][0], rows[0][2][:19]), ("WARN", "DS3231 not detected"))
        rows, _, _ = self.assert_parity("--only", "rtc", ADP_RTC_DEV=rtc_dev)
        self.assertEqual((rows[0][0], rows[0][2][:13]), ("WARN", "RTC never set"))
        (self.state / "rtc_written").touch()
        self.addCleanup(lambda: (self.state / "rtc_written").unlink(missing_ok=True))
        rows, _, text = self.assert_parity("--only", "rtc", ADP_RTC_DEV=rtc_dev)
        self.assertEqual(rows, [("PASS", "rtc", f"{rtc_dev} present and set")])

        usb = make_usb_sysfs(self.tmp / "usb-link", HEALTHY_USB)
        rows, _, _ = self.assert_parity("--only", "main_cam_link", ADP_USB_SYSFS=usb)
        self.assertEqual(rows[0][0], "WARN")
        self.assertTrue(rows[0][2].endswith(f"under {usb}"), rows[0][2])
        for name, value in (("idVendor", "f266"), ("idProduct", "9a0a"), ("speed", "5000")):
            (usb / "2-2.2" / name).write_text(value + "\n", encoding="ascii")
        rows, _, _ = self.assert_parity("--only", "main_cam_link", ADP_USB_SYSFS=usb)
        self.assertEqual(rows, [("PASS", "main_cam_link", "USB 5000 Mb/s link (f266:9a0a)")])
        (usb / "2-2.2" / "speed").write_text("480\n", encoding="ascii")
        rows, _, text = self.assert_parity("--only", "main_cam_link", ADP_USB_SYSFS=usb)
        self.assertEqual((rows[0][0], text.returncode), ("WARN", 0))
        self.assertIn("USB 2 link at 480 Mb/s", rows[0][2])

    def test_hotspot_line_flips_warn_to_pass_with_the_marker(self):
        rows, _, text = self.assert_parity("--only", "hotspot")
        self.assertEqual((rows[0][0], rows[0][1]), ("WARN", "hotspot"))
        self.assertEqual(text.returncode, 0)
        marker = self.state / "hotspot_psk_set"
        marker.write_text("")
        try:
            rows, payload, text = self.assert_parity("--only", "hotspot")
            self.assertEqual((rows[0][0], rows[0][1]), ("PASS", "hotspot"))
            self.assertIn("not the AstroArch default", rows[0][2])
            self.assertEqual(text.returncode, 0)
            self.assertEqual(payload["exit_code"], 0)
        finally:
            marker.unlink()

    def test_bad_arguments_exit_2_with_usage(self):
        for args in (("--only", "nope"), ("--only",), ("--only", ","), ("--nope",), ("-h",)):
            with self.subTest(args=args):
                run = self.preflight(*args)
                self.assertEqual(run.returncode, 2)
                self.assertEqual(run.stdout, "")
                self.assertIn("usage: dragon-preflight", run.stderr)

    @unittest.skipUnless(gnu_df_available(), GNU_TOOL_REASON)
    def test_ssd_free_space_uses_the_real_df(self):
        """With the real df (not the stub) the free-space figure is still produced."""
        rows, payload, text = self.assert_parity("--only", "ssd", stubs=self.stubs_no_df)
        detail = rows[0][2]
        self.assertEqual(rows[0][1], "ssd")
        self.assertNotIn("could not be read", detail)
        self.assertRegex(detail, r"\d+ GB free")

    def test_full_run_parity(self):
        """No --only: every check in the documented order, plus the phase-2 pair behind its marker."""
        rows, payload, text = self.assert_parity()
        # travel stays silent without a calibration file; rtc/gps need the phase-2 marker
        self.assertEqual([row[1] for row in rows],
                         [name for name in ALL_CHECKS if name not in ("travel", "rtc", "gps")])
        (self.state / "clock_gps_enabled").touch()
        try:
            rows, payload, text = self.assert_parity()
            self.assertEqual([row[1] for row in rows],
                             [name for name in ALL_CHECKS if name != "travel"])
        finally:
            (self.state / "clock_gps_enabled").unlink()


class ToolkitCheckTests(ToolTestCase):
    """`dragon-sync --check` and the preflight `toolkit` line.

    Bench 2026-11-18: the Pi's session locale is en_US.UTF-8 (/etc/locale.conf), while the Mac's push
    writes the MANIFEST over ssh with LANG unset. glibc's collation ignores '_' and '.', so the two
    sides ordered ./verify_oct05.py and ./verify_oct05_field.py differently, and all ten preflights
    of an installed push reported "differs: 0 changed, 0 added, 0 removed". The line order of a
    MANIFEST is not a difference, and a real difference must name the modules.
    """

    STAMP = "20260101T000000Z"
    MODULES = ("a.py", "b.py", "verify_oct05.py", "verify_oct05_field.py")

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="adp-toolkit-test-")
        self.addCleanup(self._tmp.cleanup)
        work = Path(self._tmp.name)
        self.home = work / "home"
        self.root = self.home / "astrodragonpi-toolkit"
        self.incoming = self.root / "incoming" / "analysis"
        self.analysis = self.root / "versions" / self.STAMP / "stars" / "2026-10-06" / "analysis"
        self.incoming.mkdir(parents=True)
        self.analysis.mkdir(parents=True)
        self.bin = work / "bin"
        self.bin.mkdir()
        # --check takes the toolkit's flock (util-linux only, so macOS needs the stub) and hashes
        # with sha256sum (coreutils: the Pi has both; a bare macOS has shasum)
        self.write_stub("flock", "#!/bin/sh\nexit 0\n")
        if shutil.which("sha256sum") is None:
            self.write_stub("sha256sum", f'#!/bin/sh\nexec "{shutil.which("shasum")}" -a 256 "$@"\n')
        if shutil.which("timeout") is None:            # preflight wraps the check in `timeout 30`
            self.write_stub("timeout", '#!/bin/sh\nshift\nexec "$@"\n')
        # preflight calls dragon-sync from PATH: run the repo's own script, not a stub
        (self.bin / "dragon-sync").symlink_to(SYNC)
        for name in self.MODULES:
            (self.incoming / name).write_text(f"# {name}\n", encoding="utf-8")
            (self.analysis / name).write_text(f"# {name}\n", encoding="utf-8")
        self.write_manifest()
        (self.root / "current").symlink_to(f"versions/{self.STAMP}")

    def write_stub(self, name, body):
        (self.bin / name).write_text(body, encoding="utf-8")
        (self.bin / name).chmod(0o755)

    def write_manifest(self, lines=None):
        """Write the installed copy's MANIFEST.sha256 the way the Mac's push writes it: one
        "<sha256>  ./name.py" per module, ordered by name (find | LC_ALL=C sort -z | sha256sum)."""
        if lines is None:
            lines = [f"{hashlib.sha256((self.analysis / name).read_bytes()).hexdigest()}  ./{name}"
                     for name in sorted(self.MODULES)]  # byte order, i.e. LC_ALL=C sort -z
        (self.root / "versions" / self.STAMP / "MANIFEST.sha256").write_text(
            "\n".join(lines) + "\n", encoding="utf-8")

    def sync_check(self, **env_extra):
        return subprocess.run([BASH, str(SYNC), "--check"], capture_output=True, text=True,
                              env=self.environ(stubs=self.bin, HOME=self.home, **env_extra),
                              timeout=120)

    def preflight_toolkit(self, **env_extra):
        return self.run_tool(PREFLIGHT, "--only", "toolkit", stubs=self.bin, HOME=self.home,
                             **env_extra)

    def test_an_installed_push_passes_whatever_the_locale(self):
        for locale in ({"LC_ALL": "C"}, {"LANG": "en_US.UTF-8", "LC_ALL": "en_US.UTF-8"}):
            with self.subTest(locale=locale):
                run = self.sync_check(**locale)
                self.assertEqual(run.stdout, "same\n")
                self.assertEqual(run.returncode, 0)

    def test_a_manifest_written_in_another_order_is_not_a_difference(self):
        rows = (self.root / "versions" / self.STAMP / "MANIFEST.sha256").read_text().splitlines()
        self.write_manifest(lines=list(reversed(rows)))
        run = self.sync_check(LANG="en_US.UTF-8", LC_ALL="en_US.UTF-8")
        self.assertEqual(run.stdout, "same\n")
        self.assertEqual(run.returncode, 0)

    def test_a_real_difference_is_counted_and_named(self):
        (self.incoming / "b.py").write_text("# b.py changed\n", encoding="utf-8")
        (self.incoming / "c.py").write_text("# c.py\n", encoding="utf-8")
        (self.incoming / "a.py").unlink()
        run = self.sync_check()
        self.assertEqual(run.stdout,
                         "differs: 1 changed, 1 added, 1 removed: "
                         "changed b.py; added c.py; removed a.py\n")
        self.assertEqual(run.returncode, 10)

    def test_preflight_passes_when_the_last_push_is_installed(self):
        run = self.preflight_toolkit(LANG="en_US.UTF-8", LC_ALL="en_US.UTF-8")
        self.assertEqual(run.returncode, 0)
        self.assertEqual(run.stdout,
                         f"PASS  toolkit: {self.STAMP}, matches the last push from the Mac\n")

    def test_preflight_warns_and_names_the_files_when_the_push_is_not_installed(self):
        (self.incoming / "b.py").write_text("# b.py changed\n", encoding="utf-8")
        run = self.preflight_toolkit(LANG="en_US.UTF-8", LC_ALL="en_US.UTF-8")
        self.assertEqual(run.returncode, 0)            # toolkit never FAILs
        self.assertEqual(run.stdout,
                         "WARN  toolkit: the last push from the Mac is not installed "
                         "(1 changed, 0 added, 0 removed: changed b.py): "
                         "rerun mac/dragon-sync.sh and read its self-test\n")


class ShutdownCheckTests(ToolTestCase):
    """T3: dragon-shutdown --check lists the SSD holders, needs no root and powers nothing off."""

    def check(self, *args, **overrides):
        marker = self.tmp / "systemctl-was-called"
        overrides.setdefault("FAKE_SYSTEMCTL_MARKER", str(marker))
        return self.run_tool(SHUTDOWN, "--check", *args, **overrides), marker

    def test_check_lists_a_holder_and_exits_2(self):
        holder = subprocess.Popen(["sleep", "30"])
        try:
            run, marker = self.check(FAKE_FUSER_PIDS=str(holder.pid))
            self.assertEqual(run.returncode, 2)
            self.assertEqual(run.stdout.count("\n"), 1, "--check prints one JSON line")
            payload = json.loads(run.stdout)
            self.assertEqual(payload["mount"], str(self.ssd))
            self.assertIs(payload["mounted"], True)
            self.assertEqual(payload["fstype"], "exfat")
            self.assertEqual(payload["exit_code"], 2)
            self.assertEqual([item["pid"] for item in payload["holders"]], [holder.pid])
            self.assertIn("sleep", payload["holders"][0]["command"])
            self.assertFalse(marker.exists(), "poweroff must never be reached")
        finally:
            holder.terminate()
            holder.wait()

    def test_check_lists_every_holder(self):
        holders = [subprocess.Popen(["sleep", "30"]) for _ in range(2)]
        try:
            run, _ = self.check(FAKE_FUSER_PIDS=" ".join(str(h.pid) for h in holders))
            self.assertEqual(run.returncode, 2)
            payload = json.loads(run.stdout)
            self.assertEqual([item["pid"] for item in payload["holders"]],
                             [holder.pid for holder in holders])
        finally:
            for holder in holders:
                holder.terminate()
            for holder in holders:
                holder.wait()

    def test_check_without_holders_exits_0(self):
        run, marker = self.check()
        payload = json.loads(run.stdout)
        self.assertEqual(payload, {"mount": str(self.ssd), "mounted": True, "fstype": "exfat",
                                   "holders": [], "exit_code": 0})
        self.assertEqual(run.returncode, 0)
        self.assertEqual(run.stderr, "")
        self.assertFalse(marker.exists(), "poweroff must never be reached")

    def test_check_without_a_mounted_ssd_exits_0(self):
        run, marker = self.check(FAKE_FSTYPE="none", FAKE_FUSER_PIDS="1")
        payload = json.loads(run.stdout)
        self.assertIs(payload["mounted"], False)
        self.assertEqual(payload["fstype"], "")
        self.assertEqual(payload["holders"], [])
        self.assertEqual(run.returncode, 0)
        self.assertFalse(marker.exists(), "poweroff must never be reached")

    def test_check_reports_an_attached_but_idle_ssd(self):
        # the automount is in place but the exfat filesystem is not mounted: nothing can hold it
        run, marker = self.check(FAKE_FSTYPE="autofs", FAKE_FUSER_PIDS="1")
        payload = json.loads(run.stdout)
        self.assertIs(payload["mounted"], False)
        self.assertEqual(payload["fstype"], "autofs")
        self.assertEqual(payload["holders"], [])
        self.assertEqual(run.returncode, 0)
        self.assertFalse(marker.exists(), "poweroff must never be reached")

    def test_check_accepts_json_and_unknown_arguments_exit_2(self):
        run, _ = self.check("--json")
        self.assertEqual(run.returncode, 0)
        self.assertEqual(json.loads(run.stdout)["exit_code"], 0)
        for args in (("--nope",), ("-h",)):
            with self.subTest(args=args):
                run = self.run_tool(SHUTDOWN, "--check", *args,
                                    FAKE_SYSTEMCTL_MARKER=str(self.tmp / "called"))
                self.assertEqual(run.returncode, 2)
                self.assertEqual(run.stdout, "")
                self.assertIn("usage:", run.stderr)

    @unittest.skipIf(os.geteuid() == 0, "the refusal path needs a non-root user")
    def test_normal_path_still_refuses_non_root(self):
        run = self.run_tool(SHUTDOWN, FAKE_SYSTEMCTL_MARKER=str(self.tmp / "called"))
        self.assertEqual(run.returncode, 1)
        self.assertEqual(run.stdout, "")
        self.assertIn("run with sudo", run.stderr)
        self.assertFalse((self.tmp / "called").exists())


class ProvisionStep12Tests(unittest.TestCase):
    """T9: the marker is written by step 12 and read from the state dir by the preflight."""

    def test_provision_writes_the_marker_on_a_password_change(self):
        source = (ROOT / "pi" / "provision.sh").read_text()
        self.assertIn("install -o root -g root -m 0644 /dev/null "
                      "/var/lib/astrodragonpi/hotspot_psk_set", source)
        # the marker sits inside the password_changed branch, behind the change itself
        branch = source.index("password_changed=1")
        self.assertLess(branch, source.index("hotspot_psk_set"))
        # ... and the new module is deployed
        self.assertIn("adp_indi.py", source)

    def test_preflight_reads_the_marker_from_the_state_dir(self):
        self.assertIn("$STATE_DIR/hotspot_psk_set", PREFLIGHT.read_text())


INDI_MESSAGE = re.compile(rb"<(?!\?)([a-zA-Z]+)([^>]*?)(?:/>|>(.*?)</\1>)", re.S)
INDI_ATTR = re.compile(rb'([a-zA-Z]+)="([^"]*)"')
DEVICE = "SVBONY CCD SV705C"


def synthetic_fits(width=64, height=16, exposure=1.0, date_obs="2026-11-08T00:00:00.000"):
    """A minimal valid RAW16 FITS (header, payload, 2880-byte padding), as fits_check reads it."""
    def card(key, value):
        return f"{key:<8}= {value:>20}".encode("ascii").ljust(80)[:80]

    cards = [card("SIMPLE", "T"), card("BITPIX", 16), card("NAXIS", 2), card("NAXIS1", width),
             card("NAXIS2", height), card("EXPTIME", exposure), card("DATE-OBS", f"'{date_obs}'"),
             b"END".ljust(80)]
    header = b"".join(cards)
    header += b" " * (-len(header) % 2880)
    payload = bytes(width * height * 2)
    return header + payload + bytes(-len(payload) % 2880)


class FakeIndiServer:
    """A tiny INDI XML server with one CCD: enough for adp_indi's Camera round trip."""

    def __init__(self):
        self.error = None
        self.switch_sets = []     # (property name, the element that was set On)
        self.number_sets = []     # (property name, {element: value})
        self.blob_modes = []      # (device, mode, name)
        self.frames = 0
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(1)
        self.port = self.sock.getsockname()[1]
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass

    def _serve(self):
        try:
            conn, _ = self.sock.accept()
        except OSError:
            return
        with conn:
            buffer = b""
            while True:
                try:
                    data = conn.recv(65536)
                except OSError:                # the client closed the socket
                    return
                if not data:
                    return
                buffer += data
                while True:
                    match = INDI_MESSAGE.search(buffer)
                    if match is None:
                        break
                    buffer = buffer[match.end():]
                    try:
                        reply = self._reply(match)
                    except Exception as exc:   # the test re-raises this
                        self.error = exc
                        return
                    if reply:
                        try:
                            conn.sendall(reply)
                        except OSError:
                            return

    @staticmethod
    def _elements(body):
        return [m.group(1).decode()
                for m in re.finditer(rb'<one(?:Switch|Number|Text) name="([^"]*)"', body)]

    @staticmethod
    def _on_elements(body):
        return {m.group(1).decode() for m in re.finditer(rb'name="([^"]*)">\s*On\s*<', body)}

    def _definitions(self, device):
        tag = f'device="{device}"'

        def switches(name, values):
            body = "".join(f'<oneSwitch name="{k}">{v}</oneSwitch>' for k, v in values)
            return f'<defSwitchVector {tag} name="{name}" state="Ok">{body}</defSwitchVector>'

        def numbers(name, values):
            body = "".join(f'<oneNumber name="{k}">{v}</oneNumber>' for k, v in values)
            return f'<defNumberVector {tag} name="{name}" state="Idle">{body}</defNumberVector>'

        return "".join([
            switches("CONNECTION", [("CONNECT", "Off"), ("DISCONNECT", "On")]),
            numbers("CCD_EXPOSURE", [("CCD_EXPOSURE_VALUE", "0")]),
            switches("CCD1", [("BLOB", "Off")]),
            switches("UPLOAD_MODE", [("UPLOAD_CLIENT", "Off"), ("UPLOAD_LOCAL", "On")]),
            switches("CCD_TRANSFER_FORMAT", [("FORMAT_FITS", "On")]),
            switches("CCD_COMPRESSION", [("CCD_RAW", "On")]),
            switches("CCD_FRAME_TYPE", [("FRAME_LIGHT", "On")]),
            switches("CCD_CAPTURE_FORMAT", [("RAW16", "On"), ("RAW8", "Off")]),
            numbers("CCD_BINNING", [("HOR_BIN", "1"), ("VER_BIN", "1")]),
            numbers("CCD_INFO", [("CCD_MAX_X", "3840"), ("CCD_MAX_Y", "2160")]),
            numbers("CCD_FRAME", [("X", "0"), ("Y", "0"), ("WIDTH", "64"), ("HEIGHT", "16")]),
            numbers("CCD_CONTROLS", [("Gain", "0"), ("Offset", "0")]),
            switches("CCD_ABORT_EXPOSURE", [("ABORT", "Off")]),
        ])

    def _exposure(self, device, values):
        self.frames += 1
        exposure = values.get("CCD_EXPOSURE_VALUE", "1")
        data = synthetic_fits(exposure=float(exposure))
        return "".join([
            f'<setNumberVector device="{device}" name="CCD_EXPOSURE" state="Busy">'
            f'<oneNumber name="CCD_EXPOSURE_VALUE">{exposure}</oneNumber></setNumberVector>',
            f'<setBLOBVector device="{device}" name="CCD1" state="Ok">'
            f'<oneBLOB name="CCD1" size="{len(data)}" format=".fits">'
            f'{base64.b64encode(data).decode()}</oneBLOB></setBLOBVector>',
            f'<setNumberVector device="{device}" name="CCD_EXPOSURE" state="Ok">'
            f'<oneNumber name="CCD_EXPOSURE_VALUE">0</oneNumber></setNumberVector>',
        ]).encode()

    def _reply(self, match):
        tag = match.group(1).decode()
        attrs = dict(INDI_ATTR.findall(match.group(2) or b""))
        body = match.group(3) or b""
        device = attrs.get(b"device", b"").decode()
        name = attrs.get(b"name", b"").decode()
        if tag == "getProperties":
            return self._definitions(device).encode()
        if tag == "enableBLOB":
            self.blob_modes.append((device, body.decode().strip(),
                                    (attrs.get(b"name") or b"").decode() or None))
            return b""
        if tag == "newSwitchVector":
            chosen = self._on_elements(body)
            self.switch_sets.append((name, chosen))
            elements = "".join(
                f'<oneSwitch name="{key}">{"On" if key in chosen else "Off"}</oneSwitch>'
                for key in self._elements(body))
            return (f'<setSwitchVector device="{device}" name="{name}" state="Ok">'
                    f'{elements}</setSwitchVector>').encode()
        if tag == "newNumberVector":
            values = {m.group(1).decode(): (m.group(2) or b"").decode().strip()
                      for m in re.finditer(rb'name="([^"]*)">([^<]*)</', body)}
            self.number_sets.append((name, values))
            if name == "CCD_EXPOSURE":
                return self._exposure(device, values)
            elements = "".join(f'<oneNumber name="{k}">{v}</oneNumber>' for k, v in values.items())
            return (f'<setNumberVector device="{device}" name="{name}" state="Ok">'
                    f'{elements}</setNumberVector>').encode()
        return b""


class AdpIndiTests(unittest.TestCase):
    """T7: the INDI client lives in adp_indi.py and burst_capture.py imports it."""

    def test_module_is_stdlib_only_and_keeps_the_client_api(self):
        probe = (
            "import sys, inspect\n"
            "import adp_indi as a\n"
            "from adp_indi import (Camera, FrameError, IndiError, IndiClient, connect_or_start,\n"
            "                      fits_check, stop_server, switch_values)\n"
            "assert list(inspect.signature(IndiClient.__init__).parameters) == "
            "['self', 'host', 'port', 'timeout', 'max_blobs']\n"
            "assert inspect.signature(IndiClient.__init__).parameters['timeout'].default == 5.0\n"
            "assert list(inspect.signature(IndiClient.enable_blob).parameters) == "
            "['self', 'device', 'mode', 'name']\n"
            "assert inspect.signature(IndiClient.enable_blob).parameters['name'].default is None\n"
            "assert issubclass(IndiError, RuntimeError) and issubclass(FrameError, RuntimeError)\n"
            "assert switch_values({'values': {'A': 'x', 'B': 'y'}}, 'B') == {'A': 'Off', 'B': 'On'}\n"
            "extra = {m.split('.')[0] for m in sys.modules} & {'numpy', 'astropy', "
            "'tracking_platesolve'}\n"
            "assert not extra, extra\n"
            "print('ok')\n")
        run = subprocess.run([sys.executable, "-c", probe], cwd=str(ROOT / "pi"),
                             capture_output=True, text=True, timeout=120)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout.strip(), "ok")

    def test_burst_capture_has_no_copy_of_the_client(self):
        source = BURST_CAPTURE.read_text()
        self.assertIn("from adp_indi import Camera, FrameError, IndiError, connect_or_start, "
                      "fits_check, stop_server", source)
        for definition in ("class IndiClient", "class Camera", "class IndiError", "class FrameError",
                           "def fits_check", "def connect_or_start", "def stop_server",
                           "def switch_values"):
            self.assertNotIn(definition, source)

    def test_camera_round_trip_via_enable_blob_and_a_blob(self):
        server = FakeIndiServer()
        self.addCleanup(server.close)
        client = IndiClient("127.0.0.1", server.port)
        self.addCleanup(client.close)
        camera = Camera(client, DEVICE)
        camera.open()
        notes = camera.configure(260, 10)
        data = camera.expose(1.0)
        facts = fits_check(data)
        self.assertEqual(notes, [])
        self.assertEqual(facts["width"], 64)
        self.assertEqual(facts["height"], 16)
        self.assertEqual(facts["exposure_s"], 1.0)
        self.assertEqual(len(data), 5760)
        camera.restore()
        self.assertIsNone(server.error)
        self.assertEqual(server.blob_modes, [(DEVICE, "Also", None)])
        self.assertEqual(server.frames, 1)
        self.assertEqual(server.switch_sets[:2], [("CONNECTION", {"CONNECT"}),
                                                  ("UPLOAD_MODE", {"UPLOAD_CLIENT"})])
        self.assertIn(("CCD_FRAME", {"X": "0", "Y": "0", "WIDTH": "3840", "HEIGHT": "2160"}),
                      server.number_sets)
        self.assertIn(("CCD_CONTROLS", {"Gain": "260", "Offset": "10"}), server.number_sets)


if __name__ == "__main__":
    unittest.main()
