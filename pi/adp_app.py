#!/usr/bin/env python3
"""adp_app -- the ADP web app server core (Python standard library only).

Run (as the systemd unit does):

    uv run --offline --no-project --python 3.14 --managed-python python adp_app.py

The server binds only the hotspot address and localhost (``ADP_APP_BIND``,
``ADP_APP_PORT`` override, for tests; a bind that fails at boot, such as a hotspot that is not up
yet, is retried every ``ADP_BIND_RETRY`` seconds while the other addresses keep serving), serves
the static app from ``pi/app/`` in the repo or
``/usr/local/share/astrodragonpi/app/`` when installed (``ADP_APP_STATIC``), and exposes the JSON API
and the SSE stream of ``docs/specs/09-webapp-design.md`` section 5.

Plugin API (feature modules ``pi/adp_<feature>.py``, each exposing ``register(app)``)
===============================================================================

Wave-2/3 modules are imported from ``FEATURE_MODULES`` (``adp_mount``, ``adp_liveview_api``,
``adp_ekos``, ``adp_whereami``, ``adp_align``, ``adp_preview``, ``adp_gps``); a missing module is
logged and skipped, an import or ``register`` failure is logged and skipped too. ``register(app)``
receives this ``App`` instance and uses exactly the names below -- they are the contract between
the core and the feature modules.

``app.route(method, pattern, handler, *, gate=True, lock=None)``
    Register a route. ``pattern`` is an exact path with ``{name}`` parameters, for example
    ``/api/jobs/{id}/input``. ``handler(req)`` returns a JSON-able dict (HTTP 200), a
    ``(status, dict)`` tuple, a ``Response(status, body_bytes, content_type, headers)``, or an
    ``SseStream`` for an event stream. ``gate=True`` enforces the clock gate (409
    ``clock_not_set`` / "set the Pi clock first"); ``gate=False`` is for read-only routes and the
    clock/preflight/shutdown/STOP exceptions. ``lock="camera"|"motion"|"solver"`` holds that lock
    for the duration of the handler (409 with the section 4.4 wording when it is held).
    ``req`` has ``.method .path .params .query .json .headers .client`` (and ``.body`` bytes).
    Read-only core routes and the section 7.3 exceptions use ``gate=False``: every GET, plus
    ``POST /api/clock``, ``/api/preflight``, ``/api/shutdown``, ``/api/stop`` and
    ``/api/jobs/{id}/cancel``. A motion job must pass ``locks=("motion",)`` so that stop/cancel
    also sends MOTION Off even when its own ``finally`` is late.

``raise ApiError(status, code, message, exit_code=None, detail=None)``
    Produce the section 5.1 error envelope ``{"error": {"code", "message", "exit_code",
``detail``}}`` with that HTTP status (400, 409, 421, 422, 500, 503; 403 is used only for a
    failed Origin check, 421 for a Host that is not this app's own). Feature modules import
    ``ApiError`` from this module.

``app.events.client_count()``
    Number of open ``/api/events`` streams (0 when no page is open), for modules that poll Ekos MCP
    only while a page is open.

``app.publish(event, data)``
    Publish one SSE event. The core uses ``status``, ``job``, ``alert``, ``liveview``; a feature
    module may use any other name. Events are numbered and the last 500 are replayed to a client
    that reconnects with ``Last-Event-ID``. A ``job`` event is flat: ``{"id", "kind", "state",
    "exit_code", "waiting_for"}`` (one consistent snapshot; ``waiting_for`` is null when the job
    waits for nothing), plus ``"line"`` only on the event of a console line.

``app.alert(kind, message, level="warn")``
    Record an alert: SSE ``alert`` event, one line in ``alerts.ndjson``, counted by
    ``alerts_unread``. Levels in use: ``info``, ``warn``, ``error``.

``app.locks``
    ``acquire(name, holder) -> bool``, ``release(name, holder)``, ``holder(name) -> str|None``,
    and the context manager ``hold(name, holder)`` which raises ``ApiError`` 409. Lock names and
    refusal words are exactly section 4.4: ``camera`` ("camera busy: <holder>"), ``motion``
    ("platform moving"), ``solver`` ("a batch solve is running").

``app.jobs.start(kind, argv, params, *, locks=(), env=None, input_actions=None,
on_line=None, on_exit=None, output_dir=None, motion=False) -> Job``
    Run ``argv`` in its own process group under ``<state>/jobs/<id>/`` (``job.json``,
    ``console.txt`` with stdout+stderr, ``events.ndjson``). ``locks`` are all acquired or the call
    raises 409. Exit codes map per section 5.2: 0 succeeded, 1 failed, 2 refused, 3 failed,
    130/SIGINT cancelled. ``input_actions`` maps an action name to ``callable(job, payload)`` for
    ``POST /api/jobs/{id}/input`` (only in ``waiting_input``); ``payload`` is the body's ``payload``
    object when it has one, else the top-level fields minus ``action``. The handler may raise
    ``ApiError`` and may return a dict of extra fields merged into the response (the job object plus
    those fields, for example ``{"duplicate": True}`` when an idempotent action was ignored).
    ``on_line(job, line)`` and ``on_exit(job)`` are optional callbacks. ``output_dir`` is the
    tool's own output directory (the job directory is ``job.dir``). ``motion=True`` marks a motion
    job (for example a slew cycle): ``POST /api/stop`` cancels it whether or not it holds the
    ``motion`` lock, and its cancel sends MOTION Off. Locks are released and ``on_exit`` runs
    *before* the terminal state is published and before ``_finished`` is set, so a client reacting
    to a terminal ``job`` event never sees a 409 from that job's own locks; ``on_exit`` reads
    ``job.exit_code`` and ``job.cancelled``
    (``job.state`` is still the pre-terminal state there).
    ``Job``: ``.id .kind .params .state .exit_code .cancelled .motion .result .waiting_for .dir
    .locks .set_state(s) .set_result(dict) .waiting(for_what) .cancel() .to_dict()``.

``app.stop_seq`` / ``app.closing`` / ``app.motion_op()`` / ``app.motion_allowed(seq)``
    The STOP gate every motion path must use. ``POST /api/stop`` and ``close()`` increment
    ``stop_seq`` first, before any hook, cancel or Off. A handler that may press, pulse or slew
    captures ``seq = app.stop_seq`` when its request arrives, wraps the whole operation in
    ``with app.motion_op():`` (close() waits up to MOTION_OP_WAIT_S for that count to reach 0;
    ``app.motion_ops_active()`` reads it, e.g. for the KStars restart's motion_busy refusal), and
    calls ``app.motion_allowed(seq)`` immediately before every press/pulse/On and on every poll
    iteration; on ``False`` it sends MOTION Off and aborts. ``app.closing`` is True from the stop
    signal, or else from the first line of ``close()``. Both make STOP strictly stronger than a
    press that started before or during it, and close() sends a final MOTION Off after the servers
    and jobs are down.

``app.status_provider(name, fn)``
    ``fn()`` must return cached, non-blocking and thread-safe data; it is merged under ``name`` in
    ``GET /api/status`` (sampled every 5 s). The core leaves ``ekos`` and ``phd2`` as ``null``
    until a feature registers providers with those names.

``app.status_value(name)``
    Call one registered provider and return its value, or ``None`` when it is not registered or
    raises (it never raises into the caller). For decisions such as "stop guiding first".

``app.state``
    Persisted ``state.json`` (``get``, ``set``, ``update``, ``delete``, ``read``; thread safe,
    atomic writes). Keys owned by the core: ``travel``, ``preflight_last``,
    ``nudge_armed_until`` (CLOCK_BOOTTIME seconds; cleared by STOP). Feature modules may add keys.

``app.paths``
    ``root`` (state dir ``~/.local/state/astrodragonpi-app``, ``ADP_APP_STATE``), ``jobs``,
    ``state_file``, ``alerts_file``.

``app.bin(name)``
    Absolute path of a ``dragon-*`` command (``ADP_BIN_DIR``, default ``/usr/local/bin``).

``app.config``
    ``indi_host``, ``indi_port`` (``ADP_INDI_HOST``/``ADP_INDI_PORT``), ``mount_device``
    (``LX200 OnStep``), ``camera_device`` (``SVBONY CCD SV705C``), ``mount_port`` (``/dev/onstep``,
    ``ADP_MOUNT_PORT``; ``None`` skips the "is the E4 on USB" check), ``sudo_prefix``, and the
    test-only overrides listed in ``Config.from_env``.

``app.indi``
    The INDI monitor connection (BLOBs disabled): ``mount_view()`` (cached; safe from the status
    thread), ``ra_lst()`` and ``site_coord()`` (cached, unrounded),
    ``prop(device, name)`` (cached copy; waits for the monitor's connection, so not for status
    providers),
    ``slew_rate_element()``, ``pulse_ready()``, ``mount_present()`` (the server shows the mount
    device, connected or not), ``hung()`` and ``hung_detail()`` (the open incident's detail, else
    ``None``). The monitor never connects or moves the mount.
    ``mount_view()`` -- also ``status.mount`` -- is ``{"reachable", "ra_h", "dec_deg", "tracking",
    "motion": {"west", "east"}, "detail", "error", "position"}``. ``position`` is the Sync Ekos
    validity of night-start 3.2, ``{"synced", "synced_at", "reason"}``: a sync counts only when it
    was made this boot, after the mount last became reachable (``connected_since()``), after the
    START reset and after a Reset mount position; ``reason`` says in plain words what to redo.
    ``reachable`` means the mount driver is connected to
    its controller (INDI ``CONNECTION.CONNECT`` is On, on a server that answers; a device without
    a ``CONNECTION`` vector counts while it publishes coordinates). When it is false ``ra_h``,
    ``dec_deg``, ``tracking`` and both motion values are ``null`` (never the last values seen),
    ``pulse_ready()`` is false, and ``detail`` says why: "INDI is not running: tap Start Ekos",
    "INDI has no mount driver loaded: tap Start Ekos", "mount driver is not connected: tap
    Reconnect mount", "INDI is not answering: tap Restart KStars" (``MOUNT_DETAIL_HUNG``) or "the
    mount driver is not answering: tap Restart KStars" (``MOUNT_DETAIL_DRIVER_HUNG``). ``detail``
    is ``null`` when reachable, except "the mount is connected but not reporting its state yet"
    (``MOUNT_DETAIL_NO_STATE``: CONNECT On but no tracking state ``MOUNT_STATE_GRACE_S``, 15 s,
    after it became reachable; ``tracking`` stays ``null``). The two "not answering" details come
    from the liveness check. Every ``INDI_PING_INTERVAL_S`` (10 s) the monitor sends a
    ``getProperties`` for the mount device's own ``CONNECTION`` and, for another device (the
    camera first), that device's ``CONNECTION``; with neither known, a plain ``getProperties``.
    Only the pinged answer counts: the mount's ``CONNECTION`` (def or set) received after the
    ping, or -- with no mount device seen, the camera-only case -- any other device's
    definition. Unrelated traffic never does: on 2026-11-13 a deaf indiserver kept broadcasting
    ~774 bytes per 10 s to every open connection while answering no request, and "any bytes"
    kept the mount looking reachable with a frozen RA for four minutes. The answer must come
    within ``INDI_PING_TIMEOUT_S`` (5 s; ``INDI_FIRST_DATA_S`` for a connection that has received
    nothing yet). Only ``INDI_PING_MISSES`` (2) consecutive misses -- about 15 s after the first
    ping -- open an incident, so a driver busy for one ping (an OnStep serial handshake) is not
    hung. If the other device's ping was answered in the last round, the incident is "the mount
    driver is not answering" and the connection is kept (it still sees the device); otherwise it
    is "INDI is not answering" and the connection is dropped and retried. Both are one
    error-level ``indi_hung`` alert per incident (its message is the detail), make the mount
    unreachable with nulls, and end when the mount's ``CONNECTION`` answers again (with no mount
    device to wait for, any definition), when the server deletes the mount device, or when the
    server is gone (connection refused). A server that answers but has no mount driver
    (camera-only) is never hung: that is "INDI has no mount driver loaded". The cure is Restart
    KStars (fresh KStars, indiserver and drivers; 16 s on 2026-11-13), not Stop/Start Ekos.
    ``error`` is the mount controller's own error, ``OnStep Status.Error`` (``ONSTEP_STATUS_PROP``/
    ``ONSTEP_ERROR_ELEMENT``, e.g. "Under Pole Limit Exceeded"); ``null`` when the property or
    element is absent, empty or "None", and always ``null`` when not reachable (the unreachable
    ``detail`` wins). When reachable with an error, ``detail`` is "the mount reports: <error>" plus
    " — tracking is off" when ``tracking`` is false (with "tap Reset mount position (Mount screen)"
    appended for a limit error); otherwise ``detail`` stays ``null``.
    Tracking lost (H10, 2026-11-13): when ``tracking`` goes from true to false while the mount
    stays reachable, the monitor raises ONE error-level ``tracking_lost`` alert: "The mount stopped
    tracking: <error or 'no reason given'>. Stars will trail. <step>", where <step> is "Rewind the
    platform, tap Reset mount position on the Mount screen, then tap Start Ekos (power-cycle the E4
    only if that fails)" when the error contains "Limit", else "Tap Start Ekos to turn tracking
    back on". The false must persist ``TRACKING_LOST_SETTLE_S`` (5 s)
    with no W/E press On (a press restarts the window). It re-arms only after tracking is seen true
    again; the first sample of a connection (start, monitor reconnect, after the mount was
    unreachable) never alerts, nor does a change inside ``tracking_change_expected()`` -- a context
    manager adp_mount's Reconnect holds around its Disconnect/Connect. The app itself never turns
    tracking off. Sequences are not stopped by it: the alert is the safeguard.

    USB controller death (H12, 2026-11-15) overrides every unreachable reason: while
    ``app.usb_dead()`` is true, ``detail`` is "every USB device is gone (the Pi's USB controller
    stopped): reboot the Pi" (``MOUNT_DETAIL_USB_DEAD``), ``hung_detail()`` and an ``indi_hung``
    alert opened in that state read ``INDI_HUNG_USB_DEAD`` ("... reboot the Pi (Restart KStars
    cannot fix this)").

``app.usb`` / ``app.usb_dead()``
    ``UsbMonitor``: counts ``/sys/bus/usb/devices`` (``ADP_USB_SYSFS``) on every status tick, no
    subprocess. ``status()`` -- also ``status.usb`` -- is ``{"devices", "root_hubs", "dead",
    "since", "detail"}`` (``devices``/``root_hubs`` null when the directory cannot be read).
    ``dead`` = root hubs present, no device on two consecutive ticks, and devices were seen earlier
    this boot; it raises ONE error-level ``usb_dead`` alert (``USB_DEAD_ALERT``) and ends when any
    device returns. ``POST /api/mount/reconnect`` answers 503 ``usb_dead`` and ``POST
    /api/ekos/restart`` 409 ``usb_dead`` (``force`` overrides) in that state.

``app.motion_stop()``
    Send MOTION_WEST=Off and MOTION_EAST=Off directly over INDI (the monitor connection, else a
    short-lived connection) and return the readback ``{"motion": {"west", "east"}, "reachable",
    "readback", "detail"}``. ``readback`` is True only after a TELESCOPE_MOTION_WE update arrived
    following the Off (waited for up to MOTION_READBACK_S); a cached "On" is never reported as
    confirmed. ``reachable`` is false when the mount driver is not connected or INDI is not
    answering (the Off was still written to the socket).
    Independent of locks, MCP and Ekos; raises 503 only when INDI cannot be reached. It is called
    at server start, at exit (early and finally) and by ``POST /api/stop``. **Every app motion path
    must end with MOTION Off in ``finally``** and should call this when its own tool cannot.

``app.travel``
    ``status()`` (``reset_at, elapsed_min, left_min, position_deg, estimate: true,
    basis: "mount"|"time"|null, lst_source: "driver"|"computed"|null, reason``, plus
    ``prompt`` (``opened_at``/``deadline``/``deadline_at``/``answered``/``auto_stopped`` or null),
    ``auto_stopped_at`` and ``auto_stopped``), ``reset()``, ``add_move(deg, source)``,
    ``continue_prompt()`` (record "Keep going"; 409 ``no_prompt`` when none is open), and
    ``reset_boottime()`` (the START reset's CLOCK_BOOTTIME, for the position-sync check). ``deg`` is
    platform travel, positive toward END. Elapsed time is CLOCK_BOOTTIME based, so a clock sync
    cannot shift the estimate; 71 min at 17.8 degrees, labelled an estimate. With a reachable mount
    whose hour angle is readable -- its driver publishes ``TIME_LST`` (``lst_source: "driver"``) or,
    as on the E4, it does not and the LST is computed from the UTC clock and ``status.site``'s
    longitude (``lst_source: "computed"``) -- the reset records the mount's hour angle and the
    estimate is the platform's own motion (``basis: "mount"``: tracking off uses no travel, nudges
    are counted by the mount itself); without it -- unreachable mount, no coordinates, no site, or
    no HA at the reset -- the clock estimate applies (``basis: "time"``, ``add_move`` included).
    The 60/5 min warnings, the prompt and the auto-stop work on whichever basis is current.
    On the mount basis an HA change the platform cannot make (faster than sidereal, or backwards,
    by more than ``TRAVEL_JUMP_TOL_DEG``, with no W/E press and no app move since the last sample)
    is a readback jump -- Sync Ekos, Reset mount position, a site or clock change, an E4 power
    cycle -- and re-bases the reference HA so the position is kept (the gap counts as tracking);
    the tick writes it to the record (``ha_at_reset``, ``rebases``). ``sample()`` takes the guard's
    baseline right before such an action (review 2026-11-18 F1).
    The reset record
    stores the boot id: after a reboot ``reset_at``/``left_min`` are null with a ``reason`` until
    the next reset (moves are ignored and the warn flags are cleared meanwhile), because
    CLOCK_BOOTTIME restarted. Only ``reset()`` starts the estimate: before the first reset
    everything is null with a ``reason`` and moves are ignored too, because the position is
    unknown, not "71 min left". A prompt and the auto-stop are never opened or fired from an
    unknown or stale record.

``app.job_kind(kind, starter)`` (extension used by the wave-2 modules)
    Register a ``POST /api/jobs {"kind": ...}`` kind. ``starter(params)`` returns a started
    ``Job`` (usually ``app.jobs.start(...)``) or raises ``ApiError``. The core registers
    ``preflight`` and ``shutdown``.

``app.stop_hook(fn)`` (extension used by the wave-2 modules)
    Register ``fn()``; called by ``POST /api/stop`` and at server exit, so an in-flight hold press
    stops and the module's own arming state is cleared. The core sends MOTION Off itself.

``app.add_travel_stop_hook(name, fn)`` / ``app.add_travel_activity_probe(name, fn)`` (F6)
    The travel auto-stop contract. A stop hook ``fn()`` stops one activity and returns
    ``{"stopped": bool, "detail": str}``; it must be idempotent and must not raise for "nothing
    running" (a real failure is caught, recorded and reported as not stopped). A probe ``fn()``
    returns True while a sequence or guiding is active. The core opens the travel prompt on any
    status check with 5 min or less left, no prompt yet and a probe reporting activity -- so a
    sequence or guiding that starts inside the last 5 minutes is asked too (deadline = the moment
    the travel runs out; "now" when it already has, and then the stop runs in that same check).
    At the deadline (0 min left, no answer) it calls the stop hooks in registration order, records
    the results in the travel record (``auto_stopped_at``/``auto_stopped``) and raises the
    error-level ``travel_end`` alert. The stop also runs before the deadline once no travel is
    left (nudges toward END after the prompt opened). An answer to the prompt is ``POST
    /api/travel/continue {"confirm": true}``; one answer covers the current run (never asked
    again, never stopped) and a START reset clears it. After the auto-stop, while no travel is left
    and no START reset happened, the stop hooks run again on every check whose probe reports
    activity, so a run restarted between two checks is stopped at the next one; another
    ``travel_end`` alert is raised only when a hook really stopped something (a probe lagging its
    own stop stays quiet). If the platform was moved back so that some travel is left, activity
    that starts again (seen idle, then active) gets a fresh prompt instead.

``app.busy_check(fn)`` (extension used by the wave-2 modules)
    Register ``fn() -> str|None``; a non-empty reason refuses ``POST /api/shutdown`` (409) even
    when no job or lock is held, for example "an Ekos sequence is running".

Core routes beyond the section 5 list: ``GET /api/alerts?limit=N`` returns the recent alerts (and
marks them read, which is what ``alerts_unread`` counts); ``POST /api/stop`` returns
``{"motion": {"west", "east"}, "reachable", "readback", "confirmed", "detail",
"cancelled_jobs"}``. ``confirmed`` is true only when the mount driver is connected, a MOTION
update followed the Off and both switches read Off; ``detail`` is then ``null``. Without that
readback (or with the mount unreachable or INDI not answering) the switch values are unknown, so
``motion.west``/``motion.east`` are ``null``, ``confirmed`` is false and ``detail`` says "STOP was
sent but the mount did not confirm it (<why>). Check that the platform has stopped." -- the
route still answers 200 because the jobs were cancelled and the Off was sent; 503
``indi_unreachable`` remains for "no INDI server at all". ``POST /api/clock``
reports ``offset_s`` as the Pi clock minus the phone clock before the sync.
``POST /api/travel/continue {"confirm": true}`` answers the open travel prompt (409 ``no_prompt``
when none is open, 409 ``travel_stopped`` after the auto-stop). ``GET /api/preflight/last`` also
returns ``boot_id`` and ``stale`` (true when the stored result was made under a previous boot).

Feature routes worth knowing here: ``POST /api/ekos/restart {"confirm": true[, "force": true]}``
(``adp_ekos``) stops Ekos, the app's own KStars (unit ``adp-kstars`` or plain child) and the
indiserver it started, then runs the Start Ekos path; it answers the Start Ekos object plus
``"restarted": true`` and ``"stopped": {...}``, 409 ``sequence_running``/``phd2_guiding`` without
``force``, 409 ``motion_busy``/``camera_busy`` (never overridden by ``force``), 409
``kstars_starting`` while a Start Ekos runs, 409 ``kstars_foreign`` for a KStars the app did not
start (decided before anything is sent) and 503 ``systemd_unavailable`` when ``systemctl --user``
fails; ``POST /api/ekos/start`` is 409 ``kstars_restarting`` while a restart runs.
``POST /api/ekos/sequence``
    collects the Light-sequence preconditions of night-start 3.3 (mount unreachable/error, tracking
    off, position not synced, travel not set at START, the run outlasting the travel -- the old
    ``sequence_exceeds_travel`` check folded in -- plus the info items no guiding / no alignment
    tonight) and refuses with 409 ``preconditions`` (``error.detail`` = ``{"items": [{code,
    message, severity}], "estimate_min", "left_min"}``) unless the body has
    ``"accept_warnings": true``; info-only items never refuse and come back as top-level ``notes``.
    ``allow_past_travel`` is gone. A Dark/Flat/Bias-only sequence skips the mount, travel, position
    and guiding checks.

``status.storage`` is ``{"root", "free_gb", "buffer_files", "buffer_hours", "stale", "age_s"}``:
``free_gb`` is **GiB** (2^30 bytes — ``df -BG``'s unit, which is what ``dragon-preflight`` prints as
"GB", so the two agree); the free-space probe touches the SSD, so it runs on its own thread
(``BackgroundProbe``) and
``GET /api/status`` never waits for the disk; ``stale`` is true while a probe has been running
``STORAGE_STALE_S`` (5 s) or more (a hung SSD) and the values are then the last ones measured,
``age_s`` seconds old. Status providers must be equally non-blocking (``adp_whereami`` scans the
capture folders on its own thread for the same reason).

``status.night`` (night-start 3.1)
    The Tonight checklist, built every status tick from the cached providers and this boot's
    records: ``clock``, ``preflight`` (fresh = run this boot AND under 6 h AND no FAIL;
    ``attention`` on a FAIL), ``ekos`` (Ekos connected + mount reachable + tracking + no mount
    error), ``site``, ``focus`` (the ``night.focus`` record, written by adp_liveview_api),
    ``alignment`` (``night.alignment``, written by adp_align), ``travel``, ``position`` (the
    ``mount.position`` check as ``done``/``todo``/``attention``) and ``guiding`` (``skip`` when
    PHD2 has not started), each ``{"state": "done"|"todo"|"attention"|"skip", "detail", "at"}``,
    plus ``ready`` ``{"state": "done"|"todo", "missing": [step keys in Part-1 order]}``. The
    records are keyed by boot id: after a reboot they are stale and never used.
    ``GET /api/preflight/last`` adds ``fresh`` and ``age_s`` beside ``stale``.

The status object carries ``at`` (server UTC time) and ``mono_s`` (CLOCK_BOOTTIME), and ``clock``
is ``{"ok", "detail", "tz"}`` where ``tz`` is ``{"name", "offset_s"}`` — the Pi's own zone, which
the app stamps alert times and the strip clock with (``offset_s`` ``None`` when unknown: the phone's
zone is used instead).

SSE event data: ``status`` is the full status object; ``job`` is
``{"id", "kind", "state", "exit_code", "line"}`` (``line`` only for console lines); ``alert`` is
``{"id", "kind", "message", "level", "at", "mono_s"}``; ``liveview`` is defined by the wave-2
module. Clients reconnect with ``Last-Event-ID``; keepalive comments are sent every 15 s.

Safety invariants implemented here: only 10.42.0.1/127.0.0.1 are bound; every request must carry a
``Host`` from ``Config.hosts`` (default ``10.42.0.1``, ``127.0.0.1``, ``localhost``, ``astrodragonpi``,
``astrodragonpi.local``, ``astroarch.local``; ``ADP_APP_HOSTS`` overrides) on a port this app serves,
else 421 ``bad_host``; every POST needs an ``Origin`` on that same allowlist (403
``forbidden_origin``); every response carries ``X-Frame-Options: DENY``, the app CSP and
``X-Content-Type-Options: nosniff``; no CORS headers; JSON-only bodies (NaN/Infinity rejected); the
clock gate; MOTION Off at start, at exit (finally, after the motion operations) and from STOP;
hold/step/slew safety lives in the wave-2 modules, which must use ``motion_op``/``motion_allowed``
and still end every press with MOTION Off in ``finally``.
"""
from __future__ import annotations

import argparse
import atexit
import copy
import importlib
import json
import logging
import math
import mimetypes
import os
import queue
import re
import select
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit
from xml.sax.saxutils import quoteattr

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import adp_indi  # noqa: E402  (the shared INDI XML client, T7)

mimetypes.add_type("application/manifest+json", ".webmanifest")
mimetypes.add_type("text/javascript", ".js")

LOG = logging.getLogger("adp_app")
LOG.addHandler(logging.NullHandler())
LOG.propagate = False


# --- constants --------------------------------------------------------------------------------------

FEATURE_MODULES = ("adp_mount", "adp_liveview_api", "adp_ekos", "adp_whereami", "adp_align",
                   "adp_preview", "adp_gps")

DEFAULT_STATE_DIR = Path.home() / ".local" / "state" / "astrodragonpi-app"
DEFAULT_STATIC_INSTALLED = Path("/usr/local/share/astrodragonpi/app")
DEFAULT_BIN_DIR = Path("/usr/local/bin")
DEFAULT_FIELD_STATE = Path("/var/lib/astrodragonpi")
DEFAULT_SSD_ROOT = Path("/Volumes/DragonSSD")
DEFAULT_BUFFER_ROOT = Path.home() / "adp-buffer" / "Astrophotography"
DEFAULT_THERMAL = Path("/sys/class/thermal/thermal_zone0/temp")
DEFAULT_THROTTLED = Path("/sys/devices/platform/soc/soc:firmware/get_throttled")
DEFAULT_RTC_DEV = Path("/dev/rtc0")
DEFAULT_RTC_SINCE = Path("/sys/class/rtc/rtc0/since_epoch")
DEFAULT_USB_SYSFS = Path("/sys/bus/usb/devices")

ARM_STATE_KEY = "nudge_armed_until"
TRAVEL_STATE_KEY = "travel"
PREFLIGHT_STATE_KEY = "preflight_last"
# Tonight's records (spec docs/design/night-start-2026-11-18.md 3.1/3.2). Each carries the boot id
# it was written under; after a reboot it is stale and never used.
NIGHT_FOCUS_STATE_KEY = "night.focus"                 # best HFR tonight (written by adp_liveview_api)
NIGHT_ALIGN_STATE_KEY = "night.alignment"             # newest alignment result (written by adp_align)
WHEREAMI_SYNC_STATE_KEY = "whereami.sync"             # Sync Ekos record (written by adp_whereami)
POSITION_RESET_STATE_KEY = "mount.position_reset"     # Reset mount position record (adp_mount)
PREFLIGHT_FRESH_S = 6 * 3600.0                        # a preflight result is fresh for 6 h (3.1)

TRAVEL_LIMIT_DEG = 17.8
SIDEREAL_RATE_DEG_S = 15.041 / 3600.0          # 15.041 arcsec/s of sidereal motion
TRAVEL_WARN_MIN = 60.0
TRAVEL_LOW_MIN = 5.0
TRAVEL_JUMP_TOL_DEG = 0.25        # review 2026-11-18 F1: an HA change outside [-tol, sidereal x dt + tol]
                                  # with no press and no app move is a readback jump (Sync Ekos, Reset
                                  # mount position, a site change, an E4 power cycle, a clock step),
                                  # not platform motion: the travel re-bases and keeps the position
TRAVEL_REBASES_KEPT = 20          # rebase records kept in the travel record (newest last)
SUB_MB = 16.8                                  # one SV705C 1 s RAW16 sub (bench check V5)

HEAT_ALERT_C = 78.0
HEAT_REARM_C = 76.0
LOW_STORAGE_GB = 20.0
LOW_BUFFER_HOURS = 2.0
CLOCK_FLOOR = 1767225600                       # 2026-01-01T00:00:00Z, as dragon-settime enforces

STATUS_INTERVAL_S = 5.0
THROTTLE_INTERVAL_S = 10.0
STORAGE_INTERVAL_S = 30.0
# H12 (2026-11-15): a hung or vanished SSD blocks stat/statvfs/ismount for many seconds (the
# x-systemd.automount mount point waits its 10 s device timeout on every access). The free-space
# probe therefore runs on its own thread, one at a time; a caller waits at most these long for a
# probe it started, and a probe still running after STORAGE_STALE_S marks the values stale.
STORAGE_START_WAIT_S = 2.0
STORAGE_TICK_WAIT_S = 0.5
STORAGE_STALE_S = 5.0
SSD_STATE_WAIT_S = 1.0             # ssd_state(): a request waits at most this long for the disk
SSD_STATE_MAX_AGE_S = 5.0          # ssd_state(): a finished measurement this recent is reused
SSD_ABSENT_TRUST_S = 60.0          # ssd_state(): with no SSD every probe waits out the automount's
SSD_ABSENT_PROBE_S = 15.0          # 10 s device timeout; the last "absent" holds meanwhile

# PHD2 states (lower-cased) in which PHD2 is moving the mount. LostLock counts: PHD2 keeps looking
# for the star and resumes its pulses by itself. The one list for every refusal and stop hook.
PHD2_GUIDING_STATES = ("guiding", "calibrating", "lostlock")
CLOCK_INTERVAL_S = 15.0
SSE_KEEPALIVE_S = 15.0
SSE_REPLAY_EVENTS = 500
MAX_BODY_BYTES = 1 << 20
JOB_KEEP_DAYS = 14
MOTION_PROP = "TELESCOPE_MOTION_WE"
MOTION_READBACK_S = 1.0                        # wait for an actual MOTION update after an Off
MOTION_OP_WAIT_S = 3.0                         # close() waits this long for a hold/step to finish
INDI_RETRY_S = 2.0                             # IndiMonitor reconnect pause (repeats stay silent)
INDI_PING_INTERVAL_S = 10.0                    # IndiMonitor liveness: ask the server this often...
INDI_PING_TIMEOUT_S = 5.0                      # ...and require the pinged property back within this
INDI_PING_MISSES = 2                           # consecutive unanswered pings before "hung": one
                                               # miss is a slow driver (an OnStep serial handshake
                                               # in connectDevices/Reconnect), not a hung server
INDI_FIRST_DATA_S = 30.0                       # a new connection may stay silent this long (Ekos
                                               # starts indiserver before its drivers) before it
                                               # counts as "not answering"
MOUNT_STATE_GRACE_S = 15.0                     # a connected mount must report its tracking state
                                               # this long after the connection first saw it
DEFAULT_MOUNT_PORT = "/dev/onstep"             # the E4's udev symlink (99-astrodragonpi.rules)

MOUNT_DETAIL_NO_INDI = "INDI is not running: tap Start Ekos"
MOUNT_DETAIL_NO_DRIVER = "INDI has no mount driver loaded: tap Start Ekos"
MOUNT_DETAIL_DISCONNECTED = "mount driver is not connected: tap Reconnect mount"
MOUNT_DETAIL_HUNG = "INDI is not answering: tap Restart KStars"
MOUNT_DETAIL_DRIVER_HUNG = "the mount driver is not answering: tap Restart KStars"
MOUNT_DETAIL_NO_STATE = "the mount is connected but not reporting its state yet"

# USB controller death (H12, 2026-11-15: "xhci_hcd ... HC died; cleaning up"): every device left the
# bus at once and only a reboot brings them back. UsbMonitor counts /sys/bus/usb/devices.
USB_DEVICE_RE = re.compile(r"^\d+-\d+(?:\.\d+)*$")   # 1-1, 2-2.1 (usbN = root hub, N-0:1.0 = interface)
USB_DEAD_SAMPLES = 2                           # consecutive status ticks with 0 devices (~5-10 s)
USB_SEEN_STATE_KEY = "usb_seen_boot"           # boot id under which USB devices were last seen
USB_DEAD_DETAIL = "every USB device is gone (the Pi's USB controller stopped): reboot the Pi"
USB_DEAD_ALERT = ("Every USB device has dropped off the Pi: the cameras, the mount and the SSD are "
                  "gone. The Pi's USB controller has stopped and only a reboot brings it back "
                  "(Restart KStars cannot). Tap Shut down (pull the power if the Pi does not switch "
                  "off), check that the USB hub has its own power, then power on and start again.")
MOUNT_DETAIL_USB_DEAD = USB_DEAD_DETAIL
INDI_HUNG_USB_DEAD = ("INDI is not answering because every USB device is gone: reboot the Pi "
                      "(Restart KStars cannot fix this)")
USB_DEAD_RECONNECT = ("every USB device is gone (the Pi's USB controller stopped): Reconnect mount "
                      "cannot reach the E4; reboot the Pi")
USB_DEAD_RESTART = ("every USB device is gone (the Pi's USB controller stopped): Restart KStars "
                    "cannot bring the cameras and the mount back; reboot the Pi")

# The mount's own state, shared with adp_mount (which imports this module; never the reverse).
TRACK_STATE_PROP = "TELESCOPE_TRACK_STATE"
ONSTEP_STATUS_PROP = "OnStep Status"           # LX200 OnStep driver status (Text); ONSTEP_ERROR_ELEMENT
ONSTEP_ERROR_ELEMENT = "Error"                 # "None" when clean: e.g. "Under Pole Limit Exceeded"
TRACKING_LOST_SETTLE_S = 5.0                   # tracking must stay off this long (with no W/E press
                                               # running) before the tracking_lost alert: a driver
                                               # that blinks TRACK_ON during a press must not alert
TRACKING_LOST_LIMIT_WORD = "Limit"             # an OnStep limit error needs the platform rewound
TRACKING_LOST_STEP_LIMIT = ("Rewind the platform, tap Reset mount position on the Mount screen, "
                            "then tap Start Ekos (power-cycle the E4 only if that fails)")
TRACKING_LOST_STEP_OTHER = "Tap Start Ekos to turn tracking back on"


def onstep_error(values) -> str | None:
    """The mount's own error text from an ``OnStep Status`` values dict; None when clean.

    ``None`` for a missing property/element, an empty text or the driver's "None"."""
    text = str((values or {}).get(ONSTEP_ERROR_ELEMENT) or "").strip()
    return None if text in ("", "None") else text


def tracking_lost_message(error: str | None) -> str:
    """The ``tracking_lost`` alert text for the mount's error (None: "no reason given")."""
    step = (TRACKING_LOST_STEP_LIMIT if error and TRACKING_LOST_LIMIT_WORD in error
            else TRACKING_LOST_STEP_OTHER)
    return f"The mount stopped tracking: {error or 'no reason given'}. Stars will trail. {step}"

# Every request must name this server; a foreign Host is a DNS-rebinding / cross-site attempt.
DEFAULT_HOSTS = ("10.42.0.1", "127.0.0.1", "localhost",
                 "astrodragonpi", "astrodragonpi.local", "astroarch.local")
CSP_POLICY = ("default-src 'self'; img-src 'self' blob: data:; "
              "style-src 'self' 'unsafe-inline'; frame-ancestors 'none'")
SECURITY_HEADERS = (("X-Frame-Options", "DENY"),
                    ("Content-Security-Policy", CSP_POLICY),
                    ("X-Content-Type-Options", "nosniff"))

TERMINAL_STATES = frozenset({"succeeded", "failed", "refused", "cancelled"})
JOB_STATES = frozenset({"queued", "running", "waiting_input"}) | TERMINAL_STATES

_UNSET = object()          # "argument not supplied" sentinel (job state updates)

THROTTLE_CURRENT = {0: "under_voltage", 1: "frequency_capped", 2: "throttled", 3: "soft_temp_limit"}
THROTTLE_SINCE_BOOT = {16: "under_voltage_occurred", 17: "frequency_capped_occurred",
                       18: "throttled_occurred", 19: "soft_temp_limit_occurred"}


# --- small helpers ----------------------------------------------------------------------------------

def utc_iso(epoch: float | None = None) -> str:
    moment = time.time() if epoch is None else epoch
    return datetime.fromtimestamp(moment, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def parse_iso(text: str) -> float | None:
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None


def site_timezone() -> dict:
    """The Pi's own time zone, for stamps the app shows in the field.

    ``offset_s`` is the Pi's offset from UTC in seconds east right now; ``name`` is the zone
    abbreviation the Pi prints (``None`` when the platform has none). The app formats alert stamps
    and the status-strip clock in this zone, and falls back to the phone's own zone when the Pi
    cannot report one (``offset_s`` is ``None``).
    """
    try:
        now = time.localtime()
        offset = now.tm_gmtoff
    except (OSError, AttributeError, ValueError):
        return {"name": None, "offset_s": None}
    names = time.tzname or ()
    name = ""
    if names:
        name = names[1] if now.tm_isdst > 0 and len(names) > 1 else names[0]
    return {"name": name or None, "offset_s": int(offset)}


def boottime() -> float:
    """CLOCK_BOOTTIME seconds (Linux); a monotonic clock elsewhere (macOS test hosts)."""
    clock = getattr(time, "CLOCK_BOOTTIME", None)
    if clock is not None:
        try:
            return time.clock_gettime(clock)
        except OSError:
            pass
    return time.monotonic()


def _one_line(text: object) -> str:
    return " ".join(str(text).splitlines())


def _reject_json_constant(value: str):
    """``json.loads`` hook: NaN/Infinity/-Infinity are not JSON and never reach a handler."""
    raise ValueError(f"{value} is not valid JSON")


def _round(value, digits=2):
    return None if value is None else round(float(value), digits)


def lst_hours(values) -> float | None:
    """The local sidereal time in hours from an INDI ``TIME_LST`` property's values.

    The OnStep/LX200 driver publishes ``LST`` (decimal hours); ``HH:MM:SS`` is accepted too, so a
    driver that formats it like ``TIME_UTC`` works as well. None when absent or out of range."""
    if not isinstance(values, dict):
        return None
    raw = None
    for key in ("LST", "LST_H", "LST_HOURS", "LST_HRS"):
        if values.get(key) is not None:
            raw = values[key]
            break
    if raw is None:
        return None
    text = str(raw).strip()
    match = re.match(r"^(\d{1,2}):(\d{2})(?::(\d{2}(?:\.\d+)?))?$", text)
    if match:
        hours = (int(match.group(1)) + int(match.group(2)) / 60.0
                 + (float(match.group(3)) if match.group(3) else 0.0) / 3600.0)
    else:
        try:
            hours = float(text)
        except ValueError:
            return None
    if not 0.0 <= hours < 24.0:
        return None
    return hours


def lst_from_clock(epoch: float, lon_east_deg: float) -> float:
    """Local sidereal time in hours from a UTC epoch and an east-positive longitude.

    The standard GMST formula (Meeus, *Astronomical Algorithms* 12.4; IAU 1982), which is good to
    well under a second over the years this rig is used -- plenty for a mount hour angle (spec
    night-start 3.2). ``epoch`` is a ``time.time()`` value. Used when the mount driver publishes no
    ``TIME_LST`` (measured on the E4's ``indi_lx200_OnStep``, 2026-11-18) and by the mount
    position reset."""
    days = float(epoch) / 86400.0 + 2440587.5 - 2451545.0     # days from J2000.0 (UT)
    centuries = days / 36525.0
    gmst_deg = (280.46061837 + 360.98564736629 * days + 0.000387933 * centuries ** 2
                - centuries ** 3 / 38710000.0)
    return ((gmst_deg + float(lon_east_deg)) % 360.0) / 15.0


def last_json_object(text: str) -> dict | None:
    """The last JSON object in tool output (``dragon-preflight --json`` prints one line)."""
    text = (text or "").strip()
    if not text:
        return None
    try:
        value = json.loads(text)
        if isinstance(value, dict):
            return value
    except ValueError:
        pass
    for line in reversed(text.splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict):
            return value
    return None


def last_line(text: str) -> str:
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    return lines[-1] if lines else ""


def _write_json_atomic(path: Path, obj) -> None:
    """Replace ``path`` through a temp file of its own (``.<name>.*.tmp``, mode 0600), so two
    writers can never share or steal one."""
    data = json.dumps(obj, indent=1, sort_keys=True, default=str) + "\n"
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _tidy_temp_files(path: Path) -> None:
    """Remove temp files a power cut left beside ``path`` (only at start-up, before any writer)."""
    try:
        for tmp in path.parent.glob(f".{path.name}*.tmp"):
            tmp.unlink(missing_ok=True)
    except OSError as exc:
        LOG.warning("cannot remove a leftover temp file of %s: %s", path, _one_line(exc))


def _append_ndjson(path: Path, record: dict) -> None:
    line = json.dumps(record, separators=(",", ":"), default=str) + "\n"
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(line)


# --- configuration ----------------------------------------------------------------------------------

@dataclass
class Config:
    """Runtime configuration. ``Config.from_env(environ)`` builds the deployed defaults."""

    state_dir: Path = DEFAULT_STATE_DIR
    static_dir: Path | None = None
    bin_dir: Path = DEFAULT_BIN_DIR
    indi_host: str = "localhost"
    indi_port: int = 7624
    mount_device: str = "LX200 OnStep"
    camera_device: str = "SVBONY CCD SV705C"
    # The mount controller's device path, checked with os.path.exists only (never opened) to tell
    # "the E4 is not on USB" apart from other reconnect failures. None: no such check.
    mount_port: str | None = DEFAULT_MOUNT_PORT
    binds: tuple[str, ...] = ("10.42.0.1", "127.0.0.1")
    port: int = 80
    hosts: tuple[str, ...] = DEFAULT_HOSTS
    sudo_prefix: tuple[str, ...] = ("sudo", "-n")
    field_state_dir: Path = DEFAULT_FIELD_STATE
    ssd_root: Path = DEFAULT_SSD_ROOT
    ssd_override: bool = False
    buffer_root: Path = DEFAULT_BUFFER_ROOT
    thermal_path: Path = DEFAULT_THERMAL
    throttled_path: Path = DEFAULT_THROTTLED
    vcgencmd: str | None = "vcgencmd"
    chronyc: str | None = "chronyc"
    boot_id: str | None = None
    rtc_dev: Path = DEFAULT_RTC_DEV
    rtc_since: Path = DEFAULT_RTC_SINCE
    usb_sysfs: Path = DEFAULT_USB_SYSFS
    job_cancel_grace_s: float = 10.0
    job_kill_after_s: float = 20.0
    job_keep_days: int = JOB_KEEP_DAYS
    feature_modules: tuple[str, ...] = FEATURE_MODULES
    bind_retry_s: float = 5.0
    status_interval_s: float = STATUS_INTERVAL_S
    throttle_interval_s: float = THROTTLE_INTERVAL_S
    storage_interval_s: float = STORAGE_INTERVAL_S
    clock_interval_s: float = CLOCK_INTERVAL_S
    sse_keepalive_s: float = SSE_KEEPALIVE_S
    heat_alert_c: float = HEAT_ALERT_C
    heat_rearm_c: float = HEAT_REARM_C
    low_storage_gb: float = LOW_STORAGE_GB
    low_buffer_hours: float = LOW_BUFFER_HOURS

    def bind_targets(self) -> list[tuple[str, int]]:
        """``binds`` entries as (host, port); an entry may carry its own ``:port`` (tests)."""
        targets = []
        for entry in self.binds:
            host, separator, port = str(entry).rpartition(":")
            if separator and port.isdigit():
                targets.append((host, int(port)))
            else:
                targets.append((str(entry), int(self.port)))
        return targets

    @classmethod
    def from_env(cls, environ=None, **overrides) -> "Config":
        """Build from the process environment (``environ={}`` for the bare defaults).

        Test/deployment overrides: ``ADP_APP_STATE``, ``ADP_APP_STATIC``, ``ADP_BIN_DIR``,
        ``ADP_INDI_HOST``, ``ADP_INDI_PORT``, ``ADP_APP_BIND``, ``ADP_APP_PORT``,
        ``ADP_APP_HOSTS``, ``ADP_SUDO``, ``ADP_FIELD_STATE``, ``ADP_SSD_ROOT``, ``ADP_BUFFER``,
        ``ADP_THERMAL``, ``ADP_THROTTLED``, ``ADP_VCGENCMD``, ``ADP_CHRONYC``, ``ADP_BOOT_ID``,
        ``ADP_JOB_CANCEL_GRACE``, ``ADP_JOB_KILL_AFTER``, ``ADP_APP_FEATURES``,
        ``ADP_STATUS_INTERVAL``, ``ADP_BIND_RETRY``, ``ADP_MOUNT_PORT``, ``ADP_USB_SYSFS`` (the
        directory UsbMonitor counts, default ``/sys/bus/usb/devices``). ``ADP_SSD_ROOT`` is
        treated as a mounted SSD (test override). ``ADP_MOUNT_PORT`` is the mount controller's
        device path (default ``/dev/onstep``; set it to an empty string to skip the "is the E4 on
        USB" check of the mount reconnect, for simulators and tests). A ``binds`` entry may be ``host`` or ``host:port``. ``ADP_APP_HOSTS`` is
        the comma-separated Host allowlist (default ``DEFAULT_HOSTS``).
        """
        env = dict(os.environ if environ is None else environ)

        def path(name: str, default) -> Path:
            value = env.get(name)
            return Path(value) if value else Path(default)

        def number(name: str, default: float) -> float:
            value = env.get(name)
            try:
                return float(value) if value else default
            except ValueError:
                return default

        features = env.get("ADP_APP_FEATURES")
        if features is None:
            feature_modules = FEATURE_MODULES
        else:
            feature_modules = tuple(item.strip() for item in features.split(",") if item.strip())
        sudo = env.get("ADP_SUDO", "sudo -n")
        binds = tuple(item.strip() for item in env.get("ADP_APP_BIND", "10.42.0.1,127.0.0.1").split(",")
                      if item.strip()) or ("127.0.0.1",)
        hosts = tuple(item.strip().lower() for item in
                      env.get("ADP_APP_HOSTS", ",".join(DEFAULT_HOSTS)).split(",") if item.strip())
        config = cls(
            state_dir=path("ADP_APP_STATE", DEFAULT_STATE_DIR),
            static_dir=Path(env["ADP_APP_STATIC"]) if env.get("ADP_APP_STATIC") else None,
            bin_dir=path("ADP_BIN_DIR", DEFAULT_BIN_DIR),
            indi_host=env.get("ADP_INDI_HOST") or "localhost",
            indi_port=int(env.get("ADP_INDI_PORT") or 7624),
            mount_port=(env.get("ADP_MOUNT_PORT", DEFAULT_MOUNT_PORT) or None),
            binds=binds,
            port=int(env.get("ADP_APP_PORT") or 80),
            hosts=hosts or DEFAULT_HOSTS,
            sudo_prefix=tuple(shlex.split(sudo)) if sudo.strip() else (),
            field_state_dir=path("ADP_FIELD_STATE", DEFAULT_FIELD_STATE),
            ssd_root=path("ADP_SSD_ROOT", DEFAULT_SSD_ROOT),
            ssd_override=bool(env.get("ADP_SSD_ROOT")),
            buffer_root=path("ADP_BUFFER", DEFAULT_BUFFER_ROOT),
            thermal_path=path("ADP_THERMAL", DEFAULT_THERMAL),
            throttled_path=path("ADP_THROTTLED", DEFAULT_THROTTLED),
            vcgencmd=(env.get("ADP_VCGENCMD", "vcgencmd") or None),
            chronyc=(env.get("ADP_CHRONYC", "chronyc") or None),
            boot_id=env.get("ADP_BOOT_ID") or None,
            usb_sysfs=path("ADP_USB_SYSFS", DEFAULT_USB_SYSFS),
            job_cancel_grace_s=number("ADP_JOB_CANCEL_GRACE", 10.0),
            job_kill_after_s=number("ADP_JOB_KILL_AFTER", 20.0),
            feature_modules=feature_modules,
            bind_retry_s=number("ADP_BIND_RETRY", 5.0),
            status_interval_s=number("ADP_STATUS_INTERVAL", STATUS_INTERVAL_S),
        )
        return replace(config, **overrides) if overrides else config


# --- errors, responses, requests --------------------------------------------------------------------

class ApiError(Exception):
    """An API error in the section 5.1 envelope."""

    def __init__(self, status: int, code: str, message: str, exit_code=None, detail=None):
        super().__init__(message)
        self.status = int(status)
        self.code = code
        self.message = message
        self.exit_code = exit_code
        self.detail = detail if detail is not None else {}

    def payload(self) -> dict:
        return {"error": {"code": self.code, "message": self.message,
                          "exit_code": self.exit_code, "detail": self.detail}}


@dataclass
class Response:
    """A non-JSON handler result."""

    status: int
    body: bytes
    content_type: str = "application/octet-stream"
    headers: dict = field(default_factory=dict)


@dataclass
class SseStream:
    """Handler result that streams events on /api/events."""

    subscription: "Subscription"


class Request:
    """One API request. Attributes are the documented plugin surface."""

    __slots__ = ("method", "path", "params", "query", "json", "headers", "client", "body")

    def __init__(self, method, path, params, query, payload, headers, client, body=b""):
        self.method = method
        self.path = path
        self.params = params
        self.query = query
        self.json = payload
        self.headers = headers
        self.client = client
        self.body = body


@dataclass
class Route:
    method: str
    pattern: str
    regex: re.Pattern
    handler: object
    gate: bool
    lock: str | None


def _compile_pattern(pattern: str) -> re.Pattern:
    parts = re.split(r"(\{[A-Za-z_][A-Za-z0-9_]*\})", pattern)
    compiled = []
    for part in parts:
        if part.startswith("{") and part.endswith("}") and len(part) > 2:
            compiled.append(f"(?P<{part[1:-1]}>[^/]+)")
        else:
            compiled.append(re.escape(part))
    return re.compile("^" + "".join(compiled) + "$")


# --- state ------------------------------------------------------------------------------------------

class Paths:
    """The app's own state directory (never capture or validation data)."""

    def __init__(self, root: Path):
        self.root = Path(root)
        self.jobs = self.root / "jobs"
        self.state_file = self.root / "state.json"
        self.alerts_file = self.root / "alerts.ndjson"

    def ensure(self) -> None:
        self.jobs.mkdir(parents=True, exist_ok=True)
        self.root.mkdir(parents=True, exist_ok=True)


class StateStore:
    """state.json with a lock and atomic writes."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.RLock()
        self._data: dict = {}
        self._load()

    def _load(self) -> None:
        _tidy_temp_files(self.path)
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        self._data = data if isinstance(data, dict) else {}

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        _write_json_atomic(self.path, self._data)

    def get(self, key: str, default=None):
        with self._lock:
            return copy.deepcopy(self._data.get(key, default))

    def set(self, key: str, value) -> None:
        with self._lock:
            self._data[key] = value
            self._save()

    def update(self, mapping: dict) -> None:
        with self._lock:
            self._data.update(mapping)
            self._save()

    def delete(self, key: str) -> None:
        with self._lock:
            if key in self._data:
                del self._data[key]
                self._save()

    def read(self) -> dict:
        with self._lock:
            return copy.deepcopy(self._data)


# --- locks ------------------------------------------------------------------------------------------

LOCK_CODES = {"camera": "camera_busy", "motion": "motion_busy", "solver": "solver_busy"}
LOCK_WORDS = {"camera": "camera busy: {holder}", "motion": "platform moving",
              "solver": "a batch solve is running"}


class LockManager:
    """The three named locks of section 4.4."""

    def __init__(self):
        self._lock = threading.RLock()
        self._held: dict[str, str] = {}

    def acquire(self, name: str, holder: str) -> bool:
        if name not in LOCK_WORDS:
            raise ValueError(f"unknown lock {name!r}")
        with self._lock:
            if name in self._held:
                return False
            self._held[name] = str(holder)
            return True

    def release(self, name: str, holder=None) -> None:
        if name not in LOCK_WORDS:
            raise ValueError(f"unknown lock {name!r}")
        with self._lock:
            current = self._held.get(name)
            if current is None:
                return
            if holder is None or current == str(holder):
                del self._held[name]

    def holder(self, name: str) -> str | None:
        with self._lock:
            return self._held.get(name)

    def snapshot(self) -> dict:
        with self._lock:
            return {name: self._held.get(name) for name in LOCK_WORDS}

    def busy(self) -> dict:
        return {name: holder for name, holder in self.snapshot().items() if holder}

    @contextmanager
    def hold(self, name: str, holder: str):
        if not self.acquire(name, holder):
            current = self.holder(name) or "another action"
            raise ApiError(409, LOCK_CODES[name], LOCK_WORDS[name].format(holder=current))
        try:
            yield
        finally:
            self.release(name, holder)


# --- clock ------------------------------------------------------------------------------------------

class ClockChecker:
    """Mirror of dragon-preflight's check_clock: chrony, DS3231, manual sync marker, else FAIL."""

    def __init__(self, config: Config):
        self.config = config
        self._lock = threading.Lock()

    def boot_id(self) -> str:
        if self.config.boot_id:
            return self.config.boot_id
        try:
            return Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()
        except OSError:
            return ""

    def sample(self) -> dict:
        with self._lock:
            return self._sample()

    def _chronyd_active(self) -> bool:
        """False when the chronyd unit is not active; True when it cannot be told.

        The INDI GPSD driver disables NTP on every connect before loading its saved config
        (measured 2026-11-17), which leaves a correct-but-undisciplined clock: the DS3231 detail
        must say so instead of a quiet "GPS/NTP not synchronized yet".
        """
        try:
            proc = subprocess.run(["systemctl", "is-active", "--quiet", "chronyd"], timeout=3)
            return proc.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return True                  # cannot tell: never turn a working clock into a warning

    def _sample(self) -> dict:
        chronyc = self.config.chronyc
        if chronyc:
            try:
                proc = subprocess.run([chronyc, "-n", "tracking"], capture_output=True, text=True,
                                      timeout=3)
                tracking = proc.stdout or ""
                if re.search(r"^Leap status\s*:\s*Normal\s*$", tracking, re.MULTILINE):
                    refid = re.search(r"^Reference ID\s*:\s*(.+)$", tracking, re.MULTILINE)
                    detail = "synchronized, " + (refid.group(1).strip() if refid else "chrony")
                    return {"ok": True, "detail": detail}
            except (OSError, subprocess.TimeoutExpired):
                pass
        field_state = Path(self.config.field_state_dir)
        rtc_dev = Path(self.config.rtc_dev)
        if rtc_dev.exists() and (field_state / "rtc_written").exists():
            try:
                since = int(Path(self.config.rtc_since).read_text(encoding="ascii").strip())
                if abs(since - int(time.time())) <= 2:
                    detail = "from DS3231; GPS/NTP not synchronized yet"
                    if not self._chronyd_active():
                        detail = ("from DS3231, but chrony is off: sudo timedatectl set-ntp true")
                    return {"ok": True, "detail": detail}
            except (OSError, ValueError):
                pass
        marker = field_state / "timesync"
        try:
            fields = {}
            for line in marker.read_text(encoding="utf-8").splitlines():
                key, sep, value = line.partition("=")
                if sep:
                    fields[key.strip()] = value.strip()
        except OSError:
            fields = {}
        boot = self.boot_id()
        if boot and fields.get("boot_id") == boot:
            try:
                synced_epoch = int(fields.get("epoch", ""))
            except ValueError:
                synced_epoch = 0
            now = int(time.time())
            if synced_epoch and now >= synced_epoch and now >= CLOCK_FLOOR:
                return {"ok": True, "detail": f"manual sync at {fields.get('set_at', 'unknown')}"}
            return {"ok": False,
                    "detail": f"clock reads {utc_iso()}, behind the manual sync at "
                              f"{fields.get('set_at', 'unknown')}: run time sync again"}
        return {"ok": False,
                "detail": "run time sync (iPhone Shortcut or mac/dragon-timesync.sh)"}


# --- CPU / storage samplers -------------------------------------------------------------------------

def decode_throttled(value: int) -> list[str]:
    flags = []
    for bit, name in THROTTLE_CURRENT.items():
        if value & (1 << bit):
            flags.append(name)
    for bit, name in THROTTLE_SINCE_BOOT.items():
        if value & (1 << bit):
            flags.append(name)
    for bit in range(32):
        if value & (1 << bit) and bit not in THROTTLE_CURRENT and bit not in THROTTLE_SINCE_BOOT:
            flags.append(f"bit_{bit}")
    return flags


class CpuSampler:
    """CPU temperature and throttled flags, cached (temperature 5 s, flags 10 s)."""

    def __init__(self, config: Config):
        self.config = config
        self._lock = threading.RLock()
        self._temp: float | None = None
        self._throttled: int | None = None
        self._flags: list[str] = []
        self._temp_at = 0.0
        self._throttle_at = 0.0

    def _read_temp(self) -> float | None:
        try:
            return round(int(Path(self.config.thermal_path).read_text(encoding="ascii").strip()) / 1000.0, 1)
        except (OSError, ValueError):
            return None

    def _read_throttled(self) -> int | None:
        try:
            text = Path(self.config.throttled_path).read_text(encoding="ascii").strip()
            return int(text, 0)
        except (OSError, ValueError):
            pass
        if not self.config.vcgencmd:
            return None
        try:
            proc = subprocess.run([self.config.vcgencmd, "get_throttled"], capture_output=True,
                                  text=True, timeout=2)
        except (OSError, subprocess.TimeoutExpired):
            return None
        match = re.search(r"throttled=(0x[0-9a-fA-F]+|\d+)", proc.stdout or "")
        if not match:
            return None
        try:
            return int(match.group(1), 0)
        except ValueError:
            return None

    def sample(self, force: bool = False) -> None:
        now = time.monotonic()
        with self._lock:
            read_temp = force or now - self._temp_at >= 5.0
            read_flags = force or now - self._throttle_at >= self.config.throttle_interval_s
            if read_temp:
                self._temp_at = now
            if read_flags:
                self._throttle_at = now
        temperature = self._read_temp() if read_temp else None
        throttled = self._read_throttled() if read_flags else None
        with self._lock:
            if read_temp:
                self._temp = temperature
            if throttled is not None:
                self._throttled = throttled
                self._flags = decode_throttled(throttled)

    def status(self) -> dict:
        with self._lock:
            return {"temp_c": self._temp,
                    "throttled_hex": (f"0x{self._throttled:x}" if self._throttled is not None else None),
                    "flags": list(self._flags)}


def count_frames(root: Path, limit: int = 200_000) -> int:
    """Count AstroDMx frames under the buffer (read-only walk; bounded)."""
    total = 0
    stack = [Path(root)]
    while stack and total < limit:
        current = stack.pop()
        try:
            entries = os.scandir(current)
        except OSError:
            continue
        with entries:
            for entry in entries:
                if total >= limit:
                    break
                try:
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(Path(entry.path))
                    elif entry.name.lower().endswith((".fits", ".fit")):
                        total += 1
                except OSError:
                    continue
    return total


class BackgroundProbe:
    """Run a probe that may block (a hung disk) off the caller's thread, one run at a time.

    ``refresh(max_age_s, wait_s, force)`` starts a run on a daemon thread when the last finished
    run is older than ``max_age_s`` (or ``force``) and none is running, then waits at most
    ``wait_s`` for a run it started itself -- never for one somebody else started. A run that
    never returns (a process stuck in uninterruptible disk sleep) therefore costs one thread and
    at most one ``wait_s`` for one caller; every later caller gets the last value at once.
    ``snapshot()`` returns ``(value, age_s, running_s)``: the last finished value, seconds since
    it finished (None before the first), and seconds the current run has been going (None when
    idle). An exception in ``fn`` is logged and keeps the previous value.
    """

    def __init__(self, name: str, fn, initial=None):
        self.name = name
        self._fn = fn
        self._lock = threading.Lock()
        self._value = initial
        self._done_at: float | None = None
        self._running_since: float | None = None
        self._event: threading.Event | None = None

    def refresh(self, *, max_age_s: float = 0.0, wait_s: float = 0.0, force: bool = False) -> bool:
        """Start a run if due; True when a value finished within the wait (or none was due)."""
        with self._lock:
            now = time.monotonic()
            due = force or self._done_at is None or now - self._done_at >= max_age_s
            if not due:
                return True
            if self._running_since is not None:
                return False
            self._running_since = now
            event = self._event = threading.Event()
        thread = threading.Thread(target=self._run, args=(event,), name=f"probe-{self.name}",
                                  daemon=True)
        thread.start()
        if wait_s > 0:
            return event.wait(wait_s)
        return False

    def _run(self, event: threading.Event) -> None:
        try:
            value = self._fn()
            failed = False
        except Exception as exc:
            LOG.error("%s probe failed: %s", self.name, _one_line(exc))
            value, failed = None, True
        with self._lock:
            if not failed:
                self._value = value
            self._done_at = time.monotonic()
            self._running_since = None
            if self._event is event:
                self._event = None
        event.set()

    def snapshot(self):
        with self._lock:
            now = time.monotonic()
            age = None if self._done_at is None else now - self._done_at
            running = None if self._running_since is None else now - self._running_since
            return self._value, age, running


class StorageSampler:
    """Free space and buffer hours, refreshed every 30 s (statvfs; no shelling out).

    The measurement touches the SSD (``is_dir``/``ismount``/``statvfs`` on ``/Volumes/DragonSSD``,
    an x-systemd.automount point), which blocks for as long as the disk hangs (H12, 2026-11-15:
    ``/api/status`` stalled for about six minutes). It therefore runs in a ``BackgroundProbe``:
    ``status()`` never touches the disk, and ``stale`` is true while a measurement has been
    running ``STORAGE_STALE_S`` or more (the values are the last finished ones, ``age_s`` old)."""

    def __init__(self, config: Config):
        self.config = config
        self._probe = BackgroundProbe("storage", self._measure,
                                      initial={"root": str(config.ssd_root), "free_gb": None,
                                               "buffer_files": None, "buffer_hours": None})

    def _free_gb(self, path: Path) -> float | None:
        """Free space in GiB (``df -BG``'s unit, which ``dragon-preflight`` prints as "GB")."""
        try:
            stat = os.statvfs(path)
            return round(stat.f_bavail * stat.f_frsize / 1024 ** 3, 1)
        except OSError:
            return None

    def _ssd_mounted(self) -> bool:
        root = Path(self.config.ssd_root)
        if self.config.ssd_override:
            return root.is_dir()
        try:
            return root.is_dir() and os.path.ismount(root)
        except OSError:
            return False

    def _measure(self) -> dict:
        """One measurement (may block on a hung SSD: only ever called on the probe thread)."""
        ssd_mounted = self._ssd_mounted()
        ssd_tree = ssd_mounted and (Path(self.config.ssd_root) / "Astrophotography").is_dir()
        root = Path(self.config.ssd_root) if ssd_mounted else Path(self.config.buffer_root)
        free_gb = self._free_gb(root)
        buffer_free = self._free_gb(Path(self.config.buffer_root))
        buffer_hours = (round(buffer_free * 1024.0 / SUB_MB / 60.0, 1)
                        if buffer_free is not None else None)
        buffer_files = count_frames(Path(self.config.buffer_root))
        return {"root": str(root), "free_gb": free_gb,
                "buffer_files": buffer_files, "buffer_hours": buffer_hours,
                "_ssd": "ok" if ssd_tree else ("no_tree" if ssd_mounted else "absent")}

    def ssd_state(self, wait_s: float = SSD_STATE_WAIT_S) -> str:
        """``"ok"``, ``"no_tree"`` (mounted, no ``Astrophotography`` folder), ``"absent"`` or
        ``"stale"`` (the disk is not answering, or nothing has been measured yet).

        For request threads and pollers: the disk is only ever touched on the probe thread, and
        this waits at most ``wait_s`` for it. ``"stale"`` means: do not touch the SSD (H12).
        An unplugged SSD is ``"absent"``, not ``"stale"``: its probe is slow every time (the
        automount's device timeout), so a recent finished "absent" answers while the next one runs."""
        max_age = min(SSD_STATE_MAX_AGE_S, float(self.config.storage_interval_s))
        started = time.monotonic()
        finished = self._probe.refresh(max_age_s=max_age, wait_s=wait_s)
        while not finished:              # a run somebody else started: the same bounded wait
            if self._probe.snapshot()[2] is None:
                break
            if time.monotonic() - started >= wait_s:
                value, age, running = self._probe.snapshot()
                if ((value or {}).get("_ssd") == "absent" and age is not None
                        and age <= SSD_ABSENT_TRUST_S and (running or 0.0) <= SSD_ABSENT_PROBE_S):
                    return "absent"
                return "stale"
            time.sleep(0.02)
        value, age, _running = self._probe.snapshot()
        if age is None:
            return "stale"
        return str((value or {}).get("_ssd") or "stale")

    def sample(self, force: bool = False, wait_s: float = 0.0) -> dict:
        """Start a measurement when one is due (never two at once); wait at most ``wait_s``."""
        self._probe.refresh(max_age_s=self.config.storage_interval_s, wait_s=wait_s, force=force)
        return self.status()

    def status(self) -> dict:
        value, age, running = self._probe.snapshot()
        out = {key: item for key, item in (value or {}).items() if not key.startswith("_")}
        out["stale"] = running is not None and running >= STORAGE_STALE_S
        out["age_s"] = None if age is None else round(age, 1)
        return out


class UsbMonitor:
    """Counts the USB devices the kernel shows and recognises a dead USB controller (H12).

    ``sample()`` lists ``config.usb_sysfs`` (``/sys/bus/usb/devices``, ``ADP_USB_SYSFS``; an
    in-memory sysfs listing, no subprocess, no device I/O): ``usbN`` entries are root hubs,
    ``N-P[.P...]`` entries are devices (hubs included), ``N-P:C.I`` interfaces are ignored.

    ``dead`` means: at least one root hub, no device at all, on ``USB_DEAD_SAMPLES`` consecutive
    samples, AND devices were seen earlier this boot (in this run, or by an earlier run of the app
    under the same boot id, remembered in ``state.json`` as ``USB_SEEN_STATE_KEY``). The last
    condition keeps a Pi that never had anything on USB quiet; in practice a healthy Pi 4 never
    shows zero devices anyway, because the VL805's own USB 2 hub (``1-1``, 2109:3431) is always
    there [INFERENCE: standard Pi 4 enumeration, not checked on this Pi], while the 2026-11-15 crash
    left only the two root hubs. Entering the state raises ONE error-level ``usb_dead`` alert
    (``USB_DEAD_ALERT``); any device showing up again ends it (and re-arms the alert). An
    unreadable directory (macOS test hosts) is "unknown": ``devices`` null, never dead.
    """

    def __init__(self, config: Config, state: "StateStore", *, boot_id=None, alert=None):
        self.config = config
        self.state = state
        self._boot_id = boot_id
        self._alert = alert
        self._lock = threading.Lock()
        self._devices: int | None = None
        self._root_hubs: int | None = None
        self._zero = 0
        self._seen = False
        self._dead = False
        self._since: str | None = None

    def _scan(self) -> tuple[int | None, int | None]:
        try:
            names = os.listdir(self.config.usb_sysfs)
        except OSError:
            return None, None
        hubs = sum(1 for name in names if name.startswith("usb"))
        devices = sum(1 for name in names if USB_DEVICE_RE.match(name))
        return devices, hubs

    def _boot(self) -> str | None:
        try:
            return self._boot_id() if callable(self._boot_id) else self._boot_id
        except Exception:
            return None

    def _seen_this_boot(self) -> bool:
        if self._seen:
            return True
        boot = self._boot()
        return bool(boot) and self.state.get(USB_SEEN_STATE_KEY) == boot

    def sample(self) -> dict:
        devices, hubs = self._scan()
        remember = raise_alert = cleared = False
        with self._lock:
            self._devices, self._root_hubs = devices, hubs
            if devices:
                self._zero = 0
                if not self._seen:
                    self._seen = remember = True
                if self._dead:
                    self._dead, self._since, cleared = False, None, True
            elif devices == 0 and hubs:
                self._zero += 1
                if (not self._dead and self._zero >= USB_DEAD_SAMPLES
                        and self._seen_this_boot()):
                    self._dead, self._since, raise_alert = True, utc_iso(), True
            else:
                self._zero = 0                     # unknown: never "dead" on a guess
                if self._dead:
                    self._dead, self._since, cleared = False, None, True
        if remember:
            boot = self._boot()
            if boot and self.state.get(USB_SEEN_STATE_KEY) != boot:
                try:
                    self.state.set(USB_SEEN_STATE_KEY, boot)
                except Exception as exc:
                    LOG.warning("cannot remember the USB devices of this boot: %s", _one_line(exc))
        if raise_alert:
            LOG.error("USB: no device left besides %s root hub(s): the USB controller stopped", hubs)
            if self._alert is not None:
                try:
                    self._alert("usb_dead", USB_DEAD_ALERT, "error")
                except Exception as exc:
                    LOG.error("usb_dead alert failed: %s", _one_line(exc))
        elif cleared:
            LOG.info("USB: %s device(s) back; the usb_dead state is over", devices)
        return self.status()

    def dead(self) -> bool:
        with self._lock:
            return self._dead

    def status(self) -> dict:
        with self._lock:
            return {"devices": self._devices, "root_hubs": self._root_hubs, "dead": self._dead,
                    "since": self._since, "detail": USB_DEAD_DETAIL if self._dead else None}


# --- travel -----------------------------------------------------------------------------------------

def current_boot_id() -> str | None:
    """The running kernel's boot id; None where there is no such file (macOS test hosts)."""
    try:
        return Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip() or None
    except OSError:
        return None


class Travel:
    """The 71 min travel estimate (CLOCK_BOOTTIME based; labelled an estimate).

    Only ``reset()`` starts the estimate. The reset record carries the boot id it was made under:
    CLOCK_BOOTTIME restarts at every boot, so after a reboot the position is unknown
    (``reset_at``/``left_min`` null, ``reason`` set) until the platform is reset at START again.
    Warn flags are cleared then too. Before any reset the position is unknown as well, and
    ``add_move`` is ignored: a nudge must not silently start the timer.
    """

    def __init__(self, state: StateStore, clock=boottime, on_change=None, boot_id=current_boot_id,
                 activity=None, stop=None, ha=None, ha_source=None, moving=None):
        self.state = state
        self.clock = clock
        self.on_change = on_change
        self.boot_id = boot_id
        # activity() -> True while a sequence/guiding is running; stop() -> the registered hooks'
        # [{"name", "stopped", "detail"}] results. Both are optional: a bare Travel (unit tests)
        # never opens a prompt and never calls a hook. ha() -> the mount's current hour angle in
        # hours (LST - RA; None while the mount is unreachable or no LST/coordinates are readable):
        # with it, travel is read from the platform's motion instead of the clock (3.2).
        # ha_source() -> "driver"/"computed" (which LST the last ha() read used) or None.
        self.activity = activity
        self.stop = stop
        self.ha = ha
        self.ha_source = ha_source
        # moving() -> True while a W/E press is On (the platform really moves faster than
        # sidereal then). The HA basis guard (F1) keeps its last sample in memory --
        # {"key", "raw", "t"} -- and a pending re-base {"key", "ha", "info"} until the next
        # check_alerts tick writes it to the record (no disk write on the status request path).
        self.moving = moving
        self._sample: dict | None = None
        self._base: dict | None = None
        self._lock = threading.RLock()

    def _record(self) -> dict:
        record = self.state.get(TRAVEL_STATE_KEY)
        return record if isinstance(record, dict) else {}

    def _boot(self) -> str | None:
        try:
            value = self.boot_id() if callable(self.boot_id) else self.boot_id
        except Exception:
            return None
        return str(value) if value else None

    def _stale(self, record: dict) -> bool:
        """The record was made on a previous boot (its CLOCK_BOOTTIME origin is gone)."""
        return record.get("boot_id") != self._boot()

    def reset(self) -> dict:
        with self._lock:
            return self._reset()

    def _reset(self) -> dict:
        now = self.clock()
        record = {"reset_boottime_s": now, "reset_at": utc_iso(), "boot_id": self._boot(),
                  "moves_deg": 0.0, "warned_60": False, "warned_5": False,
                  "ha_at_reset": self._ha()}
        self.state.set(TRAVEL_STATE_KEY, record)
        self._sample = None
        self._base = None
        self._changed()
        return self.status()

    def add_move(self, deg: float, source: str = "") -> dict:
        with self._lock:
            return self._add_move(deg, source)

    def _add_move(self, deg: float, source: str) -> dict:
        record = self._record()
        if not record or self._stale(record):
            # Never reset (position unknown) or CLOCK_BOOTTIME restarted: a move cannot be placed,
            # and it must not start the timer -- only "Platform is at START" does that.
            LOG.warning("travel: ignoring the %.3f deg move from %s until the platform is reset at START",
                        float(deg), _one_line(source) or "unknown")
            return self._status()
        try:
            record["moves_deg"] = float(record.get("moves_deg") or 0.0) + float(deg)
        except (TypeError, ValueError):
            record["moves_deg"] = float(deg)
        record["last_move"] = {"deg": round(float(deg), 4), "source": str(source),
                               "at": utc_iso(), "mono_s": round(self.clock(), 3)}
        self.state.set(TRAVEL_STATE_KEY, record)
        self._changed()
        return self.status()

    def status(self) -> dict:
        with self._lock:
            return self._status()

    def _status(self) -> dict:
        record = self._record()
        if not record:
            # never reset: the platform position is unknown until the user sets it at START
            return {"reset_at": None, "elapsed_min": None, "left_min": None,
                    "position_deg": None, "estimate": True, "basis": None, "lst_source": None,
                    "reason": "not reset yet: set the platform at START",
                    "prompt": None, "auto_stopped_at": None, "auto_stopped": []}
        if self._stale(record):
            return {"reset_at": None, "elapsed_min": None, "left_min": None,
                    "position_deg": None, "estimate": True, "basis": None, "lst_source": None,
                    "reason": "the Pi rebooted since the last reset; set the platform at START",
                    "prompt": None, "auto_stopped_at": None, "auto_stopped": []}
        start = record.get("reset_boottime_s")
        try:
            start = float(start)
        except (TypeError, ValueError):
            start = self.clock()
        elapsed_s = max(0.0, self.clock() - start)
        try:
            moves = float(record.get("moves_deg") or 0.0)
        except (TypeError, ValueError):
            moves = 0.0
        # Basis (3.2): with the mount's hour angle readable, travel IS the platform's motion --
        # HA now minus HA at the reset (tracking off uses none, nudges are counted by the mount
        # itself). The HA comes from the driver's TIME_LST when it publishes one, else from the
        # LST computed for the site; without any of it (unreachable mount, no coordinates, no
        # site, or no HA at the reset) the clock estimate keeps working exactly as before.
        basis = "time"
        lst_source = None
        position = elapsed_s * SIDEREAL_RATE_DEG_S + moves
        ha_at_reset = self._ha_reference(record)
        ha_now = self._ha() if isinstance(ha_at_reset, (int, float)) else None
        if ha_now is not None:
            basis = "mount"
            lst_source = self._ha_source()
            delta_h = ((ha_now - float(ha_at_reset) + 12.0) % 24.0) - 12.0
            position = self._guard_jump(record, ha_now, delta_h * 15.0)
        position = max(0.0, min(TRAVEL_LIMIT_DEG, position))
        left_s = max(0.0, (TRAVEL_LIMIT_DEG - position) / SIDEREAL_RATE_DEG_S)
        prompt = record.get("prompt") if isinstance(record.get("prompt"), dict) else None
        return {"reset_at": record.get("reset_at"),
                "elapsed_min": round(elapsed_s / 60.0, 1),
                "left_min": round(left_s / 60.0, 1),
                "position_deg": round(position, 2),
                "estimate": True, "basis": basis, "lst_source": lst_source, "reason": None,
                "prompt": prompt,
                "auto_stopped_at": record.get("auto_stopped_at"),
                "auto_stopped": record.get("auto_stopped") or []}

    def sample(self) -> dict:
        """Take a travel sample now (the HA-jump guard's baseline) and return the status.

        Called right before an action that moves the RA readback without moving the platform
        (Sync Ekos, Reset mount position), so the jump is caught even when no status read
        happened since the app started."""
        with self._lock:
            return self._status()

    def _ha_reference(self, record: dict):
        """The HA the position counts from: the reset's, or a re-base not yet written (F1)."""
        base = self._base
        if base is not None and base.get("key") == record.get("reset_boottime_s"):
            return base["ha"]
        return record.get("ha_at_reset")

    def _moved_since(self, record: dict, since: float) -> bool:
        """A W/E press is On now, or an app move (step, hold, slew cycle) was recorded since."""
        if self.moving is not None:
            try:
                if self.moving():
                    return True
            except Exception as exc:
                LOG.error("travel: reading the mount motion failed: %s", _one_line(exc))
        last = record.get("last_move") if isinstance(record.get("last_move"), dict) else {}
        try:
            return float(last.get("mono_s")) >= since
        except (TypeError, ValueError):
            return False

    def _guard_jump(self, record: dict, ha_now: float, raw: float) -> float:
        """The HA-basis position after the readback-jump guard (review 2026-11-18 F1).

        Between two samples with no press and no app move the platform can only track (at most
        sidereal) or stand still. A change outside that envelope (plus ``TRAVEL_JUMP_TOL_DEG``) is
        the RA readback jumping -- a Sync Ekos to the solved position (hours after a power-on or a
        Reset mount position), the reset itself, a new site in the computed LST, an E4 that came
        back at its power-on attitude, a clock step -- so the reference HA is re-based to keep the
        position, counting the gap as tracking (conservative: the warnings come early, never late).
        """
        key = record.get("reset_boottime_s")
        now = self.clock()
        previous = self._sample if (self._sample or {}).get("key") == key else None
        if previous is not None:
            elapsed = max(0.0, now - float(previous["t"]))
            expected = elapsed * SIDEREAL_RATE_DEG_S
            change = raw - float(previous["raw"])
            if (change < -TRAVEL_JUMP_TOL_DEG or change > expected + TRAVEL_JUMP_TOL_DEG) \
                    and not self._moved_since(record, float(previous["t"])):
                kept = float(previous["raw"]) + expected
                self._base = {"key": key, "ha": (ha_now - kept / 15.0) % 24.0,
                              "info": {"at": utc_iso(), "mono_s": round(now, 3),
                                       "reason": "ha_jump", "jump_deg": round(change - expected, 3),
                                       "position_deg": round(kept, 3)}}
                LOG.warning("travel: the mount hour angle jumped %.2f deg with no platform move "
                            "(sync, position reset, site or clock change, E4 power cycle); "
                            "keeping the position at %.2f deg", change - expected, kept)
                raw = kept
        self._sample = {"key": key, "raw": raw, "t": now}
        return raw

    def _ha(self):
        """The mount's current hour angle in hours, or None when it cannot be read (3.2)."""
        if self.ha is None:
            return None
        try:
            value = self.ha()
        except Exception as exc:
            LOG.error("travel: reading the mount hour angle failed: %s", _one_line(exc))
            return None
        try:
            return float(value) if value is not None else None
        except (TypeError, ValueError):
            return None

    def _ha_source(self) -> str | None:
        """Which LST the hour-angle read used ("driver"/"computed"), or None when unknown (3.2)."""
        if self.ha_source is None:
            return None
        try:
            value = self.ha_source()
        except Exception as exc:
            LOG.error("travel: reading the LST source failed: %s", _one_line(exc))
            return None
        return value if value in ("driver", "computed") else None

    def reset_boottime(self) -> float | None:
        """CLOCK_BOOTTIME of the START reset this boot (None when never reset, or stale)."""
        with self._lock:
            record = self._record()
            if not record or self._stale(record):
                return None
            try:
                return float(record.get("reset_boottime_s"))
            except (TypeError, ValueError):
                return None

    def check_alerts(self, alert) -> None:
        with self._lock:
            self._check_alerts(alert)

    def _check_alerts(self, alert) -> None:
        record = self._record()
        if not record:
            return
        if self._stale(record):
            # no warnings from an unknown position; a later reset starts the flags afresh
            if record.get("warned_60") or record.get("warned_5"):
                record["warned_60"] = False
                record["warned_5"] = False
                self.state.set(TRAVEL_STATE_KEY, record)
            return
        current = self._status()
        updates = {}
        base = self._base
        if base is not None and base.get("key") == record.get("reset_boottime_s") \
                and not base.get("persisted"):
            # F1: write the re-base the status reads have been using (the tick may touch the disk).
            # The in-memory base stays (it equals the record now) until the next reset or jump.
            updates["ha_at_reset"] = base["ha"]
            rebases = record.get("rebases") if isinstance(record.get("rebases"), list) else []
            updates["rebases"] = (rebases + [base["info"]])[-TRAVEL_REBASES_KEPT:]
            base["persisted"] = True
        now = self.clock()
        prompt = record.get("prompt") if isinstance(record.get("prompt"), dict) else None
        if current["elapsed_min"] >= TRAVEL_WARN_MIN and not record.get("warned_60"):
            updates["warned_60"] = True
            alert("travel_60", "travel: 60 min elapsed", "warn")
        low = current["left_min"] <= TRAVEL_LOW_MIN
        if low and not record.get("warned_5"):
            updates["warned_5"] = True
            alert("travel_5", "travel: 5 min left", "error")
        left_s = max(0.0, float(current["left_min"]) * 60.0)
        if low:
            if prompt is None:
                # N1: on every check inside the last 5 minutes, not only on the warned_5 edge -- a
                # sequence or guiding that starts late (or a probe that read False at that one
                # tick) must still be asked and stopped. Only activity makes the question
                # meaningful; with nothing running the plain alert above is enough. The deadline
                # is zero travel left: "now" when the travel is already used up, so the stop
                # below runs in this same check.
                if self._activity():
                    prompt = self._new_prompt(now, left_s)
                    updates["prompt"] = prompt
            elif prompt.get("auto_stopped") and prompt.get("answered") is not True:
                # The auto-stop already ran for this prompt. Activity seen after it, on a platform
                # that was never reset at START:
                #   - no travel left: the stop hooks run again on *every* check that sees activity
                #     (they are idempotent). A run restarted between two status ticks is stopped
                #     at the next one; travel_end is raised again only when a hook really stopped
                #     something, so a probe that lags its own stop costs nothing and stays quiet;
                #   - some travel left again (the platform was moved back without a reset): ask
                #     again with a fresh prompt and deadline -- only for activity that *starts
                #     again* (seen idle since the stop, then active), so a lagging probe does not
                #     open a new question. Should it start again unseen, the branch above still
                #     stops it once the travel runs out.
                active = self._activity()
                if not active:
                    if not prompt.get("idle_since_stop"):
                        prompt["idle_since_stop"] = True
                        updates["prompt"] = prompt
                elif left_s <= 0.0:
                    if prompt.get("idle_since_stop"):
                        prompt["idle_since_stop"] = False
                        updates["prompt"] = prompt
                    if self._auto_stop(record, prompt, alert, again=True):
                        updates["prompt"] = prompt
                        updates["auto_stopped_at"] = record.get("auto_stopped_at")
                        updates["auto_stopped"] = record.get("auto_stopped")
                elif prompt.get("idle_since_stop"):
                    prompt = self._new_prompt(now, left_s)
                    updates["prompt"] = prompt
        # The deadline: also for a prompt opened before a restart (it must still stop at zero, and
        # is never opened again), and for one opened just above with the travel already used up.
        # Zero travel left stops too, before the fixed deadline: nudges toward END after the
        # prompt opened use the travel up sooner than the deadline it was given.
        if prompt and not prompt.get("auto_stopped") and prompt.get("answered") is not True:
            try:
                deadline = float(prompt.get("deadline"))
            except (TypeError, ValueError):
                deadline = None
            if (deadline is not None and now >= deadline) or left_s <= 0.0:
                self._auto_stop(record, prompt, alert)
                updates["prompt"] = prompt
                updates["auto_stopped_at"] = record.get("auto_stopped_at")
                updates["auto_stopped"] = record.get("auto_stopped")
        if updates:
            record.update(updates)
            self.state.set(TRAVEL_STATE_KEY, record)
            self._changed()

    @staticmethod
    def _new_prompt(now: float, left_s: float) -> dict:
        return {"opened_at": utc_iso(),
                "deadline": round(now + left_s, 3),
                "deadline_at": utc_iso(time.time() + left_s),
                "answered": False}

    def _activity(self) -> bool:
        if self.activity is None:
            return False
        try:
            return bool(self.activity())
        except Exception as exc:
            LOG.error("travel activity probe failed: %s", _one_line(exc))
            return False

    def _auto_stop(self, record: dict, prompt: dict, alert, *, again: bool = False) -> bool:
        """Stop once at the deadline: the user tapping STOP at the same moment stays a no-op.

        ``again=True`` is the repeat for activity seen after the auto-stop with no travel left
        (every such check): the hooks run once more, and the record and the ``travel_end`` alert
        are renewed only when a hook really stopped something (the hooks are idempotent, so a
        probe that lags its own stop costs nothing and raises nothing). True when the record and
        the prompt changed (the caller persists them).
        """
        if prompt.get("auto_stopped") and not again:
            return False
        prompt["auto_stopped"] = True
        results: list = []
        if self.stop is not None:
            try:
                results = list(self.stop() or [])
            except Exception as exc:
                LOG.error("travel auto-stop failed: %s", _one_line(exc))
                results = [{"name": "stop", "stopped": False,
                            "detail": f"failed: {_one_line(exc)}"}]
        stopped = [item for item in results if isinstance(item, dict) and item.get("stopped")]
        if again and not stopped:
            return False
        record["auto_stopped_at"] = utc_iso()
        record["auto_stopped"] = results
        if stopped:
            detail = "; ".join(f"{item.get('name') or 'stop'}: {item.get('detail') or 'stopped'}"
                               for item in stopped)
            if again:
                prompt["stops"] = int(prompt.get("stops") or 1) + 1
                message = f"Stopped again at end of travel: {detail}. The platform has no " \
                          "travel left: rewind it, then tap Platform is at START."
            else:
                message = f"Stopped at end of travel: {detail}. " \
                          "Rewind the platform, then tap Platform is at START."
        else:
            message = "End of travel: nothing was running. " \
                      "Rewind the platform, then tap Platform is at START."
        alert("travel_end", message, "error")
        return True

    def continue_prompt(self) -> dict:
        """Record "Keep going" for the open prompt; one answer covers the current run."""
        with self._lock:
            record = self._record()
            if not record or self._stale(record):
                raise ApiError(409, "no_prompt", "no travel prompt is open")
            prompt = record.get("prompt") if isinstance(record.get("prompt"), dict) else None
            if not prompt:
                raise ApiError(409, "no_prompt", "no travel prompt is open")
            if prompt.get("auto_stopped"):
                raise ApiError(409, "travel_stopped", "the travel auto-stop already ran")
            if prompt.get("answered") is not True:
                prompt["answered"] = True
                prompt["answered_at"] = utc_iso()
                record["prompt"] = prompt
                self.state.set(TRAVEL_STATE_KEY, record)
                self._changed()
            return self._status()

    def _changed(self) -> None:
        if self.on_change is not None:
            try:
                self.on_change()
            except Exception as exc:  # a status hint must never break the caller
                LOG.error("travel change callback failed: %s", _one_line(exc))


# --- tonight (status.night) -------------------------------------------------------------------------
#
# Spec docs/design/night-start-2026-11-18.md parts 1 and 3.1/3.2: one object the phone renders as
# the Tonight checklist. Every step {"state", "detail", "at"}; ready is done when every non-skip
# step is done. Built from the cached providers and this boot's records only (no disk I/O).

NIGHT_STEPS = ("clock", "preflight", "ekos", "site", "focus", "alignment", "travel", "position",
               "guiding")


def _night_step(state: str, detail: str, at: str | None = None) -> dict:
    return {"state": state, "detail": detail, "at": at}


def _night_number(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _clock_text(iso: str | None) -> str:
    """HH:MM of an ISO stamp in the Pi's own zone (the app shows Pi-local times)."""
    epoch = parse_iso(iso) if iso else None
    if epoch is None:
        return "unknown time"
    try:
        return time.strftime("%H:%M", time.localtime(epoch))
    except (OSError, ValueError):
        return "unknown time"


def _ago_text(age_s: float | None) -> str:
    if age_s is None:
        return "an unknown time ago"
    if age_s < 90:
        return f"{int(age_s)} s ago"
    if age_s < 5400:
        return f"{age_s / 60.0:.0f} min ago"
    return f"{age_s / 3600.0:.1f} h ago"


def _record_this_boot(app, key: str) -> dict | None:
    """One of tonight's records, or None when it is missing or was written under another boot."""
    record = app.state.get(key)
    if not isinstance(record, dict):
        return None
    boot = app.clock.boot_id()
    if not record.get("boot_id") or (boot and record.get("boot_id") != boot):
        return None
    return record


def _stamp_after_sync(record: dict, sync: dict, sync_mono: float | None) -> bool:
    """True when a record's time stamp is later than the sync's (3.2).

    ``mono_s`` (CLOCK_BOOTTIME, like the sync's) is the primary stamp; a record from a writer
    that stores only an ISO ``at`` is ordered against the sync's ``synced_at`` instead."""
    stamp = _night_number(record.get("mono_s"))
    if stamp is not None:
        return sync_mono is None or stamp > sync_mono
    reset_epoch = parse_iso(record.get("at"))
    sync_epoch = parse_iso(sync.get("synced_at"))
    return reset_epoch is not None and sync_epoch is not None and reset_epoch > sync_epoch


def _position_check(app) -> dict:
    """The Sync Ekos validity with the night state for the checklist (3.2).

    A sync counts only when it was made this boot AND after the mount last became reachable AND
    after the START reset AND after a Reset mount position. ``state`` is the checklist state:
    todo when there is no usable sync (or the mount reconnected since it), attention when a sync
    existed but the platform was rewound / the mount position was reset underneath it.
    """
    out = {"synced": False, "synced_at": None, "reason": None, "state": "todo"}
    sync = app.state.get(WHEREAMI_SYNC_STATE_KEY)
    if not isinstance(sync, dict) or sync.get("synced_at") is None:
        out["reason"] = "not synced yet: Where am I, then Sync Ekos"
        return out
    out["synced_at"] = sync.get("synced_at")
    boot = app.clock.boot_id()
    if not sync.get("boot_id") or (boot and sync.get("boot_id") != boot):
        out["reason"] = "the Pi rebooted since the sync: Where am I, then Sync Ekos"
        return out
    sync_mono = _night_number(sync.get("mono_s"))
    connect = app.indi.connected_since()
    if connect is not None and (sync_mono is None or sync_mono < connect):
        at = app.indi.connected_at()
        out["reason"] = (f"not synced since the mount connected at {_clock_text(at)}: "
                         "Where am I, then Sync Ekos")
        return out
    reset = _record_this_boot(app, POSITION_RESET_STATE_KEY)
    if reset is not None and _stamp_after_sync(reset, sync, sync_mono):
        out["reason"] = ("the mount position was reset since the sync: Where am I, "
                         "then Sync Ekos")
        out["state"] = "attention"
        return out
    travel_reset = app.travel.reset_boottime()
    if travel_reset is not None and (sync_mono is None or sync_mono < travel_reset):
        out["reason"] = "the platform was rewound since the sync: Where am I, then Sync Ekos"
        out["state"] = "attention"
        return out
    out["synced"] = True
    out["state"] = "done"
    out["reason"] = None
    return out


def position_status(app) -> dict:
    """``status.mount.position``: {"synced", "synced_at", "reason"} (3.2; no other keys)."""
    check = _position_check(app)
    return {"synced": check["synced"], "synced_at": check["synced_at"], "reason": check["reason"]}


def _view_part(app, view, name: str):
    """A named value from an already-built status object, else the registered provider."""
    if isinstance(view, dict):
        value = view.get(name)
        if value is not None:
            return value
    return app.status_value(name)


def _preflight_step(app) -> dict:
    stored = app.state.get(PREFLIGHT_STATE_KEY)
    stored = stored if isinstance(stored, dict) else {}
    at = stored.get("at")
    age = None
    if at:
        epoch = parse_iso(at)
        age = (time.time() - epoch) if epoch is not None else None
    boot = app.clock.boot_id()
    this_boot = bool(at) and bool(stored.get("boot_id")) and stored.get("boot_id") == boot
    checks = stored.get("checks") if isinstance(stored.get("checks"), list) else []
    failed = [check for check in checks if str(check.get("status") or "").upper() == "FAIL"]
    if not this_boot:
        if not at:
            return _night_step("todo", "preflight has not run: tap Run preflight")
        return _night_step("todo", "preflight ran before the last reboot: run it again")
    if failed:
        first = failed[0] if isinstance(failed[0], dict) else {}
        detail = (f"preflight FAIL: {first.get('check') or 'check'}: "
                  f"{first.get('detail') or 'see the preflight log'}")
        if age is None or age > PREFLIGHT_FRESH_S:
            detail += f" ({_ago_text(age)}: run it again once it is fixed)"
        return _night_step("attention", detail, at)
    if age is None or age > PREFLIGHT_FRESH_S:
        return _night_step("todo", f"preflight ran {_ago_text(age)}: run it again", at)
    return _night_step("done", f"preflight {_ago_text(age)}, no FAIL", at)


def _ekos_step(ekos, mount) -> dict:
    ekos = ekos if isinstance(ekos, dict) else {}
    mount = mount if isinstance(mount, dict) else {}
    if not mount.get("reachable"):
        return _night_step("attention",
                           str(mount.get("detail") or "the mount is not reachable: tap Start Ekos"))
    error = mount.get("error")
    if error:
        detail = f"the mount reports: {error}"
        if "limit" in str(error).lower():
            detail += " — tap Reset mount position (Mount screen)"
        return _night_step("attention", detail)
    tracking = mount.get("tracking")
    if tracking is False:
        return _night_step("attention", "tracking is off: tap Tracking on the Mount screen")
    if tracking is None:
        return _night_step("attention",
                           str(mount.get("detail") or "the mount is not reporting its state yet"))
    if not ekos.get("connected"):
        return _night_step("attention", "Ekos is not connected: tap Start Ekos")
    return _night_step("done", "Ekos connected, the mount is tracking, no mount error")


def _site_step(site) -> dict:
    site = site if isinstance(site, dict) else {}
    if str(site.get("source") or "") == "gps":
        lat, lon = _night_number(site.get("lat")), _night_number(site.get("lon"))
        detail = (f"GPS site {lat:.4f} {lon:.4f}" if lat is not None and lon is not None
                  else "GPS site adopted")
        match = site.get("mount_match")
        if match is True:
            detail += ", the mount matches"
            return _night_step("done", detail, site.get("set_at"))
        if match is False:
            return _night_step("attention",
                               detail + ", but the mount site does not match: tap Start Ekos to push it",
                               site.get("set_at"))
        return _night_step("done", detail + ", not pushed to the mount yet", site.get("set_at"))
    return _night_step("done", "Balcony default (no GPS fix)", site.get("set_at"))


def _focus_step(app) -> dict:
    record = _record_this_boot(app, NIGHT_FOCUS_STATE_KEY)
    value = _night_number(record.get("best_hfr_px")) if record else None
    if value is None:
        return _night_step("todo",
                           "no focus measurement tonight: start live view and focus a bright star")
    return _night_step("done", f"best {value:.2f} px at {_clock_text(record.get('at'))}",
                       record.get("at"))


def _alignment_step(app) -> dict:
    record = _record_this_boot(app, NIGHT_ALIGN_STATE_KEY)
    value = _night_number(record.get("pole_error_deg")) if record else None
    if value is None:
        return _night_step("todo",
                           "no polar alignment result tonight: Align, then Slew or Watch")
    detail = f"pole error {value:.2f} deg at {_clock_text(record.get('at'))}"
    advice = str(record.get("advice") or "").strip()
    if advice:
        detail += f" ({advice})"
    return _night_step("done", detail, record.get("at"))


def _travel_step(travel) -> dict:
    travel = travel if isinstance(travel, dict) else {}
    if travel.get("reset_at"):
        left = _night_number(travel.get("left_min"))
        if left is None:
            return _night_step("todo", str(travel.get("reason") or "the platform position is unknown"))
        if left <= 0:
            return _night_step("attention",
                               "no travel left: rewind the platform and tap Platform is at START",
                               travel.get("reset_at"))
        if left <= TRAVEL_LOW_MIN:
            return _night_step("attention", f"{left:g} min left: rewind the platform soon",
                               travel.get("reset_at"))
        return _night_step("done", f"{left:g} min left", travel.get("reset_at"))
    return _night_step("todo", str(travel.get("reason") or "not reset yet: set the platform at START"))


def _guiding_step(phd2) -> dict:
    phd2 = phd2 if isinstance(phd2, dict) else {}
    if not phd2.get("running") or not phd2.get("connected"):
        return _night_step("skip", "PHD2 is not started (guiding is optional)")
    state = str(phd2.get("state") or "").strip()
    lower = state.lower()
    settle = phd2.get("settle") if isinstance(phd2.get("settle"), dict) else {}
    settle_state = str(settle.get("state") or "")
    settle_detail = str(settle.get("detail") or "")
    if settle_state == "failed":
        return _night_step("attention",
                           f"settle failed: {settle.get('error') or 'see PHD2'} (Guide again)")
    if lower == "lostlock":
        return _night_step("attention", "the guide star was lost: find a star, then Guide again")
    if lower == "guiding":
        if settle_state == "settling":
            return _night_step("attention", settle_detail or "settling…")
        return _night_step("done", settle_detail or "PHD2 is guiding")
    if lower == "calibrating":
        return _night_step("attention", "PHD2 is calibrating: wait for the settle")
    return _night_step("todo", f"PHD2 is {state or 'not guiding'}: loop, find a star, then Guide")


def night_status(app, view: dict | None = None) -> dict:
    """The Tonight checklist (3.1). ``view`` is an already-built status object to reuse providers.

    Cheap: state records, the cached providers and the mount view only. ``ready.missing`` lists the
    step keys of every step that is not done and not skipped, in Part-1 order.
    """
    clock = app.clock_status()
    steps: dict = {}
    if clock.get("ok"):
        steps["clock"] = _night_step("done", str(clock.get("detail") or "clock is set"))
    else:
        steps["clock"] = _night_step("attention",
                                     str(clock.get("detail") or "clock not set: tap Set Pi clock"))
    steps["preflight"] = _preflight_step(app)
    mount = _view_part(app, view, "mount")
    if not isinstance(mount, dict):
        mount = app.indi.mount_view()
    steps["ekos"] = _ekos_step(_view_part(app, view, "ekos"), mount)
    steps["site"] = _site_step(_view_part(app, view, "site"))
    steps["focus"] = _focus_step(app)
    steps["alignment"] = _alignment_step(app)
    travel = _view_part(app, view, "travel")
    if not isinstance(travel, dict):
        travel = app.travel.status()
    steps["travel"] = _travel_step(travel)
    position = _position_check(app)
    steps["position"] = _night_step(
        position["state"],
        position["reason"] or f"synced at {_clock_text(position['synced_at'])}",
        position["synced_at"])
    steps["guiding"] = _guiding_step(_view_part(app, view, "phd2"))
    missing = [name for name in NIGHT_STEPS if steps[name]["state"] not in ("done", "skip")]
    return {**steps, "ready": {"state": "done" if not missing else "todo", "missing": missing}}


# --- INDI monitor -----------------------------------------------------------------------------------

class _IndiSilent(Exception):
    """The INDI server kept its TCP connection open but answered nothing it was asked (a hung
    server). ``device`` is the mount device that stopped answering, when one was known."""

    def __init__(self, text: str, device: str | None = None):
        super().__init__(text)
        self.device = device


class _MonitorClient(adp_indi.IndiClient):
    """The monitor's INDI client: also notes what the server sent when (liveness).

    ``last_rx`` is the time of the last bytes of any kind -- only used to tell a fresh connection
    that never got anything. Liveness itself needs the answer to a ping: ``rx_at`` keeps, per
    ``(device, name)``, the time of the last ``def*``/``set*Vector``; ``def_at`` the time of the
    last ``def*Vector`` per device (what a ``getProperties`` is answered with); ``gone_at`` when a
    device was deleted as a whole. A broadcast
    ``set*`` of another property or a ``message`` (2026-11-13: +774 bytes per 10 s reached every
    connection of a deaf indiserver) answers no ping."""

    def __init__(self, host, port, timeout=5.0):
        super().__init__(host, port, timeout=timeout)
        self.last_rx: float | None = None      # time.monotonic() of the last bytes received
        self.rx_at: dict[tuple, float] = {}
        self.def_at: dict = {}
        self.gone_at: dict = {}

    def pump(self, timeout):
        self.check_usable()                     # a timed-out send: drop this connection now
        readable, _, _ = select.select([self.sock], [], [], max(0.0, timeout))
        if not readable:
            return
        super().pump(0.0)                       # raises IndiError when the server closed the link
        self.last_rx = time.monotonic()

    def _handle(self, elem):
        super()._handle(elem)
        if self.blobs:
            self.blobs.clear()                  # BLOBs are Never here; a server that sends some
                                                # anyway must not grow the monitor's memory
        tag, device, name = elem.tag, elem.get("device"), elem.get("name")
        now = time.monotonic()
        if tag == "delProperty":
            if not name:
                self.gone_at[device] = now
            return
        if not (tag.endswith("Vector") and tag[:3] in ("def", "set")):
            return
        self.rx_at[(device, name)] = now
        if tag.startswith("def"):
            self.def_at[device] = now

    def answered(self, device, since: float) -> bool:
        """The device's CONNECTION came (def or set) at or after ``since``."""
        return self.rx_at.get((device, "CONNECTION"), -1.0) >= since

    def server_answered(self, since: float, exclude=None) -> bool:
        """Some device other than ``exclude`` sent a definition at or after ``since``."""
        return any(at >= since for device, at in self.def_at.items() if device != exclude)

    def gone_since(self, device, since: float) -> bool:
        return self.gone_at.get(device, -1.0) >= since


class IndiMonitor:
    """One INDI connection (BLOBs disabled) with a cached view of the mount properties.

    ``reachable`` means "the mount driver is connected to its controller": INDI ``CONNECTION``
    reads ``CONNECT=On`` on a server that answers. A driver that lost its port keeps only
    ``CONNECTION`` (Disconnect), so it is *not* reachable, and then ``tracking``, ``ra_h``,
    ``dec_deg`` and the motion switches are ``None`` and ``pulse_ready`` is False -- never the last
    values seen. A device without a ``CONNECTION`` property counts as connected only while it
    publishes its coordinates (simulators). ``mount_view()["detail"]`` says why it is not reachable.

    Liveness means "the mount driver answered MY ping": every ``INDI_PING_INTERVAL_S`` the
    monitor asks for the mount's ``CONNECTION`` (and another device's, to tell a deaf server from a
    deaf driver) and requires that property back within ``INDI_PING_TIMEOUT_S`` (a new connection
    that has never received anything gets ``INDI_FIRST_DATA_S``). Other traffic is no answer.
    One miss is tolerated; ``INDI_PING_MISSES`` consecutive misses open an incident:
    ``MOUNT_DETAIL_HUNG`` when the server answered nothing either (the connection is dropped and
    retried; indiserver busy-looping after the mount's serial port vanished, 2026-11-12/13), or
    ``MOUNT_DETAIL_DRIVER_HUNG`` when another device still answers (the connection is kept). Either
    makes the mount unreachable, raises one ``indi_hung`` alert, and ends when the mount's
    ``CONNECTION`` answers again, the server deletes the device, or the server is gone. With no
    mount device seen (camera-only) only the server is pinged, and it is never "hung" while it
    answers.
    """

    def __init__(self, app: "App"):
        self.app = app
        self.config = app.config
        self._lock = threading.RLock()
        self._io = threading.RLock()
        self._client = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._reachable = False
        self._present = False                  # the mount device has at least one property
        self._hung = False                     # an "INDI is not answering" incident is open
        self._hung_detail: str | None = None   # MOUNT_DETAIL_HUNG or MOUNT_DETAIL_DRIVER_HUNG
        self._hung_device: str | None = None   # the mount device that must answer to end it
        self._hung_since: float | None = None  # monotonic start of the incident
        self._connected_since: float | None = None   # monotonic: the mount became reachable
        # The same moment in the two domains the position-sync check compares in: CLOCK_BOOTTIME
        # (like app.boot() and the travel/sync records) and UTC (the plain-sentence detail).
        self._connected_boot_s: float | None = None
        self._connected_at: str | None = None
        self._state_missing = False            # reachable, but no tracking state after the grace
        self._detail: str | None = MOUNT_DETAIL_NO_INDI
        self._ra_h: float | None = None
        self._lst_h: float | None = None       # the driver's own TIME_LST, when it publishes one
        self._site_coord: dict | None = None   # GEOGRAPHIC_COORD values
        self._dec_deg: float | None = None
        self._tracking: bool | None = None
        self._motion = {"west": None, "east": None}
        self._slew_rate: int | str | None = None
        self._pulse_ready = False
        self._radec_state: str | None = None
        self._error: str | None = None         # the mount's own error (OnStep Status.Error)
        # tracking_lost: armed by a True sample on this connection, fired once per incident
        self._track_was_on = False             # tracking seen True since the last (re)connect
        self._track_off_since: float | None = None   # monotonic start of the current off spell
        self._track_expected = 0               # app-requested tracking/connection changes running
        self._track_alert: str | None = None   # a tracking_lost message waiting to be raised

    # lifecycle
    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="indi-monitor", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        with self._io:
            client = self._client
        if client is not None:
            try:
                client.close()
            except Exception:
                pass
        if self._thread is not None:
            self._thread.join(timeout=3.0)

    def _usb_dead(self) -> bool:
        """The core's UsbMonitor says every USB device is gone (call without monitor locks)."""
        probe = getattr(self.app, "usb_dead", None)
        if not callable(probe):
            return False
        try:
            return bool(probe())
        except Exception:
            return False

    # cached view
    def mount_view(self) -> dict:
        usb_dead = self._usb_dead()
        with self._lock:
            if not self._reachable:
                # a dead USB controller is the cause of every other "not reachable" reason, and
                # the only cure is a reboot: never send the user to Restart KStars for it
                detail = MOUNT_DETAIL_USB_DEAD if usb_dead else (self._detail or MOUNT_DETAIL_NO_INDI)
                view = {"reachable": False, "ra_h": None, "dec_deg": None, "tracking": None,
                        "motion": {"west": None, "east": None},
                        "detail": detail, "error": None}
            else:
                detail = None
                if self._error:
                    detail = f"the mount reports: {self._error}"
                    if self._tracking is False:
                        detail += " — tracking is off"
                        if TRACKING_LOST_LIMIT_WORD.lower() in self._error.lower():
                            detail += ": tap Reset mount position (Mount screen)"
                elif self._state_missing:
                    detail = MOUNT_DETAIL_NO_STATE
                view = {"reachable": True,
                        "ra_h": _round(self._ra_h, 6),
                        "dec_deg": _round(self._dec_deg, 5),
                        "tracking": self._tracking,
                        "motion": {"west": self._motion["west"], "east": self._motion["east"]},
                        "detail": detail, "error": self._error}
        # The Sync Ekos validity rides with the mount view (3.2): it is what the Tonight checklist
        # and the Image precondition list read, and the Mount screen shows it too.
        view["position"] = position_status(self.app)
        return view

    @contextmanager
    def tracking_change_expected(self):
        """Around an app action that may turn tracking off or reconnect the mount (the F7
        Reconnect): no ``tracking_lost`` alert while it runs, and the tracking seen before it no
        longer counts (the first sample after it is a fresh start, like a monitor reconnect)."""
        outcome = {"tracking_on": False}
        with self._lock:
            self._track_expected += 1
            self._track_was_on = False
            self._track_off_since = None
            self._track_alert = None
        try:
            yield outcome
        finally:
            with self._lock:
                self._track_expected -= 1
                # F8 (review 2026-11-18): an action that confirmed tracking On arms the alert at
                # once -- the monitor saw that On inside the window, so a stop before its next True
                # sample would otherwise pass unannounced. A stale cached Off is harmless: it must
                # persist TRACKING_LOST_SETTLE_S, and the monitor's True sample resets it.
                self._track_was_on = bool(outcome.get("tracking_on")) and not self._track_expected
                self._track_off_since = None

    def mount_present(self) -> bool:
        """True while the INDI server shows the mount device at all (connected or not)."""
        with self._lock:
            return self._present and not self._hung

    def hung(self) -> bool:
        """True while the INDI server, or the mount driver it had, is connected but not answering."""
        with self._lock:
            return self._hung

    def hung_detail(self) -> str | None:
        """The open incident's detail (``MOUNT_DETAIL_HUNG`` or ``MOUNT_DETAIL_DRIVER_HUNG``;
        ``INDI_HUNG_USB_DEAD`` while every USB device is gone)."""
        usb_dead = self._usb_dead()
        with self._lock:
            if not self._hung:
                return None
            return INDI_HUNG_USB_DEAD if usb_dead else self._hung_detail

    def slew_rate_element(self):
        with self._lock:
            return self._slew_rate

    def pulse_ready(self) -> bool:
        with self._lock:
            return self._reachable and self._pulse_ready

    def ra_lst(self) -> tuple[float | None, float | None]:
        """``(ra_h, lst_h)`` of the last sample, unrounded; both None while not reachable, ``lst_h``
        None when the driver publishes no ``TIME_LST``. Cached: safe on the status path, unlike
        ``prop()``, which waits for the monitor's connection."""
        with self._lock:
            return self._ra_h, self._lst_h

    def site_coord(self) -> dict | None:
        """The mount's ``GEOGRAPHIC_COORD`` values of the last sample (None when not reachable or not
        published). Cached like ``ra_lst()``, for status providers."""
        with self._lock:
            return None if self._site_coord is None else dict(self._site_coord)

    def connected_since(self) -> float | None:
        """CLOCK_BOOTTIME seconds when the mount became reachable (None while it is not).

        The same time base as ``app.boot()`` and the travel/sync records, so the position-sync
        validity can compare them (3.2)."""
        with self._lock:
            return self._connected_boot_s

    def connected_at(self) -> str | None:
        """UTC ISO of when the mount became reachable (None while it is not); for the detail text."""
        with self._lock:
            return self._connected_at

    def prop(self, device: str, name: str) -> dict | None:
        """A cached copy of one property (blocks at most one monitor pump)."""
        with self._io:
            client = self._client
            if client is None:
                return None
            prop = client.props.get((device, name))
            if prop is None:
                return None
            return {"kind": prop["kind"], "state": prop["state"],
                    "values": dict(prop["values"]), "updates": prop["updates"]}

    # INDI actions
    def _motion_updates(self, client) -> int:
        prop = client.props.get((self.config.mount_device, MOTION_PROP))
        return int(prop.get("updates") or 0) if prop else 0

    def _wait_motion_update(self, client, before: int) -> bool:
        """True when a TELESCOPE_MOTION_WE update arrived after ``before`` (bounded wait)."""
        deadline = time.monotonic() + MOTION_READBACK_S
        while True:
            if self._motion_updates(client) > before:
                return True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            try:
                client.pump(min(remaining, 0.1))
            except (adp_indi.IndiError, OSError):
                return False

    def motion_off(self) -> dict | None:
        """MOTION_WEST/EAST Off on the monitor connection; None when it is not usable.

        ``readback`` is True only after a real TELESCOPE_MOTION_WE update followed the Off; a
        cached "On" is never reported as confirmed motion Off. ``reachable`` is the monitor's own
        view after the Off (False for a driver that is not connected or a server that is not
        answering: the Off was written to the socket, nothing more is known).
        """
        with self._io:
            client = self._client
            if client is None:
                return None
            try:
                before = self._motion_updates(client)
                client.new_vector(self.config.mount_device, MOTION_PROP, "Switch",
                                  {"MOTION_WEST": "Off", "MOTION_EAST": "Off"})
                confirmed = self._wait_motion_update(client, before)
                self._apply(client)
            except Exception as exc:
                LOG.error("monitor could not send MOTION Off: %s", _one_line(exc))
                return None
        usb_dead = self._usb_dead()
        with self._lock:
            detail = (MOUNT_DETAIL_USB_DEAD if usb_dead and not self._reachable else self._detail)
            return {"motion": dict(self._motion), "reachable": self._reachable,
                    "readback": bool(confirmed), "detail": detail,
                    "mono_s": round(boottime(), 3)}

    # loop
    def _driver_target(self, client) -> str | None:
        """The mount device whose own CONNECTION must answer a ping, or None (no mount driver).

        The mount counts once this connection has its ``CONNECTION`` vector; during an incident
        about it, also on a fresh connection that has not seen it (a deaf driver never answers the
        new ``getProperties``), until the server deletes that device."""
        device = self.config.mount_device
        if (device, "CONNECTION") in client.props:
            return device
        with self._lock:
            hung_device, since = self._hung_device, self._hung_since
            if not self._hung or hung_device is None or since is None:
                return None
        return None if client.gone_since(hung_device, since) else hung_device

    def _server_target(self, client, driver: str | None) -> str | None:
        """Another device's CONNECTION to ping (the server answers for it), preferring the camera."""
        devices = [key[0] for key in client.props if key[1] == "CONNECTION" and key[0]]
        others = [device for device in devices if device != driver]
        if self.config.camera_device in others:
            return self.config.camera_device
        return others[0] if others else None

    def _ping(self, client, driver: str | None) -> None:
        """One ping round: the mount's own ``CONNECTION`` (``driver``) plus, to tell a deaf server
        from a deaf driver, another device's ``CONNECTION``. With neither known, a plain
        ``getProperties`` (any definition answers it). Targeted requests keep the reply -- which
        indiserver broadcasts to every client, KStars included -- to one small vector."""
        if driver is not None:
            client.send(f"<getProperties version='1.7' device={quoteattr(driver)} "
                        "name='CONNECTION'/>")
        other = self._server_target(client, driver)
        if other is not None:
            client.send(f"<getProperties version='1.7' device={quoteattr(other)} "
                        "name='CONNECTION'/>")
        elif driver is None:
            client.send("<getProperties version='1.7'/>")

    def _incident_answered(self, client) -> bool:
        """The open incident's own question was answered on this connection (call without locks):
        the mount device's CONNECTION came back, or -- with no mount device left to wait for --
        the server sent any definition."""
        with self._lock:
            if not self._hung or self._hung_since is None:
                return False
            device, since = self._hung_device, self._hung_since
        if device is not None and not client.gone_since(device, since):
            return client.answered(device, since)
        return client.server_answered(since)

    def _set_hung(self, hung: bool, *, detail: str | None = None, device: str | None = None,
                  answered: bool = False) -> bool:
        """Open, re-word or close an incident; True when that changed anything.

        ``detail`` is ``MOUNT_DETAIL_HUNG`` (the server answers nothing) or
        ``MOUNT_DETAIL_DRIVER_HUNG`` (the server answers, the mount driver does not); ``device`` is
        the mount device whose answer ends it (None: any answer from the server does). One
        ``indi_hung`` alert per incident, with the detail it opened with; a later change of kind
        only re-words the detail. Never called with ``_io`` held: the alert and the status hint may
        take other locks."""
        with self._lock:
            was = self._hung
            if hung:
                detail = detail or MOUNT_DETAIL_HUNG
                changed = not was or detail != self._hung_detail
                self._hung = True
                if not was:
                    self._hung_since = time.monotonic()
                    self._hung_device = device
                elif device is not None:
                    self._hung_device = device
                self._hung_detail = detail
                self._clear_view(detail)
            else:
                changed = was
                self._hung = False
                self._hung_detail = self._hung_device = self._hung_since = None
        if not changed:
            return False
        if hung and not was:
            LOG.error("INDI monitor: %s", detail)
            # USB already known dead: the alert says reboot, not Restart KStars (H12)
            message = INDI_HUNG_USB_DEAD if self._usb_dead() else detail
            try:
                self.app.alert("indi_hung", message, "error")
            except Exception as exc:
                LOG.error("indi_hung alert failed: %s", _one_line(exc))
        elif hung:
            LOG.warning("INDI monitor: still not answering; now: %s", detail)
        else:
            LOG.info("INDI monitor: the incident is over: %s",
                     "answered again" if answered else "the server is gone")
        self._notify()
        return True

    def _notify(self) -> None:
        """Push a status event after a reachable/hung change (never with a monitor lock held)."""
        try:
            self.app.notify_status()
        except Exception as exc:
            LOG.debug("status notify failed: %s", _one_line(exc))

    def _clear_view(self, detail: str) -> None:
        """Not reachable: drop every cached mount value (call under ``_lock``)."""
        self._reachable = False
        self._present = False
        self._detail = detail
        self._ra_h = self._dec_deg = self._lst_h = None
        self._site_coord = None
        self._tracking = None
        self._radec_state = None
        self._motion = {"west": None, "east": None}
        self._pulse_ready = False
        self._error = None
        self._connected_since = None
        self._connected_boot_s = None
        self._connected_at = None
        self._state_missing = False
        # unreachable is its own state, never "tracking lost"; the next connection starts afresh
        self._track_was_on = False
        self._track_off_since = None
        self._track_alert = None

    def _track_sample(self, now: float) -> None:
        """One reachable sample for the ``tracking_lost`` alert (call under ``_lock``).

        Armed by a True sample; a False then has to persist for ``TRACKING_LOST_SETTLE_S`` with no
        W/E press On (a press restarts the window) before one alert is queued; the incident ends
        (re-arms) only when tracking is seen True again. Unknown tracking (None) restarts the window."""
        if self._track_expected:
            self._track_was_on = False
            self._track_off_since = None
            return
        if self._tracking is True:
            self._track_was_on = True
            self._track_off_since = None
            return
        if self._tracking is None or not self._track_was_on:
            self._track_off_since = None
            return
        if "On" in (self._motion["west"], self._motion["east"]):
            self._track_off_since = None       # a press is running: wait for it to end
            return
        if self._track_off_since is None:
            self._track_off_since = now
            return
        if now - self._track_off_since >= TRACKING_LOST_SETTLE_S:
            self._track_was_on = False         # one alert per incident
            self._track_off_since = None
            self._track_alert = tracking_lost_message(self._error)

    def _raise_tracking_alert(self) -> bool:
        """Raise a queued ``tracking_lost`` alert (never with a monitor lock held); True if one was."""
        with self._lock:
            message, self._track_alert = self._track_alert, None
        if message is None:
            return False
        LOG.error("INDI monitor: %s", message)
        try:
            self.app.alert("tracking_lost", message, "error")
        except Exception as exc:
            LOG.error("tracking_lost alert failed: %s", _one_line(exc))
        return True

    def _run(self) -> None:
        last_error: str | None = None
        connected = False
        while not self._stop.is_set():
            client = None
            try:
                try:
                    client = _MonitorClient(self.config.indi_host, self.config.indi_port,
                                            timeout=2.0)
                except ConnectionRefusedError:
                    self._set_hung(False)          # no server at all: the incident is over
                    raise
                with self._io:
                    for device in (self.config.mount_device, self.config.camera_device):
                        try:
                            # Belt and braces: this connection never requests a BLOB.
                            client.enable_blob(device, "Never")
                        except Exception as exc:
                            LOG.debug("enableBLOB %s Never: %s", device, _one_line(exc))
                    client.send("<getProperties version='1.7'/>")
                    self._client = client
                with self._lock:
                    if not self._hung:
                        self._clear_view(MOUNT_DETAIL_NO_DRIVER)
                opened = time.monotonic()
                ping_at: float | None = None       # when the oldest unanswered ping was sent
                last_ping: float | None = None     # the latest ping, while it awaits its answer
                misses = 0                         # consecutive pings that went unanswered
                next_ping = opened + INDI_PING_INTERVAL_S
                while not self._stop.is_set():
                    with self._io:
                        client.pump(0.25)
                    if self._incident_answered(client):
                        self._set_hung(False, answered=True)
                    with self._io:
                        changed = self._apply(client)
                    if self._raise_tracking_alert():
                        changed = True
                    if changed:
                        self._notify()
                    now = time.monotonic()
                    if client.last_rx is None:
                        # nothing yet on this connection; a server already known to be hung is
                        # given the short ping budget, a fresh one the start-up grace
                        limit = INDI_PING_TIMEOUT_S if self.hung() else INDI_FIRST_DATA_S
                        if now - opened > limit:
                            raise _IndiSilent(f"no data from the INDI server in {limit:g} s")
                    elif ping_at is not None:
                        driver = self._driver_target(client)
                        if (client.answered(driver, ping_at) if driver is not None
                                else client.server_answered(ping_at)):
                            # the pinged property came back since the first unanswered ping:
                            # alive, the count restarts (other traffic never counts)
                            if misses:
                                LOG.info("INDI monitor: the server answered again after %d "
                                         "unanswered ping(s)", misses)
                            ping_at = last_ping = None
                            misses = 0
                            next_ping = now + INDI_PING_INTERVAL_S
                        elif last_ping is not None and now - last_ping > INDI_PING_TIMEOUT_S:
                            misses += 1
                            # did the server itself answer this round (another device's ping)?
                            server_ok = client.server_answered(last_ping, exclude=driver)
                            last_ping = None
                            if misses >= INDI_PING_MISSES:
                                if driver is None or not server_ok:
                                    raise _IndiSilent(
                                        f"the INDI server did not answer {misses} pings "
                                        f"({now - ping_at:.0f} s without an answer)", driver)
                                # the server answers, the mount driver does not: keep this
                                # connection (it still sees the device) and keep asking
                                self._set_hung(True, detail=MOUNT_DETAIL_DRIVER_HUNG,
                                               device=driver)
                            else:
                                LOG.info("INDI monitor: no answer to a ping in %g s (%d of %d); "
                                         "asking again", INDI_PING_TIMEOUT_S, misses,
                                         INDI_PING_MISSES)
                            next_ping = max(now, ping_at + misses * INDI_PING_INTERVAL_S)
                        elif last_ping is None and now >= next_ping:
                            with self._io:
                                self._ping(client, driver)
                            last_ping = time.monotonic()
                    elif now >= next_ping:
                        driver = self._driver_target(client)
                        with self._io:
                            self._ping(client, driver)
                        ping_at = last_ping = time.monotonic()
                    if not connected:
                        connected = True
                        if last_error is not None:
                            # One line per reconnect, not one per 2 s retry: the closed-port case
                            # used to fill the journal with the same "Connection refused" forever.
                            LOG.info("INDI monitor: connected")
                        last_error = None
            except Exception as exc:
                connected = False
                if isinstance(exc, _IndiSilent) and not self._stop.is_set():
                    self._set_hung(True, detail=MOUNT_DETAIL_HUNG, device=exc.device)
                if not self._stop.is_set():
                    text = _one_line(exc)
                    if text != last_error:
                        LOG.warning("INDI monitor: %s", text)
                        last_error = text
            finally:
                with self._io:
                    if self._client is client:
                        self._client = None
                with self._lock:
                    was_reachable = self._reachable
                    self._clear_view((self._hung_detail or MOUNT_DETAIL_HUNG) if self._hung
                                     else MOUNT_DETAIL_NO_INDI)
                if client is not None:
                    try:
                        client.close()
                    except Exception:
                        pass
                if was_reachable and not self._stop.is_set():
                    self._notify()
            self._stop.wait(INDI_RETRY_S)

    def _apply(self, client) -> bool:
        """Rebuild the cached mount view from the client's properties; True when ``reachable``
        (or the "not reporting its state yet" detail) changed (the caller pushes a status event
        once its locks are released).

        A connected mount that has sent no tracking state (``TELESCOPE_TRACK_STATE`` or
        ``ON_COORD_SET.TRACK``) ``MOUNT_STATE_GRACE_S`` after it became reachable on this
        connection gets ``MOUNT_DETAIL_NO_STATE`` with ``tracking`` null: a partly defined device
        must not look healthy. (A driver that stops answering mid-night is the liveness ping's
        job: its cached state is dropped there.)"""
        device = self.config.mount_device
        props = client.props
        with self._lock:
            if self._hung:
                return False                   # stale until the server answers again
            was_reachable = self._reachable
            present = any(key[0] == device for key in props)
            radec = props.get((device, "EQUATORIAL_EOD_COORD"))
            connection = props.get((device, "CONNECTION"))
            if connection is not None:
                connected = connection["values"].get("CONNECT") == "On"
            else:
                connected = radec is not None  # no CONNECTION vector: a simulator that has coords
            was_missing = self._state_missing
            if not connected:
                self._clear_view(MOUNT_DETAIL_DISCONNECTED if present else MOUNT_DETAIL_NO_DRIVER)
                self._present = present
            else:
                if not self._reachable or self._connected_since is None:
                    self._connected_since = time.monotonic()
                    self._connected_boot_s = boottime()
                    self._connected_at = utc_iso()
                self._reachable = True
                self._present = True
                self._detail = None
                self._ra_h = self._dec_deg = None
                self._radec_state = None
                if radec:
                    try:
                        self._ra_h = float(radec["values"].get("RA"))
                        self._dec_deg = float(radec["values"].get("DEC"))
                    except (TypeError, ValueError):
                        self._ra_h = self._dec_deg = None
                    self._radec_state = radec.get("state")
                lst = props.get((device, "TIME_LST"))
                self._lst_h = lst_hours(lst["values"]) if lst else None
                self._tracking = None
                tracking = props.get((device, TRACK_STATE_PROP))
                if tracking and "TRACK_ON" in tracking["values"]:
                    self._tracking = tracking["values"]["TRACK_ON"] == "On"
                else:
                    coord_set = props.get((device, "ON_COORD_SET"))
                    if coord_set and "TRACK" in coord_set["values"]:
                        self._tracking = coord_set["values"]["TRACK"] == "On"
                # connected but still no tracking state after the grace: say so, invent nothing
                self._state_missing = (self._tracking is None
                                       and time.monotonic() - self._connected_since
                                       >= MOUNT_STATE_GRACE_S)
                motion = props.get((device, MOTION_PROP))
                values = motion["values"] if motion else {}
                self._motion = {"west": values.get("MOTION_WEST"), "east": values.get("MOTION_EAST")}
                site = props.get((device, "GEOGRAPHIC_COORD"))
                self._site_coord = dict(site["values"]) if site else None
                self._pulse_ready = (props.get((device, "TIME_UTC")) is not None
                                     and site is not None)
                status = props.get((device, ONSTEP_STATUS_PROP))
                self._error = onstep_error(status["values"]) if status else None
                self._track_sample(time.monotonic())
            rate = props.get((device, "TELESCOPE_SLEW_RATE"))
            if rate:
                chosen = [name for name, value in rate["values"].items() if value == "On"]
                if chosen:
                    try:
                        self._slew_rate = int(chosen[0])
                    except ValueError:
                        self._slew_rate = chosen[0]
            return was_reachable != self._reachable or was_missing != self._state_missing


# --- jobs -------------------------------------------------------------------------------------------

def exit_state(code: int | None, cancelled: bool) -> str:
    """Section 5.2 exit-code mapping."""
    if cancelled or code == 130 or code == -signal.SIGINT:
        return "cancelled"
    if code == 0:
        return "succeeded"
    if code == 2:
        return "refused"
    return "failed"


class Job:
    """One child process with console.txt and events.ndjson in its own directory."""

    def __init__(self, manager: "JobManager", kind: str, argv=(), params=None, locks=(),
                 env=None, input_actions=None, on_line=None, on_exit=None, output_dir=None,
                 *, job_id: str | None = None, create: bool = True, record: dict | None = None,
                 motion: bool = False):
        self.manager = manager
        self.app = manager.app
        self.kind = kind
        self.argv = [str(item) for item in argv]
        self.params = params or {}
        self.locks = tuple(locks)
        self.motion = bool(motion)     # a motion job: STOP cancels it regardless of its locks
        self.cancelled = False         # readable in on_exit (the state is still pre-terminal there)
        self.env = dict(env or {})
        self.input_actions = dict(input_actions or {})
        self.on_line = on_line
        self.on_exit = on_exit
        self.output_dir = output_dir
        self.id = job_id or manager.new_id()
        self.dir = manager.root / self.id
        self.console_path = self.dir / "console.txt"
        self.events_path = self.dir / "events.ndjson"
        self.state = "queued"
        self.exit_code: int | None = None
        self.created_at = utc_iso()
        self.started_at: str | None = None
        self.ended_at: str | None = None
        self.result = None
        self.waiting_for: str | None = None
        self._lock = threading.RLock()
        self._persist_lock = threading.Lock()   # one job.json writer at a time; taken before _lock
        self._proc: subprocess.Popen | None = None
        self._cancel_requested = False
        self._finished = threading.Event()
        self._reader: threading.Thread | None = None
        self._waiter: threading.Thread | None = None
        if create:
            self.dir.mkdir(parents=True, exist_ok=False)
        if record:
            self.state = record.get("state") or "queued"
            self.exit_code = record.get("exit_code")
            self.created_at = record.get("created_at") or self.created_at
            self.started_at = record.get("started_at")
            self.ended_at = record.get("ended_at")
            self.result = record.get("result")
            self.waiting_for = record.get("waiting_for")
            self.argv = [str(item) for item in (record.get("argv") or self.argv)]
            self.params = record.get("params") or self.params
            self.motion = bool(record.get("motion", self.motion))
            output = record.get("output_dir")
            self.output_dir = output
        else:
            self._persist()
            self._append_event({"type": "created"})

    # serialisation
    def to_dict(self) -> dict:
        with self._lock:
            return {"id": self.id, "kind": self.kind, "params": copy.deepcopy(self.params),
                    "state": self.state, "exit_code": self.exit_code, "motion": self.motion,
                    "started_at": self.started_at, "ended_at": self.ended_at,
                    "output_dir": str(self.output_dir) if self.output_dir else None,
                    "result": copy.deepcopy(self.result), "waiting_for": self.waiting_for,
                    "job_dir": str(self.dir), "argv": list(self.argv)}

    def _record(self) -> dict:
        return self.to_dict()

    def _persist(self) -> None:
        """Write job.json. The snapshot is taken inside the persist lock, so the last writer always
        writes the newest state; ``_lock`` itself is never held during the fsync."""
        try:
            with self._persist_lock:
                _write_json_atomic(self.dir / "job.json", self._record())
        except OSError as exc:
            LOG.error("cannot write job %s state: %s", self.id, _one_line(exc))

    def _append_event(self, event: dict) -> None:
        record = {"mono_s": round(boottime(), 3), "at": utc_iso()}
        record.update(event)
        try:
            _append_ndjson(self.events_path, record)
        except OSError:
            pass

    def _publish(self, line: str | None = None) -> None:
        """The SSE ``job`` event. Snapshot and publish are one step under the lock: the fields
        belong together and an older state is never published after a newer one."""
        with self._lock:
            data = {"id": self.id, "kind": self.kind, "state": self.state,
                    "exit_code": self.exit_code, "waiting_for": self.waiting_for}
            if line is not None:
                data["line"] = line
            try:
                self.app.publish("job", data)
            except Exception:
                pass

    # state machine
    def set_state(self, state: str, *, exit_code=_UNSET, waiting_for=_UNSET) -> None:
        if state not in JOB_STATES:
            raise ValueError(f"unknown job state {state!r}")
        with self._lock:
            if self.state in TERMINAL_STATES and state != self.state:
                return
            self.state = state
            if exit_code is not _UNSET:
                self.exit_code = exit_code
            if waiting_for is not _UNSET:
                self.waiting_for = waiting_for
            if state in TERMINAL_STATES:
                self.ended_at = utc_iso()
                self.waiting_for = None
        self._persist()
        self._append_event({"type": "state", "state": self.state})
        LOG.info("job %s (%s) %s", self.id, self.kind, self.state)
        self._publish()

    def waiting(self, for_what: str) -> None:
        self.set_state("waiting_input", waiting_for=for_what)

    def set_result(self, result) -> None:
        with self._lock:
            self.result = copy.deepcopy(result)
        self._persist()
        self._append_event({"type": "result"})
        self._publish()

    # process
    def start(self) -> None:
        with self._lock:
            skip = self._cancel_requested or self.state in TERMINAL_STATES
        if skip:
            # cancelled between JobManager.start()'s registration and this Popen (STOP/C9)
            self._finished.set()
            self.manager.release_locks(self)
            return
        try:
            self._proc = subprocess.Popen(
                self.argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, cwd=str(self.dir),
                env=self.manager.tool_env(self.env), start_new_session=True)
        except OSError as exc:
            self.set_state("failed")
            self.set_result({"error": f"cannot start {self.argv[0]}: {exc}"})
            raise ApiError(500, "spawn_failed", f"cannot start {self.argv[0]}: {exc}") from None
        with self._lock:
            self.started_at = utc_iso()
        LOG.info("job %s (%s) running: %s", self.id, self.kind, " ".join(self.argv))
        self.set_state("running")
        self._reader = threading.Thread(target=self._read_output, name=f"job-{self.id}-out", daemon=True)
        self._waiter = threading.Thread(target=self._wait, name=f"job-{self.id}", daemon=True)
        self._reader.start()
        self._waiter.start()

    def _read_output(self) -> None:
        assert self._proc is not None and self._proc.stdout is not None
        try:
            with open(self.console_path, "ab", buffering=0) as console:
                for raw in self._proc.stdout:
                    console.write(raw)
                    line = raw.decode("utf-8", "replace").rstrip("\r\n")
                    self._append_event({"type": "line", "line": line})
                    self._publish(line)
                    if self.on_line is not None:
                        try:
                            self.on_line(self, line)
                        except Exception as exc:
                            LOG.error("job %s on_line failed: %s", self.id, _one_line(exc))
        except (OSError, ValueError) as exc:
            LOG.error("job %s console reader: %s", self.id, _one_line(exc))

    def _wait(self) -> None:
        assert self._proc is not None
        code = self._proc.wait()
        if self._reader is not None:
            self._reader.join(timeout=5.0)
        with self._lock:
            cancelled = bool(self._cancel_requested or code == 130 or code == -signal.SIGINT)
            self.cancelled = cancelled
            self.exit_code = code
        # The locks and on_exit finish before the terminal state becomes visible: a client that
        # reacts to the terminal event must never see a 409 from this job's own locks, and on_exit
        # still reads exit_code/cancelled (the state itself is still running/waiting_input).
        try:
            self.manager.release_locks(self)
        except Exception as exc:
            LOG.error("job %s lock release failed: %s", self.id, _one_line(exc))
        try:
            if self.on_exit is not None:
                self.on_exit(self)
        except Exception as exc:
            LOG.error("job %s on_exit failed: %s", self.id, _one_line(exc))
        self.set_state(exit_state(code, cancelled), exit_code=code)
        self._finished.set()

    # cancellation (SIGINT, SIGTERM after 10 s, SIGKILL after 20 s)
    def cancel(self, reason: str = "cancelled") -> bool:
        with self._lock:
            if self.state in TERMINAL_STATES or self._cancel_requested:
                return False
            self._cancel_requested = True
            self.cancelled = True
            proc = self._proc
        if self.motion or "motion" in self.locks:
            try:
                self.app.motion_stop()
            except Exception as exc:
                LOG.error("STOP during cancel of %s: %s", self.id, _one_line(exc))
        self._append_event({"type": "cancel", "reason": reason})
        if proc is None:
            self.set_state("cancelled")
            self._finished.set()
            return True
        self._signal_group(signal.SIGINT)
        threading.Thread(target=self._escalate, name=f"job-{self.id}-cancel", daemon=True).start()
        return True

    def _signal_group(self, sig: int) -> None:
        proc = self._proc
        if proc is None or proc.poll() is not None:
            return
        try:
            os.killpg(proc.pid, sig)
        except (ProcessLookupError, PermissionError):
            pass

    def _escalate(self) -> None:
        grace = max(0.0, float(self.app.config.job_cancel_grace_s))
        total = max(grace, float(self.app.config.job_kill_after_s))
        if self._finished.wait(grace):
            return
        self._signal_group(signal.SIGTERM)
        if self._finished.wait(max(0.0, total - grace)):
            return
        self._signal_group(signal.SIGKILL)

    def console_text(self, limit: int = 1 << 20) -> str:
        try:
            data = self.console_path.read_bytes()
        except OSError:
            return ""
        return data[-limit:].decode("utf-8", "replace")


class JobManager:
    """Runs dragon-* commands in their own process groups; prunes old job directories."""

    def __init__(self, app: "App"):
        self.app = app
        self.root = app.paths.jobs
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._jobs: dict[str, Job] = {}
        self._load_existing()
        self.prune()

    def new_id(self) -> str:
        while True:
            job_id = time.strftime("%Y%m%dT%H%M%S", time.gmtime()) + "-" + uuid.uuid4().hex[:4]
            if not (self.root / job_id).exists() and job_id not in self._jobs:
                return job_id

    def _load_existing(self) -> None:
        for entry in sorted(self.root.iterdir()):
            if not entry.is_dir():
                continue
            _tidy_temp_files(entry / "job.json")
            try:
                record = json.loads((entry / "job.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(record, dict):
                continue
            try:
                job = Job(self, record.get("kind") or "unknown", job_id=entry.name,
                          create=False, record=record)
            except Exception:
                continue
            job.input_actions = {}
            job.on_line = job.on_exit = None
            self._jobs[job.id] = job
            if job.state not in TERMINAL_STATES:
                job.state = "failed"
                job.ended_at = utc_iso()
                job.result = {"note": "the server restarted while this job was running"}
                job._persist()

    def tool_env(self, extra: dict | None = None) -> dict:
        env = os.environ.copy()
        bin_dir = str(self.app.config.bin_dir)
        env["PATH"] = bin_dir + os.pathsep + env.get("PATH", "")
        env.setdefault("PYTHONUNBUFFERED", "1")
        for key, value in (extra or {}).items():
            if value is None:
                env.pop(key, None)
            else:
                env[str(key)] = str(value)
        return env

    def start(self, kind: str, argv, params=None, *, locks=(), env=None, input_actions=None,
              on_line=None, on_exit=None, output_dir=None, motion=False) -> Job:
        locks = tuple(locks)
        job = Job(self, kind, argv, params, locks, env, input_actions, on_line, on_exit,
                  output_dir, motion=bool(motion))
        acquired = []
        for name in locks:
            if self.app.locks.acquire(name, f"{kind} {job.id}"):
                acquired.append(name)
                continue
            for held in acquired:
                self.app.locks.release(held, f"{kind} {job.id}")
            shutil.rmtree(job.dir, ignore_errors=True)
            holder = self.app.locks.holder(name) or "another action"
            raise ApiError(409, LOCK_CODES[name], LOCK_WORDS[name].format(holder=holder))
        with self._lock:
            self._jobs[job.id] = job
        try:
            job.start()
        except Exception:
            for name in locks:
                self.app.locks.release(name, f"{kind} {job.id}")
            raise
        return job

    def release_locks(self, job: Job) -> None:
        for name in job.locks:
            self.app.locks.release(name, f"{job.kind} {job.id}")

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            return self._jobs.get(job_id)

    def list(self, active: bool = False) -> list[Job]:
        with self._lock:
            jobs = list(self._jobs.values())
        if active:
            jobs = [job for job in jobs if job.state not in TERMINAL_STATES]
        return sorted(jobs, key=lambda job: (job.started_at or job.created_at, job.id), reverse=True)

    def active(self) -> list[Job]:
        return self.list(active=True)

    def summary(self, limit: int = 20) -> list[dict]:
        jobs = self.list()
        active = [job for job in jobs if job.state not in TERMINAL_STATES]
        recent = [job for job in jobs if job.state in TERMINAL_STATES][:limit]
        return [{"id": job.id, "kind": job.kind, "state": job.state}
                for job in active + recent]

    def prune(self, max_age_days: int | None = None) -> int:
        days = self.app.config.job_keep_days if max_age_days is None else max_age_days
        cutoff = time.time() - days * 86400
        removed = 0
        with self._lock:
            jobs = dict(self._jobs)
        for entry in list(self.root.iterdir()):
            if not entry.is_dir():
                continue
            job = jobs.get(entry.name)
            if job is not None and job.state not in TERMINAL_STATES:
                continue
            ended = None
            try:
                record = json.loads((entry / "job.json").read_text(encoding="utf-8"))
                ended = parse_iso(record.get("ended_at") or record.get("started_at"))
            except (OSError, ValueError):
                ended = None
            if ended is None:
                try:
                    ended = entry.stat().st_mtime
                except OSError:
                    continue
            if ended < cutoff:
                shutil.rmtree(entry, ignore_errors=True)
                with self._lock:
                    self._jobs.pop(entry.name, None)
                removed += 1
        if removed:
            LOG.info("pruned %d job director%s older than %d days", removed,
                     "y" if removed == 1 else "ies", days)
        return removed


# --- alerts -----------------------------------------------------------------------------------------

class AlertHub:
    """In-app alerts: SSE event plus an append-only alerts.ndjson."""

    def __init__(self, app: "App"):
        self.app = app
        self._lock = threading.RLock()
        self._ring: deque[dict] = deque(maxlen=500)
        self._next_id = 1
        self._unread = 0
        self._load()

    def _load(self) -> None:
        try:
            lines = self.app.paths.alerts_file.read_text(encoding="utf-8").splitlines()
        except OSError:
            return
        for line in lines[-500:]:
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if not isinstance(record, dict):
                continue
            self._ring.append(record)
            try:
                self._next_id = max(self._next_id, int(record.get("id") or 0) + 1)
            except (TypeError, ValueError):
                pass

    def raise_alert(self, kind: str, message: str, level: str = "warn") -> dict:
        with self._lock:
            record = {"id": self._next_id, "kind": str(kind), "message": str(message),
                      "level": str(level), "at": utc_iso(), "mono_s": round(boottime(), 3)}
            self._next_id += 1
            self._ring.append(record)
            self._unread += 1
            try:
                _append_ndjson(self.app.paths.alerts_file, record)
            except OSError as exc:
                LOG.error("cannot append alert: %s", _one_line(exc))
        try:
            self.app.publish("alert", record)
        except Exception:
            pass
        LOG.warning("alert %s: %s", kind, _one_line(message))
        return record

    def recent(self, limit: int = 50) -> list[dict]:
        with self._lock:
            items = list(self._ring)
        return items[-limit:] if limit > 0 else []

    def unread(self) -> int:
        with self._lock:
            return self._unread

    def mark_read(self) -> int:
        with self._lock:
            count = self._unread
            self._unread = 0
        return count


# --- SSE --------------------------------------------------------------------------------------------

_CLOSE = object()          # SSE "server is closing" sentinel (distinct from a keepalive timeout)


class Subscription:
    def __init__(self, events: queue.Queue):
        self.queue = events

    def get(self, timeout: float):
        try:
            return self.queue.get(timeout=timeout)
        except queue.Empty:
            return None


class EventHub:
    """Numbered SSE events with a replay ring and per-client queues."""

    def __init__(self, replay: int = SSE_REPLAY_EVENTS):
        self._lock = threading.RLock()
        self._next_id = 1
        self._ring: deque[dict] = deque(maxlen=replay)
        self._subscribers: set[queue.Queue] = set()
        self._closed = False

    def publish(self, event: str, data) -> int:
        payload = json.dumps(data, separators=(",", ":"), default=str)
        with self._lock:
            if self._closed:
                return 0
            entry = {"id": self._next_id, "event": str(event), "data": payload}
            self._next_id += 1
            self._ring.append(entry)
            for events in self._subscribers:
                self._offer(events, entry)
        return entry["id"]

    def _offer(self, events: queue.Queue, entry: dict) -> None:
        while True:
            try:
                events.put_nowait(entry)
                return
            except queue.Full:
                try:
                    events.get_nowait()
                except queue.Empty:
                    return

    def subscribe(self, last_id: int | None = None) -> Subscription:
        """A fresh client (no Last-Event-ID) gets new events only; a reconnect gets the gap."""
        events: queue.Queue = queue.Queue(maxsize=1024)
        with self._lock:
            if last_id is not None:
                for entry in self._ring:
                    if entry["id"] > last_id:
                        events.put_nowait(entry)
            self._subscribers.add(events)
        return Subscription(events)

    def client_count(self) -> int:
        """Open /api/events streams (the wave-2 modules poll MCP only while a page is open)."""
        with self._lock:
            return len(self._subscribers)

    def unsubscribe(self, subscription: Subscription | queue.Queue) -> None:
        events = subscription.queue if isinstance(subscription, Subscription) else subscription
        with self._lock:
            self._subscribers.discard(events)

    def close_all(self) -> None:
        with self._lock:
            self._closed = True
            queues = list(self._subscribers)
            self._subscribers.clear()
        for events in queues:
            try:
                events.put_nowait(_CLOSE)
            except queue.Full:
                pass

    @staticmethod
    def encode(entry: dict) -> bytes:
        if entry is None:
            return b""
        return (f"id: {entry['id']}\nevent: {entry['event']}\ndata: {entry['data']}\n\n").encode("utf-8")


# --- status -----------------------------------------------------------------------------------------

class StatusService:
    """Builds /api/status every 5 s, publishes it and raises the heat/storage/travel alerts."""

    def __init__(self, app: "App"):
        self.app = app
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._heat = False
        self._throttle_seen: set[str] = set()
        self._storage_low = False
        self._buffer_low = False
        self._clock_alerted = False

    def start(self) -> None:
        self.tick()
        self._thread = threading.Thread(target=self._run, name="status", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)

    def _run(self) -> None:
        while not self._stop.wait(self.app.config.status_interval_s):
            try:
                self.tick()
            except Exception as exc:
                LOG.error("status tick failed: %s", _one_line(exc))

    def tick(self) -> None:
        app = self.app
        app.refresh_clock(force=False)
        app.cpu.sample()
        app.usb.sample()
        # never blocks for longer than the wait: a hung SSD must not stop the status events (H12)
        app.storage.sample(wait_s=STORAGE_TICK_WAIT_S)
        app.travel.check_alerts(app.alert)
        self._check_heat()
        self._check_storage()
        self._check_clock()
        self.publish_current()

    def publish_current(self) -> None:
        self.app.publish("status", self.build())

    def build(self) -> dict:
        app = self.app
        status = {
            # "tz" is the site zone the app stamps alert times and the strip clock in; the clock's
            # own "ok"/"detail" stay as ClockChecker sampled them.
            "clock": {**app.clock_status(), "tz": site_timezone()},
            "cpu": app.cpu.status(),
            "storage": app.storage.status(),
            "usb": app.usb.status(),
            "travel": app.travel.status(),
            "mount": app.indi.mount_view(),
            "ekos": None,
            "phd2": None,
            "jobs": app.jobs.summary(),
            "locks": app.locks.snapshot(),
            "alerts_unread": app.alerts.unread(),
            "at": utc_iso(),
            "mono_s": round(app.boot(), 3),
        }
        with app._providers_lock:
            providers = list(app._providers.items())
        for name, provider in providers:
            try:
                status[name] = provider()
            except Exception as exc:
                LOG.error("status provider %s failed: %s", name, _one_line(exc))
        # The Tonight checklist reads the providers above; mount_view already carries the Sync Ekos
        # validity (3.2). Both are cheap and never touch the disk.
        try:
            status["night"] = night_status(app, status)
        except Exception as exc:
            LOG.error("night status failed: %s", _one_line(exc))
        return status

    def _check_heat(self) -> None:
        cpu = self.app.cpu.status()
        temp = cpu.get("temp_c")
        if temp is not None:
            if temp >= self.app.config.heat_alert_c and not self._heat:
                self._heat = True
                self.app.alert("heat", f"CPU {temp:.1f} C: add the heatsink/fan, keep the Pi shaded")
            elif temp < self.app.config.heat_rearm_c:
                self._heat = False
        flags = set(cpu.get("flags") or [])
        new = flags - self._throttle_seen
        if new:
            self._throttle_seen |= flags
            self.app.alert("throttle", "new throttle flags: " + ", ".join(sorted(new)))

    def _check_storage(self) -> None:
        value = self.app.storage.status()
        free_gb = value.get("free_gb")
        if str(self.app.config.ssd_root) == str(value.get("root")):
            if free_gb is not None:
                if free_gb < self.app.config.low_storage_gb and not self._storage_low:
                    self._storage_low = True
                    self.app.alert("storage", f"SSD: only {free_gb:.0f} GB free")
                elif free_gb >= self.app.config.low_storage_gb + 5:
                    self._storage_low = False
        else:
            hours = value.get("buffer_hours")
            if hours is not None:
                if hours < self.app.config.low_buffer_hours and not self._buffer_low:
                    self._buffer_low = True
                    self.app.alert("storage", f"buffer: {hours:.1f} h left on the SD card")
                elif hours >= self.app.config.low_buffer_hours + 1:
                    self._buffer_low = False

    def _check_clock(self) -> None:
        clock = self.app.clock_status()
        if not clock.get("ok"):
            if not self._clock_alerted:
                self._clock_alerted = True
                # Name the button in the app first; the tools named in clock.detail are not in the
                # user's hand in the field. The detail stays in GET /api/status for diagnosis.
                self.app.alert("clock", "clock not set: Tonight → Set Pi clock")
        else:
            self._clock_alerted = False


# --- HTTP -------------------------------------------------------------------------------------------

class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "adp-app"
    sys_version = ""

    @property
    def app(self) -> "App":
        return self.server.app

    def log_message(self, fmt, *args):  # one line per request is emitted by _dispatch
        pass

    # verbs
    def do_GET(self):
        self._dispatch("GET")

    def do_HEAD(self):
        self._dispatch("HEAD")

    def do_POST(self):
        self._dispatch("POST")

    def do_PUT(self):
        self.close_connection = True
        self._send_json(405, ApiError(405, "method_not_allowed", "method not allowed").payload())

    def do_DELETE(self):
        self.close_connection = True
        self._send_json(405, ApiError(405, "method_not_allowed", "method not allowed").payload())

    # dispatch
    def parse_request(self) -> bool:
        """Every request, including verbs this handler does not implement, must name this app.

        A foreign or missing Host is refused here (421 ``bad_host``) before any routing, static
        file or JSON body is looked at: a DNS-rebound page cannot reach the API or the UI.
        """
        if not super().parse_request():
            return False
        try:
            self.app.check_host(self.headers.get("Host"))
        except ApiError as exc:
            self.close_connection = True
            LOG.info("%s %s -> %d (bad Host) from %s", self.command, self.path, exc.status,
                     self.client_address[0])
            self._send_json(exc.status, exc.payload())
            return False
        return True

    def send_error(self, code, message=None, explain=None):
        """Built-in errors (bad request line, unsupported method) carry the safety headers too."""
        text = message or self.responses.get(int(code), ("error", ""))[0]
        body = b"" if getattr(self, "command", None) == "HEAD" \
            else f"{code} {text}\n".encode("utf-8")
        self.close_connection = True
        LOG.warning("%s %s -> %d %s", getattr(self, "command", "-"), getattr(self, "path", "-"),
                    int(code), text)
        try:
            self._send(int(code), body, "text/plain; charset=utf-8", head=(body == b""))
        except OSError:
            pass

    def _dispatch(self, method: str) -> None:
        started = time.monotonic()
        status = 0
        parsed = urlsplit(self.path)
        path = unquote(parsed.path) or "/"
        if len(path) > 1 and path.endswith("/"):
            path = path.rstrip("/") or "/"
        try:
            if path == "/api" or path.startswith("/api/"):
                status = self._api(method, path, parsed.query)
            else:
                status = self._static(method, path)
        except ApiError as exc:
            status = exc.status
            self._send_json(exc.status, exc.payload())
        except (BrokenPipeError, ConnectionResetError):
            status = 0
        except Exception as exc:
            LOG.error("unhandled error on %s %s: %r", method, path, exc)
            status = 500
            try:
                self._send_json(500, {"error": {"code": "internal_error",
                                                "message": "internal server error",
                                                "exit_code": None, "detail": {}}})
            except OSError:
                pass
        finally:
            if status:
                LOG.info("%s %s -> %d (%.0f ms) from %s", method, path, status,
                         1000.0 * (time.monotonic() - started), self.client_address[0])

    def _api(self, method: str, path: str, query_string: str) -> int:
        app = self.app
        body = self._read_body() if method == "POST" else b""
        route, params = app.resolve(method, path)
        payload = self._parse_json(body) if method == "POST" else {}
        request = Request(method, path, params, parse_qs(query_string), payload,
                          self.headers, self.client_address[0], body)
        if method == "POST":
            app.check_origin(request)
        if route.gate and not app.clock_ok():
            raise ApiError(409, "clock_not_set", "set the Pi clock first")
        if route.lock:
            with app.locks.hold(route.lock, f"{method} {path}"):
                result = route.handler(request)
        else:
            result = route.handler(request)
        if isinstance(result, SseStream):
            self._stream_sse(result)
            return 200
        if isinstance(result, Response):
            return self._send(result.status, result.body, result.content_type, result.headers)
        if isinstance(result, tuple) and len(result) == 2:
            status, obj = result
            if isinstance(obj, Response):
                return self._send(obj.status, obj.body, obj.content_type, obj.headers)
            return self._send_json(int(status), obj)
        if isinstance(result, dict):
            return self._send_json(200, result)
        raise ApiError(500, "internal_error", "handler returned an unsupported value")

    def _read_body(self) -> bytes:
        length = self.headers.get("Content-Length")
        if not length:
            return b""
        try:
            count = int(length)
        except ValueError:
            self.close_connection = True
            raise ApiError(400, "bad_request", "bad Content-Length") from None
        if count < 0 or count > MAX_BODY_BYTES:
            self.close_connection = True
            raise ApiError(400, "bad_request", "request body too large")
        data = self.rfile.read(count)
        if len(data) != count:
            self.close_connection = True
            raise ApiError(400, "bad_request", "incomplete request body")
        return data

    def _parse_json(self, body: bytes) -> dict:
        if not body:
            return {}
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "application/json":
            raise ApiError(400, "bad_request", "JSON body required (Content-Type: application/json)")
        try:
            value = json.loads(body.decode("utf-8"), parse_constant=_reject_json_constant)
        except (UnicodeDecodeError, ValueError) as exc:
            raise ApiError(400, "bad_request", f"bad JSON: {exc}") from None
        if not isinstance(value, dict):
            raise ApiError(400, "bad_request", "JSON body must be an object")
        return value

    def _static(self, method: str, path: str) -> int:
        if method not in ("GET", "HEAD"):
            self.close_connection = True
            raise ApiError(405, "method_not_allowed", "method not allowed")
        root = self.app.static_root()
        if root is None:
            raise ApiError(404, "not_found", "no static files installed")
        root = Path(root).resolve()
        rel = path.lstrip("/")
        if "\x00" in rel:
            raise ApiError(404, "not_found", "no such file")
        try:
            target = (root / rel).resolve()
            target.relative_to(root)
        except (OSError, ValueError):
            raise ApiError(404, "not_found", f"no such file: /{rel}") from None
        if target.is_dir():
            target = target / "index.html"
        if not target.is_file() and not Path(rel).suffix:
            target = root / "index.html"  # single-page app fallback
        if not target.is_file():
            raise ApiError(404, "not_found", f"no such file: /{rel}")
        try:
            data = target.read_bytes()
        except OSError:
            raise ApiError(404, "not_found", f"no such file: /{rel}") from None
        ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        headers = {"Cache-Control": "no-cache"}
        return self._send(200, data, ctype, headers, head=(method == "HEAD"))

    def _send_json(self, status: int, obj) -> int:
        body = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        return self._send(status, body, "application/json; charset=utf-8")

    def _send(self, status: int, body: bytes, content_type: str, headers=None,
              head: bool = False) -> int:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        given = {str(name).lower() for name in (headers or {})}
        if "cache-control" not in given:
            # A static response already supplies its own single "no-cache" (F13); adding a second
            # directive here made browsers see both "no-store" and "no-cache" on the same reply.
            self.send_header("Cache-Control", "no-store")
        for name, value in SECURITY_HEADERS:
            if name.lower() not in given:
                self.send_header(name, value)
        for name, value in (headers or {}).items():
            self.send_header(str(name), str(value))
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        if not head and body:
            self.wfile.write(body)
        return status

    def _stream_sse(self, stream: SseStream) -> None:
        app = self.app
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.send_header("X-Accel-Buffering", "no")
        for name, value in SECURITY_HEADERS:
            self.send_header(name, value)
        self.end_headers()
        self.close_connection = True
        try:
            self.wfile.write(b"retry: 3000\n\n")
            self.wfile.flush()
            while True:
                entry = stream.subscription.get(app.config.sse_keepalive_s)
                if entry is _CLOSE:
                    break
                if entry is None:
                    self.wfile.write(b": keepalive\n\n")
                else:
                    self.wfile.write(EventHub.encode(entry))
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            app.events.unsubscribe(stream.subscription)


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, handler, app: "App"):
        self.app = app
        super().__init__(address, handler)


def shutdown_body(parsed: dict | None, exit_code: int | None, fallback: str = "") -> dict:
    """The section 5.10 shape from dragon-shutdown's JSON (T3 uses mounted/command, not ssd_mounted/comm)."""
    raw = parsed if isinstance(parsed, dict) else {}
    holders = []
    for item in raw.get("holders") or []:
        if not isinstance(item, dict):
            continue
        holders.append({"pid": item.get("pid"),
                        "comm": item.get("comm") or item.get("command") or ""})
    mounted = raw.get("ssd_mounted")
    if mounted is None:
        mounted = raw.get("mounted")
    body = {"ssd_mounted": mounted, "holders": holders, "exit_code": exit_code}
    for key in ("mount", "fstype", "rtc", "umount", "poweroff", "powering_off"):
        if key in raw:
            body[key] = raw[key]
    if fallback:
        body["error"] = fallback
    elif raw.get("error"):
        body["error"] = raw["error"]
    return body


# --- App --------------------------------------------------------------------------------------------

class App:
    """The server core; see the module docstring for the plugin API."""

    def __init__(self, config: Config | None = None, *, boottime_fn=None):
        self.config = config or Config.from_env()
        self._boottime = boottime_fn or boottime
        self.paths = Paths(Path(self.config.state_dir))
        self.paths.ensure()
        self.state = StateStore(self.paths.state_file)
        self.events = EventHub()
        self.locks = LockManager()
        self.clock = ClockChecker(self.config)
        self._clock_lock = threading.RLock()
        self._clock_status = {"ok": False, "detail": "clock not checked yet"}
        self._clock_at = 0.0
        self.cpu = CpuSampler(self.config)
        self.storage = StorageSampler(self.config)
        self.usb = UsbMonitor(self.config, self.state, boot_id=self.clock.boot_id, alert=self.alert)
        self._travel_stop_hooks: list = []
        self._travel_probes: list = []
        self._mount_lst_source: str | None = None      # which LST the last HA read used (3.2)
        self.travel = Travel(self.state, self._boottime, on_change=self.notify_status,
                             boot_id=self.clock.boot_id,
                             activity=self._travel_activity_active,
                             stop=self._travel_stop_all,
                             ha=self._mount_ha,
                             ha_source=lambda: self._mount_lst_source,
                             moving=self._mount_moving)
        self.indi = IndiMonitor(self)
        self.jobs = JobManager(self)
        self.alerts = AlertHub(self)
        self._routes: list[Route] = []
        self._job_kinds: dict[str, object] = {}
        self._providers: dict[str, object] = {}
        self._providers_lock = threading.RLock()
        self._busy_checks: list = []
        self._stop_hooks: list = []
        self._servers: list[tuple[_Server, threading.Thread]] = []
        self._servers_lock = threading.Lock()
        self._pending_binds: list[tuple[str, int]] = []
        self._bind_retry: threading.Thread | None = None
        self._stop_event = threading.Event()     # wakes the bind-retry thread
        self.stop_signal: int | None = None      # the signal that asked for the shutdown
        # request_stop() runs in a signal handler: SimpleQueue.put() is reentrant, while
        # Event.set() takes a lock the interrupted main thread may hold inside wait().
        self._stop_requests: queue.SimpleQueue = queue.SimpleQueue()
        self._status: StatusService | None = None
        self._closed = False
        self._close_lock = threading.RLock()
        self._started = False
        # Motion gate: STOP and shutdown bump stop_seq; a press/step that captured the old value
        # must abort. close() sets closing and waits (bounded) for in-flight motion operations.
        self.stop_seq = 0
        self.closing = False
        self._stop_seq_lock = threading.Lock()
        self._motion_ops_lock = threading.Lock()
        self._motion_ops = 0
        self._motion_idle = threading.Event()
        self._motion_idle.set()
        self._register_core_routes()
        self._register_core_job_kinds()
        self._load_features()
        self._status = StatusService(self)

    # ---- plugin surface: routes, events, alerts, providers
    def route(self, method: str, pattern: str, handler, *, gate: bool = True,
              lock: str | None = None) -> None:
        if lock is not None and lock not in LOCK_WORDS:
            raise ValueError(f"unknown lock {lock!r}")
        method = method.upper()
        for existing in self._routes:
            if existing.method == method and existing.pattern == pattern:
                # a wave-2 module deliberately extending a core route (GET /api/mount) lands here
                LOG.info("route %s %s re-registered; the later handler wins", method, pattern)
        self._routes.append(Route(method, pattern, _compile_pattern(pattern), handler, gate, lock))

    def resolve(self, method: str, path: str) -> tuple[Route, dict]:
        path_matched = False
        for route in reversed(self._routes):
            match = route.regex.match(path)
            if not match:
                continue
            path_matched = True
            if route.method == method:
                return route, match.groupdict()
        if path_matched:
            raise ApiError(405, "method_not_allowed", "method not allowed")
        raise ApiError(404, "not_found", f"no route for {path}")

    def publish(self, event: str, data) -> int:
        return self.events.publish(event, data)

    def alert(self, kind: str, message: str, level: str = "warn") -> dict:
        return self.alerts.raise_alert(kind, message, level)

    def usb_dead(self) -> bool:
        """True while every USB device is gone (UsbMonitor; the cure is a reboot)."""
        return self.usb.dead()

    def status_provider(self, name: str, fn) -> None:
        with self._providers_lock:
            self._providers[str(name)] = fn

    def status_value(self, name: str):
        """One status provider's current value (None when not registered or when it raises)."""
        with self._providers_lock:
            provider = self._providers.get(str(name))
        if provider is None:
            return None
        try:
            return provider()
        except Exception as exc:
            LOG.error("status provider %s failed: %s", name, _one_line(exc))
            return None

    def stop_hook(self, fn) -> None:
        """Register ``fn()``; called by POST /api/stop and at server exit (after MOTION Off is sent).

        A wave-2 module uses it to stop an in-flight hold press and clear its own state.
        """
        self._stop_hooks.append(fn)

    def _run_stop_hooks(self) -> None:
        for hook in list(self._stop_hooks):
            try:
                hook()
            except Exception as exc:
                LOG.error("stop hook failed: %s", _one_line(exc))

    def add_travel_stop_hook(self, name: str, fn) -> None:
        """Register one travel auto-stop hook (F6).

        ``fn()`` stops one activity and returns ``{"stopped": bool, "detail": str}``; it must be
        idempotent and must not raise for "nothing running" (a real failure may raise and is
        recorded as not stopped). Hooks run in registration order at the travel deadline.
        """
        self._travel_stop_hooks.append((str(name), fn))

    def add_travel_activity_probe(self, name: str, fn) -> None:
        """Register ``fn() -> bool``: True while a sequence or guiding is active (F6)."""
        self._travel_probes.append((str(name), fn))

    def _travel_activity_active(self) -> bool:
        for name, probe in list(self._travel_probes):
            try:
                if probe():
                    return True
            except Exception as exc:
                LOG.error("travel activity probe %s failed: %s", name, _one_line(exc))
        return False

    def _mount_moving(self) -> bool:
        """True while a W/E press is On (the travel's HA-jump guard counts it as platform motion)."""
        motion = (self.indi.mount_view() or {}).get("motion") or {}
        return "On" in (motion.get("west"), motion.get("east"))

    def _mount_ha(self) -> float | None:
        """The mount's hour angle in hours (``LST - RA``): the travel's mount basis (3.2).

        ``LST`` is the driver's ``TIME_LST`` when it publishes one (``lst_source: "driver"``); the
        E4's ``indi_lx200_OnStep`` does not (measured 2026-11-18), so the local sidereal time is
        computed from the UTC clock and ``status.site``'s longitude (``lst_source: "computed"``).
        None while the mount is unreachable, no ``RA`` is readable, or no site is known: the travel
        then falls back to the clock estimate. Both values come from the monitor's cache: this
        runs inside ``GET /api/status``, which must not wait for the INDI connection."""
        ra_h, lst_h = self.indi.ra_lst()
        if ra_h is None:
            return None
        source = "driver"
        if lst_h is None:
            site = self.status_value("site")
            try:
                lon_east = float((site or {}).get("lon"))
            except (TypeError, ValueError):
                return None
            lst_h = lst_from_clock(time.time(), lon_east)
            source = "computed"
        self._mount_lst_source = source
        return (lst_h - ra_h) % 24.0

    def _travel_stop_all(self) -> list[dict]:
        results = []
        for name, hook in list(self._travel_stop_hooks):
            try:
                result = hook()
            except Exception as exc:
                LOG.error("travel stop hook %s failed: %s", name, _one_line(exc))
                result = {"stopped": False, "detail": f"failed: {_one_line(exc)}"}
            if not isinstance(result, dict):
                result = {"stopped": bool(result), "detail": ""}
            result = dict(result)
            result["name"] = name
            results.append(result)
        return results

    def busy_check(self, fn) -> None:
        """Register ``fn() -> str|None``; a reason refuses POST /api/shutdown (409)."""
        self._busy_checks.append(fn)

    def job_kind(self, kind: str, starter) -> None:
        if kind in self._job_kinds:
            raise ValueError(f"job kind {kind!r} already registered")
        self._job_kinds[str(kind)] = starter

    # ---- clock
    def boot(self) -> float:
        return self._boottime()

    def refresh_clock(self, force: bool = True) -> None:
        with self._clock_lock:
            if not force and time.monotonic() - self._clock_at < self.config.clock_interval_s:
                return
        # chronyc may take seconds: sample outside the status lock so the gate never blocks.
        try:
            status = self.clock.sample()
        except Exception as exc:
            status = {"ok": False, "detail": f"clock check failed: {_one_line(exc)}"}
        with self._clock_lock:
            self._clock_status = status
            self._clock_at = time.monotonic()

    def clock_status(self) -> dict:
        with self._clock_lock:
            return dict(self._clock_status)

    def clock_ok(self) -> bool:
        return bool(self.clock_status().get("ok"))

    # ---- motion gate (every press/step in a feature module goes through these)
    def _bump_stop_seq(self) -> int:
        with self._stop_seq_lock:
            self.stop_seq += 1
            return self.stop_seq

    def motion_allowed(self, seq_at_start) -> bool:
        """False when STOP or shutdown happened after ``seq_at_start`` was captured.

        A motion path captures ``seq = app.stop_seq`` when its request arrives and calls this
        immediately before every press/pulse/On and on every poll iteration; on False it sends
        MOTION Off and aborts, so a press that started before or during STOP never moves.
        """
        if self.closing:
            return False
        with self._stop_seq_lock:
            return self.stop_seq == seq_at_start

    @contextmanager
    def motion_op(self):
        """Count one in-flight motion operation (a hold press, a step) for close()'s final Off."""
        with self._motion_ops_lock:
            self._motion_ops += 1
            self._motion_idle.clear()
        try:
            yield
        finally:
            with self._motion_ops_lock:
                self._motion_ops = max(0, self._motion_ops - 1)
                if self._motion_ops == 0:
                    self._motion_idle.set()

    def motion_ops_active(self) -> int:
        """How many motion operations (hold presses, steps) are in flight right now."""
        with self._motion_ops_lock:
            return self._motion_ops

    # ---- mounts and motion
    def bin(self, name: str) -> str:
        return str(Path(self.config.bin_dir) / name)

    def static_root(self) -> Path | None:
        if self.config.static_dir:
            return Path(self.config.static_dir)
        installed = Path(DEFAULT_STATIC_INSTALLED)
        if installed.is_dir():
            return installed
        repo = Path(__file__).resolve().parent / "app"
        if repo.is_dir():
            return repo
        return None

    def motion_stop(self) -> dict:
        """MOTION_WEST=Off + MOTION_EAST=Off directly over INDI; returns the readback."""
        result = self.indi.motion_off()
        if result is None:
            result = self._motion_stop_direct()
        if result is None:
            raise ApiError(503, "indi_unreachable",
                           "INDI unreachable: MOTION_WEST/EAST were not sent")
        return result

    def _motion_stop_direct(self) -> dict | None:
        client = None
        try:
            client = adp_indi.IndiClient(self.config.indi_host, self.config.indi_port, timeout=3.0)
            client.send("<getProperties version='1.7'/>")
            try:
                client.wait_until(lambda: client.prop(self.config.mount_device, MOTION_PROP) is not None,
                                  1.5, "mount motion properties")
            except adp_indi.IndiError:
                pass
            before = client.updates(self.config.mount_device, MOTION_PROP)
            client.new_vector(self.config.mount_device, MOTION_PROP, "Switch",
                              {"MOTION_WEST": "Off", "MOTION_EAST": "Off"})
            confirmed = False
            deadline = time.monotonic() + MOTION_READBACK_S
            while True:
                if client.updates(self.config.mount_device, MOTION_PROP) > before:
                    confirmed = True
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                try:
                    client.pump(min(remaining, 0.1))
                except (adp_indi.IndiError, OSError):
                    break
            prop = client.prop(self.config.mount_device, MOTION_PROP)
            values = prop["values"] if prop else {}
            # No motion property on this link: the driver is not connected to the mount, or the
            # server took the connection and never answered. The Off was written, no more is known.
            return {"motion": {"west": values.get("MOTION_WEST"),
                               "east": values.get("MOTION_EAST")},
                    "reachable": bool(prop), "readback": bool(confirmed and prop),
                    "detail": None if prop else self.indi.mount_view().get("detail")}
        except Exception as exc:
            LOG.error("STOP: INDI unreachable (%s): MOTION_WEST/EAST were not sent", _one_line(exc))
            return None
        finally:
            if client is not None:
                try:
                    client.close()
                except Exception:
                    pass

    def clear_arm(self) -> None:
        self.state.delete(ARM_STATE_KEY)

    def cancel_motion_jobs(self) -> list[str]:
        cancelled = []
        for job in self.jobs.active():
            if (job.motion or "motion" in job.locks) and job.cancel("STOP"):
                cancelled.append(job.id)
        return cancelled

    def notify_status(self) -> None:
        if self._status is None:
            return
        try:
            self._status.publish_current()
        except Exception as exc:
            LOG.error("status publish failed: %s", _one_line(exc))

    # ---- security
    def allowed_ports(self) -> set[int]:
        """Ports a Host/Origin may name: plain HTTP plus every port this app listens on."""
        ports = {80}
        if int(self.config.port) > 0:
            ports.add(int(self.config.port))
        for _, port in self.config.bind_targets():
            if int(port) > 0:
                ports.add(int(port))
        with self._servers_lock:
            for server, _ in self._servers:
                ports.add(int(server.server_address[1]))
        return ports

    def host_allowed(self, host_header) -> bool:
        """True for this server's own names (10.42.0.1, 127.0.0.1, localhost, ...) with a port we serve."""
        host = str(host_header or "").strip().lower()
        if not host:
            return False
        name, _, tail = host.rpartition(":")
        if name and tail.isdigit():
            port: int | None = int(tail)
        else:
            name, port = host, None
        allowed = {str(item).strip().lower() for item in self.config.hosts}
        if name not in allowed:
            return False
        return port is None or port in self.allowed_ports()

    def check_host(self, host_header) -> None:
        """Refuse a request addressed to a name this app does not serve (DNS rebinding, framing)."""
        if not self.host_allowed(host_header):
            raise ApiError(421, "bad_host",
                           f"refused: Host {str(host_header or '').strip()!r} is not an ADP address")

    def check_origin(self, request: Request) -> None:
        origin = (request.headers.get("Origin") or "").strip()
        if not origin:
            raise ApiError(403, "forbidden_origin", "cross-site request refused: missing Origin")
        parsed = urlsplit(origin)
        if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
            raise ApiError(403, "forbidden_origin", f"cross-site request refused: Origin {origin!r}")
        if not self.host_allowed(parsed.netloc):
            raise ApiError(403, "forbidden_origin", f"cross-site request refused: Origin {origin!r}")

    # ---- lifecycle
    def start(self) -> None:
        if self._started:
            return
        self._started = True
        self.paths.ensure()
        self.clear_arm()          # an arm from before a restart/reboot is never honoured
        self.refresh_clock(force=True)
        self.cpu.sample(force=True)
        self.usb.sample()
        self.storage.sample(force=True, wait_s=STORAGE_START_WAIT_S)   # bounded: a hung SSD
        self.jobs.prune()
        self.indi.start()
        try:
            readback = self.motion_stop()
            LOG.info("startup: MOTION_WEST/EAST Off (readback=%s, reachable=%s)",
                     readback.get("readback"), readback.get("reachable"))
        except ApiError as exc:
            LOG.warning("startup STOP could not confirm motion Off: %s", exc.message)
        if self.closing:
            return                # a stop signal during start-up: serve nothing, wait() returns
        if self._status is not None:
            self._status.start()
        self._start_servers()

    def _start_servers(self) -> None:
        errors = []
        pending = []
        for host, port in self.config.bind_targets():
            try:
                server = _Server((host, port), _Handler, self)
            except OSError as exc:
                errors.append(f"{host}:{port}: {exc}")
                pending.append((host, port))
                LOG.warning("cannot bind %s:%s: %s (will retry once the address exists)", host, port, exc)
                continue
            self._serve(server)
        if not self._servers:
            raise ApiError(500, "bind_failed", "cannot bind any address: " + "; ".join(errors))
        if pending:
            self._pending_binds = list(pending)
            self._bind_retry = threading.Thread(target=self._retry_binds, name="bind-retry", daemon=True)
            self._bind_retry.start()
        LOG.info("listening on %s", ", ".join(f"http://{host}:{port}" for host, port in self.addresses()))

    def _serve(self, server: "_Server") -> bool:
        with self._servers_lock:
            if self._closed:
                server.server_close()
                return False
            thread = threading.Thread(target=server.serve_forever,
                                      name=f"http-{server.server_address[0]}", daemon=True)
            self._servers.append((server, thread))
        thread.start()
        return True

    def _retry_binds(self) -> None:
        """Bind the addresses a boot-time hotspot may not have had yet; one log line per success."""
        while self._pending_binds and not self._closed:
            if self._stop_event.wait(max(0.01, float(self.config.bind_retry_s))):
                return
            for target in list(self._pending_binds):
                if self._closed:
                    return
                try:
                    server = _Server(target, _Handler, self)
                except OSError:
                    continue
                self._serve(server)
                try:
                    self._pending_binds.remove(target)
                except ValueError:
                    pass
                LOG.info("bind retry: now listening on http://%s:%s", *target)

    def addresses(self) -> list[tuple[str, int]]:
        with self._servers_lock:
            servers = list(self._servers)
        return [(str(server.server_address[0]), int(server.server_address[1]))
                for server, _ in servers]

    def request_stop(self, signum: int) -> None:
        """Ask for the shutdown from a signal handler: no logging, no locks, no clean-up here.

        The handler interrupts the main thread anywhere, also while it holds a lock ``close()``
        needs. ``wait()`` returns and its caller closes in normal context; until then ``closing``
        already refuses every press."""
        self.stop_signal = signum
        self.closing = True
        self._stop_requests.put(None)

    def wait(self) -> None:
        """Block until ``request_stop()`` or ``close()``."""
        self._stop_requests.get()
        self._stop_requests.put(None)        # keep the request for any other waiter

    def close(self) -> None:
        self.closing = True
        with self._close_lock:
            if self._closed:
                return
            self._closed = True
            self._bump_stop_seq()     # every press/step that started before this must abort
            self.clear_arm()
            self._run_stop_hooks()
            self._motion_stop_logged("exit")
            shutting_down = self.jobs.active()
            for job in shutting_down:
                try:
                    job.cancel("server shutting down")
                except Exception:
                    pass
            deadline = time.monotonic() + 1.0
            for job in shutting_down:
                while job.state not in TERMINAL_STATES and time.monotonic() < deadline:
                    time.sleep(0.02)
            for job in shutting_down:
                if job.state not in TERMINAL_STATES:
                    job._signal_group(signal.SIGKILL)
            self.events.close_all()
            with self._servers_lock:
                servers = list(self._servers)
                self._servers.clear()
            for server, thread in servers:
                try:
                    server.shutdown()
                except Exception:
                    pass
                try:
                    server.server_close()
                except Exception:
                    pass
                thread.join(timeout=2.0)
            if self._bind_retry is not None:
                self._bind_retry.join(timeout=2.0)
            # A hold/step that is still in flight sends its own Off in finally; wait for it (bounded),
            # then send the FINAL Off so no motion path can outlive the server.
            if not self._motion_idle.wait(MOTION_OP_WAIT_S):
                LOG.warning("a motion operation is still running after %gs; sending the final MOTION Off",
                            MOTION_OP_WAIT_S)
            self._motion_stop_logged("exit: final")
            if self._status is not None:
                self._status.stop()
            self.indi.stop()
            self._stop_event.set()
            self._stop_requests.put(None)

    def _motion_stop_logged(self, label: str) -> None:
        try:
            readback = self.motion_stop()
            LOG.info("%s: MOTION_WEST/EAST Off (readback=%s)", label, readback.get("readback"))
        except Exception as exc:
            LOG.error("%s STOP failed: %s", label, _one_line(exc))

    # ---- feature modules
    def _load_features(self) -> None:
        for name in self.config.feature_modules:
            try:
                module = importlib.import_module(name)
            except ModuleNotFoundError as exc:
                if exc.name == name:
                    LOG.warning("feature module %s is not installed; skipped", name)
                else:
                    LOG.error("feature module %s cannot import %s; skipped", name, exc.name)
                continue
            except Exception as exc:
                LOG.error("feature module %s failed to import: %s; skipped", name, _one_line(exc))
                continue
            register = getattr(module, "register", None)
            if not callable(register):
                LOG.error("feature module %s has no register(app); skipped", name)
                continue
            try:
                register(self)
            except Exception as exc:
                LOG.error("feature module %s register() failed: %s; skipped", name, _one_line(exc))
                continue
            LOG.info("feature module %s registered", name)

    # ---- core routes
    def _register_core_routes(self) -> None:
        self.route("GET", "/api/status", self._api_status, gate=False)
        self.route("GET", "/api/events", self._api_events, gate=False)
        self.route("POST", "/api/clock", self._api_clock, gate=False)
        self.route("POST", "/api/preflight", self._api_preflight, gate=False)
        self.route("GET", "/api/preflight/last", self._api_preflight_last, gate=False)
        self.route("GET", "/api/shutdown/check", self._api_shutdown_check, gate=False)
        self.route("POST", "/api/shutdown", self._api_shutdown, gate=False)
        self.route("POST", "/api/stop", self._api_stop, gate=False)
        self.route("GET", "/api/mount", self._api_mount, gate=False)
        self.route("POST", "/api/travel/reset", self._api_travel_reset)
        self.route("POST", "/api/travel/continue", self._api_travel_continue)
        self.route("POST", "/api/jobs", self._api_jobs_start)
        self.route("GET", "/api/jobs", self._api_jobs_list, gate=False)
        self.route("GET", "/api/jobs/{id}", self._api_job_get, gate=False)
        self.route("GET", "/api/jobs/{id}/log", self._api_job_log, gate=False)
        self.route("POST", "/api/jobs/{id}/input", self._api_job_input)
        self.route("POST", "/api/jobs/{id}/cancel", self._api_job_cancel, gate=False)
        self.route("GET", "/api/alerts", self._api_alerts, gate=False)

    def _register_core_job_kinds(self) -> None:
        self.job_kind("preflight", lambda params: self._start_preflight_job())
        self.job_kind("shutdown", self._start_shutdown_job)

    # ---- handlers: status, events
    def _api_status(self, request: Request) -> dict:
        if self._status is None:
            raise ApiError(503, "starting", "status is not available yet")
        return self._status.build()

    def _api_events(self, request: Request) -> SseStream:
        raw = (request.headers.get("Last-Event-ID") or "").strip()
        last_id = None
        if raw:
            try:
                last_id = int(raw)
            except ValueError:
                last_id = None
        return SseStream(self.events.subscribe(last_id))

    # ---- handlers: clock and preflight
    def _api_clock(self, request: Request) -> dict:
        epoch_ms = request.json.get("epoch_ms")
        if isinstance(epoch_ms, bool) or not isinstance(epoch_ms, (int, float)):
            raise ApiError(400, "bad_request", "epoch_ms (browser Date.now()) is required")
        if not math.isfinite(float(epoch_ms)):
            raise ApiError(400, "bad_request", "epoch_ms must be a finite number")
        if epoch_ms <= 0:
            raise ApiError(400, "bad_request", "epoch_ms must be positive")
        target = int(round(epoch_ms / 1000.0))
        before = time.time()
        argv = [*self.config.sudo_prefix, self.bin("dragon-settime"), str(target)]
        try:
            proc = subprocess.run(argv, capture_output=True, text=True, timeout=30,
                                  env=self.jobs.tool_env())
        except subprocess.TimeoutExpired:
            raise ApiError(500, "clock_set_failed", "dragon-settime timed out", exit_code=None) from None
        except OSError as exc:
            raise ApiError(503, "tool_unavailable", f"cannot run dragon-settime: {exc}") from None
        after = time.time()
        if proc.returncode != 0:
            message = last_line(proc.stderr) or last_line(proc.stdout) or \
                f"dragon-settime exited {proc.returncode}"
            raise ApiError(422 if proc.returncode == 2 else 500, "clock_set_failed", message,
                           exit_code=proc.returncode,
                           detail={"stdout": proc.stdout, "stderr": proc.stderr})
        self.refresh_clock(force=True)
        return {"before": utc_iso(before), "after": utc_iso(after),
                "offset_s": round(before - target, 1)}

    def _start_preflight_job(self) -> Job:
        for job in self.jobs.active():
            if job.kind == "preflight":
                raise ApiError(409, "busy", f"a preflight is already running ({job.id})")
        return self.jobs.start("preflight", [self.bin("dragon-preflight"), "--json"], {},
                               on_exit=self._preflight_exit)

    def _preflight_exit(self, job: Job) -> None:
        parsed = last_json_object(job.console_text())
        if not parsed or "checks" not in parsed:
            job.set_result({"checks": [], "exit_code": job.exit_code,
                            "error": "no JSON in dragon-preflight --json output"})
            return
        checks = parsed.get("checks") if isinstance(parsed.get("checks"), list) else []
        result = {"checks": checks,
                  "exit_code": parsed.get("exit_code", job.exit_code)}
        job.set_result(result)
        self.state.set(PREFLIGHT_STATE_KEY, {**result, "at": utc_iso(), "job_id": job.id,
                                             "boot_id": self.clock.boot_id()})

    def _api_preflight(self, request: Request) -> tuple:
        job = self._start_preflight_job()
        return 202, {"job_id": job.id}

    def _api_preflight_last(self, request: Request) -> dict:
        stored = self.state.get(PREFLIGHT_STATE_KEY)
        boot = self.clock.boot_id()
        if isinstance(stored, dict):
            # The card must not claim tonight's result after a reboot: a preflight made under the
            # previous boot says nothing about this one (F18). A record with a result but no boot id
            # (saved before boot ids existed) cannot be trusted either. "fresh" adds the 6 h rule
            # of the Tonight checklist (night-start 3.1): the same boot AND younger than 6 h.
            boot_id = stored.get("boot_id")
            at = stored.get("at")
            epoch = parse_iso(at) if at else None
            age_s = round(time.time() - epoch, 1) if epoch is not None else None
            stale = bool(at) and (not boot_id or boot_id != boot)
            fresh = (not stale and age_s is not None and age_s <= PREFLIGHT_FRESH_S)
            return {**stored, "boot_id": boot_id, "stale": stale, "fresh": fresh, "age_s": age_s}
        return {"checks": [], "exit_code": None, "at": None, "boot_id": None, "stale": False,
                "fresh": False, "age_s": None}

    # ---- handlers: shutdown
    def _shutdown_check_argv(self) -> list[str]:
        return [*self.config.sudo_prefix, self.bin("dragon-shutdown"), "--check"]

    def _api_shutdown_check(self, request: Request) -> dict:
        try:
            proc = subprocess.run(self._shutdown_check_argv(), capture_output=True, text=True,
                                  timeout=30, env=self.jobs.tool_env())
        except subprocess.TimeoutExpired:
            raise ApiError(503, "tool_unavailable", "dragon-shutdown --check timed out") from None
        except OSError as exc:
            raise ApiError(503, "tool_unavailable", f"cannot run dragon-shutdown --check: {exc}") from None
        parsed = last_json_object(proc.stdout)
        body = shutdown_body(parsed, proc.returncode)
        if proc.returncode not in (0, 2):
            message = last_line(proc.stderr) or last_line(proc.stdout) or \
                f"dragon-shutdown --check exited {proc.returncode}"
            raise ApiError(500 if proc.returncode == 1 else 503, "shutdown_check_failed",
                           message, exit_code=proc.returncode, detail=body)
        return body

    def _start_shutdown_job(self, params: dict | None) -> Job:
        if (params or {}).get("confirm") is not True:
            raise ApiError(400, "confirm_required", "confirm the shutdown")
        active = self.jobs.active()
        held = self.locks.busy()
        reasons = []
        if active:
            reasons.append("job(s) running: " + ", ".join(job.id for job in active))
        if held:
            reasons.append("locks held: " + ", ".join(f"{name} ({holder})"
                                                     for name, holder in sorted(held.items())))
        for check in list(self._busy_checks):
            try:
                reason = check()
            except Exception as exc:
                LOG.error("busy check failed: %s", _one_line(exc))
                continue
            if reason:
                reasons.append(str(reason))
        if reasons:
            raise ApiError(409, "busy", "cannot shut down: " + "; ".join(reasons),
                           detail={"jobs": [job.id for job in active], "locks": held})
        return self.jobs.start("shutdown",
                               [*self.config.sudo_prefix, self.bin("dragon-shutdown"), "--json"],
                               {}, on_exit=self._shutdown_exit)

    def _shutdown_exit(self, job: Job) -> None:
        parsed = last_json_object(job.console_text())
        if isinstance(parsed, dict):
            job.set_result(shutdown_body(parsed, job.exit_code))
        elif job.exit_code not in (0, None):
            job.set_result(shutdown_body(None, job.exit_code,
                                         last_line(job.console_text())
                                         or f"dragon-shutdown exited {job.exit_code}"))

    def _api_shutdown(self, request: Request) -> tuple:
        if request.json.get("confirm") is not True:
            raise ApiError(400, "confirm_required", "confirm the shutdown")
        job = self._start_shutdown_job(request.json)
        return 202, {"job_id": job.id}

    # ---- handlers: STOP and mount
    def _api_stop(self, request: Request) -> dict:
        # Bump first: every press/step that captured the old seq must abort, and the hold hooks,
        # job cancels and MOTION Off below all happen after it.
        self._bump_stop_seq()
        self.clear_arm()
        cancelled = self.cancel_motion_jobs()
        self._run_stop_hooks()
        try:
            result = self.motion_stop()
        except ApiError as exc:
            # STOP must still stop the jobs (their own finally sends MOTION Off) even if INDI is down
            self.notify_status()
            detail = dict(exc.detail or {})
            detail["cancelled_jobs"] = cancelled
            raise ApiError(exc.status, exc.code, exc.message, exc.exit_code, detail) from None
        self.notify_status()
        return self._stop_body(result, cancelled)

    @staticmethod
    def _stop_body(result: dict, cancelled: list) -> dict:
        """The POST /api/stop answer: switch values are reported only when they are a fact.

        ``confirmed`` is True only when the mount driver is connected, a real MOTION update
        followed the Off, and both elements read Off. Without a readback (or with the mount
        unreachable) the cached switch values are stale, so ``motion`` is ``None``/``None`` and
        ``detail`` says that the Off was sent but not confirmed.
        """
        motion = result.get("motion") if isinstance(result.get("motion"), dict) else {}
        motion = {"west": motion.get("west"), "east": motion.get("east")}
        reachable = bool(result.get("reachable"))
        readback = bool(result.get("readback"))
        confirmed = (reachable and readback
                     and motion["west"] == "Off" and motion["east"] == "Off")
        detail = None
        if not (reachable and readback):
            motion = {"west": None, "east": None}
            reason = result.get("detail") or "no answer from the mount driver"
            detail = (f"STOP was sent but the mount did not confirm it ({reason}). "
                      "Check that the platform has stopped.")
        elif not confirmed:
            detail = ("STOP was sent but the mount still reports motion "
                      f"(west {motion['west']}, east {motion['east']}). "
                      "Check that the platform has stopped.")
        return {"motion": motion, "reachable": reachable, "readback": readback,
                "confirmed": confirmed, "detail": detail, "cancelled_jobs": cancelled}

    def _api_mount(self, request: Request) -> dict:
        view = self.indi.mount_view()
        view["slew_rate_element"] = self.indi.slew_rate_element()
        view["pulse_ready"] = self.indi.pulse_ready()
        return view

    # ---- handlers: travel
    def _api_travel_reset(self, request: Request) -> dict:
        if request.json.get("confirm") is not True:
            raise ApiError(400, "confirm_required", "confirm the travel reset")
        status = self.travel.reset()
        self.notify_status()
        return status

    def _api_travel_continue(self, request: Request) -> dict:
        if request.json.get("confirm") is not True:
            raise ApiError(400, "confirm_required", "confirm that travel continues")
        status = self.travel.continue_prompt()
        self.notify_status()
        return status

    # ---- handlers: jobs
    def _api_jobs_start(self, request: Request) -> tuple:
        kind = request.json.get("kind")
        if not isinstance(kind, str) or not kind:
            raise ApiError(400, "bad_request", "kind is required")
        params = request.json.get("params") or {}
        if not isinstance(params, dict):
            raise ApiError(400, "bad_request", "params must be an object")
        starter = self._job_kinds.get(kind)
        if starter is None:
            raise ApiError(400, "unknown_kind", f"unknown job kind {kind!r}",
                           detail={"kinds": sorted(self._job_kinds)})
        job = starter(params)
        if not isinstance(job, Job):
            raise ApiError(500, "internal_error", f"job kind {kind!r} did not return a Job")
        return 202, {"job_id": job.id}

    def _api_jobs_list(self, request: Request) -> dict:
        active = str(request.query.get("active", [""])[0]).lower() in ("1", "true", "yes")
        return {"jobs": [job.to_dict() for job in self.jobs.list(active=active)]}

    def _job_or_404(self, request: Request) -> Job:
        job = self.jobs.get(request.params.get("id", ""))
        if job is None:
            raise ApiError(404, "job_not_found", f"no job {request.params.get('id')!r}")
        return job

    def _api_job_get(self, request: Request) -> dict:
        return self._job_or_404(request).to_dict()

    def _api_job_log(self, request: Request) -> dict:
        job = self._job_or_404(request)
        raw = str(request.query.get("from", ["0"])[0])
        try:
            offset = max(0, int(raw))
        except ValueError:
            raise ApiError(400, "bad_request", "from must be a byte offset") from None
        try:
            with open(job.console_path, "rb") as handle:
                handle.seek(offset)
                data = handle.read(1 << 18)
                end = handle.tell()
        except OSError:
            return {"text": "", "next": offset}
        return {"text": data.decode("utf-8", "replace"), "next": end}

    def _api_job_input(self, request: Request) -> dict:
        job = self._job_or_404(request)
        if job.state != "waiting_input":
            raise ApiError(409, "not_waiting",
                           f"job {job.id} is {job.state}, not waiting for input")
        action = request.json.get("action")
        if not isinstance(action, str) or not action:
            raise ApiError(400, "bad_request", "action is required")
        handler = job.input_actions.get(action)
        if handler is None:
            raise ApiError(400, "unknown_action", f"unknown action {action!r}",
                           detail={"actions": sorted(job.input_actions)})
        # The handler's argument is the body's "payload" object when there is one (unchanged), else
        # the top-level fields minus "action" (so {"action": "mark_slew", "mark_id": …} reaches it).
        payload = request.json.get("payload")
        if not isinstance(payload, dict) or not payload:
            payload = {key: value for key, value in request.json.items() if key != "action"}
        # It may return extra response fields (an idempotent action reports {"duplicate": True}).
        extra = handler(job, payload)
        out = job.to_dict()
        if isinstance(extra, dict):
            out.update(extra)
        return out

    def _api_job_cancel(self, request: Request) -> tuple:
        job = self._job_or_404(request)
        job.cancel("requested by the app")
        return 202, job.to_dict()

    # ---- handlers: alerts
    def _api_alerts(self, request: Request) -> dict:
        raw = str(request.query.get("limit", ["50"])[0])
        try:
            limit = max(0, min(500, int(raw)))
        except ValueError:
            limit = 50
        alerts = self.alerts.recent(limit)
        self.alerts.mark_read()
        return {"alerts": alerts, "unread": 0}


# --- entry point ------------------------------------------------------------------------------------

class _OneLineFormatter(logging.Formatter):
    def format(self, record):
        return " ".join(super().format(record).splitlines())


def setup_logging(level=logging.INFO) -> None:
    """One line per event on stderr, journald friendly."""
    for handler in list(LOG.handlers):
        LOG.removeHandler(handler)
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(_OneLineFormatter("%(asctime)s %(levelname)s %(message)s",
                                           "%Y-%m-%dT%H:%M:%SZ"))
    handler.formatter.converter = time.gmtime
    LOG.addHandler(handler)
    LOG.setLevel(level)


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="ADP web app server")
    parser.add_argument("--bind", help="comma-separated addresses (default 10.42.0.1,127.0.0.1)")
    parser.add_argument("--port", type=int, help="TCP port (default 80)")
    parser.add_argument("--state", help="state directory")
    parser.add_argument("--static", help="static app directory")
    parser.add_argument("--indi-host")
    parser.add_argument("--indi-port", type=int)
    parser.add_argument("--log-level", default="INFO")
    return parser.parse_args(argv)


def install_signal_handlers(app: App) -> None:
    """SIGTERM/SIGINT ask the app to stop, once; ``main()`` does the logging and the clean-up."""

    def _signal(signum, _frame):
        if app.stop_signal is not None:  # a second SIGTERM (systemd, uv) must not interrupt cleanup
            return
        app.request_stop(signum)
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        signal.signal(signal.SIGINT, signal.SIG_IGN)

    signal.signal(signal.SIGTERM, _signal)
    signal.signal(signal.SIGINT, _signal)


def main(argv=None) -> int:
    args = parse_args(argv)
    level = getattr(logging, str(args.log_level).upper(), logging.INFO)
    setup_logging(level)
    overrides = {}
    if args.bind:
        overrides["binds"] = tuple(item.strip() for item in args.bind.split(",") if item.strip())
    if args.port is not None:
        overrides["port"] = int(args.port)
    if args.state:
        overrides["state_dir"] = Path(args.state)
    if args.static:
        overrides["static_dir"] = Path(args.static)
    if args.indi_host:
        overrides["indi_host"] = args.indi_host
    if args.indi_port is not None:
        overrides["indi_port"] = args.indi_port
    app = App(Config.from_env(**overrides))
    install_signal_handlers(app)
    atexit.register(app.close)
    try:
        app.start()
    except ApiError as exc:
        LOG.error("cannot start: %s", exc.message)
        app.close()
        return 1
    if app.stop_signal is None:
        LOG.info("adp-app ready (%s)",
                 ", ".join(f"http://{host}:{port}" for host, port in app.addresses()))
    try:
        app.wait()
        if app.stop_signal is not None:
            LOG.info("signal %d received: stopping motion and exiting", app.stop_signal)
    except KeyboardInterrupt:
        pass
    finally:
        app.close()
    return 0


# When the server runs as a script (systemd runs `python adp_app.py`), the module is `__main__`.
# A feature module's `from adp_app import ApiError` would otherwise execute this file a second time
# as `adp_app`, and its ApiError/Response classes would differ from the ones _dispatch catches:
# every feature refusal would become a 500 in production while tests (plain import) stayed green.
sys.modules.setdefault("adp_app", sys.modules[__name__])

if __name__ == "__main__":
    raise SystemExit(main())
