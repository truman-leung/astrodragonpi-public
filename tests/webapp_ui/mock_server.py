#!/usr/bin/env python3
"""Development API for the ADP field app; serves pi/app and deterministic §5 responses."""
from __future__ import annotations

import argparse
import base64
import json
import mimetypes
import os
import threading
import time
import uuid
from collections import deque
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

APP_ROOT = Path(__file__).resolve().parents[2] / "pi" / "app"

JOB_TERMINAL_STATES = {"succeeded", "failed", "refused", "cancelled"}
MOUNT_DETAIL_NO_STATE = "the mount is connected but not reporting its state yet"   # adp_app.MOUNT_DETAIL_NO_STATE
# adp_app.USB_DEAD_DETAIL / USB_DEAD_ALERT / USB_DEAD_RECONNECT / USB_DEAD_RESTART (H12)
USB_DEAD_DETAIL = "every USB device is gone (the Pi's USB controller stopped): reboot the Pi"
USB_DEAD_ALERT = ("Every USB device has dropped off the Pi: the cameras, the mount and the SSD are "
                  "gone. The Pi's USB controller has stopped and only a reboot brings it back "
                  "(Restart KStars cannot). Tap Shut down (pull the power if the Pi does not switch "
                  "off), check that the USB hub has its own power, then power on and start again.")
USB_DEAD_RECONNECT = ("every USB device is gone (the Pi's USB controller stopped): Reconnect mount "
                      "cannot reach the E4; reboot the Pi")
USB_DEAD_RESTART = ("every USB device is gone (the Pi's USB controller stopped): Restart KStars "
                    "cannot bring the cameras and the mount back; reboot the Pi")
# A valid little 64x36 "star field" JPEG for /api/preview/frame, so the preview panel renders a
# real image in the screenshots (the live-view frame stays a 4-byte stub).
PREVIEW_JPEG = base64.b64decode(
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDABIMDRANCxIQDhAUExIVGywdGxgYGzYnKSAsQDlEQz85Pj1HUGZXR0th"
    "TT0+WXlaYWltcnNyRVV9hnxvhWZwcm7/wAALCAAkAEABAREA/8QAGgAAAgMBAQAAAAAAAAAAAAAAAAMBBAYCBf/E"
    "ACkQAAICAQMDAwMFAAAAAAAAAAECAAMRBAUxEiGBIkFxYbHwBiNRkaH/2gAIAQEAAD8Ay236NtfrqtMrBC5PqPsA"
    "Mn7Ru77a216sUNYLAVDhgMduOPBlGEYaLVpW5qnFTHAcqekn58GLhCSjMjhkYqynIIOCDOrbbLrC9rs7nlmOSfM0"
    "2i/T+gu2VbXs/csTrN/V2r+mM4wODn68e2WnrajfbL9mTbzQowqqbOrkLx2/nsP9nkyUVncKilmY4AAySZ3fRZpr"
    "npuQpYhwVPtFwjBfatLUra4qY5KBj0k/HgRcJe2jbW3TVmhbBWApcsRntxx5EVuGjbQa63TMwcoR6h7gjI+8ruzO"
    "5Z2LMxySTkkyI7S0pfaVsvSgBWbqfOCQOO358ntExzNpzpK1WtxqAxLuW9JXtgY/POeykUu4UYyTgZIA/s8R1qXb"
    "frHQWdNtTFeup/sREuzO5Z2LMxySTkkyIQhCEIQn/9k=")
# The X-Frame-Sky-*/X-Frame-Saturated-Pct headers of /api/preview/frame (None = no statistics,
# like an older worker; the UI then shows "—").
DEFAULT_PREVIEW_STATS = {"sky_adu": 21120.0, "sky_pct": 32.23, "saturated_pct": 0.02}
PREVIEW_STATS_BY_SCENARIO = {
    "preview": dict(DEFAULT_PREVIEW_STATS),
    "preview-bright": {"sky_adu": 34730.0, "sky_pct": 53.0, "saturated_pct": 0.4},
    "preview-saturated": {"sky_adu": 21120.0, "sky_pct": 32.23, "saturated_pct": 1.5},
    "preview-nostats": None,
}
HOLD_WINDOW_S = 120.0     # arm window (adp_mount.ARM_WINDOW_S)
HOLD_HEARTBEAT_S = 1.0    # the refresh cadence the client is expected to use
HOLD_TIMEOUT_S = 1.6      # no refresh for this long -> MOTION Off
HOLD_CAP_S = 9.0          # hard cap on one press (OnStep cuts at 10 s)
# Simulated INDI link open of the first press: an "off" arriving during it cancels the press.
HOLD_OPEN_S = max(0.0, int(os.environ.get("ADP_MOCK_HOLD_OPEN_MS", "150")) / 1000.0)
# /api/ekos/start and /api/phd2/start wait this long before answering (the real server waits on the
# PHD2 port). Small by default so screenshots/tests stay fast; the e2e sets it large to see the wait.
START_DELAY_S = max(0.0, int(os.environ.get("ADP_MOCK_START_MS", "50")) / 1000.0)
# The fake Pi sits in one fixed zone, so every stamp the UI shows can be asserted against a known
# offset instead of whatever zone the test host happens to run in.
MOCK_TZ = {"name": "AEDT", "offset_s": 39600}
# GPS and the observing site (frozen contract): /api/status gains status.gps and status.site, and
# /api/gps is the same block read fresh. The detail strings are the server's own words.
GPS_DEFAULT = {"state": "3d", "lat": 46.12, "lon": -74.9, "height_m": 250.0,
               "satellites_used": 7, "satellites_seen": 12, "age_s": 2.0,
               "detail": "GPS 3D fix (7 satellites used)"}
GPS_BY_STATE = {
    "absent": {"state": "absent", "lat": None, "lon": None, "height_m": None,
               "satellites_used": None, "satellites_seen": None, "age_s": None,
               "detail": "gpsd is not answering on 127.0.0.1:2947"},
    "no_fix": {"state": "no_fix", "lat": None, "lon": None, "height_m": None,
               "satellites_used": None, "satellites_seen": 3, "age_s": None,
               "detail": "No GPS fix yet (3 satellites seen): needs open sky"},
    "2d": {"state": "2d", "lat": 44.1, "lon": -74.9, "height_m": None,
           "satellites_used": 5, "satellites_seen": 9, "age_s": 4.0,
           "detail": "GPS 2D fix (5 satellites used): needs open sky for a 3D fix"},
    "3d": dict(GPS_DEFAULT),
}
SITE_DEFAULT = {"source": "default", "auto": False, "lat": 45.394, "lon": -75.715,
                "height_m": 100.0, "set_at": None}
# Seconds since the fake boot: alerts older than this (or with a CLOCK_BOOTTIME past it) are
# "earlier" — written before the clock was set, or under a previous boot.
MOCK_UPTIME_S = 3600.0


def utc_iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def utc_now() -> str:
    return utc_iso(time.time())


# The real worker's decision (liveview._stream_plan): the colour overview keeps single exposures
# until the binned mosaic is known to be GRBG; every other view streams.
COLOUR_OVERVIEW_NOTE = ("the colour overview uses single exposures until the binned mosaic "
                        "is known to be GRBG")


def liveview_plan(body: dict) -> tuple[str, str | None]:
    """The (capture, stream_note) the real worker would report for a start/settings body."""
    if body.get("roi") is None and body.get("color") is True:
        return "exposure", COLOUR_OVERVIEW_NOTE
    return "stream", None


WHERE_RESULT = {
    "ra_h": 18.8694,
    "dec_deg": 33.1667,
    "rotation_deg": 81.6,
    "scale_arcsec_px": 0.50,
    "solve_s": 2.4,
    "hint_source": "target M57",
    "attempts": [{"source": "target M57", "radius_deg": 10, "solved": True, "solve_s": 2.4}],
    "frame": "north-3__000001__22-41-10__data.fits",
    "frame_source": "dragon-capture burst 6",
    "solved_at": utc_now(),
    "nearest": [
        {"name": "M57 Ring Nebula", "type": "planetary nebula", "mag": 8.8, "sep_deg": 0.25},
        {"name": "Sheliak (β Lyr)", "type": "star", "mag": 3.5, "sep_deg": 0.4},
        {"name": "Vega", "type": "star", "mag": 0.0, "sep_deg": 6.3},
    ],
    "target_offset": {"name": "M57", "d_ra_deg": -0.21, "d_dec_deg": -0.14, "sep_deg": 0.25, "cost_min": 0.8},
}

# A real 1x1 JPEG (160 B): the app only shows a frame whose body is larger than 4 bytes, so the
# live-view image element appears in the e2e exactly as it does with a real worker frame.
FRAME_JPEG = base64.b64decode(
    "/9j/4AAQSkZJRgABAQEAYABgAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0aHBwgJC4nICIs"
    "IxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/wAALCAABAAEBAREA/8QAFAABAAAAAAAAAAAAAAAAAAAACf/EABQQAQAAAAAA"
    "AAAAAAAAAAAAAAD/2gAIAQEAAD8AKp//2Q==")

PREFLIGHT = {
    "checks": [
        {"status": "PASS", "check": "clock", "detail": "Pi clock synchronized"},
        {"status": "WARN", "check": "power", "detail": "0x80000 heat, CPU 74.2 °C — add a heatsink", "fix": "See README.md §11: fit the heatsink and keep ventilation clear."},
        {"status": "WARN", "check": "hotspot", "detail": "default Wi-Fi password — change it", "fix": "Change the AstroArch hotspot WPA2 password before field use."},
        {"status": "PASS", "check": "mount", "detail": "INDI mount reachable"},
        {"status": "PASS", "check": "camera", "detail": "SV705C reachable"},
        {"status": "PASS", "check": "ssd", "detail": "450 GB free"},
    ],
    "exit_code": 0,
}


# The saved sequences of the fake ~/adp-sequences (the Darks run is longer than any travel on purpose:
# calibration frames are never checked against it).
MOCK_SEQUENCE_JOBS = [
    {"name": "M57 lights",
     "jobs": [{"target": "M57", "exposure_s": 60, "count": 50, "type": "Light"}]},
    {"name": "Planetary nebula short",
     "jobs": [{"target": "NGC 6826", "exposure_s": 20, "count": 120, "type": "Light"}]},
    {"name": "Darks 60 s",
     "jobs": [{"target": None, "exposure_s": 60, "count": 90, "type": "Dark"}]},
    # An .esq with two jobs (Ekos appends them): the picker row and the estimate must cover both.
    {"name": "HDR two jobs",
     "jobs": [{"target": "M42", "exposure_s": 10, "count": 150, "type": "Light"},
              {"target": "M42", "exposure_s": 60, "count": 20, "type": "Light"}]},
]


def make_job(kind: str, params: dict, state: str = "succeeded", result=None, exit_code=0, error=None) -> dict:
    now = utc_now()
    job = {
        "id": uuid.uuid4().hex[:12], "kind": kind, "params": params,
        "state": state, "exit_code": exit_code if state in {"succeeded", "failed", "refused", "cancelled"} else None,
        "started_at": now, "ended_at": now if state in {"succeeded", "failed", "refused", "cancelled"} else None,
        "output_dir": None, "result": result or {}, "waiting_for": "cycle" if state == "waiting_input" and kind == "slew" else ("marks" if state == "waiting_input" and kind == "watch" else None),
    }
    if error:                                    # the real Job.to_dict has no top-level error/refusal_line
        job["result"]["refused" if state == "refused" else "error"] = error
    return job


# The SSE payloads, in exactly the real server's shapes (tests/pi/test_sse_contract.py compares them).
def job_event(job: dict, line: str | None = None) -> dict:
    """adp_app.Job._publish: flat, without the result; ``line`` only on a console-line event."""
    data = {key: job.get(key) for key in ("id", "kind", "state", "exit_code", "waiting_for")}
    if line is not None:
        data["line"] = line
    return data


def liveview_event(state: str, **fields) -> dict:
    """adp_liveview_api's non-frame events; the frame rate and "paused" are not in them."""
    data = {"state": state, "seq": RIG.live_seq}
    if state == "started":
        data["session"] = "mock-live"
    if state in {"started", "settings"}:
        data["settings"] = {"fps_max": RIG.fps_max, "color": RIG.color == "colour"}
    if state == "stopped":
        data.update(reason="client", frames=RIG.live_seq, best_hfr_px=RIG.best_hfr_px)
    return {**data, **fields}


class MockHold:
    """One simulated MOTION press: PENDING while the fake INDI link opens, then active until its
    heartbeat deadline, the hard cap, an off (release), a disarm or STOP.

    Mirrors ``pi/adp_mount.py``: a new ``on`` press_id starts a press, the same press_id refreshes
    it, an id that already ended is refused with ``press_ended``, and any off stops the press."""

    def __init__(self, rig: "FakeRig", direction: str, press_id: str):
        self.rig = rig
        self.direction = direction
        self.press_id = press_id
        self.stop_event = threading.Event()
        self.deadline = time.monotonic() + HOLD_TIMEOUT_S
        self.cap = time.monotonic() + HOLD_CAP_S
        self.active = False
        self.finished = False
        self.thread = threading.Thread(target=self._run, name=f"mock-hold-{direction}", daemon=True)

    def begin(self) -> "MockHold":
        self.thread.start()
        return self

    def heartbeat(self) -> None:
        with self.rig.condition:
            self.deadline = time.monotonic() + HOLD_TIMEOUT_S

    def left_s(self) -> float:
        return round(max(0.0, self.cap - time.monotonic()), 1)

    def alive(self) -> bool:
        now = time.monotonic()
        return (not self.stop_event.is_set() and not self.finished and now < self.deadline
                and now < self.cap and self.rig.nudge_armed and now < self.rig.nudge_until)

    def _run(self) -> None:
        if self.stop_event.wait(HOLD_OPEN_S):          # released before the link even opened
            self._finish()
            return
        with self.rig.condition:
            if not self.alive():
                self._finish_locked()
                return
            self.active = True
            self.rig.hold_seen[self.press_id] = "active"
            self.rig.mount_motion[self.direction] = "On"
            self.rig.motion_lock = f"nudge hold {self.direction}"
            self.rig._publish("status", self.rig.status())
        while True:
            with self.rig.condition:
                if not self.alive():
                    break
            if self.stop_event.wait(0.05):
                break
        self._finish()

    def _finish(self) -> None:
        with self.rig.condition:
            self._finish_locked()

    def _finish_locked(self) -> None:
        if self.finished:
            return
        self.finished = True
        if self.active:
            self.rig.mount_motion[self.direction] = "Off"
            if all(value == "Off" for value in self.rig.mount_motion.values()):
                self.rig.motion_lock = None
        self.rig.hold_seen[self.press_id] = "ended" if self.active else "cancelled"
        if self.rig.hold is self:
            self.rig.hold = None
        self.rig._publish("status", self.rig.status())

    def stop(self) -> None:
        """Cancel/stop and wait for the press to finish.  Never call while holding rig.condition."""
        self.stop_event.set()
        thread = self.thread
        if thread is not threading.current_thread() and thread.is_alive():
            thread.join(timeout=2.0)


class FakeRig:
    def __init__(self):
        self.lock = threading.RLock()
        self.condition = threading.Condition(self.lock)
        self.event_id = 0
        self.events = deque(maxlen=600)
        self.jobs: list[dict] = []
        self.scenario = "default"
        self.clock_ok = True
        self.cpu_temp = 74.2
        self.throttled = "0x0"
        self.free_gb = 451
        self.buffer_hours = 14.0
        self.travel_reset = time.monotonic() - 19 * 60
        self.travel_left = 52.0
        self.position_deg = 4.8
        self.motion_lock = None
        self.mount_motion = {"west": "Off", "east": "Off"}
        self.nudge_armed = False
        self.nudge_until = 0.0
        self.hold: MockHold | None = None
        self.hold_seen: dict[str, str] = {}      # press_id -> pending|active|ended|cancelled
        self.mount = {"reachable": True, "ra_h": 18.8694, "dec_deg": 33.1667, "tracking": True, "motion": self.mount_motion, "slew_rate_element": 5, "pulse_ready": True, "alt_deg": 55.1, "az_deg": 193.0, "ha_h": -0.2, "park_status": "unparked"}
        self.ekos = {}
        self.phd2 = {}
        self.where_target = None
        self.preflight_ran = True
        # The night checklist's state (spec Parts 3.1-3.3): records, tracking/position state and the
        # request bodies the tests inspect. reset_devices() re-establishes them per page load.
        self.night_focus = None                  # {"best_hfr_px","at","seq"} once a frame is measured
        self.night_alignment = None              # {"pole_error_deg","advice","at"} once a cycle lands
        self.mount_connected_mono = time.monotonic() - 3600
        self.position_synced_mono = time.monotonic() - 60
        self.position_synced_at = utc_now()
        self.settle = {"state": "settled", "detail": "settled (0.6 px)", "rms_px": 0.6, "status": 0, "error": None, "at": utc_now()}
        self.sequence_bodies: list[dict] = []    # bodies POSTed to /api/ekos/sequence
        self.mount_bodies: list[dict] = []       # bodies POSTed to /api/mount/tracking|reset_position
        self.guide_bodies: list[dict] = []       # bodies POSTed to /api/phd2/guide
        self.where_bodies: list[dict] = []       # bodies POSTed to /api/whereami
        self.reset_devices()
        self.liveview = True
        self.liveview_paused = False
        self.live_seq = 184
        self.fps_max = 4
        self.live_interval_ms = 500
        self.capture = "stream"
        self.stream_note = None
        self.depth_bits = 16
        self.saturated = False
        self.best_hfr_px = 2.3
        self.where_failure = False
        self.shutdown_holders = [{"pid": 2214, "comm": "konsole"}]
        self.latest_where_job = None
        self.slew_job = None
        self.watch_job = None
        self.travel_prompt = None
        self.auto_stopped_at = None
        self.auto_stopped = []
        self.reconnect = None
        self.mount_detail = None
        self.mount_error = None                     # /api/_test/rig: the mount's own fault text (tracking stopped by itself)
        self.mount_state_missing = False            # /api/_test/rig: reachable, no tracking state yet (detail says so)
        self.stop_confirmed = True                  # /api/_test/rig: False = STOP with no read-back
        self.stop_detail = None
        self.reconnect_result = None                # /api/_test/rig: the next reconnect's answer
        self.restart_mode = "ok"                    # /api/_test/rig: ok | sequence_running | phd2_guiding | restarting | fail
        self.start_error = None                     # /api/_test/rig: the next Start Ekos fails with this
        self.restart_bodies = []                    # bodies POSTed to /api/ekos/restart
        self.usb_dead = False                       # /api/_test/rig: every USB device gone (status.usb.dead)
        self.storage_stale = False                  # /api/_test/rig: status.storage.stale (a hung SSD)
        self.preflight_stale = False
        self.boot_id = "boot-1"
        self.uptime_s = MOCK_UPTIME_S
        self.frozen_at: str | None = None       # /api/_test/clock: hold the fake Pi clock still
        self.alerts = []
        self.alert_id_seq = 0                   # like AlertHub: ids are ints and only ever go up
        self.alert_unread = 0
        self.color = "night"
        self.previews = []
        self.preview_stats = dict(DEFAULT_PREVIEW_STATS)
        self.gps = dict(GPS_DEFAULT)
        self.site = dict(SITE_DEFAULT)
        self.site_posts: list[dict] = []            # bodies POSTed to /api/site
        self.align_settings = {
            "slew": {"exposure": 1, "gain": 260, "offset": 10, "frames": 3, "interval": 15, "bursts": 0},
            "watch": {"exposure": 1, "gain": 260, "offset": 10, "frames": 3, "interval": 240, "bursts": 0},
            "align": {"exposure": 1, "gain": 260, "offset": 10, "frames": 5, "interval": 300, "bursts": 2},
        }
        self.preflight_job = make_job("preflight", {}, "succeeded", PREFLIGHT, 0)
        self.jobs.append(self.preflight_job)
        with self.condition:
            self._publish("status", self.status())

    def reset_devices(self) -> None:
        """Per-page-load device state in the real server's shapes (status.ekos.capture, status.phd2)."""
        self.cpu_temp = 74.2
        self.throttled = "0x0"
        self.free_gb = 451
        self.travel_left = 52.0
        self.mount["reachable"] = True
        self.mount["tracking"] = True
        self.ekos = {"running": True, "connected": True, "capture": {"state": "Running", "frame": 23, "of": 45, "percent": 51.0, "exposure_s": 60, "elapsed_s": 41, "remaining_s": 1340}, "sequence_last": {"name": "M57 lights", "target": "M57", "frames": 50, "frames_planned": 50, "started_at": "2026-11-10T02:00:00Z", "ended_at": "2026-11-10T03:11:00Z", "ended_state": "succeeded"}}
        self.phd2 = {"running": True, "connected": True, "state": "Guiding", "rms_ra_arcsec": 0.84, "star_snr": 34.0}
        self.where_target = {"name": "M57", "ra_h": 18.8936, "dec_deg": 33.0286}
        self.preflight_ran = True
        self.start_calls = {"phd2": 0, "ekos": 0}   # /api/*/start POSTs, per page load
        self.calls: dict[str, int] = {}             # every delayed endpoint, per page load
        self.mark_ids: set[str] = set()             # watch mark_id de-duplication
        self.last_mark: dict[str, float] = {}       # kind -> monotonic time of the last recorded mark
        self.travel_prompt = None
        self.auto_stopped_at = None
        self.auto_stopped = []
        self.reconnect = None
        self.mount_detail = None
        self.mount_error = None                     # /api/_test/rig: the mount's own fault text (tracking stopped by itself)
        self.mount_state_missing = False            # /api/_test/rig: reachable, no tracking state yet (detail says so)
        self.stop_confirmed = True                  # /api/_test/rig: False = STOP with no read-back
        self.stop_detail = None
        self.reconnect_result = None                # /api/_test/rig: the next reconnect's answer
        self.restart_mode = "ok"                    # /api/_test/rig: ok | sequence_running | phd2_guiding | restarting | fail
        self.start_error = None                     # /api/_test/rig: the next Start Ekos fails with this
        self.restart_bodies = []                    # bodies POSTed to /api/ekos/restart
        self.usb_dead = False                       # /api/_test/rig: every USB device gone (status.usb.dead)
        self.storage_stale = False                  # /api/_test/rig: status.storage.stale (a hung SSD)
        self.preflight_stale = False
        self.boot_id = "boot-1"
        self.uptime_s = MOCK_UPTIME_S
        self.frozen_at = None
        self.alerts = []
        self.alert_id_seq = 0
        self.alert_unread = 0
        self.color = "night"
        self.previews = []
        self.preview_stats = dict(DEFAULT_PREVIEW_STATS)
        self.gps = dict(GPS_DEFAULT)
        self.site = dict(SITE_DEFAULT)
        self.site_posts = []
        # Night checklist state (spec Parts 3.1-3.3), per page load like the rest of reset_devices().
        self.night_focus = None
        self.night_alignment = None
        self.mount_connected_mono = time.monotonic() - 3600
        self.position_synced_mono = time.monotonic() - 60
        self.position_synced_at = utc_now()
        self.settle = {"state": "settled", "detail": "settled (0.6 px)", "rms_px": 0.6, "status": 0, "error": None, "at": utc_now()}
        self.sequence_bodies = []
        self.mount_bodies = []
        self.guide_bodies = []
        self.where_bodies = []

    def configure(self, scenario: str, screen: str = "") -> None:
        hold, self.hold = self.hold, None
        if hold is not None:
            hold.stop()                              # a page reload drops any in-flight press
        screen_key = screen.lower().replace("_", "-")
        if scenario in ("", "auto"):
            scenario = {
                "alignrunning": "slew", "align-slew": "slew", "align": "slew",
                "alignwatch": "watch", "align-watch": "watch",
                "aligntimelapse": "timelapse", "align-timelapse": "timelapse",
                "focus": "focus", "mount": "mount", "monitor": "monitor",
                "whereami": "whereami", "endofnight": "end", "jobs": "jobs",
                "alignresult": "result", "align-result": "result",
            }.get(screen_key, "default")
        with self.condition:
            self.events.clear()
            self.scenario = scenario or "default"
            self.reset_devices()
            if self.scenario in {"nodata", "nopreflight"}:
                self.preflight_ran = False
            if self.scenario in {"nodata", "nophd2", "startfail"}:
                self.phd2 = {"running": False, "connected": False, "state": None, "rms_ra_arcsec": None, "star_snr": None}
            if self.scenario == "startfail":
                self.ekos = {"running": False, "connected": False, "capture": None}
            if self.scenario == "nodata":
                self.cpu_temp = None
                self.throttled = None
                self.free_gb = None
                self.travel_left = None
                self.mount["reachable"] = False
                self.ekos = {"running": False, "connected": False, "capture": None}
                self.where_target = None
            if self.scenario == "night":
                # Start of night (Part 1 of the spec): nothing done yet. Walking the checklist
                # through a full night is the E2E's job; each row flips when its real action lands.
                self.preflight_ran = False
                self.ekos = {"running": False, "connected": False, "capture": None}
                self.mount["reachable"] = False
                self.mount["tracking"] = False
                self.mount_detail = "INDI is not running: tap Start Ekos"
                self.phd2 = {"running": False, "connected": False, "state": None, "rms_ra_arcsec": None, "star_snr": None}
                self.where_target = None
                self.travel_left = None
                self.travel_reset = time.monotonic()
                self.position_synced_mono = None
                self.position_synced_at = None
                self.night_focus = None
                self.night_alignment = None
                self.settle = {"state": None, "detail": None, "rms_px": None, "status": None, "error": None, "at": None}
                self.liveview = False
                self.liveview_paused = False
            self.hold_seen = {}
            self.motion_lock = None
            self.mount_motion = {"west": "Off", "east": "Off"}
            self.mount["motion"] = self.mount_motion
            self.nudge_armed = self.scenario == "mount"
            self.nudge_until = time.monotonic() + 102 if self.nudge_armed else 0
            self.fps_max = 4
            self.live_interval_ms = 500
            self.capture = "stream"
            self.stream_note = None
            self.depth_bits = 16
            self.best_hfr_px = 2.3
            if self.scenario == "focusfallback":
                # the worker fell back to single exposures and said why (design decision 3)
                self.capture = "exposure"
                self.stream_note = "five malformed stream frames in a row"
                self.depth_bits = 16
                self.live_interval_ms = 1400
            self.liveview = self.scenario in {"focus", "focusfail", "focusfallback"}
            self.liveview_paused = False
            self.where_failure = self.scenario == "focusfail"
            self.jobs = [self.preflight_job]
            if self.scenario == "jobs":
                refusal = make_job("capture", {"object": "north-1"}, "refused", {}, 2,
                                   "refused: /validation/2026-11-08_slew_north-1 exists")
                refusal["log"] = "dragon-capture refused: output directory already exists\n"
                self.jobs.insert(0, refusal)
            self.slew_job = None
            self.watch_job = None
            self.latest_where_job = None
            self.shutdown_holders = [{"pid": 2214, "comm": "konsole"}] if self.scenario in {"end", "default"} else []
            if self.scenario == "slew":
                self.motion_lock = "dragon-slew · north-1"
                self.slew_job = make_job("slew", {"label": "north-1", "watch_dir": "north-1"}, "running", {"cycles": [], "last_cycle": None})
                self.slew_job["waiting_for"] = "slewing"
                self.jobs.insert(0, self.slew_job)
                threading.Timer(13, self.release_slew).start()
            elif self.scenario == "watch":
                self.watch_job = make_job("watch", {"label": "north-2", "watch_dir": "north-2", "burst": 6}, "waiting_input", {"latest_burst": 6, "next_burst_s": 110})
                self.jobs.insert(0, self.watch_job)
            elif self.scenario == "timelapse":
                self.latest_where_job = make_job("whereami", {"hint": "auto", "frame": "auto"}, "succeeded", WHERE_RESULT)
                self.jobs.insert(0, self.latest_where_job)
            elif self.scenario == "whereami":
                self.latest_where_job = make_job("whereami", {"hint": "auto", "frame": "auto"}, "succeeded", WHERE_RESULT)
                self.jobs.insert(0, self.latest_where_job)
            elif self.scenario == "result":
                cycle = {"cycle": 3, "direction": "west", "pole_error_deg": 0.82, "pole_sigma_deg": 0.05, "advice": "move", "advice_reason": None,
                         "move": {"tilt": {"deg": 0.38, "mm": 3.0, "direction": "RAISE", "text": "altitude: axis is too low by 0.38 deg: RAISE the north end by 3 mm"},
                                  "heading": {"deg": 0.73, "mm": 5.0, "direction": "EAST", "text": "azimuth: axis points 0.73 deg west of the pole: swing the north end EAST by 5 mm"}}}
                self.slew_job = make_job("slew", {"label": "north-1"}, "waiting_input", {"cycles": [cycle], "last_cycle": cycle})
                self.slew_job["waiting_for"] = "cycle"
                self.jobs.insert(0, self.slew_job)
            elif self.scenario in {"focus", "focusfail"}:
                self.phd2.update({"running": True, "state": "Guiding", "rms_ra_arcsec": 0.84})
            if self.scenario == "travel":
                self.travel_left = 3.0
                self.travel_prompt = {"opened_at": utc_now(), "deadline": time.monotonic() + 180, "deadline_at": utc_now(), "answered": False, "answered_at": None}
            if self.scenario == "autostop":
                self.travel_left = 0.0
                self.auto_stopped_at = utc_now()
                self.auto_stopped = [{"name": "sequence", "stopped": True, "detail": "M57 lights stopped"}]
            if self.scenario == "reconnect":
                self.mount["reachable"] = False
            if self.scenario == "stale":
                self.preflight_stale = True
            if self.scenario == "alerts":
                # The real alerts.ndjson that exposed the ordering bug, in the ring's own order
                # (oldest first — exactly what the real /api/alerts hands back). Ids and CLOCK_BOOTTIME
                # values are the Pi's own: 32/33/36 are this (fresh) boot, whose clock was never set,
                # 29-31 and 34/35 are earlier boots (the stale power-on date and a boot the phone had
                # synced). Sorting on the stamp puts 36 below 35; mono_s is the only true order.
                # Stamps are built relative to the fake's clock (same bands as the Pi's) so a run
                # repeats; /api/_test/clock can freeze it.
                now = time.time()
                self.uptime_s = 44.0                    # this boot is 44 s old: alerts still say September
                stale = now - 3 * 86400                 # the power-on date the RTC-less Pi wakes with
                unset = now - 62 * 86400                # never set at all
                synced = now - 20 * 60                  # a previous boot the phone had synced
                self.alerts = [
                    {"id": 29, "at": utc_iso(stale - 2435.4), "mono_s": 57.4, "kind": "travel",
                     "message": "travel: 60 min elapsed", "level": "warn"},
                    {"id": 30, "at": utc_iso(stale - 2020.0), "mono_s": 472.8, "kind": "storage",
                     "message": "buffer: 1.2 h left on the SD card", "level": "warn"},
                    {"id": 31, "at": utc_iso(stale), "mono_s": 2492.8, "kind": "phd2",
                     "message": "PHD2: star lost, guiding resumed", "level": "warn"},
                    {"id": 32, "at": utc_iso(unset), "mono_s": 28.0, "kind": "clock",
                     "message": "clock not set: Tonight → Set Pi clock", "level": "warn"},
                    {"id": 33, "at": utc_iso(unset + 15.2), "mono_s": 43.2, "kind": "travel_end",
                     "message": "travel_end: stopped M57 lights", "level": "error"},
                    {"id": 34, "at": utc_iso(synced), "mono_s": 4906.0, "kind": "temperature",
                     "message": "Pi is hot: 78.4 °C", "level": "warn"},
                    {"id": 35, "at": utc_iso(synced + 8.3), "mono_s": 4914.3, "kind": "throttle",
                     "message": "new throttle flags: soft limit active", "level": "warn"},
                    {"id": 36, "at": utc_iso(unset - 0.5), "mono_s": 27.5, "kind": "phd2",
                     "message": "PHD2: guiding stopped", "level": "warn"},
                ]
                self.alert_id_seq = max(a["id"] for a in self.alerts)
                self.alert_unread = len(self.alerts)
            if self.scenario == "image":
                self.ekos = {"running": True, "connected": True, "capture": None, "sequence_last": {"name": "M57 lights", "target": "M57", "frames": 50, "frames_planned": 50, "started_at": "2026-11-10T02:00:00Z", "ended_at": "2026-11-10T03:11:00Z", "ended_state": "succeeded"}}
            if self.scenario in PREVIEW_STATS_BY_SCENARIO:
                # the exposure-number cases: one frame, different X-Frame-Sky-* headers
                # ("preview-nostats" sends none, like an older worker)
                self.previews = [{"name": "frame1.fit", "path": "/mock/captures/frame1.fit", "object": "M57", "exposure": 60, "gain": 260, "date_obs": "2026-11-10T03:11:00Z", "frame_type": "LIGHT", "size": 123456, "mtime": 1762560000}]
                self.preview_stats = PREVIEW_STATS_BY_SCENARIO[self.scenario]
            self._publish("status", self.status())
            if self.scenario == "monitor":
                self.publish_alert({"kind": "temperature", "message": "Pi is hot: 78.4 °C"})
                self.publish_alert({"kind": "travel", "message": "Travel: 60 min since reset"})
                self.publish_alert({"kind": "phd2", "message": "PHD2: star lost, guiding resumed"})

    def release_slew(self) -> None:
        with self.lock:
            if self.scenario != "slew" or not self.motion_lock:
                return
            self.motion_lock = None
            self.mount_motion.update({"west": "Off", "east": "Off"})
            self.slew_job["state"] = "waiting_input"
            self.slew_job["waiting_for"] = "cycle"
            self._publish("job", job_event(self.slew_job))
            self._publish("status", self.status())

    def _publish(self, event: str, data: dict) -> None:
        self.event_id += 1
        self.events.append((self.event_id, event, json.dumps(data, separators=(",", ":"))))
        self.condition.notify_all()

    def publish(self, event: str, data: dict) -> None:
        with self.condition:
            self._publish(event, data)

    def publish_alert(self, data: dict) -> dict:
        """AlertHub.raise_alert's record: id, kind, message, level, at, mono_s and nothing else."""
        with self.lock:
            self.alert_id_seq += 1                  # ints, like AlertHub's own counter
            item = {"id": self.alert_id_seq, "level": "warn", "at": self.now(), "mono_s": self.uptime_s, **data}
            # Append, not prepend: the ring's order is what AlertHub.recent() returns (oldest first).
            self.alerts.append(item)
            self.alerts = self.alerts[-50:]
            self.alert_unread += 1
        self.publish("alert", item)
        return item

    def now(self) -> str:
        """The fake Pi's clock: frozen by /api/_test/clock, else the host's real UTC time."""
        return self.frozen_at or utc_now()

    def nudge_status(self) -> dict:
        """Same shape as adp_mount._nudge_status: armed / left_s / window_s / holding."""
        hold = self.hold
        return {"armed": self.nudge_armed and time.monotonic() < self.nudge_until,
                "left_s": round(max(0.0, self.nudge_until - time.monotonic()), 1),
                "window_s": HOLD_WINDOW_S,
                "holding": hold.direction if hold is not None and hold.active else None}

    def set_gps(self, state: str) -> None:
        """Put the fake gpsd in a state; detail and satellites stay consistent with it."""
        self.gps = dict(GPS_BY_STATE.get(state, GPS_BY_STATE["3d"]))

    def set_site(self, source: str) -> None:
        """Store the current 3D fix ("gps"), the auto-adopted one ("auto"), or the balcony default."""
        if source in ("gps", "auto"):
            self.site = {"source": "gps", "auto": source == "auto", "lat": GPS_DEFAULT["lat"],
                         "lon": GPS_DEFAULT["lon"], "height_m": GPS_DEFAULT["height_m"],
                         "set_at": self.now()}
        else:
            self.site = dict(SITE_DEFAULT)

    def remember_press(self, press_id: str, state: str) -> None:
        """Bounded memory of press ids, so a late heartbeat after the press ended gets press_ended."""
        self.hold_seen[press_id] = state
        while len(self.hold_seen) > 32:
            self.hold_seen.pop(next(iter(self.hold_seen)))

    def press_ended(self, press_id: str) -> bool:
        return self.hold_seen.get(press_id) in {"ended", "cancelled"}

    def guiding(self) -> bool:
        """adp_app.PHD2_GUIDING_STATES: the PHD2 states every mount refusal counts as guiding."""
        return str((self.phd2 or {}).get("state") or "").lower() in {"guiding", "calibrating", "lostlock"}

    def slew_cycle_active(self) -> bool:
        """Same test as adp_align.slew_cycle_active: any active slew job (adp_mount refuses then)."""
        return any(job["kind"] == "slew" and job["state"] not in JOB_TERMINAL_STATES for job in self.jobs)

    def travel_left_now(self):
        """The current travel estimate in minutes, None while the timer is not reset (adp_app)."""
        if self.travel_left is None:
            return None
        elapsed = max(0, (time.monotonic() - self.travel_reset) / 60)
        return max(0, self.travel_left - max(0, elapsed - 19))

    def position_status(self) -> dict:
        """status.mount.position (spec 3.2): the sync counts only since the mount connected and the
        last travel reset; a newer reset makes an existing sync stale (attention)."""
        if self.position_synced_mono is None:
            when = time.strftime("%H:%M", time.localtime(time.time() - (time.monotonic() - self.mount_connected_mono)))
            return {"synced": False, "synced_at": None, "reason": f"not synced since the mount connected at {when}"}
        if self.position_synced_mono < self.mount_connected_mono:
            return {"synced": False, "synced_at": None,
                    "reason": "the mount reconnected after the last sync: sync Ekos again"}
        if self.position_synced_mono < self.travel_reset:
            return {"synced": False, "synced_at": self.position_synced_at,
                    "reason": "the platform was rewound after the last sync: sync Ekos again"}
        return {"synced": True, "synced_at": self.position_synced_at, "reason": "synced since the mount connected"}

    def settle_view(self) -> dict:
        """status.phd2.settle in NightServer's shape (raw record + derived detail)."""
        settle = self.settle or {}
        state = settle.get("state")
        detail = settle.get("detail")
        if detail is None and state == "settled":
            detail = f"settled ({settle['rms_px']:.2f} px)" if settle.get("rms_px") is not None else "settled"
        if detail is None and state == "settling":
            detail = "settling…"
        if detail is None and state == "failed":
            detail = f"settle failed: {settle.get('error') or 'PHD2 did not report a reason'}"
        return {"state": state, "detail": detail, "rms_px": settle.get("rms_px"),
                "status": settle.get("status"), "error": settle.get("error"), "at": settle.get("at")}

    def note_focus(self, seq: int) -> None:
        """A measured frame updates tonight's best HFR (adp_liveview_api's night.focus record)."""
        if self.best_hfr_px is None:
            return
        best = self.night_focus["best_hfr_px"] if self.night_focus else None
        if best is None or self.best_hfr_px < best:
            self.night_focus = {"best_hfr_px": self.best_hfr_px, "at": self.now(), "seq": seq}

    def settle_done(self) -> None:
        """PHD2 reports SettleDone a moment after a recalibration re-guides."""
        with self.lock:
            if (self.settle or {}).get("state") == "settling":
                self.settle = {"state": "settled", "detail": "settled (0.6 px)", "rms_px": 0.6, "status": 0, "error": None, "at": utc_now()}
        self.publish("status", self.status())

    def night_status(self) -> dict:
        """status.night (spec Part 3.1): one step per Part-1 row, derived from the rig's state."""
        def step(state, detail, at=None):
            return {"state": state, "detail": detail, "at": at}

        clock = step("done" if self.clock_ok else "attention",
                     "set from this phone" if self.clock_ok else "set the Pi clock first")
        checks = self.preflight_job["result"].get("checks", []) if self.preflight_ran else []
        if not checks:
            preflight = step("todo", "not run yet")
        elif any(str(c.get("status", "")).upper() == "FAIL" for c in checks):
            preflight = step("attention", "a check failed")
        else:
            preflight = step("done", "no FAIL", self.preflight_job.get("ended_at"))
        ekos = self.ekos or {}
        if not ekos.get("running"):
            ekos_step = step("todo", "not started")
        elif not self.mount["reachable"]:
            ekos_step = step("attention", self.mount_detail or "mount not connected")
        elif self.mount_error:
            ekos_step = step("attention", f"the mount reports: {self.mount_error} — tracking is off")
        elif not self.mount["tracking"]:
            ekos_step = step("attention", "tracking is off")
        else:
            ekos_step = step("done", "mount and camera connected")
        site = step("done", "GPS site adopted" if self.site.get("source") == "gps" else "Balcony default (no GPS fix)")
        focus_record = self.night_focus
        focus = (step("done", f"best {focus_record['best_hfr_px']:.2f} px at {focus_record['at'][11:16]}", focus_record["at"])
                 if focus_record else step("todo", "no HFR recorded tonight"))
        alignment_record = self.night_alignment
        alignment = (step("done", f"pole error {alignment_record['pole_error_deg']:.2f} deg at {alignment_record['at'][11:16]}", alignment_record["at"])
                     if alignment_record else step("todo", "no alignment result tonight"))
        left = self.travel_left_now()
        travel = step("done", f"{int(left)} min left") if left is not None else step("todo", "not reset this boot")
        position = self.position_status()
        position_step = step("done" if position["synced"] else ("attention" if position["synced_at"] else "todo"),
                             position["reason"] or "")
        settle = self.settle_view()
        if not (self.phd2 or {}).get("running"):
            guiding = step("skip", "PHD2 not started (guiding is optional)")
        elif settle["state"] == "failed":
            guiding = step("attention", settle["detail"] or "settle failed")
        elif str(self.phd2.get("state") or "") == "Guiding" and settle["state"] == "settled":
            guiding = step("done", settle["detail"] or "guiding, settled")
        else:
            guiding = step("todo", settle["detail"] or "waiting for a settle")
        night = {"clock": clock, "preflight": preflight, "ekos": ekos_step, "site": site, "focus": focus,
                 "alignment": alignment, "travel": travel, "position": position_step, "guiding": guiding}
        missing = [key for key, value in night.items() if value["state"] in ("todo", "attention")]
        night["ready"] = {"state": "todo" if missing else "done", "missing": missing}
        return night

    def status(self) -> dict:
        elapsed = max(0, (time.monotonic() - self.travel_reset) / 60)
        left = self.travel_left_now()
        active = [{"id": j["id"], "kind": j["kind"], "state": j["state"]} for j in self.jobs if j["state"] in {"queued", "running", "waiting_input"}]
        where_job = next((job for job in self.jobs if job["kind"] == "whereami" and job["state"] in {"queued", "running", "waiting_input"}), None)
        watch = next((job for job in self.jobs if job["kind"] == "watch" and job["state"] in {"queued", "running", "waiting_input"}), None)
        frame_plan = {"source": "burst", "burst": 6, "age_s": 12} if watch else {"source": "capture", "burst": None, "age_s": 3}
        where_available = self.motion_lock is None and where_job is None
        where_reason = "Available after the slew: the field is moving" if self.motion_lock else ("a Where am I is already running" if where_job else None)
        return {
            "clock": {"ok": self.clock_ok, "detail": "set from this phone" if self.clock_ok else "set the Pi clock first", "tz": dict(MOCK_TZ)},
            "at": self.now(),
            "mono_s": round(self.uptime_s, 3),
            "cpu": {"temp_c": self.cpu_temp, "throttled_hex": self.throttled, "flags": ["soft limit active"] if self.throttled not in (None, "0x0") else []},
            "storage": {"root": "/Volumes/DragonSSD/Astrophotography", "free_gb": self.free_gb, "buffer_files": 0, "buffer_hours": self.buffer_hours, "stale": self.storage_stale, "age_s": 95.0 if self.storage_stale else 4.0},
            "usb": {"devices": 0 if self.usb_dead else 6, "root_hubs": 2, "dead": self.usb_dead, "since": "2026-11-15T07:26:15Z" if self.usb_dead else None, "detail": USB_DEAD_DETAIL if self.usb_dead else None},
            "travel": {"reset_at": utc_now() if self.travel_left is not None else None, "elapsed_min": elapsed, "left_min": None if self.travel_left is None else left, "position_deg": None if self.travel_left is None else self.position_deg, "estimate": True, "basis": "mount" if (self.mount["reachable"] and not self.mount_state_missing) else "time", "lst_source": None, "reason": None if self.travel_left is not None else "travel not reset", "prompt": self.travel_prompt, "auto_stopped_at": self.auto_stopped_at, "auto_stopped": self.auto_stopped},
            "mount": {"reachable": self.mount["reachable"], "ra_h": self.mount["ra_h"] if self.mount["reachable"] else None, "dec_deg": self.mount["dec_deg"] if self.mount["reachable"] else None, "tracking": (None if self.mount_state_missing and not self.mount_error else (self.mount["tracking"] and not self.mount_error)) if self.mount["reachable"] else None, "position": self.position_status(), "motion": dict(self.mount_motion) if self.mount["reachable"] else {"west": None, "east": None}, "detail": self.mount_detail if not self.mount["reachable"] else (f"the mount reports: {self.mount_error} — tracking is off" if self.mount_error else (MOUNT_DETAIL_NO_STATE if self.mount_state_missing else None)), "error": self.mount_error if self.mount["reachable"] else None},
            "ekos": json.loads(json.dumps(self.ekos)), "phd2": {**self.phd2, "settle": self.settle_view()}, "jobs": active,
            "night": self.night_status(),
            "locks": {"camera": "live view" if self.liveview and not self.liveview_paused else None, "motion": self.motion_lock, "solver": None},
            "nudge": self.nudge_status(),
            "liveview": {"running": self.liveview, "state": "paused" if self.liveview_paused else ("streaming" if self.liveview else "idle"), "paused": self.liveview_paused, "seq": self.live_seq, "frames": self.live_seq, "hfr_px": 2.4 if self.liveview else None, "best_hfr_px": self.best_hfr_px if self.liveview else None, "best_hfr_tonight_px": (self.night_focus or {}).get("best_hfr_px"), "best_hfr_seq": self.live_seq - 3 if self.liveview else None, "color": self.color == "colour", "capture": self.capture if self.liveview else None, "stream_note": self.stream_note if self.liveview else None, "depth_bits": self.depth_bits if self.liveview else None, "interval_ms": self.live_interval_ms if self.liveview else None},
            "whereami": {"available": where_available, "reason": where_reason, "frame_plan": frame_plan, "last_solve": WHERE_RESULT if self.scenario in {"whereami", "timelapse"} else None, "target": self.where_target, "synced_at": None},
            "gps": dict(self.gps),
            "site": dict(self.site),
            "alerts_unread": self.alert_unread,
        }

    def event_backlog(self, after_id: int):
        with self.lock:
            return [event for event in self.events if event[0] > after_id]


RIG = FakeRig()


def job_terminal(job: dict, state: str, result: dict | None = None, error: str | None = None, exit_code: int = 0) -> None:
    with RIG.condition:
        job["state"] = state
        job["exit_code"] = exit_code
        job["ended_at"] = utc_now()
        job["waiting_for"] = None
        if result is not None:
            job["result"] = result
        if error:
            job["result"] = {**(job.get("result") or {}), ("refused" if state == "refused" else "error"): error}
        RIG._publish("job", job_event(job))
        RIG._publish("status", RIG.status())
def finish_capture(job: dict) -> None:
    obj = str(job.get("params", {}).get("object") or "north-3")
    directory = f"/mock/captures/{obj}"
    summary = {"object": obj, "watch_dir": directory, "object_dir": directory,
               "bursts": list(range(1, int(job.get("params", {}).get("bursts", 2)) + 1)),
               "frames": int(job.get("params", {}).get("frames", 5))}
    job["log"] = job.get("log", "") + "capture complete\n"
    job_terminal(job, "succeeded", {"summary": summary, "bursts": summary["bursts"]}, exit_code=0)



class Handler(BaseHTTPRequestHandler):
    server_version = "ADPMock/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        print(f"{self.log_date_time_string()} {self.address_string()} {fmt % args}")

    def _slow(self, key):
        """Count this call and wait the simulated server-side wait (ADP_MOCK_START_MS)."""
        with RIG.lock:
            RIG.calls[key] = RIG.calls.get(key, 0) + 1
        time.sleep(START_DELAY_S)

    def _send_json(self, payload, status=200):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _error(self, status, code, message, exit_code=None, detail=None):
        self._send_json({"error": {"code": code, "message": message, "exit_code": exit_code, "detail": detail}}, status)

    def _body(self):
        try:
            size = min(int(self.headers.get("Content-Length", "0")), 1024 * 1024)
            raw = self.rfile.read(size) if size else b"{}"
            parsed = json.loads(raw.decode("utf-8"))
            if not isinstance(parsed, dict):
                raise ValueError("JSON body must be an object")
            return parsed
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
            raise ValueError("request body must be a JSON object") from None

    def _check_origin(self):
        origin = self.headers.get("Origin")
        if origin is None or origin.rstrip("/") != f"http://{self.headers.get('Host', '')}".rstrip("/"):
            self._error(400, "origin", "Origin must match the app's own origin")
            return False
        return True

    def _job(self, job_id):
        return next((job for job in RIG.jobs if job["id"] == job_id), None)

    def do_GET(self):
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        query = parse_qs(parsed.query)
        if path == "/api/status":
            with RIG.lock:
                self._send_json(RIG.status())
            return
        if path == "/api/gps":                         # the same block, read fresh
            with RIG.lock:
                self._send_json(dict(RIG.gps))
            return
        if path == "/api/events":
            self._events()
            return
        if path == "/api/alerts":
            with RIG.lock:
                RIG.alert_unread = 0          # the real GET /api/alerts marks them read
                # Same as AlertHub.recent(): the tail of the ring, in append order (oldest first).
                self._send_json({"alerts": RIG.alerts[-50:], "unread": 0})
            return
        if path == "/api/preview/frames":
            with RIG.lock:
                self._send_json({"frames": RIG.previews, "roots": []})
            return
        if path == "/api/preview/frame":
            body = PREVIEW_JPEG
            with RIG.lock:
                stats = RIG.preview_stats or {}
            color = "1" if (query.get("color") or ["0"])[0].strip().lower() in ("1", "true", "yes", "on") else "0"
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Preview-Color", color)
            for header, key in (("X-Frame-Sky-ADU", "sky_adu"), ("X-Frame-Sky-Pct", "sky_pct"),
                                ("X-Frame-Saturated-Pct", "saturated_pct")):
                if stats.get(key) is not None:
                    self.send_header(header, str(stats[key]))
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/api/preflight/last":
            with RIG.lock:
                result = dict(RIG.preflight_job["result"]) if RIG.preflight_ran else {"checks": [], "exit_code": None, "at": None}
                result.setdefault("at", RIG.preflight_job.get("ended_at"))
                result["stale"] = RIG.preflight_stale
                result["boot_id"] = RIG.boot_id
            self._send_json(result)
            return
        if path == "/api/jobs":
            active = query.get("active", ["0"])[0] == "1"
            with RIG.lock:
                jobs = [j.copy() for j in RIG.jobs if not active or j["state"] in {"queued", "running", "waiting_input"}]
            self._send_json({"jobs": jobs})
            return
        if path.startswith("/api/jobs/"):
            parts = path.strip("/").split("/")
            job = self._job(parts[2]) if len(parts) >= 3 else None
            if not job:
                self._error(404, "job_not_found", "job not found")
                return
            if len(parts) == 3:
                with RIG.lock:
                    RIG.calls["jobs/get"] = RIG.calls.get("jobs/get", 0) + 1
            if len(parts) == 4 and parts[3] == "log":
                text = job.get("log", f"{job['kind']} {job['state']}\n")
                start = max(0, int(query.get("from", ["0"])[0]))
                self._send_json({"text": text[start:], "next": len(text)})
            else:
                self._send_json(job)
            return
        if path == "/api/mount":
            with RIG.lock:
                m = dict(RIG.mount)
                m["motion"] = dict(RIG.mount_motion)
                if not m["reachable"]:
                    m.update({"ra_h": None, "dec_deg": None, "tracking": None})
                m["detail"] = RIG.mount_detail if not m["reachable"] else (f"the mount reports: {RIG.mount_error} — tracking is off" if RIG.mount_error else (MOUNT_DETAIL_NO_STATE if RIG.mount_state_missing else None))
                m["error"] = RIG.mount_error if m["reachable"] else None
                if m["reachable"] and RIG.mount_error:
                    m["tracking"] = False
                elif m["reachable"] and RIG.mount_state_missing:
                    m["tracking"] = None
                m["nudge"] = RIG.nudge_status()
            self._send_json(m)
            return
        if path == "/api/ekos/sequences":
            seq_dir = "/home/astronaut/adp-sequences"
            def seq(j):
                return {"name": j["name"], "path": f"{seq_dir}/{j['name']}.esq", "dir": seq_dir, "size": 2048, "mtime": 1762560000, "template": False,
                        "jobs": [dict(job, directory="/Volumes/DragonSSD/Astrophotography") for job in j["jobs"]]}
            self._send_json({"dirs": [seq_dir], "template": f"{seq_dir}/quick-template.esq", "template_exists": True,
                             "sequences": [seq(j) for j in MOCK_SEQUENCE_JOBS]})
            return
        if path == "/api/shutdown/check":
            self._send_json({"ssd_mounted": True, "holders": RIG.shutdown_holders})
            return
        if path == "/api/_test/restart_bodies":        # test-only: bodies POSTed to /api/ekos/restart
            with RIG.lock:
                self._send_json({"bodies": list(RIG.restart_bodies)})
            return
        if path == "/api/_test/start_counts":          # test-only: how many /api/*/start POSTs landed
            with RIG.lock:
                self._send_json(dict(RIG.start_calls))
            return
        if path == "/api/_test/calls":                 # test-only: calls per delayed endpoint
            with RIG.lock:
                self._send_json(dict(RIG.calls))
            return
        if path == "/api/_test/site_posts":            # test-only: bodies POSTed to /api/site
            with RIG.lock:
                self._send_json({"posts": list(RIG.site_posts)})
            return
        if path == "/api/_test/sequence_bodies":       # test-only: bodies POSTed to /api/ekos/sequence
            with RIG.lock:
                self._send_json({"bodies": list(RIG.sequence_bodies)})
            return
        if path == "/api/_test/mount_bodies":          # test-only: tracking / reset_position bodies
            with RIG.lock:
                self._send_json({"bodies": list(RIG.mount_bodies)})
            return
        if path == "/api/_test/where_bodies":          # test-only: bodies POSTed to /api/whereami
            with RIG.lock:
                self._send_json({"bodies": list(RIG.where_bodies)})
            return
        if path == "/api/_test/guide_bodies":          # test-only: bodies POSTed to /api/phd2/guide
            with RIG.lock:
                self._send_json({"bodies": list(RIG.guide_bodies)})
            return
        if path == "/api/align/presets":
            defaults = {"exposure": 1, "gain": 260, "offset": 10, "frames": 3, "interval": 15, "bursts": 2}
            self._send_json({"presets": {key: dict(value) for key, value in RIG.align_settings.items()}, "defaults": defaults})
            return
        if path == "/api/align/labels":
            preset = query.get("preset", ["slew"])[0]
            obj = query.get("object", ["north-1"])[0]
            self._send_json({"preset": preset, "prefix": obj, "object": obj, "label": obj, "next_label": f"{obj}-2", "root": "/Volumes/DragonSSD/Astrophotography/validation", "existing": []})
            return
        if path == "/api/align/trend":
            self._send_json({"preset": query.get("preset", ["slew"])[0], "label": "north-1", "output_dir": "validation/2026-11-08_slew_north-1", "exists": True, "count": 3, "points": [{"cycle": 1, "pole_error_deg": 3.1}, {"cycle": 2, "pole_error_deg": 1.42}, {"cycle": 3, "pole_error_deg": 0.82}], "latest": {"burst": 6, "good": 3, "failed": 0, "reading": {"pole_error_deg": 0.82}, "advice": {"status": "withheld", "reason": "two readings disagree by more than 1 sigma"}}})
            return
        if path == "/api/align/folders":
            base = "/Volumes/DragonSSD/Astrophotography/2026-11-08"
            self._send_json({"folders": [] if RIG.scenario == "nodata" else [
                {"path": f"{base}/north-3/22h05m10s", "date": "2026-11-08", "object": "north-3", "bursts": 10, "newest_at": "2026-11-08T22:30:00Z"},
                {"path": f"{base}/north-1/21h40m02s", "date": "2026-11-08", "object": "north-1", "bursts": 4, "newest_at": "2026-11-08T21:52:00Z"}]})
            return
        if path == "/api/align/hint":
            self._send_json({"hint": {"ra_h": WHERE_RESULT["ra_h"], "dec_deg": WHERE_RESULT["dec_deg"], "solved_at": WHERE_RESULT["solved_at"], "mono_s": time.monotonic(), "age_s": 180, "stale": False} if RIG.scenario in {"timelapse", "whereami"} else None, "source": "whereami.last_solve"})
            return
        if path == "/api/liveview/frame":
            if not RIG.liveview:
                self._error(409, "camera_busy", "live view is not running")
                return
            after = int(query.get("after", ["0"])[0] or 0)
            with RIG.lock:
                interval_ms = RIG.live_interval_ms
                current_seq = RIG.live_seq
            if after >= current_seq:
                time.sleep(interval_ms / 1000)
                with RIG.lock:
                    RIG.live_seq += 1
            with RIG.lock:
                seq = RIG.live_seq
                paused = RIG.liveview_paused
                interval_ms = RIG.live_interval_ms
                RIG.note_focus(seq)
            body = FRAME_JPEG
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Seq", str(seq))
            self.send_header("X-HFR-Px", "2.41")
            self.send_header("X-FWHM-Arcsec", "3.1")
            self.send_header("X-Peak-ADU", "41200")
            self.send_header("X-Saturated", "true" if RIG.saturated else "false")
            self.send_header("X-Exposure-S", "0.50")
            self.send_header("X-Interval-Ms", str(interval_ms))
            self.send_header("X-Liveview-Paused", "true" if paused else "false")
            self.send_header("X-Color", "1" if RIG.color == "colour" else "0")
            self.send_header("X-Capture", RIG.capture)
            self.send_header("X-Depth-Bits", str(RIG.depth_bits))
            self.end_headers()
            self.wfile.write(body)
            return
        if path.startswith("/api/"):
            self._error(404, "not_found", f"no mock route for {path}")
            return
        if path == "/" or path == "":
            screen = query.get("screen", [""])[0]
            scenario = query.get("scenario", ["auto"])[0]
            RIG.configure(scenario, screen)
            self._serve_file(APP_ROOT / "index.html")
            return
        target = (APP_ROOT / path.lstrip("/")).resolve()
        try:
            target.relative_to(APP_ROOT.resolve())
        except ValueError:
            self._error(404, "not_found", "static file not found")
            return
        if target.is_dir():
            target = target / "index.html"
        self._serve_file(target)

    def _serve_file(self, path: Path):
        try:
            data = path.read_bytes()
        except OSError:
            self._error(404, "not_found", "static file not found")
            return
        content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        if path.suffix == ".webmanifest":
            content_type = "application/manifest+json"
        self.send_response(200)
        self.send_header("Content-Type", f"{content_type}; charset=utf-8" if content_type.startswith("text/") or "javascript" in content_type else content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(data)

    def _events(self):
        try:
            last_id = int(self.headers.get("Last-Event-ID", "0") or 0)
        except ValueError:
            last_id = 0
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-transform")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        deadline = time.monotonic() + 60 * 60
        try:
            with RIG.condition:
                # Mirror EventHub.subscribe(): Last-Event-ID only filters the replay gap. Everything
                # published from here on reaches this client whatever its id — the ids restart with
                # the process, so a stale Last-Event-ID (kept in the page's localStorage) must not
                # mute a live stream.
                backlog = [event for event in RIG.events if event[0] > last_id]
                after = RIG.event_id
            while time.monotonic() < deadline:
                if backlog:
                    event_id, name, data = backlog.pop(0)
                    payload = f"id: {event_id}\nevent: {name}\ndata: {data}\n\n".encode("utf-8")
                    self.wfile.write(payload)
                    self.wfile.flush()
                    after = event_id
                    continue
                with RIG.condition:
                    RIG.condition.wait(timeout=10)
                    backlog = [event for event in RIG.events if event[0] > after]
                if not backlog:
                    self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            return

    def do_POST(self):
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        if not self._check_origin():
            return
        try:
            body = self._body()
        except ValueError as exc:
            self._error(400, "bad_request", str(exc))
            return
        gate_exempt = path == "/api/stop" or path.startswith("/api/_test/") \
            or path in {"/api/clock", "/api/preflight", "/api/shutdown", "/api/shutdown/check", "/api/site"} \
            or (path == "/api/mount/hold" and str(body.get("state", "")).lower() == "off")
        if not gate_exempt and not RIG.clock_ok:
            self._error(409, "clock_gate", "set the Pi clock first")
            return
        if path == "/api/_test/alert":                 # test-only: raise a live alert mid-session
            payload = {"kind": str(body.get("kind", "test")),
                       "message": str(body.get("message", "test alert")),
                       "level": str(body.get("level", "warn"))}
            for field in ("at", "mono_s"):             # lets the suite place one in an earlier boot
                if field in body:
                    payload[field] = body[field]
            item = RIG.publish_alert(payload)
            self._send_json({"alert": item})
            return
        if path == "/api/_test/clock":                 # test-only: unsync and/or freeze the Pi clock
            with RIG.lock:
                if "ok" in body:
                    RIG.clock_ok = bool(body["ok"])
                if "at" in body:
                    RIG.frozen_at = None if body["at"] is None else str(body["at"])
                payload = {"ok": RIG.clock_ok, "at": RIG.now()}
            RIG.publish("status", RIG.status())
            self._send_json(payload)
            return
        if path == "/api/clock":
            before = utc_now()
            RIG.clock_ok = True
            after = utc_now()
            RIG.publish("status", RIG.status())
            self._send_json({"before": before, "after": after, "offset_s": 0.3})
            return
        if path == "/api/preflight":
            self._slow("preflight")
            job = make_job("preflight", {}, "succeeded", PREFLIGHT)
            RIG.jobs.insert(0, job)
            RIG.preflight_job = job
            RIG.preflight_ran = True
            RIG.publish("job", job_event(job))
            self._send_json({"job_id": job["id"]}, 202)
            return
        if path == "/api/travel/continue":
            RIG.travel_prompt = None
            self._send_json({"answered": True})
            return
        if path == "/api/site":                        # store the current 3D fix, or the default site
            source = body.get("source")
            with RIG.lock:
                RIG.site_posts.append(dict(body))
                if source == "default":
                    RIG.set_site("default")
                    answer = dict(RIG.site)
                elif source == "gps":
                    if RIG.gps.get("state") != "3d":
                        self._error(409, "no_gps_fix", RIG.gps.get("detail") or "no GPS fix")
                        return
                    RIG.set_site("gps")
                    answer = dict(RIG.site)
                else:
                    self._error(400, "bad_request", "source must be 'gps' or 'default'")
                    return
            RIG.publish("status", RIG.status())
            self._send_json({"site": answer})
            return
        if path == "/api/_test/rig":                   # test-only: put the fake rig in a named state
            with RIG.lock:
                if "mount_reachable" in body:
                    RIG.mount["reachable"] = bool(body["mount_reachable"])
                if "mount_detail" in body:
                    RIG.mount_detail = body["mount_detail"]
                if "mount_error" in body:          # None or "Under Pole Limit Exceeded": status.mount.error + tracking off
                    RIG.mount_error = body["mount_error"]
                if "mount_state_missing" in body:  # True: reachable, tracking null, "not reporting its state yet"
                    RIG.mount_state_missing = bool(body["mount_state_missing"])
                if "stop_confirmed" in body:
                    RIG.stop_confirmed = bool(body["stop_confirmed"])
                if "stop_detail" in body:
                    RIG.stop_detail = body["stop_detail"]
                if "reconnect_result" in body:
                    RIG.reconnect_result = body["reconnect_result"]
                if "start_error" in body:          # next /api/ekos/start fails with this 503 message
                    RIG.start_error = body["start_error"]
                if "night_focus" in body:          # None or {"best_hfr_px","at"} (an earlier measurement)
                    RIG.night_focus = body["night_focus"]
                if "night_alignment" in body:      # None or {"pole_error_deg","advice","at"}
                    RIG.night_alignment = body["night_alignment"]
                if "settle" in body:               # None or {"state","detail","rms_px"|...} (merge)
                    if body["settle"] is None:
                        RIG.settle = {"state": None, "detail": None, "rms_px": None, "status": None, "error": None, "at": None}
                    else:
                        RIG.settle = {**RIG.settle, **body["settle"]}
                if "mount_tracking" in body:       # True/False/None: the mount's tracking readback
                    RIG.mount["tracking"] = body["mount_tracking"]
                if "position_sync" in body:        # None: never synced; {"ago_s": n}: synced n s ago
                    sync = body["position_sync"]
                    if sync is None:
                        RIG.position_synced_mono = None
                        RIG.position_synced_at = None
                    else:
                        ago = float(sync.get("ago_s", 0)) if isinstance(sync, dict) else 0.0
                        RIG.position_synced_mono = time.monotonic() - ago
                        RIG.position_synced_at = utc_iso(time.time() - ago)
                if "travel_prompt" in body:        # None or a prompt dict (e.g. answered false + auto_stopped true)
                    RIG.travel_prompt = body["travel_prompt"]
                if "auto_stopped_at" in body:
                    RIG.auto_stopped_at = body["auto_stopped_at"]
                    RIG.auto_stopped = [{"name": "sequence", "stopped": True, "detail": "M57 lights stopped"}] if body["auto_stopped_at"] else []
                if "storage_stale" in body:
                    RIG.storage_stale = bool(body["storage_stale"])
                if "usb_dead" in body:             # True: status.usb.dead (the H12 dead USB controller)
                    RIG.usb_dead = bool(body["usb_dead"])
                if "restart_mode" in body:
                    RIG.restart_mode = str(body["restart_mode"])
                if "travel_left" in body:          # minutes left now (None = travel not reset)
                    RIG.travel_left = body["travel_left"]
                    RIG.travel_reset = time.monotonic() - 19 * 60
                if "phd2_state" in body:
                    RIG.phd2["state"] = body["phd2_state"]
                if "capture_state" in body and isinstance(RIG.ekos.get("capture"), dict):
                    RIG.ekos["capture"]["state"] = body["capture_state"]
                if "capture" in body:              # live view: "stream" | "exposure"
                    RIG.capture = str(body["capture"])
                if "stream_note" in body:
                    RIG.stream_note = body["stream_note"]
                if "depth_bits" in body:
                    RIG.depth_bits = int(body["depth_bits"])
                if "saturated" in body:            # live view: the frame's peak is at its ceiling
                    RIG.saturated = bool(body["saturated"])
                if "best_hfr_px" in body:          # None: frames arrive but the finder found no star
                    RIG.best_hfr_px = body["best_hfr_px"]
                if "live_interval_ms" in body:
                    RIG.live_interval_ms = int(body["live_interval_ms"])
                if "fps_max" in body:
                    RIG.fps_max = float(body["fps_max"])
                    RIG.live_interval_ms = round(1000 / RIG.fps_max)
                if "gps" in body:                  # "3d" | "2d" | "no_fix" | "absent" (detail follows)
                    RIG.set_gps(str(body["gps"]))
                if "site" in body:                 # "default" | "gps" (the stored 3D fix)
                    RIG.set_site(str(body["site"]))
            RIG.publish("status", RIG.status())
            self._send_json({"ok": True})
            return
        if path == "/api/mount/reconnect" and RIG.usb_dead:
            self._error(503, "usb_dead", USB_DEAD_RECONNECT)
            return
        if path == "/api/mount/reconnect":
            RIG.reconnect = "connected"
            with RIG.lock:
                RIG.mount["reachable"] = True
                RIG.mount_detail = None
                answer = {"reconnected": True, "detail": "mount reconnected", "tracking": "On", "pulse_ready": True}
                answer.update(RIG.reconnect_result or {})
            RIG.publish("status", RIG.status())
            self._send_json(answer)
            return
        if path == "/api/mount/tracking":
            want = body.get("on")
            if not isinstance(want, bool):
                self._error(400, "bad_request", "on (true|false) is required")
                return
            with RIG.lock:
                RIG.mount_bodies.append(dict(body))
                if not RIG.mount["reachable"]:
                    self._error(503, "indi_unreachable", "the mount is not reachable: Start Ekos or Reconnect mount")
                    return
                capture_state = str(((RIG.ekos or {}).get("capture") or {}).get("state") or "").lower()
                if want is False:
                    if RIG.guiding():
                        self._error(409, "phd2_guiding", "stop guiding first")
                        return
                    if capture_state == "running":
                        self._error(409, "sequence_running", "stop the sequence first")
                        return
                    RIG.mount["tracking"] = False          # the app's own change: no tracking_lost alert
                    RIG.mount_error = None
                    answer = {"tracking": False, "error": None, "detail": "tracking off: nothing follows the sky"}
                elif RIG.mount_error:
                    # On with a mount error passes the error through (200, tracking false) - the app
                    # then offers Reset mount position (spec 3.6).
                    answer = {"tracking": False, "error": RIG.mount_error,
                              "detail": f"the mount did not turn tracking on: {RIG.mount_error}; reset the mount position"}
                else:
                    RIG.mount["tracking"] = True
                    answer = {"tracking": True, "error": None, "detail": "tracking on · sidereal"}
            RIG.publish("status", RIG.status())
            self._send_json(answer)
            return
        if path == "/api/mount/reset_position":
            with RIG.lock:
                RIG.mount_bodies.append(dict(body))
                if not RIG.mount["reachable"]:
                    self._error(503, "indi_unreachable", "the mount is not reachable: Start Ekos or Reconnect mount")
                    return
                if RIG.guiding():
                    self._error(409, "phd2_guiding", "stop guiding first")
                    return
                capture_state = str(((RIG.ekos or {}).get("capture") or {}).get("state") or "").lower()
                if capture_state == "running":
                    self._error(409, "sequence_running", "stop the sequence first")
                    return
                RIG.mount_error = None                     # the reset clears the position count
                RIG.mount["tracking"] = True
                # A position reset, not a sync: night.position stays unsynced (pointing is approximate).
                answer = {"synced": True, "ra_h": RIG.mount["ra_h"], "dec_deg": RIG.mount["dec_deg"],
                          "tracking": True, "error": None,
                          "detail": "position reset to the meridian; Where Am I -> Sync Ekos to restore accurate pointing"}
            RIG.publish("status", RIG.status())
            self._send_json(answer)
            return
        if path == "/api/view/color":
            RIG.color = body.get("color", "night")
            self._send_json({"color": RIG.color})
            return
        if path == "/api/stop" and not RIG.stop_confirmed:
            # The real server when the mount gave no read-back: nothing is claimed about the motor.
            self._send_json({"motion": {"west": None, "east": None}, "reachable": False, "readback": False,
                             "confirmed": False, "detail": RIG.stop_detail, "cancelled_jobs": []})
            return
        if path == "/api/stop":
            hold = RIG.hold
            with RIG.condition:
                RIG.nudge_armed = False            # STOP runs the disarm hook on the real server
                RIG.nudge_until = 0
            if hold is not None:
                hold.stop()
            with RIG.condition:
                RIG.motion_lock = None
                RIG.mount_motion.update({"west": "Off", "east": "Off"})
                cancelled_jobs = []
                for job in RIG.jobs:
                    if job["kind"] in {"slew", "nudge", "step"} and job["state"] in {"queued", "running", "waiting_input"}:
                        job["state"] = "cancelled"; job["exit_code"] = 130; job["ended_at"] = utc_now(); job["waiting_for"] = None
                        cancelled_jobs.append(job["id"])
                        RIG._publish("job", job_event(job))
                RIG._publish("status", RIG.status())
            self._send_json({"motion": {"west": "Off", "east": "Off"}, "reachable": True,
                             "readback": True, "confirmed": True, "detail": None, "cancelled_jobs": cancelled_jobs})
            return
        if path == "/api/travel/reset":
            if body.get("confirm") is not True:
                self._error(400, "confirm_required", "confirm the travel reset")
                return
            RIG.travel_reset = time.monotonic()
            RIG.travel_left = 71
            RIG.position_deg = 0
            RIG.publish("status", RIG.status())
            self._send_json({"reset_at": utc_now(), "left_min": 71, "position_deg": 0})
            return
        if path == "/api/jobs":
            self._slow("jobs")
            kind = str(body.get("kind", ""))
            params = body.get("params") if isinstance(body.get("params"), dict) else {}
            # Same refusals as the real server/tools (adp_align._start_align, burst_capture.valid_object_name).
            if kind == "align" and not (params.get("blind") is True or ("hint_ra" in params and "hint_dec" in params)):
                self._error(400, "bad_request", "give hint_ra/hint_dec or blind=true")
                return
            if kind == "capture" and ("/" in str(params.get("object", "")) or not str(params.get("object", "")).strip()):
                job = make_job(kind, params, "refused", {}, 2, f"error: bad object name {params.get('object')!r} (no '/', …)")
                RIG.jobs.insert(0, job); RIG.publish("job", job_event(job))
                self._send_json({"job_id": job["id"], "id": job["id"], "state": "refused"}, 202)
                return
            initial = "waiting_input" if kind in {"slew", "watch"} else "running"
            job = make_job(kind, params, initial, {})
            job["log"] = f"{kind} started\n"
            if kind == "slew":
                RIG.slew_job = job
                RIG.motion_lock = "dragon-slew"
                threading.Timer(10, RIG.release_slew).start()
            if kind == "watch":
                RIG.watch_job = job
                job["result"] = {"latest_burst": 6, "next_burst_s": 110}
            RIG.jobs.insert(0, job)
            if kind == "capture":
                threading.Timer(0.7, finish_capture, args=(job,)).start()
            RIG.publish("job", job_event(job))
            RIG.publish("status", RIG.status())
            self._send_json({"job_id": job["id"]}, 202)
            return
        if path.startswith("/api/jobs/"):
            parts = path.strip("/").split("/")
            job = self._job(parts[2]) if len(parts) >= 3 else None
            if not job:
                self._error(404, "job_not_found", "job not found")
                return
            if len(parts) == 4 and parts[3] == "cancel":
                job_terminal(job, "cancelled", job.get("result"), "stopped", 130)
                if job["kind"] in {"slew", "nudge", "step"}:
                    RIG.motion_lock = None
                    RIG.mount_motion.update({"west": "Off", "east": "Off"})
                self._send_json({"cancelled": True})
                return
            if len(parts) == 4 and parts[3] == "input":
                self._slow("jobs/input")
                action = body.get("action")
                if job["state"] != "waiting_input":
                    self._error(409, "job_not_waiting", "job is not waiting for input")
                    return
                if action in {"quit", "mark_slew", "mark_move"} and job["kind"] == "watch":
                    if action == "quit":
                        job_terminal(job, "cancelled", job.get("result"), "stopped", 130)
                        self._send_json({"accepted": True})
                        return
                    # One mark per tap: a repeated mark_id, or a same-kind mark within 2 s, is a
                    # no-op the server confirms with duplicate=true (the client treats it as success).
                    mark_id = str(body.get("mark_id") or "").strip()
                    now = time.monotonic()
                    with RIG.lock:
                        duplicate = (bool(mark_id) and mark_id in RIG.mark_ids) or (now - RIG.last_mark.get(action, 0.0) < 2.0)
                        if mark_id:
                            RIG.mark_ids.add(mark_id)
                        if not duplicate:
                            RIG.last_mark[action] = now
                    if not duplicate:
                        job["result"]["last_mark"] = action
                        job["log"] = job.get("log", "") + f"{action}\n"
                        RIG.publish("job", job_event(job))
                    self._send_json({"accepted": True, "duplicate": duplicate})
                    return
                if action == "cycle" and job["kind"] == "slew":
                    RIG.motion_lock = "dragon-slew"
                    job["state"] = "running"; job["waiting_for"] = None
                    RIG.publish("job", job_event(job)); RIG.publish("status", RIG.status())
                    threading.Timer(2.5, self._finish_cycle, args=(job,)).start()
                    self._send_json({"accepted": True})
                    return
                self._error(400, "invalid_action", "unsupported job input action")
                return
        if path == "/api/mount/arm":
            armed = bool(body.get("armed"))
            if armed and RIG.slew_cycle_active():
                self._error(409, "slew_running", "a slew cycle is running")
                return
            hold = None if armed else RIG.hold
            with RIG.condition:
                RIG.nudge_armed = armed
                RIG.nudge_until = time.monotonic() + HOLD_WINDOW_S if armed else 0
            if hold is not None:
                hold.stop()                       # disarm ends the press (adp_mount.disarm hook)
            RIG.publish("status", RIG.status())
            self._send_json({"armed": armed, "left_s": HOLD_WINDOW_S if armed else 0, "window_s": HOLD_WINDOW_S})
            return
        if path == "/api/mount/hold":
            direction = str(body.get("dir", "")).lower()
            state = str(body.get("state", "")).lower()
            press_id = str(body.get("press_id") or "").strip()
            if direction not in {"west", "east"} or state not in {"on", "off"}:
                self._error(400, "bad_request", "dir must be west/east and state on/off")
                return
            if state == "off":
                hold = RIG.hold
                with RIG.condition:
                    if hold is None and press_id:
                        # off may beat its on: remember the id so the late press never starts
                        RIG.remember_press(press_id, "cancelled")
                if hold is not None:
                    hold.stop()
                with RIG.condition:
                    motion = dict(RIG.mount_motion)
                self._send_json({"dir": direction, "state": "off", "press_id": press_id,
                                 "active": False, "motion": motion})
                return
            if not press_id:
                self._error(400, "bad_request", "press_id is required for state=on")
                return
            if RIG.press_ended(press_id):
                self._error(409, "press_ended", "press ended: start a new press")
                return
            if RIG.slew_cycle_active():
                self._error(409, "slew_running", "a slew cycle is running")
                return
            if not RIG.nudge_armed or time.monotonic() >= RIG.nudge_until:
                self._error(409, "not_armed", "nudge not armed: arm the nudge first")
                return
            if RIG.guiding():
                self._error(409, "phd2_guiding", "stop guiding first")
                return
            replaced = hold = None
            stale = False
            with RIG.condition:
                current = RIG.hold
                if current is not None and current.press_id == press_id and not current.finished:
                    current.heartbeat()           # on for the active press id = refresh only
                    hold = current
                elif RIG.hold_seen.get(press_id) in {"ended", "cancelled"}:
                    stale = True
                else:
                    replaced = current
                    hold = MockHold(RIG, direction, press_id).begin()
                    RIG.hold = hold
                    RIG.remember_press(press_id, "pending")
            if stale:
                self._error(409, "press_ended", "press ended: start a new press")
                return
            if replaced is not None:
                replaced.stop()                   # a new press replaces whatever was in flight
            deadline = time.monotonic() + HOLD_OPEN_S + 0.5
            while time.monotonic() < deadline:    # the real handler blocks while the INDI link opens
                with RIG.condition:
                    if hold.active or hold.finished:
                        break
                time.sleep(0.02)
            with RIG.condition:
                payload = {"dir": direction, "state": "on", "press_id": press_id, "active": hold.active,
                           "heartbeat_s": HOLD_HEARTBEAT_S, "timeout_s": HOLD_TIMEOUT_S,
                           "cap_s": HOLD_CAP_S, "left_s": hold.left_s(), "motion": dict(RIG.mount_motion)}
            self._send_json(payload)
            return
        if path == "/api/mount/step":
            direction, arcsec = str(body.get("dir", "")).lower(), body.get("arcsec")
            if direction not in {"west", "east"} or arcsec not in {15, 60, 300}:
                self._error(400, "bad_request", "step arcsec must be 15, 60, or 300")
                return
            RIG.motion_lock = f"step {direction}"
            RIG.mount_motion[direction] = "On"
            RIG.publish("status", RIG.status())
            threading.Timer(0.7, self._finish_step, args=(direction,)).start()
            if arcsec < 120:      # mirrors the server: a small step is not measured (H7)
                self._send_json({"commanded_arcsec": arcsec, "measured_arcsec": None,
                                 "measured": False, "measured_reason": "too small to measure"})
            else:
                self._send_json({"commanded_arcsec": arcsec, "measured_arcsec": round(arcsec * 0.97, 1),
                                 "measured": True, "measured_reason": None})
            return
        if path == "/api/mount/sync":
            self._slow("mount/sync")
            with RIG.lock:
                # The sync counts for tonight's position row only now (spec 3.2): adp_whereami's
                # whereami.sync record with the mount-connect comparison.
                RIG.position_synced_mono = time.monotonic()
                RIG.position_synced_at = utc_now()
            RIG.publish("status", RIG.status())
            self._send_json({"success": True, "readback": {"ra_h": RIG.mount["ra_h"], "dec_deg": RIG.mount["dec_deg"]}})
            return
        if path == "/api/liveview/start":
            self._slow("liveview/start")
            RIG.liveview = True
            RIG.liveview_paused = False
            RIG.fps_max = max(0.2, float(body.get("fps_max", 2)))
            RIG.live_interval_ms = round(1000 / RIG.fps_max)
            RIG.color = "colour" if body.get("color") is True else "night"   # grey is the default
            RIG.capture, RIG.stream_note = liveview_plan(body)               # the plan follows the view
            RIG.publish("liveview", liveview_event("started"))
            RIG.publish("status", RIG.status())
            self._send_json({"running": True, "seq": RIG.live_seq, "interval_ms": RIG.live_interval_ms,
                             "capture": RIG.capture, "stream_note": RIG.stream_note,
                             "depth_bits": RIG.depth_bits})
            return
        if path == "/api/liveview/settings":
            RIG.fps_max = max(0.2, float(body.get("fps_max", RIG.fps_max)))
            RIG.live_interval_ms = round(1000 / RIG.fps_max)
            if "color" in body:
                RIG.color = "colour" if body.get("color") is True else "night"
            if "roi" in body:                       # a view change carries the new plan (real worker)
                RIG.capture, RIG.stream_note = liveview_plan(body)
            RIG.publish("liveview", liveview_event("settings"))
            self._send_json({"updated": True, "seq": RIG.live_seq, "interval_ms": RIG.live_interval_ms,
                             "capture": RIG.capture, "stream_note": RIG.stream_note,
                             "depth_bits": RIG.depth_bits})
            return
        if path == "/api/liveview/stop":
            self._slow("liveview/stop")
            RIG.liveview = False; RIG.liveview_paused = False
            RIG.publish("liveview", liveview_event("stopped"))
            RIG.publish("status", RIG.status())
            self._send_json({"stopped": True})
            return
        if path == "/api/whereami/target":
            if body.get("clear") is True:
                RIG.where_target = None
            elif isinstance(body.get("name"), str) and body["name"].strip():
                if body["name"].strip().lower() == "nowhere":
                    self._error(422, "cannot_resolve", "not in the offline catalog")
                    return
                RIG.where_target = {"name": body["name"].strip(), "ra_h": 0.712, "dec_deg": 41.27}
            elif "ra_h" in body and "dec_deg" in body:
                RIG.where_target = {"name": body.get("name"), "ra_h": float(body["ra_h"]), "dec_deg": float(body["dec_deg"])}
            else:
                self._error(400, "bad_request", "name, ra_h/dec_deg, or clear")
                return
            RIG.publish("status", RIG.status())
            self._send_json({"target": RIG.where_target})
            return
        if path == "/api/_test/slew_phase":                 # test-only: drive a running slew through its phases
            with RIG.lock:
                job = RIG.slew_job
                if job is not None:
                    job["state"] = body.get("state", "running"); job["waiting_for"] = body.get("phase")
                    RIG.motion_lock = "dragon-slew" if body.get("phase") == "slewing" else None
                    RIG._publish("job", job_event(job)); RIG._publish("status", RIG.status())
            self._send_json({"ok": True})
            return
        if path == "/api/_test/job":                   # test-only: change a job as the real server would
            # {"id"?, "set": {...job fields...}, "event": {...}}: "set" updates (or creates) the job;
            # the flat event follows, with "event" laid over it (a "line", or an older "state").
            with RIG.lock:
                job = self._job(str(body.get("id")))
                fields = dict(body.get("set") or {})
                if job is None:
                    job = make_job(str(fields.get("kind", "capture")), {}, "running")
                    RIG.jobs.insert(0, job)
                job.update(fields)
                RIG._publish("job", {**job_event(job), **(body.get("event") or {})})
            self._send_json({"id": job["id"]})
            return
        if path == "/api/_test/calls_reset":           # test-only: start counting calls again
            with RIG.lock:
                RIG.calls = {}
            self._send_json({"ok": True})
            return
        if path == "/api/whereami":
            with RIG.lock:
                RIG.where_bodies.append(dict(body))
            if RIG.motion_lock:
                self._error(409, "motion_busy", "platform moving")
                return
            hint = body.get("hint", "auto")
            if hint == "blind" and body.get("confirm") is not True:
                self._error(400, "confirm_required", "confirm a blind solve")
                return
            plan = RIG.status()["whereami"]["frame_plan"]
            params = {"hint": hint, "frame": body.get("frame", "auto"), "frame_source": plan["source"], "frame_plan": plan}
            job = make_job("whereami", params, "running", {"phase": "capturing", "hint_source": "blind" if hint == "blind" else "target M57", "frame_source": plan["source"]})
            job["log"] = f"reusing newest burst {plan['burst']}\nsolving\n" if plan["source"] == "burst" else "capturing one frame\nsolving\n"
            RIG.latest_where_job = job
            RIG.jobs.insert(0, job)
            if RIG.liveview:
                RIG.liveview_paused = True
                RIG.publish("liveview", liveview_event("paused"))
            RIG.publish("job", job_event(job)); RIG.publish("status", RIG.status())
            fail = RIG.where_failure or RIG.scenario == "focusfail"
            timer = threading.Timer(1.2, self._finish_where, args=(job, hint, fail))
            timer.start()
            self._send_json({"job_id": job["id"]}, 202)
            return
        if path == "/api/ekos/start":
            RIG.start_calls["ekos"] += 1
            self._slow("ekos/start")
            if RIG.scenario == "startfail":
                self._error(503, "start_failed", RIG.start_error or "Ekos exited during start (SIGABRT); try again in a moment")
                return
            RIG.ekos.update({"running": True, "connected": True})
            RIG.mount_error = None                 # Start Ekos turns tracking back on
            if not RIG.usb_dead:
                RIG.mount["reachable"] = True
                RIG.mount_detail = None
                RIG.mount["tracking"] = True       # OnStepX starts tracking on connect
                RIG.mount_connected_mono = time.monotonic()   # invalidates an earlier position sync
            RIG.publish("status", RIG.status())
            self._send_json({"kstars": True, "ekos": True, "mount": True, "camera": True})
            return
        if path == "/api/ekos/restart":
            with RIG.lock:
                RIG.restart_bodies.append(dict(body))
                mode = RIG.restart_mode
            if body.get("confirm") is not True:
                self._error(400, "confirm_required", "send {\"confirm\": true} to restart KStars")
                return
            refusals = {
                "sequence_running": "an Ekos sequence is running: stop it first (Image -> Stop sequence), or restart anyway",
                "phd2_guiding": "PHD2 is guiding: stop guiding first, or restart anyway",
                "restarting": "KStars is already restarting; wait for it to finish",
            }
            code = "kstars_restarting" if mode == "restarting" else mode
            hard = {
                "motion_busy": "the platform is moving: wait until it stops",
                "camera_busy": "the camera is exposing: wait for the frame to finish",
                "kstars_foreign": "KStars was started outside the app: close it first",
            }
            if RIG.usb_dead and body.get("force") is not True:   # the real server checks this first
                self._error(409, "usb_dead", USB_DEAD_RESTART, detail={"force": "restart anyway"})
                return
            if mode in hard:                           # never overridable with force
                self._error(409, mode, hard[mode])
                return
            if mode in refusals and not (body.get("force") is True and mode != "restarting"):
                self._error(409, code, refusals[mode])
                return
            self._slow("ekos/restart")
            if mode == "fail":
                self._error(503, "restart_failed", "KStars did not come back after the restart; try again in a moment")
                return
            RIG.ekos.update({"running": True, "connected": True})
            if RIG.mount_detail and ("Ekos" in RIG.mount_detail or "Restart KStars" in RIG.mount_detail):
                RIG.mount["reachable"] = True          # a fresh KStars + INDI is what "tap Restart KStars" asks for
                RIG.mount_detail = None
            RIG.publish("status", RIG.status())
            self._send_json({"kstars": True, "ekos": True, "mount": True, "camera": True, "profile": "ADP Platform",
                             "launched": True, "detail": "KStars restarted", "restarted": True})
            return
        if path == "/api/ekos/stop":
            RIG.ekos.update({"running": False, "connected": False})
            RIG.publish("status", RIG.status())
            self._send_json({"stopped": True})
            return
        if path == "/api/ekos/sequence":
            self._slow("ekos/sequence")
            q = body.get("quick") or {}
            entry = next((j for j in MOCK_SEQUENCE_JOBS
                          if body.get("file", "").endswith(f"/{j['name']}.esq")), None)
            jobs = [dict(q, type="Light")] if q else (list(entry["jobs"]) if entry else [])
            durations = [float(job["count"]) * (float(job["exposure_s"]) + 3.2) for job in jobs
                         if job.get("exposure_s") is not None and job.get("count") is not None]
            estimate = sum(durations) / 60 if durations else None
            needs_platform = any(str(job.get("type") or "").lower() not in ("dark", "flat", "bias")
                                 for job in jobs)
            with RIG.lock:
                RIG.sequence_bodies.append(dict(body))
                # Every unmet precondition for a Light run, exactly as the server collects them
                # (spec 3.3). Calibration-only sequences skip the mount, travel, position and guiding.
                items: list[dict] = []
                notes: list[dict] = []
                if needs_platform:
                    if not RIG.mount["reachable"]:
                        items.append({"code": "mount_unreachable", "severity": "warn",
                                      "message": "the mount is not reachable: Start Ekos or Reconnect mount"})
                    else:
                        if RIG.mount_error:
                            items.append({"code": "mount_error", "severity": "warn",
                                          "message": f"the mount reports: {RIG.mount_error} — tracking is off"})
                        elif not RIG.mount["tracking"]:
                            items.append({"code": "not_tracking", "severity": "warn",
                                          "message": "the mount is not tracking: turn tracking on (Mount screen)"})
                    position = RIG.position_status()
                    if not position["synced"]:
                        items.append({"code": "position_not_synced", "severity": "warn",
                                      "message": f"position not synced: {position['reason']} (Where am I → Sync Ekos)"})
                    left = RIG.travel_left_now()
                    if left is None:
                        items.append({"code": "travel_not_reset", "severity": "warn",
                                      "message": "the travel timer is not reset: tap Platform is at START"})
                    elif estimate is not None and estimate > left:
                        items.append({"code": "exceeds_travel", "severity": "warn",
                                      "message": f"the sequence needs about {estimate:.0f} min but only {left:.0f} min of "
                                                 "travel is left: shorten it, rewind the platform, or start anyway"})
                    if str((RIG.phd2 or {}).get("state") or "").lower() != "guiding":
                        notes.append({"code": "not_guiding", "severity": "info",
                                      "message": "PHD2 is not guiding (guiding is optional)"})
                    if RIG.night_alignment is None:
                        notes.append({"code": "no_alignment_tonight", "severity": "info",
                                      "message": "no polar-alignment result tonight (recommended before imaging)"})
            accepted = body.get("accept_warnings")          # true, or the reviewed warn codes (F6)
            unaccepted = [item["code"] for item in items
                          if accepted is not True and item["code"] not in (accepted if isinstance(accepted, list) else [])]
            if unaccepted:
                headline = f"{len(items)} thing{'s' if len(items) != 1 else ''} to fix before this sequence runs; you can start anyway"
                self._send_json({"error": {"code": "preconditions", "message": headline, "exit_code": None,
                                           "detail": {"items": items, "estimate_min": estimate, "left_min": left,
                                                      "unaccepted": unaccepted}}}, 409)
                return
            first = jobs[0] if jobs else {}
            frames = sum(int(job.get("count") or 0) for job in jobs) or q.get("count", 50)
            RIG.ekos["capture"] = {"state": "Running", "frame": 0, "of": frames, "percent": 0.0, "exposure_s": first.get("exposure_s", 60), "elapsed_s": 0, "remaining_s": None}
            RIG.publish("status", RIG.status())
            self._send_json({"state": "running", "sequence": {"estimate_min": None if estimate is None else round(estimate, 1)},
                             "notes": notes}, 202)
            return
        if path == "/api/ekos/sequence/stop":
            RIG.ekos["capture"]["state"] = "Aborted"
            RIG.publish("status", RIG.status())
            self._send_json({"stopped": True})
            return
        if path == "/api/phd2/start":
            RIG.start_calls["phd2"] += 1
            self._slow("phd2/start")
            if RIG.scenario == "startfail":
                self._error(503, "start_failed", "PHD2 exited during start (SIGABRT); try again in a moment")
                return
            RIG.phd2.update({"running": True, "state": "Looping"})
            RIG.publish("status", RIG.status()); self._send_json({"running": True, "state": "Looping"}); return
        if path == "/api/phd2/loop":
            self._slow("phd2/loop")
            RIG.phd2.update({"running": True, "state": "Looping"})
            RIG.publish("status", RIG.status()); self._send_json({"state": "Looping"}); return
        if path == "/api/phd2/find_star":
            self._slow("phd2/find_star")
            RIG.phd2.update({"running": True, "state": "Selected"})
            RIG.publish("status", RIG.status()); self._send_json({"star_selected": True}); return
        if path == "/api/phd2/guide":
            self._slow("phd2/guide")
            recalibrate = body.get("recalibrate", False)
            if not isinstance(recalibrate, bool):
                self._error(400, "bad_request", "recalibrate must be true or false")
                return
            with RIG.lock:
                RIG.guide_bodies.append(dict(body))
                RIG.phd2.update({"running": True, "state": "Guiding"})
                if recalibrate:
                    RIG.settle = {"state": "settling", "detail": "settling…", "rms_px": None, "status": None, "error": None, "at": utc_now()}
                elif (RIG.settle or {}).get("state") != "settled":
                    RIG.settle = {"state": "settled", "detail": "settled (0.6 px)", "rms_px": 0.6, "status": 0, "error": None, "at": utc_now()}
            if recalibrate:
                threading.Timer(4.0, RIG.settle_done).start()   # PHD2's SettleDone
            RIG.publish("status", RIG.status()); self._send_json({"state": "Guiding"}); return
        if path == "/api/phd2/stop":
            RIG.phd2.update({"running": False, "state": "Stopped"})
            RIG.publish("status", RIG.status()); self._send_json({"state": "Stopped"}); return
        if path == "/api/shutdown":
            if RIG.jobs and any(j["state"] in {"running", "queued", "waiting_input"} for j in RIG.jobs) or RIG.liveview or RIG.ekos.get("capture", {}).get("state") == "running":
                self._error(409, "shutdown_busy", "stop jobs, live view, and imaging before shutdown")
                return
            if RIG.shutdown_holders:
                self._error(409, "ssd_in_use", "SSD is in use", 2, {"holders": RIG.shutdown_holders})
                return
            self._send_json({"state": "shutting_down"})
            return
        if path == "/api/align/presets":
            preset = body.get("preset")
            if preset not in RIG.align_settings:
                self._error(400, "bad_request", "preset must be slew, watch, or align")
                return
            values = {key: body[key] for key in ("exposure", "gain", "offset", "frames", "interval", "bursts") if key in body}
            RIG.align_settings[preset].update(values)
            self._send_json({"preset": preset, "values": dict(RIG.align_settings[preset])})
            return
        self._error(404, "not_found", f"no mock route for {path}")

    def _finish_cycle(self, job):
        with RIG.condition:
            RIG.motion_lock = None
            RIG.mount_motion.update({"west": "Off", "east": "Off"})
            job["state"] = "waiting_input"; job["waiting_for"] = "cycle"
            job["result"] = {"cycle": 4, "pole_error_deg": 0.82, "advice": "RAISE the north end by 3 mm; swing the north end EAST by 5 mm."}
            job["log"] = job.get("log", "") + "cycle 4 complete\n"
            RIG._publish("job", job_event(job)); RIG._publish("status", RIG.status())

    def _finish_step(self, direction):
        with RIG.condition:
            RIG.mount_motion[direction] = "Off"
            RIG.motion_lock = None
            RIG._publish("status", RIG.status())

    def _finish_where(self, job, hint, fail):
        with RIG.condition:
            if fail:
                job_terminal(job, "failed", {"phase": "solving", "message": "No hinted solve within 10°; frame was not changed."}, "No hinted solve within 10°; frame was not changed.", 1)
            else:
                result = dict(WHERE_RESULT)
                result["hint_source"] = "blind" if hint == "blind" else "target M57"
                result["solve_s"] = 183.4 if hint == "blind" else 2.4
                job_terminal(job, "succeeded", result)
            RIG.liveview_paused = False
            if RIG.liveview:
                RIG._publish("liveview", liveview_event("resumed"))
    def _finish_whereami(self, job, hint, fail):
        self._finish_where(job, hint, fail)

    def _finish_job_event(self, job):
        RIG.publish("job", job_event(job))

    def do_PUT(self):
        self._error(405, "method_not_allowed", "method not allowed")


def main():
    parser = argparse.ArgumentParser(description="Serve the ADP web app and fake §5 API")
    parser.add_argument("--host", default="127.0.0.1", help="bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8099)
    parser.add_argument("--scenario", choices=("auto", "default", "slew", "watch", "timelapse", "focusfail", "focus", "mount", "monitor", "end", "whereami", "startfail", "night"), default="auto")
    args = parser.parse_args()
    RIG.scenario = args.scenario
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    server.daemon_threads = True
    print(f"ADP mock server: http://{args.host}:{args.port}/  (app root: {APP_ROOT}, scenario: {args.scenario})", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
