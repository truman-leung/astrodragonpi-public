"""Travel estimate: CLOCK_BOOTTIME basis, 71 min, moves, alerts, and the F6 prompt/auto-stop."""
from __future__ import annotations

import json
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from tests.pi import support


class FakeBootClock:
    def __init__(self, value: float = 1000.0):
        self.value = value

    def __call__(self) -> float:
        return self.value

    def advance(self, seconds: float) -> None:
        self.value += seconds


class TravelTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.store = support.adp_app.StateStore(self.tmp / "state.json")
        self.clock = FakeBootClock()
        self.alerts = []
        self.travel = support.adp_app.Travel(self.store, self.clock)
        self.alert = lambda kind, message, level="warn": self.alerts.append((kind, message, level))

    def tearDown(self):
        self._tmp.cleanup()

    def test_not_started_is_unknown(self):
        # never reset: the position is unknown, so nothing pretends 71 min are left
        status = self.travel.status()
        self.assertIsNone(status["reset_at"])
        self.assertIsNone(status["elapsed_min"])
        self.assertIsNone(status["left_min"])
        self.assertIsNone(status["position_deg"])
        self.assertIn("START", status["reason"])
        self.assertIs(status["estimate"], True)

    def test_nudge_before_reset_does_not_start_the_timer(self):
        # bench B11: a nudge before "Platform is at START" must not start the 71-min timer or
        # leave a record behind that would let travel_60/travel_5 fire later
        status = self.travel.add_move(1.0, "nudge west")
        self.assertIsNone(status["reset_at"])
        self.assertIsNone(status["elapsed_min"])
        self.assertIsNone(status["left_min"])
        self.assertIsNone(status["position_deg"])
        self.assertIn("START", status["reason"])
        self.assertIsNone(self.store.get(support.adp_app.TRAVEL_STATE_KEY))
        self.clock.advance(4000)                       # past 60 min since the ignored nudge
        self.travel.check_alerts(self.alert)
        self.assertEqual(self.alerts, [])
        self.assertIsNone(self.store.get(support.adp_app.TRAVEL_STATE_KEY))
        self.assertIsNone(self.travel.status()["left_min"])

    def test_reset_and_sidereal_drift(self):
        status = self.travel.reset()
        self.assertIsNotNone(status["reset_at"])
        self.assertEqual(status["elapsed_min"], 0.0)
        self.assertEqual(status["left_min"], 71.0)
        self.assertEqual(status["position_deg"], 0.0)
        self.clock.advance(600)
        status = self.travel.status()
        self.assertEqual(status["elapsed_min"], 10.0)
        self.assertAlmostEqual(status["position_deg"], 2.51, places=2)
        self.assertEqual(status["left_min"], 61.0)

    def test_moves_add_to_the_estimate(self):
        self.travel.reset()
        self.clock.advance(600)
        status = self.travel.add_move(2.0, "nudge east")
        self.assertAlmostEqual(status["position_deg"], 4.51, places=2)
        self.assertEqual(status["left_min"], 53.0)
        status = self.travel.add_move(-1.0, "nudge west")
        self.assertAlmostEqual(status["position_deg"], 3.51, places=2)
        status = self.travel.add_move(-100.0, "absurd")
        self.assertEqual(status["position_deg"], 0.0)

    def test_wall_clock_jump_does_not_shift_the_estimate(self):
        self.travel.reset()
        self.clock.advance(600)
        before = self.travel.status()
        with mock.patch("time.time", return_value=time.time() + 7200):
            status = self.travel.status()
        self.assertEqual(status, before)
        self.assertEqual(status["elapsed_min"], 10.0)

    def test_position_clamped_at_the_end(self):
        self.travel.reset()
        self.clock.advance(10 * 3600)
        status = self.travel.status()
        self.assertEqual(status["left_min"], 0.0)
        self.assertEqual(status["position_deg"], 17.8)

    def test_alerts_at_60_min_and_5_min_left_once(self):
        self.travel.reset()
        self.clock.advance(3500)
        self.travel.check_alerts(self.alert)
        self.assertEqual(self.alerts, [])
        self.clock.advance(100)
        self.travel.check_alerts(self.alert)
        self.assertEqual([item[0] for item in self.alerts], ["travel_60"])
        self.travel.check_alerts(self.alert)
        self.assertEqual(len(self.alerts), 1)
        self.clock.advance(360)                     # 66 min elapsed, ~5 min left
        status = self.travel.status()
        self.assertEqual(status["left_min"], 5.0)
        self.travel.check_alerts(self.alert)
        self.assertEqual([item[0] for item in self.alerts], ["travel_60", "travel_5"])
        self.assertEqual(self.alerts[-1][2], "error")
        self.travel.check_alerts(self.alert)
        self.assertEqual(len(self.alerts), 2)

    def test_reset_clears_the_warning_flags(self):
        self.travel.reset()
        self.clock.advance(3600)
        self.travel.check_alerts(self.alert)
        self.assertEqual(len(self.alerts), 1)
        self.travel.reset()
        self.travel.check_alerts(self.alert)
        self.assertEqual(len(self.alerts), 1)
        self.clock.advance(3600)
        self.travel.check_alerts(self.alert)
        self.assertEqual([item[0] for item in self.alerts], ["travel_60", "travel_60"])

    def test_state_survives_a_restart(self):
        self.travel.reset()
        self.clock.advance(120)
        restarted = support.adp_app.Travel(
            support.adp_app.StateStore(self.tmp / "state.json"), self.clock)
        status = restarted.status()
        self.assertEqual(status["elapsed_min"], 2.0)


class FakeBootId:
    def __init__(self, value: str = "boot-a"):
        self.value = value

    def __call__(self) -> str:
        return self.value


class TravelRebootTests(unittest.TestCase):
    """B/Core: the reset record carries the boot id; a reboot makes the position unknown."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.store = support.adp_app.StateStore(self.tmp / "state.json")
        self.clock = FakeBootClock()
        self.boot = FakeBootId()
        self.travel = support.adp_app.Travel(self.store, self.clock, boot_id=self.boot)
        self.alerts = []
        self.alert = lambda kind, message, level="warn": self.alerts.append((kind, message, level))

    def tearDown(self):
        self._tmp.cleanup()

    def test_status_is_unknown_until_the_next_reset(self):
        self.travel.reset()
        self.clock.advance(600)
        self.assertEqual(self.travel.status()["elapsed_min"], 10.0)
        self.boot.value = "boot-b"
        status = self.travel.status()
        self.assertIsNone(status["reset_at"])
        self.assertIsNone(status["left_min"])
        self.assertIsNone(status["elapsed_min"])
        self.assertIsNone(status["position_deg"])
        self.assertTrue(status["reason"])
        self.assertIs(status["estimate"], True)
        # moves cannot be placed relative to the old START: the estimate stays unknown
        status = self.travel.add_move(6.0, "slew west")
        self.assertIsNone(status["position_deg"])
        record = self.store.get(support.adp_app.TRAVEL_STATE_KEY)
        self.assertEqual(record["moves_deg"], 0.0)
        # a reset under the new boot restores the estimate
        status = self.travel.reset()
        self.assertIsNotNone(status["reset_at"])
        self.assertEqual(status["elapsed_min"], 0.0)
        self.assertEqual(status["left_min"], 71.0)
        self.assertIsNone(status["reason"])

    def test_reboot_clears_the_warn_flags_and_silences_alerts(self):
        self.travel.reset()
        self.clock.advance(3600)
        self.travel.check_alerts(self.alert)
        self.assertEqual([item[0] for item in self.alerts], ["travel_60"])
        self.boot.value = "boot-b"
        self.travel.check_alerts(self.alert)
        self.assertEqual(len(self.alerts), 1)          # no alert from an unknown position
        record = self.store.get(support.adp_app.TRAVEL_STATE_KEY)
        self.assertFalse(record["warned_60"])
        self.assertFalse(record["warned_5"])

    def test_a_record_without_a_boot_id_is_not_trusted(self):
        self.store.set(support.adp_app.TRAVEL_STATE_KEY,
                       {"reset_boottime_s": 1000.0, "reset_at": "2026-11-08T04:00:00Z",
                        "moves_deg": 0.0, "warned_60": False, "warned_5": False})
        status = self.travel.status()
        self.assertIsNone(status["reset_at"])
        self.assertIsNone(status["left_min"])
        self.assertTrue(status["reason"])


class TravelStatusEndpointTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        support.clock_marker(self.tmp / "field")
        self.server = support.Server(self.tmp)

    def tearDown(self):
        self.server.app.close()
        self._tmp.cleanup()

    def test_status_reports_unknown_after_a_reboot(self):
        with self.server:
            app = self.server.app
            status, body = self.server.post_json("/api/travel/reset", {"confirm": True})
            self.assertEqual(status, 200, body)
            self.assertIsNone(body["reason"])
            app.config.boot_id = "another-boot"
            support.clock_marker(self.tmp / "field", boot_id="another-boot")
            app.refresh_clock(force=True)
            status, body = self.server.get_json("/api/status")
            self.assertEqual(status, 200)
            travel = body["travel"]
            self.assertIsNone(travel["reset_at"])
            self.assertIsNone(travel["left_min"])
            self.assertIn("reboot", travel["reason"])
            status, body = self.server.post_json("/api/travel/reset", {"confirm": True})
            self.assertEqual(status, 200, body)
            self.assertIsNone(body["reason"])
            self.assertEqual(body["left_min"], 71.0)


class TravelPromptTests(unittest.TestCase):
    """F6: the prompt opens at 5 min left only with activity; the deadline auto-stops once."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.store = support.adp_app.StateStore(self.tmp / "state.json")
        self.clock = FakeBootClock()
        self.alerts = []
        self.alert = lambda kind, message, level="warn": self.alerts.append((kind, message, level))
        self.calls = []
        self.active = True               # what the activity probe reports (it may lag)
        self.running = True              # whether a sequence really runs (the hook's own view)

        def stop():
            # idempotent, as the hook contract requires: "stopped" only while something runs
            results = []
            for name, stopped in (("sequence", self.running), ("guiding", False)):
                self.calls.append(name)
                results.append({"name": name, "stopped": stopped,
                                "detail": "stopped" if stopped else "nothing running"})
            self.running = False
            return results

        self.travel = support.adp_app.Travel(
            self.store, self.clock, activity=lambda: self.active, stop=stop)

    def tearDown(self):
        self._tmp.cleanup()

    def open_prompt(self):
        self.travel.reset()
        self.clock.advance(66 * 60 + 30)
        self.travel.check_alerts(self.alert)
        return self.travel.status()["prompt"]

    def test_prompt_opens_with_activity_at_five_minutes(self):
        prompt = self.open_prompt()
        self.assertIsNotNone(prompt)
        self.assertIs(prompt["answered"], False)
        self.assertGreater(prompt["deadline"], self.clock.value)
        self.assertEqual([item[0] for item in self.alerts], ["travel_60", "travel_5"])
        self.assertEqual(self.calls, [])

    def test_no_activity_means_the_plain_alert_only(self):
        self.active = False
        self.assertIsNone(self.open_prompt())
        self.assertEqual([item[0] for item in self.alerts], ["travel_60", "travel_5"])
        self.clock.advance(10 * 60)
        self.travel.check_alerts(self.alert)
        self.assertEqual(self.calls, [])
        self.assertEqual([item[0] for item in self.alerts], ["travel_60", "travel_5"])

    def test_no_answer_auto_stops_both_hooks_once(self):
        self.open_prompt()
        self.clock.advance(5 * 60 + 10)
        self.travel.check_alerts(self.alert)
        self.assertEqual(self.calls, ["sequence", "guiding"])       # registration order, once
        status = self.travel.status()
        self.assertIs(status["prompt"]["auto_stopped"], True)
        self.assertIsNotNone(status["auto_stopped_at"])
        self.assertEqual([item["name"] for item in status["auto_stopped"]],
                         ["sequence", "guiding"])
        ends = [item for item in self.alerts if item[0] == "travel_end"]
        self.assertEqual(len(ends), 1)
        self.assertEqual(ends[0][2], "error")
        first = self.travel.status()["auto_stopped_at"]
        self.clock.advance(60)              # the probe still lags: hooks re-run, nothing stopped
        self.travel.check_alerts(self.alert)
        self.assertEqual(self.calls, ["sequence", "guiding"] * 2)
        self.assertEqual(len([item for item in self.alerts if item[0] == "travel_end"]), 1)
        self.assertEqual(self.travel.status()["auto_stopped_at"], first)

    def test_continue_keeps_going_and_no_stop_happens(self):
        self.open_prompt()
        status = self.travel.continue_prompt()
        self.assertIs(status["prompt"]["answered"], True)
        self.clock.advance(10 * 60)
        self.travel.check_alerts(self.alert)
        self.assertEqual(self.calls, [])
        self.assertNotIn("travel_end", [item[0] for item in self.alerts])
        again = self.travel.continue_prompt()                        # idempotent answer
        self.assertIs(again["prompt"]["answered"], True)

    def test_prompt_survives_a_restart_and_still_fires(self):
        self.open_prompt()
        restarted = support.adp_app.Travel(
            support.adp_app.StateStore(self.tmp / "state.json"), self.clock,
            activity=lambda: self.active, stop=self.travel.stop)
        self.assertIsNotNone(restarted.status()["prompt"])
        self.clock.advance(5 * 60 + 10)
        restarted.check_alerts(self.alert)
        self.assertEqual(self.calls, ["sequence", "guiding"])
        self.assertIsNotNone(restarted.status()["auto_stopped_at"])

    def test_unknown_and_stale_travel_never_prompt_or_stop(self):
        self.clock.advance(10 * 3600)                                # never reset: unknown
        self.travel.check_alerts(self.alert)
        self.assertIsNone(self.travel.status()["prompt"])
        self.assertEqual(self.calls, [])
        self.travel.reset()
        self.clock.advance(66 * 60 + 30)
        self.travel.boot_id = FakeBootId("another-boot")             # a reboot: stale record
        self.travel.check_alerts(self.alert)
        self.assertIsNone(self.travel.status()["prompt"])
        self.assertEqual(self.calls, [])
        self.assertNotIn("travel_end", [item[0] for item in self.alerts])

    def test_start_reset_clears_the_prompt_and_auto_stop(self):
        self.open_prompt()
        self.clock.advance(5 * 60 + 10)
        self.travel.check_alerts(self.alert)
        self.assertIsNotNone(self.travel.status()["auto_stopped_at"])
        self.travel.reset()
        status = self.travel.status()
        self.assertIsNone(status["prompt"])
        self.assertIsNone(status["auto_stopped_at"])
        self.assertEqual(status["auto_stopped"], [])

    def test_continue_without_a_prompt_is_409(self):
        with self.assertRaises(support.adp_app.ApiError) as caught:
            self.travel.continue_prompt()
        self.assertEqual(caught.exception.status, 409)
        self.assertEqual(caught.exception.code, "no_prompt")

    # --- N1: the prompt and the stop must arm late too
    def _ends(self):
        return [item for item in self.alerts if item[0] == "travel_end"]

    def test_activity_that_starts_inside_the_last_five_minutes_is_asked_and_stopped(self):
        # review N1: nothing runs at the 5-minute tick; the sequence starts a minute later
        self.active = False
        self.assertIsNone(self.open_prompt())                        # 4.5 min left, plain alert
        self.active = True
        self.clock.advance(60)
        self.travel.check_alerts(self.alert)
        prompt = self.travel.status()["prompt"]
        self.assertIsNotNone(prompt)
        self.assertIs(prompt["answered"], False)
        left_s = self.travel.status()["left_min"] * 60.0
        self.assertAlmostEqual(prompt["deadline"], self.clock.value + left_s, delta=1.0)
        self.assertEqual(self.calls, [])
        self.assertEqual([item[0] for item in self.alerts], ["travel_60", "travel_5"])  # once
        self.clock.advance(10 * 60)
        self.travel.check_alerts(self.alert)
        self.assertEqual(self.calls, ["sequence", "guiding"])
        self.assertEqual(len(self._ends()), 1)
        self.assertIs(self.travel.status()["prompt"]["auto_stopped"], True)

    def test_activity_that_starts_after_the_end_is_stopped_at_once(self):
        self.active = False
        self.open_prompt()
        self.clock.advance(15 * 60)                                  # long past the end, idle
        self.travel.check_alerts(self.alert)
        self.assertIsNone(self.travel.status()["prompt"])
        self.assertEqual(self.calls, [])
        self.active = True
        self.travel.check_alerts(self.alert)                         # one check: ask and stop
        self.assertEqual(self.calls, ["sequence", "guiding"])
        status = self.travel.status()
        self.assertIs(status["prompt"]["auto_stopped"], True)
        self.assertLessEqual(status["prompt"]["deadline"], self.clock.value)
        self.assertIsNotNone(status["auto_stopped_at"])
        self.assertEqual(len(self._ends()), 1)

    def test_keep_going_is_not_asked_again_when_activity_restarts(self):
        self.open_prompt()
        self.travel.continue_prompt()
        opened_at = self.travel.status()["prompt"]["opened_at"]
        for active in (False, True, False, True):
            self.active = active
            self.clock.advance(4 * 60)
            self.travel.check_alerts(self.alert)
        status = self.travel.status()
        self.assertIs(status["prompt"]["answered"], True)
        self.assertEqual(status["prompt"]["opened_at"], opened_at)
        self.assertNotIn("auto_stopped", status["prompt"])
        self.assertEqual(self.calls, [])
        self.assertEqual(self._ends(), [])

    def test_activity_that_restarts_after_the_auto_stop_is_stopped_again(self):
        self.open_prompt()
        self.clock.advance(5 * 60 + 10)
        self.travel.check_alerts(self.alert)                         # the auto-stop
        self.assertEqual(self.calls, ["sequence", "guiding"])
        first_at = self.travel.status()["auto_stopped_at"]
        self.clock.advance(5)                         # the probe lags: hooks re-run, stay quiet
        self.travel.check_alerts(self.alert)
        self.assertEqual(self.calls, ["sequence", "guiding"] * 2)
        self.assertEqual(len(self._ends()), 1)
        self.active = False                                          # the stop took effect
        self.clock.advance(5)
        self.travel.check_alerts(self.alert)
        self.assertEqual(len(self._ends()), 1)
        self.active = self.running = True                            # the user starts it again
        self.clock.advance(60)
        self.travel.check_alerts(self.alert)
        self.assertEqual(self.calls, ["sequence", "guiding"] * 3)    # stopped again, at once
        ends = self._ends()
        self.assertEqual(len(ends), 2)
        self.assertIn("Stopped again at end of travel", ends[1][1])
        self.assertEqual(ends[1][2], "error")
        status = self.travel.status()
        self.assertEqual(status["prompt"]["stops"], 2)
        self.assertIsNotNone(first_at)
        self.clock.advance(5)                                 # lagging again: no third alert
        self.travel.check_alerts(self.alert)
        self.assertEqual(self.calls, ["sequence", "guiding"] * 4)
        self.assertEqual(len(self._ends()), 2)
        self.assertEqual(self.travel.status()["prompt"]["stops"], 2)

    def test_a_run_restarted_before_any_idle_check_is_stopped_again(self):
        # The gap: the user restarts the sequence before a status tick ever sees the probe idle.
        self.open_prompt()
        self.clock.advance(5 * 60 + 10)
        self.travel.check_alerts(self.alert)                         # the auto-stop
        self.assertEqual(len(self._ends()), 1)
        self.running = True                    # restarted at once; the probe never read idle
        self.clock.advance(2)
        self.travel.check_alerts(self.alert)
        self.assertFalse(self.running, "the restarted run must be stopped")
        ends = self._ends()
        self.assertEqual(len(ends), 2)
        self.assertIn("Stopped again at end of travel", ends[1][1])
        self.assertEqual(self.travel.status()["prompt"]["stops"], 2)

    def test_nudges_that_use_the_travel_up_stop_before_the_deadline(self):
        prompt = self.open_prompt()                                  # 4.5 min left
        self.assertGreater(prompt["deadline"], self.clock.value + 60)
        self.travel.add_move(2.0, "nudge west")                      # past the end of travel
        self.assertEqual(self.travel.status()["left_min"], 0.0)
        self.clock.advance(1)                                        # long before the deadline
        self.travel.check_alerts(self.alert)
        self.assertEqual(self.calls, ["sequence", "guiding"])
        self.assertIs(self.travel.status()["prompt"]["auto_stopped"], True)
        self.assertEqual(len(self._ends()), 1)

    def test_a_restart_after_the_platform_was_moved_back_gets_a_new_prompt(self):
        self.open_prompt()
        self.clock.advance(5 * 60 + 10)
        self.travel.check_alerts(self.alert)                         # the auto-stop
        self.active = False
        self.travel.check_alerts(self.alert)
        self.travel.add_move(-0.75, "nudge east")                    # about 3 min of travel back
        left = self.travel.status()["left_min"]
        self.assertTrue(0 < left < 5, left)
        self.active = True
        self.travel.check_alerts(self.alert)
        prompt = self.travel.status()["prompt"]
        self.assertNotIn("auto_stopped", prompt)                     # asked again, not stopped
        self.assertIs(prompt["answered"], False)
        self.assertGreater(prompt["deadline"], self.clock.value)
        self.assertEqual(self.calls, ["sequence", "guiding"])
        self.running = True
        self.clock.advance(5 * 60)
        self.travel.check_alerts(self.alert)
        self.assertEqual(self.calls, ["sequence", "guiding"] * 2)
        self.assertEqual(len(self._ends()), 2)

    def test_late_arming_never_happens_from_a_stale_record_and_reset_clears_it(self):
        self.active = False
        self.open_prompt()
        self.travel.boot_id = FakeBootId("another-boot")             # a reboot: stale record
        self.active = True
        self.clock.advance(10 * 60)
        self.travel.check_alerts(self.alert)
        self.assertIsNone(self.travel.status()["prompt"])
        self.assertEqual(self.calls, [])
        self.travel.reset()                                          # START under the new boot
        self.travel.check_alerts(self.alert)                         # 71 min left: nothing to ask
        self.assertIsNone(self.travel.status()["prompt"])
        self.assertEqual(self.calls, [])


class TravelPromptAppTests(unittest.TestCase):
    """F6 through the App's shared contract: registration order, status event, idempotence."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.clock = FakeBootClock()
        self.app = support.adp_app.App(support.base_config(self.tmp), boottime_fn=self.clock)
        self.calls = []
        self.app.add_travel_activity_probe("sequence", lambda: True)    # a probe that lags
        self.app.add_travel_stop_hook("sequence", self._hook("sequence", True))
        self.app.add_travel_stop_hook("guiding", self._hook("guiding", False))

    def _hook(self, name, stopped):
        running = {"value": stopped}

        def hook():   # idempotent, as the contract requires
            self.calls.append(name)
            was = running["value"]
            running["value"] = False
            return {"stopped": was, "detail": "stopped" if was else "nothing running"}
        return hook

    def tearDown(self):
        self.app.close()
        self._tmp.cleanup()

    def _kinds(self):
        return [item["kind"] for item in self.app.alerts.recent()]

    def test_hooks_run_in_registration_order_once(self):
        self.app.travel.reset()
        self.clock.advance(66 * 60 + 30)
        self.app.travel.check_alerts(self.app.alert)
        self.assertIsNotNone(self.app.travel.status()["prompt"])
        self.clock.advance(5 * 60 + 10)
        self.app.travel.check_alerts(self.app.alert)
        self.assertEqual(self.calls, ["sequence", "guiding"])
        status = self.app.travel.status()
        self.assertIs(status["prompt"]["auto_stopped"], True)
        self.assertEqual([item["name"] for item in status["auto_stopped"]],
                         ["sequence", "guiding"])
        self.assertIn("travel_end", self._kinds())
        self.app.travel.check_alerts(self.app.alert)      # hooks re-run, nothing stopped: quiet
        self.assertEqual(self.calls, ["sequence", "guiding"] * 2)
        self.assertEqual(self._kinds().count("travel_end"), 1)

    def test_status_event_carries_the_prompt(self):
        sub = self.app.events.subscribe()
        self.app.travel.reset()
        self.clock.advance(66 * 60 + 30)
        self.app.travel.check_alerts(self.app.alert)
        seen = None
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            entry = sub.get(0.5)
            if entry is None:
                break
            if entry.get("event") != "status":
                continue
            data = json.loads(entry["data"])
            if data.get("travel", {}).get("prompt"):
                seen = data["travel"]
                break
        self.assertIsNotNone(seen, "the prompt must be published as a status event")
        self.assertIs(seen["prompt"]["answered"], False)

    def test_continue_is_idempotent_and_blocks_the_stop(self):
        self.app.travel.reset()
        self.clock.advance(66 * 60 + 30)
        self.app.travel.check_alerts(self.app.alert)
        first = self.app.travel.continue_prompt()
        second = self.app.travel.continue_prompt()
        self.assertIs(first["prompt"]["answered"], True)
        self.assertIs(second["prompt"]["answered"], True)
        self.clock.advance(10 * 60)
        self.app.travel.check_alerts(self.app.alert)
        self.assertEqual(self.calls, [])
        self.assertNotIn("travel_end", self._kinds())


class TravelContinueEndpointTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        support.clock_marker(self.tmp / "field")
        self.server = support.Server(self.tmp)

    def tearDown(self):
        self.server.app.close()
        self._tmp.cleanup()

    def test_continue_without_a_prompt_is_409(self):
        with self.server:
            status, body = self.server.post_json("/api/travel/continue", {"confirm": True})
            self.assertEqual(status, 409)
            self.assertEqual(body["error"]["code"], "no_prompt")

    def test_continue_requires_confirm(self):
        with self.server:
            status, body = self.server.post_json("/api/travel/continue", {})
            self.assertEqual(status, 400)
            self.assertEqual(body["error"]["code"], "confirm_required")

    def test_continue_records_the_answer(self):
        with self.server:
            app = self.server.app
            app.add_travel_activity_probe("sequence", lambda: True)
            app.travel.clock = FakeBootClock()
            app.travel.reset()
            app.travel.clock.advance(66 * 60 + 30)
            app.travel.check_alerts(app.alert)
            self.assertIsNotNone(app.travel.status()["prompt"])
            status, body = self.server.post_json("/api/travel/continue", {"confirm": True})
            self.assertEqual(status, 200)
            self.assertIs(body["prompt"]["answered"], True)
            status, again = self.server.post_json("/api/travel/continue", {"confirm": True})
            self.assertEqual(status, 200)
            self.assertIs(again["prompt"]["answered"], True)


class MountBasisTests(unittest.TestCase):
    """Night-start 3.2: travel from the mount's hour angle when readable, else the clock estimate."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.store = support.adp_app.StateStore(self.tmp / "state.json")
        self.clock = FakeBootClock()
        self.ha = {"value": 5.0}
        self.travel = support.adp_app.Travel(self.store, self.clock, ha=lambda: self.ha["value"])

    def tearDown(self):
        self._tmp.cleanup()

    def record(self) -> dict:
        return self.store.get(support.adp_app.TRAVEL_STATE_KEY)

    def test_reset_records_the_ha_and_the_basis_is_mount(self):
        status = self.travel.reset()
        self.assertEqual(status["basis"], "mount")
        self.assertEqual(status["position_deg"], 0.0)
        self.assertEqual(status["left_min"], 71.0)
        self.assertEqual(self.record()["ha_at_reset"], 5.0)

    def test_mount_basis_reads_ha_not_the_clock(self):
        self.travel.reset()
        self.clock.advance(600)                    # 10 min of wall clock
        self.assertEqual(self.travel.status()["position_deg"], 0.0)   # HA unchanged: no travel
        self.clock.advance(1800)                   # then 30 min of tracking (F1: an HA change
        self.ha["value"] += 0.5                    # must be physically possible): +0.5 h = 7.5 deg
        status = self.travel.status()
        self.assertEqual(status["basis"], "mount")
        self.assertEqual(status["elapsed_min"], 40.0)
        self.assertAlmostEqual(status["position_deg"], 7.5, places=2)
        self.assertAlmostEqual(status["left_min"], (17.8 - 7.5) * 60.0 / 15.041, places=1)

    def test_mount_basis_ignores_added_moves(self):
        # the platform's HA already carries the nudge; adding the reported move would double it
        self.travel.reset()
        self.travel.add_move(5.0, "nudge")
        self.assertEqual(self.travel.status()["position_deg"], 0.0)

    def test_ha_wrap_is_handled(self):
        self.ha["value"] = 23.5
        self.travel.reset()
        self.clock.advance(3600)                   # an hour of tracking (F1: physically possible)
        self.ha["value"] = 0.5                     # +1 h across the 24 h wrap
        self.assertAlmostEqual(self.travel.status()["position_deg"], 15.0, places=2)

    def test_no_ha_at_reset_keeps_the_clock_basis(self):
        self.ha["value"] = None
        status = self.travel.reset()
        self.assertEqual(status["basis"], "time")
        self.assertIsNone(self.record()["ha_at_reset"])
        self.ha["value"] = 6.0                     # HA readable later: still not the reset's HA
        self.clock.advance(600)
        status = self.travel.status()
        self.assertEqual(status["basis"], "time")
        self.assertAlmostEqual(status["position_deg"], 2.51, places=2)

    def test_ha_lost_mid_run_falls_back_to_the_clock(self):
        self.travel.reset()
        self.clock.advance(600)
        self.ha["value"] = None
        status = self.travel.status()
        self.assertEqual(status["basis"], "time")
        self.assertAlmostEqual(status["position_deg"], 2.51, places=2)

    def test_ha_reader_failure_is_not_fatal(self):
        def boom():
            raise RuntimeError("no INDI")
        self.travel.ha = boom
        self.assertEqual(self.travel.reset()["basis"], "time")
        self.assertEqual(self.travel.status()["basis"], "time")

    def test_mount_basis_drives_the_five_minute_warning(self):
        # 10 min on the wall clock, but the HA has moved 16.65 deg: 4.6 min left
        self.travel.reset()
        self.clock.advance(600)
        self.ha["value"] += 16.65 / 15.0
        self.travel.add_move(16.65, "nudges")      # the motion is the app's own (F1 guard)
        alerts = []
        self.travel.check_alerts(lambda kind, message, level="warn": alerts.append((kind, level)))
        self.assertEqual([item[0] for item in alerts], ["travel_5"])

    def test_mount_basis_reaching_the_end_auto_stops(self):
        alerts, calls = [], []
        travel = support.adp_app.Travel(
            self.store, self.clock, ha=lambda: self.ha["value"],
            activity=lambda: True,
            stop=lambda: calls.append("stop") or [
                {"name": "sequence", "stopped": True, "detail": "stopped"}])
        travel.reset()
        self.ha["value"] += (support.adp_app.TRAVEL_LIMIT_DEG + 0.1) / 15.0   # past END
        travel.add_move(support.adp_app.TRAVEL_LIMIT_DEG + 0.1, "nudges")  # the app's own (F1)
        travel.check_alerts(lambda kind, message, level="warn": alerts.append((kind, level)))
        self.assertEqual(calls, ["stop"])
        self.assertEqual([item[0] for item in alerts], ["travel_5", "travel_end"])
        self.assertIs(travel.status()["prompt"]["auto_stopped"], True)

    def test_reset_boottime_accessor_and_stale(self):
        self.assertIsNone(self.travel.reset_boottime())
        self.travel.reset()
        self.assertEqual(self.travel.reset_boottime(), self.clock.value)
        record = self.record()
        record["boot_id"] = "another-boot"
        self.store.set(support.adp_app.TRAVEL_STATE_KEY, record)
        self.assertIsNone(self.travel.reset_boottime())


class MountBasisDiscontinuityTests(unittest.TestCase):
    """Review 2026-11-18 F1: a Sync, a Reset mount position, a site change or an E4 power cycle moves
    the RA readback without moving the platform. The HA basis must keep the position across it."""

    SIDEREAL_H_S = 15.041 / 3600.0 / 15.0          # hours of HA per second of tracking

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.store = support.adp_app.StateStore(self.tmp / "state.json")
        self.clock = FakeBootClock()
        self.ha = {"value": 0.0}
        self.moving = {"value": False}
        self.travel = support.adp_app.Travel(self.store, self.clock, ha=lambda: self.ha["value"],
                                             moving=lambda: self.moving["value"])

    def tearDown(self):
        self._tmp.cleanup()

    def track(self, seconds: float) -> None:
        self.clock.advance(seconds)
        self.ha["value"] = (self.ha["value"] + seconds * self.SIDEREAL_H_S) % 24.0

    def test_sync_to_an_east_target_keeps_the_position(self):
        # the night-start order: START reset, 10 min, then Sync Ekos to a target at HA -3 h
        self.travel.reset()
        self.track(600)
        before = self.travel.status()["position_deg"]
        self.assertAlmostEqual(before, 2.51, places=2)
        self.ha["value"] = (self.ha["value"] - 3.0) % 24.0          # the sync: RA readback +3 h
        status = self.travel.status()
        self.assertEqual(status["basis"], "mount")
        self.assertAlmostEqual(status["position_deg"], before, places=2)
        self.track(3600)                                             # an hour of tracking later
        self.assertAlmostEqual(self.travel.status()["position_deg"], before + 15.041, places=1)
        self.track(600)                                              # 71 min: the travel is used up
        alerts = []
        self.travel.check_alerts(lambda kind, message, level="warn": alerts.append(kind))
        self.assertIn("travel_5", alerts)
        self.assertEqual(self.travel.status()["left_min"], 0.0)

    def test_sync_to_a_west_target_does_not_use_up_the_travel(self):
        self.travel.reset()
        self.track(600)
        self.ha["value"] = (self.ha["value"] + 2.0) % 24.0           # RA readback -2 h
        status = self.travel.status()
        self.assertAlmostEqual(status["position_deg"], 2.51, places=2)
        self.assertAlmostEqual(status["left_min"], 61.0, places=1)
        alerts = []
        self.travel.check_alerts(lambda kind, message, level="warn": alerts.append(kind))
        self.assertEqual(alerts, [])

    def test_the_rebase_survives_a_restart(self):
        self.travel.reset()
        self.track(600)
        self.travel.status()
        self.ha["value"] = (self.ha["value"] + 4.0) % 24.0
        self.travel.check_alerts(lambda *args, **kwargs: None)        # the tick persists it
        record = self.store.get(support.adp_app.TRAVEL_STATE_KEY)
        self.assertEqual(record["rebases"][-1]["reason"], "ha_jump")
        again = support.adp_app.Travel(self.store, self.clock, ha=lambda: self.ha["value"])
        self.assertAlmostEqual(again.status()["position_deg"], 2.51, places=2)

    def test_tracking_off_and_normal_tracking_are_not_jumps(self):
        self.travel.reset()
        self.track(300)
        self.clock.advance(300)                                      # tracking off: HA stands still
        self.travel.status()
        self.track(300)
        status = self.travel.status()
        self.assertAlmostEqual(status["position_deg"], 2.51, places=2)
        self.assertNotIn("rebases", self.store.get(support.adp_app.TRAVEL_STATE_KEY))

    def test_a_press_is_platform_motion_not_a_jump(self):
        # a W/E press moves the platform much faster than sidereal: it must count
        self.travel.reset()
        self.track(60)
        self.travel.status()
        self.moving["value"] = True
        self.ha["value"] += 1.0 / 15.0                               # 1 deg west during the press
        self.travel.status()
        self.moving["value"] = False
        self.clock.advance(2)
        status = self.travel.status()
        self.assertAlmostEqual(status["position_deg"], 0.25 + 1.0, places=1)

    def test_an_app_move_since_the_last_sample_is_platform_motion(self):
        self.travel.reset()
        self.track(60)
        self.travel.status()
        self.clock.advance(5)
        self.ha["value"] += 2.0 / 15.0                               # a slew cycle's 2 deg
        self.travel.add_move(2.0, "slew cycle 1")
        self.assertAlmostEqual(self.travel.status()["position_deg"], 2.25, places=1)

    def test_power_cycled_e4_comes_back_without_losing_the_position(self):
        # unreachable for 5 min (HA unreadable), back at its power-on attitude (HA -6 h)
        self.travel.reset()
        self.track(600)
        self.travel.status()
        self.ha["value"] = None
        self.clock.advance(300)
        self.assertEqual(self.travel.status()["basis"], "time")
        self.ha["value"] = 18.0
        status = self.travel.status()
        self.assertEqual(status["basis"], "mount")
        # conservative: the gap counts as tracking (the platform may have run)
        self.assertAlmostEqual(status["position_deg"], 2.51 + 1.25, places=1)

    def test_sample_before_an_action_gives_a_baseline(self):
        # adp_whereami/adp_mount call sample() right before a sync/reset, so a jump is caught
        # even when no status read happened since the START reset
        self.travel.reset()
        # the app restarted since the reset: a fresh Travel has no sample of its own yet
        travel = support.adp_app.Travel(self.store, self.clock, ha=lambda: self.ha["value"])
        self.track(600)
        travel.sample()
        self.ha["value"] = (self.ha["value"] + 5.0) % 24.0
        self.assertAlmostEqual(travel.status()["position_deg"], 2.51, places=2)

    def test_reset_starts_afresh_after_a_rebase(self):
        self.travel.reset()
        self.track(600)
        self.travel.status()
        self.ha["value"] = (self.ha["value"] + 3.0) % 24.0
        self.travel.status()
        status = self.travel.reset()
        self.assertEqual(status["position_deg"], 0.0)
        self.track(60)
        self.assertAlmostEqual(self.travel.status()["position_deg"], 0.25, places=2)


class LstFromClockTests(unittest.TestCase):
    """``adp_app.lst_from_clock``: the LST the E4's driver does not publish (measured 11-18)."""

    def test_gmst_at_2000_01_01T12_00Z(self):
        self.assertAlmostEqual(support.adp_app.lst_from_clock(946728000.0, 0.0), 18.697374558,
                               places=9)

    def test_east_positive_longitude_shifts_the_lst(self):
        # the balcony site: -75.715 deg east = -5.0477 h of sidereal time
        self.assertAlmostEqual(support.adp_app.lst_from_clock(946728000.0, -75.715),
                               13.649707891, places=6)

    def test_matches_the_lst_the_e4_was_synced_to(self):
        # measured on the rig 2026-11-18: the reset synced RA to the mount's LST 12.13 h at
        # 13:20 UTC -- what the computed LST gives for the balcony longitude
        self.assertAlmostEqual(support.adp_app.lst_from_clock(1795008000.0, -75.715), 12.13,
                               delta=0.02)

    def test_advances_at_the_sidereal_rate(self):
        start = support.adp_app.lst_from_clock(1795008000.0, 0.0)
        day = support.adp_app.lst_from_clock(1795008000.0 + 86400.0, 0.0)
        self.assertAlmostEqual((day - start) % 24.0, 0.0657098, places=6)   # 24.0657 h per day

    def test_any_longitude_lands_within_the_day(self):
        for lon in (-180.0, -75.715, 0.0, 45.394, 179.9):
            lst = support.adp_app.lst_from_clock(946728000.0, lon)
            self.assertTrue(0.0 <= lst < 24.0, (lon, lst))


class ComputedLstTravelTests(unittest.TestCase):
    """The E4's case (measured 2026-11-18): the driver publishes no ``TIME_LST``, so the mount's
    hour angle runs on the LST computed from the UTC clock and ``status.site``'s longitude."""

    LON = -75.715                     # balcony default (a GPS site overrides it, same path)
    T0 = 1795008000.0                 # 2026-11-18T13:20Z: the measured reset
    LST0 = 12.125749         # adp_app.lst_from_clock(T0, LON)

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.clock = FakeBootClock()
        self.wall = {"t": self.T0}
        self.app = support.adp_app.App(support.base_config(self.tmp), boottime_fn=self.clock)
        self.device = self.app.config.mount_device
        self.props = {}
        self.set_ra(self.LST0)

    def tearDown(self):
        self.app.close()
        self._tmp.cleanup()

    def wall_clock(self):
        """Patch the app's UTC clock (``time.time``) to ``self.wall``, advanced by ``advance``."""
        return mock.patch("time.time", side_effect=lambda: self.wall["t"])

    def advance(self, seconds: float) -> None:
        """The boottime estimate and the UTC clock move together, as they do on the Pi."""
        self.clock.advance(seconds)
        self.wall["t"] += seconds

    def sample(self) -> None:
        """One monitor sample of ``self.props`` (the monitor thread itself is not running)."""
        self.app.indi._apply(types.SimpleNamespace(props=self.props))

    def set_ra(self, ra: float) -> None:
        self.props[(self.device, "EQUATORIAL_EOD_COORD")] = {
            "state": "Ok", "values": {"RA": f"{ra:.6f}", "DEC": "90"}}
        self.sample()

    def set_lst(self, lst: float | None) -> None:
        """Publish (or drop, ``None``) the driver's ``TIME_LST``."""
        if lst is None:
            self.props.pop((self.device, "TIME_LST"), None)
        else:
            self.props[(self.device, "TIME_LST")] = {"values": {"LST": f"{lst:.6f}"}}
        self.sample()

    def use_site(self) -> None:
        self.app.status_provider("site", lambda: {"lon": self.LON})

    def sidereal_h(self, seconds: float) -> float:
        """How much the LST moves in ``seconds``: what a tracking-off RA readback drifts."""
        return ((support.adp_app.lst_from_clock(self.T0 + seconds, 0.0)
                 - support.adp_app.lst_from_clock(self.T0, 0.0)) % 24.0)

    def record(self) -> dict:
        return self.app.state.get(support.adp_app.TRAVEL_STATE_KEY)

    def test_without_time_lst_tracking_grows_at_the_sidereal_rate(self):
        # the mount tracks: RA stands still while the site's LST runs, so the platform moves
        self.use_site()
        with self.wall_clock():
            status = self.app.travel.reset()
            self.assertEqual(status["basis"], "mount")
            self.assertEqual(status["lst_source"], "computed")
            self.assertEqual(status["position_deg"], 0.0)
            self.assertEqual(status["left_min"], 71.0)
            self.assertIsNotNone(self.record()["ha_at_reset"])
            # RA is exactly the site's LST at T0: the computed hour angle starts at 0
            self.assertAlmostEqual(self.app._mount_ha(), 0.0, places=3)
            self.advance(600)
            status = self.app.travel.status()
        self.assertEqual(status["basis"], "mount")
        self.assertEqual(status["lst_source"], "computed")
        self.assertEqual(status["elapsed_min"], 10.0)
        self.assertAlmostEqual(status["position_deg"], 10.0 * 60.0 * 15.041 / 3600.0, places=2)
        self.assertEqual(status["left_min"], 61.0)

    def test_tracking_off_uses_no_travel(self):
        # tracking off: the RA readback drifts with the sky at the sidereal rate, the hour angle
        # stands still and so does the platform (spec 3.2)
        self.use_site()
        with self.wall_clock():
            self.app.travel.reset()
            self.advance(600)
            self.set_ra(self.LST0 + self.sidereal_h(600.0))
            status = self.app.travel.status()
        self.assertEqual(status["basis"], "mount")
        self.assertEqual(status["elapsed_min"], 10.0)
        self.assertAlmostEqual(status["position_deg"], 0.0, places=3)
        self.assertEqual(status["left_min"], 71.0)

    def test_time_lst_wins_when_the_driver_publishes_it(self):
        # a fixed driver LST (here below the RA, so the HA wraps) with a tracking mount shows no
        # travel; the computed LST would show 2.5 deg after 10 min, so this tells the two apart
        self.use_site()
        self.set_lst(5.0)
        with self.wall_clock():
            status = self.app.travel.reset()
            self.assertEqual(status["basis"], "mount")
            self.assertEqual(status["lst_source"], "driver")
            self.advance(600)
            status = self.app.travel.status()
            ha = self.app._mount_ha()
        self.assertEqual(status["lst_source"], "driver")
        self.assertAlmostEqual(status["position_deg"], 0.0, places=3)
        self.assertAlmostEqual(ha, (5.0 - self.LST0) % 24.0, places=4)
        self.assertTrue(0.0 <= ha < 24.0, ha)

    def test_without_a_site_the_clock_estimate_stays(self):
        # no status.site (adp_gps not loaded): no longitude, no computed LST, so basis "time"
        self.set_lst(None)
        with self.wall_clock():
            status = self.app.travel.reset()
            self.assertEqual(status["basis"], "time")
            self.assertIsNone(status["lst_source"])
            self.assertIsNone(self.record()["ha_at_reset"])
            self.advance(600)
            status = self.app.travel.status()
        self.assertEqual(status["basis"], "time")
        self.assertIsNone(status["lst_source"])
        self.assertAlmostEqual(status["position_deg"], 2.51, places=2)


if __name__ == "__main__":
    unittest.main()
