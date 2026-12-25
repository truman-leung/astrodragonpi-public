#!/usr/bin/env python3
"""adp_mount -- the ADP web app mount module (section 5.6): status, nudge arming, hold and step.

Endpoints (the POSTs need the app Origin; GET /api/mount stays open like the core's other reads.
``/api/mount/arm`` and ``/api/mount/hold`` are registered ``gate=False`` because their release
forms -- ``armed:false``, ``state:"off"`` -- must work even when the clock check has gone bad; the
arming and pressing forms check the clock in the handler with the core's 409 shape)
=====================================================================
GET  /api/mount
    The core's wave-1 mount view (``reachable, ra_h, dec_deg, tracking, motion, detail, error`` --
    ``reachable`` means the driver is connected to the controller; when it is not, the values are
    null and ``detail`` says why and what to tap; ``error`` is the mount's own ``OnStep
    Status.Error``, and ``detail`` then says "the mount reports: <error>") plus
    ``slew_rate_element``, ``pulse_ready`` (see the heuristic below) and ``nudge``
    (``{armed, left_s, window_s, holding}``, so the Mount screen can show "disarms in 1:42").
    When ``adp_ekos`` is importable and its ``mount_coords(app)`` answers, Alt/Az/HA/pier/park are
    added from Ekos MCP ``mount_coords``: ``alt_deg``, ``az_deg``, ``ha_h``, ``pier_side``,
    ``park_status``, ``mount_status`` (the MCP field names are ``alt, az, ha, pierSide, parkStatus,
    status``); when MCP is unavailable the keys are omitted.  The MCP answer is cached for
    ``MCP_TTL_S`` so a polling Mount screen cannot hammer the MCP server.
POST /api/mount/arm  {"armed": true|false}
    ``true`` opens a ``ARM_WINDOW_S`` (120 s) nudge window (re-arm resets it); ``false`` disarms.
    Stored as the core's ``state["nudge_armed_until"]`` (CLOCK_BOOTTIME seconds), which STOP deletes.
POST /api/mount/hold  {"dir": "west"|"east", "state": "on"|"off", "press_id": "<client id>"}
    ``on`` needs a client-generated ``press_id`` (400 without it) and sends ``MOTION_<DIR>=On``,
    holding the ``motion`` lock for the press.  The id is registered as PENDING before the INDI link
    opens, so an ``off`` (or STOP) arriving while the press is still starting cancels it before
    ``On`` is sent.  ``on`` with the id of the running press is the heartbeat refresh (spec: 1 s;
    with no refresh for ``HOLD_TIMEOUT_S`` the press ends), the server caps the press at
    ``HOLD_CAP_S`` (9 s; OnStep cuts at 10 s) and ends it in ``finally`` with
    ``MOTION_WEST=Off + MOTION_EAST=Off``.  ``on`` with the id of a press that already ended is
    refused with 409 ``press_ended`` -- a stale heartbeat never starts a new press.  ``off`` (with
    or without its id) stops/cancels whatever press is pending or active: idempotent, never
    clock-gated.  A press also ends when the arm window closes or STOP disarms.  The response is
    ``{dir, press_id, state, active, heartbeat_s, timeout_s, cap_s, left_s, motion}``; the measured
    RA delta feeds ``app.travel.add_move`` at press end.
POST /api/mount/step  {"dir": "west"|"east", "arcsec": 15|60|300}
    15/60: a timed guide pulse (``TELESCOPE_TIMED_GUIDE_WE``) at the mount's guide rate
    (``GUIDE_RATE.GUIDE_RATE_WE``, 0.5x sidereal default; ~2 s and ~8 s) -- refused with 409
    "start Ekos first" unless ``pulse_ready``, and with ``mount_error`` when the mount is not
    tracking (with tracking off the readback drifts at +15"/s, so the measured delta would be the
    drift, not the pulse -- B7).  The pulse writes **both** elements of the vector, the other one
    explicitly 0: libindi's ``GuiderInterface::processNumber`` runs the *West* element whenever it
    is non-zero, and a client update only changes the elements it names, so a single-element east
    write issued while the previous west pulse was still pending was executed as another west
    pulse (H7 2026-11-12: east 60" steps measured exactly -60").  300: a ``MOTION_<DIR>=On`` press
    stopped
    predictively: the driver's RA readback lags and the drive coasts ~1 s after MOTION Off (B7
    2026-11-08), so the stop fires while ``measured + rate x PRESS_STOP_LEAD_S`` still lands on the
    target, the readback is then allowed to settle (``SETTLE_QUIET_ARCSEC``/``PRESS_SETTLE_MAX_S``)
    and one more press corrects a shortfall above ``PRESS_CORRECTION_MIN_ARCSEC``.  A press that
    has not moved after ``PRESS_STALL_S`` (the drive refuses, e.g. west at the under-pole limit)
    is refused with 409 ``mount_stalled``/``mount_error`` instead of running to the 9 s cap.
    Both run under the ``motion`` lock, count as one ``app.motion_op()``, re-check
    ``app.motion_allowed(seq)`` immediately before every press/pulse and on every poll, and end with
    MOTION Off in ``finally``.  A STOP that lands before the press is sent aborts the step with 409
    ``stopped`` ("motion stopped"); one that lands during the move stops it and returns the partial
    result.  The result is ``{dir, commanded_arcsec, measured_arcsec, measured, measured_reason,
    method, pulse_ms, ra_before_h, ra_after_h, elapsed_s, stalled, tracking, mount_error}``;
    ``measured_arcsec`` is the settled RA delta, east-positive, while ``app.travel.add_move`` gets
    the platform sign (west = +, toward END).  A step commanded below ``MEASURE_MIN_ARCSEC`` (120")
    is deliberately NOT measured (H7: the driver's RA readback is quantized to 15" and lags up to
    ~1 s, so a short delta is noise): ``measured`` is false, ``measured_arcsec`` null,
    ``measured_reason`` says "too small to measure", ``stalled`` stays false (nothing was measured,
    nothing stalled) and travel gets the commanded amount, signed by direction.  A larger step
    whose RA could not be read at all adds nothing to travel -- its move may never have happened
    (R9, 2026-11-15 review).  A real fault (a new OnStep error, tracking dropped, INDI gone, the
    driver refusing the pulse) is still reported for those steps.  ``tracking``/``mount_error``
    are the driver state seen before the move, so a soft measurement taken on an already-faulted
    mount (e.g. the east nudge that clears the under-pole limit) is flagged.

POST /api/mount/reconnect
    F7: the mount recovery for a power/USB blip (bench check B12) -- INDI ``CONNECTION``
    Disconnect, a ``RECONNECT_DISCONNECT_S`` pause (the driver closes ``/dev/onstep``), then
    Connect on the mount device, which makes the driver reopen the device path (the udev symlink,
    not the stale ``ttyUSB`` the driver held after the blip).  A driver that already reads
    disconnected (``CONNECT`` Off -- e.g. after a connect that failed while the E4 had no power,
    which also leaves ``CONNECTION`` in state Alert) gets the Connect alone, and only an update
    received after each request counts as its answer, so that stale Alert is never taken for a
    refusal.  The route holds the ``motion`` lock
    for the whole cycle, so it is refused with 409 ``motion_busy`` ("platform moving") while a press
    or a slew job is moving, 409 ``slew_running`` while ``adp_align`` reports a cycle and 409
    ``phd2_guiding`` while PHD2 guides.  The cycle runs inside the core monitor's
    ``tracking_change_expected()``, so the tracking it sees afterwards never raises the
    ``tracking_lost`` alert.  After the Connect the link asks for the device's table
    again, sends MOTION Off (a press the blip interrupted may still be running: its Off never
    reached the driver; the core monitor's connection is the fallback when the driver's own link
    cannot confirm it) and the core's monitor is given up to ``RECONNECT_MONITOR_S`` to see the
    mount again, so the next GET /api/mount agrees.  When PHD2 is running, ``adp_ekos``'s
    ``phd2_reconnect(app)`` is called for its ``set_connected`` false/true (skipped, with a warning,
    when the deployed module has no such callable).  The result is ``{device, pulse_ready,
    tracking, mount_error, phd2, detail}``: ``pulse_ready`` is read after the reconnect (the
    monitor's cached heuristic, or the link's own fresh read when the monitor is still catching up),
    ``tracking``/``mount_error`` are the driver state after it, and ``detail`` says "mount
    reconnected" -- or "...Ekos has not pushed time and site: tap Start Ekos again" -- so the Mount
    screen can name the next step; a PHD2 that was looping is reported there too ("PHD2 was
    looping: stopped the loop, reconnected, looping again").  An E4 that lost power comes back
    with another RA: that readback jump is kept out of the travel and moves Where am I's last
    solve with it; a plain reconnect changes neither.  Failures: 503 ``indi_unreachable``
    (no INDI link, or the device has no ``CONNECTION`` property: is the driver loaded?), 409
    ``indi_refused`` (the driver answered Alert to the Disconnect) and 503 ``reconnect_failed``
    (the driver did not confirm the Connect).  Two checks run first, before INDI is touched: when
    the mount's device path (``app.config.mount_port``: ``/dev/onstep``, ``ADP_MOUNT_PORT``; an
    empty value skips this) does not exist, 503 ``reconnect_failed`` "the E4 is not on USB
    (/dev/onstep is missing): check its 12 V power and the USB cable, then tap Reconnect mount
    again" (``detail.port``) at once; and while the core monitor reports an incident
    (``app.indi.hung()``), 503 ``indi_hung`` with the monitor's own detail
    (``app.indi.hung_detail()``: "INDI is not answering: tap Restart KStars" or "the mount driver
    is not answering: tap Restart KStars").  The same 503 ``indi_hung`` answers a link that gets no
    ``CONNECTION`` from the mount device in time when the monitor has meanwhile seen the silence,
    or when the monitor's own connection still has that device's ``CONNECTION`` (the driver is
    loaded but deaf, 2026-11-13: the old answer "is the mount's driver loaded?" was misleading);
    that case says "the mount driver is not answering: tap Restart KStars".  Before all of these,
    while the core's UsbMonitor reports every USB device gone (``app.usb_dead()``, H12), 503
    ``usb_dead`` "every USB device is gone (the Pi's USB controller stopped): Reconnect mount cannot
    reach the E4; reboot the Pi" (``adp_app.USB_DEAD_RECONNECT``): the E4 path is missing then too,
    but its "check its 12 V power" advice would be wrong.

POST /api/mount/tracking  {"on": true|false}
    Night-start fix (owner request 2026-11-18): write the mount's whole ``TELESCOPE_TRACK_STATE``
    vector (``TRACK_ON=On`` + ``TRACK_OFF=Off``, or the reverse: libindi's OneOfMany check refuses a
    message that names no switch On, which is why ``TRACK_ON=Off`` alone was refused on the E4, soak
    2 2026-11-18) and confirm it by the driver's own value read-back within ``TRACKING_READBACK_S``
    (4 s), then answer ``{tracking, error, detail}``.  The write runs inside the core monitor's
    ``tracking_change_expected()``, so the app's own change can never raise the ``tracking_lost``
    alert (an unexpected stop afterwards still does).  An ``on`` the
    controller refuses because its own error is set (e.g. "Under Pole Limit Exceeded") answers 200
    with ``tracking:false`` and the error passed through -- ``detail`` says to tap Reset mount
    position first; ``tracking:true`` answers ``detail:null``.  ``on:false`` is refused with 409
    ``phd2_guiding`` ("stop guiding first") and 409 ``sequence_running`` ("stop the sequence
    first"); both forms are refused 409 ``slew_running`` while a slew cycle runs.  A mount that is
    not reachable, a driver without the vector, or an unconfirmed write is 503
    (``indi_unreachable`` / ``tracking_failed``); already-On/Off is answered without a write.
POST /api/mount/reset_position
    The cure for OnStepX's "Under Pole Limit Exceeded" after power-on or ~24 h of tracking, without
    power-cycling the E4 (HANDOFF 2026-11-09: a sync cleared it on this rig).  Reads ``TIME_LST``
    (else computes LST from the mount's ``GEOGRAPHIC_COORD``, else the stored GPS night site, plus
    the clock), reads the current Dec, then the whole ``ON_COORD_SET`` vector (``SYNC=On``,
    ``TRACK``/``SLEW`` Off) + ``EQUATORIAL_EOD_COORD`` (RA = LST, Dec as read) and confirms the
    driver's RA read-back within 1 min of LST; then turns tracking on.  At Dec 90 the E4 echoes
    LST, then settles 12 h away (B29 2026-11-19: the same point on the sky): the reset still
    counts, and Where am I's last solve follows the settled readback (``RA_SETTLE_QUIET_S``),
    not LST.  Answers ``{synced, ra_h,
    dec_deg, tracking, error, detail}`` with the fixed
    detail "position reset to the meridian; Where Am I -> Sync Ekos to restore accurate pointing"
    (plus " but tracking is still off: <error>" when the controller did not accept tracking).
    It counts as a position *reset*, not a pointing *sync*: a record is stored under
    ``mount.position_reset`` and ``status.night.position``/``status.mount.position`` go back to
    "not synced" (the coordinates are only approximate).  Refusals: the same 409s as tracking Off
    (``phd2_guiding``/``sequence_running``/``slew_running``) and 503 ``indi_unreachable`` /
    ``time_unavailable``; a readback that misses LST is 500 ``reset_failed``.

Refusals (409): clock gate (core, "set the Pi clock first" -- also checked inside the arm/hold
handlers for their active forms), motion lock held ("platform moving"), ``slew_running`` ("a slew
cycle is running" -- while ``adp_align.slew_cycle_active``), ``not_armed`` ("nudge not armed: arm
the nudge first"), ``phd2_guiding`` ("stop guiding first"), ``press_ended`` (a stale hold
heartbeat), ``stopped`` (STOP aborted the step before it pressed), ``pulse_not_ready`` ("start Ekos
first"), ``indi_refused`` (the driver answered Alert), ``mount_error`` (the mount's own error
appeared -- or tracking dropped -- mid-move, e.g. "Under Pole Limit Exceeded"), ``mount_stalled``
(a press that never moved: a dead drive), ``reconnect_failed`` (the mount did not come back after a
Disconnect/Connect), ``indi_unreachable`` and ``indi_hung`` (503).  Bad dir/state/arcsec and a missing/oversized
press_id are 400 ``bad_request``.

Safety: every motion path ends with MOTION Off in ``finally`` and releases the motion lock there;
each press/step captures ``seq = app.stop_seq`` when its request arrives and checks
``app.motion_allowed(seq)`` before every ``On``/pulse and on every poll, so STOP (which bumps
``stop_seq`` and sets ``closing``) can never be beaten by a press that started before or during it.
``disarm(app)`` is registered with ``app.stop_hook``: it cancels pending presses, stops the active
one, and clears the arm.  STOP itself never depends on this module.

pulse_ready heuristic -- UNVERIFIED, bench check B7
===================================================
OnStepX refuses pulse guides until time and site have been pushed to it (error 20 =
``CE_SLEW_ERR_OUTSIDE_LIMITS``; HANDOFF 2026-11-07/08: limits enable only once
``site.isDateTimeReady()``).  Measured on the Pi 2026-11-08, the INDI driver exposes a Text
``TIME_UTC`` (``{"UTC": "2026-11-08T02:30:55", "OFFSET": "-5.00"}``) and a Number
``GEOGRAPHIC_COORD``; the E4 reads 2000-01-02 after every power-up, and Ekos pushes both on connect.
``pulse_ready`` is true only when the core's presence check passes *and* the values look pushed: a
``TIME_UTC`` year >= 2020 (or an epoch >= 2020-01-01), and a non-zero, plausible lat/long.  This is
a heuristic: B7 (2026-11-08) confirmed that with time/site pushed, 15" and 60" pulses were accepted
and moved exactly +/-15" / +/-60" each way -- and that with the mount's own error set (under-pole
limit) west moves are refused while east moves still work.

Sign convention -- VERIFIED at B7 (2026-11-08, direct INDI, Dec 90 park): ``TIMED_GUIDE_E`` /
``MOTION_EAST`` increase RA and ``TIMED_GUIDE_W`` / ``MOTION_WEST`` decrease it.  Pulses run exactly
at 0.5x sidereal (1.995 s -> +15.0", 7.978 s -> +60.0" east; -15.0" / -60.0" west); presses ran
120-340"/s with the same signs.  With tracking OFF -- or after the mount's own fault -- the RA
readback drifts at +15.0"/s (sidereal), so a step taken then measures the drift: the module reports
the mount's fault instead of trusting that number.  ``measured_arcsec`` is signed east-positive;
``commanded_arcsec`` is positive.  ``app.travel.add_move`` instead takes platform travel, positive
toward END = the tracking (west) direction, so the sign is flipped when a move is recorded.

Under-pole limit -- a hardware limit, not an app bug (B7 2026-11-08): this E4 stops tracking with
``OnStep Status.Error = "Under Pole Limit Exceeded"`` when the platform is driven (or tracks) past
``AXIS1_LIMIT_MIN``, which the parked Dec-90 platform sits close to; tracking alone reaches it in
~a minute, a west nudge reaches it sooner (a 3 s press tripped it after ~165").  The trip stops the
drive **and** tracking; the RA readback then drifts +15"/s, and OnStep refuses tracking until the
platform is nudged east (measured: ~+60..210" of east press cleared the error).  The module cannot
clear it itself (no automatic moves) -- it returns 409 ``mount_error`` with the OnStep text, and the
user nudges east, re-enables tracking, and re-arms.  The clear-and-recover flow was exercised on the
mount at B7.

Timed-guide abort -- still UNVERIFIED on the real LX200 OnStep driver (B7): whether MOTION Off
stops a TIMED_GUIDE pulse that is already running is unknown (OnStepX ``:Qw#``/``:Qe#`` vs
``:Mgw#``/``:Mge#``); B7 did not stop a pulse mid-flight.  A STOP that lands during a pulse
therefore also sends ``TELESCOPE_ABORT_MOTION`` when the driver offers that property (skipped
silently when it does not).  MOTION Off does stop a MOTION press (B7: the drive coasts ~1 s, then
the readback settles).
"""
from __future__ import annotations

import contextlib
import logging
import os
import re
import threading
import time
import weakref
from xml.sax.saxutils import quoteattr

import adp_app
import adp_indi

LOG = logging.getLogger("adp_app.mount")

# --- constants (module level so tests and the bench can see exactly what the server enforces) ------

MOTION_PROP = "TELESCOPE_MOTION_WE"
TIMED_GUIDE_PROP = "TELESCOPE_TIMED_GUIDE_WE"
ABORT_PROP = "TELESCOPE_ABORT_MOTION"
CONNECTION_PROP = "CONNECTION"     # Switch: CONNECT On/Off + DISCONNECT On/Off (F7 reconnect)
RA_PROP = "EQUATORIAL_EOD_COORD"
GUIDE_RATE_PROP = "GUIDE_RATE"
TIME_UTC_PROP = "TIME_UTC"
SITE_PROP = "GEOGRAPHIC_COORD"
TRACK_STATE_PROP = adp_app.TRACK_STATE_PROP          # shared with the core's IndiMonitor
ONSTEP_STATUS_PROP = adp_app.ONSTEP_STATUS_PROP      # "OnStep Status" (Text); ONSTEP_ERROR_ELEMENT
ONSTEP_ERROR_ELEMENT = adp_app.ONSTEP_ERROR_ELEMENT  # "Error": "None" when clean, e.g. "Under Pole
                                                     # Limit Exceeded"

# Tracking On/Off and Reset mount position (owner request 2026-11-18; night-start 3.x/context)
TIME_LST_PROP = "TIME_LST"         # Number: LST in hours (adp_app.lst_hours parses it)
ON_COORD_SET_PROP = "ON_COORD_SET"  # Switch TRACK/SLEW/SYNC (OneOfMany: the whole vector is
                                    # written, SYNC On); + EQUATORIAL_EOD_COORD = the sync
TRACKING_READBACK_S = 4.0           # "confirms by readback within a few seconds"
RESET_READBACK_S = 6.0              # ON_COORD_SET SYNC write -> RA read-back within this
RESET_RA_TOLERANCE_H = 1.0 / 60.0   # "RA within ~1 min of LST" (1 min of RA time)
POLE_FLIP_DEC_DEG = 0.1             # this close to a pole RA and RA + 12 h are at most 0.2 deg apart:
                                    # the same point within RESET_RA_TOLERANCE_H (0.25 deg)
RA_SETTLE_QUIET_S = 2.0             # the RA readback has settled after this long without a jump (the
                                    # driver polls about once a second; the E4's 12 h flip after a
                                    # reset at Dec 90 comes after the echo, B29 2026-11-19)
RA_SETTLE_MAX_S = 4.0               # ... bounded
RESET_DETAIL = ("position reset to the meridian; Where Am I -> Sync Ekos to restore accurate "
                "pointing")

ARM_WINDOW_S = 120.0               # section 5.6: nudges allowed for 120 s
HOLD_CAP_S = 9.0                   # section 5.6: hard cap (OnStep cuts a press at 10 s)
HOLD_HEARTBEAT_S = 1.0             # the refresh cadence the client is expected to use
HOLD_TIMEOUT_S = 1.6               # no refresh for this long -> MOTION Off ("within ~2 s")
HOLD_POLL_S = 0.05                 # watcher wake-up while a press is running
STEP_POLL_S = 0.25                 # section 5.6: |dRA| polled every 0.25 s
STEP_CAP_S = 9.0                   # section 5.6: 300" press cap
STEP_SIZES = (15, 60, 300)
STEP_REACH_FRACTION = 0.98         # "reached" tolerance before the press/pulse is stopped
STEP_SETTLE_S = 0.2                # let the mount stop before the final RA read
PULSE_MARGIN_S = 1.5               # after pulse_ms, keep polling this long for the final RA
PRESS_STOP_LEAD_S = 1.1            # press: stop when rate x this lead still lands on target (the
                                   # readback lags and the drive coasts after MOTION Off; B7
                                   # measured ~0.8-1.3 s of settle-in at 120-340"/s)
PRESS_STALL_S = 2.0                # a press that has not moved after this long is stuck (B7)
PRESS_STALL_ARCSEC_S = 25.0        # a stuck press only shows the +15"/s RA readback drift; a real
                                   # press moves >= 60"/s (element 6 measured 120-340"/s)
PRESS_SETTLE_MAX_S = 3.0           # wait this long for the press readback to stop catching up
SETTLE_QUIET_ARCSEC = 5.0          # ...two consecutive reads within this = settled
PRESS_CORRECTION_MIN_ARCSEC = 30.0  # a shortfall below this is not worth a second press
PULSE_RATE_FRACTION = 0.5          # 0.5x sidereal when the driver does not report GUIDE_RATE
SIDEREAL_ARCSEC_S = 15.041         # sidereal rate in arcsec/s
RA_ARCSEC_PER_HOUR = 15.0 * 3600.0  # 1 h of RA = 15 deg = 54000 arcsec
TIME_FLOOR_YEAR = 2020             # the mount reads 2000-01-02 before time is pushed
TIME_FLOOR_EPOCH = 1577836800      # 2020-01-01T00:00:00Z, for drivers that report an epoch
STALL_ARCSEC = 5.0                 # |measured| below this looks like a refused/blocked move
MEASURE_MIN_ARCSEC = 120.0         # a move below this is reported as NOT measured: the driver's RA
                                   # readback is 15" quantized and lags up to ~1 s (B7, H7), so a
                                   # short delta is noise (an east 60" step measured -60" on the
                                   # bench 2026-11-12).  Such a step feeds travel the commanded
                                   # amount and is never reported stalled for want of a measurement
SMALL_STEP_REASON = "too small to measure"   # the ``measured_reason`` for those steps
LINK_TIMEOUT_S = 3.0               # connect timeout for a motion connection
LINK_DEFS_QUIET_S = 0.3            # F2: the driver's definitions have settled after this much quiet
LINK_DEFS_SETTLE_S = 3.0           # ... bounded; the E4 sends GEOGRAPHIC_COORD (#28) and OnStep
                                   # Status (#55) after TELESCOPE_MOTION_WE (#22), measured 2026-11-19
RECONNECT_DISCONNECT_S = 1.5       # F7: pause between Disconnect and Connect (the driver closes
                                   # /dev/onstep here; too short and it reopens the dead ttyUSB)
RECONNECT_CONNECT_S = 20.0         # F7: the driver must reopen the port and answer within this
RECONNECT_MONITOR_S = 3.0          # F7: wait for the core monitor to see the mount again
SET_CONFIRM_S = 1.5                # wait for the driver's echo of a set vector
RA_READ_TIMEOUT_S = 0.6            # wait for a targeted getProperties answer
MCP_TTL_S = 5.0                    # Ekos MCP mount_coords cache (never on the 5 s status rate)

MCP_COORD_KEYS = (("alt", "alt_deg"), ("az", "az_deg"), ("ha", "ha_h"),
                  ("pierSide", "pier_side"), ("parkStatus", "park_status"),
                  ("status", "mount_status"))

PRESS_MEMORY_S = 30.0              # an ended press_id is remembered this long (stale heartbeats)
PRESS_MEMORY_MAX = 64              # ...and at most this many are kept per app
PRESS_ID_MAX = 64                  # a client press_id longer than this is refused

# --- module state: the in-flight hold press per app ------------------------------------------------

_HOLD_LOCK = threading.RLock()
_HOLDS: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()   # app -> {press_id: _Hold}
_MCP_LOCK = threading.RLock()
_MCP_CACHE: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()  # app -> (monotonic, dict|None)


def _one_line(text: object) -> str:
    return " ".join(str(text).splitlines())


def _ekos():
    """The adp_ekos module when importable, else None (MCP/PHD2 are optional here)."""
    try:
        import adp_ekos  # noqa: PLC0415  (optional: only present when the Ekos module is deployed)
    except Exception:
        return None
    return adp_ekos


# --- pulse_ready heuristic -------------------------------------------------------------------------

def _time_looks_pushed(values: dict) -> bool:
    text = str(values.get("UTC") or "").strip()
    match = re.match(r"^(\d{4})-", text)
    if match:
        return int(match.group(1)) >= TIME_FLOOR_YEAR
    if text.isdigit() and len(text) >= 9:
        return int(text) >= TIME_FLOOR_EPOCH
    return False


def _site_looks_set(values: dict) -> bool:
    try:
        lat = float(values.get("LAT"))
        lon = float(values.get("LONG"))
    except (TypeError, ValueError):
        return False
    if abs(lat) > 90.0 or abs(lon) > 180.0:
        return False
    return abs(lat) > 1e-6 or abs(lon) > 1e-6


def _values_pulse_ready(utc_values: dict, site_values: dict) -> bool:
    """The value half of the heuristic: pushed time AND a set site (shared with the reconnect)."""
    return _time_looks_pushed(utc_values) and _site_looks_set(site_values)


def _pulse_ready(app) -> bool:
    """True when Ekos has pushed time and site (heuristic; UNVERIFIED, see the module docstring)."""
    if not app.indi.pulse_ready():
        return False
    device = app.config.mount_device
    utc = app.indi.prop(device, TIME_UTC_PROP)
    site = app.indi.prop(device, SITE_PROP)
    if not utc or not site:
        return False
    return _values_pulse_ready(utc["values"], site["values"])


# --- arming ----------------------------------------------------------------------------------------

def _armed_until(app) -> float:
    value = app.state.get(adp_app.ARM_STATE_KEY)
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _armed(app) -> bool:
    return _armed_until(app) > app.boot()


def _require_clock(app) -> None:
    """The core's clock gate, re-checked inside a gate=False route (same 409 shape as the core)."""
    if not app.clock_ok():
        raise adp_app.ApiError(409, "clock_not_set", "set the Pi clock first")


def _slew_running(app) -> bool:
    """True while ``adp_align`` reports an active slew cycle (nudges are refused then, §4.4).

    ``adp_align`` is optional and exposes ``slew_cycle_active(app)``; a module or attribute that is
    missing, or that raises, counts as "no slew running" (the motion lock still guards exclusivity).
    """
    try:
        import adp_align  # noqa: PLC0415  (optional: the align module may not be built yet)
    except Exception:
        return False
    fn = getattr(adp_align, "slew_cycle_active", None)
    if not callable(fn):
        return False
    try:
        return bool(fn(app))
    except Exception as exc:
        LOG.warning("slew_cycle_active failed: %s", _one_line(exc))
        return False


def _holds(app) -> dict:
    """The per-app press registry ``{press_id: _Hold}`` in creation order.  Call under _HOLD_LOCK."""
    registry = _HOLDS.get(app)
    if registry is None:
        registry = {}
        _HOLDS[app] = registry
    return registry


def _prune_holds(registry: dict) -> None:
    """Drop presses that ended more than PRESS_MEMORY_S ago (and cap the count).  Under _HOLD_LOCK."""
    now = time.monotonic()
    for press_id in [key for key, hold in registry.items()
                     if hold.ended_at is not None and now - hold.ended_at > PRESS_MEMORY_S]:
        del registry[press_id]
    while len(registry) > PRESS_MEMORY_MAX:
        ended = sorted((hold.ended_at, key) for key, hold in registry.items()
                       if hold.ended_at is not None)
        if not ended:               # only live presses left: never drop those from the registry
            break
        del registry[ended[0][1]]


class _Released:
    """Registry marker for a press id whose ``off`` arrived before its ``on`` (a reordered request).

    It is never live, so a late ``on`` for that id gets 409 ``press_ended`` and never moves the mount.
    """
    stopping = True

    def __init__(self, press_id: str, direction: str):
        self.press_id, self.direction = press_id, direction
        self.ended_at = time.monotonic()

    def is_live(self) -> bool:
        return False


def _live_holds(app) -> list:
    """Pending/pressing/stopping presses (ended ones stay registered as press_ended memory)."""
    return [hold for hold in _holds(app).values() if hold.is_live()]


def _current_hold(app):
    """The press being started or held (None when idle); for nudge status and tests."""
    with _HOLD_LOCK:
        live = [hold for hold in _live_holds(app) if not hold.stopping]
        if not live:
            live = _live_holds(app)
        return live[-1] if live else None


def _nudge_status(app) -> dict:
    """Non-blocking; also registered as the "nudge" status provider (STOP visibility on the phone)."""
    left = max(0.0, _armed_until(app) - app.boot())
    hold = _current_hold(app)
    return {"armed": left > 0.0, "left_s": round(left, 1), "window_s": ARM_WINDOW_S,
            "holding": hold.direction if hold is not None and hold.active() else None}


def disarm(app) -> None:
    """Cancel pending presses, stop the live one and clear the arm.  Registered with app.stop_hook."""
    with _HOLD_LOCK:
        holds = _live_holds(app)
        for hold in holds:
            hold.stopping = True
    for hold in holds:
        hold.stop()          # a pending press has no thread yet: the starter aborts after open()
    try:
        app.state.delete(adp_app.ARM_STATE_KEY)
    except Exception as exc:
        LOG.warning("could not clear the nudge arm: %s", _one_line(exc))


# --- PHD2 ------------------------------------------------------------------------------------------

def _phd2_state(app):
    """PHD2 state from the core's ``status_value`` reader or ``adp_ekos``, when either is present."""
    reader = getattr(app, "status_value", None)
    if callable(reader):
        try:
            value = reader("phd2")
        except Exception:
            value = None
        if value is not None:
            return value
    module = _ekos()
    if module is not None:
        for name in ("phd2_state", "phd2_status"):
            fn = getattr(module, name, None)
            if callable(fn):
                try:
                    return fn(app)
                except Exception as exc:
                    LOG.debug("phd2 state via adp_ekos failed: %s", _one_line(exc))
                    return None
    return None


def _guiding(app) -> bool:
    value = _phd2_state(app)
    if isinstance(value, bool):
        return value
    if isinstance(value, dict):
        if value.get("guiding") is True:
            return True
        state = str(value.get("state") or "").strip().lower()
        return state in adp_app.PHD2_GUIDING_STATES
    return False


def _phd2_running(app) -> bool:
    """True when PHD2 runs (the module-level ``phd2_state`` and the status provider both say so)."""
    value = _phd2_state(app)
    if isinstance(value, bool):
        return value
    if isinstance(value, dict):
        return bool(value.get("running"))
    return False


def _phd2_reconnect(app) -> dict | None:
    """PHD2 ``set_connected`` false/true for the F7 reconnect; None when PHD2 is not running.

    The PHD2 JSON-RPC client lives in ``adp_ekos`` (it owns the event stream and the settle logic),
    so this only calls that module's ``phd2_reconnect(app)`` -- the same optional-module pattern as
    ``mount_coords``/``phd2_state`` above.  A module without the callable, or a failing call, is
    reported (``{"reconnected": False, "detail": ...}``) and never fails the mount reconnect.
    """
    if not _phd2_running(app):
        return None
    module = _ekos()
    fn = getattr(module, "phd2_reconnect", None) if module is not None else None
    if not callable(fn):
        LOG.warning("PHD2 is running but adp_ekos has no phd2_reconnect: the mount reconnect "
                    "leaves PHD2 as it is")
        return {"reconnected": False, "detail": "the deployed adp_ekos has no PHD2 reconnect"}
    try:
        result = fn(app)
    except Exception as exc:
        LOG.warning("PHD2 reconnect failed: %s", _one_line(exc))
        return {"reconnected": False, "detail": _one_line(exc)}
    if isinstance(result, dict):
        return {"reconnected": bool(result.get("reconnected", True)),
                "detail": result.get("detail")}
    return {"reconnected": bool(result), "detail": None}


# --- Ekos MCP mount_coords (optional) ---------------------------------------------------------------

def _mcp_mount_coords(app):
    now = time.monotonic()
    with _MCP_LOCK:
        cached = _MCP_CACHE.get(app)
        if cached is not None and now - cached[0] < MCP_TTL_S:
            return cached[1]
    value = None
    module = _ekos()
    if module is not None:
        fn = getattr(module, "mount_coords", None)
        if callable(fn):
            try:
                result = fn(app)
                value = dict(result) if isinstance(result, dict) else None
            except Exception as exc:
                LOG.debug("Ekos MCP mount_coords failed: %s", _one_line(exc))
                value = None
    with _MCP_LOCK:
        _MCP_CACHE[app] = (now, value)
    return value


# --- INDI motion link -------------------------------------------------------------------------------

class _MotionLink:
    """One short-lived INDI connection for hold presses, pulses and closed-loop presses."""

    def __init__(self, app):
        self.app = app
        self.device = app.config.mount_device
        self.client: adp_indi.IndiClient | None = None

    def open(self, settle: bool = False) -> "_MotionLink":
        """Connect and wait for the motion vector (and RA). ``settle=True`` also waits for the
        driver's whole definition table to arrive (review 2026-11-18 F2): the tracking and reset
        routes read ``GEOGRAPHIC_COORD``/``OnStep Status``, which the E4 defines after the motion
        vector; presses skip it (their latency matters and they read neither)."""
        self.client = adp_indi.IndiClient(self.app.config.indi_host, self.app.config.indi_port,
                                          timeout=LINK_TIMEOUT_S)
        self.client.send(f"<getProperties version='1.7' device={quoteattr(self.device)}/>")
        try:
            self.client.wait_until(lambda: self.client.prop(self.device, MOTION_PROP) is not None,
                                   LINK_TIMEOUT_S, f"{self.device} {MOTION_PROP}")
        except adp_indi.IndiError:
            raise adp_indi.IndiError(f"no {MOTION_PROP} from {self.device!r}: "
                                     "is the mount connected?") from None
        try:
            self.client.wait_until(lambda: self.client.prop(self.device, RA_PROP) is not None,
                                   LINK_TIMEOUT_S, f"{self.device} {RA_PROP}")
        except adp_indi.IndiError:
            pass          # RA readback is optional; the press itself still works
        if settle:
            self._settle_definitions()
        return self

    def _settle_definitions(self) -> None:
        """Pump until no def*Vector for the mount arrived for LINK_DEFS_QUIET_S (bounded)."""
        deadline = time.monotonic() + LINK_DEFS_SETTLE_S
        while True:
            now = time.monotonic()
            last = self.client.last_definition_at.get(self.device)
            if last is None or now - last >= LINK_DEFS_QUIET_S or now >= deadline:
                return
            try:
                self.client.pump(min(0.05, max(0.01, deadline - now)))
            except (adp_indi.IndiError, OSError):
                return

    def prop(self, name: str):
        return self.client.prop(self.device, name) if self.client is not None else None

    def track_state(self):
        """``TRACK_ON`` ("On"/"Off") from the driver's own tracking vector, None when it has none."""
        prop = self.prop(TRACK_STATE_PROP)
        return (prop.get("values") or {}).get("TRACK_ON") if prop else None

    def mount_error(self):
        """The driver's own error text (``OnStep Status.Error``), None when clean or unavailable."""
        prop = self.prop(ONSTEP_STATUS_PROP)
        return adp_app.onstep_error(prop.get("values")) if prop else None

    def _drain(self) -> None:
        """Consume what the driver already queued: a confirmation must not read a stale update."""
        for _ in range(3):
            try:
                self.client.pump(0.01)
            except (adp_indi.IndiError, OSError):
                return

    def press(self, direction: str, state: str, timeout: float = SET_CONFIRM_S):
        """MOTION_<DIR>=<state>; returns (values, prop_state, message); values None if unconfirmed.

        Confirmed by the *value* (the driver echoed <state>), not by "some update arrived": a queued
        broadcast of an earlier press can otherwise satisfy the wait and return stale values."""
        element = f"MOTION_{direction.upper()}"
        self._drain()
        before = self.client.updates(self.device, MOTION_PROP)

        def confirmed() -> bool:
            prop = self.prop(MOTION_PROP) or {}
            if prop.get("state") == "Alert":
                return True
            return (self.client.updates(self.device, MOTION_PROP) > before
                    and (prop.get("values") or {}).get(element) == state)

        self.client.new_vector(self.device, MOTION_PROP, "Switch", {element: state})
        try:
            self.client.wait_until(confirmed, timeout, f"{element}={state}")
        except adp_indi.IndiError:
            prop = self.prop(MOTION_PROP) or {}
            return None, prop.get("state"), self.client.last_message(self.device)
        prop = self.prop(MOTION_PROP) or {}
        if prop.get("state") == "Alert":
            raise adp_indi.IndiError(self.client.last_message(self.device) or f"{element}={state} refused")
        return dict(prop.get("values") or {}), prop.get("state"), self.client.last_message(self.device)

    def motion_off(self, timeout: float = SET_CONFIRM_S):
        """MOTION_WEST=Off + MOTION_EAST=Off on this link; returns the readback or None."""
        self._drain()
        self.client.new_vector(self.device, MOTION_PROP, "Switch",
                               {"MOTION_WEST": "Off", "MOTION_EAST": "Off"})

        def confirmed() -> bool:
            prop = self.prop(MOTION_PROP) or {}
            values = prop.get("values") or {}
            return (prop.get("state") == "Alert"
                    or (values.get("MOTION_WEST") == "Off" and values.get("MOTION_EAST") == "Off"))

        try:
            self.client.wait_until(confirmed, timeout, "MOTION Off")
        except adp_indi.IndiError:
            pass
        prop = self.prop(MOTION_PROP)
        return dict(prop["values"]) if prop else None

    def set_tracking(self, on: bool, timeout: float = TRACKING_READBACK_S):
        """The whole TELESCOPE_TRACK_STATE vector: TRACK_ON=On|Off with TRACK_OFF the other way.

        libindi's OneOfMany check counts the switches the message names, so TRACK_ON=Off alone
        carries no switch On and the driver refuses it ("invalid state switch for property Tracking
        (TELESCOPE_TRACK_STATE). No switch is on.", the E4, soak 2 2026-11-18) -- while TRACK_ON=On
        alone was accepted, which is why only Off failed.  Returns (values, state, message); values
        None when unconfirmed.  Confirmed by the value the driver echoed, never by "some update
        arrived" (the same discipline as ``press``): a driver that refuses (e.g. the under-pole
        limit) keeps TRACK_ON where it was, so the read-back reports what the controller really
        did."""
        if self.prop(TRACK_STATE_PROP) is None:
            raise adp_indi.IndiError(f"{self.device!r} has no {TRACK_STATE_PROP} property")
        value = "On" if on else "Off"
        self._drain()
        before = self.client.updates(self.device, TRACK_STATE_PROP)
        self.client.new_vector(self.device, TRACK_STATE_PROP, "Switch",
                               {"TRACK_ON": value, "TRACK_OFF": "Off" if on else "On"})

        def confirmed() -> bool:
            prop = self.prop(TRACK_STATE_PROP) or {}
            if prop.get("state") == "Alert":
                return True
            return (self.client.updates(self.device, TRACK_STATE_PROP) > before
                    and (prop.get("values") or {}).get("TRACK_ON") == value)

        try:
            self.client.wait_until(confirmed, timeout, f"TRACK_ON={value}")
        except adp_indi.IndiError:
            prop = self.prop(TRACK_STATE_PROP) or {}
            return None, prop.get("state"), self.client.last_message(self.device)
        prop = self.prop(TRACK_STATE_PROP) or {}
        if prop.get("state") == "Alert":
            return None, "Alert", self.client.last_message(self.device)
        return dict(prop.get("values") or {}), prop.get("state"), self.client.last_message(self.device)

    def set_coords(self, ra_h: float, dec_deg: float, timeout: float = RESET_READBACK_S):
        """Sync the mount: the whole ON_COORD_SET vector (TRACK Off, SLEW Off, SYNC On), then
        EQUATORIAL_EOD_COORD = ra/dec.

        ON_COORD_SET is OneOfMany too, so the write names exactly one switch On (``SYNC``) rather than
        leaving the vector ambiguous.  Returns ``(confirmed, ra_h, message)``: confirmed only after
        the driver's own RA reads back within ``RESET_RA_TOLERANCE_H`` of the requested RA
        (wrap-aware) -- a sync that the driver did not take is never reported as success.  At
        Dec ~90 the E4 flips the readback 12 h within a poll of the echo (B29): a readback that
        moved to RA + 12 h there confirms too, in case the flip hides the echo.  It must have moved:
        a mount already at RA + 12 h before the write proves nothing."""
        if self.prop(ON_COORD_SET_PROP) is None:
            raise adp_indi.IndiError(f"{self.device!r} has no {ON_COORD_SET_PROP} property")
        self._drain()
        seen = len(self.client.messages)
        ra_before = self._ra_value(self.prop(RA_PROP))
        flipped_h = float(ra_h) + 12.0
        may_flip = (abs(float(dec_deg)) >= 90.0 - POLE_FLIP_DEC_DEG and ra_before is not None
                    and not _ra_close(ra_before, flipped_h))
        self.client.new_vector(self.device, ON_COORD_SET_PROP, "Switch",
                               {"TRACK": "Off", "SLEW": "Off", "SYNC": "On"})
        confirmed = False
        message = ""
        try:
            self.client.new_vector(self.device, RA_PROP, "Number",
                                   {"RA": f"{float(ra_h):.6f}", "DEC": f"{float(dec_deg):.5f}"})
            deadline = time.monotonic() + max(0.5, float(timeout))
            while True:
                prop = self.prop(RA_PROP) or {}
                ra_now = self._ra_value(prop)
                if ra_now is not None and (
                        _ra_close(ra_now, ra_h)
                        or (may_flip and prop.get("state") != "Alert"
                            and _ra_close(ra_now, flipped_h))):
                    confirmed = True
                    break
                if prop.get("state") == "Alert" or time.monotonic() >= deadline:
                    break
                try:
                    self.client.pump(0.1)
                except (adp_indi.IndiError, OSError):
                    break
            # every message the driver sent since the write: the E4 gives its specific reason
            # ("OnStep slew/syncError: Outside limits: ...") before the generic "Synchronization
            # failed." (measured 2026-11-19), and last_message alone kept only the generic one
            texts = [text for device, text in self.client.messages[seen:]
                     if device in (self.device, None) and text]
            message = "; ".join(dict.fromkeys(texts)) or self.client.last_message(self.device)
        finally:
            # F2: back to the TRACK mode Ekos/KStars expect (the 2026-11-19 refused sync left
            # ON_COORD_SET at SYNC, so the next coordinate write would sync instead of slew)
            try:
                self.client.new_vector(self.device, ON_COORD_SET_PROP, "Switch",
                                       {"TRACK": "On", "SLEW": "Off", "SYNC": "Off"})
            except (adp_indi.IndiError, OSError) as exc:
                LOG.warning("putting ON_COORD_SET back to TRACK failed: %s", _one_line(exc))
        return confirmed, self._ra_value(self.prop(RA_PROP)), message

    @staticmethod
    def _ra_value(prop) -> float | None:
        try:
            return float(((prop or {}).get("values") or {}).get("RA"))
        except (TypeError, ValueError):
            return None

    def pulse(self, direction: str, ms: int, timeout: float = SET_CONFIRM_S):
        """TIMED_GUIDE_W/E = ms; returns (values, prop_state, message); values None if unconfirmed.

        Both elements are written, the other one 0 (H7): libindi's ``GuiderInterface::processNumber``
        applies a client update to the named elements only and then runs the *West* element whenever
        it is non-zero -- the element of a pulse that is still pending stays non-zero for its whole
        duration, so a single-element east write inside that window was executed as another west
        pulse of the stale length (bench 2026-11-12: east 60" steps measured -60")."""
        element = f"TIMED_GUIDE_{'W' if direction == 'west' else 'E'}"
        other = f"TIMED_GUIDE_{'E' if direction == 'west' else 'W'}"
        if self.prop(TIMED_GUIDE_PROP) is None:
            raise adp_indi.IndiError(f"{self.device!r} has no {TIMED_GUIDE_PROP} property")
        self._drain()
        before = self.client.updates(self.device, TIMED_GUIDE_PROP)
        self.client.new_vector(self.device, TIMED_GUIDE_PROP, "Number",
                               {other: "0", element: str(int(ms))})
        try:
            self.client.wait_until(lambda: self.client.updates(self.device, TIMED_GUIDE_PROP) > before,
                                   timeout, f"{element}={ms} ms")
        except adp_indi.IndiError:
            prop = self.prop(TIMED_GUIDE_PROP) or {}
            return None, prop.get("state"), self.client.last_message(self.device)
        prop = self.prop(TIMED_GUIDE_PROP) or {}
        if prop.get("state") == "Alert":
            raise adp_indi.IndiError(self.client.last_message(self.device) or f"{element} refused")
        return dict(prop.get("values") or {}), prop.get("state"), self.client.last_message(self.device)

    def abort_motion(self, timeout: float = SET_CONFIRM_S) -> bool:
        """TELESCOPE_ABORT_MOTION.ABORT=On when the driver offers it; False when it does not.

        UNVERIFIED on the real LX200 OnStep driver (B7): whether MOTION Off also stops an in-flight
        TIMED_GUIDE pulse is unknown, so a STOP that lands during a pulse sends this too.  It is
        sent only when the property is already in the driver's table -- never guessed."""
        if self.client is None or self.prop(ABORT_PROP) is None:
            return False
        self._drain()
        before = self.client.updates(self.device, ABORT_PROP)
        self.client.new_vector(self.device, ABORT_PROP, "Switch", {"ABORT": "On"})
        try:
            self.client.wait_until(lambda: self.client.updates(self.device, ABORT_PROP) > before,
                                   timeout, "TELESCOPE_ABORT_MOTION")
        except adp_indi.IndiError:
            pass
        return True

    def read_ra(self):
        """The mount's RA in hours after a fresh getProperties; None when the link cannot answer.

        A dropped or silent link must never serve the stale cached RA (a closed-loop step would
        spin on it): the caller falls back to the monitor connection, or stops the press."""
        if self.client is None:
            return None
        before = self.client.updates(self.device, RA_PROP)
        try:
            self.client.send(f"<getProperties version='1.7' device={quoteattr(self.device)}/>")
            self.client.wait_until(lambda: self.client.updates(self.device, RA_PROP) > before,
                                   RA_READ_TIMEOUT_S, "the mount RA")
        except (adp_indi.IndiError, OSError):
            return None
        return self.ra()

    def ra(self):
        prop = self.prop(RA_PROP)
        try:
            return float(prop["values"]["RA"]) if prop else None
        except (KeyError, TypeError, ValueError):
            return None

    def close(self) -> None:
        client, self.client = self.client, None
        if client is not None:
            try:
                client.close()
            except Exception:
                pass


class _NoConnection(adp_indi.IndiError):
    """The reconnect link got no ``CONNECTION`` from the mount device in time."""


class _ReconnectLink:
    """One short-lived INDI connection for the mount ``CONNECTION`` vector (F7 reconnect).

    It waits for ``CONNECTION`` alone: a driver that has lost its port deletes everything else
    (INDI's ``DefaultDevice`` keeps only CONNECTION), so the motion link's ``TELESCOPE_MOTION_WE``
    wait would fail exactly when the reconnect is needed.  The driver itself reopens the device path
    on Connect (``/dev/onstep`` is a udev symlink, so a re-enumerated ``ttyUSB`` is picked up).
    """

    def __init__(self, app):
        self.app = app
        self.device = app.config.mount_device
        self.client: adp_indi.IndiClient | None = None

    def open(self) -> "_ReconnectLink":
        self.client = adp_indi.IndiClient(self.app.config.indi_host, self.app.config.indi_port,
                                          timeout=LINK_TIMEOUT_S)
        try:
            self.client.send(f"<getProperties version='1.7' device={quoteattr(self.device)}/>")
            self.client.wait_until(lambda: self.prop(CONNECTION_PROP) is not None, LINK_TIMEOUT_S,
                                   f"{self.device} {CONNECTION_PROP}")
        except (adp_indi.IndiError, OSError) as exc:
            self.client.close()                  # the caller never gets this link to close
            self.client = None
            if isinstance(exc, OSError) or "timed out" not in str(exc):
                raise                            # e.g. the server closed the link: not deaf
            raise _NoConnection(f"no {CONNECTION_PROP} from {self.device!r}: is the mount's "
                                "driver loaded?") from None
        return self

    def prop(self, name: str):
        return self.client.prop(self.device, name) if self.client is not None else None

    def _drain(self) -> None:
        """Consume what the driver already queued: a confirmation must not read a stale update."""
        for _ in range(3):
            try:
                self.client.pump(0.01)
            except (adp_indi.IndiError, OSError):
                return

    def track_state(self):
        """``TRACK_ON`` ("On"/"Off") after the reconnect, None when the driver has no such vector."""
        prop = self.prop(TRACK_STATE_PROP)
        return (prop.get("values") or {}).get("TRACK_ON") if prop else None

    def mount_error(self):
        """The driver's own error text after the reconnect, None when clean or unavailable."""
        prop = self.prop(ONSTEP_STATUS_PROP)
        return adp_app.onstep_error(prop.get("values")) if prop else None

    def pulse_ready(self) -> bool:
        """The ``pulse_ready`` heuristic on this link's own fresh read (before it is closed)."""
        utc, site = self.prop(TIME_UTC_PROP), self.prop(SITE_PROP)
        if not utc or not site:
            return False
        return _values_pulse_ready(utc["values"], site["values"])

    def _set_connection(self, connect: bool, timeout: float) -> None:
        """CONNECT/DISCONNECT and wait for the driver's own echo; Alert raises ``IndiError``.

        Confirmed by the value the driver echoed (not by "some update arrived"), so a queued
        broadcast of an earlier state cannot satisfy the wait -- the same discipline as ``press``."""
        element = "CONNECT" if connect else "DISCONNECT"
        values = ({"CONNECT": "On", "DISCONNECT": "Off"} if connect
                  else {"CONNECT": "Off", "DISCONNECT": "On"})
        what = "reconnect" if connect else "disconnect"
        self._drain()
        # Only an update received after this send answers it: a CONNECTION vector left in Alert
        # by an earlier failed connect (the E4 had no power) is not a refusal of *this* request.
        before = self.client.updates(self.device, CONNECTION_PROP)
        self.client.new_vector(self.device, CONNECTION_PROP, "Switch", values)

        def answered() -> bool:
            return self.client.updates(self.device, CONNECTION_PROP) > before

        def confirmed() -> bool:
            if not answered():
                return False
            prop = self.prop(CONNECTION_PROP) or {}
            if prop.get("state") == "Alert":
                return True
            return (prop.get("values") or {}).get(element) == "On"

        try:
            self.client.wait_until(confirmed, timeout, f"{self.device} to {what}")
        except adp_indi.IndiError:
            message = self.client.last_message(self.device)
            raise adp_indi.IndiError(f"{self.device} did not {what} within {timeout:g} s"
                                     + (f": {message}" if message else "")) from None
        prop = self.prop(CONNECTION_PROP) or {}
        if prop.get("state") == "Alert":
            raise adp_indi.IndiError(self.client.last_message(self.device)
                                     or f"{self.device} refused to {what}")

    def connected(self) -> bool:
        """The driver's own view right now: ``CONNECTION.CONNECT`` is On."""
        values = (self.prop(CONNECTION_PROP) or {}).get("values") or {}
        return values.get("CONNECT") == "On"

    def disconnect(self, timeout: float | None = None) -> None:
        self._set_connection(False, SET_CONFIRM_S if timeout is None else timeout)

    def connect(self, timeout: float | None = None) -> None:
        self._set_connection(True, RECONNECT_CONNECT_S if timeout is None else timeout)

    def refresh(self, timeout: float | None = None) -> None:
        """Ask for the device's table again after the Connect (the driver republishes it)."""
        self.client.send(f"<getProperties version='1.7' device={quoteattr(self.device)}/>")
        try:
            self.client.wait_until(lambda: self.prop(RA_PROP) is not None,
                                   RECONNECT_MONITOR_S if timeout is None else timeout,
                                   f"{self.device} {RA_PROP}")
        except adp_indi.IndiError:
            pass          # the Connect was confirmed; a driver without RA is still a live mount

    def motion_off(self, timeout: float | None = None) -> dict | None:
        """MOTION Off after the reconnect; the readback, or None when there is none to confirm.

        A press that a USB blip interrupted may still be running on the controller (its Off never
        reached the driver), so the reconnect ends with both elements Off -- the module invariant.
        Confirmed by the *values* being Off (a queued ``def*`` broadcast from the Connect must not
        satisfy the wait with the pre-reconnect state, the same trap ``press`` guards).  None lets
        ``_release`` fall back to the core monitor's connection.
        """
        if self.prop(MOTION_PROP) is None:
            return None
        self._drain()
        self.client.new_vector(self.device, MOTION_PROP, "Switch",
                               {"MOTION_WEST": "Off", "MOTION_EAST": "Off"})

        def confirmed() -> bool:
            values = (self.prop(MOTION_PROP) or {}).get("values") or {}
            return values.get("MOTION_WEST") == "Off" and values.get("MOTION_EAST") == "Off"

        try:
            self.client.wait_until(confirmed, SET_CONFIRM_S if timeout is None else timeout,
                                   "MOTION Off")
        except (adp_indi.IndiError, OSError):
            return None
        prop = self.prop(MOTION_PROP)
        return dict(prop["values"]) if prop else None

    def close(self) -> None:
        client, self.client = self.client, None
        if client is not None:
            try:
                client.close()
            except Exception:
                pass


def _release(app, link: "_MotionLink | _ReconnectLink | None") -> dict | None:
    """MOTION_WEST=Off + MOTION_EAST=Off via the given link, else the monitor, else a fresh
    connection (``app.motion_stop``); never raises."""
    values = None
    if link is not None:
        try:
            values = link.motion_off()
        except Exception as exc:
            LOG.warning("Off via the press connection failed: %s", _one_line(exc))
            values = None
    if values is None:
        try:
            fallback = app.motion_stop()
        except Exception as exc:
            LOG.error("Off via the monitor and a fresh connection failed: %s", _one_line(exc))
            fallback = None
        if isinstance(fallback, dict):
            values = fallback.get("motion")
    return values


def _guide_rate(app, link: "_MotionLink | None") -> float:
    """The mount's W/E guide rate as a fraction of sidereal (GUIDE_RATE.GUIDE_RATE_WE)."""
    prop = link.prop(GUIDE_RATE_PROP) if link is not None else None
    if prop is None:
        prop = app.indi.prop(app.config.mount_device, GUIDE_RATE_PROP)
    try:
        value = float(prop["values"].get("GUIDE_RATE_WE")) if prop else None
    except (TypeError, ValueError, KeyError):
        value = None
    if value is None or not 0.0 < value <= 2.0:
        return PULSE_RATE_FRACTION
    return value


def _pulse_ms(arcsec: float, rate_fraction: float) -> int:
    return int(round(arcsec / (rate_fraction * SIDEREAL_ARCSEC_S) * 1000.0))


def _ra_delta_h(ra: float, ra_before: float) -> float:
    """RA hours difference with the 24 h wrap handled (the result is within +/-12 h)."""
    delta = float(ra) - float(ra_before)
    if delta > 12.0:
        delta -= 24.0
    elif delta < -12.0:
        delta += 24.0
    return delta


def _ra_close(ra: float, other: float) -> bool:
    """Two RAs (hours, any wrap) within ``RESET_RA_TOLERANCE_H`` of each other."""
    return abs(((float(ra) - float(other) + 12.0) % 24.0) - 12.0) <= RESET_RA_TOLERANCE_H


def _settled_ra(read):
    """The RA ``read()`` gives once it has stopped jumping; None when it never answers.

    A sync or a Connect shows an echo or the driver's old value first and the controller's own RA
    at a later poll, so one read is not enough.  Settled = no jump (``RESET_RA_TOLERANCE_H``) for
    ``RA_SETTLE_QUIET_S``, bounded by ``RA_SETTLE_MAX_S``; a read without an answer is skipped."""
    started = quiet_from = time.monotonic()
    ra = read()
    while True:
        now = time.monotonic()
        if now - quiet_from >= RA_SETTLE_QUIET_S or now - started >= RA_SETTLE_MAX_S:
            return ra
        time.sleep(STEP_POLL_S)
        value = read()
        if value is None:
            continue
        if ra is None or not _ra_close(value, ra):
            quiet_from = time.monotonic()
        ra = value


def _monitor_ra(app):
    """The monitor connection's live RA readback (None when the mount is unreachable)."""
    value = app.indi.mount_view().get("ra_h")
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _mount_health(link: "_MotionLink"):
    """The driver's ``(tracking, error)`` snapshot; either is None when it has no such property."""
    return link.track_state(), link.mount_error()


def _fault_error(fault: str) -> adp_app.ApiError:
    text = ("the mount stopped tracking mid-move" if fault == "tracking stopped"
            else f"the mount stopped tracking mid-move: {fault}")
    return adp_app.ApiError(409, "mount_error", text)


def _not_tracking_error(fault) -> adp_app.ApiError:
    detail = f" ({fault})" if fault else ""
    return adp_app.ApiError(409, "mount_error",
                            f"the mount is not tracking{detail}; nudge it east and enable tracking")


def _stall_error(direction: str, fault) -> adp_app.ApiError:
    if fault is not None:
        return adp_app.ApiError(409, "mount_error",
                                f"the mount did not move {direction}: {fault}")
    return adp_app.ApiError(409, "mount_stalled",
                            f"the mount did not move {direction} (no movement in "
                            f"{PRESS_STALL_S:g} s; is the drive powered?)")


def _press_rate(samples: list, window_s: float = 0.75) -> float:
    """The press speed (arcsec/s) over the newest ~``window_s`` of ``(t, measured)`` samples."""
    if len(samples) < 2:
        return 0.0
    now_t, now_m = samples[-1]
    old_t, old_m = samples[0]
    for t, m in samples[1:]:
        if now_t - t <= window_s:
            break
        old_t, old_m = t, m
    span = now_t - old_t
    return abs(now_m - old_m) / span if span > 0.0 else 0.0


def _settle_press(app, link: "_MotionLink", ra_before, ra_last, measured):
    """Read until the press readback stops catching up (two quiet reads) or PRESS_SETTLE_MAX_S.

    The driver's RA serves values up to ~1 s stale (measured B7 2026-11-08): after MOTION Off the
    readback keeps advancing for ~2 s, so the old fixed 0.2 s settle reported a mid-catch-up value.
    Returns ``(ra_last, measured)``."""
    deadline = time.monotonic() + PRESS_SETTLE_MAX_S
    quiet = 0
    previous = ra_last
    while previous is not None and time.monotonic() < deadline:
        time.sleep(STEP_POLL_S)
        ra = link.read_ra()
        if ra is None:
            ra = _monitor_ra(app)
        if ra is None:
            break
        if abs(_ra_delta_h(ra, previous)) * RA_ARCSEC_PER_HOUR <= SETTLE_QUIET_ARCSEC:
            quiet += 1
        else:
            quiet = 0
        previous = ra
        if quiet >= 2:
            break
    if previous is not None and ra_before is not None:
        ra_last = previous
        measured = _ra_delta_h(previous, ra_before) * RA_ARCSEC_PER_HOUR
    return ra_last, measured


def _measure_move(app, link: "_MotionLink", direction: str, ra_before, target_arcsec: float,
                  deadline: float, seq: int, *, press: bool = False, health=None,
                  press_started=None, lead_s: float = PRESS_STOP_LEAD_S, lead_arcsec: float = 0.0,
                  on_reached=None, on_stop=None, on_fault=None):
    """Poll the mount's RA until the target is reached, the deadline passes, or STOP/close()/a
    mount fault invalidates it.

    Returns ``{measured, ra_last, aborted, fault, stalled, at_stop}``.  ``on_reached`` fires the
    moment the target is reached and ``on_stop`` the moment ``app.motion_allowed(seq)`` goes false
    or a poll finds no RA anywhere (the caller's ``finally`` still sends MOTION Off); both fire
    before the settle read so the press stops as soon as the poll allows.  STOP is checked first in
    every iteration, so it wins even against a target reached in the same poll.  RA differences are
    wrapped to +/-12 h.

    A press (``press=True``; not a pulse) stops predictively and settles.  The stop fires while
    ``measured + rate x lead_s + lead_arcsec`` still lands on the target: the first press uses the
    calibrated ``PRESS_STOP_LEAD_S`` (the driver's readback lags and the drive coasts after MOTION
    Off; B7 measured ~140-300" of settle-in), a correction press uses the extra arcsec measured
    after that first stop (0 on a lag-free readback, so it lands on the target itself).  The final
    read then waits for the readback to stop moving, so ``measured`` is the settled value, not a
    mid-catch-up sample.  ``at_stop`` is the measured value when the stop fired.

    ``health`` is the ``(tracking, error)`` snapshot from just before the On/pulse: a NEW OnStep
    error or a tracking On->Off transition sets ``fault`` and fires ``on_fault`` (a fault that was
    already set at the start is reported by the caller instead, so an east nudge can still clear
    it).  A press whose progress after ``PRESS_STALL_S`` is under ``PRESS_STALL_ARCSEC_S`` per second
    sets ``stalled`` (the drive refuses to move -- e.g. west at the under-pole limit, leaving only
    the uncommanded +15"/s RA drift) and fires ``on_fault`` too."""
    sign = 1.0 if direction == "east" else -1.0
    tracking_before, error_before = health if health is not None else (None, None)
    measured = None
    ra_last = None
    at_stop = None
    aborted = False
    fault = None
    stalled = False
    samples = []
    while True:
        if not app.motion_allowed(seq):
            aborted = True
            if on_stop is not None:
                on_stop()
            break
        ra = link.read_ra()
        if ra is None:
            ra = _monitor_ra(app)
        if ra is None:
            aborted = True
            if on_stop is not None:
                on_stop()
            break
        tracking, error = _mount_health(link)
        if error is not None and error != error_before:
            fault = error
        elif tracking == "Off" and tracking_before == "On":
            fault = error or "tracking stopped"
        if fault is not None:
            if on_fault is not None:
                on_fault()
            break
        ra_last = ra
        if ra_before is not None:
            measured = _ra_delta_h(ra, ra_before) * RA_ARCSEC_PER_HOUR
            if press and press_started is not None:
                elapsed = time.monotonic() - press_started
                if elapsed >= PRESS_STALL_S and measured * sign < PRESS_STALL_ARCSEC_S * elapsed:
                    # a stuck drive shows only the uncommanded +15"/s drift, and that drift masks
                    # an absolute threshold once it passes it (measured B7 2026-11-08): compare the
                    # progress rate instead
                    stalled = True
                    fault = error
                    if on_fault is not None:
                        on_fault()
                    break
            if press:
                samples.append((time.monotonic(), measured))
                if (measured * sign + _press_rate(samples) * lead_s + lead_arcsec
                        >= target_arcsec * STEP_REACH_FRACTION):
                    at_stop = measured
                    if on_reached is not None:
                        on_reached()
                    break
            elif measured * sign >= target_arcsec * STEP_REACH_FRACTION:
                at_stop = measured
                if on_reached is not None:
                    on_reached()
                break
        if time.monotonic() >= deadline:
            break
        time.sleep(STEP_POLL_S)
    if not aborted and fault is None and not stalled:
        if press:
            if on_stop is not None:
                on_stop()   # a cap/deadline exit leaves the press On: stop it before settling
            ra_last, measured = _settle_press(app, link, ra_before, ra_last, measured)
        else:
            time.sleep(STEP_SETTLE_S)
            ra = link.read_ra()
            if ra is None:
                ra = _monitor_ra(app)
            if ra is not None and ra_before is not None:
                ra_last = ra
                measured = _ra_delta_h(ra, ra_before) * RA_ARCSEC_PER_HOUR
    return {"measured": measured, "ra_last": ra_last, "aborted": aborted,
            "fault": fault, "stalled": stalled, "at_stop": at_stop}


# --- hold presses -----------------------------------------------------------------------------------

class _Hold:
    """One hold press: PENDING while its INDI link opens, then pressing with its heartbeat deadline
    and hard cap, then ended -- kept in the app's registry so a stale heartbeat gets 409."""

    def __init__(self, app, direction: str, press_id: str, seq: int):
        self.app = app
        self.direction = direction
        self.press_id = press_id
        self.seq = seq                      # app.stop_seq captured when the request arrived
        self.link: _MotionLink | None = None
        self.thread: threading.Thread | None = None
        self.readback: dict | None = None
        self.pressed = False                # True once MOTION_<DIR>=On was confirmed
        self.stopping = False               # an off/STOP/switch told the press to end
        self.ended_at: float | None = None
        self.ra_before = None
        self._locked = False
        self._finished = False
        self._stop_event = threading.Event()
        self._deadline = 0.0
        self._cap = 0.0
        self._op = None

    def is_live(self) -> bool:
        return self.ended_at is None

    # route side
    def start(self) -> "_Hold":
        holder = f"nudge hold {self.direction}"
        if not self.app.locks.acquire("motion", holder):
            current = self.app.locks.holder("motion") or "another action"
            self._finish()              # no Off: the motion lock was never ours
            raise adp_app.ApiError(409, "motion_busy", "platform moving", detail={"holder": current})
        self._locked = True
        self._op = self.app.motion_op()
        self._op.__enter__()
        try:
            link = _MotionLink(self.app).open()
        except (adp_indi.IndiError, OSError) as exc:
            self._finish()
            raise adp_app.ApiError(503, "indi_unreachable",
                                   f"INDI unreachable: {exc}") from None
        self.link = link
        if self._abort_early():
            return self
        self.ra_before = link.read_ra()
        if self.ra_before is None:
            self.ra_before = _monitor_ra(self.app)
        if self._abort_early():
            return self
        try:
            values, _state, message = link.press(self.direction, "On")
        except adp_indi.IndiError as exc:
            self._finish()
            raise adp_app.ApiError(409, "indi_refused",
                                   f"the mount refused the nudge press: {exc}") from None
        except BaseException:
            self._finish()
            raise
        if values is None:
            self._finish()
            raise adp_app.ApiError(503, "indi_unreachable",
                                   "INDI did not confirm the nudge press"
                                   + (f": {message}" if message else ""))
        self.pressed = True
        self.readback = values
        now = time.monotonic()
        self._deadline = now + HOLD_TIMEOUT_S
        self._cap = now + HOLD_CAP_S
        self.thread = threading.Thread(target=self._run, name=f"mount-hold-{self.direction}",
                                       daemon=True)
        self.thread.start()
        return self

    def _abort_early(self) -> bool:
        """True when off/STOP/close() landed while the press was starting: On is never sent."""
        if self._stop_event.is_set() or not self.app.motion_allowed(self.seq):
            self.cancel()
            self._finish()
            return True
        return False

    def cancel(self) -> None:
        """Mark the press to end; safe on a pending press (no thread yet) and idempotent."""
        self.stopping = True
        self._stop_event.set()

    def heartbeat(self) -> bool:
        """Refresh the heartbeat deadline; False when the press is already stopping/ended."""
        if self.stopping or not self.is_live():
            return False
        self._deadline = time.monotonic() + HOLD_TIMEOUT_S
        return True

    def active(self) -> bool:
        thread = self.thread
        return thread is not None and thread.is_alive() and not self._finished

    def left_s(self) -> float:
        return round(max(0.0, self._cap - time.monotonic()), 1)

    def stop(self, timeout: float = 2.5) -> dict | None:
        self.cancel()
        thread = self.thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=timeout)
        return self.readback

    # press side
    def _run(self) -> None:
        try:
            while True:
                now = time.monotonic()
                if (self._stop_event.is_set() or now >= self._deadline or now >= self._cap
                        or not _armed(self.app) or not self.app.motion_allowed(self.seq)):
                    break
                self._stop_event.wait(HOLD_POLL_S)
        finally:
            self._finish()

    def _finish(self) -> None:
        if self._finished:
            return
        self._finished = True
        try:
            if self.pressed or self.link is not None:
                values = _release(self.app, self.link)
                if values:
                    self.readback = values
            self._record_travel()
        finally:
            self.ended_at = time.monotonic()
            link, self.link = self.link, None
            if link is not None:
                link.close()
            op, self._op = self._op, None
            if op is not None:
                try:
                    op.__exit__(None, None, None)
                except Exception as exc:
                    LOG.warning("motion_op exit failed: %s", _one_line(exc))
            if self._locked:
                self._locked = False
                self.app.locks.release("motion", f"nudge hold {self.direction}")

    def _record_travel(self) -> None:
        """Feed the measured RA delta of the press into app.travel (west = + toward END)."""
        if not self.pressed or self.ra_before is None:
            return
        ra_after = None
        if self.link is not None:
            ra_after = self.link.read_ra()
        if ra_after is None:
            ra_after = _monitor_ra(self.app)
        if ra_after is None:
            return
        measured = _ra_delta_h(ra_after, self.ra_before) * RA_ARCSEC_PER_HOUR
        _record_move(self.app, self.direction, measured, f"hold {self.direction}")


def _hold_body(hold: "_Hold") -> dict:
    active = hold.active()
    return {"dir": hold.direction, "press_id": hold.press_id,
            "state": "on" if active else "off", "active": active,
            "heartbeat_s": HOLD_HEARTBEAT_S, "timeout_s": HOLD_TIMEOUT_S,
            "cap_s": HOLD_CAP_S, "left_s": hold.left_s(), "motion": hold.readback}


def _start_hold(app, direction: str, press_id: str, seq: int) -> dict:
    with _HOLD_LOCK:
        registry = _holds(app)
        _prune_holds(registry)
        entry = registry.get(press_id)
    if entry is not None and not entry.is_live():
        # a stale press id never starts a new press (the quick-tap heartbeat leak, B2)
        raise adp_app.ApiError(409, "press_ended",
                               f"press {press_id} is not running: start a new press",
                               detail={"press_id": press_id})
    if _slew_running(app):
        raise adp_app.ApiError(409, "slew_running", "a slew cycle is running")
    if not _armed(app):
        raise adp_app.ApiError(409, "not_armed", "nudge not armed: arm the nudge first")
    if _guiding(app):
        raise adp_app.ApiError(409, "phd2_guiding", "stop guiding first")
    with _HOLD_LOCK:
        registry = _holds(app)
        _prune_holds(registry)
        entry = registry.get(press_id)
        if entry is not None:
            if entry.is_live() and entry.direction == direction and entry.heartbeat():
                return _hold_body(entry)
            raise adp_app.ApiError(409, "press_ended",
                                   f"press {press_id} is not running: start a new press",
                                   detail={"press_id": press_id})
        replaced = [hold for hold in _live_holds(app) if not hold.stopping]
        for hold in replaced:
            hold.stopping = True        # mark before stopping: a racing heartbeat must not win
        hold = _Hold(app, direction, press_id, seq)
        registry[press_id] = hold
    for old in replaced:
        old.stop()
    hold.start()
    return _hold_body(hold)


def _stop_hold(app, direction: str, press_id: str | None = None) -> dict:
    """off: stop/cancel whatever press is pending or active; idempotent, never clock-gated."""
    with _HOLD_LOCK:
        registry = _holds(app)
        _prune_holds(registry)
        holds = _live_holds(app)
        if press_id and press_id not in registry:
            registry[press_id] = _Released(press_id, direction)   # release-before-press: block a late on
        for hold in holds:
            hold.stopping = True        # a pending press aborts after its link opens
    for hold in holds:
        hold.stop()
    matched = None
    for hold in holds:
        if press_id is not None and hold.press_id == press_id:
            matched = hold
    if matched is None:
        for hold in holds:
            if hold.direction == direction:
                matched = hold
    if matched is None and holds:
        matched = holds[-1]
    readback = (matched.readback if matched is not None else None) \
        or app.indi.mount_view().get("motion") or {"west": None, "east": None}
    return {"dir": direction, "press_id": matched.press_id if matched is not None else press_id,
            "state": "off", "active": False, "motion": readback}


# --- stepped nudges ---------------------------------------------------------------------------------

def _step_body(direction, arcsec, measured, method, started, *, pulse_ms=None,
               ra_before=None, ra_after=None, tracking=None, mount_error=None,
               measured_reason=None) -> dict:
    """The step response.  ``measured_reason`` marks a step whose move was deliberately not
    measured (a command below ``MEASURE_MIN_ARCSEC``, H7): ``measured`` is false,
    ``measured_arcsec`` null and ``stalled`` false -- nothing was measured, so nothing stalled.
    The raw ``ra_before_h``/``ra_after_h`` reads are still reported."""
    measured_ok = measured is not None and measured_reason is None
    if measured_reason is not None:     # not measured on purpose: nothing was measured, nothing stalled
        stalled = False
    else:
        stalled = measured is None or abs(measured) < STALL_ARCSEC
    return {"dir": direction, "commanded_arcsec": arcsec,
            "measured_arcsec": round(measured, 1) if measured_ok else None,
            "measured": measured_ok, "measured_reason": measured_reason,
            "method": method, "pulse_ms": pulse_ms,
            "ra_before_h": None if ra_before is None else round(ra_before, 6),
            "ra_after_h": None if ra_after is None else round(ra_after, 6),
            "elapsed_s": round(time.monotonic() - started, 2),
            "stalled": stalled,
            "tracking": tracking, "mount_error": mount_error}


def _stop_press(link: "_MotionLink", direction: str) -> None:
    """MOTION_<DIR>=Off the moment the target is reached or STOP arrives (finally sends both Off).

    A no-op when the driver already reads that element Off, so the predictive stop (on_reached),
    a STOP/fault and the settle path can all call it without extra commands."""
    element = f"MOTION_{direction.upper()}"
    prop = link.prop(MOTION_PROP) or {}
    if prop.get("state") != "Alert" and (prop.get("values") or {}).get(element) == "Off":
        return
    try:
        link.press(direction, "Off")
    except Exception as exc:
        LOG.warning("stopping the press failed: %s", _one_line(exc))


def _abort_pulse(link: "_MotionLink") -> None:
    """TELESCOPE_ABORT_MOTION for a STOP that beat a pulse; silent when the driver lacks it (B7)."""
    try:
        link.abort_motion()
    except Exception as exc:
        LOG.warning("TELESCOPE_ABORT_MOTION failed: %s", _one_line(exc))


def _record_move(app, direction: str, measured, label: str) -> None:
    """Feed a measured RA move into app.travel: the sign flips (west = +, toward END, §5.9)."""
    if measured is None:
        return
    try:
        app.travel.add_move(-measured / 3600.0, label)
    except Exception as exc:
        LOG.warning("travel update after %s failed: %s", label, _one_line(exc))


def _pulse_step(app, direction: str, arcsec: int, seq: int) -> dict:
    started = time.monotonic()
    measured_reason = None
    with app.motion_op():
        try:
            link = _MotionLink(app).open()
        except (adp_indi.IndiError, OSError) as exc:
            raise adp_app.ApiError(503, "indi_unreachable", f"INDI unreachable: {exc}") from None
        try:
            rate = _guide_rate(app, link)
            ms = _pulse_ms(arcsec, rate)
            ra_before = link.read_ra()
            if ra_before is None:
                ra_before = _monitor_ra(app)
            health = _mount_health(link)
            if health[0] == "Off":
                # pulses are precision refinements: with tracking off the readback drifts +15"/s
                # (B7), so the measured delta would be the drift, not the pulse
                raise _not_tracking_error(health[1])
            if not app.motion_allowed(seq):
                raise adp_app.ApiError(409, "stopped", "motion stopped")
            try:
                values, state, message = link.pulse(direction, ms)
            except adp_indi.IndiError as exc:
                raise adp_app.ApiError(409, "indi_refused",
                                       f"the mount refused the pulse: {exc}") from None
            if values is None:
                raise adp_app.ApiError(503, "indi_unreachable",
                                       "INDI did not confirm the pulse"
                                       + (f": {message}" if message else ""))
            outcome = _measure_move(
                app, link, direction, ra_before, arcsec,
                time.monotonic() + ms / 1000.0 + PULSE_MARGIN_S, seq,
                health=health, on_stop=lambda: _abort_pulse(link))
            if outcome["fault"] is not None:
                raise _fault_error(outcome["fault"])
            measured, ra_last = outcome["measured"], outcome["ra_last"]
            if arcsec < MEASURE_MIN_ARCSEC:
                # H7: a small step is not measured. The RA readback is 15" quantized and lags up
                # to ~1 s, and the bench measured an east 60" step as -60"; the fault/abort
                # checks above still ran, so a real fault is reported exactly as for a big step.
                measured = None
                measured_reason = SMALL_STEP_REASON
        finally:
            _release(app, link)
            link.close()
    commanded = float(arcsec) if direction == "east" else -float(arcsec)
    # H7 (R9, 2026-11-15 review): a small step is fed to travel by its commanded amount; every
    # other step feeds what was measured.  A big step whose RA could not be read must add nothing
    # (its move may never have happened) -- the old code used the commanded amount whenever
    # ``measured`` was None, which counted a move that was never seen.
    _record_move(app, direction, commanded if measured_reason is not None else measured,
                 f"nudge {direction} {arcsec}")
    return _step_body(direction, arcsec, measured, "pulse", started, pulse_ms=ms,
                      ra_before=ra_before, ra_after=ra_last,
                      tracking=health[0], mount_error=health[1],
                      measured_reason=measured_reason)


def _press_step(app, direction: str, arcsec: int, seq: int) -> dict:
    started = time.monotonic()
    sign = 1.0 if direction == "east" else -1.0
    with app.motion_op():
        try:
            link = _MotionLink(app).open()
        except (adp_indi.IndiError, OSError) as exc:
            raise adp_app.ApiError(503, "indi_unreachable", f"INDI unreachable: {exc}") from None
        try:
            ra_before = link.read_ra()
            if ra_before is None:
                ra_before = _monitor_ra(app)
            health = _mount_health(link)
            stop = lambda: _stop_press(link, direction)   # on_reached/on_stop/on_fault
            deadline = time.monotonic() + STEP_CAP_S
            progress = 0.0
            extra = None
            measured = None
            ra_last = ra_before
            for attempt in (1, 2):
                target = arcsec - progress
                if attempt == 2 and (target < PRESS_CORRECTION_MIN_ARCSEC
                                     or target < (extra or 0.0) + PRESS_CORRECTION_MIN_ARCSEC
                                     or time.monotonic() > deadline - 0.5):
                    break
                if not app.motion_allowed(seq):
                    raise adp_app.ApiError(409, "stopped", "motion stopped")
                try:
                    values, _state, message = link.press(direction, "On")
                except adp_indi.IndiError as exc:
                    raise adp_app.ApiError(409, "indi_refused",
                                           f"the mount refused the press: {exc}") from None
                if values is None:
                    raise adp_app.ApiError(503, "indi_unreachable",
                                           "INDI did not confirm the motion press"
                                           + (f": {message}" if message else ""))
                outcome = _measure_move(
                    app, link, direction, ra_last, target, deadline, seq,
                    press=True, health=health, press_started=time.monotonic(),
                    lead_s=PRESS_STOP_LEAD_S if attempt == 1 else 0.0,
                    lead_arcsec=0.0 if attempt == 1 else (extra or 0.0),
                    on_reached=stop, on_stop=stop, on_fault=stop)
                if outcome["stalled"]:
                    raise _stall_error(direction, outcome["fault"])
                if outcome["fault"] is not None:
                    raise _fault_error(outcome["fault"])
                if outcome["measured"] is not None:
                    progress += outcome["measured"] * sign
                    ra_last = outcome["ra_last"]
                    measured = progress * sign
                if outcome["aborted"]:
                    break
                if outcome["at_stop"] is not None and outcome["measured"] is not None:
                    extra = abs(outcome["measured"] - outcome["at_stop"])
        finally:
            _release(app, link)
            link.close()
    _record_move(app, direction, measured, f"nudge {direction} {arcsec}")
    return _step_body(direction, arcsec, measured, "press", started,
                      ra_before=ra_before, ra_after=ra_last,
                      tracking=health[0], mount_error=health[1])


# --- handlers ---------------------------------------------------------------------------------------

def _mount_handler(app):
    def handler(_request) -> dict:
        view = app.indi.mount_view()
        view["slew_rate_element"] = app.indi.slew_rate_element()
        view["pulse_ready"] = _pulse_ready(app)
        view["nudge"] = _nudge_status(app)
        coords = _mcp_mount_coords(app)
        if coords:
            for source, target in MCP_COORD_KEYS:
                if coords.get(source) is not None:
                    view[target] = coords[source]
        return view
    return handler


def _arm_handler(app):
    def handler(request) -> dict:
        payload = request.json if isinstance(request.json, dict) else {}
        armed = payload.get("armed")
        if not isinstance(armed, bool):
            raise adp_app.ApiError(400, "bad_request", "armed (true|false) is required")
        if armed:
            _require_clock(app)                      # the route is gate=False: release still works
            if _slew_running(app):
                raise adp_app.ApiError(409, "slew_running", "a slew cycle is running")
            app.state.set(adp_app.ARM_STATE_KEY, app.boot() + ARM_WINDOW_S)
            return {"armed": True, "left_s": ARM_WINDOW_S, "window_s": ARM_WINDOW_S}
        disarm(app)
        return {"armed": False, "left_s": 0.0, "window_s": ARM_WINDOW_S}
    return handler


def _hold_handler(app):
    def handler(request) -> dict:
        seq = app.stop_seq             # contract: captured the moment the request arrives
        payload = request.json if isinstance(request.json, dict) else {}
        direction = str(payload.get("dir") or "").strip().lower()
        state = str(payload.get("state") or "").strip().lower()
        if direction not in ("west", "east"):
            raise adp_app.ApiError(400, "bad_request", "dir must be west or east")
        if state not in ("on", "off"):
            raise adp_app.ApiError(400, "bad_request", "state must be on or off")
        raw_id = payload.get("press_id")
        if raw_id is not None and not isinstance(raw_id, str):
            raise adp_app.ApiError(400, "bad_request", "press_id must be a string")
        press_id = (raw_id or "").strip() or None
        if state == "off":
            return _stop_hold(app, direction, press_id)   # release: never clock-gated
        _require_clock(app)                              # the route is gate=False: press still is
        if press_id is None:
            raise adp_app.ApiError(400, "bad_request", "press_id is required for state on")
        if len(press_id) > PRESS_ID_MAX:
            raise adp_app.ApiError(400, "bad_request",
                                   f"press_id must be at most {PRESS_ID_MAX} characters")
        return _start_hold(app, direction, press_id, seq)
    return handler


def _step_handler(app):
    def handler(request) -> dict:
        seq = app.stop_seq             # contract: captured the moment the request arrives
        payload = request.json if isinstance(request.json, dict) else {}
        direction = str(payload.get("dir") or "").strip().lower()
        if direction not in ("west", "east"):
            raise adp_app.ApiError(400, "bad_request", "dir must be west or east")
        raw = payload.get("arcsec")
        if isinstance(raw, bool) or not isinstance(raw, (int, str)):
            arcsec = None
        else:
            try:
                arcsec = int(raw)
            except ValueError:
                arcsec = None
        if arcsec not in STEP_SIZES:
            raise adp_app.ApiError(400, "bad_request", "arcsec must be one of 15, 60, 300")
        if _slew_running(app):
            raise adp_app.ApiError(409, "slew_running", "a slew cycle is running")
        if not _armed(app):
            raise adp_app.ApiError(409, "not_armed", "nudge not armed: arm the nudge first")
        if _guiding(app):
            raise adp_app.ApiError(409, "phd2_guiding", "stop guiding first")
        if arcsec in (15, 60):
            if not _pulse_ready(app):
                raise adp_app.ApiError(409, "pulse_not_ready", "start Ekos first")
            return _pulse_step(app, direction, arcsec, seq)
        return _press_step(app, direction, arcsec, seq)
    return handler


def _reconnect_handler(app):
    def handler(_request) -> dict:
        if _slew_running(app):
            raise adp_app.ApiError(409, "slew_running", "a slew cycle is running")
        if _guiding(app):
            raise adp_app.ApiError(409, "phd2_guiding", "stop guiding first")
        return _reconnect_mount(app)
    return handler


def _wait_monitor_mount(app, device: str, timeout: float | None = None) -> bool:
    """Wait for the core's monitor to have the mount again (bounded; False when it does not).

    The monitor owns the connection GET /api/mount reads, and its own poll can lag the reconnect;
    waiting here means the Mount screen's next status poll agrees with this response instead of
    flashing "unreachable" for a second."""
    deadline = time.monotonic() + (RECONNECT_MONITOR_S if timeout is None else timeout)
    while True:
        if app.indi.prop(device, RA_PROP) is not None and app.indi.mount_view().get("reachable"):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)


def _mount_port_missing(app):
    """The configured mount device path when it does not exist, else None.

    ``app.config.mount_port`` (``ADP_MOUNT_PORT``, default ``/dev/onstep``) is only tested with
    ``os.path.exists`` -- never opened.  None/empty skips the check (simulators and tests)."""
    port = getattr(app.config, "mount_port", None)
    if not port:
        return None
    try:
        return None if os.path.exists(str(port)) else str(port)
    except OSError:
        return None


def _usb_dead(app) -> bool:
    """True while the core's UsbMonitor reports every USB device gone (H12)."""
    probe = getattr(app, "usb_dead", None)
    if not callable(probe):
        return False
    try:
        return bool(probe())
    except Exception:
        return False


def _indi_hung(app) -> bool:
    """True while the core's INDI monitor reports a connected but silent server or mount driver."""
    hung = getattr(app.indi, "hung", None)
    if not callable(hung):
        return False
    try:
        return bool(hung())
    except Exception:
        return False


def _hung_error(app, default: str | None = None) -> "adp_app.ApiError":
    """503 ``indi_hung`` with the monitor's incident detail (both end "tap Restart KStars")."""
    detail = None
    getter = getattr(app.indi, "hung_detail", None)
    if callable(getter):
        try:
            detail = getter()
        except Exception:
            detail = None
    return adp_app.ApiError(503, "indi_hung", detail or default or adp_app.MOUNT_DETAIL_HUNG)


def _monitor_knows_mount(app, device: str) -> bool:
    """The core monitor's own connection still has the device's CONNECTION (the driver is loaded)."""
    try:
        return app.indi.prop(device, CONNECTION_PROP) is not None
    except Exception:
        return False


def _push_night_site(app) -> None:
    """Re-push the night site to the mount after a reconnect (adp_gps; best effort)."""
    try:
        import importlib

        module = importlib.import_module("adp_gps")
    except Exception:                       # the module is optional (ADP_APP_FEATURES)
        return
    push = getattr(module, "push_mount_site", None)
    if callable(push):
        push(app)                            # never raises (see adp_gps)


def _reconnect_mount(app) -> dict:
    """Disconnect, pause, Connect on the mount device, then the post-reconnect checks (F7).

    A driver that is already disconnected (the usual state when this is needed: the E4 lost power
    and an earlier connect failed) gets the Connect alone.

    Two answers come before INDI is touched at all: the mount's device path missing (the E4 is
    not on USB: a Connect could only fail, after its whole wait) and the core monitor reporting
    the INDI server or the mount driver not answering (a reconnect cannot cure that; Restart
    KStars can). A dead USB controller (H12) comes before both: only a reboot cures it."""
    if _usb_dead(app):
        raise adp_app.ApiError(503, "usb_dead", adp_app.USB_DEAD_RECONNECT)
    missing = _mount_port_missing(app)
    if missing is not None:
        raise adp_app.ApiError(
            503, "reconnect_failed",
            f"the E4 is not on USB ({missing} is missing): check its 12 V power and "
            "the USB cable, then tap Reconnect mount again",
            detail={"port": missing})
    if _indi_hung(app):
        raise _hung_error(app)
    # The Disconnect/Connect is the app's own doing: the core monitor must not call the tracking
    # it sees afterwards "tracking lost" (its fast cycle could hide the Disconnect between polls).
    expected = getattr(app.indi, "tracking_change_expected", None)
    with (expected() if callable(expected) else contextlib.nullcontext({})) as outcome:
        result = _reconnect_cycle(app)
        if isinstance(outcome, dict):            # F8: arm tracking_lost at once
            tracking = result["tracking"]
            # None: the link was read before the driver's TELESCOPE_TRACK_STATE definition came
            # (it follows the RA one); the monitor has it by now
            outcome["tracking_on"] = (tracking == "On" if tracking is not None
                                      else app.indi.mount_view().get("tracking") is True)
        return result


def _note_reconnect_jump(app, ra_before, since: float) -> None:
    """F7: move Where am I's last solve with the RA jump of a reconnect. Best effort.

    A mount that kept its position reads the same RA after a reconnect while it tracks, and one
    that stands still gains the time that passed: both are the sky's motion, which the last-solve
    propagation counts itself.  Only a change outside that envelope (the one the travel's HA-jump
    guard uses) is the controller's coordinates changing: an E4 that lost power, or a new site.
    ``since`` is the monotonic time of ``ra_before``; nothing is done when either RA is unknown."""
    try:
        import adp_whereami  # noqa: PLC0415  (optional module)

        if ra_before is None or app.state.get(adp_whereami.STATE_LAST_SOLVE) is None:
            return
        ra_after = _settled_ra(lambda: _monitor_ra(app))
        if ra_after is None:
            return
        delta_deg = _ra_delta_h(ra_after, ra_before) * 15.0
        sky_deg = (time.monotonic() - since) * adp_app.SIDEREAL_RATE_DEG_S
        tolerance = adp_app.TRAVEL_JUMP_TOL_DEG
        if -tolerance <= delta_deg <= sky_deg + tolerance:
            return
        LOG.warning("the mount RA jumped from %.4f h to %.4f h over the reconnect (E4 power "
                    "cycle?): the last solve follows it", ra_before, ra_after)
        adp_whereami.note_mount_ra_jump(app, ra_before, ra_after)
    except Exception as exc:
        LOG.debug("last-solve adjustment skipped: %s", _one_line(exc))


def _reconnect_cycle(app) -> dict:
    """The INDI part of ``_reconnect_mount`` (runs with tracking changes expected)."""
    _travel_sample(app)          # F1: the travel's baseline before the RA readback can jump
    ra_before, ra_before_at = _monitor_ra(app), time.monotonic()
    try:
        link = _ReconnectLink(app).open()
    except (adp_indi.IndiError, OSError) as exc:
        if _indi_hung(app):          # the monitor caught the silence while we waited
            raise _hung_error(app) from None
        if isinstance(exc, _NoConnection) and _monitor_knows_mount(app, app.config.mount_device):
            # the monitor sees the device, but it did not answer a fresh getProperties: loaded
            # and deaf (2026-11-13), not missing
            raise _hung_error(app, adp_app.MOUNT_DETAIL_DRIVER_HUNG) from None
        raise adp_app.ApiError(503, "indi_unreachable", f"INDI unreachable: {exc}") from None
    try:
        if link.connected():
            try:
                link.disconnect()
            except adp_indi.IndiError as exc:
                raise adp_app.ApiError(409, "indi_refused",
                                       f"the mount refused the disconnect: {exc}") from None
            time.sleep(RECONNECT_DISCONNECT_S)   # the driver must close /dev/onstep before the Connect
        try:
            link.connect()
        except (adp_indi.IndiError, OSError) as exc:
            raise adp_app.ApiError(503, "reconnect_failed",
                                   f"the mount did not reconnect: {exc}") from None
        try:
            link.refresh()
        except OSError as exc:           # the driver dropped our link right after the Connect
            LOG.warning("the reconnect could not re-read %s: %s", link.device, _one_line(exc))
        if _release(app, link) is None:
            LOG.warning("the reconnect could not confirm MOTION Off on %s", link.device)
        tracking, mount_error = _mount_health(link)
        fresh_pulse_ready = link.pulse_ready()
    finally:
        link.close()
    monitor_ready = _wait_monitor_mount(app, link.device)
    pulse_ready = _pulse_ready(app) if monitor_ready else fresh_pulse_ready
    phd2 = _phd2_reconnect(app)
    detail = "mount reconnected"
    if not pulse_ready:
        detail += ", but Ekos has not pushed time and site: tap Start Ekos again"
    if phd2 is not None and not phd2.get("reconnected"):
        detail += f"; PHD2 was not reconnected ({phd2.get('detail') or 'unknown reason'})"
    elif phd2 is not None and phd2.get("detail"):
        detail += f"; {phd2['detail']}"
    LOG.info("mount reconnected on %s (pulse_ready=%s, tracking=%s, phd2=%s)",
             link.device, pulse_ready, tracking, phd2 is not None)
    _push_night_site(app)                   # the app owns the site now (2026-11-17)
    if monitor_ready:                       # after the push: a new site moves the RA readback too
        _note_reconnect_jump(app, ra_before, ra_before_at)
    return {"device": link.device, "pulse_ready": pulse_ready, "tracking": tracking,
            "mount_error": mount_error, "phd2": phd2, "detail": detail}


# --- tracking On/Off and Reset mount position (owner request 2026-11-18) ---------------------------

def _sequence_running(app) -> bool:
    """True while an Ekos sequence runs (app-started or Ekos-side); never raises."""
    module = _ekos()
    fn = getattr(module, "sequence_active", None) if module is not None else None
    if not callable(fn):
        return False
    try:
        return bool(fn(app))
    except Exception as exc:
        LOG.debug("sequence_active failed: %s", _one_line(exc))
        return False


def _motion_refusals(app, *, tracking_off: bool) -> None:
    """The shared refusals of the tracking/reset routes.

    ``tracking_off`` adds the two the owner contract pins for a tracking Off: PHD2 guiding and a
    running sequence (turning tracking off under either would ruin the imaging it serves).  A slew
    cycle always refuses: the platform is moving under the app's own alignment run.
    """
    if _slew_running(app):
        raise adp_app.ApiError(409, "slew_running", "a slew cycle is running")
    if tracking_off:
        if _guiding(app):
            raise adp_app.ApiError(409, "phd2_guiding", "stop guiding first")
        if _sequence_running(app):
            raise adp_app.ApiError(409, "sequence_running", "stop the sequence first")


def _tracking_answer(tracking: bool, error: str | None, message: str | None = None, *,
                     requested: bool) -> dict:
    """The route's answer. ``detail`` explains only when the request is not what happened."""
    if tracking:
        return {"tracking": True, "error": error, "detail": None}
    if error:
        detail = f"the mount reports: {error}"
        if "limit" in str(error).lower():
            detail += " — tap Reset mount position (Mount screen) first"
        return {"tracking": False, "error": error, "detail": detail}
    if requested is False:
        return {"tracking": False, "error": None, "detail": None}   # Off confirmed
    return {"tracking": False, "error": None, "detail": message or "tracking is off"}


def _tracking_handler(app):
    def handler(request) -> dict:
        payload = request.json if isinstance(request.json, dict) else {}
        on = payload.get("on")
        if not isinstance(on, bool):
            raise adp_app.ApiError(400, "bad_request", '{"on": true|false} is required')
        return _set_tracking(app, on)
    return handler


def _set_tracking(app, on: bool) -> dict:
    """TELESCOPE_TRACK_STATE On/Off with read-back, refusals and no spurious tracking_lost.

    The whole write runs inside the core monitor's ``tracking_change_expected()``, so the app's own
    change never raises the ``tracking_lost`` alert; an unexpected stop afterwards still does.
    An On the controller refuses (its own error is set, e.g. "Under Pole Limit Exceeded") is a 200
    with ``tracking: false`` and the error passed through: the phone offers Reset mount position.
    """
    _motion_refusals(app, tracking_off=not on)
    if _indi_hung(app):
        raise _hung_error(app)
    expected = getattr(app.indi, "tracking_change_expected", None)
    link = None
    try:
        with (expected() if callable(expected) else contextlib.nullcontext({})) as outcome:
            try:
                link = _MotionLink(app).open(settle=True)
            except (adp_indi.IndiError, OSError) as exc:
                raise adp_app.ApiError(503, "indi_unreachable", f"INDI unreachable: {exc}") from None
            current = link.track_state()
            if current is None:
                raise adp_app.ApiError(
                    503, "indi_unreachable",
                    f"{app.config.mount_device}: the driver has no {TRACK_STATE_PROP} "
                    "(is the mount connected?)")
            target = "On" if on else "Off"
            if current == target:                      # idempotent: nothing to write
                if isinstance(outcome, dict):
                    outcome["tracking_on"] = current == "On"   # F8: arm tracking_lost at once
                return _tracking_answer(on, link.mount_error(), requested=on)
            got, _state, message = link.set_tracking(on)
            error = link.mount_error()
            if got is None:
                if on and error:
                    # the controller refused (its own error is set): 200 with the error passed on
                    return _tracking_answer(False, error, message, requested=True)
                raise adp_app.ApiError(
                    503, "tracking_failed",
                    f"the mount did not confirm tracking {target}"
                    + (f": {message}" if message else ""))
            if isinstance(outcome, dict):
                outcome["tracking_on"] = got.get("TRACK_ON") == "On"   # F8: arm tracking_lost
            return _tracking_answer((got.get("TRACK_ON") == "On"), error, message, requested=on)
    finally:
        if link is not None:
            link.close()


def _night_site(app) -> dict | None:
    """The app's stored GPS night site (adp_gps optional), or None."""
    try:
        import adp_gps  # noqa: PLC0415  (optional module)
    except Exception:
        return None
    fn = getattr(adp_gps, "night_site", None)
    if not callable(fn):
        return None
    try:
        value = fn(app)
    except Exception as exc:
        LOG.debug("night_site failed: %s", _one_line(exc))
        return None
    return value if isinstance(value, dict) else None


def _reset_lst(app, link) -> float | None:
    """The LST for a position reset: the mount's ``TIME_LST``, else site + clock (spec context).

    The clock LST is ``adp_app.lst_from_clock`` -- the same one ``App._mount_ha`` uses for the
    travel basis. Falls back to the site already on the mount (``GEOGRAPHIC_COORD.LONG``,
    east-positive) and then to the app's stored GPS night site; None when neither is available
    (caller answers 503)."""
    prop = link.prop(TIME_LST_PROP)
    lst = adp_app.lst_hours(prop.get("values") if prop else None)
    if lst is not None:
        return lst
    site = link.prop(SITE_PROP)
    lon_east = None
    try:
        if site and site.get("values", {}).get("LONG") is not None:
            lon_east = float(site["values"]["LONG"]) % 360.0
    except (TypeError, ValueError):
        lon_east = None
    if lon_east is None:
        night = _night_site(app) or {}
        if night.get("lon") is not None:
            try:
                lon_east = float(night["lon"]) % 360.0
            except (TypeError, ValueError):
                lon_east = None
    if lon_east is None:
        # F2: the app's own night site (status.site: the GPS site or the balcony default) -- the
        # same longitude the travel's computed LST uses
        try:
            site_status = app.status_value("site") or {}
            if site_status.get("lon") is not None:
                lon_east = float(site_status["lon"]) % 360.0
        except (TypeError, ValueError, AttributeError):
            lon_east = None
    if lon_east is None:
        return None
    return adp_app.lst_from_clock(time.time(), lon_east)


def _travel_sample(app) -> None:
    """Give the travel's HA-jump guard a sample right before an action that moves the RA readback
    without moving the platform (review 2026-11-18 F1). Best effort: never fails the action."""
    travel = getattr(app, "travel", None)
    sample = getattr(travel, "sample", None)
    if callable(sample):
        try:
            sample()
        except Exception as exc:
            LOG.warning("travel sample before the mount action failed: %s", _one_line(exc))


def _reset_position_handler(app):
    def handler(_request) -> dict:
        _motion_refusals(app, tracking_off=True)     # the same refusals as a tracking Off
        if _indi_hung(app):
            raise _hung_error(app)
        return _reset_position(app)
    return handler


def _reset_position(app) -> dict:
    """Reset the mount's position count: sync to RA = LST (HA 0) at the Dec it reads, tracking on.

    The cure for OnStepX's "Under Pole Limit Exceeded" after power-on or a long tracking run
    (HANDOFF 2026-11-09: a sync cleared it on this rig).  A sync via ``ON_COORD_SET`` makes a
    position *reset*, not a pointing *sync*: ``status.night.position`` turns todo again (the
    coordinates are only approximate), so the phone asks for Where am I -> Sync Ekos next.  The
    whole write runs inside ``tracking_change_expected()`` (no spurious tracking_lost).
    """
    expected = getattr(app.indi, "tracking_change_expected", None)
    _travel_sample(app)          # F1: the travel's baseline right before the RA readback jumps
    link = None
    try:
        with (expected() if callable(expected) else contextlib.nullcontext({})) as outcome:
            try:
                link = _MotionLink(app).open(settle=True)
            except (adp_indi.IndiError, OSError) as exc:
                raise adp_app.ApiError(503, "indi_unreachable", f"INDI unreachable: {exc}") from None
            radec = link.prop(RA_PROP) or {}
            try:
                dec_deg = float((radec.get("values") or {}).get("DEC"))
            except (TypeError, ValueError):
                dec_deg = None
            if dec_deg is None:
                raise adp_app.ApiError(503, "indi_unreachable",
                                       "the mount is not reporting its declination: tap Start Ekos")
            lst_h = _reset_lst(app, link)
            if lst_h is None:
                raise adp_app.ApiError(
                    503, "time_unavailable",
                    "the mount has no TIME_LST and no site: tap Start Ekos to push time and site")
            try:
                ra_before = float((radec.get("values") or {}).get("RA"))
            except (TypeError, ValueError):
                ra_before = None
            confirmed, ra_now, message = link.set_coords(lst_h, dec_deg, timeout=RESET_READBACK_S)
            if not confirmed:
                advice = ""
                if "limit" in str(message or "").lower() or "pier side" in str(message or "").lower():
                    # 2026-11-19 on the E4 (5/5, pier side West after hours of tracking): OnStep
                    # refused the sync as outside its limits; a power cycle at START resets its count
                    advice = (" — the E4 refused it as outside its limits: rewind the platform to "
                              "START, power-cycle the E4 and tap Start Ekos")
                raise adp_app.ApiError(
                    500, "reset_failed",
                    "the mount did not take the position reset (RA "
                    f"{ra_now if ra_now is not None else '?'} vs LST {lst_h:.4f} h)"
                    + (f": {message}" if message else "") + advice)
            tracking = link.track_state() == "On"
            if not tracking:
                got, _state, _tmessage = link.set_tracking(True)
                tracking = (got or {}).get("TRACK_ON") == "On"
            if isinstance(outcome, dict):
                outcome["tracking_on"] = tracking          # F8: arm tracking_lost at once
            # B29: at Dec 90 the readback leaves LST again (12 h) a poll after the echo
            settled_h = _settled_ra(link.read_ra)
            if settled_h is None:
                settled_h = link.ra()                      # the link died: the last RA it read
            if settled_h is None:
                settled_h = lst_h
            error = link.mount_error()
    finally:
        if link is not None:
            link.close()
    try:
        app.state.set(adp_app.POSITION_RESET_STATE_KEY,
                      {"at": adp_app.utc_iso(), "mono_s": round(app.boot(), 3),
                       "boot_id": app.clock.boot_id(), "ra_h": round(float(lst_h), 6),
                       "dec_deg": round(float(dec_deg), 5),
                       "settled_ra_h": round(float(settled_h), 6)})
    except Exception as exc:            # the reset itself succeeded; the record is advisory
        LOG.warning("storing the position reset failed: %s", _one_line(exc))
    try:                                # F7: Where am I's last-solve rung follows the readback
        import adp_whereami  # noqa: PLC0415  (optional module)
        adp_whereami.note_mount_ra_jump(app, ra_before, settled_h)
    except Exception as exc:
        LOG.debug("last-solve adjustment skipped: %s", _one_line(exc))
    try:
        app.notify_status()
    except Exception:
        pass
    detail = RESET_DETAIL
    if not tracking:
        detail += " but tracking is still off" + (f": {error}" if error else "")
    LOG.info("mount position reset: RA=LST=%.4f h (settled at %.4f h), Dec=%.3f, tracking=%s",
             lst_h, settled_h, dec_deg, tracking)
    return {"synced": True, "ra_h": round(float(lst_h), 6), "dec_deg": round(float(dec_deg), 5),
            "tracking": tracking, "error": error, "detail": detail}


def register(app) -> None:
    """Called by adp_app with the App instance (see the module docstring for the surface used)."""
    app.route("GET", "/api/mount", _mount_handler(app), gate=False)
    app.route("POST", "/api/mount/arm", _arm_handler(app), gate=False)
    app.route("POST", "/api/mount/hold", _hold_handler(app), gate=False)
    app.route("POST", "/api/mount/step", _step_handler(app), lock="motion")
    app.route("POST", "/api/mount/reconnect", _reconnect_handler(app), lock="motion")
    app.route("POST", "/api/mount/tracking", _tracking_handler(app), lock="motion")
    app.route("POST", "/api/mount/reset_position", _reset_position_handler(app), lock="motion")
    app.status_provider("nudge", lambda: _nudge_status(app))
    hook = getattr(app, "stop_hook", None)
    if callable(hook):
        hook(lambda: disarm(app))
    LOG.info("adp_mount registered (arm %g s, hold cap %g s, step cap %g s)",
             ARM_WINDOW_S, HOLD_CAP_S, STEP_CAP_S)

