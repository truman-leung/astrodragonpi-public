#!/usr/bin/env python3
"""adp_liveview_api -- live view (F4) for the ADP app: HTTP endpoints + worker lifecycle.

Implements docs/specs/09-webapp-design.md section 5.7 on top of the plugin API of ``adp_app``:
the camera lock, a child-process worker (``liveview.py`` under the pinned uv command, numpy +
pillow), a frame spool, the 180 s no-client auto-stop, the SSE ``liveview`` event and the camera
settings restore that the worker performs on every exit path.

Endpoints
---------
``POST /api/liveview/start`` -- body (all fields optional)::

    {"exposure_s": 0.5, "gain": 260, "offset": 10,
     "roi": {"cx": 1928, "cy": 1090, "size": 512} | null,   # null = full-frame 8x overview
     "fps_max": 4.0, "stretch": {"mode": "auto"} | {"mode": "manual", "black": 900, "white": 6000},
     "color": false}                                        # true = white-balanced RGB, grey default

  ``fps_max`` is clamped to 0.2..6 (167 ms .. 5 s between frames; default 4). Exposures
  are never queued: the achieved interval is ``max(1/fps_max, exposure + readout + processing)``
  and is reported per frame as ``interval_ms`` / ``X-Interval-Ms``; 167 ms needs a
  short exposure (<= ~0.2 s) and a hardware ROI. In stream mode ``fps_max`` is the stream's target
  rate and also sets the driver's ``LIMITS_PREVIEW_FPS`` (clamped 1..6); the app asks the region
  for 4 fps and the overview for 2 (3 until 2026-11-18; the heat amends decision 1 of the stream
  design). In exposure mode the overview ignores ``fps_max`` (one frame per 3 s).

  Takes the ``camera`` lock (409 ``camera_busy`` when it is held) and starts the worker; 200 with
  ``{"session", "state", "settings", "camera", "roi_mode", "overview", "seq", "best_hfr_px",
  "capture", "stream_note", "depth_bits", "interval_ms"}``.
  ``state`` is ``"streaming"`` when the worker reported its camera (usually < 2 s), else
  ``"starting"`` (the first frame arrives on ``/frame``). A worker that cannot reach INDI gives
  503 ``liveview_failed`` with the worker's own message. Unknown body fields are ignored.
  409 ``liveview_running`` when a session already exists (call ``/stop`` or ``/settings``).
``POST /api/liveview/settings`` -- same fields, partial; merges, writes the worker's settings.json
  (the worker applies the change before its next frame) and returns the session summary.  Only a
  change that actually changes the merged settings bumps the worker's generation (N1: an identical
  body is a no-op).  The worker stops and restarts the stream only for a camera-facing change (the
  view/ROI, ``exposure_s``, gain/offset, ``fps_max`` when it changes the driver's throttle, colour
  where it flips the capture path); the stretch and the region view's colour are render-only and
  never touch the camera (N1, 2026-11-16 review).
  409 ``liveview_not_running`` without a session. ROI is by tap position in overview coordinates:
  ``cx``/``cy`` are camera pixels, ``size`` is even and clamped to the frame by the worker; the
  worker reports the effective ROI in the frame metadata.
``GET /api/liveview/frame?after=<seq>`` -- long-poll up to 5 s. 200 ``image/jpeg`` with headers
  ``X-Seq``, ``X-HFR-Px``, ``X-FWHM-Arcsec``, ``X-Peak-ADU``, ``X-Saturated`` (``1``/``0``),
  ``X-Exposure-S``, ``X-Interval-Ms`` (achieved start-to-start interval of this frame),
  ``X-Color`` (``1`` = colour view, ``0`` = grey), ``X-Capture`` (``stream``|``exposure``),
  ``X-Depth-Bits`` (``8``|``16``), plus
  ``X-HFR-Best-Px``/``X-HFR-Best-Seq`` ("best so far"). ``X-HFR-Px`` and ``X-FWHM-Arcsec`` are
  omitted when no unsaturated star was found (an overview frame usually has none). 204 on timeout;
  409 ``liveview_not_running`` when the session is gone.
``POST /api/liveview/stop`` -- restores the camera settings (the worker does it), releases the lock;
  idempotent, returns ``{"stopped", "frames", "seq", "best_hfr_px", "camera_free", "restored"}``.

Python API for other feature modules (Where am I, design section 4.4)
---------------------------------------------------------------------
``adp_liveview_api.active(app) -> bool`` -- a session exists (any state but ``stopped``; paused
  included, so a caller can ``pause()`` it).
``adp_liveview_api.pause(app) -> dict`` -- stops the worker and returns only after the ``camera``
  lock is free: ``{"was_active": bool, "paused": bool, "reason": str|None}``.
``adp_liveview_api.resume(app) -> dict`` -- re-acquires the ``camera`` lock (retries ~10 s, for a
  capture lock that is still being released) and restarts the worker with the saved settings; seq
  stays monotonic. ``{"resumed": bool, "reason": str|None}``; safe to call in a ``finally`` even
  when nothing was paused (returns ``resumed=False`` and a reason, never raises).
``adp_liveview_api.stop(app, reason) -> dict`` -- end the session through the normal stop path
  (the worker switches the stream off and restores the camera before it exits; the lock is
  released). The result carries ``camera_free`` and ``restored``: a non-zero or signal worker
  exit (SIGKILL after a wedged restore) raises the ``liveview`` alert "the camera may be left
  streaming or binned; tap Restart KStars" and answers ``restored: false`` (N7, 2026-11-16
  review). Idempotent: without a session it answers ``{"stopped": False, ...}``.  Used by Stop
  Ekos, so a running live view ends *before* the INDI server goes down and a normal end of night
  cannot raise the false ``indi_hung`` "tap Restart KStars" advice (N3, 2026-11-16 review).
The manager itself is on ``app.liveview`` (``LiveViewManager``); prefer the module functions.

SSE ``liveview`` events (``app.publish("liveview", ...)``)
----------------------------------------------------------
``{"state": "frame", ...frame metadata...}`` on every new frame (metadata as in liveview.py's
``latest.json``), plus ``{"state": "started"|"settings"|"paused"|"resumed"|"stopped"|"error", ...}``.
``stopped`` carries ``reason`` (``client``, ``no client``, ``worker exited (...)``, ...).

Notes
-----
* The worker runs as a normal app job (kind ``liveview``), so it appears in ``GET /api/jobs``, is
  cancelled when the server closes (``App.close()``, e.g. a systemd restart), and its console log
  lives in the job directory. The camera lock holder is ``liveview <job id>``.
* The spool is ``/dev/shm/astrodragonpi-liveview`` when writable (tmpfs: no SD-card writes), else
  ``<state>/liveview``; ``ADP_LIVEVIEW_SPOOL`` overrides it. Test-only overrides:
  ``ADP_LIVEVIEW_CMD`` (a command prefix that replaces uv + worker; the worker CLI args are still
  appended), ``ADP_LIVEVIEW_WORKER`` (worker script path) and ``ADP_UV`` (uv path).
* Heartbeat: the manager touches ``<spool>/heartbeat`` every second; a worker that outlives the
  server (SIGKILL) restores the camera and exits when it is older than 15 s.
* A worker that exits non-zero (a failed camera restore) raises an error alert: ``liveview`` with
  the worker's last line, or -- when the INDI server itself is gone (the monitor reports "INDI is
  not running" and raises nothing) -- the monitor's own ``indi_hung`` / "tap Restart KStars"
  advice, so the phone offers the Restart KStars button (R3, 2026-11-15 review).
"""
from __future__ import annotations

import json
import logging
import os
import shlex
import shutil
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

LOG = logging.getLogger("adp_app.liveview")

CAMERA_LOCK = "camera"
JOB_KIND = "liveview"
FRAME_TIMEOUT_S = 5.0                 # long-poll ceiling (design 5.7)
AUTO_STOP_S = 180.0                   # no client poll for 3 min -> stop (design 5.7)
PAUSED_AUTO_STOP_S = 600.0            # a paused session nobody resumed (Where am I crashed)
START_WAIT_S = 10.0                   # wait for the worker's first status.json
JOB_STOP_TIMEOUT_S = 12.0             # SIGINT -> worker restores -> exit (escalation is 10 s/20 s)
PAUSE_WAIT_S = 12.0
RESUME_LOCK_WAIT_S = 10.0
TICK_INTERVAL_S = 1.0                 # manager background tick (heartbeat, SSE ingest, auto-stop)
SETTINGS_DEFAULTS = {"exposure_s": 0.5, "gain": 260, "offset": 10, "roi": None,
                     "fps_max": 4.0, "stretch": {"mode": "auto"}, "color": False}
FPS_LIMITS = (0.2, 6.0)               # 167 ms .. 5 s between frames; the achieved interval is
                                      # reported per frame as interval_ms / X-Interval-Ms. In
                                      # stream mode fps_max is the stream's target rate (the app
                                      # asks the region for 4 fps and the overview for 2 -- the
                                      # overview's 3 fps ran the Pi at 77.6 C average, 2 fps at
                                      # ~2/3 of the frames; amended 2026-11-18) and it also sets
                                      # the driver's LIMITS_PREVIEW_FPS.
OVERVIEW_BIN = 8                      # liveview.py's full-frame software binning
TERMINAL_JOB_STATES = ("succeeded", "failed", "refused", "cancelled")

# ApiError/Response are resolved from the module that defines the App class: adp_app.py runs as
# __main__ under systemd, so a plain `import adp_app` would be a second copy whose ApiError the
# core's dispatch does not catch. register(app) binds these (module-level import only as a
# last-resort fallback for direct importers of this module, e.g. tests).
ApiError = None
Response = None
# The INDI monitor's own vocabulary (adp_app.py): _bind_core points these at the core's constants
# (R3: a live view that dies because the server is gone raises the existing hung advice itself).
MOUNT_DETAIL_NO_INDI = "INDI is not running: tap Start Ekos"
MOUNT_DETAIL_HUNG = "INDI is not answering: tap Restart KStars"
# tonight's best HFR record (spec night-start 3.2); _bind_core points it at the core's key
NIGHT_FOCUS_STATE_KEY = "night.focus"


def _bind_core(app):
    """Point ApiError/Response at the core module this App instance was built from."""
    global ApiError, Response, TERMINAL_JOB_STATES, MOUNT_DETAIL_NO_INDI, MOUNT_DETAIL_HUNG
    global NIGHT_FOCUS_STATE_KEY
    module = sys.modules.get(type(app).__module__)
    if module is None or not hasattr(module, "ApiError"):
        module = sys.modules.get("adp_app")
    if module is None or not hasattr(module, "ApiError"):  # pragma: no cover - tests import adp_app
        import importlib

        module = importlib.import_module("adp_app")
    ApiError = module.ApiError
    Response = module.Response
    if hasattr(module, "TERMINAL_STATES"):
        TERMINAL_JOB_STATES = tuple(module.TERMINAL_STATES)
    if hasattr(module, "MOUNT_DETAIL_NO_INDI"):
        MOUNT_DETAIL_NO_INDI = module.MOUNT_DETAIL_NO_INDI
    if hasattr(module, "MOUNT_DETAIL_HUNG"):
        MOUNT_DETAIL_HUNG = module.MOUNT_DETAIL_HUNG
    if hasattr(module, "NIGHT_FOCUS_STATE_KEY"):
        NIGHT_FOCUS_STATE_KEY = module.NIGHT_FOCUS_STATE_KEY


def _error(status, code, message, **extra):
    if ApiError is None:  # pragma: no cover - only before register()
        raise RuntimeError(message)
    return ApiError(status, code, message, **extra)


def _response(status, body, content_type="application/json; charset=utf-8", headers=None):
    if Response is None:  # pragma: no cover - only before register()
        raise RuntimeError("adp_liveview_api: register(app) has not run")
    return Response(status, body, content_type, dict(headers or {}))


def _last_line(text):
    for line in reversed((text or "").splitlines()):
        line = line.strip()
        if line:
            return line
    return ""


def _indi_server_gone(app) -> bool:
    """True when the INDI server itself is gone while the monitor has no incident open.

    R3 (2026-11-15 review): a live view that dies because the server disappeared mid-session must
    tell the user to tap Restart KStars.  The monitor raises that ``indi_hung`` alert for a server
    that answers nothing (its own liveness ping), but a server that is *gone* is its normal "INDI
    is not running: tap Start Ekos" state -- no alert -- so this side raises the advice instead.
    Only that state counts: a hang (the monitor owns the alert, or will raise it) and a driver
    that is merely disconnected are left to the monitor's own vocabulary.
    """
    monitor = getattr(app, "indi", None)
    if monitor is None:
        return False
    try:
        if monitor.hung():
            return False
        view = monitor.mount_view()
    except Exception:                       # never let a monitor hiccup break the alert path
        return False
    return not view.get("reachable") and view.get("detail") == MOUNT_DETAIL_NO_INDI


# --- settings validation ---------------------------------------------------------------------------

def _number(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _error(400, "bad_request", f"{name} must be a number")
    return float(value)


def _integer(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _error(400, "bad_request", f"{name} must be an integer")
    if float(value) != int(value):
        raise _error(400, "bad_request", f"{name} must be an integer")
    return int(value)


def _boolean(value, name):
    if not isinstance(value, bool):
        raise _error(400, "bad_request", f"{name} must be true or false")
    return value


def validate_settings(payload, base=None):
    """Merge a start/settings body over ``base`` (defaults on start), 400 on a bad field.

    Unknown fields are ignored so a newer front end cannot break an older server. ``roi`` centre
    and size are rounded down to even camera pixels (the 2x2 Bayer superpixel needs even
    coordinates); the worker clamps the rest to the frame.
    """
    if payload is None:
        payload = {}
    if not isinstance(payload, dict):
        raise _error(400, "bad_request", "a JSON object is required")
    settings = dict(base or SETTINGS_DEFAULTS)
    settings["stretch"] = dict(settings.get("stretch") or {"mode": "auto"})
    if "exposure_s" in payload:
        value = _number(payload["exposure_s"], "exposure_s")
        if not 0.01 <= value <= 5.0:
            raise _error(400, "bad_request", "exposure_s must be between 0.01 and 5")
        settings["exposure_s"] = round(value, 3)
    for key, low, high in (("gain", 0, 65535), ("offset", 0, 65535)):
        if key in payload:
            value = _integer(payload[key], key)
            if not low <= value <= high:
                raise _error(400, "bad_request", f"{key} must be between {low} and {high}")
            settings[key] = value
    if "fps_max" in payload:
        value = _number(payload["fps_max"], "fps_max")
        settings["fps_max"] = round(min(max(value, FPS_LIMITS[0]), FPS_LIMITS[1]), 2)
    if "roi" in payload:
        roi = payload["roi"]
        if roi is None:
            settings["roi"] = None
        elif isinstance(roi, dict):
            cx = _integer(roi.get("cx"), "roi.cx")
            cy = _integer(roi.get("cy"), "roi.cy")
            size = _integer(roi.get("size"), "roi.size")
            if not 64 <= size <= 4096:
                raise _error(400, "bad_request", "roi.size must be between 64 and 4096")
            if cx < 0 or cy < 0:
                raise _error(400, "bad_request", "roi.cx/roi.cy must not be negative")
            settings["roi"] = {"cx": cx - cx % 2, "cy": cy - cy % 2, "size": size - size % 2}
        else:
            raise _error(400, "bad_request", "roi must be null or {cx, cy, size}")
    if "stretch" in payload:
        stretch = payload["stretch"]
        if not isinstance(stretch, dict) or stretch.get("mode") not in ("auto", "manual"):
            raise _error(400, "bad_request", "stretch must be {mode: auto} or {mode: manual, black, white}")
        if stretch["mode"] == "manual":
            black = _number(stretch.get("black"), "stretch.black")
            white = _number(stretch.get("white"), "stretch.white")
            if not 0 <= black < white <= 65535:
                raise _error(400, "bad_request", "stretch needs 0 <= black < white <= 65535")
            settings["stretch"] = {"mode": "manual", "black": black, "white": white}
        else:
            settings["stretch"] = {"mode": "auto"}
    if "color" in payload:
        settings["color"] = _boolean(payload["color"], "color")
    return settings


# --- session ---------------------------------------------------------------------------------------

@dataclass
class Session:
    id: str
    settings: dict
    spool: Path
    generation: int = 1
    state: str = "starting"
    job: object = None
    camera: dict | None = None
    roi_mode: str | None = None
    capture: str | None = None            # "stream"|"exposure": the worker's capture path
    stream_note: str | None = None        # why the session is not streaming (decision 11)
    depth_bits: int | None = None
    interval_ms: int | None = None
    seq_last: int = 0
    frames: int = 0
    best: dict = field(default_factory=lambda: {"hfr_px": None, "seq": None})
    last_poll: float = field(default_factory=time.monotonic)
    state_since: float = field(default_factory=time.monotonic)
    started_at: str = field(default_factory=lambda: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))


class LiveViewManager:
    """One live-view session at a time: worker job, spool, frame long-poll, pause/resume."""

    def __init__(self, app):
        self.app = app
        self._lock = threading.RLock()
        self._session: Session | None = None
        self._last: dict | None = None
        self._tick_stop = threading.Event()
        self._thread = threading.Thread(target=self._tick, name="liveview-tick", daemon=True)
        self._thread.start()

    # ---- public state
    def active(self) -> bool:
        with self._lock:
            return self._session is not None and self._session.state != "stopped"

    def status(self) -> dict:
        with self._lock:
            session = self._session or None
            last = self._last
        record = tonight_focus(self.app)
        tonight = _focus_hfr(record)
        tonight_at = record.get("at") if tonight is not None else None
        if session is None:
            return {"running": False, "state": "idle", "session": None,
                    "best_hfr_tonight_px": tonight, "best_hfr_tonight_at": tonight_at,
                    "last": (last or {}).get("reason")}
        return {"running": True, "state": session.state, "session": session.id,
                "seq": session.seq_last, "frames": session.frames, "paused": session.state == "paused",
                "roi": session.settings.get("roi"), "exposure_s": session.settings.get("exposure_s"),
                "hfr_px": session.best.get("last_hfr_px"), "best_hfr_px": session.best.get("hfr_px"),
                "best_hfr_seq": session.best.get("seq"), "camera": session.camera,
                "roi_mode": session.roi_mode, "color": bool(session.settings.get("color")),
                "capture": session.capture, "stream_note": session.stream_note,
                "depth_bits": session.depth_bits, "interval_ms": session.interval_ms,
                "best_hfr_tonight_px": tonight, "best_hfr_tonight_at": tonight_at}

    def _summary(self, session: Session) -> dict:
        overview = None
        if session.camera:
            overview = {"bin": OVERVIEW_BIN,
                        "width": int(session.camera["width"]) // OVERVIEW_BIN,
                        "height": int(session.camera["height"]) // OVERVIEW_BIN}
        return {"session": session.id, "state": session.state, "settings": session.settings,
                "camera": session.camera, "roi_mode": session.roi_mode, "overview": overview,
                "seq": session.seq_last, "frames": session.frames,
                "best_hfr_px": session.best.get("hfr_px"),
                "color": bool(session.settings.get("color")),
                "capture": session.capture, "stream_note": session.stream_note,
                "depth_bits": session.depth_bits, "interval_ms": session.interval_ms}

    # ---- spool
    def spool_dir(self) -> Path:
        override = os.environ.get("ADP_LIVEVIEW_SPOOL")
        if override:
            return Path(override)
        shm = Path("/dev/shm")
        if shm.is_dir() and os.access(shm, os.W_OK):
            return shm / "astrodragonpi-liveview"
        return Path(self.app.paths.root) / "liveview"

    def _prepare_spool(self, session: Session) -> None:
        spool = session.spool
        spool.mkdir(parents=True, exist_ok=True)
        for pattern in ("frame-*.jpg", "latest.json", "status.json"):
            for old in spool.glob(pattern):
                try:
                    old.unlink()
                except OSError:
                    pass
        self._touch_heartbeat(session)
        self._write_settings(session)

    def _touch_heartbeat(self, session: Session) -> None:
        path = session.spool / "heartbeat"
        try:
            if path.exists():
                os.utime(path, None)
            else:
                path.touch()
        except OSError as exc:
            LOG.warning("liveview: cannot touch heartbeat: %s", exc)

    def _write_settings(self, session: Session) -> None:
        payload = {"generation": session.generation}
        payload.update(session.settings)
        path = session.spool / "settings.json"
        tmp = path.with_name("settings.json.tmp")
        tmp.write_text(_json_dumps(payload), encoding="utf-8")
        os.replace(tmp, path)

    # ---- worker command
    def worker_argv(self, session: Session) -> list[str]:
        args = ["--host", str(self.app.config.indi_host), "--port", str(self.app.config.indi_port),
                "--device", str(self.app.config.camera_device), "--spool", str(session.spool),
                "--seq-base", str(session.seq_last + 1)]
        override = os.environ.get("ADP_LIVEVIEW_CMD")
        if override:
            return shlex.split(override) + args
        worker = Path(os.environ.get("ADP_LIVEVIEW_WORKER")
                      or Path(__file__).resolve().parent / "liveview.py")
        uv = os.environ.get("ADP_UV") or shutil.which("uv") or str(Path.home() / ".local/bin/uv")
        return [uv, "run", "--offline", "--no-project", "--python", "3.14", "--managed-python",
                "--with", "numpy==2.5.3", "--with", "pillow==12.3.0", "python", str(worker), *args]

    # ---- endpoints
    def start(self, payload) -> dict:
        with self._lock:
            session = self._session
            if session is not None and session.state != "stopped":
                raise _error(409, "liveview_running",
                             f"live view is already running ({session.state}); stop it first")
            settings = validate_settings(payload)
            session = Session(id=uuid.uuid4().hex[:8], settings=settings, spool=self.spool_dir())
            self._prepare_spool(session)
            self._session = session
            self._last = None
        try:
            summary = self._spawn(session, wait_s=START_WAIT_S)
        except ApiError:
            with self._lock:
                if self._session is session:
                    session.state = "stopped"
                    self._session = None
            raise
        self._publish({"state": "started", "session": session.id, "settings": session.settings,
                       "seq": session.seq_last})
        return summary

    def settings(self, payload) -> dict:
        with self._lock:
            session = self._require_session()
            updated = validate_settings(payload, base=session.settings)
            if updated != session.settings:
                # Only a real change wakes the worker (N1): the phone posts the whole settings
                # object on every tweak, and a body that changes nothing must not cost a
                # generation (and so a worker wake-up).
                session.settings = updated
                session.generation += 1
                self._write_settings(session)
            session.last_poll = time.monotonic()
            summary = self._summary(session)
        self._publish({"state": "settings", "settings": session.settings, "seq": session.seq_last})
        return summary

    def stop(self, reason: str = "client") -> dict:
        with self._lock:
            session = self._session
            if session is None or session.state == "stopped":
                return {"stopped": False, "reason": "no live-view session"}
            session.state = "stopping"
            session.state_since = time.monotonic()
            job = session.job
        camera_free = True
        restored = True
        if job is not None:
            try:
                job.cancel(reason)
                self._wait_job_done(job)
                camera_free = self._wait_lock_free(job, JOB_STOP_TIMEOUT_S)
            except Exception as exc:  # a stop must always finalize the session
                LOG.error("liveview stop: %s", exc)
            if job.exit_code is not None and job.exit_code != 0:
                # A non-zero exit -- including a negative signal exit (SIGKILL, N7) -- means the
                # worker could not confirm the camera restore (stream off and binning are safety
                # invariants, design decision 8).  A client stop skips _on_exit's alert path, so
                # the alert is raised here.
                self.app.alert("liveview", "live view stopped: " + (
                    _last_line(job.console_text()) or f"the worker exited ({job.exit_code})")
                    + " -- the camera may be left streaming or binned; tap Restart KStars", "error")
                restored = False
        with self._lock:
            if self._session is session:
                session.state = "stopped"
                session.state_since = time.monotonic()
                self._session = None
                self._last = self._summary(session)
                self._last["reason"] = reason
            result = {"stopped": True, "reason": reason, "frames": session.frames,
                      "seq": session.seq_last, "best_hfr_px": session.best.get("hfr_px"),
                      "camera_free": camera_free, "restored": restored}
        self._publish({"state": "stopped", "reason": reason, "seq": session.seq_last,
                       "frames": session.frames, "best_hfr_px": session.best.get("hfr_px")})
        return result

    def pause(self) -> dict:
        with self._lock:
            session = self._session
            if session is None or session.state == "stopped":
                return {"was_active": False, "paused": False, "reason": "no live-view session"}
            state = session.state
            if state == "paused":
                return {"was_active": True, "paused": True, "reason": "already paused"}
            if state == "stopping":
                job = session.job
            else:
                session.state = "pausing"
                session.state_since = time.monotonic()
                job = session.job
        if state == "stopping":
            deadline = time.monotonic() + PAUSE_WAIT_S
            while time.monotonic() < deadline:
                with self._lock:
                    if self._session is not session:
                        break
                time.sleep(0.1)
            return {"was_active": True, "paused": False, "reason": "live view was stopping"}
        if job is not None:
            try:
                job.cancel("live view paused")
                self._wait_job_done(job)
                freed = self._wait_lock_free(job, PAUSE_WAIT_S)
            except Exception as exc:
                LOG.error("liveview pause: %s", exc)
                freed = False
        else:
            freed = True
        with self._lock:
            if self._session is not session:
                return {"was_active": True, "paused": False, "reason": "the session ended"}
            if not freed:
                return {"was_active": True, "paused": False, "reason": "the camera did not free in time"}
            session.state = "paused"
            session.state_since = time.monotonic()
        self._publish({"state": "paused", "seq": session.seq_last})
        return {"was_active": True, "paused": True, "reason": None}

    def resume(self) -> dict:
        with self._lock:
            session = self._session
            if session is None or session.state == "stopped":
                return {"resumed": False, "reason": "no live-view session"}
            if session.state != "paused":
                return {"resumed": False, "reason": f"live view is {session.state}"}
            session.state = "resuming"
            session.state_since = time.monotonic()
        deadline = time.monotonic() + RESUME_LOCK_WAIT_S
        while True:
            try:
                summary = self._spawn(session, wait_s=START_WAIT_S)
                self._publish({"state": "resumed", "seq": session.seq_last})
                return {"resumed": True, "reason": None, "session": summary}
            except ApiError as exc:
                if exc.status == 409 and exc.code == "camera_busy" and time.monotonic() < deadline:
                    time.sleep(0.5)
                    continue
                with self._lock:
                    if self._session is session and session.state == "resuming" and session.job is None:
                        # The worker never started: stay paused so a later resume() can retry.
                        session.state = "paused"
                        session.state_since = time.monotonic()
                        back_to_paused = True
                    else:
                        back_to_paused = False
                if back_to_paused:
                    self._publish({"state": "paused", "seq": session.seq_last, "reason": exc.message})
                return {"resumed": False, "reason": exc.message}

    def frame(self, after: int, timeout: float | None = None):
        timeout = FRAME_TIMEOUT_S if timeout is None else timeout
        with self._lock:
            session = self._require_session()
            session.last_poll = time.monotonic()
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            meta = self._ingest(session)
            if meta is not None and meta.get("seq", 0) > after:
                try:
                    body = (session.spool / str(meta.get("file"))).read_bytes()
                except OSError:
                    body = None
                if body:
                    return _response(200, body, "image/jpeg", self._headers(meta))
            with self._lock:
                if self._session is not session or session.state == "stopped":
                    raise _error(409, "liveview_not_running", "live view stopped")
            if time.monotonic() >= deadline:
                return _response(204, b"", "image/jpeg")
            time.sleep(0.05)

    # ---- internals
    def _require_session(self) -> Session:
        session = self._session
        if session is None or session.state == "stopped":
            raise _error(409, "liveview_not_running", "no live view is running")
        return session

    def _spawn(self, session: Session, *, wait_s: float) -> dict:
        """Start the worker job (camera lock included) and wait for its first status."""
        argv = self.worker_argv(session)
        try:
            (session.spool / "status.json").unlink()
        except OSError:
            pass
        self._touch_heartbeat(session)
        job = self.app.jobs.start(JOB_KIND, argv, dict(session.settings), locks=(CAMERA_LOCK,),
                                  on_exit=self._on_exit)
        with self._lock:
            session.job = job
            session.state = "starting" if session.state != "resuming" else "resuming"
            session.state_since = time.monotonic()
        status = self._wait_status(session, job, wait_s)
        state = (status or {}).get("state")
        if state == "error":
            message = str(status.get("error") or "the live-view worker failed")
            self._publish({"state": "error", "message": message})
            self.stop(reason="worker failed to start")
            raise _error(503, "liveview_failed", message)
        if state == "stopped":
            # The worker already finished: _on_exit finalizes the session once the job has exited and
            # released the camera lock, so nobody sees "stopped" while the lock is still held.
            return self._summary(session)
        if state in ("streaming", "frame_error"):
            with self._lock:
                session.state = "streaming"
                session.state_since = time.monotonic()
                session.camera = status.get("camera") or session.camera
                session.roi_mode = status.get("roi_mode") or session.roi_mode
                session.capture = status.get("capture") or session.capture
                session.stream_note = status.get("stream_note", session.stream_note)
                session.depth_bits = status.get("depth_bits") or session.depth_bits
                session.interval_ms = status.get("interval_ms") or session.interval_ms
        return self._summary(session)

    def _wait_status(self, session: Session, job, timeout: float) -> dict | None:
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            data = _read_json(session.spool / "status.json")
            if isinstance(data, dict) and data.get("state") and data["state"] != "connecting":
                return data
            if job is not None and job.state in TERMINAL_JOB_STATES:
                line = _last_line(job.console_text())
                return {"state": "error", "error": line or f"the worker exited ({job.exit_code})"}
            if time.monotonic() >= deadline:
                return None
            time.sleep(0.1)

    def _wait_job_done(self, job, timeout: float = JOB_STOP_TIMEOUT_S) -> bool:
        deadline = time.monotonic() + max(0.0, timeout)
        while job.state not in TERMINAL_JOB_STATES:
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.05)
        return True

    def _wait_lock_free(self, job, timeout: float) -> bool:
        holder = f"{JOB_KIND} {job.id}"
        deadline = time.monotonic() + max(0.0, timeout)
        while time.monotonic() < deadline:
            current = self.app.locks.holder(CAMERA_LOCK)
            if current is None or current != holder:
                return True
            time.sleep(0.05)
        return self.app.locks.holder(CAMERA_LOCK) != holder

    def _on_exit(self, job) -> None:
        """The worker died: finalize unless stop()/pause() is driving the transition."""
        with self._lock:
            session = self._session
            if session is None or session.job is not job:
                return
            session.job = None
            if session.state in ("stopping", "pausing"):
                return
            code = job.exit_code
            text = job.console_text()
            session.state = "stopped"
            session.state_since = time.monotonic()
            self._session = None
            self._last = self._summary(session)
            self._last["reason"] = f"worker exited ({code})"
        reason = f"the worker exited ({code})"
        self._publish({"state": "stopped", "reason": reason, "seq": session.seq_last,
                       "frames": session.frames})
        if code not in (0, 130, None):
            if _indi_server_gone(self.app):
                # R3: the server disappeared under a live session.  The monitor reports "INDI is
                # not running" and raises no indi_hung for it, so raise the existing advice here:
                # the phone offers Restart KStars off this alert kind.
                self.app.alert("indi_hung", MOUNT_DETAIL_HUNG, "error")
            else:
                self.app.alert("liveview",
                               f"live view stopped: {_last_line(text) or reason}", "error")

    def _ingest(self, session: Session) -> dict | None:
        """Read latest.json; on a new frame update the session and publish the SSE event."""
        meta = _read_json(session.spool / "latest.json")
        if not isinstance(meta, dict) or not isinstance(meta.get("seq"), int):
            return None
        improved = False
        with self._lock:
            if meta["seq"] <= session.seq_last:
                return meta
            session.seq_last = meta["seq"]
            session.frames += 1
            session.best["last_hfr_px"] = meta.get("hfr_px")
            session.capture = meta.get("capture") or session.capture
            session.depth_bits = meta.get("depth_bits") or session.depth_bits
            session.interval_ms = meta.get("interval_ms") or session.interval_ms
            if meta.get("hfr_px") is not None and (session.best.get("hfr_px") is None
                                                   or meta["hfr_px"] < session.best["hfr_px"]):
                session.best["hfr_px"] = meta["hfr_px"]
                session.best["seq"] = meta["seq"]
                improved = True
        if improved:
            # night.focus (3.2): tonight's best across sessions, for the Tonight checklist.
            try:
                record_focus(self.app, meta["hfr_px"], meta.get("seq"))
            except Exception as exc:  # a status record must never break the frame stream
                LOG.error("liveview: storing tonight's best HFR failed: %s", exc)
        payload = dict(meta)
        payload["state"] = "frame"
        payload["session"] = session.id
        self._publish(payload)
        return meta

    def _publish(self, data: dict) -> None:
        try:
            self.app.publish("liveview", data)
        except Exception as exc:  # an event must never break the stream
            LOG.error("liveview publish failed: %s", exc)

    def _refresh_status(self, session: Session) -> None:
        """The worker's status.json carries capture/stream_note (a mid-session fallback) and the
        roi_mode of the current view (a view switch changes it; bench 2026-11-19)."""
        data = _read_json(session.spool / "status.json")
        if not isinstance(data, dict):
            return
        with self._lock:
            session.roi_mode = data.get("roi_mode") or session.roi_mode
            session.capture = data.get("capture") or session.capture
            if "stream_note" in data:
                session.stream_note = data.get("stream_note")
            session.depth_bits = data.get("depth_bits") or session.depth_bits
            session.interval_ms = data.get("interval_ms") or session.interval_ms

    def _headers(self, meta: dict) -> dict:
        with self._lock:
            session = self._session
        color = bool(session.settings.get("color")) if session is not None else bool(meta.get("color"))
        headers = {"X-Seq": str(meta.get("seq", "")),
                   "X-Peak-ADU": str(meta.get("peak_adu", "")),
                   "X-Saturated": "1" if meta.get("saturated") else "0",
                   "X-Exposure-S": _g(meta.get("exposure_s")),
                   "X-Color": "1" if color else "0"}
        if meta.get("capture"):
            headers["X-Capture"] = str(meta["capture"])
        if meta.get("depth_bits"):
            headers["X-Depth-Bits"] = str(meta["depth_bits"])
        if meta.get("interval_ms") is not None:
            headers["X-Interval-Ms"] = str(meta["interval_ms"])
        if meta.get("hfr_px") is not None:
            headers["X-HFR-Px"] = f"{float(meta['hfr_px']):.3f}"
        if meta.get("fwhm_arcsec") is not None:
            headers["X-FWHM-Arcsec"] = f"{float(meta['fwhm_arcsec']):.3f}"
        if meta.get("hfr_best_px") is not None:
            headers["X-HFR-Best-Px"] = f"{float(meta['hfr_best_px']):.3f}"
            if meta.get("hfr_best_seq") is not None:
                headers["X-HFR-Best-Seq"] = str(meta["hfr_best_seq"])
        return headers

    # ---- background tick: heartbeat, SSE ingest, auto-stop
    def _tick(self) -> None:
        while not self._tick_stop.wait(TICK_INTERVAL_S):
            try:
                self._tick_once()
            except Exception as exc:  # a broken tick must not kill the thread
                LOG.error("liveview tick failed: %s", exc)

    def _tick_once(self) -> None:
        with self._lock:
            session = self._session
        if session is None:
            return
        self._touch_heartbeat(session)
        if session.job is not None:
            self._ingest(session)
            self._refresh_status(session)
        state = session.state
        if state in ("starting", "streaming", "paused"):
            limit = PAUSED_AUTO_STOP_S if state == "paused" else AUTO_STOP_S
            idle = time.monotonic() - session.last_poll
            if idle > limit:
                LOG.info("liveview: auto-stop (%s, %.0f s without a client poll)", state, idle)
                self.stop(reason="no client" if state == "streaming" else "paused with no client")
                return
        # Safety net for an interrupted stop()/pause() (the worker is gone but the state is stale).
        if state in ("stopping", "pausing", "resuming") and session.job is None \
                and time.monotonic() - session.state_since > 15.0:
            with self._lock:
                if self._session is session and session.job is None:
                    if state == "pausing":
                        session.state = "paused"
                        session.state_since = time.monotonic()
                        publish = {"state": "paused", "seq": session.seq_last}
                    else:
                        session.state = "stopped"
                        session.state_since = time.monotonic()
                        self._session = None
                        self._last = self._summary(session)
                        self._last["reason"] = "the worker exited"
                        publish = {"state": "stopped", "reason": "the worker exited",
                                   "seq": session.seq_last, "frames": session.frames}
                else:
                    publish = None
            if publish is not None:
                self._publish(publish)


def _json_dumps(obj) -> str:
    return json.dumps(obj, separators=(",", ":"))


def _read_json(path):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return None


def _g(value) -> str:
    try:
        return f"{float(value):g}"
    except (TypeError, ValueError):
        return ""


def _focus_boot(app) -> str:
    """The core's boot id; a record written under another one is stale ("" when untellable)."""
    try:
        return app.clock.boot_id()
    except Exception:
        return ""


def _focus_hfr(record) -> float | None:
    """The usable HFR of a ``night.focus`` record (None when it has none)."""
    try:
        return float(record["best_hfr_px"]) if record is not None else None
    except (KeyError, TypeError, ValueError):
        return None


def tonight_focus(app) -> dict | None:
    """Tonight's ``night.focus`` record, or None without one this boot (3.2).

    The same staleness rule the core's ``status.night.focus`` uses, so the Focus row and the
    ``status.liveview`` mirror never disagree: a record from another boot (or without a boot id)
    is not tonight's."""
    record = app.state.get(NIGHT_FOCUS_STATE_KEY)
    if not isinstance(record, dict):
        return None
    boot = _focus_boot(app)
    if not record.get("boot_id") or (boot and record.get("boot_id") != boot):
        return None
    return record


def tonight_best_hfr(app) -> float | None:
    """Tonight's best HFR in px from ``night.focus``; None without one this boot (3.2)."""
    return _focus_hfr(tonight_focus(app))


def record_focus(app, hfr_px, seq) -> bool:
    """Write ``night.focus`` when this frame's HFR improves on tonight's best (3.2); True if it did.

    Only keeps the one number the Tonight checklist and the Focus row show; the live session's own
    best stays in the session (``status.liveview.best_hfr_px``).  A stale record is replaced."""
    try:
        value = float(hfr_px)
    except (TypeError, ValueError):
        return False
    record = tonight_focus(app)
    if record is not None:
        try:
            if float(record.get("best_hfr_px")) <= value:
                return False
        except (TypeError, ValueError):
            pass
    app.state.set(NIGHT_FOCUS_STATE_KEY, {"best_hfr_px": round(value, 3),
                                          "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                                          "seq": int(seq) if isinstance(seq, int) else seq,
                                          "boot_id": _focus_boot(app)})
    return True


# --- plugin entry points ---------------------------------------------------------------------------

def manager(app) -> "LiveViewManager | None":
    """The manager registered by ``register(app)`` (None when the module was skipped)."""
    return getattr(app, "liveview", None)


def active(app) -> bool:
    """True while a live-view session exists (starting/streaming/paused/resuming)."""
    instance = manager(app)
    return bool(instance is not None and instance.active())


def pause(app) -> dict:
    """Stop the worker and wait for the camera lock to be released (Where am I, design 4.4)."""
    instance = manager(app)
    if instance is None:
        return {"was_active": False, "paused": False, "reason": "live view is not loaded"}
    return instance.pause()


def stop(app, reason: str = "client") -> dict:
    """End a live-view session through its normal stop path (N3: Stop Ekos uses this first).

    The worker switches the stream off and restores the camera before it exits, and the ``camera``
    lock is released, so a caller that is about to take INDI down (Stop Ekos) starts from a clean
    camera.  Idempotent and never raises for "nothing running"; the manager's own errors surface as
    an alert, exactly as for a client stop.
    """
    instance = manager(app)
    if instance is None:
        return {"stopped": False, "reason": "live view is not loaded"}
    return instance.stop(reason)


def resume(app) -> dict:
    """Restart a paused live view (re-acquires the camera lock); never raises for a non-pause."""
    instance = manager(app)
    if instance is None:
        return {"resumed": False, "reason": "live view is not loaded"}
    return instance.resume()


def register(app) -> None:
    """Wire the live-view endpoints into the app core (called by adp_app._load_features)."""
    _bind_core(app)
    instance = LiveViewManager(app)
    app.liveview = instance

    def frame_handler(request):
        raw = (request.query.get("after") or ["0"])[0]
        try:
            after = int(raw)
        except (TypeError, ValueError):
            raise _error(400, "bad_request", "after must be an integer sequence number") from None
        return instance.frame(after)

    app.route("POST", "/api/liveview/start", lambda request: instance.start(request.json))
    app.route("POST", "/api/liveview/settings", lambda request: instance.settings(request.json))
    app.route("GET", "/api/liveview/frame", frame_handler, gate=False)
    app.route("POST", "/api/liveview/stop", lambda request: instance.stop("client"), gate=False)
    app.status_provider("liveview", instance.status)
    LOG.info("adp_liveview_api registered (spool %s)", instance.spool_dir())
