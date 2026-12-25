"""adp_mount: section 5.6 mount status, arming, hold presses and stepped nudges (fake INDI)."""
from __future__ import annotations

import contextlib
import logging
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from tests.pi import support
from tests.pi.fakes.mount_indi import LIMIT_ERROR, FakeMountServer

import adp_indi  # noqa: E402  (support puts pi/ on sys.path)
import adp_mount  # noqa: E402  (support puts pi/ on sys.path)
import adp_whereami  # noqa: E402  (support puts pi/ on sys.path)

_MISSING = object()
OFF = {"MOTION_WEST": "Off", "MOTION_EAST": "Off"}


class MountTestBase(unittest.TestCase):
    fake_kwargs: dict = {}
    server_kwargs: dict = {}
    use_fake = True
    settle_quiet_s = 0.3        # tests of a readback that jumps late set the server's own 2 s

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        support.clock_marker(self.tmp / "field")
        self.fake = FakeMountServer(**self.fake_kwargs).start() if self.use_fake else None
        self.server = support.Server(self.tmp, feature_modules=("adp_mount",),
                                     indi_port=self.fake.port if self.fake else 1,
                                     **self.server_kwargs)
        self._patched: list[tuple[str, object]] = []
        self.patch("RA_SETTLE_QUIET_S", self.settle_quiet_s)
        self._ekos_saved = sys.modules.get("adp_ekos", _MISSING)
        sys.modules["adp_ekos"] = None          # MCP/PHD2 absent unless a test installs a stub
        self._align_saved = sys.modules.get("adp_align", _MISSING)
        self._press_seq = 0
        self.motion_baseline = 0
        adp_mount._MCP_CACHE.clear()
        logging.getLogger("adp_app.mount").setLevel(logging.CRITICAL)

    def tearDown(self):
        for name, old in reversed(self._patched):
            setattr(adp_mount, name, old)
        self._patched = []
        for name, saved in (("adp_ekos", self._ekos_saved), ("adp_align", self._align_saved)):
            if saved is _MISSING:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = saved
        self.server.app.close()
        if self.fake is not None:
            self.fake.stop()
        self._tmp.cleanup()

    # helpers
    def enter(self):
        self.server.__enter__()
        if self.fake is not None:
            support.wait_until(lambda: self.server.app.indi.mount_view()["reachable"],
                               timeout=5.0, what="the fake mount to be reachable")
            # App.start() sends its recovery MOTION Off: ignore those commands in "no motion" checks
            self.motion_baseline = len(self.fake.motion_commands())
        # Travel only counts moves after "Platform is at START"; prime that reset so move recording
        # (and travel_moves()) works in these tests.
        self.server.app.travel.reset()
        return self.server

    def motion_commands_since_enter(self) -> list[dict]:
        return self.fake.motion_commands()[self.motion_baseline:]

    def patch(self, name: str, value):
        old = getattr(adp_mount, name)
        self._patched.append((name, old))
        setattr(adp_mount, name, value)
        return old

    def arm(self, armed: bool = True) -> dict:
        status, body = self.server.post_json("/api/mount/arm", {"armed": armed})
        self.assertEqual(status, 200, body)
        return body

    def new_press_id(self) -> str:
        self._press_seq += 1
        return f"test-press-{self._press_seq}"

    def hold(self, direction: str, state: str, press_id: str | None = None) -> tuple[int, dict]:
        payload = {"dir": direction, "state": state}
        if press_id is not None:
            payload["press_id"] = press_id
        elif state == "on":
            payload["press_id"] = self.new_press_id()
        return self.server.post_json("/api/mount/hold", payload)

    def step(self, direction: str, arcsec: int) -> tuple[int, dict]:
        return self.server.post_json("/api/mount/step", {"dir": direction, "arcsec": arcsec})

    def post_in_thread(self, path: str, payload: dict) -> tuple[threading.Thread, list]:
        """POST in the background so a stop can race it; the list holds the result tuple or error."""
        result: list = []

        def run() -> None:
            try:
                result.append(self.server.post_json(path, payload))
            except Exception as exc:      # the response can lose a race with app.close()
                result.append(exc)

        thread = threading.Thread(target=run, name=f"test-post-{path.rsplit('/', 1)[-1]}", daemon=True)
        thread.start()
        return thread, result

    def hold_active(self) -> bool:
        hold = adp_mount._current_hold(self.server.app)
        return hold is not None and hold.active()

    def press_entry(self, press_id: str):
        with adp_mount._HOLD_LOCK:
            return (adp_mount._HOLDS.get(self.server.app) or {}).get(press_id)

    def last_motion_time(self) -> float:
        return self.fake.motion_commands()[-1]["t"]

    def travel_moves(self) -> float:
        return self.server.app.state.get("travel")["moves_deg"]

    def set_last_solve(self, mount_ra_h: float) -> None:
        app = self.server.app
        app.state.set("whereami.last_solve", {"ra_h": 3.0, "dec_deg": 40.0,
                                              "solved_at": support.adp_app.utc_iso(),
                                              "mono_s": app.boot(), "mount_ra_h": mount_ra_h})

    def last_solve_ra(self) -> float:
        return self.server.app.state.get("whereami.last_solve")["mount_ra_h"]

    def wait_monitor_ra(self, ra_h: float) -> None:
        support.wait_until(
            lambda: abs((self.server.app.indi.mount_view()["ra_h"] or 0) - ra_h) < 1e-3,
            timeout=5.0, what=f"RA {ra_h} to reach the monitor")


class MountStatusTests(MountTestBase):
    def test_mount_view_pulse_ready_and_nudge_state(self):
        with self.enter():
            status, body = self.server.get_json("/api/mount")
            self.assertEqual(status, 200)
            self.assertTrue(body["reachable"])
            self.assertAlmostEqual(body["ra_h"], 11.606, places=5)
            self.assertAlmostEqual(body["dec_deg"], 90.0, places=5)
            self.assertTrue(body["tracking"])
            self.assertEqual(body["motion"], {"west": "Off", "east": "Off"})
            self.assertEqual(body["slew_rate_element"], 5)
            self.assertTrue(body["pulse_ready"])
            self.assertEqual(body["nudge"], {"armed": False, "left_s": 0.0,
                                             "window_s": 120.0, "holding": None})
            self.assertNotIn("alt_deg", body)          # no adp_ekos: MCP fields are omitted
            self.assertTrue(self.fake.blob_modes)
            self.assertTrue(all(mode == "Never" for _, mode in self.fake.blob_modes))

    def test_arm_disarm_and_status_provider(self):
        with self.enter():
            body = self.arm()
            self.assertEqual(body, {"armed": True, "left_s": 120.0, "window_s": 120.0})
            _, mount = self.server.get_json("/api/mount")
            self.assertTrue(mount["nudge"]["armed"])
            self.assertGreater(mount["nudge"]["left_s"], 115.0)
            _, full = self.server.get_json("/api/status")
            self.assertTrue(full["nudge"]["armed"])
            self.assertEqual(full["nudge"]["window_s"], mount["nudge"]["window_s"])
            self.assertFalse(self.arm(False)["armed"])
            _, mount = self.server.get_json("/api/mount")
            self.assertFalse(mount["nudge"]["armed"])
            self.assertIsNone(self.server.app.state.get(support.adp_app.ARM_STATE_KEY))

    def test_arm_requires_the_key(self):
        with self.enter():
            status, body = self.server.post_json("/api/mount/arm", {})
            self.assertEqual(status, 400)
            self.assertEqual(body["error"]["code"], "bad_request")

    def test_arm_expiry(self):
        with self.enter():
            self.patch("ARM_WINDOW_S", 0.5)
            self.arm()
            time.sleep(0.8)
            status, body = self.hold("west", "on")
            self.assertEqual(status, 409)
            self.assertEqual(body["error"]["code"], "not_armed")
            _, mount = self.server.get_json("/api/mount")
            self.assertFalse(mount["nudge"]["armed"])

    def test_mcp_mount_coords_fields_present_and_omitted(self):
        with self.enter():
            stub = types.ModuleType("adp_ekos")
            stub.mount_coords = lambda app=None: {"ra": 11.6, "dec": 90.0, "alt": 45.2, "az": 180.1,
                                                  "ha": -0.5, "pierSide": "West",
                                                  "parkStatus": "UnParked", "status": "Tracking"}
            sys.modules["adp_ekos"] = stub
            adp_mount._MCP_CACHE.clear()
            status, body = self.server.get_json("/api/mount")
            self.assertEqual(status, 200)
            self.assertEqual(body["alt_deg"], 45.2)
            self.assertEqual(body["az_deg"], 180.1)
            self.assertEqual(body["ha_h"], -0.5)
            self.assertEqual(body["pier_side"], "West")
            self.assertEqual(body["park_status"], "UnParked")
            self.assertEqual(body["mount_status"], "Tracking")
            sys.modules["adp_ekos"] = None
            adp_mount._MCP_CACHE.clear()
            _, body = self.server.get_json("/api/mount")
            self.assertNotIn("alt_deg", body)
            self.assertNotIn("pier_side", body)

    def test_pulse_ready_heuristic_and_constants(self):
        self.assertTrue(adp_mount._time_looks_pushed({"UTC": "2026-11-08T02:30:55"}))
        self.assertFalse(adp_mount._time_looks_pushed({"UTC": "2000-01-02T00:00:00"}))
        self.assertFalse(adp_mount._time_looks_pushed({"UTC": "0"}))
        self.assertFalse(adp_mount._time_looks_pushed({}))
        self.assertTrue(adp_mount._time_looks_pushed({"UTC": "1794092934"}))
        self.assertFalse(adp_mount._time_looks_pushed({"UTC": "1577836799"}))
        self.assertTrue(adp_mount._site_looks_set({"LAT": "45.42", "LONG": "-75.72"}))
        self.assertFalse(adp_mount._site_looks_set({"LAT": "0", "LONG": "0"}))
        self.assertFalse(adp_mount._site_looks_set({"LAT": "x", "LONG": "-79"}))
        self.assertFalse(adp_mount._site_looks_set({"LAT": "95", "LONG": "-79"}))
        self.assertEqual(adp_mount._pulse_ms(15, 0.5), 1995)
        self.assertEqual(adp_mount._pulse_ms(60, 0.5), 7978)
        self.assertEqual(adp_mount.ARM_WINDOW_S, 120.0)
        self.assertEqual(adp_mount.HOLD_CAP_S, 9.0)
        self.assertEqual(adp_mount.STEP_CAP_S, 9.0)
        self.assertEqual(adp_mount.STEP_SIZES, (15, 60, 300))
        self.assertLess(adp_mount.HOLD_TIMEOUT_S, 2.0)
        self.assertGreater(adp_mount.PRESS_MEMORY_S, adp_mount.HOLD_CAP_S)
        self.assertGreaterEqual(adp_mount.PRESS_ID_MAX, 32)
        # the +/-12 h RA wrap of the closed loop
        self.assertAlmostEqual(adp_mount._ra_delta_h(0.001, 23.999), 0.002)
        self.assertAlmostEqual(adp_mount._ra_delta_h(23.999, 0.001), -0.002)
        self.assertAlmostEqual(adp_mount._ra_delta_h(6.0, 18.0), -12.0)
        self.assertAlmostEqual(adp_mount._ra_delta_h(18.0, 6.0), 12.0)
        self.assertAlmostEqual(adp_mount._ra_delta_h(12.5, 11.5), 1.0)
        self.assertAlmostEqual(adp_mount._ra_delta_h(11.5, 12.5), -1.0)

    def test_clock_gate_blocks_arm_hold_step_but_not_mount(self):
        (self.tmp / "field" / "timesync").unlink()
        with self.enter():
            self.server.app.refresh_clock(force=True)
            status, _ = self.server.get_json("/api/mount")
            self.assertEqual(status, 200)                     # read-only route stays open
            for path, payload in (("/api/mount/arm", {"armed": True}),
                                  ("/api/mount/hold", {"dir": "west", "state": "on",
                                                       "press_id": "gate-1"}),
                                  ("/api/mount/step", {"dir": "west", "arcsec": 15}),
                                  ("/api/mount/reconnect", {})):
                status, body = self.server.post_json(path, payload)
                self.assertEqual(status, 409, (path, body))
                self.assertEqual(body["error"]["code"], "clock_not_set")
                self.assertEqual(body["error"]["message"], "set the Pi clock first")
            # the release forms stay available with a bad clock (a stuck press must be stoppable)
            status, body = self.server.post_json("/api/mount/arm", {"armed": False})
            self.assertEqual(status, 200, body)
            status, body = self.hold("west", "off")
            self.assertEqual(status, 200, body)
            self.assertFalse(body["active"])
            self.assertEqual(self.motion_commands_since_enter(), [])


class HoldTests(MountTestBase):
    def test_hold_on_off_and_readback(self):
        with self.enter():
            self.arm()
            pid = self.new_press_id()
            status, body = self.hold("west", "on", pid)
            self.assertEqual(status, 200, body)
            self.assertEqual(body["dir"], "west")
            self.assertEqual(body["press_id"], pid)
            self.assertEqual(body["state"], "on")
            self.assertTrue(body["active"])
            self.assertEqual(body["cap_s"], 9.0)
            self.assertEqual(body["motion"]["MOTION_WEST"], "On")
            self.assertEqual(self.fake.last_motion()["MOTION_WEST"], "On")
            _, mount = self.server.get_json("/api/mount")
            self.assertEqual(mount["nudge"]["holding"], "west")
            status, body = self.hold("west", "off", pid)
            self.assertEqual(status, 200, body)
            self.assertEqual(body["press_id"], pid)
            self.assertFalse(body["active"])
            self.assertEqual(body["motion"], OFF)
            self.assertEqual(self.fake.last_motion(), OFF)
            support.wait_until(lambda: self.server.app.locks.holder("motion") is None,
                               what="the motion lock released")
            self.assertFalse(self.hold_active())

    def test_hold_on_requires_a_press_id(self):
        with self.enter():
            self.arm()
            status, body = self.server.post_json("/api/mount/hold", {"dir": "west", "state": "on"})
            self.assertEqual(status, 400, body)
            self.assertEqual(body["error"]["code"], "bad_request")
            self.assertIn("press_id", body["error"]["message"])
            self.assertEqual(self.motion_commands_since_enter(), [])
            self.assertIsNone(self.server.app.locks.holder("motion"))
            # an off without an id is a plain release (idempotent)
            status, body = self.hold("west", "off")
            self.assertEqual(status, 200, body)
            self.assertFalse(body["active"])

    def test_hold_heartbeat_timeout_ends_and_stale_heartbeat_refused(self):
        # acceptance: a heartbeat after the 1.6 s timeout gets 409 press_ended, never a new press
        with self.enter():
            self.arm()
            pid = self.new_press_id()
            status, body = self.hold("west", "on", pid)
            self.assertEqual(status, 200, body)
            self.assertEqual(body["motion"]["MOTION_WEST"], "On")
            t_last = time.monotonic()
            support.wait_until(lambda: self.fake.last_motion()["MOTION_WEST"] == "Off",
                               timeout=4.0, what="the heartbeat timeout to end the press")
            delta = self.last_motion_time() - t_last
            self.assertGreaterEqual(delta, 1.0)
            self.assertLess(delta, 2.0)
            self.assertEqual(self.fake.last_motion(), OFF)
            support.wait_until(lambda: self.server.app.locks.holder("motion") is None,
                               what="the motion lock released")
            self.assertFalse(self.hold_active())
            before = len(self.fake.motion_commands())
            status, body = self.hold("west", "on", pid)
            self.assertEqual(status, 409, body)
            self.assertEqual(body["error"]["code"], "press_ended")
            self.assertEqual(len(self.fake.motion_commands()), before)      # no new press
            status, body = self.hold("east", "on", pid)
            self.assertEqual(status, 409, body)                             # not even reversed
            self.assertEqual(len(self.fake.motion_commands()), before)
            self.assertEqual(self.fake.last_motion(), OFF)

    def test_hold_hits_the_nine_second_cap_and_stale_heartbeat_refused(self):
        with self.enter():
            self.arm()
            pid = self.new_press_id()
            status, body = self.hold("east", "on", pid)
            self.assertEqual(status, 200, body)
            t_on = self.last_motion_time()
            while time.monotonic() - t_on < 8.4:
                status, _ = self.hold("east", "on", pid)          # heartbeat, same press id
                self.assertEqual(status, 200)
                time.sleep(0.4)
            self.assertEqual(self.fake.last_motion()["MOTION_EAST"], "On")   # still pressing at 8.4 s
            support.wait_until(lambda: self.fake.last_motion()["MOTION_EAST"] == "Off",
                               timeout=4.0, what="the 9 s cap to end the press")
            offs = [command["t"] for command in self.fake.motion_commands()
                    if command["t"] > t_on and command["values"].get("MOTION_EAST") == "Off"]
            self.assertTrue(offs)
            delta = offs[0] - t_on
            self.assertGreaterEqual(delta, 8.5)
            self.assertLess(delta, 10.0)
            self.assertEqual(self.fake.last_motion(), OFF)
            support.wait_until(lambda: self.server.app.locks.holder("motion") is None,
                               what="the motion lock released")
            before = len(self.fake.motion_commands())
            status, body = self.hold("east", "on", pid)
            self.assertEqual(status, 409, body)
            self.assertEqual(body["error"]["code"], "press_ended")
            self.assertEqual(len(self.fake.motion_commands()), before)

    def test_off_before_on_for_the_same_press_never_presses(self):
        # review 2 (R1): a reordered release arrives before its press; the late on must not move
        with self.enter():
            self.arm()
            pid = self.new_press_id()
            before = len(self.fake.motion_commands())
            status, body = self.hold("west", "off", pid)
            self.assertEqual(status, 200, body)
            status, body = self.hold("west", "on", pid)
            self.assertEqual(status, 409, body)
            self.assertEqual(body["error"]["code"], "press_ended")
            self.assertEqual(len(self.fake.motion_commands()), before)

    def test_quick_tap_off_during_a_slow_start_never_presses(self):
        # acceptance (B2): the off arrives while the press link is opening -> On is never sent
        with self.enter():
            self.fake.getprops_delay_s = 0.6
            self.arm()
            before = len(self.fake.motion_commands())
            seen = self.fake.getprops_seen
            pid = "quick-tap-1"
            thread, result = self.post_in_thread(
                "/api/mount/hold", {"dir": "west", "state": "on", "press_id": pid})
            support.wait_until(lambda: self.fake.getprops_seen > seen,
                               timeout=5.0, what="the press link to be opened")
            status, body = self.hold("west", "off", pid)
            self.assertEqual(status, 200, body)
            self.assertFalse(body["active"])
            thread.join(timeout=10.0)
            self.assertEqual(len(result), 1, result)
            on_status, on_body = result[0]
            self.assertEqual(on_status, 200, on_body)
            self.assertEqual(on_body["press_id"], pid)
            self.assertFalse(on_body["active"])
            new = self.fake.motion_commands()[before:]
            self.assertFalse(any(command["values"].get("MOTION_WEST") == "On"
                                 for command in new))
            self.assertEqual(self.fake.last_motion(), OFF)
            support.wait_until(lambda: self.server.app.locks.holder("motion") is None,
                               what="the motion lock released")
            self.assertFalse(self.hold_active())

    def test_off_just_after_on_stops_the_press_promptly(self):
        # the off lands while the On echo is still in flight: On may be seen, but Off follows at
        # once (the old code kept pressing until the heartbeat timeout / cap)
        with self.enter():
            self.fake.switch_delay_s = 0.6
            self.arm()
            pid = "quick-tap-2"
            seen = self.fake.motion_seen          # the startup MOTION Off is already counted
            thread, result = self.post_in_thread(
                "/api/mount/hold", {"dir": "west", "state": "on", "press_id": pid})
            support.wait_until(lambda: self.fake.motion_seen > seen,
                               timeout=5.0, what="the On to reach the fake")
            status, body = self.hold("west", "off", pid)
            self.assertEqual(status, 200, body)
            thread.join(timeout=10.0)
            self.assertEqual(len(result), 1, result)
            on_status, _on_body = result[0]
            self.assertEqual(on_status, 200, result[0])
            support.wait_until(lambda: self.fake.last_motion() == OFF, timeout=4.0,
                               what="the press to end after the off")
            commands = self.fake.motion_commands()
            ons = [command for command in commands if command["values"].get("MOTION_WEST") == "On"]
            self.assertTrue(ons)
            offs = [command for command in commands if command["t"] > ons[-1]["t"]
                    and command["values"].get("MOTION_WEST") == "Off"]
            self.assertTrue(offs)
            self.assertLess(offs[0]["t"] - ons[-1]["t"], 1.2)       # not the 1.6 s timeout
            support.wait_until(lambda: self.server.app.locks.holder("motion") is None,
                               what="the motion lock released")
            self.assertFalse(self.hold_active())

    def test_stop_during_a_slow_start_never_presses(self):
        # acceptance: STOP during the hold start cancels the pending press (disarm does too)
        with self.enter():
            self.fake.getprops_delay_s = 0.6
            self.arm()
            before = len(self.fake.motion_commands())
            seen = self.fake.getprops_seen
            pid = "stop-start-1"
            thread, result = self.post_in_thread(
                "/api/mount/hold", {"dir": "east", "state": "on", "press_id": pid})
            support.wait_until(lambda: self.fake.getprops_seen > seen,
                               timeout=5.0, what="the press link to be opened")
            status, body = self.server.post_json("/api/stop")
            self.assertEqual(status, 200, body)
            self.assertIsNone(self.server.app.state.get(support.adp_app.ARM_STATE_KEY))
            thread.join(timeout=10.0)
            self.assertEqual(len(result), 1, result)
            on_status, on_body = result[0]
            self.assertEqual(on_status, 200, on_body)
            self.assertFalse(on_body["active"])
            new = self.fake.motion_commands()[before:]
            self.assertFalse(any(command["values"].get("MOTION_EAST") == "On"
                                 for command in new))
            self.assertEqual(self.fake.last_motion(), OFF)
            support.wait_until(lambda: self.server.app.locks.holder("motion") is None,
                               what="the motion lock released")
            self.assertFalse(self.hold_active())

    def test_direction_switch_marks_the_old_press_stopping_first(self):
        with self.enter():
            self.arm()
            west = self.new_press_id()
            east = self.new_press_id()
            status, body = self.hold("west", "on", west)
            self.assertEqual(status, 200, body)
            old = self.press_entry(west)
            status, body = self.hold("east", "on", east)
            self.assertEqual(status, 200, body)
            self.assertEqual(self.fake.last_motion(), {"MOTION_WEST": "Off", "MOTION_EAST": "On"})
            self.assertTrue(old.stopping)                 # marked before it was stopped
            self.assertFalse(old.is_live())
            status, body = self.hold("east", "off", east)
            self.assertEqual(status, 200, body)
            self.assertEqual(self.fake.last_motion(), OFF)
            # a stale heartbeat for the replaced west press is refused, never restarted
            before = len(self.fake.motion_commands())
            status, body = self.hold("west", "on", west)
            self.assertEqual(status, 409, body)
            self.assertEqual(body["error"]["code"], "press_ended")
            self.assertEqual(len(self.fake.motion_commands()), before)

    def test_hold_refusals(self):
        with self.enter():
            status, body = self.hold("west", "on")
            self.assertEqual(status, 409)
            self.assertEqual(body["error"]["code"], "not_armed")
            self.assertEqual(body["error"]["message"], "nudge not armed: arm the nudge first")
            self.assertEqual(self.hold("north", "on")[0], 400)
            self.arm()
            self.assertEqual(self.hold("west", "sideways")[0], 400)
            self.assertEqual(self.server.post_json(
                "/api/mount/hold", {"dir": "west", "state": "on",
                                    "press_id": "x" * (adp_mount.PRESS_ID_MAX + 1)})[0], 400)
            status, body = self.hold("west", "on")
            self.assertEqual(status, 200)
            self.hold("west", "off")
            self.assertEqual(self.fake.last_motion(), OFF)
            self.server.app.locks.acquire("motion", "slew job 1")
            status, body = self.hold("west", "on")
            self.assertEqual(status, 409)
            self.assertEqual(body["error"]["code"], "motion_busy")
            self.assertEqual(body["error"]["message"], "platform moving")
            self.server.app.locks.release("motion", "slew job 1")
            stub = types.ModuleType("adp_ekos")
            stub.phd2_state = lambda app=None: {"running": True, "state": "Guiding"}
            sys.modules["adp_ekos"] = stub
            status, body = self.hold("west", "on")
            self.assertEqual(status, 409)
            self.assertEqual(body["error"]["code"], "phd2_guiding")
            self.assertEqual(body["error"]["message"], "stop guiding first")
            self.assertEqual(self.fake.last_motion(), OFF)
            self.assertFalse(self.hold_active())

    def test_phd2_refusal_reads_the_status_provider(self):
        with self.enter():
            self.server.app.status_provider("phd2", lambda: {"running": True, "state": "Guiding"})
            self.arm()
            status, body = self.hold("west", "on")
            self.assertEqual(status, 409)
            self.assertEqual(body["error"]["code"], "phd2_guiding")
            self.assertEqual(body["error"]["message"], "stop guiding first")
            status, body = self.step("east", 300)
            self.assertEqual(status, 409)
            self.assertEqual(body["error"]["code"], "phd2_guiding")
            self.server.app.status_provider("phd2", lambda: {"running": True, "state": "Stopped"})
            status, body = self.hold("west", "on")
            self.assertEqual(status, 200, body)
            self.hold("west", "off")

    def test_stop_stops_a_hold_and_clears_the_arm(self):
        with self.enter():
            self.arm()
            pid = self.new_press_id()
            status, body = self.hold("east", "on", pid)
            self.assertEqual(status, 200, body)
            self.assertEqual(self.fake.last_motion()["MOTION_EAST"], "On")
            t0 = time.monotonic()
            status, body = self.server.post_json("/api/stop")
            self.assertEqual(status, 200, body)
            self.assertEqual(self.fake.last_motion(), OFF)
            self.assertTrue(self.fake.off_after(t0 - 0.1))
            self.assertIsNone(self.server.app.state.get(support.adp_app.ARM_STATE_KEY))
            support.wait_until(lambda: self.server.app.locks.holder("motion") is None,
                               what="the motion lock released")
            self.assertFalse(self.hold_active())
            # STOP also ended it for the protocol: a stale heartbeat is refused
            before = len(self.fake.motion_commands())
            status, body = self.hold("east", "on", pid)
            self.assertEqual(status, 409, body)
            self.assertEqual(body["error"]["code"], "press_ended")
            self.assertEqual(len(self.fake.motion_commands()), before)

    def test_hold_releases_the_lock_when_indi_dies(self):
        with self.enter():
            self.arm()
            status, body = self.hold("west", "on")
            self.assertEqual(status, 200, body)
            self.fake.stop()
            support.wait_until(lambda: self.server.app.locks.holder("motion") is None,
                               timeout=6.0, what="the motion lock released")
            self.assertFalse(self.hold_active())


class HoldRefusedTests(MountTestBase):
    fake_kwargs = {"motion_alert": True}

    def test_off_in_finally_when_the_mount_refuses_the_press(self):
        with self.enter():
            self.arm()
            t0 = time.monotonic()
            status, body = self.hold("west", "on")
            self.assertEqual(status, 409)
            self.assertEqual(body["error"]["code"], "indi_refused")
            self.assertTrue(self.fake.off_after(t0))          # the finally still sent MOTION Off
            self.assertIsNone(self.server.app.locks.holder("motion"))
            self.assertFalse(self.hold_active())

    def test_step_press_refused_sends_off_and_releases(self):
        with self.enter():
            self.arm()
            t0 = time.monotonic()
            status, body = self.step("east", 300)
            self.assertEqual(status, 409)
            self.assertEqual(body["error"]["code"], "indi_refused")
            self.assertTrue(self.fake.off_after(t0))
            self.assertIsNone(self.server.app.locks.holder("motion"))
            self.assertEqual(self.travel_moves(), 0.0)


class StepSafetyTests(MountTestBase):
    def test_stop_during_step_link_open_sends_no_press(self):
        # acceptance (new #4): the step must not press On after STOP returned 200
        with self.enter():
            self.fake.getprops_delay_s = 0.6
            self.arm()
            before = len(self.fake.motion_commands())
            seen = self.fake.getprops_seen
            thread, result = self.post_in_thread("/api/mount/step", {"dir": "west", "arcsec": 300})
            support.wait_until(lambda: self.fake.getprops_seen > seen,
                               timeout=5.0, what="the step link to be opened")
            status, body = self.server.post_json("/api/stop")
            self.assertEqual(status, 200, body)
            thread.join(timeout=10.0)
            self.assertEqual(len(result), 1, result)
            step_status, step_body = result[0]
            self.assertEqual(step_status, 409, step_body)
            self.assertEqual(step_body["error"]["code"], "stopped")
            new = self.fake.motion_commands()[before:]
            self.assertFalse(any(command["values"].get("MOTION_WEST") == "On"
                                 for command in new))
            self.assertEqual(self.fake.last_motion(), OFF)
            self.assertIsNone(self.server.app.locks.holder("motion"))

    def test_stop_during_pulse_link_open_sends_no_pulse(self):
        with self.enter():
            self.fake.getprops_delay_s = 0.6
            self.arm()
            pulses_before = len(self.fake.pulse_commands())
            seen = self.fake.getprops_seen
            thread, result = self.post_in_thread("/api/mount/step", {"dir": "east", "arcsec": 15})
            support.wait_until(lambda: self.fake.getprops_seen > seen,
                               timeout=5.0, what="the step link to be opened")
            status, body = self.server.post_json("/api/stop")
            self.assertEqual(status, 200, body)
            thread.join(timeout=10.0)
            self.assertEqual(len(result), 1, result)
            step_status, step_body = result[0]
            self.assertEqual(step_status, 409, step_body)
            self.assertEqual(step_body["error"]["code"], "stopped")
            self.assertEqual(len(self.fake.pulse_commands()), pulses_before)

    def test_close_during_step_open_sends_no_press(self):
        # acceptance (B3): close() must beat the step; On is never sent after closing
        with self.enter():
            self.fake.getprops_delay_s = 0.6
            self.arm()
            before = len(self.fake.motion_commands())
            seen = self.fake.getprops_seen
            thread, result = self.post_in_thread("/api/mount/step", {"dir": "west", "arcsec": 300})
            support.wait_until(lambda: self.fake.getprops_seen > seen,
                               timeout=5.0, what="the step link to be opened")
            self.server.app.close()
            thread.join(timeout=10.0)
            self.assertEqual(len(result), 1, result)
            outcome = result[0]
            if not isinstance(outcome, Exception):      # the response can lose the close race
                status, body = outcome
                self.assertEqual(status, 409, body)
                self.assertEqual(body["error"]["code"], "stopped")
            new = self.fake.motion_commands()[before:]
            self.assertFalse(any(command["values"].get("MOTION_WEST") == "On"
                                 for command in new))
            self.assertEqual(self.fake.last_motion(), OFF)


class PulseAbortTests(MountTestBase):
    fake_kwargs = {"abort_motion": True}

    def test_stop_during_a_pulse_sends_abort_motion(self):
        # B7: MOTION Off may not stop a running pulse; STOP also sends TELESCOPE_ABORT_MOTION
        with self.enter():
            self.fake.switch_delay_s = 0.6            # keep the pulse confirm in flight
            self.arm()
            seen = self.fake.pulse_seen
            thread, result = self.post_in_thread("/api/mount/step", {"dir": "east", "arcsec": 60})
            support.wait_until(lambda: self.fake.pulse_seen > seen,
                               timeout=5.0, what="the pulse to reach the fake")
            status, body = self.server.post_json("/api/stop")
            self.assertEqual(status, 200, body)
            thread.join(timeout=10.0)
            self.assertEqual(len(result), 1, result)
            step_status, step_body = result[0]
            self.assertEqual(step_status, 200, step_body)
            self.assertEqual(step_body["method"], "pulse")
            self.assertEqual([command["values"] for command in self.fake.abort_commands()],
                             [{"ABORT": "On"}])
            self.assertEqual(self.fake.last_motion(), OFF)
            self.assertIsNone(self.server.app.locks.holder("motion"))


class PulseAbortAbsentTests(MountTestBase):
    fake_kwargs = {"abort_motion": False}

    def test_stop_during_a_pulse_skips_abort_motion_silently(self):
        with self.enter():
            self.fake.switch_delay_s = 0.6
            self.arm()
            seen = self.fake.pulse_seen
            thread, result = self.post_in_thread("/api/mount/step", {"dir": "east", "arcsec": 60})
            support.wait_until(lambda: self.fake.pulse_seen > seen,
                               timeout=5.0, what="the pulse to reach the fake")
            status, body = self.server.post_json("/api/stop")
            self.assertEqual(status, 200, body)
            thread.join(timeout=10.0)
            self.assertEqual(len(result), 1, result)
            step_status, step_body = result[0]
            self.assertEqual(step_status, 200, step_body)     # no error without the property
            self.assertEqual(self.fake.abort_commands(), [])
            self.assertEqual(self.fake.last_motion(), OFF)


class StepTests(MountTestBase):
    def test_step_pulses_15_and_60(self):
        with self.enter():
            self.arm()
            t0 = time.monotonic()
            status, body = self.step("east", 15)
            self.assertEqual(status, 200, body)
            self.assertEqual(body["method"], "pulse")
            self.assertEqual(body["commanded_arcsec"], 15)
            self.assertEqual(body["pulse_ms"], 1995)
            self.assertFalse(body["stalled"])
            self.assertTrue(self.fake.off_after(t0))
            t1 = time.monotonic()
            status, body = self.step("west", 60)
            self.assertEqual(status, 200, body)
            self.assertEqual(body["pulse_ms"], 7978)
            self.assertTrue(self.fake.off_after(t1))
            pulses = self.fake.pulse_commands()
            # both elements are written (the other one 0): libindi runs the West element whenever
            # it is non-zero, so a single-element east write after a west pulse misfired as west (H7)
            self.assertEqual([command["values"] for command in pulses],
                             [{"TIMED_GUIDE_W": "0", "TIMED_GUIDE_E": "1995"},
                              {"TIMED_GUIDE_W": "7978", "TIMED_GUIDE_E": "0"}])
            self.assertEqual([pulse["element"] for pulse in self.fake.pulses],
                             ["TIMED_GUIDE_E", "TIMED_GUIDE_W"])
            self.assertAlmostEqual(self.fake.pulses[0]["arcsec"], 15.0, delta=0.1)
            self.assertAlmostEqual(self.fake.pulses[1]["arcsec"], -60.0, delta=0.1)
            _, status_body = self.server.get_json("/api/status")
            self.assertFalse(status_body["locks"]["motion"])
            self.assertEqual(self.fake.last_motion(), OFF)
            expected = -sum(pulse["arcsec"] for pulse in self.fake.pulses) / 3600.0   # west = +
            self.assertAlmostEqual(self.travel_moves(), expected, places=5)

    def test_step_pulse_requires_pulse_ready(self):
        with self.enter():
            self.fake.set_pulse_ready(False)
            support.wait_until(lambda: not self.server.app.indi.prop(
                self.server.app.config.mount_device, "TIME_UTC")["values"]["UTC"].startswith("2026"),
                what="the fake to unset time/site")
            _, mount = self.server.get_json("/api/mount")
            self.assertFalse(mount["pulse_ready"])
            self.arm()
            status, body = self.step("east", 15)
            self.assertEqual(status, 409)
            self.assertEqual(body["error"]["code"], "pulse_not_ready")
            self.assertEqual(body["error"]["message"], "start Ekos first")
            self.assertEqual(self.fake.pulse_commands(), [])

    def test_step_300_closed_loop_stops_at_target(self):
        with self.enter():
            self.arm()
            t0 = time.monotonic()
            status, body = self.step("west", 300)
            elapsed = time.monotonic() - t0
            self.assertEqual(status, 200, body)
            self.assertEqual(body["method"], "press")
            self.assertEqual(body["commanded_arcsec"], 300)
            self.assertLessEqual(body["measured_arcsec"], -294.0)
            self.assertGreaterEqual(body["measured_arcsec"], -400.0)
            self.assertFalse(body["stalled"])
            self.assertLess(elapsed, 6.0)
            self.assertEqual(self.fake.last_motion(), OFF)
            self.assertIsNone(self.server.app.locks.holder("motion"))
            self.assertAlmostEqual(self.travel_moves(), -body["measured_arcsec"] / 3600.0,
                                   places=4)

    def test_step_press_across_the_ra_wrap(self):
        # acceptance: a west step from RA ~0.001 h crosses 24 h; the delta must wrap, not read +24 h
        with self.enter():
            self.arm()
            self.fake.set_ra(0.001)
            support.wait_until(lambda: abs(self.server.app.indi.mount_view()["ra_h"] - 0.001) < 1e-9,
                               what="the monitor to see the new RA")
            status, body = self.step("west", 300)
            self.assertEqual(status, 200, body)
            # Review 2026-11-18 F9: this test is about the wrap, so the measured delta is checked
            # against the fake's own true movement (exact, load-independent). The reach is only
            # bounded loosely: the fake has no coast, so under CPU load a lagging readback looks
            # like coast to the correction press, which then stops short by it (-291.9" was seen
            # once against the old -294" bound); the reach itself is the idle tests' job.
            true_arcsec = (((self.fake.ra_h() - 0.001 + 12.0) % 24.0) - 12.0) * 54000.0
            self.assertAlmostEqual(body["measured_arcsec"], true_arcsec, delta=1.0)
            self.assertLessEqual(body["measured_arcsec"], -270.0)
            self.assertGreater(body["measured_arcsec"], -400.0)
            self.assertFalse(body["stalled"])
            # the RA wrapped through 0 h (23.995x after) instead of reading +24 h
            self.assertGreater(body["ra_after_h"], 20.0)
            self.assertLess(body["ra_before_h"], 0.01)
            self.assertGreater(self.travel_moves(), 0.0)
            self.assertEqual(self.fake.last_motion(), OFF)

    def test_step_travel_sign_west_positive_east_negative(self):
        with self.enter():
            self.arm()
            status, body = self.step("west", 300)
            self.assertEqual(status, 200, body)
            moves = self.travel_moves()
            self.assertGreater(moves, 0.0)                                 # west = + toward END
            self.assertAlmostEqual(moves, -body["measured_arcsec"] / 3600.0, places=4)
            status, body = self.step("east", 300)
            self.assertEqual(status, 200, body)
            after = self.travel_moves()
            self.assertLess(after, moves)
            self.assertAlmostEqual(after - moves, -body["measured_arcsec"] / 3600.0, places=4)

    def test_step_refusals(self):
        with self.enter():
            before = len(self.fake.motion_commands())
            status, body = self.step("east", 300)
            self.assertEqual(status, 409)
            self.assertEqual(body["error"]["code"], "not_armed")
            self.assertEqual(self.step("north", 300)[0], 400)
            self.assertEqual(self.step("east", 45)[0], 400)
            self.arm()
            self.server.app.locks.acquire("motion", "slew job 1")
            status, body = self.step("east", 300)
            self.assertEqual(status, 409)
            self.assertEqual(body["error"]["code"], "motion_busy")
            self.assertEqual(body["error"]["message"], "platform moving")
            self.server.app.locks.release("motion", "slew job 1")
            stub = types.ModuleType("adp_ekos")
            stub.phd2_state = lambda app=None: {"running": True, "state": "Guiding"}
            sys.modules["adp_ekos"] = stub
            status, body = self.step("east", 300)
            self.assertEqual(status, 409)
            self.assertEqual(body["error"]["code"], "phd2_guiding")
            self.assertEqual(body["error"]["message"], "stop guiding first")
            self.assertEqual(len(self.fake.motion_commands()), before)


class StepResponseFieldTests(MountTestBase):
    """F23 + H7: the step response carries the measured move, or says a small move was not measured."""

    def test_step_response_fields_are_stable(self):
        with self.enter():
            self.arm()
            status, body = self.step("west", 60)
            self.assertEqual(status, 200, body)
            self.assertEqual(sorted(body),
                             ["commanded_arcsec", "dir", "elapsed_s", "measured", "measured_arcsec",
                              "measured_reason", "method", "mount_error", "pulse_ms", "ra_after_h",
                              "ra_before_h", "stalled", "tracking"])
            self.assertEqual(body["commanded_arcsec"], 60)
            self.assertIsNone(body["measured_arcsec"])
            self.assertIs(body["measured"], False)
            self.assertEqual(body["measured_reason"], "too small to measure")
            self.assertIs(body["stalled"], False)
            status, body = self.step("east", 300)
            self.assertEqual(status, 200, body)
            self.assertEqual(body["commanded_arcsec"], 300)
            self.assertIs(body["measured"], True)
            self.assertIsNone(body["measured_reason"])
            self.assertAlmostEqual(body["measured_arcsec"],
                                   (self.fake.ra_h() - body["ra_before_h"]) * 54000.0, delta=1.0)


class SmallStepTests(MountTestBase):
    """H7: a step below 120" is not measured -- null, not stalled, travel by the command; faults stay."""

    def test_small_steps_report_no_measurement_and_move_travel_by_the_command(self):
        cases = [("east", 15, -15.0), ("west", 15, 15.0), ("east", 60, -60.0), ("west", 60, 60.0)]
        with self.enter():
            for direction, arcsec, travel in cases:
                self.arm()
                before = self.travel_moves()
                status, body = self.step(direction, arcsec)
                self.assertEqual(status, 200, body)
                self.assertEqual(body["method"], "pulse")
                self.assertIsNone(body["measured_arcsec"], body)
                self.assertIs(body["measured"], False, body)
                self.assertEqual(body["measured_reason"], "too small to measure", body)
                self.assertIs(body["stalled"], False, body)
                self.assertIsNone(body["mount_error"], body)
                self.assertEqual(body["tracking"], "On", body)
                # travel gets the commanded amount, signed west = + toward END
                self.assertAlmostEqual(self.travel_moves() - before, travel / 3600.0, places=5)
                self.assertEqual(self.fake.last_motion(), OFF)
                self.assertIsNone(self.server.app.locks.holder("motion"))

    def test_a_big_pulse_that_could_not_be_measured_moves_no_travel(self):
        """R9: only the deliberate small-step estimate feeds a commanded amount into travel."""
        with self.enter():
            self.arm()
            before = self.travel_moves()
            with mock.patch.object(adp_mount._MotionLink, "read_ra", lambda self: None), \
                    mock.patch.object(adp_mount, "_monitor_ra", lambda app: None):
                status, body = self.step("west", 300)
            self.assertEqual(status, 200, body)
            self.assertIs(body["measured"], False, body)
            self.assertIsNone(body["measured_arcsec"], body)
            self.assertIsNone(body["measured_reason"], body)        # not the small-step path
            self.assertEqual(self.travel_moves(), before)           # its move may not have happened
            self.assertIsNone(self.server.app.locks.holder("motion"))

    def test_an_east_pulse_after_a_west_pulse_still_runs_east(self):
        # H7: libindi runs the West element whenever it is non-zero; a single-element write left
        # the previous west pulse's value in place and the "east" step moved west instead.  The app
        # writes both elements, so the executed pulse must be the East one.
        with self.enter():
            self.arm()
            status, body = self.step("west", 60)
            self.assertEqual(status, 200, body)
            self.assertEqual(self.fake.pulses[-1]["element"], "TIMED_GUIDE_W")
            status, body = self.step("east", 60)
            self.assertEqual(status, 200, body)
            self.assertEqual(self.fake.pulses[-1]["element"], "TIMED_GUIDE_E")
            self.assertAlmostEqual(self.fake.pulses[-1]["arcsec"], 60.0, delta=0.1)
            self.assertEqual([pulse["element"] for pulse in self.fake.pulses],
                             ["TIMED_GUIDE_W", "TIMED_GUIDE_E"])


class StepCapTests(MountTestBase):
    fake_kwargs = {"press_rate_arcsec_s": 20.0}

    def test_step_press_stops_at_the_cap(self):
        with self.enter():
            self.patch("STEP_CAP_S", 1.5)
            self.arm()
            t0 = time.monotonic()
            status, body = self.step("east", 300)
            elapsed = time.monotonic() - t0
            self.assertEqual(status, 200, body)
            self.assertGreaterEqual(elapsed, 1.4)
            self.assertLess(elapsed, 3.5)
            self.assertGreater(body["measured_arcsec"], 10.0)
            self.assertLess(body["measured_arcsec"], 80.0)
            self.assertFalse(body["stalled"])
            self.assertEqual(self.fake.last_motion(), OFF)


class StepFaultTests(MountTestBase):
    """B7: OnStep faults (under-pole limit) must be reported, never a drift-contaminated number."""

    def test_step_press_reports_the_under_pole_limit_instead_of_the_drift(self):
        # west past the limit trips OnStep: tracking drops and the RA readback drifts +15"/s.  The
        # step must abort with the OnStep text, stop the press and feed nothing into travel.
        with self.enter():
            self.arm()
            self.fake.trip_after_arcsec = 100.0
            t0 = time.monotonic()
            status, body = self.step("west", 300)
            elapsed = time.monotonic() - t0
            self.assertEqual(status, 409, body)
            self.assertEqual(body["error"]["code"], "mount_error")
            self.assertIn(LIMIT_ERROR, body["error"]["message"])
            self.assertLess(elapsed, 6.0)                      # aborted, not the 9 s cap
            self.assertEqual(self.fake.last_motion(), OFF)
            self.assertEqual(self.fake.error_text, LIMIT_ERROR)
            self.assertEqual(self.fake.tracking, "Off")
            self.assertEqual(self.travel_moves(), 0.0)

    def test_a_press_that_trips_the_limit_raises_one_tracking_lost_alert(self):
        # H10: the trip turned tracking off while the mount stays reachable -- the core monitor
        # raises tracking_lost once (after the settle window, never while the press runs) and
        # status.mount names the mount's own error.
        settle = mock.patch.object(support.adp_app, "TRACKING_LOST_SETTLE_S", 0.3)
        settle.start()
        self.addCleanup(settle.stop)
        with self.enter():
            self.arm()
            self.fake.trip_after_arcsec = 100.0
            status, body = self.step("west", 300)
            self.assertEqual(status, 409, body)
            app = self.server.app

            def lost() -> list:
                return [a for a in app.alerts.recent(200) if a["kind"] == "tracking_lost"]

            support.wait_until(lost, timeout=5.0, what="the tracking_lost alert")
            time.sleep(0.8)
            self.assertEqual(len(lost()), 1)
            self.assertEqual(lost()[0]["level"], "error")
            self.assertEqual(lost()[0]["message"],
                             "The mount stopped tracking: Under Pole Limit Exceeded. Stars will "
                             "trail. Rewind the platform, tap Reset mount position on the Mount "
                             "screen, then tap Start Ekos (power-cycle the E4 only if that fails)")
            _, mount = self.server.get_json("/api/mount")
            self.assertEqual(mount["error"], LIMIT_ERROR)
            self.assertIs(mount["tracking"], False)
            self.assertEqual(mount["detail"],
                             "the mount reports: Under Pole Limit Exceeded — tracking is off: "
                             "tap Reset mount position (Mount screen)")

    def test_step_press_at_the_limit_reports_a_stall(self):
        # the parent's B7 case: already past the limit, so the drive refuses west motion and the
        # old code ran to the 9 s cap and reported the +15"/s drift.  Now: 409 mount_error.
        with self.enter():
            self.fake.set_error(LIMIT_ERROR)
            self.fake.set_tracking("Off")
            self.patch("PRESS_STALL_S", 0.6)
            self.arm()
            t0 = time.monotonic()
            status, body = self.step("west", 300)
            elapsed = time.monotonic() - t0
            self.assertEqual(status, 409, body)
            self.assertEqual(body["error"]["code"], "mount_error")
            self.assertIn("did not move west", body["error"]["message"])
            self.assertIn(LIMIT_ERROR, body["error"]["message"])
            self.assertLess(elapsed, 3.0)                      # the stall aborts early
            self.assertEqual(self.fake.last_motion(), OFF)
            self.assertEqual(self.travel_moves(), 0.0)

    def test_step_press_without_movement_reports_mount_stalled(self):
        # no mount error, but the drive never moves: a distinct 409 mount_stalled (dead drive)
        with self.enter():
            self.fake.press_rate_arcsec_s = 0.0
            self.patch("PRESS_STALL_S", 0.6)
            self.arm()
            status, body = self.step("east", 300)
            self.assertEqual(status, 409, body)
            self.assertEqual(body["error"]["code"], "mount_stalled")
            self.assertIn("did not move east", body["error"]["message"])
            self.assertEqual(self.fake.last_motion(), OFF)
            self.assertEqual(self.travel_moves(), 0.0)

    def test_step_press_on_an_already_faulted_mount_still_nudges_and_flags_it(self):
        # the east nudge that clears the limit must still run; the result says the mount was faulted
        with self.enter():
            self.fake.set_error(LIMIT_ERROR)
            self.fake.set_tracking("Off")
            self.arm()
            status, body = self.step("east", 300)
            self.assertEqual(status, 200, body)
            self.assertEqual(body["tracking"], "Off")
            self.assertEqual(body["mount_error"], LIMIT_ERROR)
            self.assertGreater(body["measured_arcsec"], 100.0)
            self.assertEqual(self.fake.last_motion(), OFF)
            self.assertLess(self.travel_moves(), 0.0)          # east = back toward START

    def test_step_pulse_refused_when_the_mount_is_not_tracking(self):
        # with tracking off the RA readback drifts +15"/s (B7), so a pulse would measure the drift
        with self.enter():
            self.fake.set_error(LIMIT_ERROR)
            self.fake.set_tracking("Off")
            self.arm()
            status, body = self.step("west", 60)
            self.assertEqual(status, 409, body)
            self.assertEqual(body["error"]["code"], "mount_error")
            self.assertIn("not tracking", body["error"]["message"])
            self.assertIn(LIMIT_ERROR, body["error"]["message"])
            self.assertEqual(self.fake.pulse_commands(), [])
            self.assertEqual(self.travel_moves(), 0.0)

    def test_step_pulse_reports_a_fault_that_appears_mid_window(self):
        # a pulse whose window crosses the limit must 409 too, not return the drift as measured
        with self.enter():
            self.patch("_pulse_ms", lambda arcsec, rate: 500)
            self.arm()
            seen = len(self.fake.pulse_commands())
            thread, result = self.post_in_thread("/api/mount/step", {"dir": "west", "arcsec": 60})
            support.wait_until(lambda: len(self.fake.pulse_commands()) > seen, timeout=5.0,
                               what="the pulse to reach the fake")
            self.fake.set_error(LIMIT_ERROR)
            self.fake.set_tracking("Off")
            thread.join(timeout=10.0)
            self.assertEqual(len(result), 1, result)
            status, body = result[0]
            self.assertEqual(status, 409, body)
            self.assertEqual(body["error"]["code"], "mount_error")
            self.assertIn(LIMIT_ERROR, body["error"]["message"])
            self.assertEqual(self.travel_moves(), 0.0)


class StepPredictiveTests(MountTestBase):
    def test_step_press_stops_predictively_and_trims_the_shortfall(self):
        # the press stops before the raw target (readback lag + drive coast) and one more press
        # covers the shortfall, so a host with a lagging readback still lands on target
        with self.enter():
            self.arm()
            status, body = self.step("west", 300)
            self.assertEqual(status, 200, body)
            presses = [command for command in self.motion_commands_since_enter()
                       if command["values"].get("MOTION_WEST") == "On"]
            self.assertGreaterEqual(len(presses), 2)           # phase 1 + the correction
            self.assertGreaterEqual(body["measured_arcsec"], -400.0)
            self.assertLessEqual(body["measured_arcsec"], -294.0)
            self.assertEqual(self.fake.last_motion(), OFF)

    def test_step_press_settles_before_measuring(self):
        # the settled delta is reported: it must be the position after the readback stopped moving
        with self.enter():
            self.arm()
            status, body = self.step("east", 300)
            self.assertEqual(status, 200, body)
            self.assertLessEqual(body["measured_arcsec"], 400.0)
            self.assertGreaterEqual(body["measured_arcsec"], 294.0)
            self.assertAlmostEqual(
                body["measured_arcsec"],
                (self.fake.ra_h() - body["ra_before_h"]) * 54000.0, delta=1.0)


class TravelRecordingTests(MountTestBase):
    def test_hold_travel_is_recorded_at_press_end(self):
        with self.enter():
            self.arm()
            status, body = self.hold("west", "on")
            self.assertEqual(status, 200, body)
            time.sleep(0.5)
            status, body = self.hold("west", "off")
            self.assertEqual(status, 200, body)
            moves = self.travel_moves()
            self.assertGreater(moves, 0.0)                              # west press = + toward END
            self.assertLess(moves, 0.05)
            status, body = self.hold("east", "on")
            self.assertEqual(status, 200, body)
            time.sleep(0.4)
            self.hold("east", "off")
            self.assertLess(self.travel_moves(), moves)                 # east press = back


class SlewRunningTests(MountTestBase):
    def stub_align(self, fn=_MISSING) -> None:
        stub = types.ModuleType("adp_align")
        if fn is not _MISSING:
            stub.slew_cycle_active = fn
        sys.modules["adp_align"] = stub

    def test_a_slew_cycle_refuses_arm_hold_and_step(self):
        with self.enter():
            self.stub_align(lambda app: True)
            for path, payload in (("/api/mount/arm", {"armed": True}),
                                  ("/api/mount/hold", {"dir": "west", "state": "on",
                                                       "press_id": "slew-1"}),
                                  ("/api/mount/step", {"dir": "west", "arcsec": 300})):
                status, body = self.server.post_json(path, payload)
                self.assertEqual(status, 409, (path, body))
                self.assertEqual(body["error"]["code"], "slew_running")
                self.assertEqual(body["error"]["message"], "a slew cycle is running")
            self.assertEqual(self.motion_commands_since_enter(), [])
            # with the arm window already open the refusals still hold (the cycle, not arming)
            self.server.app.state.set(support.adp_app.ARM_STATE_KEY,
                                      self.server.app.boot() + adp_mount.ARM_WINDOW_S)
            status, body = self.hold("west", "on")
            self.assertEqual(status, 409, body)
            self.assertEqual(body["error"]["code"], "slew_running")
            status, body = self.step("west", 300)
            self.assertEqual(status, 409, body)
            self.assertEqual(body["error"]["code"], "slew_running")
            self.assertEqual(self.motion_commands_since_enter(), [])
            # the release forms stay available while the cycle runs
            status, body = self.server.post_json("/api/mount/arm", {"armed": False})
            self.assertEqual(status, 200, body)
            status, body = self.hold("west", "off", "slew-1")
            self.assertEqual(status, 200, body)
            self.assertEqual(self.motion_commands_since_enter(), [])

    def test_a_missing_slew_cycle_active_is_tolerated(self):
        with self.enter():
            self.stub_align()                     # older adp_align without the helper
            self.arm()
            status, body = self.hold("west", "on")
            self.assertEqual(status, 200, body)
            self.hold("west", "off")
            self.assertEqual(self.fake.last_motion(), OFF)


class StepLinkDropTests(MountTestBase):
    def test_step_link_drop_measures_via_the_monitor(self):
        # a dropped press link must not serve the stale cached RA: the step falls back to the
        # monitor readback and still reaches the target instead of spinning to the 9 s cap
        with self.enter():
            self.arm()
            t0 = time.monotonic()
            thread, result = self.post_in_thread("/api/mount/step", {"dir": "west", "arcsec": 300})
            support.wait_until(lambda: self.fake.last_motion()["MOTION_WEST"] == "On",
                               timeout=5.0, what="the press to start")
            time.sleep(0.3)
            self.assertGreaterEqual(self.fake.drop_clients(keep=1), 1)   # keep the monitor link
            thread.join(timeout=10.0)
            elapsed = time.monotonic() - t0
            self.assertEqual(len(result), 1, result)
            status, body = result[0]
            self.assertEqual(status, 200, body)
            self.assertLessEqual(body["measured_arcsec"], -294.0)
            self.assertFalse(body["stalled"])
            self.assertLess(elapsed, 5.0)                    # not the STEP_CAP_S spin on stale RA
            support.wait_until(lambda: self.fake.last_motion() == OFF, timeout=4.0,
                               what="the monitor fallback Off")
            self.assertIsNone(self.server.app.locks.holder("motion"))


class MountReconnectTests(MountTestBase):
    """F7: POST /api/mount/reconnect -- INDI CONNECTION off/on, then PHD2 and the refusals."""

    def reconnect(self) -> tuple[int, dict]:
        return self.server.post_json("/api/mount/reconnect", {})

    def test_reconnect_disconnects_then_connects_and_reports_pulse_ready(self):
        with self.enter():
            status, body = self.reconnect()
            self.assertEqual(status, 200, body)
            self.assertEqual(body["device"], "LX200 OnStep")
            self.assertTrue(body["pulse_ready"])
            self.assertEqual(body["tracking"], "On")
            self.assertIsNone(body["mount_error"])
            self.assertIsNone(body["phd2"])                       # no adp_ekos: nothing to reconnect
            self.assertEqual(body["detail"], "mount reconnected")
            commands = self.fake.connection_commands()
            self.assertEqual([command["values"] for command in commands],
                             [{"CONNECT": "Off", "DISCONNECT": "On"},
                              {"CONNECT": "On", "DISCONNECT": "Off"}])
            # the pause between the two lets the driver close /dev/onstep before it reopens it
            self.assertGreaterEqual(commands[1]["t"] - commands[0]["t"],
                                    adp_mount.RECONNECT_DISCONNECT_S)
            self.assertEqual(self.fake.disconnect_count, 1)
            self.assertEqual(self.fake.connect_count, 1)
            self.assertEqual(self.fake.last_connection(), {"CONNECT": "On", "DISCONNECT": "Off"})
            # the monitor lost the mount on the Disconnect (the driver deleted its table) and has
            # it again after the Connect: the Mount screen's next poll agrees
            _, mount = self.server.get_json("/api/mount")
            self.assertTrue(mount["reachable"])
            self.assertTrue(mount["pulse_ready"])
            self.assertAlmostEqual(mount["ra_h"], 11.606, places=5)
            self.assertEqual(mount["tracking"], True)
            self.assertIsNone(self.server.app.locks.holder("motion"))

    def test_a_reconnect_that_comes_back_with_tracking_off_raises_no_tracking_lost(self):
        # H10: the Disconnect/Connect is the app's own doing; the monitor must not compare the
        # tracking after it with the tracking before it (tracking_change_expected around the cycle)
        settle = mock.patch.object(support.adp_app, "TRACKING_LOST_SETTLE_S", 0.3)
        settle.start()
        self.addCleanup(settle.stop)
        with self.enter():
            monitor = self.server.app.indi
            real = monitor.tracking_change_expected
            entered = []

            def spy():
                entered.append(True)
                return real()

            with mock.patch.object(monitor, "tracking_change_expected", spy):
                with self.fake._lock:
                    self.fake.tracking = "Off"       # republished Off by the Connect
                status, body = self.reconnect()
            self.assertEqual(status, 200, body)
            self.assertEqual(entered, [True])
            support.wait_until(lambda: self.server.app.indi.mount_view()["tracking"] is False,
                               timeout=5.0, what="the monitor to see tracking off")
            time.sleep(1.0)
            self.assertEqual([a for a in self.server.app.alerts.recent(200)
                              if a["kind"] == "tracking_lost"], [])
            self.assertIs(self.server.get_json("/api/mount")[1]["tracking"], False)

    def test_reconnect_sends_motion_off_after_the_connect(self):
        # a press the blip interrupted may still be running on the controller: the reconnect ends
        # with both elements Off (B12).  The command must arrive after the Connect (a MOTION Off
        # sent while the driver is disconnected would be dropped), and the mount must read Off.
        with self.enter():
            self.fake.set_motion("On", "Off")
            status, body = self.reconnect()
            self.assertEqual(status, 200, body)
            connect_t = self.fake.connection_commands()[-1]["t"]
            support.wait_until(lambda: self.fake.last_motion() == OFF, timeout=3.0,
                               what="MOTION Off after the Connect")
            after = [command for command in self.fake.motion_commands() if command["t"] > connect_t]
            self.assertTrue(after, "no MOTION Off after the Connect")
            self.assertEqual(after[0]["values"], OFF)
            self.assertEqual(self.fake.last_motion(), OFF)

    def test_reconnect_reports_pulse_ready_false_when_the_mount_lost_time(self):
        # the E4 that came up with the port reads 2000-01-02: the app must say what to do next
        with self.enter():
            self.fake.reset_time_on_connect = True
            status, body = self.reconnect()
            self.assertEqual(status, 200, body)
            self.assertFalse(body["pulse_ready"])
            self.assertEqual(body["detail"], "mount reconnected, but Ekos has not pushed time and "
                                             "site: tap Start Ekos again")
            _, mount = self.server.get_json("/api/mount")
            self.assertFalse(mount["pulse_ready"])

    def test_reconnect_is_refused_while_guiding_or_moving(self):
        with self.enter():
            self.server.app.status_provider("phd2", lambda: {"running": True, "state": "Guiding"})
            status, body = self.reconnect()
            self.assertEqual(status, 409, body)
            self.assertEqual(body["error"]["code"], "phd2_guiding")
            self.assertEqual(body["error"]["message"], "stop guiding first")
            self.assertEqual(self.fake.connection_commands(), [])
            self.server.app.status_provider("phd2", lambda: {"running": True, "state": "Stopped"})
            self.server.app.locks.acquire("motion", "slew job 1")
            status, body = self.reconnect()
            self.assertEqual(status, 409, body)
            self.assertEqual(body["error"]["code"], "motion_busy")
            self.assertEqual(body["error"]["message"], "platform moving")
            self.server.app.locks.release("motion", "slew job 1")
            self.assertEqual(self.fake.connection_commands(), [])
            self.assertEqual(self.fake.connect_count, 0)

    def test_reconnect_is_refused_while_a_slew_cycle_runs(self):
        with self.enter():
            stub = types.ModuleType("adp_align")
            stub.slew_cycle_active = lambda app: True
            sys.modules["adp_align"] = stub
            status, body = self.reconnect()
            self.assertEqual(status, 409, body)
            self.assertEqual(body["error"]["code"], "slew_running")
            self.assertEqual(body["error"]["message"], "a slew cycle is running")
            self.assertEqual(self.fake.connection_commands(), [])

    def test_a_step_during_the_reconnect_is_refused(self):
        with self.enter():
            self.arm()
            self.patch("RECONNECT_DISCONNECT_S", 1.0)
            thread, result = self.post_in_thread("/api/mount/reconnect", {})
            support.wait_until(lambda: self.fake.connection_commands(), timeout=5.0,
                               what="the Disconnect to reach the fake")
            status, body = self.step("west", 300)
            self.assertEqual(status, 409, body)
            self.assertEqual(body["error"]["code"], "motion_busy")
            thread.join(timeout=15.0)
            self.assertEqual(len(result), 1, result)
            self.assertEqual(result[0][0], 200, result[0])
            self.assertIsNone(self.server.app.locks.holder("motion"))
            self.assertEqual(self.fake.last_motion(), OFF)

    def test_reconnect_calls_the_ekos_phd2_reconnect_when_phd2_runs(self):
        with self.enter():
            calls = []
            stub = types.ModuleType("adp_ekos")
            stub.phd2_state = lambda app=None: {"running": True, "connected": True,
                                                "state": "Stopped"}
            stub.phd2_reconnect = lambda app=None: calls.append(app) or {"reconnected": True}
            sys.modules["adp_ekos"] = stub
            status, body = self.reconnect()
            self.assertEqual(status, 200, body)
            self.assertEqual(len(calls), 1)
            self.assertEqual(body["phd2"], {"reconnected": True, "detail": None})
            self.assertEqual(body["detail"], "mount reconnected")

    def test_reconnect_reports_a_phd2_failure_without_failing_the_mount(self):
        with self.enter():
            def boom(app=None):
                raise RuntimeError("PHD2 went away")

            stub = types.ModuleType("adp_ekos")
            stub.phd2_state = lambda app=None: {"running": True, "state": "Stopped"}
            stub.phd2_reconnect = boom
            sys.modules["adp_ekos"] = stub
            status, body = self.reconnect()
            self.assertEqual(status, 200, body)                  # the mount is back: 200
            self.assertTrue(body["pulse_ready"])
            self.assertFalse(body["phd2"]["reconnected"])
            self.assertIn("PHD2 went away", body["phd2"]["detail"])
            self.assertIn("PHD2 was not reconnected", body["detail"])

    def test_reconnect_without_a_phd2_reconnect_callable_says_so(self):
        with self.enter():
            stub = types.ModuleType("adp_ekos")
            stub.phd2_state = lambda app=None: {"running": True, "state": "Stopped"}
            sys.modules["adp_ekos"] = stub
            status, body = self.reconnect()
            self.assertEqual(status, 200, body)
            self.assertEqual(body["phd2"]["reconnected"], False)
            self.assertIn("no PHD2 reconnect", body["phd2"]["detail"])


class MountReconnectOutcomeTests(MountTestBase):
    """Review 2026-11-18 F8/F1/F7 for the reconnect: tracking_lost armed at once, the travel's
    baseline taken before the readback can jump, the last solve moved only by a real jump."""

    def reconnect_with_outcome(self) -> tuple[int, dict, dict]:
        """(status, body, the outcome dict the route left in tracking_change_expected)."""
        monitor = self.server.app.indi
        real, seen = monitor.tracking_change_expected, []

        @contextlib.contextmanager
        def spy():
            with real() as outcome:
                seen.append(outcome)
                yield outcome

        with mock.patch.object(monitor, "tracking_change_expected", spy):
            status, body = self.server.post_json("/api/mount/reconnect", {})
        self.assertEqual(len(seen), 1)
        return status, body, seen[0]

    def test_a_confirmed_tracking_on_arms_tracking_lost(self):
        with self.enter():
            status, body, outcome = self.reconnect_with_outcome()
            self.assertEqual(status, 200, body)
            self.assertEqual(body["tracking"], "On")
            self.assertIs(outcome["tracking_on"], True)
            self.assertIs(self.server.app.indi._track_was_on, True)

    def test_tracking_off_after_the_reconnect_does_not_arm_it(self):
        with self.enter():
            self.fake.set_tracking("Off")
            status, body, outcome = self.reconnect_with_outcome()
            self.assertEqual(status, 200, body)
            self.assertNotEqual(body["tracking"], "On")
            self.assertIs(outcome["tracking_on"], False)

    def test_a_track_state_defined_after_the_link_read_still_arms_it(self):
        # the E4 defines TELESCOPE_TRACK_STATE after the RA the link waits for: the answer may say
        # tracking null, while the monitor already has it
        with self.enter():
            with mock.patch.object(adp_mount._ReconnectLink, "track_state", lambda self: None):
                status, body, outcome = self.reconnect_with_outcome()
            self.assertEqual(status, 200, body)
            self.assertIsNone(body["tracking"])
            self.assertIs(outcome["tracking_on"], True)

    def test_a_failed_reconnect_leaves_everything_as_it_was(self):
        with self.enter():
            self.set_last_solve(11.606)
            self.fake.connect_refused = True
            status, body, outcome = self.reconnect_with_outcome()
            self.assertEqual(status, 503, body)
            self.assertEqual(body["error"]["code"], "reconnect_failed")
            self.assertIs(outcome["tracking_on"], False)
            self.assertEqual(self.last_solve_ra(), 11.606)

    def test_the_travel_sample_comes_before_the_disconnect(self):
        with self.enter():
            travel = self.server.app.travel
            real, connection_writes = travel.sample, []

            def sample():
                connection_writes.append(len(self.fake.connection_commands()))
                return real()

            with mock.patch.object(travel, "sample", sample):
                status, body = self.server.post_json("/api/mount/reconnect", {})
            self.assertEqual(status, 200, body)
            self.assertEqual(connection_writes, [0])

    def test_a_plain_reconnect_does_not_touch_the_last_solve(self):
        with self.enter():
            self.set_last_solve(10.0)          # the platform moved since that solve: kept
            status, body = self.server.post_json("/api/mount/reconnect", {})
            self.assertEqual(status, 200, body)
            self.assertEqual(self.last_solve_ra(), 10.0)

    def test_sky_drift_over_the_reconnect_is_not_a_jump(self):
        # tracking off: the RA readback gains the time that passed, which is the sky moving
        with self.enter():
            app = self.server.app
            self.set_last_solve(11.606)
            hour = 15.0 / support.adp_app.SIDEREAL_RATE_DEG_S      # seconds per hour of RA
            now = time.monotonic()
            for ra_before, elapsed_s in ((11.606 - 0.1, 0.1 * hour), (11.606, 0.1 * hour)):
                adp_mount._note_reconnect_jump(app, ra_before, now - elapsed_s)
                self.assertEqual(self.last_solve_ra(), 11.606)
            # the same change with no time for it, or a loss of RA, is the controller's own
            adp_mount._note_reconnect_jump(app, 11.606 - 0.1, now)
            self.assertAlmostEqual(self.last_solve_ra(), 11.706, places=4)
            adp_mount._note_reconnect_jump(app, 11.606 + 0.1, now - 0.1 * hour)
            self.assertAlmostEqual(self.last_solve_ra(), 11.606, places=4)

    def test_an_unknown_ra_on_either_side_changes_nothing(self):
        with self.enter():
            self.set_last_solve(5.0)
            app = self.server.app
            adp_mount._note_reconnect_jump(app, None, time.monotonic())
            with mock.patch.object(adp_mount, "_monitor_ra", lambda _app: None):
                adp_mount._note_reconnect_jump(app, 2.0, time.monotonic())
            with mock.patch.object(adp_mount, "_wait_monitor_mount", lambda *a, **k: False):
                self.fake.power_on_ra, self.fake.power_on_ra_delay_s = 2.0, 0.0
                status, body = self.server.post_json("/api/mount/reconnect", {})
            self.assertEqual(status, 200, body)
            self.assertEqual(self.last_solve_ra(), 5.0)


class MountReconnectPowerCycleTests(MountTestBase):
    """An E4 that lost power comes back at its power-on RA, a poll after the Connect."""

    fake_kwargs = {"power_on_ra": 3.25, "power_on_ra_delay_s": 1.0}
    settle_quiet_s = adp_mount.RA_SETTLE_QUIET_S

    def test_the_jump_moves_the_last_solve_and_not_the_travel(self):
        with self.enter():
            app = self.server.app
            self.set_last_solve(11.0)
            before = app.travel.status()
            self.assertEqual(before["basis"], "mount")
            status, body = self.server.post_json("/api/mount/reconnect", {})
            self.assertEqual(status, 200, body)
            self.wait_monitor_ra(3.25)
            self.assertAlmostEqual(self.last_solve_ra(), (11.0 + 3.25 - 11.606) % 24.0, places=3)
            travel = app.travel.status()
            self.assertEqual(travel["basis"], "mount")
            self.assertAlmostEqual(travel["position_deg"], before["position_deg"], delta=0.3)


class MountReconnectFailureTests(MountTestBase):
    """F7: a reconnect that cannot finish reports it and leaves nothing locked or moving."""

    fake_kwargs = {"connect_refused": True}

    def test_reconnect_refused_by_the_driver(self):
        with self.enter():
            status, body = self.server.post_json("/api/mount/reconnect", {})
            self.assertEqual(status, 503, body)
            self.assertEqual(body["error"]["code"], "reconnect_failed")
            self.assertIn("the mount did not reconnect", body["error"]["message"])
            self.assertEqual([command["values"] for command in self.fake.connection_commands()],
                             [{"CONNECT": "Off", "DISCONNECT": "On"},
                              {"CONNECT": "On", "DISCONNECT": "Off"}])
            self.assertEqual(self.fake.last_connection(), {"CONNECT": "Off", "DISCONNECT": "On"})
            self.assertIsNone(self.server.app.locks.holder("motion"))
            self.assertEqual(self.fake.last_motion(), OFF)


class MountReconnectTimeoutTests(MountTestBase):
    fake_kwargs = {"connect_silent": True}

    def test_reconnect_times_out_when_the_driver_never_answers(self):
        with self.enter():
            self.patch("RECONNECT_CONNECT_S", 0.5)
            self.patch("RECONNECT_DISCONNECT_S", 0.1)
            status, body = self.server.post_json("/api/mount/reconnect", {})
            self.assertEqual(status, 503, body)
            self.assertEqual(body["error"]["code"], "reconnect_failed")
            self.assertIn("did not reconnect", body["error"]["message"])
            self.assertIsNone(self.server.app.locks.holder("motion"))


DISCONNECTED = "mount driver is not connected: tap Reconnect mount"


class MountReconnectFromDisconnectedTests(MountTestBase):
    """Bench 2026-11-12: the driver is already disconnected, CONNECTION sits in Alert after a
    connect that failed while the E4 had no power -- exactly when Reconnect mount is needed."""

    fake_kwargs = {"start_disconnected": True}

    def enter_disconnected(self):
        self.server.__enter__()
        support.wait_until(
            lambda: self.server.app.indi.mount_view()["detail"] == DISCONNECTED,
            timeout=5.0, what="the monitor seeing the disconnected driver")
        return self.server

    def test_reconnect_skips_the_disconnect_and_ignores_the_stale_alert(self):
        with self.enter_disconnected():
            _, mount = self.server.get_json("/api/mount")
            self.assertFalse(mount["reachable"])
            self.assertIsNone(mount["tracking"])
            self.assertFalse(mount["pulse_ready"])
            self.assertEqual(mount["detail"], DISCONNECTED)
            status, body = self.server.post_json("/api/mount/reconnect", {})
            self.assertEqual(status, 200, body)
            self.assertEqual(body["detail"], "mount reconnected")
            self.assertTrue(body["pulse_ready"])
            self.assertEqual([command["values"] for command in self.fake.connection_commands()],
                             [{"CONNECT": "On", "DISCONNECT": "Off"}])     # no Disconnect first
            self.assertEqual(self.fake.disconnect_count, 0)
            self.assertEqual(self.fake.connect_count, 1)
            _, mount = self.server.get_json("/api/mount")
            self.assertTrue(mount["reachable"])
            self.assertIsNone(mount["detail"])
            self.assertEqual(mount["tracking"], True)
            self.assertIsNone(self.server.app.locks.holder("motion"))

    def test_reconnect_keeps_the_time_and_site_hint(self):
        # bench 2026-11-13, E4 present: the route worked and named the next step
        with self.enter_disconnected():
            self.fake.reset_time_on_connect = True
            status, body = self.server.post_json("/api/mount/reconnect", {})
            self.assertEqual(status, 200, body)
            self.assertFalse(body["pulse_ready"])
            self.assertEqual(body["detail"], "mount reconnected, but Ekos has not pushed time and "
                                             "site: tap Start Ekos again")


class MountReconnectPortMissingTests(MountTestBase):
    """The mount's device path is not there: say what to check, at once, without a Connect."""

    fake_kwargs = {"start_disconnected": True, "connect_refused": True}
    server_kwargs = {"mount_port": "/nonexistent-adp-test/onstep"}

    def test_reconnect_says_the_e4_is_not_on_usb(self):
        with self.server:
            status, body = self.server.post_json("/api/mount/reconnect", {})
            self.assertEqual(status, 503, body)
            self.assertEqual(body["error"]["code"], "reconnect_failed")
            self.assertEqual(
                body["error"]["message"],
                "the E4 is not on USB (/nonexistent-adp-test/onstep is missing): check its 12 V "
                "power and the USB cable, then tap Reconnect mount again")
            self.assertEqual(body["error"]["detail"]["port"], "/nonexistent-adp-test/onstep")
            # checked up front: no Disconnect/Connect is sent and no Connect wait is spent
            self.assertEqual(self.fake.connection_commands(), [])
            self.assertIsNone(self.server.app.locks.holder("motion"))

    def test_a_missing_port_answers_before_the_connect_wait(self):
        self.fake.connect_silent = True     # a Connect would hang for RECONNECT_CONNECT_S
        self.patch("RECONNECT_CONNECT_S", 5.0)
        with self.server:
            started = time.monotonic()
            status, body = self.server.post_json("/api/mount/reconnect", {})
            self.assertEqual(status, 503, body)
            self.assertIn("E4 is not on USB", body["error"]["message"])
            self.assertLess(time.monotonic() - started, 2.0)


class MountReconnectIndiHungTests(MountTestBase):
    """The core monitor reports INDI hung: name the cure, not "is the mount's driver loaded?"."""

    def test_reconnect_while_indi_is_hung_names_restart_kstars(self):
        with self.enter():
            self.server.app.indi.hung = lambda: True
            status, body = self.server.post_json("/api/mount/reconnect", {})
            self.assertEqual(status, 503, body)
            self.assertEqual(body["error"]["code"], "indi_hung")
            self.assertEqual(body["error"]["message"], "INDI is not answering: tap Restart KStars")
            self.assertEqual(self.fake.connection_commands(), [])
            self.assertIsNone(self.server.app.locks.holder("motion"))

    def test_reconnect_while_the_mount_driver_is_deaf_uses_the_monitor_detail(self):
        with self.enter():
            self.server.app.indi.hung = lambda: True
            self.server.app.indi.hung_detail = \
                lambda: "the mount driver is not answering: tap Restart KStars"
            status, body = self.server.post_json("/api/mount/reconnect", {})
            self.assertEqual(status, 503, body)
            self.assertEqual((body["error"]["code"], body["error"]["message"]),
                             ("indi_hung", "the mount driver is not answering: tap Restart KStars"))
            self.assertEqual(self.fake.connection_commands(), [])


class MountReconnectPortPresentTests(MountTestBase):
    """The device path exists (or the check is off): the driver's own words are reported."""

    fake_kwargs = {"start_disconnected": True, "connect_refused": True}

    def test_a_refused_connect_with_the_port_present_reports_the_driver(self):
        port = self.tmp / "onstep"
        port.write_text("", encoding="utf-8")
        self.server.app.config.mount_port = str(port)
        with self.server:
            status, body = self.server.post_json("/api/mount/reconnect", {})
            self.assertEqual(status, 503, body)
            self.assertEqual(body["error"]["code"], "reconnect_failed")
            self.assertIn("the mount did not reconnect", body["error"]["message"])
            self.assertIn("Failed to connect to port", body["error"]["message"])
            self.assertNotIn("E4 is not on USB", body["error"]["message"])

    def test_mount_port_config_default_and_empty_env(self):
        config = support.adp_app.Config.from_env({})
        self.assertEqual(config.mount_port, "/dev/onstep")
        self.assertEqual(support.adp_app.Config.from_env({"ADP_MOUNT_PORT": "/dev/ttyUSB7"}).mount_port,
                         "/dev/ttyUSB7")
        self.assertIsNone(support.adp_app.Config.from_env({"ADP_MOUNT_PORT": ""}).mount_port)
        self.server.app.config.mount_port = None
        self.assertIsNone(adp_mount._mount_port_missing(self.server.app))
        self.server.app.config.mount_port = "/nonexistent-adp-test/onstep"
        self.assertEqual(adp_mount._mount_port_missing(self.server.app),
                         "/nonexistent-adp-test/onstep")


class NoIndiMountServerTests(MountTestBase):
    """No INDI server at all (indi_port=1): the status view stays null and motion is 503."""

    use_fake = False

    def test_mount_view_and_refusals_without_indi(self):
        with self.enter():
            status, body = self.server.get_json("/api/mount")
            self.assertEqual(status, 200)
            self.assertFalse(body["reachable"])
            self.assertIsNone(body["ra_h"])
            self.assertFalse(body["pulse_ready"])
            self.arm()
            status, body = self.hold("west", "on")
            self.assertEqual(status, 503)
            status, body = self.step("east", 300)
            self.assertEqual(status, 503)
            status, body = self.server.post_json("/api/mount/reconnect", {})
            self.assertEqual(status, 503)
            self.assertEqual(body["error"]["code"], "indi_unreachable")
            self.assertIn("INDI unreachable", body["error"]["message"])


class TrackingRouteTests(MountTestBase):
    """POST /api/mount/tracking: TRACK_ON writes with read-back, refusals, no spurious alert."""

    def setUp(self):
        super().setUp()
        settle = mock.patch.object(support.adp_app, "TRACKING_LOST_SETTLE_S", 0.3)
        settle.start()
        self.addCleanup(settle.stop)

    def tracking(self, on=True):
        return self.server.post_json("/api/mount/tracking", {"on": on})

    def tracking_lost(self) -> list:
        return [a for a in self.server.app.alerts.recent(200) if a["kind"] == "tracking_lost"]

    def install_ekos(self, **attrs):
        stub = types.ModuleType("adp_ekos")
        for name, value in attrs.items():
            setattr(stub, name, value)
        sys.modules["adp_ekos"] = stub
        return stub

    def test_bad_body_is_400_and_writes_nothing(self):
        with self.enter():
            for payload in ({}, {"on": "yes"}, {"on": 1}):
                status, body = self.server.post_json("/api/mount/tracking", payload)
                self.assertEqual(status, 400, body)
                self.assertEqual(body["error"]["code"], "bad_request")
            self.assertEqual(self.fake.tracking_commands(), [])

    def test_off_writes_confirms_and_never_alerts(self):
        with self.enter():
            status, body = self.tracking(False)
            self.assertEqual(status, 200, body)
            self.assertEqual(body, {"tracking": False, "error": None, "detail": None})
            # the whole vector: TRACK_ON=Off alone names no switch On and the driver refuses it
            self.assertEqual([command["values"] for command in self.fake.tracking_commands()],
                             [{"TRACK_ON": "Off", "TRACK_OFF": "On"}])
            self.assertEqual(self.fake.tracking, "Off")
            support.wait_until(lambda: self.server.app.indi.mount_view()["tracking"] is False,
                               timeout=5.0, what="the monitor to see tracking off")
            time.sleep(0.8)                       # past the settle window
            self.assertEqual(self.tracking_lost(), [])   # the app's own Off never alerts
            # an unexpected stop afterwards still does
            self.fake.set_tracking("On")
            support.wait_until(lambda: self.server.app.indi.mount_view()["tracking"] is True,
                               timeout=5.0, what="tracking back on")
            self.fake.set_tracking("Off")
            support.wait_until(lambda: self.tracking_lost(), timeout=5.0, what="tracking_lost")
            self.assertEqual(len(self.tracking_lost()), 1)

    def test_off_then_on_round_trip_never_alerts(self):
        # end to end: Off is confirmed by the driver (not refused by its OneOfMany check), raises no
        # tracking_lost, and On afterwards writes the reverse vector and takes effect
        with self.enter():
            status, body = self.tracking(False)
            self.assertEqual(status, 200, body)
            self.assertIs(body["tracking"], False)
            status, body = self.tracking(True)
            self.assertEqual(status, 200, body)
            self.assertEqual(body, {"tracking": True, "error": None, "detail": None})
            self.assertEqual([command["values"] for command in self.fake.tracking_commands()],
                             [{"TRACK_ON": "Off", "TRACK_OFF": "On"},
                              {"TRACK_ON": "On", "TRACK_OFF": "Off"}])
            self.assertEqual(self.fake.tracking, "On")
            support.wait_until(lambda: self.server.app.indi.mount_view()["tracking"] is True,
                               timeout=5.0, what="the monitor to see tracking on")
            time.sleep(0.8)                       # past the settle window: neither change alerted
            self.assertEqual(self.tracking_lost(), [])

    def test_a_partial_track_off_write_is_refused_with_the_drivers_text(self):
        # the measured E4 behaviour the route now avoids (soak 2, 2026-11-18): libindi counts the
        # switches *in the message*, so TRACK_ON=Off alone names none On, the driver answers Alert
        # with this text and TRACK_ON stays On.
        with self.enter():
            device, prop = self.server.app.config.mount_device, adp_mount.TRACK_STATE_PROP
            client = adp_indi.IndiClient(self.server.app.config.indi_host,
                                         self.server.app.config.indi_port, timeout=2.0)
            try:
                client.send("<getProperties version='1.7'/>")
                client.wait_until(lambda: client.prop(device, prop) is not None, 2.0,
                                  f"{device} {prop}")
                client.new_vector(device, prop, "Switch", {"TRACK_ON": "Off"})
                client.wait_until(lambda: client.state(device, prop) == "Alert", 2.0,
                                  "the driver's refusal")
                self.assertEqual(client.last_message(device),
                                 "invalid state switch for property Tracking "
                                 "(TELESCOPE_TRACK_STATE). No switch is on.")
                self.assertEqual((client.prop(device, prop)["values"] or {}).get("TRACK_ON"), "On")
            finally:
                client.close()
            self.assertEqual(self.fake.tracking, "On")     # the refused write changed nothing

    def test_on_while_already_on_is_idempotent(self):
        with self.enter():
            status, body = self.tracking(True)
            self.assertEqual(status, 200, body)
            self.assertEqual(body, {"tracking": True, "error": None, "detail": None})
            self.assertEqual(self.fake.tracking_commands(), [])   # nothing to write

    def test_on_with_a_mount_error_passes_it_through(self):
        with self.enter():
            self.fake.fault()                     # Error set, TRACK_ON Off by the controller
            support.wait_until(lambda: self.server.app.indi.mount_view()["error"] is not None,
                               timeout=5.0, what="the fault")
            support.wait_until(lambda: self.tracking_lost(), timeout=5.0,
                               what="the fault's own tracking_lost")
            time.sleep(0.4)
            count = len(self.tracking_lost())
            status, body = self.tracking(True)
            self.assertEqual(status, 200, body)
            self.assertIs(body["tracking"], False)
            self.assertEqual(body["error"], LIMIT_ERROR)
            self.assertIn("Reset mount position", body["detail"])
            self.assertEqual(self.fake.tracking, "Off")
            time.sleep(0.8)                       # the app's own attempt adds no alert
            self.assertEqual(len(self.tracking_lost()), count)

    def test_a_stop_right_after_the_apps_own_on_still_alerts(self):
        # review 2026-11-18 F4/Q4 (F8): the monitor sees the On inside the app's own window (not
        # armed), so a stop before its next True sample used to pass without tracking_lost
        with self.enter():
            status, body = self.tracking(False)
            self.assertEqual(status, 200, body)
            status, body = self.tracking(True)
            self.assertEqual(status, 200, body)
            self.assertIs(body["tracking"], True)
            count = len(self.tracking_lost())
            with self.fake._lock:                      # the controller stops at once: its
                self.fake.tracking = "Off"             # TRACK_ON Off is the first update the
            self.fake._broadcast(self.fake._track_vector("set"))   # monitor sees after the On
            support.wait_until(lambda: len(self.tracking_lost()) > count, timeout=5.0,
                               what="the tracking_lost alert after the app's own On")

    def test_off_refusals_guiding_and_sequence(self):
        with self.enter():
            self.install_ekos(phd2_state=lambda app=None: {"running": True, "state": "Guiding"})
            status, body = self.tracking(False)
            self.assertEqual(status, 409, body)
            self.assertEqual(body["error"]["code"], "phd2_guiding")
            self.assertEqual(body["error"]["message"], "stop guiding first")
            self.install_ekos(sequence_active=lambda app=None: True)
            status, body = self.tracking(False)
            self.assertEqual(status, 409, body)
            self.assertEqual(body["error"]["code"], "sequence_running")
            self.assertEqual(body["error"]["message"], "stop the sequence first")
            self.install_ekos(phd2_state=lambda app=None: {"running": True, "state": "LostLock"})
            status, body = self.tracking(False)            # PHD2 resumes its pulses by itself
            self.assertEqual(status, 409, body)
            self.assertEqual(body["error"]["code"], "phd2_guiding")
            self.assertEqual(body["error"]["message"], "stop guiding first")
            self.assertEqual(self.fake.tracking_commands(), [])
            self.assertEqual(self.fake.tracking, "On")     # untouched
            # On is not refused by guiding/sequence (already on: idempotent 200)
            status, body = self.tracking(True)
            self.assertEqual(status, 200, body)
            self.assertEqual(body["tracking"], True)

    def test_a_slew_cycle_refuses_both_forms(self):
        with self.enter():
            stub = types.ModuleType("adp_align")
            stub.slew_cycle_active = lambda app=None: True
            sys.modules["adp_align"] = stub
            for on in (False, True):
                status, body = self.tracking(on)
                self.assertEqual(status, 409, body)
                self.assertEqual(body["error"]["code"], "slew_running")
                self.assertEqual(body["error"]["message"], "a slew cycle is running")
            self.assertEqual(self.fake.tracking_commands(), [])

    def test_clock_gate(self):
        with self.enter():
            (self.tmp / "field" / "timesync").unlink()
            self.server.app.refresh_clock(force=True)
            status, body = self.tracking(False)
            self.assertEqual(status, 409, body)
            self.assertEqual(body["error"]["code"], "clock_not_set")
            self.assertEqual(body["error"]["message"], "set the Pi clock first")

    def test_tracking_failed_when_the_driver_alerts(self):
        with self.enter():
            self.fake.tracking_alert = True
            status, body = self.tracking(False)
            self.assertEqual(status, 503, body)
            self.assertEqual(body["error"]["code"], "tracking_failed")
            self.assertIn("did not confirm tracking Off", body["error"]["message"])


class TrackingRouteNoIndiTests(MountTestBase):
    use_fake = False

    def test_unreachable_is_503(self):
        with self.enter():
            status, body = self.server.post_json("/api/mount/tracking", {"on": False})
            self.assertEqual(status, 503, body)
            self.assertEqual(body["error"]["code"], "indi_unreachable")


class ResetPositionTests(MountTestBase):
    """POST /api/mount/reset_position: sync to LST, record it, invalidate the pointing sync."""

    def reset(self):
        return self.server.post_json("/api/mount/reset_position", {})

    def set_sync_record(self) -> None:
        app = self.server.app
        app.state.set(support.adp_app.WHEREAMI_SYNC_STATE_KEY,
                      {"job_id": "j", "ra_h": 1.0, "dec_deg": 2.0,
                       "synced_at": support.adp_app.utc_iso(), "mono_s": app.boot(),
                       "boot_id": support.TEST_BOOT_ID, "mcp": {}, "indi": {}})

    def test_reset_syncs_to_lst_records_and_invalidates_the_sync(self):
        with self.enter():
            self.fake.set_lst(5.5)
            self.fake.set_ra(11.0)
            app = self.server.app
            support.wait_until(
                lambda: abs((app.indi.mount_view()["ra_h"] or 0) - 11.0) < 1e-6, timeout=5.0,
                what="the RA to reach the monitor")
            self.set_sync_record()
            status, body = self.reset()
            self.assertEqual(status, 200, body)
            self.assertIs(body["synced"], True)
            self.assertAlmostEqual(body["ra_h"], 5.5, places=4)
            self.assertAlmostEqual(body["dec_deg"], 90.0, places=3)
            self.assertIs(body["tracking"], True)
            self.assertIsNone(body["error"])
            self.assertEqual(body["detail"], adp_mount.RESET_DETAIL)
            # the whole vector: ON_COORD_SET is OneOfMany too, so exactly one switch is On; the
            # sync write, then (F2, review 2026-11-18) back to the TRACK mode Ekos expects
            commands = [command["values"] for command in self.fake.coord_set_commands()]
            self.assertEqual(commands[-2], {"TRACK": "Off", "SLEW": "Off", "SYNC": "On"})
            self.assertEqual(commands[-1], {"TRACK": "On", "SLEW": "Off", "SYNC": "Off"})
            self.assertEqual([key for key, value in self.fake.coord_set.items() if value == "On"],
                             ["TRACK"])
            self.assertAlmostEqual(self.fake.ra_h(), 5.5, places=4)
            self.assertEqual(len(self.fake.syncs), 1)
            record = app.state.get(support.adp_app.POSITION_RESET_STATE_KEY)
            self.assertEqual(record["boot_id"], support.TEST_BOOT_ID)
            self.assertAlmostEqual(record["ra_h"], 5.5, places=4)
            _, mount = self.server.get_json("/api/mount")
            self.assertIs(mount["position"]["synced"], False)
            self.assertIn("position was reset since the sync", mount["position"]["reason"])

    def test_reset_does_not_move_the_travel_estimate(self):
        # review 2026-11-18 F1: the reset moves the RA readback (to LST: HA 0), not the platform;
        # on the HA basis that jump must be re-based away, never counted as travel
        with self.enter():
            app = self.server.app
            clock = {"t": 5000.0}
            app.travel.clock = lambda: clock["t"]
            self.fake.set_lst(5.5)
            self.fake.set_ra(11.0)                         # HA 18.5 h (the power-on attitude side)
            support.wait_until(
                lambda: abs((app.indi.mount_view()["ra_h"] or 0) - 11.0) < 1e-6, timeout=5.0,
                what="the RA to reach the monitor")
            self.assertEqual(app.travel.reset()["basis"], "mount")
            clock["t"] += 600.0                            # 10 min of tracking
            lst = 5.5 + 600.0 * 15.041 / 3600.0 / 15.0
            self.fake.set_lst(lst)
            support.wait_until(
                lambda: abs(float(((app.indi.prop(app.config.mount_device, "TIME_LST") or {})
                                   .get("values") or {}).get("LST") or 0) - lst) < 1e-5,
                timeout=5.0, what="the LST to reach the monitor")
            before = app.travel.status()["position_deg"]
            self.assertAlmostEqual(before, 2.51, places=2)
            status, body = self.reset()
            self.assertEqual(status, 200, body)
            support.wait_until(
                lambda: abs((app.indi.mount_view()["ra_h"] or 0) - lst) < 1e-3, timeout=5.0,
                what="the reset RA to reach the monitor")
            travel = app.travel.status()
            self.assertEqual(travel["basis"], "mount")
            self.assertAlmostEqual(travel["position_deg"], before, places=2)

    def test_reset_moves_the_last_solve_with_the_readback(self):
        # review 2026-11-18 F7: Where am I's "last solve" rung propagates by the mount's RA change;
        # a reset's jump is not sky motion and must not shift the hint
        with self.enter():
            app = self.server.app
            self.fake.set_lst(5.5)
            self.fake.set_ra(11.0)
            support.wait_until(
                lambda: abs((app.indi.mount_view()["ra_h"] or 0) - 11.0) < 1e-6, timeout=5.0,
                what="the RA to reach the monitor")
            app.state.set("whereami.last_solve", {"ra_h": 3.0, "dec_deg": 40.0,
                                                  "solved_at": support.adp_app.utc_iso(),
                                                  "mono_s": app.boot(), "mount_ra_h": 11.0})
            status, body = self.reset()
            self.assertEqual(status, 200, body)
            self.assertAlmostEqual(app.state.get("whereami.last_solve")["mount_ra_h"], 5.5,
                                   places=4)
            record = app.state.get(support.adp_app.POSITION_RESET_STATE_KEY)
            self.assertAlmostEqual(record["settled_ra_h"], 5.5, places=4)      # no flip: LST

    def test_reset_refusals_are_the_tracking_off_refusals(self):
        with self.enter():
            stub = types.ModuleType("adp_ekos")
            stub.phd2_state = lambda app=None: {"running": True, "state": "Guiding"}
            sys.modules["adp_ekos"] = stub
            status, body = self.reset()
            self.assertEqual(status, 409, body)
            self.assertEqual(body["error"]["code"], "phd2_guiding")
            self.assertEqual(body["error"]["message"], "stop guiding first")
            for state in ("LostLock", "lostlock", " LOSTLOCK "):
                stub.phd2_state = lambda app=None, state=state: {"running": True, "state": state}
                status, body = self.reset()
                self.assertEqual(status, 409, body)
                self.assertEqual(body["error"]["code"], "phd2_guiding")
                self.assertEqual(body["error"]["message"], "stop guiding first")
            stub.phd2_state = lambda app=None: None
            stub.sequence_active = lambda app=None: True
            status, body = self.reset()
            self.assertEqual(status, 409, body)
            self.assertEqual(body["error"]["code"], "sequence_running")
            self.assertEqual(self.fake.coord_set_commands(), [])

    def test_readback_miss_is_500_reset_failed_and_records_nothing(self):
        with self.enter():
            self.patch("RESET_READBACK_S", 0.4)
            self.fake.coord_set_alert = True         # the SYNC write is refused; RA never moves
            status, body = self.reset()
            self.assertEqual(status, 500, body)
            self.assertEqual(body["error"]["code"], "reset_failed")
            self.assertIn("did not take the position reset", body["error"]["message"])
            self.assertIsNone(self.server.app.state.get(support.adp_app.POSITION_RESET_STATE_KEY))
            self.assertAlmostEqual(self.fake.ra_h(), 11.606, places=6)

    def test_clock_gate(self):
        with self.enter():
            (self.tmp / "field" / "timesync").unlink()
            self.server.app.refresh_clock(force=True)
            status, body = self.reset()
            self.assertEqual(status, 409, body)
            self.assertEqual(body["error"]["code"], "clock_not_set")


class ReleaseFallbackTests(MountTestBase):
    def test_off_reaches_the_mount_when_the_press_link_and_the_monitor_are_both_dead(self):
        """The last resort of every press is a fresh connection, like POST /api/stop."""
        self.enter()

        class DeadLink:
            def motion_off(self):
                raise adp_indi.IndiWriteTimeout("the INDI server stopped reading")

        with mock.patch.object(self.server.app.indi, "motion_off", return_value=None):
            values = adp_mount._release(self.server.app, DeadLink())
        self.assertEqual(values, {"west": "Off", "east": "Off"})
        commands = self.fake.motion_commands()[self.motion_baseline:]
        self.assertEqual([command["values"] for command in commands],
                         [{"MOTION_WEST": "Off", "MOTION_EAST": "Off"}])


class ResetPositionPoleFlipTests(MountTestBase):
    """B29 on the E4 (2026-11-19, 5/5): a reset at Dec 90 echoes RA = LST, then the readback settles
    12 h away.  The last solve must follow the settled readback, and the reset must still succeed."""

    fake_kwargs = {"pole_flip": True, "time_lst": 5.5}
    settle_quiet_s = adp_mount.RA_SETTLE_QUIET_S

    def reset(self):
        return self.server.post_json("/api/mount/reset_position", {})

    def test_the_last_solve_follows_the_flipped_readback(self):
        with self.enter():
            app = self.server.app
            self.set_last_solve(11.606)
            hint = adp_whereami.propagated_last_solve(app, app.state.get("whereami.last_solve"))
            self.assertAlmostEqual(hint["ra_h"], 3.0, places=4)
            jumps = []
            real = adp_whereami.note_mount_ra_jump

            def spy(app, ra_before, ra_after):
                jumps.append((ra_before, ra_after))
                return real(app, ra_before, ra_after)

            with mock.patch.object(adp_whereami, "note_mount_ra_jump", spy):
                status, body = self.reset()
            self.assertEqual(status, 200, body)
            self.assertIs(body["synced"], True)
            self.assertAlmostEqual(body["ra_h"], 5.5, places=4)       # the synced RA, as before
            self.assertEqual(len(jumps), 1)
            self.assertAlmostEqual(jumps[0][0], 11.606, places=4)
            self.assertAlmostEqual(jumps[0][1], 17.5, places=4)
            self.assertAlmostEqual(self.last_solve_ra(), 17.5, places=4)
            record = app.state.get(support.adp_app.POSITION_RESET_STATE_KEY)
            self.assertAlmostEqual(record["ra_h"], 5.5, places=4)
            self.assertAlmostEqual(record["settled_ra_h"], 17.5, places=4)
            self.wait_monitor_ra(17.5)
            hint = adp_whereami.propagated_last_solve(app, app.state.get("whereami.last_solve"))
            self.assertAlmostEqual(hint["ra_h"], 3.0, places=4)       # the sky did not move

    def test_a_flip_that_hides_the_echo_is_still_an_accepted_reset(self):
        with self.enter():
            self.patch("RESET_READBACK_S", 0.6)
            self.fake.pole_flip_delay_s = 0.0
            self.set_last_solve(11.606)
            status, body = self.reset()
            self.assertEqual(status, 200, body)
            self.assertIs(body["synced"], True)
            self.assertAlmostEqual(self.last_solve_ra(), 17.5, places=4)

    def test_a_refused_reset_of_a_flipped_mount_still_fails(self):
        # it already reads LST + 12 h from the reset before: that readback proves nothing
        with self.enter():
            self.patch("RESET_READBACK_S", 0.6)
            self.fake.set_ra(17.5)
            self.wait_monitor_ra(17.5)
            self.fake.sync_refused = True
            status, body = self.reset()
            self.assertEqual(status, 500, body)
            self.assertEqual(body["error"]["code"], "reset_failed")

    def test_off_the_pole_twelve_hours_away_is_another_point(self):
        with self.enter():
            self.patch("RESET_READBACK_S", 1.0)
            self.fake.dec = 45.0
            self.fake.set_ra(3.0)
            self.wait_monitor_ra(3.0)
            self.fake.coord_set_alert = True         # the sync is not taken, no Alert on the RA

            def jump():
                support.wait_until(lambda: any(command["name"] == adp_mount.RA_PROP
                                               for command in list(self.fake.commands)),
                                   timeout=5.0, what="the coordinate write")
                self.fake.set_ra(17.5)

            thread = threading.Thread(target=jump, daemon=True)
            thread.start()
            status, body = self.reset()
            thread.join(5.0)
            self.assertEqual(status, 500, body)
            self.assertEqual(body["error"]["code"], "reset_failed")
            self.assertAlmostEqual(self.fake.ra_h(), 17.5, places=4)

    def test_a_readback_lost_after_the_confirmation_keeps_the_reset(self):
        with self.enter():
            self.set_last_solve(11.606)
            with mock.patch.object(adp_mount._MotionLink, "read_ra", lambda self: None):
                status, body = self.reset()
            self.assertEqual(status, 200, body)
            self.assertIs(body["synced"], True)
            # nothing newer was read: the last RA this link did read (the echo)
            self.assertAlmostEqual(self.last_solve_ra(), 5.5, places=4)

    def test_with_no_ra_at_all_the_last_solve_falls_back_to_lst(self):
        with self.enter():
            self.set_last_solve(11.606)
            with mock.patch.object(adp_mount._MotionLink, "read_ra", lambda self: None), \
                    mock.patch.object(adp_mount._MotionLink, "ra", lambda self: None):
                status, body = self.reset()
            self.assertEqual(status, 200, body)
            self.assertAlmostEqual(self.last_solve_ra(), 5.5, places=4)


class ResetPositionLimitTests(MountTestBase):
    """The pole-limit case: the reset clears the error and tracking comes back on (HANDOFF 11-09)."""

    fake_kwargs = {"pole_limit": True, "time_lst": 8.25}

    def test_reset_clears_the_pole_limit_and_turns_tracking_on(self):
        with self.enter():
            view = self.server.app.indi.mount_view()
            self.assertEqual(view["error"], LIMIT_ERROR)
            self.assertIs(view["tracking"], False)
            status, body = self.server.post_json("/api/mount/reset_position", {})
            self.assertEqual(status, 200, body)
            self.assertIs(body["synced"], True)
            self.assertAlmostEqual(body["ra_h"], 8.25, places=4)
            self.assertIs(body["tracking"], True)
            self.assertIsNone(body["error"])
            self.assertEqual(body["detail"], adp_mount.RESET_DETAIL)
            self.assertEqual(self.fake.error_text, "None")
            self.assertEqual(self.fake.tracking, "On")
            self.assertTrue([command for command in self.fake.tracking_commands()
                             if command["values"].get("TRACK_ON") == "On"])


class ResetPositionFallbackTests(MountTestBase):
    """No TIME_LST: LST comes from the mount site (else the stored GPS site) and the clock."""

    fake_kwargs = {"time_lst": None}

    def test_reset_computes_lst_from_the_mount_site(self):
        with self.enter():
            lon_east = (-75.72) % 360.0
            expected = support.adp_app.lst_from_clock(time.time(), lon_east)
            status, body = self.server.post_json("/api/mount/reset_position", {})
            self.assertEqual(status, 200, body)
            self.assertAlmostEqual(body["ra_h"], expected, delta=2.0 / 60.0)
            self.assertAlmostEqual(self.fake.ra_h(), body["ra_h"], places=4)

    def test_without_time_lst_or_site_it_is_503_time_unavailable(self):
        with self.enter():
            self.fake.site = {"LAT": "45.42", "LONG": "", "ELEV": ""}
            status, body = self.server.post_json("/api/mount/reset_position", {})
            self.assertEqual(status, 503, body)
            self.assertEqual(body["error"]["code"], "time_unavailable")
            self.assertEqual(self.fake.coord_set_commands(), [])


class MountLateDefinitionsTests(MountTestBase):
    """Review 2026-11-18 F2: the E4 defines GEOGRAPHIC_COORD and OnStep Status after the motion
    vector (measured order); the tracking/reset link must read them, not an empty table."""

    fake_kwargs = {"time_lst": None, "late_defs_s": 0.3}

    def test_reset_reads_the_site_that_arrives_after_the_motion_vector(self):
        with self.enter():
            status, body = self.server.post_json("/api/mount/reset_position", {})
            self.assertEqual(status, 200, body)
            expected = support.adp_app.lst_from_clock(time.time(), (-75.72) % 360.0)
            self.assertAlmostEqual(body["ra_h"], expected, delta=2.0 / 60.0)

    def test_reset_puts_on_coord_set_back_to_track(self):
        # the sync needs SYNC On; Ekos and KStars expect the TRACK mode afterwards (the failed
        # reset of 2026-11-19 left SYNC On)
        with self.enter():
            status, body = self.server.post_json("/api/mount/reset_position", {})
            self.assertEqual(status, 200, body)
            commands = [command["values"] for command in self.fake.coord_set_commands()]
            self.assertEqual(commands[0], {"TRACK": "Off", "SLEW": "Off", "SYNC": "On"})
            self.assertEqual(commands[-1], {"TRACK": "On", "SLEW": "Off", "SYNC": "Off"})
            self.assertEqual(self.fake.coord_set, {"TRACK": "On", "SLEW": "Off", "SYNC": "Off"})


class MountLateDefinitionsLimitTests(MountTestBase):
    """F2: with OnStep Status arriving late, a refused On still passes the limit error through."""

    fake_kwargs = {"pole_limit": True, "late_defs_s": 0.3}

    def test_refused_on_passes_the_late_limit_error_through(self):
        with self.enter():
            support.wait_until(lambda: self.server.app.indi.mount_view()["error"] is not None,
                               timeout=5.0, what="the fault")
            status, body = self.server.post_json("/api/mount/tracking", {"on": True})
            self.assertEqual(status, 200, body)
            self.assertIs(body["tracking"], False)
            self.assertEqual(body["error"], LIMIT_ERROR)
            self.assertIn("Reset mount position", body["detail"])


class ResetPositionRefusedTests(MountTestBase):
    """2026-11-19 on the E4 (5/5): OnStep refused the reset's sync with its own reason in a separate
    message, then the generic "Synchronization failed."; the answer must carry the reason and say
    what to do in the field."""

    fake_kwargs = {"sync_refused": True}

    def test_the_refusal_names_onstep_reason_and_the_recovery(self):
        with self.enter():
            status, body = self.server.post_json("/api/mount/reset_position", {})
            self.assertEqual(status, 500, body)
            self.assertEqual(body["error"]["code"], "reset_failed")
            message = body["error"]["message"]
            self.assertIn("Outside limits", message)
            self.assertIn("power-cycle the E4", message)
            self.assertIsNone(self.server.app.state.get(support.adp_app.POSITION_RESET_STATE_KEY))
            self.assertEqual(self.fake.coord_set, {"TRACK": "On", "SLEW": "Off", "SYNC": "Off"})


class ResetPositionSiteFallbackTests(MountTestBase):
    """F2: no TIME_LST and no site on the mount: the app's own night site (the default included)."""

    fake_kwargs = {"time_lst": None}

    def test_reset_falls_back_to_the_app_site(self):
        with self.enter():
            self.fake.site = {"LAT": "45.42", "LONG": "", "ELEV": ""}
            self.server.app.status_provider(
                "site", lambda: {"source": "default", "lat": 45.394, "lon": -75.715})
            status, body = self.server.post_json("/api/mount/reset_position", {})
            self.assertEqual(status, 200, body)
            expected = support.adp_app.lst_from_clock(time.time(), (-75.715) % 360.0)
            self.assertAlmostEqual(body["ra_h"], expected, delta=2.0 / 60.0)


if __name__ == "__main__":
    unittest.main()
