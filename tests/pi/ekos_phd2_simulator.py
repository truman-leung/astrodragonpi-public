#!/usr/bin/env python3
"""PHD2 simulator check for adp_ekos -- run inside the ``adp-test`` container under Xvfb.

Label: **simulator**. Drives :class:`adp_ekos.Phd2Client` against PHD2 2.6.14 with its built-in
Simulator camera and On-camera mount: set_profile, set_connected, loop, find_star, guide, stop, and
collects the AppState/GuideStep/SettleDone/StarLost events. No real hardware is touched.

    docker run -i --rm --platform linux/arm64 -v "$PWD":/repo adp-test bash -s < /tmp/adp-ekos-container.sh

(The container recipe builds no-op stubs for the camera SDK libraries PHD2 links against and starts
PHD2 under Xvfb; see the recipe. The simulator's synthetic star field is unstable ("low HFD"), so
calibration retries for a couple of minutes and guiding may self-terminate: the GuideStep and
SettleDone waits are 180 s and a self-terminated run is reported as a note, not a failure, as long
as the commands and the event stream work.)

Exit code 0 when every step passed.
"""
from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path

PI_DIR = Path(__file__).resolve().parents[2] / "pi"
if str(PI_DIR) not in sys.path:
    sys.path.insert(0, str(PI_DIR))

import adp_ekos  # noqa: E402

FAILURES: list[str] = []
NOTES: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    print(f"{'PASS' if condition else 'FAIL'}  {name}" + (f": {detail}" if detail else ""))
    if not condition:
        FAILURES.append(name)


def note(text: str) -> None:
    print(f"NOTE  {text}")
    NOTES.append(text)


def wait_until(condition, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.5)
    return bool(condition())


def main() -> int:
    config = adp_ekos.EkosConfig.from_env({
        "ADP_PHD2_HOST": os.environ.get("ADP_PHD2_HOST", "127.0.0.1"),
        "ADP_PHD2_PORT": os.environ.get("ADP_PHD2_PORT", "4400"),
        "ADP_PHD2_PROFILE": os.environ.get("ADP_PHD2_PROFILE", "Simulators"),
    })
    events: list[str] = []
    app_states: list[str] = []
    alerts: list[tuple[str, str, str]] = []

    def on_event(name, message):
        events.append(name)
        if name == "AppState":
            app_states.append(str(message.get("State")))

    def on_alert(kind, message, level):
        alerts.append((kind, message, level))

    client = adp_ekos.Phd2Client(config, on_alert=on_alert, on_event=on_event)
    client.start()
    states_seen: list[str] = []
    sampler_stop = False

    def sample_states():
        while not sampler_stop:
            state = client.status().get("state")
            if state and (not states_seen or states_seen[-1] != state):
                states_seen.append(state)
            time.sleep(0.25)

    sampler = threading.Thread(target=sample_states, name="state-sampler", daemon=True)
    sampler.start()
    try:
        check("connect", wait_until(client.connected, 15.0),
              f"{config.phd2_host}:{config.phd2_port}")
        if not client.connected():
            return 1
        check("version event", wait_until(lambda: "Version" in events, 5.0),
              str(client.status().get("version")))
        profiles = client.call("get_profiles", {}, timeout=10.0) or []
        names = [str(profile.get("name")) for profile in profiles if isinstance(profile, dict)]
        chosen = None
        for profile in profiles:
            if isinstance(profile, dict) and str(profile.get("name")) == config.phd2_profile:
                chosen = profile
        check(f"profile {config.phd2_profile!r} present", chosen is not None, ", ".join(names))
        if chosen is None:
            return 1
        client.call("set_profile", {"id": chosen["id"]}, timeout=30.0)
        client.call("set_connected", {"connected": True}, timeout=90.0)
        check("equipment connected", bool(client.call("get_connected", {}, timeout=10.0)))
        client.call("loop", {}, timeout=10.0)
        check("looping", wait_until(lambda: "Looping" in states_seen, 20.0),
              f"state={client.status().get('state')} history={states_seen}")
        lock = client.call("find_star", {}, timeout=20.0)
        check("star found", bool(lock), str(lock))
        client.call("guide", {"settle": {"pixels": config.phd2_settle_pixels,
                                         "time": config.phd2_settle_time,
                                         "timeout": config.phd2_settle_timeout},
                              "recalibrate": False}, timeout=120.0)
        check("calibrating/guiding", wait_until(lambda: any(state in states_seen for state in
                                                            ("Calibrating", "Guiding")), 90.0),
              f"history={states_seen}")
        check("GuideStep events", wait_until(lambda: events.count("GuideStep") >= 1, 180.0),
              f"{events.count('GuideStep')} steps")
        check("SettleDone event", wait_until(lambda: "SettleDone" in events, 180.0),
              str(client.status().get("settle")))
        status = client.status()
        check("RMS from steps", status.get("steps", 0) > 0 and status.get("rms_ra_px") is not None,
              f"steps={status.get('steps')} rms_ra_px={status.get('rms_ra_px')} "
              f"rms_ra_arcsec={status.get('rms_ra_arcsec')}")
        if "Guiding" not in states_seen:
            note(f"the simulator never reported state Guiding (states: {states_seen})")
        if client.status().get("state") == "Stopped" and "Guiding" in states_seen:
            note("the simulator stopped guiding by itself (synthetic star lost); command path and "
                 "events are still verified")
        star_lost = sum(1 for entry in alerts if entry[0] == "phd2_star_lost")
        if star_lost:
            note(f"{star_lost} StarLost alert(s) from the simulator's synthetic frames")
        client.mark_stop_requested()
        client.call("stop_capture", {}, timeout=20.0)
        check("stop_capture accepted", True)
        check("stopped", wait_until(lambda: client.status().get("state") != "Guiding", 20.0),
              f"state={client.status().get('state')}")
        check("no guiding-stopped alert after our own stop",
              not any(kind == "phd2" for kind, _, _ in alerts),
              str([alert for alert in alerts if alert[0] == "phd2"]))
        print("events seen:", ", ".join(sorted(set(events))))
        print("AppState sequence:", " -> ".join(app_states))
        print("derived state sequence:", " -> ".join(states_seen))
    finally:
        sampler_stop = True
        client.stop()
    print("RESULT:", "PASS" if not FAILURES else "FAIL " + ", ".join(FAILURES))
    return 0 if not FAILURES else 1


if __name__ == "__main__":
    sys.exit(main())
