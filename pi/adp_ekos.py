#!/usr/bin/env python3
"""adp_ekos -- Ekos (KStars D-Bus), PHD2 (JSON-RPC + event stream) and Ekos MCP integration.

Wave-2 feature module for adp_app (``docs/specs/09-webapp-design.md`` sections 5.8, 5.3, 5.12,
3.6 and 7.5). ``register(app)`` wires these routes:

    POST /api/ekos/start             launch KStars if needed, setProfile, start, connectDevices,
                                     wait for the INDI mount + camera. 409 kstars_restarting while
                                     a Restart KStars runs
    POST /api/ekos/stop              Ekos.stop() (KStars stays open). A running live view is
                                     stopped first, through its own stop path, so the worker
                                     restores the camera and exits cleanly before INDI goes down
                                     and a normal Stop Ekos cannot raise the false indi_hung
                                     "tap Restart KStars" advice (N3, 2026-11-16 review); the
                                     answer carries "liveview" (the stop result, with
                                     "camera_free"/"restored" -- N7 -- or null)
    POST /api/ekos/restart           {"confirm": true[, "force": true]} -- a fresh KStars and
                                     indiserver instead of reusing a stuck or crashed one (libindi
                                     assertion in KStars, indiserver busy loop; bench 2026-11-13).
                                     Refusals "force" never overrides: 409 motion_busy while the
                                     motion lock is held or a hold/step is in flight (the lock is
                                     then held by the restart itself while KStars goes down), 409
                                     camera_busy while anything but this module's own sequence
                                     holds the camera lock (dragon-capture, live view, an align
                                     job). 409 sequence_running / phd2_guiding while a sequence
                                     runs (app-started or started inside Ekos/VNC) or PHD2 guides,
                                     unless "force" is true. 409 usb_dead (checked first, "force"
                                     overrides) while the core reports every USB device gone
                                     (H12: a fresh KStars finds no camera or mount; reboot the
                                     Pi). 409 kstars_starting while a Start Ekos
                                     runs. Ownership is decided before anything is sent: a KStars
                                     on the bus with neither a live adp-kstars unit nor a live
                                     app-launched child is 409 kstars_foreign ("KStars was started
                                     outside the app: close it in the desktop, then tap Start
                                     Ekos") with no D-Bus call and no kill; 503 systemd_unavailable
                                     when `systemctl --user` fails and so ownership is unknowable.
                                     Then: MOTION Off (best effort), Ekos.stop() if it answers
                                     (failure ignored), `systemctl --user
                                     stop adp-kstars` (SIGKILL when it ignores the stop) and
                                     `reset-failed` -- or, on the plain-child fallback, SIGTERM /
                                     SIGKILL to that child's process group -- then any indiserver
                                     that was a child of that KStars and outlived it, the camera
                                     lock of an app-started sequence is released, and the Start
                                     Ekos code path runs. Answers the Start Ekos result plus
                                     "restarted": true and "stopped": {ekos_stop, unit, child,
                                     indiserver_killed, camera_lock_released}. A KStars that the
                                     app did not start is never stopped or killed; one still on
                                     the bus after the stop is 409 kstars_foreign too. A second
                                     restart while one runs is 409 kstars_restarting.
                                     Start Ekos errors that a restart would cure (connectDevices
                                     timing out; any 503 while adp-kstars is failed) end with
                                     "tap Restart KStars"
    GET  /api/ekos/sequences         .esq files in ~/adp-sequences/ plus any extra folder; each
                                     entry carries jobs:[...] -- every <Job> of the file
    POST /api/ekos/sequence          {"file": "<path>"} or {"quick": {target, exposure_s, count,
                                     gain, offset}} -- quick writes a new .esq from the template
                                     (~/adp-sequences/template.esq, ADP_SEQUENCE_TEMPLATE; save it
                                     once in Ekos, B5) into the ~/adp-sequences/quick/ subfolder (H8:
                                     the picker never lists it; the newest 10 are kept there), never
                                     overwrites, then clearSequenceQueue +
                                     loadSequenceQueue + start; the camera lock is held while it runs.
                                     The run time is estimated as count x (exposure_s +
                                     FRAME_OVERHEAD_S = 3.2 s) over every job in the file and
                                     returned as sequence.estimate_min.  A Light sequence with an
                                     unmet precondition -- mount unreachable, mount error, tracking
                                     off, position not synced, travel not set at START, the run
                                     outlasting the travel, or (info only) no guiding / no alignment
                                     tonight -- is refused with 409 ``preconditions`` (error.detail =
                                     {"items":[{"code","message","severity"}], "estimate_min",
                                     "left_min", "unaccepted"}) unless the body has
                                     "accept_warnings": [the warn codes reviewed] (the phone) or
                                     true (scripts); a warn code not in the list refuses again; info
                                     items never refuse and come back top-level as ``notes``.
                                     ``allow_past_travel`` is gone (accept_warnings replaces it).
                                     A calibration-only sequence (every job Dark/Flat/Bias) skips the
                                     mount, travel, position and guiding checks.  Two refusals come
                                     first, for every frame type, and accept_warnings never overrides
                                     them: 409 ``ssd_unmounted`` when a job saves to the SSD and the
                                     SSD is absent or not answering (error.detail = {"items": [the
                                     one item], "ssd": "absent"|"stale"}), and 409
                                     ``sequence_running`` while a sequence runs, one started inside
                                     Ekos/VNC included (the start clears Ekos' queue).  A start whose
                                     target resolves sets the Where am I target under the
                                     night-start 3.5 rule (adp_whereami apply_sequence_target)
    POST /api/ekos/sequence/stop     Ekos/Capture.stop()
    GET  /api/ekos/last_frame        MCP image_last_info (last frame from any INDI client)
    POST /api/phd2/start             launch PHD2 if needed, set_profile, set_connected, loop
    POST /api/phd2/connect           set_connected true (no launch; the Guide screen "connect")
    POST /api/phd2/loop              loop
    POST /api/phd2/find_star         auto-select a guide star
    POST /api/phd2/guide             find_star + guide (settle 1.5 px / 10 s / 60 s), then waits
                                     for Guiding (or Calibrating, which leads to it);
                                     {"recalibrate": true} passes PHD2's recalibrate (default
                                     false; non-bool -> 400).  One at a time: a second
                                     request while it settles gets 409 busy
    POST /api/phd2/stop              stop_capture

Status providers: ``ekos`` (running, connected, capture progress, the live ``sequence`` and the
last run ``sequence_last``: name/target, frames of ``frames_planned``, ``ended_at`` and
``ended_state``) and ``phd2`` (state and RMS over the last 60 GuideStep events). Alerts per
section 3.6: PHD2 StarLost / guiding stopped, an Ekos sequence ending or aborting, and
``sequence_no_frame`` (F21: a started sequence that has written no frame within its exposure + 15 s
-- warned once per start). The camera lock is held for an app-started sequence and released when it
stops or ends; ``app.busy_check`` refuses shutdown while one runs. Section 7.5: only the
allowlisted MCP tools are ever called, STOP never depends on MCP or Ekos, and Sync Ekos counts only
after a read-back (``mount_sync_verify``).

F6 travel auto-stop: ``register`` also wires ``app.add_travel_stop_hook`` / ``add_travel_activity_probe``
for ``"sequence"`` (Ekos Capture stop / a running queue) and ``"guiding"`` (PHD2 ``stop_capture`` /
PHD2 guiding or calibrating), in that order, so the core can stop both at the travel deadline.

Launches (KStars, PHD2) go through the user manager: ``systemd-run --user --unit=adp-<app>`` starts a
transient unit, so the app gets the session's environment but not ``astrodragonpi-app``'s ambient
capabilities (PHD2 inherited the app's ``CAP_NET_BIND_SERVICE`` and aborted on the Pi, 2026-11-09), it
survives ``systemctl restart astrodragonpi-app`` (review C5), and systemd reaps it. ``ADP_SYSTEMD_RUN``
overrides the binary; without ``systemd-run`` the app falls back to a plain child. Launches are
single-flight and observed: a second Start while the unit is active (or, on the fallback path, while
our child is alive but not listening) gets 409 ``*_starting`` instead of a second instance, and an app
that dies during start gets 503 naming how it ended (e.g. ``PHD2 exited during start (SIGABRT); check
the PHD2 window and profile``) instead of waiting out the timeout.

Measured on the bench (KStars 3.8.4.1, read-only introspection 2026-11-08):

* ``/KStars/Ekos`` ``org.kde.kstars.Ekos``: ``setProfile(s)->b``, ``start()``, ``stop()``,
  ``connectDevices()``, ``getProfiles()->as``; properties ``ekosStatus``/``indiStatus`` (2 = Success).
* ``/KStars/Ekos/Capture`` ``org.kde.kstars.Ekos.Capture``: ``start(train)->s``, ``stop()``,
  ``abort(train)``, ``clearSequenceQueue()``, ``loadSequenceQueue(fileURL, train, isLead,
  targetName)->b`` (jobs are appended, so clear first), ``getSequenceQueueStatus()->s``,
  ``getProgressPercentage()``, ``getActiveJobID()``, ``getJobCount()``, ``getPendingJobCount()``,
  ``getJobState(id)``, ``getJobImageProgress(id)``, ``getJobImageCount(id)``,
  ``getJobExposureProgress(id)``, ``getJobExposureDuration(id)``, ``getPicturesDirectory()``.
* The optical train is named ``Primary``; ``train=""`` selects the main camera.
* ``.esq`` is XML: ``<SequenceQueue version='2.6'>`` with option elements and one or more
  ``<Job>`` elements; gain/offset ride in ``<Properties>`` as ``CCD_CONTROLS/Gain|Offset`` (this
  camera: ``CCD_CONTROLS`` exists, ``CCD_GAIN`` does not) or ``CCD_GAIN/GAIN`` + ``CCD_OFFSET/OFFSET``.
* MCP: ``http://127.0.0.1:8765/mcp``, JSON-RPC 2.0 POST, ``Authorization: Bearer <token>``,
  ``initialize`` once per client, one HTTP connection per call; the server sends no session id.
  ``image_last_info`` answers ``{available, camera, ccdTemp, dateObs, exposure, hfr, starCount,
  path, receivedAt, width, height}``; ``catalog_search`` answers ``{matches:[{name, type, ra, dec,
  magnitude}], truncated}`` with ``ra`` in hours. ``image_last_thumbnail`` fails on this KStars
  ("Failed to render FITS to image", B13), so the app never calls it: the Image screen's preview
  comes from the app's own ``/api/preview/*`` (F12).
* PHD2 2.6.14 sends ``AppState`` rarely, so the state is also derived from the specific events
  (``LoopingExposures`` → Looping, ``StartCalibration`` → Calibrating, ``StartGuiding``/``GuideStep``
  → Guiding, ``StarLost`` → LostLock, ``GuidingStopped``/``LoopingExposuresStopped`` → Stopped),
  mirroring ``Guider::GetExposedState``. ``find_star`` answers ``[x, y]``; the endpoint also
  exposes ``x``/``y``.

Every D-Bus method name is overridable with ``ADP_EKOS_METHOD_<KEY>`` (keys: PROFILES, SET_PROFILE,
START, STOP, CONNECT_DEVICES, CAPTURE_START, CAPTURE_STOP, CAPTURE_ABORT, CLEAR_SEQUENCE,
LOAD_SEQUENCE, QUEUE_STATUS, PROGRESS, ACTIVE_JOB, JOB_COUNT, PENDING_JOBS, JOB_STATE,
JOB_IMAGE_PROGRESS, JOB_IMAGE_COUNT, JOB_EXPOSURE_PROGRESS, JOB_EXPOSURE_DURATION, REMAINING,
ACTIVE_REMAINING, PICTURES_DIR, MAIN_CAMERA). Bench check **B3** decides the start path
(setProfile/start/connectDevices), **B5** the sequence path (loadSequenceQueue/start/progress).
Fallbacks behind flags: ``ADP_EKOS_DBUS=0`` disables D-Bus (process checks for status, VNC for
starting), ``ADP_EKOS_PROGRESS=dbus|dir|auto`` picks progress from D-Bus or the capture directory.

Environment overrides: ``ADP_EKOS_DBUS``, ``ADP_EKOS_DBUS_SEND``, ``ADP_EKOS_DBUS_DEST``,
``ADP_EKOS_OBJECT``, ``ADP_EKOS_CAPTURE_OBJECT``, ``ADP_EKOS_IFACE``, ``ADP_EKOS_CAPTURE_IFACE``,
``ADP_EKOS_PROFILE``, ``ADP_EKOS_TRAIN``, ``ADP_EKOS_BUS``, ``ADP_EKOS_DISPLAY``, ``ADP_KSTARS_BIN``,
``ADP_EKOS_KSTARS_WAIT``, ``ADP_EKOS_CONNECT_WAIT``, ``ADP_EKOS_INDI_WAIT``, ``ADP_EKOS_POLL_S``,
``ADP_EKOS_MCP_INTERVAL``, ``ADP_EKOS_IDLE_INTERVAL``, ``ADP_EKOS_CAPTURE_INTERVAL``,
``ADP_EKOS_PROGRESS``, ``ADP_EKOS_CAPTURE_DIR``, ``ADP_SEQUENCES_DIR``, ``ADP_SEQUENCE_DIRS``,
``ADP_SEQUENCE_TEMPLATE``, ``ADP_MCP_URL``, ``ADP_MCP_TOKENS``, ``ADP_PHD2_BIN``, ``ADP_PHD2_HOST``,
``ADP_PHD2_PORT``, ``ADP_PHD2_PROFILE``, ``ADP_PHD2_ARGS``, ``ADP_PHD2_SETTLE_PIXELS``,
``ADP_PHD2_SETTLE_TIME``, ``ADP_PHD2_SETTLE_TIMEOUT``, ``ADP_PHD2_LAUNCH_WAIT``, ``ADP_SYSTEMCTL``
(the ``systemctl`` to use), ``ADP_SYSTEMD_RUN`` (the ``systemd-run`` to use; empty string forces the
plain-child fallback).

Exports used by other feature modules (no register() needed; env config applies):
``mcp_call(tool, args=None, *, full=False)``, ``mcp_call_content(...)``, ``mcp_available()``,
``mount_coords(app=None)``, ``catalog_search(query)``, ``capture_dir(app=None)``,
``mount_sync_verify(app, ra_h, dec_deg, *, tolerance_deg=0.1, timeout=10.0)`` and
``phd2_reconnect(app=None)`` (used by the mount reconnect route; never raises; a PHD2 that is
only looping has its loop stopped for the reconnect and restarted after it, and ``detail`` says so).
"""
from __future__ import annotations

import http.client
import importlib
import json
import logging
import math
import os
import re
import shutil
import signal
import socket
import stat
import subprocess
import threading
import time
import xml.etree.ElementTree as ET
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

import adp_app
from adp_app import ApiError

LOG = logging.getLogger("adp_app.ekos")

# --- constants --------------------------------------------------------------------------------------

ALLOWED_MCP_TOOLS = frozenset({
    "ekos_status", "image_last_info", "catalog_search",
    "mount_coords", "mount_sync",
})
MCP_FULL_TOKEN_TOOLS = frozenset({"mount_sync"})

DEFAULT_MCP_URL = "http://127.0.0.1:8765/mcp"
DEFAULT_TOKENS_PATH = Path.home() / ".config" / "astrodragonpi" / "ekos-mcp.json"
DEFAULT_SEQUENCES_DIR = Path.home() / "adp-sequences"
QUICK_SEQUENCES_SUBDIR = "quick"      # H8: quick-*.esq live in a subfolder, never in the picker
QUICK_SEQUENCES_KEEP = 10             # H8: how many quick-*.esq the subfolder keeps (newest by mtime)
DEFAULT_SEQUENCE_TEMPLATE = "template.esq"
DEFAULT_KSTARS_SEQUENCES = Path.home() / ".local" / "share" / "kstars"
DEFAULT_PROFILE = "ADP Platform"
DEFAULT_DISPLAY = ":0"
DEFAULT_BUS_FALLBACK = "unix:path=/run/user/1000/bus"
DEFAULT_KSTARS_BIN = "kstars"
KSTARS_UNIT = "adp-kstars"            # the transient user unit _ensure_launched("kstars", ...) starts
DEFAULT_PHD2_BIN = "phd2"
DEFAULT_PHD2_PROFILE = "asi120mm"
DEFAULT_CAPTURE_STATES = {
    0: "Idle", 1: "In Progress", 2: "Capturing", 3: "Pause Planned", 4: "Paused", 5: "Suspended",
    6: "Aborted", 7: "Waiting", 8: "Image Received", 9: "Dithering", 10: "Focusing",
    11: "Filter Focus", 12: "Changing Filter", 13: "Guider Settling", 14: "Setting Temperature",
    15: "Setting Rotator", 16: "Aligning", 17: "Calibrating", 18: "Meridian Flip", 19: "Complete",
}
QUEUE_STATUSES = ("Invalid", "Idle", "Running", "Paused", "Suspended", "Aborted", "Error", "Complete")
ACTIVE_QUEUE_STATUSES = ("Running", "Paused", "Suspended")
DBUS_SUCCESS = 2                       # Ekos::CommunicationStatus: Idle=0, Pending=1, Success=2, Error=3
STAR_LOST_ALERT_S = 60.0
# Advice appended to PHD2's own messages (bench 2026-11-17). The ASI120MM dropped out every
# 20-30 s on a hub port and on a Pi socket alike, and PHD2 stopped looping by itself; a reboot
# cured it on the same cable. PHD2 reaches the mount through the INDI server that Ekos runs, so
# connecting its equipment before Start Ekos fails on the mount.
PHD2_CAMERA_LOST_HINT = ("PHD2 retries by itself; if this keeps happening, stop guiding and reboot "
                         "the Pi (End -> Shut down Pi, then power it on); still dropping: try "
                         "another USB cable for the guide camera")
PHD2_MOUNT_CONNECT_HINT = ("tap Start Ekos first (PHD2 reaches the mount through the INDI server "
                           "Ekos runs), then Start PHD2 again")
STOP_ALERT_GRACE_S = 15.0
EKOS_READY_GRACE_S = 5.0          # Start Ekos: KStars already up, Ekos object not yet
FIRST_FRAME_GRACE_S = 15.0        # F21: no first frame after exposure + this -> sequence_no_frame
FRAME_OVERHEAD_S = 3.2            # measured per-frame overhead on the Pi (download + save to the SSD,
                                  # SV705C, bench 2026-11-15: frames every 8.1 s at 5 s, 13.1-13.2 s at
                                  # 10 s, 33.2-33.3 s at 30 s): a sequence takes count x (exposure + this)
CALIBRATION_FRAME_TYPES = ("dark", "flat", "bias")   # these do not need the platform's travel
RESTART_HINT = "tap Restart KStars"
RESTART_DBUS_STOP_S = 5.0         # restart: Ekos.stop() over D-Bus gets this long (it may be hung)
RESTART_UNIT_STOP_S = 15.0        # restart: `systemctl --user stop adp-kstars` gets this long...
RESTART_KILL_WAIT_S = 5.0         # ...then SIGKILL, and each kill is given this long to take effect
RESTART_DOWN_WAIT_S = 10.0        # restart: KStars must be off the session bus within this
SEQUENCE_SSD_WAIT_S = 5.0         # sequence start: wait this long for the SSD to answer
# A sequence that saves to the SSD is refused in these app.storage.ssd_state() states: Ekos would
# fail every save on the bare mount point.
SSD_REFUSALS = {
    "absent": ("the SSD is not mounted, so Ekos could not save any frame: check the SSD's USB cable, "
               "then start the sequence again"),
    "stale": ("the SSD is not answering, so Ekos could not save any frame: wait a minute and start "
              "again; if it stays like this, check the SSD's USB cable and reboot the Pi"),
}
SYNC_RA_LIMIT_DEG = 5.0           # sync read-back: the RA reading itself is never further off than this
PHD2_LOOP_STOP_WAIT_S = 5.0       # phd2_reconnect: wait for PHD2 to leave Looping after stop_capture
DIR_SCAN_LIMIT = 20000
RMS_STEPS = 60

# PHD2 states that mean guiding is active (lower-cased); LostLock still means PHD2 is guiding the
# mount while it looks for the star, so the travel auto-stop must stop it too.
PHD2_GUIDING_STATES = adp_app.PHD2_GUIDING_STATES

# Environment keys the desktop session exports through ``systemctl --user show-environment``, layered
# over ``os.environ`` for the plain-child fallback in ``_launch``. GTK_*/KDE_* are taken by prefix.
# The systemd path needs none of this: a ``systemd-run --user`` unit already inherits the user
# manager's environment (the app itself also reaps the fallback child on every poll).
SESSION_ENV_KEYS = frozenset({
    "DISPLAY", "XAUTHORITY", "XDG_DATA_DIRS", "XDG_CONFIG_DIRS", "XDG_CURRENT_DESKTOP",
    "XDG_SESSION_TYPE", "XDG_SESSION_ID", "XDG_SEAT", "XDG_VTNR", "XDG_RUNTIME_DIR",
    "DESKTOP_SESSION", "SESSION_MANAGER", "ICEAUTHORITY", "DBUS_SESSION_BUS_ADDRESS",
    "LANG", "LANGUAGE", "LC_ALL", "LC_CTYPE", "LC_MESSAGES", "LC_NUMERIC", "LC_TIME",
    "PATH", "HOME", "USER", "LOGNAME", "SHELL", "TERM", "XAUTHLOCALHOSTNAME",
})
SESSION_ENV_PREFIXES = ("GTK", "KDE")

DBUS_METHOD_DEFAULTS = {
    "profiles": "getProfiles",
    "set_profile": "setProfile",
    "start": "start",
    "stop": "stop",
    "connect_devices": "connectDevices",
    "capture_start": "start",
    "capture_stop": "stop",
    "capture_abort": "abort",
    "clear_sequence": "clearSequenceQueue",
    "load_sequence": "loadSequenceQueue",
    "queue_status": "getSequenceQueueStatus",
    "progress": "getProgressPercentage",
    "active_job": "getActiveJobID",
    "job_count": "getJobCount",
    "pending_jobs": "getPendingJobCount",
    "job_state": "getJobState",
    "job_image_progress": "getJobImageProgress",
    "job_image_count": "getJobImageCount",
    "job_exposure_progress": "getJobExposureProgress",
    "job_exposure_duration": "getJobExposureDuration",
    "remaining": "getOverallRemainingTime",
    "active_remaining": "getActiveJobRemainingTime",
    "pictures_dir": "getPicturesDirectory",
    "main_camera": "mainCameraDeviceName",
}

PHD2_STATES = ("Stopped", "Selected", "Calibrating", "Guiding", "LostLock", "Paused", "Looping")

# PHD2 2.6.14 sends AppState rarely (catch-up and major transitions), so the state is also derived
# from the specific events (measured with the simulator, 2026-11-08): the mapping mirrors
# Guider::GetExposedState() in guider.cpp.
PHD2_EVENT_STATES = {
    "LoopingExposures": "Looping",
    "LoopingExposuresStopped": "Stopped",
    "StarSelected": "Selected",
    "StartCalibration": "Calibrating",
    "Calibrating": "Calibrating",
    "CalibrationComplete": "Selected",
    "CalibrationFailed": "Selected",
    "CalibrationDataFlipped": "Selected",
    "StartGuiding": "Guiding",
    "GuideStep": "Guiding",
    "Settling": "Guiding",
    "SettleBegin": "Guiding",
    "GuidingDithered": "Guiding",
    "StarLost": "LostLock",
    "GuidingStopped": "Stopped",
    "Paused": "Paused",
    "Resumed": "Guiding",
}


def _one_line(text) -> str:
    return " ".join(str(text).splitlines())


def _round(value, digits=3):
    if value is None:
        return None
    try:
        return round(float(value), digits)
    except (TypeError, ValueError):
        return None


def _slug(text: str, fallback: str = "quick") -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", str(text or "").strip()).strip("-._")
    return cleaned[:48] or fallback


def _ra_deg(ra_h) -> float | None:
    try:
        return float(ra_h) * 15.0 % 360.0
    except (TypeError, ValueError):
        return None


def _coords_match(ra_h, dec_deg, want_ra_h, want_dec_deg, tolerance_deg: float) -> bool:
    """Both axes within tolerance on the sky; RA compares in degrees with 360-degree wrap.

    The RA difference is scaled by cos(Dec): at Dec 89 one arcsecond on the sky is 57 of RA. Next to
    the pole that alone would accept any RA, so a mount that ignored a sync (or sits 12 h off) would
    pass: the unscaled RA difference must also stay within ``SYNC_RA_LIMIT_DEG``.
    """
    ra = _ra_deg(ra_h)
    want_ra = _ra_deg(want_ra_h)
    if ra is None or want_ra is None:
        return False
    try:
        dec = float(dec_deg)
        want_dec = float(want_dec_deg)
    except (TypeError, ValueError):
        return False
    delta_ra = abs(ra - want_ra)
    delta_ra = min(delta_ra, 360.0 - delta_ra)
    on_sky_ra = delta_ra * abs(math.cos(math.radians(want_dec)))
    return (on_sky_ra <= tolerance_deg and delta_ra <= max(tolerance_deg, SYNC_RA_LIMIT_DEG)
            and abs(dec - want_dec) <= tolerance_deg)


# --- configuration ----------------------------------------------------------------------------------

@dataclass
class EkosConfig:
    """adp_ekos settings; ``from_env`` reads the ``ADP_*`` overrides (tests pass an environ dict)."""

    dbus_enabled: bool = True
    dbus_send: str = "dbus-send"
    dbus_dest: str = "org.kde.kstars"
    ekos_object: str = "/KStars/Ekos"
    capture_object: str = "/KStars/Ekos/Capture"
    ekos_iface: str = "org.kde.kstars.Ekos"
    capture_iface: str = "org.kde.kstars.Ekos.Capture"
    profile: str = DEFAULT_PROFILE
    train: str = ""
    bus_address: str | None = None
    display: str = DEFAULT_DISPLAY
    kstars_bin: str = DEFAULT_KSTARS_BIN
    kstars_proc: str = "kstars"
    kstars_wait_s: float = 45.0
    connect_wait_s: float = 90.0
    indi_wait_s: float = 20.0
    dbus_timeout_s: float = 15.0
    poll_s: float = 2.0
    ekos_interval_s: float = 15.0
    ekos_idle_interval_s: float = 60.0
    capture_interval_s: float = 2.0
    progress_mode: str = "auto"            # auto | dbus | dir
    capture_dir_override: Path | None = None
    sequences_dir: Path = DEFAULT_SEQUENCES_DIR
    sequence_dirs: tuple[Path, ...] = ()
    template: Path = DEFAULT_SEQUENCES_DIR / DEFAULT_SEQUENCE_TEMPLATE
    mcp_url: str = DEFAULT_MCP_URL
    mcp_tokens: Path = DEFAULT_TOKENS_PATH
    mcp_timeout_s: float = 10.0
    phd2_bin: str = DEFAULT_PHD2_BIN
    phd2_host: str = "127.0.0.1"
    phd2_port: int = 4400
    phd2_profile: str = DEFAULT_PHD2_PROFILE
    phd2_args: tuple[str, ...] = ()
    phd2_settle_pixels: float = 1.5
    phd2_settle_time: int = 10
    phd2_settle_timeout: int = 60
    phd2_launch_wait_s: float = 30.0
    methods: dict = field(default_factory=lambda: dict(DBUS_METHOD_DEFAULTS))

    @classmethod
    def from_env(cls, environ=None) -> "EkosConfig":
        env = os.environ if environ is None else environ

        def text(name, default=None):
            value = env.get(name)
            return default if value is None or value == "" else value

        def number(name, default):
            try:
                return type(default)(env[name])
            except (KeyError, ValueError, TypeError):
                return default

        def flag(name, default=True):
            value = str(env.get(name, "")).strip().lower()
            if not value:
                return default
            return value in ("1", "true", "yes", "on")

        sequences_dir = Path(text("ADP_SEQUENCES_DIR", str(DEFAULT_SEQUENCES_DIR))).expanduser()
        dirs = [sequences_dir]
        for chunk in str(text("ADP_SEQUENCE_DIRS", "")).split(":"):
            chunk = chunk.strip()
            if chunk:
                dirs.append(Path(chunk).expanduser())
        if DEFAULT_KSTARS_SEQUENCES not in dirs:
            dirs.append(DEFAULT_KSTARS_SEQUENCES)
        methods = dict(DBUS_METHOD_DEFAULTS)
        for key in list(methods):
            methods[key] = text(f"ADP_EKOS_METHOD_{key.upper()}", methods[key])
        capture_dir = text("ADP_EKOS_CAPTURE_DIR", "")
        return cls(
            dbus_enabled=flag("ADP_EKOS_DBUS", True),
            dbus_send=text("ADP_EKOS_DBUS_SEND", "dbus-send"),
            dbus_dest=text("ADP_EKOS_DBUS_DEST", "org.kde.kstars"),
            ekos_object=text("ADP_EKOS_OBJECT", "/KStars/Ekos"),
            capture_object=text("ADP_EKOS_CAPTURE_OBJECT", "/KStars/Ekos/Capture"),
            ekos_iface=text("ADP_EKOS_IFACE", "org.kde.kstars.Ekos"),
            capture_iface=text("ADP_EKOS_CAPTURE_IFACE", "org.kde.kstars.Ekos.Capture"),
            profile=text("ADP_EKOS_PROFILE", DEFAULT_PROFILE),
            train=text("ADP_EKOS_TRAIN", ""),
            bus_address=text("ADP_EKOS_BUS", None),
            display=text("ADP_EKOS_DISPLAY", DEFAULT_DISPLAY),
            kstars_bin=text("ADP_KSTARS_BIN", DEFAULT_KSTARS_BIN),
            kstars_proc=text("ADP_EKOS_KSTARS_PROC", "kstars"),
            kstars_wait_s=number("ADP_EKOS_KSTARS_WAIT", 45.0),
            connect_wait_s=number("ADP_EKOS_CONNECT_WAIT", 90.0),
            indi_wait_s=number("ADP_EKOS_INDI_WAIT", 20.0),
            dbus_timeout_s=number("ADP_EKOS_DBUS_TIMEOUT", 15.0),
            poll_s=number("ADP_EKOS_POLL_S", 2.0),
            ekos_interval_s=number("ADP_EKOS_MCP_INTERVAL", 15.0),
            ekos_idle_interval_s=number("ADP_EKOS_IDLE_INTERVAL", 60.0),
            capture_interval_s=number("ADP_EKOS_CAPTURE_INTERVAL", 2.0),
            progress_mode=text("ADP_EKOS_PROGRESS", "auto"),
            capture_dir_override=Path(capture_dir).expanduser() if capture_dir else None,
            sequences_dir=sequences_dir,
            sequence_dirs=tuple(dirs),
            template=Path(text("ADP_SEQUENCE_TEMPLATE", str(sequences_dir / DEFAULT_SEQUENCE_TEMPLATE))).expanduser(),
            mcp_url=text("ADP_MCP_URL", DEFAULT_MCP_URL),
            mcp_tokens=Path(text("ADP_MCP_TOKENS", str(DEFAULT_TOKENS_PATH))).expanduser(),
            mcp_timeout_s=number("ADP_MCP_TIMEOUT", 10.0),
            phd2_bin=text("ADP_PHD2_BIN", DEFAULT_PHD2_BIN),
            phd2_host=text("ADP_PHD2_HOST", "127.0.0.1"),
            phd2_port=int(number("ADP_PHD2_PORT", 4400)),
            phd2_profile=text("ADP_PHD2_PROFILE", DEFAULT_PHD2_PROFILE),
            phd2_args=tuple(str(text("ADP_PHD2_ARGS", "")).split()),
            phd2_settle_pixels=number("ADP_PHD2_SETTLE_PIXELS", 1.5),
            phd2_settle_time=int(number("ADP_PHD2_SETTLE_TIME", 10)),
            phd2_settle_timeout=int(number("ADP_PHD2_SETTLE_TIMEOUT", 60)),
            phd2_launch_wait_s=number("ADP_PHD2_LAUNCH_WAIT", 30.0),
            methods=methods,
        )


# --- D-Bus via dbus-send ----------------------------------------------------------------------------

class DbusError(RuntimeError):
    """dbus-send failed (no bus, no name owner, unknown method, timeout)."""


def parse_dbus_reply(text: str) -> list:
    """Parse the value lines of a ``dbus-send --print-reply`` reply into Python values."""
    lines = [line.rstrip() for line in (text or "").splitlines()]
    index = 0
    while index < len(lines) and not lines[index].strip().startswith(("method return", "signal")):
        index += 1
    if index < len(lines):
        index += 1
    return _parse_dbus_values(lines, index)[0]


def _parse_dbus_values(lines: list[str], index: int) -> tuple[list, int]:
    values: list = []
    while index < len(lines):
        line = lines[index].strip()
        index += 1
        if not line:
            continue
        if line == "]":
            return values, index
        if line.endswith("["):
            inner, index = _parse_dbus_values(lines, index)
            values.append(inner)
            continue
        if line.startswith("array of "):            # "array of string" etc.
            continue
        if line.startswith("dict entry("):
            # {"key": value}: key on the next line, value after it; only used by properties
            continue
        if line.startswith("string "):
            raw = line[len("string "):].strip()
            if raw.startswith('"') and raw.endswith('"'):
                raw = raw[1:-1]
            values.append(raw)
        elif line.startswith(("boolean ",)):
            values.append(line.split(None, 1)[1].strip() == "true")
        elif line.startswith(("int16 ", "int32 ", "int64 ", "uint16 ", "uint32 ", "uint64 ", "byte ")):
            try:
                values.append(int(line.split(None, 1)[1]))
            except (IndexError, ValueError):
                values.append(None)
        elif line.startswith("double "):
            try:
                values.append(float(line.split(None, 1)[1]))
            except (IndexError, ValueError):
                values.append(None)
        elif line.startswith("variant "):
            # "variant  string \"...\"" / "variant  int32 2" -> reparse the remainder
            rest = line[len("variant"):].strip()
            inner, _ = _parse_dbus_values([rest], 0)
            values.extend(inner)
        elif line.endswith("}") or line in ("}",):
            return values, index
        # anything else (struct, unknown): ignored
    return values, index


def parse_properties(text: str) -> dict:
    """Parse a ``GetAll`` reply into {name: value} (dict entries with scalar or array values)."""
    props: dict = {}
    lines = [line.rstrip() for line in (text or "").splitlines()]
    index = 0
    while index < len(lines):
        line = lines[index].strip()
        index += 1
        if not line.startswith("dict entry("):
            continue
        block: list[str] = []
        depth = 1
        while index < len(lines) and depth > 0:
            entry = lines[index].strip()
            index += 1
            if entry == "dict entry(" or entry.endswith("("):
                depth += 1
                continue
            if entry == ")":
                depth -= 1
                if depth == 0:
                    break
                continue
            block.append(entry)
        if not block or not block[0].startswith('string "'):
            continue
        name = block[0][len("string "):].strip()[1:-1]
        value = None
        for position, entry in enumerate(block):
            if not entry.startswith("variant"):
                continue
            rest = entry[len("variant"):].strip()
            if "[" in rest:
                joined = "\n".join([rest, *block[position + 1:]])
                values, _ = _parse_dbus_values(joined.splitlines(), 0)
            else:
                values, _ = _parse_dbus_values([rest], 0)
            value = values[0] if values else None
            break
        props[name] = value
    return props


class DbusClient:
    """One-shot ``dbus-send`` calls against the desktop session bus."""

    def __init__(self, config: EkosConfig):
        self.config = config
        self._bus_lock = threading.Lock()
        self._bus: str | None = None

    def available(self) -> bool:
        if not self.config.dbus_enabled:
            return False
        return bool(shutil.which(self.config.dbus_send)
                    or Path(self.config.dbus_send).is_file())

    def bus_address(self) -> str:
        with self._bus_lock:
            if self._bus:
                return self._bus
            if self.config.bus_address:
                self._bus = self.config.bus_address
            elif os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
                self._bus = os.environ["DBUS_SESSION_BUS_ADDRESS"]
            else:
                self._bus = self._bus_from_proc() or DEFAULT_BUS_FALLBACK
            return self._bus

    def _bus_from_proc(self) -> str | None:
        """Find the desktop session bus from a running KStars process (Linux; bench helper)."""
        proc = Path("/proc")
        if not proc.is_dir():
            return None
        try:
            entries = list(proc.iterdir())[:2000]
        except OSError:
            return None
        for entry in entries:
            if not entry.name.isdigit():
                continue
            try:
                cmdline = (entry / "cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")
            except OSError:
                continue
            if self.config.kstars_proc not in cmdline:
                continue
            try:
                environ = (entry / "environ").read_bytes().decode("utf-8", "replace")
            except OSError:
                continue
            for chunk in environ.split("\0"):
                if chunk.startswith("DBUS_SESSION_BUS_ADDRESS="):
                    return chunk.split("=", 1)[1]
        return None

    def call_text(self, object_path: str, interface: str, method: str, args=(), *, dest=None,
                  timeout: float | None = None) -> str:
        """Run dbus-send; return its raw stdout."""
        if not self.config.dbus_enabled:
            raise DbusError("D-Bus is disabled (ADP_EKOS_DBUS=0)")
        argv = [self.config.dbus_send, "--print-reply", f"--dest={dest or self.config.dbus_dest}",
                object_path, f"{interface}.{method}"]
        for kind, value in args:
            if kind == "string":
                argv.append(f"string:{value}")
            elif kind == "boolean":
                argv.append(f"boolean:{'true' if value else 'false'}")
            elif kind == "int32":
                argv.append(f"int32:{int(value)}")
            elif kind == "uint32":
                argv.append(f"uint32:{int(value)}")
            elif kind == "double":
                argv.append(f"double:{float(value)}")
            else:
                raise ValueError(f"unsupported dbus argument kind {kind!r}")
        env = dict(os.environ)
        env["DBUS_SESSION_BUS_ADDRESS"] = self.bus_address()
        try:
            proc = subprocess.run(argv, capture_output=True, text=True, env=env,
                                  timeout=timeout if timeout is not None else self.config.dbus_timeout_s)
        except subprocess.TimeoutExpired:
            raise DbusError(f"dbus-send {method} timed out") from None
        except OSError as exc:
            raise DbusError(f"cannot run {self.config.dbus_send}: {exc}") from None
        if proc.returncode != 0:
            raise DbusError(_one_line(proc.stderr) or f"dbus-send {method} failed")
        return proc.stdout

    def call(self, object_path: str, interface: str, method: str, args=(), *, dest=None,
             timeout: float | None = None) -> list:
        """Run dbus-send; return the parsed reply values ([] when the method returns nothing)."""
        return parse_dbus_reply(self.call_text(object_path, interface, method, args, dest=dest,
                                               timeout=timeout))

    def name_has_owner(self, name: str) -> bool:
        values = self.call("/org/freedesktop/DBus", "org.freedesktop.DBus", "NameHasOwner",
                           [("string", name)], dest="org.freedesktop.DBus", timeout=5.0)
        return bool(values and values[0])

    def property(self, object_path: str, interface: str, name: str, *, timeout: float | None = None):
        """One ``org.freedesktop.DBus.Properties.Get`` (scalar values)."""
        values = self.call(object_path, "org.freedesktop.DBus.Properties", "Get",
                           [("string", interface), ("string", name)], timeout=timeout)
        return values[0] if values else None

    def properties(self, object_path: str, interface: str) -> dict:
        text = self.call_text(object_path, "org.freedesktop.DBus.Properties", "GetAll",
                              [("string", interface)])
        return parse_properties(text)


# --- MCP client -------------------------------------------------------------------------------------

class McpError(RuntimeError):
    """An Ekos MCP call failed; ``kind`` is one of token, unavailable, tool, protocol."""

    def __init__(self, message: str, *, kind: str = "unavailable", status: int | None = None):
        super().__init__(message)
        self.kind = kind
        self.status = status


class MCPClient:
    """KStars' Ekos MCP over HTTP: one connection per call, initialize once, client allowlist."""

    def __init__(self, config: EkosConfig):
        self.config = config
        self._lock = threading.Lock()
        self._initialized = False
        self._server_info: dict | None = None
        self._next_id = 1
        self._last_ok: float | None = None
        self._last_error: str | None = None
        self._read_fallback_warned = False

    # tokens
    def tokens(self) -> dict:
        try:
            data = json.loads(Path(self.config.mcp_tokens).read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise McpError(f"Ekos MCP token file is missing ({self.config.mcp_tokens})",
                           kind="token") from None
        except (OSError, ValueError) as exc:
            raise McpError(f"cannot read the Ekos MCP token file: {_one_line(exc)}", kind="token") from None
        if not isinstance(data, dict):
            raise McpError("the Ekos MCP token file is not a JSON object", kind="token")
        return data

    def _token(self, *, full: bool) -> str:
        data = self.tokens()
        if full:
            token = str(data.get("full_token") or "")
            if not token:
                raise McpError("the Ekos MCP full token is missing (needed for Sync Ekos)", kind="token")
            return token
        token = str(data.get("read_only_token") or "")
        if token:
            return token
        token = str(data.get("full_token") or "")
        if token:
            if not self._read_fallback_warned:
                self._read_fallback_warned = True
                LOG.warning("read_only_token is empty; using the full token for read-only MCP calls "
                            "(copy the read-only token per B13)")
            return token
        raise McpError("the Ekos MCP read-only token is missing", kind="token")

    # HTTP
    def _request(self, payload: dict, token: str) -> dict:
        parts = urlsplit(self.config.mcp_url)
        host = parts.hostname or "127.0.0.1"
        port = parts.port or 80
        path = parts.path or "/mcp"
        body = json.dumps(payload).encode("utf-8")
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json",
                   "Accept": "application/json, text/event-stream"}
        conn = http.client.HTTPConnection(host, port, timeout=self.config.mcp_timeout_s)
        try:
            conn.request("POST", path, body=body, headers=headers)
            response = conn.getresponse()
            raw = response.read()
            status = response.status
            ctype = (response.getheader("Content-Type") or "").lower()
        except OSError as exc:
            raise McpError(f"Ekos MCP is unreachable: {_one_line(exc)}", kind="unavailable") from None
        finally:
            conn.close()
        if status == 401:
            raise McpError("Ekos MCP token changed — copy it again", kind="token", status=401)
        if status != 200:
            raise McpError(f"Ekos MCP returned HTTP {status}", kind="protocol", status=status)
        text = raw.decode("utf-8", "replace")
        if "text/event-stream" in ctype or text.lstrip().startswith(("event:", "data:")):
            data_lines = [line[5:].strip() for line in text.splitlines() if line.startswith("data:")]
            if not data_lines:
                raise McpError("Ekos MCP sent an empty event stream", kind="protocol")
            text = data_lines[-1]
        try:
            parsed = json.loads(text)
        except ValueError:
            raise McpError("Ekos MCP sent invalid JSON", kind="protocol") from None
        if not isinstance(parsed, dict):
            raise McpError("Ekos MCP sent a non-object reply", kind="protocol")
        return parsed

    def _call_rpc(self, method: str, params: dict | None, token: str) -> dict:
        with self._lock:
            request_id = self._next_id
            self._next_id += 1
        payload = {"jsonrpc": "2.0", "id": request_id, "method": method}
        if params is not None:
            payload["params"] = params
        reply = self._request(payload, token)
        if isinstance(reply.get("error"), dict):
            raise McpError(str(reply["error"].get("message") or "MCP error"), kind="protocol")
        if "result" not in reply:
            raise McpError("Ekos MCP reply has no result", kind="protocol")
        return reply

    def initialize(self, *, force: bool = False) -> dict:
        with self._lock:
            if self._initialized and not force:
                return self._server_info or {}
        token = self._token(full=False)
        reply = self._call_rpc("initialize", {
            "protocolVersion": "2025-03-26", "capabilities": {},
            "clientInfo": {"name": "adp-app", "version": "1.0"},
        }, token)
        info = reply.get("result") or {}
        with self._lock:
            self._initialized = True
            self._server_info = info
        return info

    # tool calls
    def call_content(self, tool: str, args: dict | None = None, *, full: bool = False) -> dict:
        """Raw MCP ``tools/call`` result: {"content": [...], "isError": bool}."""
        if tool not in ALLOWED_MCP_TOOLS:
            raise McpError(f"MCP tool {tool!r} is not allowlisted", kind="tool")
        if tool in MCP_FULL_TOKEN_TOOLS:
            full = True
        self.initialize()
        token = self._token(full=full)
        reply = self._call_rpc("tools/call", {"name": tool, "arguments": args or {}}, token)
        result = reply.get("result")
        if not isinstance(result, dict):
            raise McpError(f"MCP tool {tool} returned no result", kind="protocol")
        with self._lock:
            self._last_ok = time.monotonic()
            self._last_error = None
        return result

    def call(self, tool: str, args: dict | None = None, *, full: bool = False) -> dict:
        """The tool's own result: the JSON carried by its first text content item."""
        result = self.call_content(tool, args, full=full)
        content = result.get("content") or []
        text = ""
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                text = str(item.get("text") or "")
                break
        if result.get("isError"):
            raise McpError(f"MCP tool {tool} failed: {_one_line(text) or 'unknown error'}", kind="tool")
        if not text:
            return {}
        try:
            parsed = json.loads(text)
        except ValueError:
            return {"text": text}
        return parsed if isinstance(parsed, dict) else {"value": parsed}

    def available(self, *, max_age: float = 30.0) -> bool:
        with self._lock:
            if self._last_ok is not None and time.monotonic() - self._last_ok < max_age:
                return True
        try:
            self.initialize()
            with self._lock:
                self._last_ok = time.monotonic()
            return True
        except McpError as exc:
            with self._lock:
                self._last_error = str(exc)
            return False

    def last_error(self) -> str | None:
        with self._lock:
            return self._last_error


# --- PHD2 -------------------------------------------------------------------------------------------

class Phd2Error(RuntimeError):
    """A PHD2 JSON-RPC call failed or PHD2 is unreachable."""


class Phd2Client:
    """JSON-RPC over one long-lived TCP connection; events update the cached status.

    PHD2 sends events as top-level JSON objects with an ``Event`` key and ``\\r\\n`` framing; the
    catch-up events on connect include ``Version`` and ``AppState`` (measured against PHD2 2.6.14).
    """

    def __init__(self, config: EkosConfig, *, on_alert=None, on_event=None):
        self.config = config
        self.on_alert = on_alert
        self.on_event = on_event
        self._lock = threading.RLock()
        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._pending: dict[int, list] = {}
        self._next_id = 1
        self._steps: deque = deque(maxlen=RMS_STEPS)
        self._rms_raw: dict | None = None
        self._state = {
            "running": False, "connected": False, "state": None, "version": None,
            "rms_ra_px": None, "rms_dec_px": None, "rms_ra_arcsec": None, "pixel_scale": None,
            "star_snr": None, "last_alert": None, "last_event_at": None, "settle": None,
            "at": None,
        }
        self._stop_requested_at = 0.0
        self._star_lost_at = 0.0
        self._last_app_state = None
        self._scale_probe_started = False
        self._settle_pending = False       # a Guide request is out; SettleDone has not arrived yet

    # lifecycle
    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="phd2-events", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        with self._lock:
            sock, self._sock = self._sock, None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
        if self._thread is not None:
            self._thread.join(timeout=2.0)

    def mark_stop_requested(self) -> None:
        self._stop_requested_at = time.monotonic()

    def mark_settle_pending(self) -> None:
        """A Guide request is about to run with settle params: show "settling…" until SettleDone.

        Clears the previous settle result (it described the previous guide attempt)."""
        with self._lock:
            self._settle_pending = True
            self._state["settle"] = None

    def connected(self) -> bool:
        with self._lock:
            return self._sock is not None

    # RPC
    def call(self, method: str, params: dict | None = None, timeout: float = 8.0):
        with self._lock:
            sock = self._sock
            if sock is None:
                raise Phd2Error("PHD2 is not running (no connection on "
                                f"{self.config.phd2_host}:{self.config.phd2_port})")
            request_id = self._next_id
            self._next_id += 1
            event = threading.Event()
            self._pending[request_id] = [event, None, None]
        payload = {"jsonrpc": "2.0", "id": request_id, "method": method}
        if params is not None:
            payload["params"] = params
        try:
            sock.sendall((json.dumps(payload) + "\r\n").encode("utf-8"))
        except OSError as exc:
            with self._lock:
                self._pending.pop(request_id, None)
            raise Phd2Error(f"PHD2 connection lost: {_one_line(exc)}") from None
        if not event.wait(timeout):
            with self._lock:
                self._pending.pop(request_id, None)
            raise Phd2Error(f"PHD2 did not answer {method} within {timeout:g} s")
        with self._lock:
            entry = self._pending.pop(request_id, None)
        if entry is None:
            raise Phd2Error(f"PHD2 answer for {method} was lost")
        if entry[2]:
            raise Phd2Error(f"PHD2 {method}: {entry[2]}")
        return entry[1]

    # reader
    def _run(self) -> None:
        backoff = 1.0
        while not self._stop.is_set():
            sock = None
            try:
                sock = socket.create_connection((self.config.phd2_host, self.config.phd2_port),
                                                timeout=3.0)
                sock.settimeout(None)
                with self._lock:
                    self._sock = sock
                    self._state["running"] = True
                backoff = 1.0
                self._read_loop(sock)
            except OSError:
                pass
            finally:
                with self._lock:
                    if self._sock is sock:
                        self._sock = None
                    self._state["running"] = False
                    self._state["state"] = None
                if sock is not None:
                    try:
                        sock.close()
                    except OSError:
                        pass
                self._fail_pending("PHD2 connection closed")
            if not self._stop.is_set():
                self._stop.wait(backoff)
                backoff = min(backoff * 2.0, 10.0)

    def _fail_pending(self, message: str) -> None:
        with self._lock:
            pending = list(self._pending.values())
            self._pending.clear()
        for entry in pending:
            entry[2] = message
            entry[0].set()

    def _read_loop(self, sock: socket.socket) -> None:
        buffer = b""
        while not self._stop.is_set():
            data = sock.recv(65536)
            if not data:
                return
            buffer += data
            while True:
                for sep in (b"\r\n", b"\n"):
                    if sep in buffer:
                        line, buffer = buffer.split(sep, 1)
                        break
                else:
                    break
                line = line.strip()
                if not line:
                    continue
                try:
                    message = json.loads(line.decode("utf-8", "replace"))
                except ValueError:
                    continue
                self._dispatch(message)

    def _dispatch(self, message) -> None:
        if not isinstance(message, dict):
            return
        if "Event" in message:
            try:
                self._event(message)
            except Exception as exc:          # never let one bad event kill the reader
                LOG.warning("PHD2 event %s failed: %s", message.get("Event"), _one_line(exc))
            return
        if "id" in message:
            with self._lock:
                entry = self._pending.get(message["id"])
            if entry is None:
                return
            error = message.get("error")
            entry[2] = str(error.get("message")) if isinstance(error, dict) else (str(error) if error else None)
            entry[1] = message.get("result")
            entry[0].set()

    def _event(self, message: dict) -> None:
        name = str(message.get("Event"))
        now = time.monotonic()
        with self._lock:
            self._state["last_event_at"] = adp_app.utc_iso()
        if name == "Version":
            with self._lock:
                self._state["version"] = f"{message.get('PHDVersion', '')} {message.get('PHDSubver', '')}".strip()
        elif name == "GuideStep":
            self._guide_step(message)
        elif name == "StarLost":
            self._star_lost(message, now)
        elif name == "SettleDone":
            self._settle_done(message)
        elif name == "Alert":
            self._alert(message)
        if name == "AppState":
            self._set_state(str(message.get("State") or ""), now)
        elif name == "GuidingStopped":
            self._set_state("Stopped", now)
        else:
            derived = PHD2_EVENT_STATES.get(name)
            if derived is not None:
                self._set_state(derived, now, alert=False)
        if self.on_event is not None:
            try:
                self.on_event(name, message)
            except Exception:
                pass

    def _set_state(self, state: str, now: float, *, alert: bool = True) -> None:
        if not state:
            return
        previous = self._last_app_state
        self._last_app_state = state
        with self._lock:
            self._state["state"] = state
        if not alert or now - self._stop_requested_at <= STOP_ALERT_GRACE_S:
            return
        if previous in ("Guiding", "LostLock") and state == "Stopped":
            self._raise("phd2", "PHD2 guiding stopped (Stopped)", "warn")
        elif previous == "Guiding" and state == "LostLock":
            self._raise("phd2", "PHD2 guiding stopped (LostLock)", "warn")

    def _guide_step(self, message: dict) -> None:
        try:
            ra = float(message.get("RADistanceRaw"))
            dec = float(message.get("DECDistanceRaw"))
        except (TypeError, ValueError):
            return
        with self._lock:
            self._steps.append((ra, dec))
            ra_px = (sum(step[0] ** 2 for step in self._steps) / len(self._steps)) ** 0.5
            dec_px = (sum(step[1] ** 2 for step in self._steps) / len(self._steps)) ** 0.5
            self._rms_raw = {"ra_px": ra_px, "dec_px": dec_px}
            self._state["rms_ra_px"] = _round(ra_px, 3)
            self._state["rms_dec_px"] = _round(dec_px, 3)
            scale = self._state.get("pixel_scale")
            self._state["rms_ra_arcsec"] = _round(ra_px * scale, 3) if scale else None
            self._state["rms_dec_arcsec"] = _round(dec_px * scale, 3) if scale else None
            self._state["star_snr"] = _round(message.get("SNR"), 2)
            need_scale = self._state.get("pixel_scale") is None and not self._scale_probe_started
            if need_scale:
                self._scale_probe_started = True
        if need_scale:
            # never call() from the reader thread: the answer is dispatched by this same thread
            threading.Thread(target=self._refresh_pixel_scale, name="phd2-scale", daemon=True).start()

    def _refresh_pixel_scale(self) -> None:
        try:
            scale = self.call("get_pixel_scale", {}, timeout=3.0)
        except Phd2Error:
            return
        if isinstance(scale, (int, float)) and scale > 0:
            with self._lock:
                self._state["pixel_scale"] = float(scale)
                raw = getattr(self, "_rms_raw", None)
                if raw:
                    self._state["rms_ra_arcsec"] = _round(raw["ra_px"] * float(scale), 3)
                    self._state["rms_dec_arcsec"] = _round(raw["dec_px"] * float(scale), 3)

    def _star_lost(self, message: dict, now: float) -> None:
        with self._lock:
            self._state["star_snr"] = _round(message.get("SNR"), 2)
        if now - self._star_lost_at >= STAR_LOST_ALERT_S:
            self._star_lost_at = now
            detail = str(message.get("Status") or "").strip()
            self._raise("phd2_star_lost", "PHD2 lost the guide star" + (f" ({detail})" if detail else ""),
                        "warn")

    def _settle_done(self, message: dict) -> None:
        status = message.get("Status")
        settle = {"status": status, "total_frames": message.get("TotalFrames"),
                  "dropped_frames": message.get("DroppedFrames"),
                  "error": message.get("Error"), "at": adp_app.utc_iso()}
        with self._lock:
            self._settle_pending = False
            self._state["settle"] = settle
        if status not in (0, None):
            self._raise("phd2_settle", f"PHD2 settle failed: {message.get('Error') or 'unknown'}", "warn")

    def _alert(self, message: dict) -> None:
        text = str(message.get("Msg") or "").strip()
        level = "error" if str(message.get("Type") or "").lower() == "error" else "warn"
        with self._lock:
            self._state["last_alert"] = text
        if text:
            if "lost connection to camera" in text.lower():
                text = f"{text} -- {PHD2_CAMERA_LOST_HINT}"
            self._raise("phd2_alert", f"PHD2: {text}", level)

    def _raise(self, kind: str, message: str, level: str) -> None:
        if self.on_alert is not None:
            try:
                self.on_alert(kind, message, level)
            except Exception as exc:
                LOG.warning("alert %s failed: %s", kind, _one_line(exc))

    # status
    def status(self) -> dict:
        with self._lock:
            state = dict(self._state)
            steps = len(self._steps)
            pending = self._settle_pending
        state["steps"] = steps
        state["connected"] = self.connected() and bool(state.get("state"))
        state["settle"] = self._settle_view(state, pending)
        state["mono_s"] = round(adp_app.boottime(), 3)
        return state

    @staticmethod
    def _settle_view(state: dict, pending: bool) -> dict | None:
        """The settle line the Guide screen and the Tonight checklist render (night-start 3.4).

        The raw SettleDone record plus {"state": "settling"|"settled"|"failed", "detail",
        "rms_px"}: the RMS over the last ``RMS_STEPS`` GuideStep events (sqrt(ra²+dec²)), the best
        plain sentence we have for the settle, since PHD2's SettleDone carries no pixel figure.
        """
        raw = state.get("settle") if isinstance(state.get("settle"), dict) else None
        rms = None
        try:
            ra_px, dec_px = state.get("rms_ra_px"), state.get("rms_dec_px")
            if ra_px is not None and dec_px is not None:
                rms = round(math.hypot(float(ra_px), float(dec_px)), 2)
            elif ra_px is not None:
                rms = round(float(ra_px), 2)
        except (TypeError, ValueError):
            rms = None
        if raw is not None:
            if raw.get("status") in (0, None):
                detail = f"settled ({rms:.2f} px)" if rms is not None else "settled"
                return {**raw, "state": "settled", "detail": detail, "rms_px": rms}
            return {**raw, "state": "failed", "rms_px": rms,
                    "detail": f"settle failed: {raw.get('error') or 'unknown'}"}
        if pending and str(state.get("state") or "").lower() in ("guiding", "calibrating"):
            return {"state": "settling", "detail": "settling…", "rms_px": None,
                    "status": None, "error": None, "at": None}
        return None


# --- .esq helpers -----------------------------------------------------------------------------------

def read_esq_jobs(path: Path) -> list[dict]:
    """Every ``<Job>`` of a .esq file, in file order (``[]`` when unreadable or jobless).

    Each entry carries the keys a job sets: ``exposure_s`` (float), ``count`` (int), ``target``,
    ``type`` and ``directory`` (strings). An .esq may hold several jobs (Ekos appends them); the
    app shows them all and the travel estimate sums them (item 1).
    """
    try:
        root = ET.parse(str(path)).getroot()
    except (OSError, ET.ParseError):
        return []
    jobs: list[dict] = []
    for job in root.findall("Job"):
        summary: dict = {}
        for tag, key in (("Exposure", "exposure_s"), ("Count", "count"), ("TargetName", "target"),
                         ("Type", "type"), ("FITSDirectory", "directory")):
            element = job.find(tag)
            if element is not None and element.text and element.text.strip():
                summary[key] = element.text.strip()
        for key in ("exposure_s", "count"):
            if key in summary:
                try:
                    summary[key] = float(summary[key]) if key == "exposure_s" else int(float(summary[key]))
                except ValueError:
                    pass
        jobs.append(summary)
    return jobs


def _accepted_warnings(value):
    """``accept_warnings`` from a sequence start: True (every warning; scripts and MCP callers),
    a list of the warning codes the user saw (the phone, review 2026-11-18 F6), or absent.

    Returns True or a set of codes; 400 ``bad_request`` for anything else."""
    if value is None or value is False:
        return set()
    if value is True:
        return True
    if isinstance(value, list) and all(isinstance(code, str) for code in value):
        return set(value)
    raise ApiError(400, "bad_request",
                   'accept_warnings must be true or a list of the warning codes you reviewed')


def esq_frames(jobs: list[dict]) -> int:
    """Total frames planned across jobs: the sum of their counts."""
    return sum(int(job.get("count") or 0) for job in jobs)


def esq_durations(path: Path) -> tuple[float, float] | None:
    """``(total_s, platform_s)`` estimated for a .esq file; None when it cannot be read.

    Each job takes ``count x (exposure + FRAME_OVERHEAD_S)``. ``total_s`` covers every job;
    ``platform_s`` runs to the end of the last job that is not a calibration job (Dark/Flat/Bias
    need no tracking, so a sequence of only those has ``platform_s`` 0).
    """
    try:
        root = ET.parse(str(path)).getroot()
    except (OSError, ET.ParseError):
        return None
    total = 0.0
    platform = 0.0
    for job in root.findall("Job"):
        try:
            exposure_s = float((job.findtext("Exposure") or "").strip())
            count = int(float((job.findtext("Count") or "").strip()))
        except ValueError:
            continue
        total += sequence_seconds(exposure_s, count)
        if (job.findtext("Type") or "").strip().lower() not in CALIBRATION_FRAME_TYPES:
            platform = total
    return total, platform


def sequence_seconds(exposure_s: float, count: int) -> float:
    """The estimated run time of ``count`` frames of ``exposure_s`` on the Pi."""
    return max(0, int(count)) * (max(0.0, float(exposure_s)) + FRAME_OVERHEAD_S)


def _patch_job_element(job, tag: str, value: str) -> None:
    element = job.find(tag)
    if element is None:
        element = ET.SubElement(job, tag)
    element.text = str(value)


def _find_property_element(job, aliases):
    """First OneElement under any PropertyVector whose name matches one of the aliases."""
    properties = job.find("Properties")
    if properties is None:
        return None
    wanted = {str(name).lower() for name in aliases}
    for vector in properties.findall("PropertyVector"):
        for element in vector.findall("OneElement"):
            if str(element.get("name") or "").lower() in wanted:
                return vector, element
    return None


def _set_property_value(job, vector_name: str, element_name: str, aliases, value) -> None:
    """Patch the first matching element in place, else create ``vector_name``/``element_name``."""
    found = _find_property_element(job, aliases)
    if found is not None:
        found[1].text = f"{float(value):g}"
        return
    properties = job.find("Properties")
    if properties is None:
        properties = ET.SubElement(job, "Properties")
    vector = None
    for existing in properties.findall("PropertyVector"):
        if existing.get("name") == vector_name:
            vector = existing
            break
    if vector is None:
        vector = ET.SubElement(properties, "PropertyVector")
        vector.set("name", vector_name)
    element = ET.SubElement(vector, "OneElement")
    element.set("name", element_name)
    element.text = f"{float(value):g}"


def gain_offset_style(app=None, camera_device: str = "SVBONY CCD SV705C") -> tuple[str, str, str, str]:
    """(gain_vector, gain_element, offset_vector, offset_element) as KStars resolves them."""
    if app is not None:
        try:
            gain_prop = app.indi.prop(camera_device, "CCD_GAIN")
            if gain_prop and "GAIN" in (gain_prop.get("values") or {}):
                return "CCD_GAIN", "GAIN", "CCD_OFFSET", "OFFSET"
        except Exception:
            pass
    return "CCD_CONTROLS", "Gain", "CCD_CONTROLS", "Offset"


def build_quick_sequence(template: Path, *, target: str, exposure_s: float, count: int,
                         gain: float | None = None, offset: float | None = None,
                         out_dir: Path, style=("CCD_CONTROLS", "Gain", "CCD_CONTROLS", "Offset"),
                         now=None) -> Path:
    """Write a new one-job .esq from the template; never overwrites an existing file."""
    try:
        tree = ET.parse(str(template))
    except FileNotFoundError:
        raise ApiError(409, "sequence_template_missing",
                       f"no .esq template at {template}: save one once in Ekos (bench B5)") from None
    except (OSError, ET.ParseError) as exc:
        raise ApiError(409, "sequence_template_invalid",
                       f"cannot read the .esq template: {_one_line(exc)}") from None
    root = tree.getroot()
    if root.tag != "SequenceQueue":
        raise ApiError(409, "sequence_template_invalid",
                       f"the template {template} is not an Ekos .esq (root <{root.tag}>)")
    try:
        if float(root.get("version") or 0) < 2.0:
            raise ApiError(409, "sequence_template_invalid",
                           "the template is an old .esq format (version < 2.0)")
    except ValueError:
        raise ApiError(409, "sequence_template_invalid", "the template has no .esq version") from None
    jobs = root.findall("Job")
    if not jobs:
        raise ApiError(409, "sequence_template_invalid", "the template has no <Job> element")
    job = jobs[0]
    for extra in jobs[1:]:                     # a quick sequence is exactly one job
        root.remove(extra)
    _patch_job_element(job, "Exposure", f"{float(exposure_s):g}")
    _patch_job_element(job, "Count", str(int(count)))
    if target:
        _patch_job_element(job, "TargetName", target)
    if gain is not None or offset is not None:
        gain_vector, gain_element, offset_vector, offset_element = style
        if gain is not None:
            _set_property_value(job, gain_vector, gain_element, ("Gain", "GAIN"), gain)
        if offset is not None:
            _set_property_value(job, offset_vector, offset_element, ("Offset", "OFFSET"), offset)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%dT%H%M%S", time.gmtime(now if now is not None else time.time()))
    base = f"quick-{_slug(target)}-{stamp}"
    for attempt in range(1, 100):
        name = f"{base}.esq" if attempt == 1 else f"{base}-{attempt}.esq"
        path = out_dir / name
        try:
            with open(path, "xb") as handle:                  # "x": never overwrite
                tree.write(handle, encoding="utf-8", xml_declaration=True)
            return path
        except FileExistsError:
            continue
        except OSError as exc:
            raise ApiError(500, "sequence_write_failed",
                           f"cannot write {path}: {_one_line(exc)}") from None
    raise ApiError(409, "sequence_name_conflict", f"cannot find a free name for {base}.esq")


def prune_quick_sequences(quick_dir: Path, *, keep: int = QUICK_SEQUENCES_KEEP,
                          protect: Path | None = None) -> list[str]:
    """H8: delete the oldest ``quick-*.esq`` in ``quick_dir`` beyond ``keep``; return their names.

    Newest by mtime survives; ``protect`` (the file just written) is never removed, even if a burst
    of writes pushed it past the keep line. OSErrors are logged, never raised: tidying up must not
    fail a sequence start.
    """
    removed: list[str] = []
    entries: list[tuple[float, Path]] = []
    try:
        for entry in Path(quick_dir).iterdir():
            try:
                if (entry.is_file() and entry.suffix.lower() == ".esq"
                        and entry.name.startswith("quick-")):
                    entries.append((entry.stat().st_mtime, entry))
            except OSError:
                continue
    except OSError as exc:
        LOG.warning("quick sequence prune could not list %s: %s", quick_dir, _one_line(exc))
        return removed
    entries.sort(key=lambda item: item[0], reverse=True)
    protected = Path(protect) if protect is not None else None
    for _mtime, entry in entries[keep:]:
        if protected is not None and entry == protected:
            continue
        try:
            entry.unlink()
            removed.append(entry.name)
        except OSError as exc:
            LOG.warning("quick sequence prune could not remove %s: %s", entry, _one_line(exc))
    return removed


# --- the capture folder and the SSD -----------------------------------------------------------------

def _on_ssd(app, path) -> bool:
    """True when ``path`` is on the SSD: under the configured root or the deployed default (the
    shipped .esq files name the default literally). Text only: never touches the disk."""
    if not path:
        return False
    target = Path(os.path.normpath(os.path.expanduser(str(path))))
    roots = {str(adp_app.DEFAULT_SSD_ROOT)}
    configured = getattr(getattr(app, "config", None), "ssd_root", None)
    if configured:
        roots.add(str(configured))
    return any(target.is_relative_to(os.path.normpath(root)) for root in roots)


def _ssd_state(app, **kwargs) -> str:
    """``app.storage.ssd_state()``: the disk is touched on its probe thread only (H12)."""
    probe = getattr(getattr(app, "storage", None), "ssd_state", None)
    return probe(**kwargs) if callable(probe) else "ok"


def scan_frames(root: Path, since: float) -> tuple[int, tuple[str, float, int] | None] | None:
    """``(frames written since, newest (path, mtime, size))`` under an Ekos capture folder.

    Ekos saves ``<target>/<Type>/*.fits`` (the ``/%t/%T/...`` pattern), so the root and two folder
    levels are read, the most recently changed folders first, at most ``DIR_SCAN_LIMIT`` entries in
    all. Symlinks and dot files are skipped; a folder that vanishes meanwhile is too. None when the
    root cannot be read.
    """
    left = DIR_SCAN_LIMIT
    count = 0
    newest: tuple[str, float, int] | None = None

    def read(directory) -> list[tuple[float, str]] | None:
        nonlocal left, count, newest
        folders: list[tuple[float, str]] = []
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    if left <= 0:
                        break
                    left -= 1
                    if entry.name.startswith("."):
                        continue
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if stat.S_ISDIR(info.st_mode):
                        folders.append((info.st_mtime, entry.path))
                    elif (stat.S_ISREG(info.st_mode)
                          and entry.name.lower().endswith((".fits", ".fit"))):
                        if info.st_mtime + 1.0 >= since:
                            count += 1
                        if newest is None or info.st_mtime > newest[1]:
                            newest = (entry.path, info.st_mtime, info.st_size)
        except OSError:
            return None
        return folders

    folders = read(root)
    if folders is None:
        return None
    for _level in range(2):                    # <target>/, then <target>/<Type>/
        deeper: list[tuple[float, str]] = []
        for _mtime, path in sorted(folders, reverse=True):
            deeper += read(path) or []
        folders = deeper
    return count, newest


# --- the service ------------------------------------------------------------------------------------

class EkosService:
    """The registered feature: Ekos D-Bus, sequence files, MCP passthrough and PHD2."""

    def __init__(self, app, config: EkosConfig | None = None):
        self.app = app
        self.config = config or EkosConfig.from_env()
        self.dbus = DbusClient(self.config)
        self.mcp = MCPClient(self.config)
        self.phd2 = Phd2Client(self.config, on_alert=self._phd2_alert)
        self._lock = threading.RLock()
        self._status: dict | None = None
        self._ekos_at = 0.0
        self._capture_at = 0.0
        self._capture_dir_known: Path | None = None
        self._seq: dict | None = None            # the app-started sequence
        self._last_seq: dict | None = None       # F22: the last run, for the Image screen
        self._processes: dict[str, subprocess.Popen] = {}   # launched GUI children, by marker
        self._launch_lock = threading.Lock()     # one launch of a given app at a time
        # Start Ekos and Restart KStars exclude each other: a Start while a restart runs is 409
        # kstars_restarting, a restart while a Start runs 409 kstars_starting (one restart at a
        # time; concurrent Starts stay as before). The restart's own start call does not pass here.
        self._kstars_op_lock = threading.Lock()
        self._restarting = False
        self._starts = 0
        self._guide_lock = threading.Lock()      # one PHD2 guide start at a time (settle can take ~70 s)
        self._published: str | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.camera_device = getattr(getattr(app, "config", None), "camera_device", None) or "SVBONY CCD SV705C"
        self.mount_device = getattr(getattr(app, "config", None), "mount_device", None) or "LX200 OnStep"
        self._restore_state()

    # ---- lifecycle
    def start(self) -> None:
        self.phd2.start()
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="ekos-poll", daemon=True)
            self._thread.start()
        self.refresh(force=True)

    def stop(self) -> None:
        self._stop.set()
        self.phd2.stop()
        if self._thread is not None:
            self._thread.join(timeout=2.0)

    def _restore_state(self) -> None:
        if self.app is None:
            return
        stored = self.app.state.get("ekos_sequence")
        if isinstance(stored, dict) and stored.get("name"):
            self._seq = stored
            holder = self._holder(stored)
            if not self.app.locks.acquire("camera", holder):
                LOG.warning("restored sequence %s but the camera lock is held by %s",
                            stored.get("name"), self.app.locks.holder("camera"))
        last = self.app.state.get("ekos_sequence_last")
        if isinstance(last, dict) and last.get("name"):
            self._last_seq = last

    def _persist(self) -> None:
        if self.app is None:
            return
        if self._seq:
            self.app.state.set("ekos_sequence", self._seq)
        else:
            self.app.state.delete("ekos_sequence")
        if self._last_seq:
            self.app.state.set("ekos_sequence_last", self._last_seq)

    # ---- status
    def status(self) -> dict:
        with self._lock:
            status = self._status or {"running": False, "connected": False, "capture": None,
                                      "source": "process", "detail": "not sampled yet"}
            status = json.loads(json.dumps(status, default=str))
            status["sequence"] = json.loads(json.dumps(self._seq, default=str)) if self._seq else None
            status["sequence_last"] = (json.loads(json.dumps(self._last_seq, default=str))
                                       if self._last_seq else None)
        status["mono_s"] = round(adp_app.boottime(), 3)
        return status

    def phd2_status(self) -> dict:
        return self.phd2.status()

    def busy_reason(self) -> str | None:
        if self._seq is not None:
            return f"an Ekos sequence is running ({self._seq.get('name')})"
        with self._lock:
            capture = (self._status or {}).get("capture") or {}
        if self._capture_active(capture):
            return "an Ekos sequence is running"
        return None

    @staticmethod
    def _capture_active(capture: dict) -> bool:
        """True while Ekos' own Capture queue reports a running job (queue or capture state)."""
        return capture.get("state") in ACTIVE_QUEUE_STATUSES or capture.get("capture_state") in (
            "Capturing", "In Progress", "Waiting", "Dithering", "Focusing")

    # ---- travel hooks (F6): the core's travel auto-stop calls these at the deadline
    def sequence_active(self) -> bool:
        """Travel activity probe: True while an app-started or an Ekos-side sequence is running."""
        with self._lock:
            if self._seq is not None:
                return True
            capture = (self._status or {}).get("capture") or {}
        return self._capture_active(capture)

    def _refuse_sequence_running(self, detail=None) -> None:
        """Raise 409 ``sequence_running``, naming the sequence when the app started it."""
        with self._lock:
            name = (self._seq or {}).get("name")
        raise ApiError(409, "sequence_running",
                       f"an Ekos sequence is running ({name}): stop it first" if name
                       else "an Ekos sequence is running: stop it first", detail=detail)

    def _sequence_running_now(self) -> bool:
        """``sequence_active()`` asked of Ekos itself: with no app-started sequence the polled state
        may be 15 s old, too old to decide whether clearing the queue is safe. When Ekos does not
        answer, the polled state decides."""
        with self._lock:
            if self._seq is not None:
                return True
        if self.dbus.available():
            try:
                queue = self._cap("queue_status")
                return self._capture_active({"state": queue,
                                             "capture_state": self._capture_state_dbus()})
            except DbusError as exc:
                LOG.debug("reading the Ekos queue before a start failed: %s", _one_line(exc))
        return self.sequence_active()

    def stop_sequence_hook(self) -> dict:
        """Travel stop hook: stop the running Ekos sequence. Idempotent; raises on a real failure."""
        with self._lock:
            seq = self._seq
            capture = (self._status or {}).get("capture") or {}
        if seq is None and not self._capture_active(capture):
            return {"stopped": False, "detail": "no Ekos sequence is running"}
        try:
            self.dbus.call(self.config.capture_object, self.config.capture_iface,
                           self.config.methods["capture_stop"])
        except DbusError as exc:
            raise RuntimeError(f"stopping the Ekos sequence: {exc}") from None
        with self._lock:
            self._seq = None
        if seq is not None:
            if self.app is not None:
                self.app.locks.release("camera", self._holder(seq))
            self._record_last_sequence(seq, state="Stopped", frames=capture.get("frame"))
        self._persist()
        self.refresh(force=True)
        name = (seq or {}).get("name")
        return {"stopped": True,
                "detail": f"stopped the Ekos sequence {name}" if name else "stopped the Ekos sequence"}

    def guiding_active(self) -> bool:
        """Travel activity probe: True while PHD2 is guiding or calibrating."""
        try:
            status = self.phd2.status()
        except Exception:
            return False
        if not status.get("connected"):
            return False
        return str(status.get("state") or "").lower() in PHD2_GUIDING_STATES

    def stop_guiding_hook(self) -> dict:
        """Travel stop hook: stop PHD2 guiding. Idempotent; raises on a real failure."""
        try:
            if not self.phd2.connected():
                return {"stopped": False, "detail": "PHD2 is not connected"}
            state = self.phd2.status().get("state")
        except Exception as exc:
            raise RuntimeError(f"reading the PHD2 state: {_one_line(exc)}") from None
        if str(state or "").lower() not in PHD2_GUIDING_STATES:
            return {"stopped": False, "detail": f"PHD2 is not guiding ({state or 'unknown'})"}
        self.phd2.mark_stop_requested()
        try:
            self.phd2.call("stop_capture", {}, timeout=8.0)
        except Phd2Error as exc:
            raise RuntimeError(f"stopping PHD2: {exc}") from None
        return {"stopped": True, "detail": f"stopped PHD2 guiding ({state})"}

    # ---- polling
    def _pages_open(self) -> bool:
        events = getattr(self.app, "events", None)
        if events is None:
            return True
        counter = getattr(events, "client_count", None)
        if callable(counter):
            try:
                return bool(counter())
            except Exception:
                pass
        subscribers = getattr(events, "_subscribers", None)
        if subscribers is not None:
            try:
                return bool(len(subscribers))
            except Exception:
                pass
        return True

    def _run(self) -> None:
        while not self._stop.wait(max(0.2, float(self.config.poll_s))):
            try:
                self.refresh(force=False)
            except Exception as exc:
                LOG.warning("ekos poll failed: %s", _one_line(exc))

    def refresh(self, *, force: bool = False) -> None:
        self._reap_processes()                # never leave a crashed GUI child as a zombie
        now = time.monotonic()
        with self._lock:
            running = bool(self._seq)
            ekos_due = force or (now - self._ekos_at >=
                                 (self.config.ekos_interval_s if self._pages_open()
                                  else self.config.ekos_idle_interval_s))
            capture_due = force or (now - self._capture_at >=
                                    (self.config.capture_interval_s if running
                                     else max(self.config.capture_interval_s, 15.0)))
        if ekos_due:
            self._refresh_ekos()
            with self._lock:
                self._ekos_at = time.monotonic()
        if capture_due:
            self._refresh_capture()
            with self._lock:
                self._capture_at = time.monotonic()
        if self.app is not None:
            try:
                self._maybe_publish()
            except Exception:
                pass

    def _maybe_publish(self) -> None:
        """Publish the ``ekos`` SSE event only when the serialized status changed."""
        payload = self.status()
        payload.pop("mono_s", None)
        payload.pop("at", None)
        serialized = json.dumps(payload, sort_keys=True, default=str)
        with self._lock:
            if serialized == self._published:
                return
            self._published = serialized
        self.app.publish("ekos", payload)

    def _refresh_ekos(self) -> None:
        status = {"running": False, "connected": False, "profile": None, "devices": None,
                  "source": "process", "detail": None}
        dbus_ok = self.dbus.available()
        if dbus_ok:
            try:
                status["running"] = self.dbus.name_has_owner(self.config.dbus_dest)
            except DbusError as exc:
                status["detail"] = _one_line(exc)
                status["running"] = self._proc_running(self.config.kstars_proc)
        else:
            status["running"] = self._proc_running(self.config.kstars_proc)
        if status["running"] and self._pages_open():
            try:
                mcp = self.mcp.call("ekos_status", {})
                status["source"] = "mcp"
                status["profile"] = mcp.get("profile")
                status["devices"] = mcp.get("devices")
                status["connected"] = str(mcp.get("indi") or "").lower() == "connected"
                status["running"] = status["running"] or str(mcp.get("ekos") or "").lower() == "success"
                status["detail"] = None
            except McpError as exc:
                status["detail"] = _one_line(exc)
        if status["source"] != "mcp" and status["running"] and dbus_ok:
            try:
                props = self._ekos_properties()
                status["source"] = "dbus"
                if "ekosStatus" in props:
                    status["running"] = props["ekosStatus"] == DBUS_SUCCESS
                if "indiStatus" in props:
                    status["connected"] = props["indiStatus"] == DBUS_SUCCESS
            except DbusError as exc:
                status["detail"] = _one_line(exc)
        if not status["connected"] and self.app is not None:
            try:
                if self.app.indi.mount_view().get("reachable"):
                    status["connected"] = True
                    status["source"] = status["source"] if status["source"] != "process" else "indi"
            except Exception:
                pass
        with self._lock:
            if self._status is None:
                self._status = status
            else:
                self._status.update(status)
            self._status["at"] = adp_app.utc_iso()

    def _ekos_properties(self) -> dict:
        """ekosStatus/indiStatus via Properties.Get (2 = Success/Connected)."""
        props = {}
        for name in ("ekosStatus", "indiStatus"):
            try:
                value = self.dbus.property(self.config.ekos_object, self.config.ekos_iface, name)
            except DbusError:
                continue
            if value is not None:
                props[name] = value
        return props

    def _refresh_capture(self) -> None:
        capture = None
        mode = self.config.progress_mode
        if mode in ("auto", "dbus") and self.dbus.available():
            capture = self._poll_capture_dbus()
        if capture is None:
            capture = self._poll_capture_dir()
        with self._lock:
            if self._status is None:
                self._status = {"running": False, "connected": False, "capture": capture,
                                "source": "process", "detail": None}
            else:
                self._status["capture"] = capture
            self._status["at"] = adp_app.utc_iso()
        self._check_sequence_end(capture)
        self._check_sequence_watchdog(capture)

    def _cap(self, key: str, args=(), *, default=None):
        method = self.config.methods[key]
        values = self.dbus.call(self.config.capture_object, self.config.capture_iface, method, args)
        if not values:
            return default
        return values[0]

    def _capture_state_dbus(self) -> str | None:
        """Ekos Capture's own ``status`` property by name; None when it cannot be read."""
        try:
            status = self.dbus.property(self.config.capture_object, self.config.capture_iface,
                                        "status")
        except DbusError:
            return None
        return DEFAULT_CAPTURE_STATES.get(status, str(status)) if isinstance(status, int) else None

    def _poll_capture_dbus(self) -> dict | None:
        try:
            queue = self._cap("queue_status", default="Invalid")
            if self._capture_dir_known is None:
                pictures = self._cap("pictures_dir", default=None)
                if pictures:
                    try:
                        self._capture_dir_known = Path(str(pictures)).expanduser()
                    except (OSError, ValueError):
                        pass
            progress = _round(self._cap("progress", default=None), 1)
            jobs = self._cap("job_count", default=None)
            pending = self._cap("pending_jobs", default=None)
            active_id = self._cap("active_job", default=None)
            remaining = self._cap("remaining", default=None)
            capture_state = self._capture_state_dbus()
            frame = of = exposure_s = elapsed_s = active_remaining = None
            if isinstance(active_id, int) and active_id >= 0:
                frame = self._cap("job_image_progress", [("int32", active_id)], default=None)
                of = self._cap("job_image_count", [("int32", active_id)], default=None)
                exposure_s = _round(self._cap("job_exposure_duration", [("int32", active_id)], default=None), 2)
                elapsed_s = _round(self._cap("job_exposure_progress", [("int32", active_id)], default=None), 2)
                active_remaining = self._cap("active_remaining", default=None)
            state = str(queue) if queue in QUEUE_STATUSES else str(queue)
            return {"state": state, "capture_state": capture_state, "frame": frame, "of": of,
                    "percent": progress, "exposure_s": exposure_s, "elapsed_s": elapsed_s,
                    "remaining_s": remaining, "active_remaining_s": active_remaining,
                    "jobs": jobs, "pending_jobs": pending, "job_id": active_id,
                    "source": "dbus"}
        except DbusError:
            return None

    def capture_dir(self) -> Path | None:
        return capture_dir(self.app)

    def _poll_capture_dir(self) -> dict:
        root = self.capture_dir()
        seq = self._seq
        frame = of = None
        last_frame = None
        if seq:
            of = seq.get("frames_planned")
        if root is not None and _on_ssd(self.app, root) and _ssd_state(self.app) != "ok":
            root = None                        # H12: a hung or missing SSD would block this thread
        scan = None
        if root is not None:
            scan = scan_frames(root, float((seq or {}).get("started_epoch") or 0.0))
        if scan is not None:
            count, newest = scan
            if seq:                            # without a sequence every frame there is an old one
                frame = count
            if newest is not None:
                last_frame = {"path": newest[0], "mtime": newest[1], "size": newest[2]}
        if seq is None:
            state = "Idle"
        elif of and frame is not None and frame >= of:
            state = "Complete"
        else:
            state = "Running"
        return {"state": state, "capture_state": None, "frame": frame, "of": of, "percent": None,
                "exposure_s": None, "elapsed_s": None, "remaining_s": None, "active_remaining_s": None,
                "jobs": None, "pending_jobs": None, "job_id": None, "source": "dir",
                "last_frame": last_frame}

    def _check_sequence_end(self, capture: dict) -> None:
        with self._lock:
            seq = self._seq
            if seq is None:
                return
            state = capture.get("state")
            try:
                frame_now = int(capture.get("frame")) if capture.get("frame") is not None else None
            except (TypeError, ValueError):
                frame_now = None
            if frame_now is not None and frame_now > int(seq.get("frames_seen") or 0):
                seq["frames_seen"] = frame_now        # F10: the last count Ekos reported
            if state in ACTIVE_QUEUE_STATUSES:
                seq["seen_running"] = True
                return
            if not seq.get("seen_running"):
                # never seen running: the queue may still be starting; a stale record (server
                # restarted after the sequence was stopped in Ekos) is cleared after a minute
                started = float(seq.get("started_epoch") or 0.0)
                if state in (None, "unknown") or time.time() - started < 60.0:
                    return
        self._end_sequence(state, capture)

    def _check_sequence_watchdog(self, capture: dict) -> None:
        """F21: warn once when a started sequence has written no first frame by its deadline.

        The deadline is ``started + exposure + FIRST_FRAME_GRACE_S`` (set by
        :meth:`api_sequence_start`). One alert per start: ``no_frame_alerted`` is stored in the
        sequence record, which is thrown away when it stops or ends, so a stop cancels the warning.
        """
        with self._lock:
            seq = self._seq
            if seq is None or seq.get("no_frame_alerted"):
                return
            deadline = seq.get("first_frame_by_epoch")
            frames = capture.get("frame")
            name = seq.get("name") or "sequence"
        if frames:                                  # the first frame is here: nothing to warn about
            return
        if deadline is None or time.time() < float(deadline):
            return
        self._alert("sequence_no_frame",
                    f"{name} started but no frame has arrived yet; check the camera, then tap "
                    "Stop and start the sequence again", "warn")
        with self._lock:
            if self._seq is seq:
                seq["no_frame_alerted"] = True

    def _record_last_sequence(self, seq: dict, *, state: str, frames=None) -> dict:
        """F22: remember the last run for the Image screen (name/target, frames of total, how/when)."""
        if not seq:
            return {}
        jobs = seq.get("jobs") or []
        record = {
            "name": seq.get("name") or "sequence",
            "target": seq.get("target") or (str(jobs[0].get("target") or "") if jobs else ""),
            "frames": frames,
            "frames_planned": seq.get("frames_planned"),
            "started_at": seq.get("started_at"),
            "ended_at": adp_app.utc_iso(),
            "ended_state": str(state or "unknown"),
        }
        with self._lock:
            self._last_seq = record
        return record

    def _end_sequence(self, state: str, capture: dict) -> None:
        with self._lock:
            seq = self._seq
            self._seq = None
        if seq is None:
            return
        holder = self._holder(seq)
        if self.app is not None:
            self.app.locks.release("camera", holder)
        frames = capture.get("frame")
        if frames is None:
            # F10 (review 2026-11-18): once the queue is Complete Ekos has no active job and no
            # count -- a completed run took every planned frame; otherwise the last count seen
            if state == "Complete" and seq.get("frames_planned"):
                frames = seq.get("frames_planned")
            elif seq.get("frames_seen"):
                frames = seq.get("frames_seen")
        self._record_last_sequence(seq, state=state, frames=frames)
        self._persist()
        name = seq.get("name") or "sequence"
        if state in ("Aborted",):
            self._alert("ekos_sequence", f"Ekos sequence aborted: {name}", "warn")
        elif state in ("Error",):
            self._alert("ekos_sequence", f"Ekos sequence failed: {name}", "error")
        else:
            self._alert("ekos_sequence", f"Ekos sequence finished: {name}"
                        + (f" ({frames} frames)" if frames is not None else ""), "info")
        if self.app is not None:
            try:
                self.app.publish("ekos", self.status())
            except Exception:
                pass

    # ---- helpers
    def _proc_running(self, name: str) -> bool:
        try:
            proc = subprocess.run(["pgrep", "-x", name], capture_output=True, timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            return False
        return proc.returncode == 0

    def _kstars_up(self) -> bool:
        if self.dbus.available():
            try:
                return self.dbus.name_has_owner(self.config.dbus_dest)
            except DbusError:
                pass
        return self._proc_running(self.config.kstars_proc)

    def _port_open(self, host: str, port: int, timeout: float = 1.0) -> bool:
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return True
        except OSError:
            return False

    def _reap_processes(self) -> None:
        """Poll launched children so none stays a zombie; forget the ones that have exited."""
        for marker, proc in list(self._processes.items()):
            if proc.poll() is not None:
                self._processes.pop(marker, None)

    def _live_launch(self, marker: str) -> subprocess.Popen | None:
        """The still-running child launched for ``marker``, or None (polling it, so it is reaped)."""
        proc = self._processes.get(marker)
        if proc is not None and proc.poll() is not None:
            self._processes.pop(marker, None)
            proc = None
        return proc

    def _exit_reason(self, proc: subprocess.Popen) -> str:
        """How a finished child ended: ``SIGABRT`` (or another signal name) or ``exit code N``."""
        code = proc.returncode
        if code is None:
            return "unknown status"
        if code < 0:
            return self._signal_name(-code)
        return f"exit code {code}"

    @staticmethod
    def _signal_name(value) -> str:
        """``6`` -> ``SIGABRT``; the raw number when this platform does not name the signal."""
        try:
            return signal.Signals(int(value)).name
        except (TypeError, ValueError):
            return f"signal {value}" if value else "signal"

    def _systemctl_env(self) -> dict:
        """Environment for ``systemd-run``/``systemctl --user``: the user manager needs a runtime dir."""
        env = dict(os.environ)
        env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
        return env

    def _systemctl(self, *args, timeout: float = 5.0) -> tuple[int, str]:
        """``systemctl --user ...``; ``(returncode, stdout)``, ``(1, "")`` when it cannot run."""
        cmd = [os.environ.get("ADP_SYSTEMCTL", "systemctl"), "--user", *args]
        try:
            proc = subprocess.run(cmd, env=self._systemctl_env(), capture_output=True, text=True,
                                  timeout=timeout, check=False)
        except (OSError, subprocess.SubprocessError):
            return 1, ""
        return proc.returncode, proc.stdout

    @staticmethod
    def _unit_props(out: str) -> dict:
        props = {}
        for line in out.splitlines():
            key, sep, value = line.partition("=")
            if sep:
                props[key] = value
        return props

    def _unit_state(self, unit: str) -> str | None:
        """``ActiveState`` of the app's transient unit; None when it is absent or unknowable."""
        rc, out = self._systemctl("show", unit, "-p", "LoadState", "-p", "ActiveState")
        if rc != 0:
            return None
        props = self._unit_props(out)
        if props.get("LoadState") == "not-found":
            return None
        return props.get("ActiveState") or None

    def _unit_death(self, unit: str) -> str | None:
        """How the app's unit ended, or None while it is alive or unknowable.

        ``_launch_unit`` asks for ``CollectMode=inactive`` instead of ``--collect``: with ``--collect``
        a crashed unit is unloaded at once, and the ``Result``/``ExecMainStatus`` the 503 must name
        (``SIGABRT``, ``exit code 3``) would be gone before we could read them.
        """
        rc, out = self._systemctl("show", unit, "-p", "ActiveState", "-p", "Result",
                                  "-p", "ExecMainCode", "-p", "ExecMainStatus")
        if rc != 0:
            return None
        props = self._unit_props(out)
        state = props.get("ActiveState") or ""
        if state in ("", "active", "activating", "reloading", "deactivating"):
            return None
        result = props.get("Result") or ""
        status = props.get("ExecMainStatus") or ""
        code = props.get("ExecMainCode") or ""
        if result in ("signal", "core-dump") or code == "1":
            return self._signal_name(status)
        if result == "exit-code" or code == "2":
            return f"exit code {status or 'unknown'}"
        if result == "success":
            return "exit code 0"
        return f"unit {state} ({result})" if result else f"unit {state}"

    def _systemd_run_bin(self) -> str | None:
        """The ``systemd-run`` to use (``ADP_SYSTEMD_RUN``); None to fall back to a plain child."""
        name = os.environ.get("ADP_SYSTEMD_RUN", "systemd-run")
        if not name:
            return None
        return shutil.which(name) or (name if Path(name).is_file() else None)

    def _launch_unit(self, marker: str, unit: str, binary: str, args) -> None:
        """Start ``binary`` as the user manager's transient unit ``unit``.

        The unit runs under the user manager: it gets the session's environment but not
        ``astrodragonpi-app``'s ambient capabilities (PHD2 inherited the app's
        ``CAP_NET_BIND_SERVICE`` for port 80 and aborted on the Pi, 2026-11-09), it survives
        ``systemctl restart astrodragonpi-app`` (review C5), and systemd reaps it (no zombies).
        """
        resolved = shutil.which(binary) or (binary if Path(binary).is_file() else None)
        if resolved is None:
            raise ApiError(503, "binary_missing", f"{binary} is not installed")
        runner = self._systemd_run_bin()
        env = self._systemctl_env()
        if self.config.dbus_enabled:
            env["DBUS_SESSION_BUS_ADDRESS"] = self.dbus.bus_address()
        cmd = [runner, "--user", f"--unit={unit}", "--property=CollectMode=inactive", resolved, *args]
        try:
            proc = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=15, check=False)
        except subprocess.TimeoutExpired:
            raise ApiError(503, "launch_failed", f"systemd-run did not start {binary} in time") from None
        except OSError as exc:
            raise ApiError(503, "launch_failed", f"cannot start {binary}: {_one_line(exc)}") from None
        if proc.returncode != 0:
            message = _one_line(proc.stderr or proc.stdout or "systemd-run failed")
            if "already exists" in message:
                raise ApiError(409, f"{marker}_starting", f"{binary} is already starting: {message}")
            raise ApiError(503, "launch_failed", f"cannot start {binary}: {message}")
        LOG.info("started %s as %s (systemd --user: session environment, no inherited capabilities, "
                 "survives an app restart)", binary, unit)

    def _launch(self, binary: str, args, marker: str) -> subprocess.Popen:
        """Fallback when ``systemd-run`` is missing: launch a plain child of the app."""

        resolved = shutil.which(binary) or (binary if Path(binary).is_file() else None)
        if resolved is None:
            raise ApiError(503, "binary_missing", f"{binary} is not installed")
        env = dict(os.environ)
        env["DISPLAY"] = self.config.display          # config default (ADP_EKOS_DISPLAY) ...
        env.update(self._session_launch_env())        # ... the live desktop session wins (B2)
        if self.config.dbus_enabled:
            env["DBUS_SESSION_BUS_ADDRESS"] = self.dbus.bus_address()
        try:
            proc = subprocess.Popen([resolved, *args], env=env, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    start_new_session=True)
        except OSError as exc:
            raise ApiError(503, "launch_failed", f"cannot launch {binary}: {_one_line(exc)}") from None
        self._processes[marker] = proc        # keep the Popen alive so it is not GC'd mid-exec
        LOG.info("launched %s pid %s (DISPLAY=%s, XAUTHORITY=%s, XDG_DATA_DIRS=%s, LANG=%s)",
                 binary, proc.pid, env.get("DISPLAY"), env.get("XAUTHORITY") or "unset",
                 env.get("XDG_DATA_DIRS") or "unset", env.get("LANG") or "unset")
        return proc

    def _session_launch_env(self) -> dict:
        """The desktop session's environment for the ``_launch`` fallback (``systemctl --user``).

        The systemd path needs none of this (the unit inherits the user manager's environment), but
        a plain child of the service does: SDDM writes a fresh ``/tmp/xauth_XXXXXX`` at every login,
        so no fixed unit value can match it (bench B2, 2026-11-08), and Plasma exports DISPLAY/
        XAUTHORITY plus the rest of its session environment (XDG_DATA_DIRS, XDG_CONFIG_DIRS, LANG,
        GTK_*/KDE_*) into the user manager. Empty dict when the session environment is unknown.
        """
        rc, out = self._systemctl("show-environment")
        if rc != 0:
            return {}
        found = {}
        for line in out.splitlines():
            key, sep, value = line.partition("=")
            if not sep or not value:
                continue
            if key in SESSION_ENV_KEYS or key.startswith(SESSION_ENV_PREFIXES):
                found[key] = value
        return found

    def _wait_for_start(self, condition, timeout: float, dead, label: str,
                        hint: str) -> tuple[bool, str]:
        """Wait for ``condition``; stop early once the launched app is reported dead.

        ``dead`` returns a reason when the app has exited (``"SIGABRT"``, ``"exit code 3"``) and None
        while it is alive or unknowable. Returns ``(True, "")`` when it came up, ``(False, why)``
        when it died first -- ``why`` naming how it ended and pointing at the app's window, e.g.
        ``"PHD2 exited during start (SIGABRT); check the PHD2 window and profile"`` -- so the caller
        can report it instead of waiting out the whole timeout.
        """
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            if condition():
                return True, ""
            reason = dead() if dead is not None else None
            if reason:
                return False, f"{label} exited during start ({reason}); {hint}"
            if time.monotonic() >= deadline:
                return condition(), ""
            time.sleep(0.5)

    def _ensure_launched(self, marker: str, binary: str, args, up, wait_s: float, code: str,
                         label: str, timeout_message: str, *, hint: str,
                         detail: dict | None = None) -> bool:
        """Make sure ``label`` is up; True when this call launched it, False when it was already up.

        One launch at a time: a second Start gets 409 while another launch holds the lock, while the
        app's systemd unit is still active, or (fallback path) while our child is alive but has not
        come up yet -- the Pi spawned four PHD2 children in a row on 2026-11-09, each tripping PHD2's
        single-instance check.
        """
        if not self._launch_lock.acquire(blocking=False):
            raise ApiError(409, f"{marker}_starting",
                           f"{label} is already starting; wait for it to come up")
        try:
            if up():
                return False
            unit = f"adp-{marker}"
            if self._systemd_run_bin() is not None:
                state = self._unit_state(unit)
                if state in ("active", "activating", "reloading"):
                    raise ApiError(409, f"{marker}_starting",
                                   f"{label} is still starting ({unit} is {state}); "
                                   "wait for it to come up")
                if state is not None:
                    self._systemctl("reset-failed", unit)   # free the name of a failed unit
                self._launch_unit(marker, unit, binary, args)
                proc = None
                dead = lambda: self._unit_death(unit)  # noqa: E731  (unit death, not a child)
            else:
                LOG.warning("systemd-run is not available: launching %s as a plain child", binary)
                live = self._live_launch(marker)
                if live is not None:
                    raise ApiError(409, f"{marker}_starting",
                                   f"{label} is still starting (pid {live.pid}); "
                                   "wait for it to come up")
                proc = self._launch(binary, args, marker)
                dead = lambda: self._exit_reason(proc) if proc.poll() is not None else None
            ok, why = self._wait_for_start(up, wait_s, dead, label, hint)
            if ok:
                return True
            if why:
                if proc is not None:
                    self._processes.pop(marker, None)   # it exited: forget it so a retry can relaunch
                raise ApiError(503, code, why)
            raise ApiError(503, code, timeout_message, detail=detail)
        finally:
            self._launch_lock.release()

    def _wait_for(self, condition, timeout: float, what: str) -> bool:
        deadline = time.monotonic() + max(0.0, timeout)
        while time.monotonic() < deadline:
            if condition():
                return True
            time.sleep(0.5)
        return condition()

    def _camera_connected(self) -> bool:
        if self.app is None:
            return False
        try:
            prop = self.app.indi.prop(self.camera_device, "CONNECTION")
        except Exception:
            return False
        if not prop:
            return False
        return (prop.get("values") or {}).get("CONNECT") == "On"

    def _mount_connected(self) -> bool:
        """The mount driver is connected to its controller (``status.mount.reachable``)."""
        if self.app is None:
            return False
        try:
            return bool(self.app.indi.mount_view().get("reachable"))
        except Exception:
            return False

    def _mount_present(self) -> bool:
        """The INDI server shows the mount device at all (its driver is loaded)."""
        if self.app is None:
            return False
        try:
            present = getattr(self.app.indi, "mount_present", None)
            if callable(present):
                return bool(present())
            return bool(self.app.indi.mount_view().get("reachable"))
        except Exception:
            return False

    def _holder(self, seq: dict) -> str:
        return f"Ekos sequence {seq.get('name') or 'sequence'}"

    def _alert(self, kind: str, message: str, level: str = "warn") -> None:
        if self.app is not None:
            try:
                self.app.alert(kind, message, level)
            except Exception as exc:
                LOG.warning("alert %s failed: %s", kind, _one_line(exc))

    def _phd2_alert(self, kind: str, message: str, level: str) -> None:
        self._alert(kind, message, level)

    def _mcp_error(self, exc: McpError, *, what: str) -> ApiError:
        if exc.kind == "token":
            return ApiError(503, "mcp_token", str(exc))
        if exc.kind == "tool":
            return ApiError(500, "mcp_tool", f"{what}: {exc}")
        if exc.kind == "protocol":
            return ApiError(503, "mcp_protocol", f"{what}: {exc}")
        return ApiError(503, "mcp_unavailable", f"{what}: {exc}")

    def _phd2_error(self, exc: Phd2Error, *, what: str) -> ApiError:
        message = f"{what}: {exc}"
        if "failed to connect: mount" in str(exc).lower():
            message = f"{message} -- {PHD2_MOUNT_CONNECT_HINT}"
        return ApiError(503, "phd2_unavailable", message)

    def _dbus_error(self, exc: DbusError, *, what: str) -> ApiError:
        return ApiError(503, "ekos_unavailable", f"{what}: {exc}")

    # ---- Ekos endpoints
    def api_start(self, request) -> dict:
        with self._kstars_op_lock:
            if self._restarting:
                raise ApiError(409, "kstars_restarting",
                               "KStars is restarting: wait for it to finish")
            self._starts += 1
        try:
            return self._start_ekos()
        finally:
            with self._kstars_op_lock:
                self._starts -= 1

    def _start_ekos(self) -> dict:
        """Start Ekos (the body of POST /api/ekos/start, also the second half of a restart).

        A failure that a fresh KStars would cure ends with "tap Restart KStars": connectDevices
        timing out (KStars is up but stuck, bench 2026-11-13), or any 503 while the ``adp-kstars``
        unit is in a failed state (KStars crashed)."""
        try:
            return self._start_ekos_once()
        except ApiError as exc:
            if exc.status == 503 and not exc.message.endswith(RESTART_HINT) \
                    and self._kstars_unit_failed():
                raise ApiError(exc.status, exc.code, f"{exc.message}; {RESTART_HINT}",
                               exc.exit_code, exc.detail) from None
            raise

    def _kstars_unit_failed(self) -> bool:
        if self._systemd_run_bin() is None:
            return False
        return self._unit_state(KSTARS_UNIT) == "failed"

    def _start_ekos_once(self) -> dict:
        if not self.config.dbus_enabled:
            raise ApiError(503, "ekos_dbus_disabled",
                           "D-Bus is disabled (ADP_EKOS_DBUS=0): start Ekos from VNC")
        started = time.monotonic()
        launched = self._ensure_launched(
            "kstars", self.config.kstars_bin, [], self._kstars_up, self.config.kstars_wait_s,
            "kstars_unavailable", "KStars", "KStars did not appear on the D-Bus session bus",
            hint="check the KStars window", detail={"launched": True, "bus": self.dbus.bus_address()})
        # KStars owns its bus name ~2 s after launch, but creates /KStars/Ekos later, so the first
        # Ekos call can fail with UnknownObject (bench 2026-11-09: Start Ekos 503'd at once and a
        # second tap worked). Keep asking until Ekos answers: the rest of the launch budget after a
        # fresh launch, a short grace when KStars was already running (it may still be starting).
        ready_by = (started + self.config.kstars_wait_s) if launched else (time.monotonic() + EKOS_READY_GRACE_S)
        try:
            profiles = self._profiles_when_ready(ready_by)
            if not profiles:
                # F17: right after a boot KStars answers getProfiles with [] while it loads its
                # profile list; only an empty list at the deadline means "still loading", and that
                # is never profile_missing (the earlier 31d8f14 fix waited for the Ekos object but
                # not for the list: the first tap of the night 409'd, a second tap worked).
                raise ApiError(503, "kstars_unavailable",
                               "KStars is still loading its profiles: tap Start Ekos again")
            if self.config.profile not in profiles:
                raise ApiError(409, "profile_missing",
                               f"the Ekos profile {self.config.profile!r} is not in KStars "
                               f"(found: {', '.join(profiles)})")
            selected = self.dbus.call(self.config.ekos_object, self.config.ekos_iface,
                                      self.config.methods["set_profile"],
                                      [("string", self.config.profile)])
            if selected and selected[0] is False:
                raise ApiError(503, "profile_failed", f"Ekos refused the profile {self.config.profile!r}")
            self.dbus.call(self.config.ekos_object, self.config.ekos_iface, self.config.methods["start"])
            if self.app is not None:
                # the INDI server has the mount *device* (its driver is loaded); connected comes
                # after connectDevices below -- "reachable" now means connected to the controller
                self._wait_for(self._mount_present, self.config.indi_wait_s, "INDI")
            try:
                self.dbus.call(self.config.ekos_object, self.config.ekos_iface,
                               self.config.methods["connect_devices"])
            except DbusError as exc:
                text = _one_line(exc)
                if "timed out" in text or "NoReply" in text or "Did not receive a reply" in text:
                    # KStars took the call and never answered: its INDI client is stuck, and a
                    # second Start in the same process does not cure it (bench 2026-11-13)
                    raise ApiError(503, "ekos_unavailable",
                                   f"starting Ekos: {text}; {RESTART_HINT}") from None
                raise
            mount = self._wait_for(self._mount_connected, self.config.connect_wait_s, "the mount")
            camera = self._wait_for(self._camera_connected, self.config.connect_wait_s, "the camera")
        except DbusError as exc:
            raise self._dbus_error(exc, what="starting Ekos") from None
        self.refresh(force=True)
        self._push_site()                       # after Ekos' own KStars site push (2026-11-17)
        return {"kstars": True, "ekos": True, "mount": mount, "camera": camera,
                "profile": self.config.profile, "launched": launched,
                "detail": None if (mount and camera) else "devices are still connecting"}

    def _call_when_ready(self, ready_by: float, object_path: str, interface: str, method: str, args=()):
        """``dbus.call`` retried every 0.5 s until it answers or ``ready_by`` passes (then re-raised)."""
        while True:
            try:
                return self.dbus.call(object_path, interface, method, args)
            except DbusError:
                if time.monotonic() >= ready_by:
                    raise
                time.sleep(0.5)

    def _profiles_when_ready(self, ready_by: float) -> list[str]:
        """Ekos' profile list, retried while the call fails or the list is still empty (F17).

        KStars takes its bus name ~2 s after launch but creates ``/KStars/Ekos`` later, and even
        then ``getProfiles`` can answer ``[]`` for a moment while KStars loads its list. Keep asking
        until the list is non-empty or ``ready_by`` passes; the caller turns a still-empty list into
        503 ``kstars_unavailable`` (never ``profile_missing``).
        """
        while True:
            raw = self._call_when_ready(ready_by, self.config.ekos_object, self.config.ekos_iface,
                                        self.config.methods["profiles"]) or []
            profiles = raw[0] if raw and isinstance(raw[0], list) else raw
            profiles = [str(p) for p in profiles]
            if profiles or time.monotonic() >= ready_by:
                return profiles
            time.sleep(0.5)

    def _push_site(self) -> None:
        """Re-push the night site to the mount after Ekos connected (adp_gps; best effort).

        The INDI GPSD driver is not in the ADP Platform profile (it disables NTP on every
        connect, measured 2026-11-17), so the mount's site comes from the app.  Ekos re-pushes
        KStars' own site on connect, so this must run after the devices are up.  The module is
        optional (ADP_APP_FEATURES); ``push_mount_site`` never raises.
        """
        try:
            module = importlib.import_module("adp_gps")
        except Exception:
            return
        push = getattr(module, "push_mount_site", None)
        if callable(push):
            push(self.app)

    def _stop_liveview(self) -> dict | None:
        """Stop a running live view first (N3, 2026-11-16 review).

        Stop Ekos takes the INDI server down with it, so a live-view worker that was still mid
        session would lose INDI, exit non-zero, and make the app raise the "tap Restart KStars"
        ``indi_hung`` advice for a normal end-of-night action.  The live view is stopped through
        its own stop path (stream off, snapshot restore, ``camera`` lock released) before
        ``Ekos.stop()`` is sent.  No app, no module, no session: nothing to do.
        """
        if self.app is None:
            return None
        try:
            module = importlib.import_module("adp_liveview_api")
        except Exception:                       # the module is optional (ADP_APP_FEATURES)
            return None
        stop = getattr(module, "stop", None)
        if not callable(stop):
            return None
        result = stop(self.app, "Ekos stopped")
        if result.get("stopped"):
            LOG.info("Ekos stop: live view stopped first (%s frames)", result.get("frames"))
        return result

    def api_stop(self, request) -> dict:
        liveview = self._stop_liveview()
        try:
            self.dbus.call(self.config.ekos_object, self.config.ekos_iface, self.config.methods["stop"])
        except DbusError as exc:
            raise self._dbus_error(exc, what="stopping Ekos") from None
        self.refresh(force=True)
        return {"stopped": True, "ekos": False, "liveview": liveview}

    # ---- restart: a fresh KStars + indiserver instead of reusing a stuck or crashed one
    def api_restart(self, request) -> dict:
        payload = request.json if isinstance(request.json, dict) else {}
        if payload.get("confirm") is not True:
            raise ApiError(400, "confirm_required", "confirm the KStars restart")
        # H12: with every USB device gone a fresh KStars finds no camera and no mount, so the
        # restart only costs a minute and hides the real cure (a reboot). "force" stays an escape
        # hatch in case the USB reading is ever wrong.
        if payload.get("force") is not True and self._usb_dead():
            raise ApiError(409, "usb_dead", adp_app.USB_DEAD_RESTART,
                           detail={"force": "restart anyway"})
        if not self.config.dbus_enabled:
            raise ApiError(503, "ekos_dbus_disabled",
                           "D-Bus is disabled (ADP_EKOS_DBUS=0): restart KStars from VNC")
        # never overridden by "force": killing INDI under a moving platform or a capture job
        self._refuse_restart_busy()
        if payload.get("force") is not True:
            if self.sequence_active():       # app-started, or one started inside Ekos/VNC
                self._refuse_sequence_running({"force": "restart anyway"})
            if self.guiding_active():
                raise ApiError(409, "phd2_guiding", "PHD2 is guiding: stop guiding first",
                               detail={"force": "restart anyway"})
        with self._kstars_op_lock:
            if self._restarting:
                raise ApiError(409, "kstars_restarting", "KStars is already restarting")
            if self._starts:
                raise ApiError(409, "kstars_starting",
                               "Start Ekos is still running: wait for it to finish, then restart")
            self._restarting = True
        try:
            stopped = self._stop_kstars_guarded()
            self.refresh(force=True)
            result = self._start_ekos()
        finally:
            with self._kstars_op_lock:
                self._restarting = False
        result["restarted"] = True
        result["stopped"] = stopped
        return result

    def _usb_dead(self) -> bool:
        """The core's UsbMonitor reports every USB device gone (H12); False without an app."""
        probe = getattr(self.app, "usb_dead", None) if self.app is not None else None
        if not callable(probe):
            return False
        try:
            return bool(probe())
        except Exception:
            return False

    def _refuse_restart_busy(self) -> None:
        """409 while the platform moves or something other than our own sequence has the camera."""
        if self.app is None:
            return
        motion = self.app.locks.holder("motion")
        ops = getattr(self.app, "motion_ops_active", None)
        if motion or (callable(ops) and ops()):
            raise ApiError(409, "motion_busy",
                           f"the platform is moving ({motion or 'a hold or step'}): "
                           "stop it first, then restart KStars")
        camera = self.app.locks.holder("camera")
        with self._lock:
            own = self._holder(self._seq) if self._seq is not None else None
        if camera and camera != own:
            raise ApiError(409, "camera_busy",
                           f"the camera is busy ({camera}): stop it first, then restart KStars")

    def _stop_kstars_guarded(self) -> dict:
        """``_stop_kstars`` with the motion lock held, so no nudge, hold or slew starts while INDI
        goes down; re-checks the busy state now that the lock makes it stable."""
        holder = "KStars restart"
        if self.app is not None and not self.app.locks.acquire("motion", holder):
            raise ApiError(409, "motion_busy",
                           f"the platform is moving ({self.app.locks.holder('motion') or 'busy'}): "
                           "stop it first, then restart KStars")
        try:
            if self.app is not None:
                ops = getattr(self.app, "motion_ops_active", None)
                if callable(ops) and ops():
                    raise ApiError(409, "motion_busy",
                                   "the platform is moving (a hold or step): stop it first, "
                                   "then restart KStars")
            return self._stop_kstars()
        finally:
            if self.app is not None:
                self.app.locks.release("motion", holder)

    def _pids(self, *pgrep_args) -> list[int]:
        """``pgrep <args>`` as a list of pids ([] when none match or pgrep cannot run)."""
        try:
            proc = subprocess.run(["pgrep", *pgrep_args], capture_output=True, text=True, timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            return []
        return [int(item) for item in proc.stdout.split() if item.isdigit()]

    def _kstars_unit_pid(self) -> int | None:
        rc, out = self._systemctl("show", KSTARS_UNIT, "-p", "ActiveState", "-p", "MainPID")
        if rc != 0:
            return None
        props = self._unit_props(out)
        if props.get("ActiveState") not in ("active", "activating", "reloading", "deactivating"):
            return None
        try:
            return int(props.get("MainPID") or 0) or None
        except ValueError:
            return None

    @staticmethod
    def _wait_gone(alive, timeout: float) -> bool:
        deadline = time.monotonic() + max(0.0, timeout)
        while alive():
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.1)
        return True

    def _check_kstars_owned(self, use_unit: bool, child) -> None:
        """Raise unless a running KStars (if any) is the app's own; nothing is sent or killed."""
        if child is not None:
            return                                   # our own plain child is alive
        if use_unit:
            rc, out = self._systemctl("show", KSTARS_UNIT, "-p", "LoadState", "-p", "ActiveState")
            if rc == 0:
                props = self._unit_props(out)
                state = None if props.get("LoadState") == "not-found" else props.get("ActiveState")
                if state in ("active", "activating", "reloading", "deactivating"):
                    return                           # our own unit holds a live KStars
            elif rc != 4:                            # 4: no such unit (nothing of ours)
                if self._kstars_up():
                    raise ApiError(503, "systemd_unavailable",
                                   "cannot ask the user session's systemd about adp-kstars "
                                   "(systemctl --user failed), so the app cannot tell its own "
                                   "KStars from one started in the desktop: close KStars in the "
                                   "desktop, then tap Start Ekos")
                return
        # A failed/absent unit or no child: a KStars on the bus now was not started by the app
        # (its own crashed KStars is off the bus, and a failed unit is reset in the stop below).
        if self._kstars_up():
            raise ApiError(409, "kstars_foreign",
                           "KStars was started outside the app: close it in the desktop, then "
                           "tap Start Ekos")

    def _stop_kstars(self) -> dict:
        """Stop Ekos, the KStars this app started and the indiserver that KStars started.

        Conservative by design: only the app's own ``adp-kstars`` unit (systemd stops its whole
        control group, which holds the indiserver KStars spawned) or the app's own plain child (its
        process group) is stopped, and the only indiserver ever signalled directly is one that was
        a child of that KStars when the restart began. A KStars someone started from the desktop,
        or dragon-capture's private indiserver, is never touched.

        Ownership is decided before anything is sent: a KStars on the bus with neither a live
        ``adp-kstars`` unit nor a live app-launched child is someone else's -- 409
        ``kstars_foreign`` with no Ekos.stop() and no kill. When ``systemctl --user`` itself fails
        the app cannot tell its own KStars from a foreign one: 503 ``systemd_unavailable``. If
        KStars is still on the bus after the stop, the restart is refused with 409
        ``kstars_foreign`` too. MOTION Off is sent (best effort) before anything is stopped.
        """
        steps = {"ekos_stop": False, "unit": None, "child": False, "indiserver_killed": [],
                 "camera_lock_released": False}
        use_unit = self._systemd_run_bin() is not None
        child = self._live_launch("kstars")
        self._check_kstars_owned(use_unit, child)
        if self.app is not None:   # 0. the platform must not be left pressing while INDI goes down
            try:
                self.app.motion_stop()
            except Exception as exc:
                LOG.warning("restart: MOTION Off before the restart failed: %s", _one_line(exc))
        try:   # 1. ask Ekos nicely; a stuck KStars does not answer, and that is fine
            self.dbus.call(self.config.ekos_object, self.config.ekos_iface,
                           self.config.methods["stop"], timeout=RESTART_DBUS_STOP_S)
            steps["ekos_stop"] = True
        except DbusError as exc:
            LOG.info("restart: Ekos did not stop over D-Bus (%s); stopping KStars anyway",
                     _one_line(exc))
        kstars_pid = self._kstars_unit_pid() if use_unit else (child.pid if child else None)
        indiservers = self._pids("-P", str(kstars_pid), "-x", "indiserver") if kstars_pid else []
        if use_unit:   # 2. the transient user unit
            state = self._unit_state(KSTARS_UNIT)
            steps["unit"] = state
            if state is not None:
                self._systemctl("stop", KSTARS_UNIT, timeout=RESTART_UNIT_STOP_S)
                if self._unit_state(KSTARS_UNIT) in ("active", "activating", "reloading",
                                                     "deactivating"):
                    LOG.warning("restart: %s ignored the stop; killing it", KSTARS_UNIT)
                    self._systemctl("kill", "--signal=SIGKILL", KSTARS_UNIT,
                                    timeout=RESTART_KILL_WAIT_S)
                    self._wait_gone(lambda: self._unit_state(KSTARS_UNIT) in (
                        "active", "activating", "reloading", "deactivating"), RESTART_KILL_WAIT_S)
                # a core-dumped or killed unit stays "failed" and keeps its name: free it
                self._systemctl("reset-failed", KSTARS_UNIT)
        if child is not None:   # 3. the plain-child fallback: our child's own process group
            steps["child"] = True
            for sig in (signal.SIGTERM, signal.SIGKILL):
                try:
                    os.killpg(child.pid, sig)   # _launch used start_new_session: pgid == pid
                except (ProcessLookupError, PermissionError):
                    break
                except OSError as exc:
                    LOG.warning("restart: cannot signal KStars pid %s: %s", child.pid,
                                _one_line(exc))
                    break
                if self._wait_gone(lambda: child.poll() is None, RESTART_KILL_WAIT_S):
                    break
            self._processes.pop("kstars", None)
        # 4. an indiserver that outlived the KStars that started it (never anyone else's)
        for pid in indiservers:
            for sig in (signal.SIGTERM, signal.SIGKILL):
                if pid not in self._pids("-x", "indiserver"):
                    break
                try:
                    os.kill(pid, sig)
                except OSError:
                    break
                if pid not in steps["indiserver_killed"]:
                    steps["indiserver_killed"].append(pid)
                self._wait_gone(lambda: pid in self._pids("-x", "indiserver"), RESTART_KILL_WAIT_S)
        if not self._wait_gone(self._kstars_up, RESTART_DOWN_WAIT_S):
            raise ApiError(409, "kstars_foreign",
                           "KStars is still running and was not started by the app: close it in "
                           "the desktop, then tap Start Ekos", detail={"stopped": steps})
        # 5. the camera lock of a sequence this module started: its KStars is gone
        with self._lock:
            seq = self._seq
            self._seq = None
            frames = ((self._status or {}).get("capture") or {}).get("frame")
        if seq is not None:
            if self.app is not None:
                self.app.locks.release("camera", self._holder(seq))
            self._record_last_sequence(seq, state="Stopped", frames=frames)
            steps["camera_lock_released"] = True
        self._persist()
        return steps

    def api_sequences(self, request) -> dict:
        sequences = []
        dirs = []
        for directory in self.sequence_dirs():
            dirs.append(str(directory))
            try:
                entries = sorted(directory.iterdir(), key=lambda p: p.name)
            except OSError:
                continue
            for entry in entries:
                try:
                    if not entry.is_file() or entry.suffix.lower() != ".esq":
                        continue
                    info = entry.stat()
                except OSError:
                    continue
                sequences.append({"name": entry.name, "path": str(entry), "dir": str(directory),
                                  "size": info.st_size, "mtime": info.st_mtime,
                                  "template": entry.name == self.config.template.name,
                                  "jobs": read_esq_jobs(entry)})
        return {"dirs": dirs, "sequences": sequences, "template": str(self.config.template),
                "template_exists": self.config.template.is_file()}

    def sequence_dirs(self) -> list[Path]:
        dirs = list(self.config.sequence_dirs)
        if self.app is not None:
            extra = self.app.state.get("ekos_sequence_dirs")
            if isinstance(extra, list):
                for item in extra:
                    path = Path(str(item)).expanduser()
                    if path not in dirs:
                        dirs.append(path)
        return dirs

    def _resolve_sequence_file(self, raw: str) -> Path:
        path = Path(str(raw)).expanduser()
        try:
            path = path.resolve()
        except OSError:
            raise ApiError(400, "bad_request", f"cannot resolve {raw!r}") from None
        allowed = []
        for directory in self.sequence_dirs():
            try:
                allowed.append(directory.resolve())
            except OSError:
                continue
        if not any(path.is_relative_to(directory) for directory in allowed):
            raise ApiError(409, "sequence_outside_dirs",
                           "the sequence file must live in one of the sequence folders")
        if not path.is_file() or path.suffix.lower() != ".esq":
            raise ApiError(404, "sequence_missing", f"no .esq file at {path}")
        return path

    def api_sequence_start(self, request) -> dict:
        payload = request.json if isinstance(request.json, dict) else {}
        file_arg = payload.get("file")
        quick = payload.get("quick")
        if (file_arg is not None) == (quick is not None):
            raise ApiError(400, "bad_request", 'give exactly one of {"file": ...} or {"quick": {...}}')
        notes: list = []
        if file_arg is not None:
            if not isinstance(file_arg, str) or not file_arg.strip():
                raise ApiError(400, "bad_request", "sequence.file must be a non-empty path")
            path = self._resolve_sequence_file(file_arg)
            jobs = read_esq_jobs(path)
            sequence = {"name": path.name, "path": str(path), "quick": False, "jobs": jobs}
            frames = esq_frames(jobs)
            if frames:
                sequence["frames_planned"] = frames
            self._refuse_unsafe_start(jobs)
            durations = esq_durations(path)
            if durations is not None:
                # the 3.3 preconditions: refuse (409 preconditions) unless accept_warnings, notes
                # for the info items; a calibration-only sequence skips them all
                checks = self._sequence_preconditions(payload, platform_s=durations[1],
                                                      total_s=durations[0])
                sequence["estimate_min"] = checks["estimate_min"]
                notes = checks["notes"]
        else:
            sequence, notes = self._quick_sequence(quick, payload)
        jobs = sequence.get("jobs") or []
        target = str(jobs[0].get("target") or "") if jobs else ""
        holder = self._holder(sequence)
        if self.app is not None and not self.app.locks.acquire("camera", holder):
            current = self.app.locks.holder("camera") or "another action"
            raise ApiError(409, "camera_busy", f"camera busy: {current}")
        try:
            if not self.dbus.available():
                raise ApiError(503, "ekos_dbus_disabled",
                               "D-Bus is disabled (ADP_EKOS_DBUS=0): start sequences from Ekos")
            try:
                self.dbus.call(self.config.capture_object, self.config.capture_iface,
                               self.config.methods["clear_sequence"])
                loaded = self.dbus.call(self.config.capture_object, self.config.capture_iface,
                                        self.config.methods["load_sequence"],
                                        [("string", str(Path(sequence["path"]))),
                                         ("string", self.config.train), ("boolean", True),
                                         ("string", str(target))])
                if loaded and loaded[0] is False:
                    raise ApiError(422, "sequence_load_failed",
                                   "Ekos could not load the sequence file", detail={"file": sequence["path"]})
                started = self.dbus.call(self.config.capture_object, self.config.capture_iface,
                                         self.config.methods["capture_start"],
                                         [("string", self.config.train)])
            except DbusError as exc:
                raise self._dbus_error(exc, what="starting the sequence") from None
            if started and isinstance(started[0], str) and started[0] == "" and self.config.train:
                raise ApiError(503, "capture_start_failed",
                               f"Ekos has no optical train named {self.config.train!r}")
        except ApiError:
            if self.app is not None:
                self.app.locks.release("camera", holder)
            raise
        with self._lock:
            exposure_s = float(jobs[0].get("exposure_s") or 0.0) if jobs else 0.0
            sequence.update({"started_at": adp_app.utc_iso(), "started_epoch": time.time(),
                             "started_mono_s": round(adp_app.boottime(), 3), "seen_running": False,
                             "no_frame_alerted": False,
                             "first_frame_by_epoch": round(time.time() + exposure_s
                                                           + FIRST_FRAME_GRACE_S, 3)})
            self._seq = sequence
        self._persist()
        self.refresh(force=True)
        # 3.5: adopt the sequence target for Where am I under the spec's rule (keeps the user's
        # target when it is newer than the last START reset; the phone then offers Use <target>)
        _apply_sequence_target(self.app, target)
        return {"ok": True, "sequence": sequence, "state": "started", "notes": notes}

    def _refuse_unsafe_start(self, jobs: list[dict]) -> None:
        """The refusals no ``accept_warnings`` overrides, for every frame type (Darks too): the SSD
        the jobs save to is gone or hung, or a sequence is already running (the start clears Ekos'
        queue). The SSD comes first, before any D-Bus call; it is never replaced by the SD card."""
        if any(_on_ssd(self.app, job.get("directory")) for job in jobs):
            state = _ssd_state(self.app, wait_s=SEQUENCE_SSD_WAIT_S)
            message = SSD_REFUSALS.get(state)
            if message is not None:
                raise ApiError(409, "ssd_unmounted", message,
                               detail={"items": [{"code": "ssd_unmounted", "severity": "error",
                                                  "message": message}], "ssd": state})
        if self._sequence_running_now():
            self._refuse_sequence_running()

    def _sequence_preconditions(self, payload: dict, *, platform_s: float, total_s: float) -> dict:
        """Collect the Light-sequence start conditions (night-start 3.3).

        ``platform_s`` is the part that needs tracking (0 for calibration-only files).  Every unmet
        condition of a Light sequence becomes one item {"code", "message", "severity"}; non-info
        items refuse the start with 409 ``preconditions`` (error.detail carries the items plus
        ``estimate_min``/``left_min``/``unaccepted``) unless ``accept_warnings`` covers every warn
        code (``true``, or the list of codes the user reviewed -- F6).  Info items
        never refuse; they come back in the 200 answer as ``notes``.  A calibration-only sequence
        (platform_s 0) skips the mount, travel, position and guiding checks.  Returns
        {"items", "notes", "estimate_min", "left_min"}.
        """
        out: dict = {"items": [], "notes": [], "estimate_min": round(float(total_s) / 60.0, 1),
                     "left_min": None}
        _accepted_warnings(payload.get("accept_warnings"))      # 400 on a malformed value first
        if self.app is None or platform_s <= 0:
            return out
        items = out["items"]
        night = adp_app.night_status(self.app)
        mount = self.app.indi.mount_view()
        if not mount.get("reachable"):
            items.append({"code": "mount_unreachable", "severity": "warn",
                          "message": str(mount.get("detail")
                                         or "the mount is not reachable: tap Start Ekos")})
        else:
            if mount.get("tracking") is False:
                message = "the mount is not tracking: stars will trail"
                if "limit" in str(mount.get("error") or "").lower():
                    message += " (Reset mount position on the Mount screen)"
                items.append({"code": "not_tracking", "severity": "warn", "message": message})
            if mount.get("error"):
                items.append({"code": "mount_error", "severity": "warn",
                              "message": f"the mount reports: {mount['error']}"})
        position = night.get("position") or {}
        if position.get("state") != "done":
            items.append({"code": "position_not_synced", "severity": "warn",
                          "message": str(position.get("detail")
                                         or "the mount position is not synced: Where am I, then Sync Ekos")})
        try:
            travel = self.app.travel.status()
        except Exception as exc:
            LOG.warning("travel status for the sequence preconditions failed: %s", _one_line(exc))
            travel = {}
        left_min = travel.get("left_min")
        out["left_min"] = float(left_min) if left_min is not None else None
        if travel.get("reset_at") is None:
            items.append({"code": "travel_not_reset", "severity": "warn",
                          "message": str(travel.get("reason")
                                         or "the platform was not set at START this boot: rewind it "
                                            "and tap Platform is at START")})
        if left_min is not None and float(platform_s) > float(left_min) * 60.0:
            needed_min = round(float(platform_s) / 60.0, 1)
            items.append({"code": "exceeds_travel", "severity": "warn",
                          "message": (f"the sequence needs about {needed_min:g} min but the platform "
                                      f"has about {float(left_min):g} min of travel left: shorten "
                                      "it, or rewind the platform and tap Platform is at START")})
        guiding = night.get("guiding") or {}
        if guiding.get("state") != "done":
            items.append({"code": "not_guiding", "severity": "info",
                          "message": str(guiding.get("detail") or "PHD2 is not guiding")})
        alignment = night.get("alignment") or {}
        if alignment.get("state") != "done":
            items.append({"code": "no_alignment_tonight", "severity": "info",
                          "message": str(alignment.get("detail")
                                         or "no polar alignment result tonight")})
        warnings = [item for item in items if item["severity"] != "info"]
        accepted = _accepted_warnings(payload.get("accept_warnings"))
        unaccepted = [item["code"] for item in warnings
                      if accepted is not True and item["code"] not in accepted]
        if unaccepted:
            codes = ", ".join(item["code"] for item in warnings)
            message = (f"the sequence has unmet preconditions ({codes}): "
                       "review them and start anyway")
            if accepted:
                # F6 (review 2026-11-18): a condition the user never saw (a sheet left open while
                # the mount dropped out) is not overridden by the warnings they did accept
                message = (f"new unmet preconditions since you reviewed them "
                           f"({', '.join(unaccepted)}): review them again")
            raise ApiError(409, "preconditions", message,
                           detail={"items": items, "estimate_min": out["estimate_min"],
                                   "left_min": out["left_min"], "unaccepted": unaccepted})
        out["notes"] = [item for item in items if item["severity"] == "info"]
        return out

    def _quick_sequence(self, quick, payload: dict | None = None) -> tuple:
        """Write the quick .esq and return ``(sequence, notes)``. Refuses before any file is written."""
        if not isinstance(quick, dict):
            raise ApiError(400, "bad_request", '{"quick": {...}} must be an object')
        target = str(quick.get("target") or "").strip()
        if not target:
            raise ApiError(400, "bad_request", "quick.target is required")
        if len(target) > 64 or "/" in target or "\\" in target:
            raise ApiError(400, "bad_request", "quick.target must be a short object name")
        try:
            exposure_s = float(quick.get("exposure_s"))
            count = int(quick.get("count"))
        except (TypeError, ValueError):
            raise ApiError(400, "bad_request", "quick.exposure_s and quick.count are required") from None
        if not 0.001 <= exposure_s <= 3600:
            raise ApiError(400, "bad_request", "quick.exposure_s must be between 0.001 and 3600 s")
        if not 1 <= count <= 10000:
            raise ApiError(400, "bad_request", "quick.count must be between 1 and 10000")
        gain = quick.get("gain")
        offset = quick.get("offset")
        try:
            gain = None if gain in (None, "") else float(gain)
            offset = None if offset in (None, "") else float(offset)
        except (TypeError, ValueError):
            raise ApiError(400, "bad_request", "quick.gain and quick.offset must be numbers") from None
        # before the file is written: a refused sequence leaves no .esq behind
        template_jobs = read_esq_jobs(self.config.template)
        self._refuse_unsafe_start(template_jobs[:1])        # a quick sequence keeps the first job only
        template_type = str((template_jobs[0].get("type") if template_jobs else "") or "")
        total_s = sequence_seconds(exposure_s, count)
        platform_s = 0.0 if template_type.lower() in CALIBRATION_FRAME_TYPES else total_s
        checks = self._sequence_preconditions(payload or {}, platform_s=platform_s, total_s=total_s)
        style = gain_offset_style(self.app, self.camera_device)
        quick_dir = self.config.sequences_dir / QUICK_SEQUENCES_SUBDIR
        path = build_quick_sequence(self.config.template, target=target, exposure_s=exposure_s,
                                    count=count, gain=gain, offset=offset,
                                    out_dir=quick_dir, style=style)
        try:
            prune_quick_sequences(quick_dir, protect=path)   # H8: keep the folder tidy
        except Exception as exc:                             # never fail a start over tidying
            LOG.warning("quick sequence prune failed: %s", _one_line(exc))
        jobs = read_esq_jobs(path)
        return ({"name": path.name, "path": str(path), "quick": True, "jobs": jobs,
                 "target": target, "frames_planned": count, "estimate_min": checks["estimate_min"]},
                checks["notes"])

    def api_sequence_stop(self, request) -> dict:
        was_running = self._seq is not None
        with self._lock:
            frames = ((self._status or {}).get("capture") or {}).get("frame")
        if not self.dbus.available():
            raise ApiError(503, "ekos_dbus_disabled",
                           "D-Bus is disabled (ADP_EKOS_DBUS=0): stop the sequence in Ekos")
        try:
            self.dbus.call(self.config.capture_object, self.config.capture_iface,
                           self.config.methods["capture_stop"])
        except DbusError as exc:
            raise self._dbus_error(exc, what="stopping the sequence") from None
        with self._lock:
            seq = self._seq
            self._seq = None
        if seq is not None:
            if self.app is not None:
                self.app.locks.release("camera", self._holder(seq))
            self._record_last_sequence(seq, state="Stopped", frames=frames)
        self._persist()
        self.refresh(force=True)
        return {"stopped": True, "was_running": was_running}

    def api_last_frame(self, request) -> dict:
        try:
            info = self.mcp.call("image_last_info", {})
        except McpError as exc:
            raise self._mcp_error(exc, what="reading the last frame") from None
        return {"frame": info, "at": adp_app.utc_iso()}

    # ---- PHD2 endpoints
    def _phd2_call(self, method: str, params: dict | None = None, timeout: float = 8.0, *,
                   what: str):
        try:
            return self.phd2.call(method, params, timeout=timeout)
        except Phd2Error as exc:
            raise self._phd2_error(exc, what=what) from None

    def _phd2_ensure_running(self) -> bool:
        host, port = self.config.phd2_host, self.config.phd2_port
        if self._port_open(host, port):
            return False
        launched = self._ensure_launched(
            "phd2", self.config.phd2_bin, list(self.config.phd2_args),
            lambda: self._port_open(host, port, 0.5), self.config.phd2_launch_wait_s,
            "phd2_unavailable", "PHD2", f"PHD2 did not open {host}:{port}",
            hint="check the PHD2 window and profile")
        if launched:
            self._wait_for(self.phd2.connected, 10.0, "the PHD2 event connection")
        return launched

    def _phd2_select_profile(self) -> str | None:
        profiles = self._phd2_call("get_profiles", {}, what="listing PHD2 profiles") or []
        wanted = self.config.phd2_profile
        chosen = None
        for profile in profiles if isinstance(profiles, list) else []:
            if not isinstance(profile, dict):
                continue
            if str(profile.get("name") or "").lower() == wanted.lower():
                chosen = profile
                break
        if chosen is None:
            return None
        try:
            connected = bool(self._phd2_call("get_connected", {}, what="PHD2 state"))
        except ApiError:
            connected = False
        if not connected:
            self._phd2_call("set_profile", {"id": chosen.get("id")}, timeout=30.0,
                            what="selecting the PHD2 profile")
        return str(chosen.get("name"))

    def api_phd2_start(self, request) -> dict:
        launched = self._phd2_ensure_running()
        profile = self._phd2_select_profile()
        self._phd2_call("set_connected", {"connected": True}, timeout=60.0, what="connecting PHD2")
        self._phd2_call("loop", {}, what="starting the PHD2 loop")
        state = self._phd2_call("get_app_state", {}, what="reading the PHD2 state")
        connected = bool(self._phd2_call("get_connected", {}, what="PHD2 state"))
        return {"running": True, "launched": launched, "profile": profile, "connected": connected,
                "state": state, "detail": None if profile else
                f"PHD2 profile {self.config.phd2_profile!r} not found; set it up in PHD2 (B4)"}

    def api_phd2_connect(self, request) -> dict:
        profile = self._phd2_select_profile()
        self._phd2_call("set_connected", {"connected": True}, timeout=60.0, what="connecting PHD2")
        connected = bool(self._phd2_call("get_connected", {}, what="PHD2 state"))
        return {"connected": connected, "profile": profile}

    def api_phd2_loop(self, request) -> dict:
        self._phd2_call("loop", {}, what="starting the PHD2 loop")
        return {"state": self._phd2_call("get_app_state", {}, what="reading the PHD2 state")}

    def api_phd2_find_star(self, request) -> dict:
        position = self._phd2_call("find_star", {}, timeout=15.0, what="selecting a guide star")
        result = {"lock_position": position}
        # PHD2 2.6.14 answers with [x, y]; the docs say {"X": .., "Y": ..}: expose both
        if isinstance(position, (list, tuple)) and len(position) == 2:
            result["x"], result["y"] = position[0], position[1]
        elif isinstance(position, dict):
            result["x"], result["y"] = position.get("X"), position.get("Y")
        return result

    def api_phd2_guide(self, request) -> dict:
        payload = request.json if isinstance(request.json, dict) else {}
        recalibrate = payload.get("recalibrate", False)
        if not isinstance(recalibrate, bool):
            raise ApiError(400, "bad_request", "recalibrate must be true or false")
        # the settle wait can run for ~70 s, so a second Guide tap must not start another guide
        # (PHD2 would recalibrate/restart mid-settle); the loop/find_star/stop routes are idempotent
        if not self._guide_lock.acquire(blocking=False):
            raise ApiError(409, "busy", "PHD2 is already starting to guide")
        try:
            return self._phd2_guide_locked(recalibrate)
        finally:
            self._guide_lock.release()

    def _phd2_guide_locked(self, recalibrate: bool = False) -> dict:
        settle = {"pixels": self.config.phd2_settle_pixels, "time": self.config.phd2_settle_time,
                  "timeout": self.config.phd2_settle_timeout}
        self.phd2.mark_settle_pending()
        self._phd2_call("find_star", {}, timeout=15.0, what="selecting a guide star")
        self._phd2_call("guide", {"settle": settle, "recalibrate": bool(recalibrate)},
                        timeout=float(self.config.phd2_settle_timeout) + 30.0, what="starting to guide")
        deadline = time.monotonic() + float(self.config.phd2_settle_timeout) + 10.0
        state = None
        while time.monotonic() < deadline:
            state = self._phd2_call("get_app_state", {}, timeout=5.0, what="reading the PHD2 state")
            if state in ("Guiding", "LostLock", "Calibrating"):
                break
            time.sleep(1.0)
        # Calibrating counts: PHD2 calibrates first when it has to (always with recalibrate), for
        # minutes, and then guides by itself
        if state not in ("Guiding", "LostLock", "Calibrating"):
            raise ApiError(503, "phd2_not_guiding", f"PHD2 did not start guiding (state: {state})")
        return {"state": state, "settle": settle, "recalibrate": bool(recalibrate)}

    def api_phd2_stop(self, request) -> dict:
        self.phd2.mark_stop_requested()
        self._phd2_call("stop_capture", {}, what="stopping PHD2")
        state = None
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            state = self._phd2_call("get_app_state", {}, timeout=5.0, what="reading the PHD2 state")
            if state not in ("Guiding", "LostLock", "Looping", "Selected", "Calibrating"):
                break
            time.sleep(0.5)
        return {"state": state}


# --- module-level exports ---------------------------------------------------------------------------

_SERVICE: EkosService | None = None
_SERVICE_LOCK = threading.Lock()


def _service() -> EkosService:
    global _SERVICE
    with _SERVICE_LOCK:
        if _SERVICE is None:
            _SERVICE = EkosService(None, EkosConfig.from_env())
        return _SERVICE


def sequence_active(app=None) -> bool:
    """True while an Ekos sequence is running (app-started or started inside Ekos); never raises.

    For the mount routes that must not move under a running sequence (409 sequence_running)."""
    try:
        service = _SERVICE
        return bool(service is not None and service.sequence_active())
    except Exception as exc:
        LOG.debug("sequence_active failed: %s", _one_line(exc))
        return False


def _whereami_module():
    try:
        import adp_whereami  # noqa: PLC0415  (optional: only when that module is deployed)
    except Exception:
        return None
    return adp_whereami


def _apply_sequence_target(app, name: str) -> None:
    """3.5: let adp_whereami set/adopt the framing target (silent when the module is missing)."""
    if app is None:
        return
    module = _whereami_module()
    fn = getattr(module, "apply_sequence_target", None) if module is not None else None
    if not callable(fn):
        return
    try:
        fn(app, name)
    except Exception as exc:
        LOG.warning("setting the Where am I target from the sequence failed: %s", _one_line(exc))


def mcp_call(tool: str, args: dict | None = None, *, full: bool = False) -> dict:
    """One allowlisted Ekos MCP tool call; raises :class:`McpError` on any failure."""
    return _service().mcp.call(tool, args, full=full)


def mcp_call_content(tool: str, args: dict | None = None, *, full: bool = False) -> dict:
    """Raw MCP content blocks (image/text); raises :class:`McpError` on any failure."""
    return _service().mcp.call_content(tool, args, full=full)


def mcp_available() -> bool:
    """Cheap cached MCP reachability check (initialize probe at most every 30 s)."""
    return _service().mcp.available()


def mount_coords(app=None) -> dict | None:
    """Raw MCP ``mount_coords`` result, or None when MCP is unavailable; never raises."""
    try:
        return _service().mcp.call("mount_coords", {})
    except McpError as exc:
        LOG.debug("mount_coords unavailable: %s", _one_line(exc))
        return None


def catalog_search(query: str) -> dict | None:
    """MCP ``catalog_search`` result for a target name, or None; never raises."""
    try:
        return _service().mcp.call("catalog_search", {"query": query})
    except McpError as exc:
        LOG.debug("catalog_search unavailable: %s", _one_line(exc))
        return None


def phd2_state(app=None) -> dict | None:
    """PHD2 state for the section 4.4 nudge refusals; None when PHD2 is unknown; never raises.

    ``guiding`` means PHD2 may move the mount (``PHD2_GUIDING_STATES``): ``Calibrating`` and
    ``LostLock`` too, so it is a reason to refuse a move, never a sign of healthy guiding.
    """
    try:
        service = _service()
        if service._thread is None and app is not None:
            service.start()
        status = service.phd2.status()
    except Exception:
        return None
    if not status.get("running"):
        return None
    state = status.get("state")
    return {"running": True, "connected": bool(status.get("connected")), "state": state,
            "guiding": str(state or "").lower() in PHD2_GUIDING_STATES,
            "rms_ra_arcsec": status.get("rms_ra_arcsec"), "rms_ra_px": status.get("rms_ra_px"),
            "at": status.get("at")}


def phd2_reconnect(app=None) -> dict:
    """Reconnect PHD2's equipment connection; return status rather than raising (F7 mount route).

    PHD2 refuses ``set_connected`` while it is capturing ("cannot disconnect equipment while
    capture active", bench 2026-11-12). So when it is only looping (app state ``Looping``) the
    loop is stopped first (``stop_capture``), the equipment is reconnected and looping is started
    again (``loop``); ``detail`` says so. This never happens while PHD2 guides, calibrates or has
    lost the star: that is refused here as well as by the mount route.
    """
    looping = False
    stopped_loop = False
    try:
        service = _service()
        if not service.phd2.connected():
            return {"reconnected": True, "detail": None}
        connected = service.phd2.call("get_connected", {}, timeout=5.0)
        if not connected:
            return {"reconnected": True, "detail": None}
        state = str(service.phd2.call("get_app_state", {}, timeout=5.0) or "")
        if state.lower() in PHD2_GUIDING_STATES or state.lower() == "paused":
            return {"reconnected": False,
                    "detail": f"PHD2 is guiding ({state}): stop guiding first"}
        looping = state == "Looping"
        if looping:
            service.phd2.mark_stop_requested()
            service.phd2.call("stop_capture", {}, timeout=8.0)
            stopped_loop = True
            deadline = time.monotonic() + PHD2_LOOP_STOP_WAIT_S
            while time.monotonic() < deadline:
                if str(service.phd2.call("get_app_state", {}, timeout=5.0) or "") != "Looping":
                    break
                time.sleep(0.2)
        service.phd2.call("set_connected", {"connected": False}, timeout=30.0)
        service.phd2.call("set_connected", {"connected": True}, timeout=60.0)
        if looping:
            service.phd2.call("loop", {}, timeout=8.0)
            return {"reconnected": True,
                    "detail": "PHD2 was looping: stopped the loop, reconnected, looping again"}
        return {"reconnected": True, "detail": None}
    except Exception as exc:
        detail = _one_line(exc)
        if stopped_loop:
            detail += "; the PHD2 loop was stopped and not restarted: tap Loop on the Guide screen"
        return {"reconnected": False, "detail": detail}


def capture_dir(app=None) -> Path | None:
    """The Ekos capture directory in use: D-Bus value, override, SSD ``ekos/``, buffer ``ekos/``.

    The SSD is only looked at while ``ssd_state()`` says it is there and answering (H12)."""
    service = _SERVICE
    if service is not None and service._capture_dir_known is not None:
        return service._capture_dir_known
    config = service.config if service is not None else EkosConfig.from_env()
    if config.capture_dir_override is not None:
        return config.capture_dir_override
    candidates = []
    if app is not None and _ssd_state(app) == "ok":
        candidates.append(Path(app.config.ssd_root) / "Astrophotography" / "ekos")
    candidates.append(Path.home() / "adp-buffer" / "Astrophotography" / "ekos")
    for candidate in candidates:
        try:
            if candidate.is_dir():
                return candidate
        except OSError:
            continue
    return None


def _indi_ra_dec(app, device: str) -> dict | None:
    try:
        prop = app.indi.prop(device, "EQUATORIAL_EOD_COORD")
    except Exception:
        return None
    values = (prop or {}).get("values") or {}
    try:
        return {"ra_h": float(values["RA"]), "dec_deg": float(values["DEC"])}
    except (KeyError, TypeError, ValueError):
        return None


def mount_sync_verify(app, ra_h: float, dec_deg: float, *, tolerance_deg: float = 0.1,
                      timeout: float = 10.0) -> dict:
    """MCP ``mount_sync`` (full token) plus the section 5.11 read-back; never raises.

    Success requires both MCP ``mount_coords`` and INDI ``EQUATORIAL_EOD_COORD`` within
    ``tolerance_deg`` of the requested position: a ``{"success": true}`` reply alone is not proof.
    """
    result = {"success": False, "mcp": None, "indi": None, "detail": "", "attempts": 0,
              "ra_h": ra_h, "dec_deg": dec_deg, "tolerance_deg": tolerance_deg}
    try:
        _service().mcp.call("mount_sync", {"ra": ra_h, "dec": dec_deg}, full=True)
    except McpError as exc:
        result["detail"] = f"mount_sync failed: {exc}"
        return result
    device = getattr(getattr(app, "config", None), "mount_device", None) or "LX200 OnStep"
    deadline = time.monotonic() + max(0.5, float(timeout))
    mcp_ok = indi_ok = False
    while True:
        result["attempts"] += 1
        try:
            result["mcp"] = _service().mcp.call("mount_coords", {})
        except McpError:
            result["mcp"] = None
        result["indi"] = _indi_ra_dec(app, device) if app is not None else None
        mcp_ok = bool(result["mcp"]) and _coords_match(result["mcp"].get("ra"), result["mcp"].get("dec"),
                                                       ra_h, dec_deg, tolerance_deg)
        indi_ok = bool(result["indi"]) and _coords_match(result["indi"].get("ra_h"),
                                                         result["indi"].get("dec_deg"),
                                                         ra_h, dec_deg, tolerance_deg)
        if mcp_ok and indi_ok:
            result["success"] = True
            result["detail"] = "read-back confirmed"
            return result
        if time.monotonic() >= deadline:
            break
        time.sleep(0.5)
    result["detail"] = ("the mount did not take the sync "
                        f"(mcp={'ok' if mcp_ok else 'no'}, indi={'ok' if indi_ok else 'no'})")
    return result


def register(app) -> None:
    """adp_app feature entry point: routes, status providers and the shutdown busy check."""
    global _SERVICE
    config = EkosConfig.from_env()
    service = EkosService(app, config)
    with _SERVICE_LOCK:
        _SERVICE = service
    app.route("POST", "/api/ekos/start", service.api_start)
    app.route("POST", "/api/ekos/stop", service.api_stop, gate=False)       # stopping is never clock-gated
    app.route("POST", "/api/ekos/restart", service.api_restart)
    app.route("GET", "/api/ekos/sequences", service.api_sequences, gate=False)
    app.route("POST", "/api/ekos/sequence", service.api_sequence_start)
    app.route("POST", "/api/ekos/sequence/stop", service.api_sequence_stop, gate=False)
    app.route("GET", "/api/ekos/last_frame", service.api_last_frame, gate=False)
    app.route("POST", "/api/phd2/start", service.api_phd2_start)
    app.route("POST", "/api/phd2/connect", service.api_phd2_connect)
    app.route("POST", "/api/phd2/loop", service.api_phd2_loop)
    app.route("POST", "/api/phd2/find_star", service.api_phd2_find_star)
    app.route("POST", "/api/phd2/guide", service.api_phd2_guide)
    app.route("POST", "/api/phd2/stop", service.api_phd2_stop, gate=False)
    app.status_provider("ekos", service.status)
    app.status_provider("phd2", service.phd2_status)
    app.busy_check(service.busy_reason)
    # F6 travel auto-stop: the core stops the sequence first, then guiding, in registration order.
    app.add_travel_stop_hook("sequence", service.stop_sequence_hook)
    app.add_travel_stop_hook("guiding", service.stop_guiding_hook)
    app.add_travel_activity_probe("sequence", service.sequence_active)
    app.add_travel_activity_probe("guiding", service.guiding_active)
    service.start()
    LOG.info("adp_ekos registered (profile=%s, mcp=%s, phd2=%s:%s)",
             config.profile, config.mcp_url, config.phd2_host, config.phd2_port)
