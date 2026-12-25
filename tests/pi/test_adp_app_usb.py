"""H12 (2026-11-15): the Pi's USB controller died ("xhci_hcd ... HC died") and every USB device left
the bus; the app said "tap Restart KStars", which cannot help, and /api/status stalled for minutes
while the SSD hung. These tests cover UsbMonitor (status.usb, the usb_dead alert and the false-alarm
rule), the reboot wording that replaces Restart KStars in that state, and that a hung disk can no
longer block GET /api/status."""
from __future__ import annotations

import shutil
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from tests.pi import support

import adp_app  # noqa: E402  (support puts pi/ on sys.path)

HEALTHY = ("usb1", "usb2", "1-0:1.0", "2-0:1.0", "1-1", "1-1:1.0", "2-2", "2-2:1.0", "2-2.1",
           "2-2.1:1.0", "2-2.2", "1-1.3")
DEAD = ("usb1", "usb2", "1-0:1.0", "2-0:1.0")       # what lsusb showed after the crash: root hubs


def make_tree(directory: Path, names) -> Path:
    shutil.rmtree(directory, ignore_errors=True)
    directory.mkdir(parents=True)
    for name in names:
        (directory / name).mkdir()
    return directory


class UsbMonitorTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.sysfs = self.tmp / "usb"
        self.config = support.base_config(self.tmp, usb_sysfs=self.sysfs)
        self.state = adp_app.StateStore(self.tmp / "state.json")
        self.alerts: list[tuple] = []

    def tearDown(self):
        self._tmp.cleanup()

    def monitor(self, boot="boot-a"):
        return adp_app.UsbMonitor(self.config, self.state, boot_id=lambda: boot,
                                  alert=lambda *args: self.alerts.append(args))

    def test_a_healthy_tree_counts_devices_not_hubs_or_interfaces(self):
        make_tree(self.sysfs, HEALTHY)
        status = self.monitor().sample()
        self.assertEqual(status, {"devices": 5, "root_hubs": 2, "dead": False, "since": None,
                                  "detail": None})

    def test_all_devices_gone_after_being_seen_is_dead_with_one_alert(self):
        monitor = self.monitor()
        make_tree(self.sysfs, HEALTHY)
        monitor.sample()
        make_tree(self.sysfs, DEAD)
        self.assertFalse(monitor.sample()["dead"], "one empty sample is not enough")
        status = monitor.sample()
        self.assertTrue(status["dead"])
        self.assertEqual(status["devices"], 0)
        self.assertEqual(status["root_hubs"], 2)
        self.assertEqual(status["detail"], adp_app.USB_DEAD_DETAIL)
        self.assertTrue(status["since"])
        monitor.sample()
        monitor.sample()
        self.assertEqual(self.alerts, [("usb_dead", adp_app.USB_DEAD_ALERT, "error")])
        self.assertIn("reboot", adp_app.USB_DEAD_ALERT)
        self.assertIn("Shut down", adp_app.USB_DEAD_ALERT)
        self.assertIn("own power", adp_app.USB_DEAD_ALERT)
        # the devices come back: the state ends quietly and the alert re-arms
        make_tree(self.sysfs, HEALTHY)
        status = monitor.sample()
        self.assertFalse(status["dead"])
        self.assertIsNone(status["detail"])
        self.assertIsNone(status["since"])
        self.assertEqual(len(self.alerts), 1)
        make_tree(self.sysfs, DEAD)
        monitor.sample()
        monitor.sample()
        self.assertEqual(len(self.alerts), 2)

    def test_a_pi_that_never_had_a_device_is_never_dead(self):
        make_tree(self.sysfs, DEAD)
        monitor = self.monitor()
        for _ in range(5):
            status = monitor.sample()
        self.assertFalse(status["dead"])
        self.assertEqual(status["devices"], 0)
        self.assertEqual(self.alerts, [])

    def test_devices_seen_by_an_earlier_app_run_this_boot_count(self):
        make_tree(self.sysfs, HEALTHY)
        self.monitor(boot="boot-a").sample()            # remembers boot-a in state.json
        self.assertEqual(self.state.get(adp_app.USB_SEEN_STATE_KEY), "boot-a")
        make_tree(self.sysfs, DEAD)
        restarted = self.monitor(boot="boot-a")          # the app restarted after the crash
        restarted.sample()
        self.assertTrue(restarted.sample()["dead"])
        self.assertEqual(len(self.alerts), 1)
        rebooted = self.monitor(boot="boot-b")           # a new boot with nothing plugged in
        rebooted.sample()
        self.assertFalse(rebooted.sample()["dead"])
        self.assertEqual(len(self.alerts), 1)

    def test_an_unreadable_directory_is_unknown_and_never_dead(self):
        monitor = self.monitor()
        make_tree(self.sysfs, HEALTHY)
        monitor.sample()
        shutil.rmtree(self.sysfs)
        for _ in range(3):
            status = monitor.sample()
        self.assertEqual(status, {"devices": None, "root_hubs": None, "dead": False, "since": None,
                                  "detail": None})
        self.assertEqual(self.alerts, [])


class UsbDeadAppTests(unittest.TestCase):
    """The app's wording in the dead-USB state: reboot, never Restart KStars."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        support.clock_marker(self.tmp / "field")
        self.sysfs = make_tree(self.tmp / "usb", HEALTHY)

    def tearDown(self):
        self._tmp.cleanup()

    def kill_usb(self, app):
        app.usb.sample()
        make_tree(self.sysfs, DEAD)
        app.usb.sample()
        app.usb.sample()
        self.assertTrue(app.usb_dead())

    def test_status_mount_detail_and_the_alert(self):
        server = support.Server(self.tmp, usb_sysfs=self.sysfs)
        with server:
            status, body = server.get_json("/api/status")
            self.assertEqual(body["usb"]["devices"], 5)
            self.assertFalse(body["usb"]["dead"])
            self.assertEqual(body["mount"]["detail"], adp_app.MOUNT_DETAIL_NO_INDI)
            self.kill_usb(server.app)
            status, body = server.get_json("/api/status")
            self.assertEqual(status, 200)
            self.assertTrue(body["usb"]["dead"])
            self.assertEqual(body["usb"]["detail"], adp_app.USB_DEAD_DETAIL)
            self.assertFalse(body["mount"]["reachable"])
            self.assertEqual(body["mount"]["detail"], adp_app.MOUNT_DETAIL_USB_DEAD)
            self.assertNotIn("Restart KStars", body["mount"]["detail"])
            alerts = [a for a in server.app.alerts.recent(50) if a["kind"] == "usb_dead"]
            self.assertEqual(len(alerts), 1)
            self.assertEqual(alerts[0]["level"], "error")
            make_tree(self.sysfs, HEALTHY)
            server.app.usb.sample()
            status, body = server.get_json("/api/status")
            self.assertFalse(body["usb"]["dead"])
            self.assertEqual(body["mount"]["detail"], adp_app.MOUNT_DETAIL_NO_INDI)

    def test_an_indi_hung_incident_in_that_state_says_reboot(self):
        app = adp_app.App(support.base_config(self.tmp, usb_sysfs=self.sysfs))
        try:
            app.indi._set_hung(True, detail=adp_app.MOUNT_DETAIL_HUNG)
            self.assertEqual(app.indi.hung_detail(), adp_app.MOUNT_DETAIL_HUNG)
            app.indi._set_hung(False)
            self.kill_usb(app)
            app.indi._set_hung(True, detail=adp_app.MOUNT_DETAIL_HUNG)
            self.assertEqual(app.indi.hung_detail(), adp_app.INDI_HUNG_USB_DEAD)
            self.assertEqual(app.indi.mount_view()["detail"], adp_app.MOUNT_DETAIL_USB_DEAD)
            messages = [a["message"] for a in app.alerts.recent(50) if a["kind"] == "indi_hung"]
            self.assertEqual(messages, [adp_app.MOUNT_DETAIL_HUNG, adp_app.INDI_HUNG_USB_DEAD])
            self.assertNotIn("tap Restart KStars", adp_app.INDI_HUNG_USB_DEAD)
        finally:
            app.close()

    def test_reconnect_mount_answers_usb_dead(self):
        server = support.Server(self.tmp, usb_sysfs=self.sysfs, feature_modules=("adp_mount",),
                                mount_port=str(self.tmp / "no-onstep"))
        with server:
            self.kill_usb(server.app)
            status, body = server.post_json("/api/mount/reconnect")
            self.assertEqual(status, 503, body)
            self.assertEqual(body["error"]["code"], "usb_dead")
            self.assertEqual(body["error"]["message"], adp_app.USB_DEAD_RECONNECT)
            # not the "the E4 is not on USB: check its 12 V power" answer of a missing /dev/onstep
            self.assertNotIn("12 V", body["error"]["message"])


class StatusNeverWaitsForTheDiskTests(unittest.TestCase):
    """GET /api/status answers within a second while a probe is stuck on a hung SSD (H12)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.gate = threading.Event()
        self.addCleanup(self.gate.set)             # let a stuck probe thread finish
        for name, value in (("STORAGE_START_WAIT_S", 0.2), ("STORAGE_TICK_WAIT_S", 0.1),
                            ("STORAGE_STALE_S", 0.5)):
            patcher = mock.patch.object(adp_app, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def tearDown(self):
        self.gate.set()
        self._tmp.cleanup()

    def timed_status(self, server):
        started = time.monotonic()
        status, body = server.get_json("/api/status", timeout=5.0)
        return status, body, time.monotonic() - started

    def test_status_answers_while_the_storage_probe_hangs(self):
        calls = []
        gate = self.gate

        def hung_measure(sampler):
            calls.append(time.monotonic())
            gate.wait(30.0)                        # statvfs on an SSD that stopped answering
            return {"root": str(sampler.config.ssd_root), "free_gb": 12.5, "buffer_files": 0,
                    "buffer_hours": 3.0}

        with mock.patch.object(adp_app.StorageSampler, "_measure", hung_measure):
            server = support.Server(self.tmp)
            started = time.monotonic()
            with server:
                self.assertLess(time.monotonic() - started, 2.0, "start waits only briefly")
                status, body, elapsed = self.timed_status(server)
                self.assertEqual(status, 200)
                self.assertLess(elapsed, 1.0)
                time.sleep(0.6)                    # past STORAGE_STALE_S
                for _ in range(3):
                    tick_started = time.monotonic()
                    server.app._status.tick()      # the status/SSE thread's own work
                    self.assertLess(time.monotonic() - tick_started, 0.6)
                results = []
                threads = [threading.Thread(target=lambda: results.append(self.timed_status(server)))
                           for _ in range(4)]
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join(5.0)
                self.assertEqual(len(results), 4)
                for status, body, elapsed in results:
                    self.assertEqual(status, 200)
                    self.assertLess(elapsed, 1.0)
                    self.assertIs(body["storage"]["stale"], True)
                    self.assertIsNone(body["storage"]["free_gb"])   # nothing measured yet
                self.assertEqual(len(calls), 1, "one probe at a time, never a pile-up")
                gate.set()
                support.wait_until(lambda: server.app.storage.status()["stale"] is False
                                   and server.app.storage.status()["free_gb"] == 12.5,
                                   timeout=3.0, what="the probe to finish")
                status, body, elapsed = self.timed_status(server)
                self.assertEqual(body["storage"]["free_gb"], 12.5)
                self.assertIs(body["storage"]["stale"], False)
                self.assertIsNotNone(body["storage"]["age_s"])

    def test_ssd_state_reads_the_disk_on_the_probe_thread_only(self):
        """ssd_state(): ok / no_tree / absent from a fresh measurement, stale (bounded) when hung."""
        ssd = self.tmp / "ssd"
        sampler = support.adp_app.StorageSampler(support.base_config(self.tmp, ssd_override=True))
        self.assertEqual(sampler.ssd_state(), "absent")
        ssd.mkdir()
        self.assertEqual(sampler.ssd_state(), "no_tree")
        (ssd / "Astrophotography").mkdir()
        self.assertEqual(sampler.ssd_state(), "ok")
        self.assertNotIn("_ssd", sampler.status())       # not part of the status contract

        measuring = []

        def hung_measure():
            measuring.append(threading.current_thread().name)
            self.gate.wait(30.0)

        sampler._probe._fn = hung_measure
        for _ in range(3):                               # the last "ok" must not outlive the hang
            started = time.monotonic()
            self.assertEqual(sampler.ssd_state(wait_s=0.2), "stale")
            self.assertLess(time.monotonic() - started, 1.0)
        self.assertEqual(measuring, ["probe-storage"], "one probe, never on the caller's thread")

    def test_ssd_state_of_an_unplugged_ssd_is_absent_while_the_automount_waits(self):
        """No SSD: each probe takes the 10 s device timeout; the last "absent" answers meanwhile."""
        sampler = support.adp_app.StorageSampler(support.base_config(self.tmp, ssd_override=True))
        self.assertEqual(sampler.ssd_state(), "absent")
        sampler._probe._fn = lambda: self.gate.wait(30.0)
        self.assertEqual(sampler.ssd_state(wait_s=0.1), "absent")
        with mock.patch.object(adp_app, "SSD_ABSENT_PROBE_S", 0.05):   # longer than any timeout
            self.assertEqual(sampler.ssd_state(wait_s=0.1), "stale")
        with mock.patch.object(adp_app, "SSD_ABSENT_TRUST_S", 0.05):   # the answer is too old
            self.assertEqual(sampler.ssd_state(wait_s=0.1), "stale")

    def test_the_whereami_plan_never_blocks_status(self):
        import adp_whereami
        calls = []
        gate = self.gate
        plan = {"source": "capture", "frame": None, "name_check": "astrodmx", "burst": None,
                "age_s": None, "liveview_pause": False}

        def slow_plan(app, frame_param, now=None):
            calls.append(frame_param)
            gate.wait(30.0)                        # os.walk of the Ekos folder on a hung SSD
            return plan

        with mock.patch.object(adp_whereami, "resolve_plan", slow_plan), \
                mock.patch.object(adp_whereami, "PLAN_WAIT_S", 0.1), \
                mock.patch.object(adp_whereami, "PLAN_STALE_S", 0.4):
            server = support.Server(self.tmp, feature_modules=("adp_whereami",))
            with server:
                status, body, elapsed = self.timed_status(server)
                self.assertEqual(status, 200)
                self.assertLess(elapsed, 1.0)
                time.sleep(0.5)                    # past PLAN_STALE_S
                for _ in range(3):
                    status, body, elapsed = self.timed_status(server)
                    self.assertLess(elapsed, 1.0)
                self.assertFalse(body["whereami"]["available"])
                self.assertEqual(body["whereami"]["reason"], adp_whereami.PLAN_STALE_REASON)
                self.assertEqual(len(calls), 1, "one plan walk at a time")
                gate.set()
                provider = server.app._providers["whereami"]

                def fresh():
                    provider.cache["at"] = 0.0
                    return server.app.status_value("whereami")

                support.wait_until(lambda: fresh()["available"], timeout=3.0,
                                   what="the plan to come back")
                self.assertEqual(fresh()["frame_plan"], {"source": "capture", "burst": None,
                                                         "age_s": None})


class StorageUnitsTests(unittest.TestCase):
    """Item 2: free_gb is GiB -- df -BG's unit, the number dragon-preflight prints as "GB", so the
    strip chip and the ssd line agree instead of the chip reading ~7% higher (476.8 "GB" vs 445)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.sampler = adp_app.StorageSampler(adp_app.Config(ssd_root=root / "ssd",
                                                             buffer_root=root / "buffer"))

    def free_gb(self, bytes_free: int) -> float:
        stat = types.SimpleNamespace(f_bavail=bytes_free, f_frsize=1)
        with mock.patch.object(adp_app.os, "statvfs", return_value=stat):
            return self.sampler._free_gb(Path("/x"))

    def test_free_space_is_gib_not_decimal_gb(self):
        self.assertEqual(self.free_gb(445 * 1024 ** 3), 445.0)
        self.assertEqual(self.free_gb(500 * 10 ** 9), 465.7)          # df -BG, never "500 GB"

    def test_buffer_hours_count_mib_per_gib(self):
        self.sampler.config.buffer_root.mkdir(parents=True, exist_ok=True)
        with mock.patch.object(self.sampler, "_ssd_mounted", return_value=True), \
                mock.patch.object(self.sampler, "_free_gb", return_value=10.0):
            measured = self.sampler._measure()
        self.assertEqual(measured["free_gb"], 10.0)
        # 10 GiB = 10 240 MiB; / 16.8 MB per 1 s sub / 60 = 10.2 h at one sub a minute
        self.assertEqual(measured["buffer_hours"], 10.2)


if __name__ == "__main__":
    unittest.main()
