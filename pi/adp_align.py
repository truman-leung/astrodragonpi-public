#!/usr/bin/env python3
"""adp_align -- the alignment feature module for the ADP web app (design section 3.3 and 5.5).

Registered by ``adp_app`` via ``register(app)``. It exposes the four alignment job kinds and the small
read-only helpers the Align screen needs. Standard library only.

When a job's params carry no explicit ``site_lat``/``site_lon``, the night site set on the Align
screen (``adp_gps``, phase-2 GPS) is filled in first: slew and align get lat/lon/height, watch
lat/lon only (as its tool takes no height).  Without a night site the toolkit's balcony default
applies, exactly as before.

Job kinds (``POST /api/jobs {"kind": ..., "params": {...}}``)
============================================================

``capture`` -> ``dragon-capture <object> --json [--exposure --gain --offset --frames --interval
--bursts]`` (holds ``camera``).  ``params``: ``object`` (required), ``preset`` (``slew`` | ``watch`` |
``align``, default ``slew``) and any of the five capture values, which override the preset. The
preset's last-used values are remembered in ``state.json`` (``align.capture_presets``). The result is
``{"bursts": [<record>, ...], "summary": <dragon-capture summary>}``.

``slew`` -> ``dragon-slew <watch_dir> --label L --app --control <ctl> --events <ev> [--hint-ra ...
--hint-dec ... --slew-deg ... --first ... --frames ... --settle-s ... --travel-deg ... --site-*]``.
``params``: ``watch_dir`` or ``capture_job_id`` (a finished ``capture`` job whose summary carries the
watch dir), ``label`` (proposed when absent), ``hint_ra``/``hint_dec``, ``slew_deg``, ``first``,
``frames``, ``settle_s``, ``site_lat``/``site_lon``/``site_height``, ``travel_deg``. The job is
started with ``motion=True``, so ``POST /api/stop`` cancels it at any stage (section 4.4/5.6); it
holds the ``motion`` lock only while a ``slewing`` event is in flight (section 4.4/5.5). Job states
come from the tool's ``--events`` ndjson: ``waiting_cycle`` -> ``waiting_input``
(``waiting_for="cycle"``),
``waiting_frames``/``settling``/``solving`` -> ``running`` with ``waiting_for`` naming the phase,
``slewing`` -> ``running`` (and the ``motion`` lock), ``cycle_result`` -> the job result and one
``app.travel.add_move(pos_after - pos_before)``, ``abort`` -> recorded in the result. Inputs:
``cycle`` and ``quit`` append ``{"cmd": "..."}`` to the control file.

``watch`` -> ``dragon-watch <watch_dir> --label L --marks-file <marks> [--hint-ra --hint-dec
--max-frames --site-lat --site-lon]`` (no solver lock, section 4.4). The job sits in
``waiting_input`` (``waiting_for="marks"``) for its whole life. Inputs: ``mark_slew`` -> a ``slew``
line, ``mark_move`` -> a ``move`` line, ``quit`` -> cancel the job.

``align`` -> ``dragon-align <raw_dir> --label L (--hint-ra H --hint-dec D | --blind) [--site-*]``
(holds ``solver``). Result: ``{"output_dir", "summary", "corrections": [...]}``.

Read-only helpers (Feature-module routes)
=========================================

``GET  /api/align/presets`` -> ``{"presets": {<preset>: {exposure, gain, offset, frames, interval,
bursts}}, "defaults": {...}}`` (last-used values merged over the section 3.3 defaults).
``POST /api/align/presets {"preset": ..., <values>}`` -> save the last-used values for one preset.
``GET  /api/align/labels?preset=slew&object=north-1`` -> the proposed label (``<object>``,
``<object>-2``, ...) that does not collide in the validation root, plus ``next_label`` and ``root``.
``GET  /api/align/trend?preset=slew&label=X`` (or ``?job_id=...``) -> the pole-error trend from the
run's ``cycles.ndjson`` (``slew``) or ``summary.json`` (``align``); ``GET .../trend`` without a run
returns the newest matching run when ``?newest=1``.
``GET  /api/align/folders?limit=20`` -> the newest capture object folders (the Timelapse picker):
``{"folders": [{"path", "date", "object", "bursts", "newest_at"}, ...]}``, newest first.
``GET  /api/align/hint`` -> the pre-fill hint from the last Where am I solve
(``state.json`` key ``whereami.last_solve`` = ``{ra_h, dec_deg, solved_at, mono_s}``, section 3.7).

While the SSD is not answering (``app.storage.ssd_state()`` is ``stale``), ``labels``, ``folders``,
a ``trend`` whose run is on the SSD and all four job starts answer 503 ``storage_stale`` at once
instead of blocking on the disk; an SSD that is not there means the buffer, as in the wrappers.

A job that the wrapper refuses (exit 2, "refused: <path> exists") keeps the tool's line verbatim in
``result["refused"]`` and adds ``result["next_label"]`` / ``result["message"]`` ("use <next>").

Deviations from the spec text: the slewing control/events files live in ``<state>/align/<token>/``
(``control``, ``events.ndjson``) rather than inside the core job directory, because the core creates
the job directory after the argv is fixed; the directory is removed when the job ends. The ``watch``
marks file lives there too.
"""
from __future__ import annotations

import importlib
import json
import logging
import os
import re
import shutil
import threading
import time
import uuid
from pathlib import Path

from adp_app import NIGHT_ALIGN_STATE_KEY, SSD_STATE_WAIT_S, TERMINAL_STATES, ApiError

LOG = logging.getLogger("adp_app.align")

PRESETS_KEY = "align.capture_presets"
WHEREAMI_STATE_KEY = "whereami.last_solve"

# The section 3.3 capture presets (they mirror the dragon-capture usage line and the wrapper docs:
# slew = defaults, watch = --interval 240, align = --frames 5 --bursts 2 --interval 300).
CAPTURE_FIELDS = ("exposure", "gain", "offset", "frames", "interval", "bursts")
CAPTURE_PRESETS = {
    "slew": {"exposure": 1.0, "gain": 260, "offset": 10, "frames": 3, "interval": 15.0, "bursts": 0},
    "watch": {"exposure": 1.0, "gain": 260, "offset": 10, "frames": 3, "interval": 240.0, "bursts": 0},
    "align": {"exposure": 1.0, "gain": 260, "offset": 10, "frames": 5, "interval": 300.0, "bursts": 2},
}
# Validation-dir prefixes (the wrappers use <date>_<prefix>_<label>).
PRESET_PREFIX = {"slew": "slew", "watch": "polarwatch", "align": "field"}
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# A label becomes one path segment of the validation directory (<date>_<prefix>_<label>), so it is
# allowlisted: a slash, a leading dot/dash or ".." would let the wrappers' output handling escape
# the validation root (B1, review 2026-11-08).
LABEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$")

# The capture-folder listing (GET /api/align/folders, the Timelapse picker): the AstroDMx /
# dragon-capture layout is <date>/<object>/<HHhMMmSSs>/, so only those three levels are touched.
BURST_DIR_RE = re.compile(r"^\d{2}h\d{2}m\d{2}s$")
FOLDER_SKIP = frozenset({".dragon-capture-staging", "validation", "ekos"})
FOLDER_SCAN_DATES = 14          # only the most recent date directories are listed
FOLDERS_LIMIT_DEFAULT = 20
FOLDERS_LIMIT_MAX = 100

# The Where am I hint is stale after 30 min (O4); the card says how long the solve stays valid.
HINT_STALE_S = 30 * 60.0

# How often the slew events tailer polls its file.
EVENTS_POLL_S = 0.2

# Watch marks are idempotent (the server is the authority against reloads, retries and two phones
# tapping at once): a client-generated mark_id is remembered per job (a bounded, oldest-evicted set)
# and a repeat of the same kind within MARK_DUP_WINDOW_S of the previous one is ignored too. Marks
# are minutes apart in practice, so the window can never swallow a real one.
MARK_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
MARK_ID_MEMORY = 64
MARK_DUP_WINDOW_S = 2.0

# The SSD is only touched after app.storage.ssd_state() (measured on its own thread) says it answers:
# a hung disk (H12) blocks every is_dir/iterdir/read on it, and with it the request thread.
SSD_STALE = ("the SSD is not answering (is it hung or gone?): the alignment folders have to wait; "
             "try again, or reboot the Pi")
EXIT_SSD_WAIT_S = 5.0           # a finished job waits this long for a slow SSD before giving up


# --- paths -----------------------------------------------------------------------------------------

def _reachable(app, path, wait_s: float = SSD_STATE_WAIT_S) -> bool:
    """Whether ``path`` may be read now: False on an SSD that is not there, 503 on a hung one."""
    if not Path(os.path.normpath(path)).is_relative_to(Path(app.config.ssd_root)):
        return True
    state = app.storage.ssd_state(wait_s)
    if state == "stale":
        raise ApiError(503, "storage_stale", SSD_STALE)
    return state != "absent"


def validation_root(app) -> Path:
    """The validation root the wrappers use: the SSD when it is a writable exfat tree, else the buffer.

    503 ``storage_stale`` while the SSD is not answering (see :func:`capture_root`)."""
    return capture_root(app) / "validation"


def capture_root(app) -> Path:
    """The capture root (AstroDMx layout) the wrappers use: the SSD's tree, else the buffer.

    503 ``storage_stale`` while the SSD is not answering: the buffer would then be the wrong answer
    (labels already used on the SSD look free, its folders look gone), and the wrappers touch the
    SSD first anyway, so a job started now would hang too."""
    state = app.storage.ssd_state()
    if state == "stale":
        raise ApiError(503, "storage_stale", SSD_STALE)
    if state == "ok":
        return Path(app.config.ssd_root) / "Astrophotography"
    return Path(app.config.buffer_root)


def _date_str(ref_dir) -> str:
    """The AstroDMx date folder above ``ref_dir`` when it is ``YYYY-MM-DD``, else today (the wrapper rule)."""
    if ref_dir is not None:
        parent = Path(ref_dir).parent.name
        if DATE_RE.match(parent):
            return parent
    return time.strftime("%Y-%m-%d", time.localtime())


def out_dir(app, preset: str, label: str, ref_dir=None) -> Path:
    return validation_root(app) / f"{_date_str(ref_dir)}_{PRESET_PREFIX[preset]}_{label}"


def object_for(preset: str, params: dict) -> str:
    """The object name used for a label proposal (the watch/raw dir basename by default)."""
    given = params.get("object")
    if isinstance(given, str) and given.strip():
        return given.strip()
    for key in ("watch_dir", "raw_dir"):
        value = params.get(key)
        if isinstance(value, str) and value.strip():
            return Path(value).name
    return "align"


def existing_labels(app, preset: str, ref_dir=None, root=None) -> list[str]:
    """Labels already used for this preset and date in the validation root (``root`` when known)."""
    root = validation_root(app) if root is None else root
    prefix = f"{_date_str(ref_dir)}_{PRESET_PREFIX[preset]}_"
    labels = []
    try:
        entries = sorted(root.iterdir())
    except OSError:
        return labels
    for entry in entries:
        name = entry.name
        if name.startswith(prefix):
            labels.append(name[len(prefix):])
    return labels


def propose_label(app, preset: str, object_name: str, ref_dir=None, used=None) -> str:
    """``<object>``, ``<object>-2``, ... -- the first label whose validation dir does not exist.

    The object name may contain anything a capture folder does (spaces, '#'); the proposal is made
    label-shaped first, because it becomes one path segment of the validation directory (B1).
    ``used`` is an ``existing_labels`` result the caller already has.
    """
    used = set(existing_labels(app, preset, ref_dir) if used is None else used)
    base = _safe_proposal(object_name)
    if base not in used:
        return base
    n = 2
    while _suffixed(base, n) in used:
        n += 1
    return _suffixed(base, n)


def alternate_label(app, preset: str, object_name: str, label: str, ref_dir=None, used=None) -> str:
    """The first free label for ``object_name`` other than ``label`` (the "use <next>" suggestion)."""
    base = _safe_proposal(object_name)
    used = set(existing_labels(app, preset, ref_dir) if used is None else used) | {label}
    if base not in used:
        return base
    n = 2
    while _suffixed(base, n) in used:
        n += 1
    return _suffixed(base, n)


def check_label(label: str) -> str:
    """B1: a label must be one safe path segment of ``<date>_<prefix>_<label>``; 400 otherwise.

    The wrappers build ``$VALIDATION_ROOT/<date>_<prefix>_<label>`` and (on a refusal) remove the
    directory again, so a label with ``/``, ``..``, a leading ``-``/``.`` or a control character
    used to reach outside the validation root (review 2026-11-08, B1).
    """
    if not LABEL_RE.match(label) or ".." in label:
        raise ApiError(400, "bad_request",
                       "label must be 1-64 characters of A-Za-z0-9 . _ + -, start with a letter or "
                       "digit, and must not contain '..'", detail={"label": label})
    return label


def sanitize_label(text: str) -> str:
    """A label-shaped version of a proposal (object names may contain spaces, '#' and the like)."""
    cleaned = re.sub(r"[^A-Za-z0-9._+-]+", "-", str(text))
    while ".." in cleaned:
        cleaned = cleaned.replace("..", ".")
    return re.sub(r"^[^A-Za-z0-9]+", "", cleaned)[:64] or "run"


def _safe_proposal(label: str) -> str:
    """A proposed label, made label-shaped when the object name it came from is not."""
    return label if LABEL_RE.match(label) and ".." not in label else sanitize_label(label)


def _suffixed(base: str, n: int) -> str:
    """``<base>-<n>`` kept label-shaped (<=64 characters) even for a long object name."""
    suffix = f"-{n}"
    return base[: 64 - len(suffix)] + suffix


# --- helpers ---------------------------------------------------------------------------------------

def _append_line(path: Path, line: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(line if line.endswith("\n") else line + "\n")


def _append_cmd(path: Path, command: str) -> None:
    _append_line(path, json.dumps({"cmd": command}))


def _num(params: dict, key: str, default=None, *, minimum=None, label=None):
    value = params.get(key, default)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ApiError(400, "bad_request", f"{label or key} must be a number")
    value = float(value)
    if minimum is not None and value < minimum:
        raise ApiError(400, "bad_request", f"{label or key} must be >= {minimum:g}")
    return value


def _text(params: dict, key: str, *, required=False) -> str | None:
    value = params.get(key)
    if value is None:
        if required:
            raise ApiError(400, "bad_request", f"{key} is required")
        return None
    if not isinstance(value, str) or not value.strip():
        raise ApiError(400, "bad_request", f"{key} must be a non-empty string")
    return value.strip()


def _hint_argv(params: dict) -> list[str]:
    ra = _num(params, "hint_ra")
    dec = _num(params, "hint_dec")
    if (ra is None) != (dec is None):
        raise ApiError(400, "bad_request", "hint_ra and hint_dec go together")
    return ["--hint-ra", f"{ra:g}", "--hint-dec", f"{dec:g}"] if ra is not None else []


def _site_argv(params: dict, *, height=True) -> list[str]:
    args = []
    lat = _num(params, "site_lat")
    lon = _num(params, "site_lon")
    if (lat is None) != (lon is None):
        raise ApiError(400, "bad_request", "site_lat and site_lon go together")
    if lat is not None:
        args += ["--site-lat", f"{lat:g}", "--site-lon", f"{lon:g}"]
    if height:
        alt = _num(params, "site_height")
        if alt is not None:
            args += ["--site-height", f"{alt:g}"]
    return args


def _night_site_params(app, params: dict, *, height: bool) -> dict:
    """Fill the night site (adp_gps) into a job's params when the request gave no site_*.

    Every slew/watch/align (timelapse) job started from the app uses the night site set on the
    Align screen; explicit ``site_lat``/``site_lon`` in the request still win.  The module is
    optional (ADP_APP_FEATURES), so a missing adp_gps leaves the params untouched.
    """
    try:
        module = importlib.import_module("adp_gps")
    except Exception:                       # the module is optional (ADP_APP_FEATURES)
        return params
    fill = getattr(module, "night_site_params", None)
    return fill(app, params, height=height) if callable(fill) else params


def _label_for(app, preset: str, params: dict, ref=None) -> str:
    """The run's label: the request's (checked, B1) when given, else a label-shaped proposal."""
    label = _text(params, "label")
    if label is not None:
        return check_label(label)
    return _safe_proposal(propose_label(app, preset, object_for(preset, params), ref))


def _ref_dir(preset: str, params: dict):
    key = "raw_dir" if preset == "align" else "watch_dir"
    value = params.get(key)
    return value if isinstance(value, str) and value.strip() else None


def _console_lines(job) -> list[str]:
    return [line.strip() for line in job.console_text().splitlines() if line.strip()]


def refusal_line(job) -> str | None:
    """The tool's own refusal line (section 5.2 exit 2), verbatim."""
    for line in reversed(_console_lines(job)):
        lowered = line.lower()
        if lowered.startswith("refused:") or "refused:" in lowered:
            return line
    return None


def refusal_result(app, job, preset: str, params: dict) -> dict | None:
    """The section 5.5 refusal payload: verbatim line plus a "use <next>" suggestion."""
    if job.exit_code != 2:
        return None
    line = refusal_line(job)
    if line is None:
        return None
    ref = _ref_dir(preset, params)
    try:
        nxt = propose_label(app, preset, object_for(preset, params), ref)
    except ApiError as exc:            # a hung SSD: keep the refusal, without a suggestion
        LOG.warning("no label suggestion for job %s: %s", job.id, exc.message)
        return {"refused": line, "next_label": None, "message": line}
    return {"refused": line, "next_label": nxt, "message": f"{line} -- use {nxt}"}


# --- capture presets -------------------------------------------------------------------------------

def capture_values(app, preset: str, params: dict) -> dict:
    """The preset defaults, then the remembered last-used values, then the request's overrides."""
    values = dict(CAPTURE_PRESETS[preset])
    stored = app.state.get(PRESETS_KEY)
    remembered = stored.get(preset) if isinstance(stored, dict) else None
    if isinstance(remembered, dict):
        for key in CAPTURE_FIELDS:
            if remembered.get(key) is not None:
                values[key] = remembered[key]
    for key in CAPTURE_FIELDS:
        if params.get(key) is not None:
            values[key] = params[key]
    # normalise (the request values are unvalidated JSON)
    values["exposure"] = _num(values, "exposure", minimum=0.001)
    values["gain"] = int(_num(values, "gain", minimum=0))
    values["offset"] = int(_num(values, "offset", minimum=0))
    values["frames"] = int(_num(values, "frames", minimum=1))
    values["interval"] = _num(values, "interval", minimum=0.1)
    values["bursts"] = int(_num(values, "bursts", minimum=0))
    return values


def remember_capture(app, preset: str, values: dict) -> None:
    stored = app.state.get(PRESETS_KEY)
    stored = dict(stored) if isinstance(stored, dict) else {}
    stored[preset] = {key: values[key] for key in CAPTURE_FIELDS}
    stored[preset]["at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    app.state.set(PRESETS_KEY, stored)


# --- slew event tailer -----------------------------------------------------------------------------

class _NdjsonTail:
    """Tails an append-only ndjson file from a remembered offset; only complete lines are consumed."""

    def __init__(self, path, poll_s: float = EVENTS_POLL_S):
        self.path = Path(path)
        self.poll_s = poll_s
        self.offset = 0
        self.pending = b""

    def poll(self) -> list[dict]:
        try:
            with self.path.open("rb") as handle:
                if handle.seek(0, 2) < self.offset:      # rotated or truncated: start from the top
                    self.offset, self.pending = 0, b""
                handle.seek(self.offset)
                chunk = handle.read()
                self.offset = handle.tell()
        except OSError:
            return []
        self.pending += chunk
        complete, _, self.pending = self.pending.rpartition(b"\n")
        records = []
        for raw in complete.split(b"\n"):
            if not raw.strip():
                continue
            try:
                record = json.loads(raw.decode("utf-8", "replace"))
            except ValueError:
                continue
            if isinstance(record, dict):
                records.append(record)
        return records


class SlewController:
    """Translates a ``dragon-slew --events`` stream into job states, the motion lock and travel moves."""

    def __init__(self, app, job, control_path: Path, events_path: Path):
        self.app = app
        self.job = job
        self.control_path = Path(control_path)
        self.events_path = Path(events_path)
        self.handler = f"{job.kind} {job.id}"
        self.cycles: list[dict] = []
        self._tail = _NdjsonTail(self.events_path)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # lifecycle
    def start(self) -> None:
        # A job that already exited (or a stop() that ran first) must not start a tailer thread:
        # _start_slew creates the controller after job.start(), and a job that fails at once can
        # have run on_exit before the controller exists. Starting it anyway would leak the thread.
        if self._stop.is_set() or self.job.state in TERMINAL_STATES:
            return
        self._thread = threading.Thread(target=self._run, name=f"slew-{self.job.id}", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.5)
        self.motion_off()

    def _run(self) -> None:
        while not self._stop.is_set():
            for event in self._tail.poll():
                try:
                    self.handle_event(event)
                except Exception as exc:      # never let a bad event kill the tailer
                    LOG.error("slew %s: bad event %r: %s", self.job.id, event.get("event"), exc)
            self._stop.wait(self._tail.poll_s)

    # inputs
    def cycle(self) -> None:
        _append_cmd(self.control_path, "cycle")

    def quit(self) -> None:
        _append_cmd(self.control_path, "quit")

    # motion lock: held only while a slew press is in flight (section 4.4/5.5)
    # job.locks is read under the job's own lock by to_dict()/_wait; mutate it there too.
    def motion_on(self) -> None:
        # stop() has been called (or the tailer is finishing a batch past it): a late event must not
        # re-acquire the lock a stopping controller has already released.
        if self._stop.is_set() or "motion" in self.job.locks:
            return
        if self.app.locks.acquire("motion", self.handler):
            with self.job._lock:
                self.job.locks = ("motion",)
            return
        holder = self.app.locks.holder("motion") or "another action"
        self.app.alert("slew_motion_conflict",
                       f"a slew cycle is moving while {holder} holds the motion lock", "error")

    def motion_off(self) -> None:
        if "motion" not in self.job.locks:
            return
        self.app.locks.release("motion", self.handler)
        with self.job._lock:
            self.job.locks = ()

    # event translation
    def handle_event(self, event: dict) -> None:
        name = event.get("event")
        if name == "waiting_cycle":
            self.job.waiting("cycle")
        elif name == "waiting_frames":
            phase = f"frames {event.get('set')}".strip()
            self.job.set_state("running", waiting_for=phase)
        elif name == "slewing":
            self.motion_on()
            self.job.set_state("running", waiting_for="slewing")
        elif name in ("settling", "solving"):
            self.motion_off()
            self.job.set_state("running", waiting_for=name)
        elif name == "cycle_result":
            self.motion_off()
            self._cycle_result(event)
        elif name == "abort":
            self.motion_off()
            self._abort(event)

    def _cycle_result(self, event: dict) -> None:
        record = event.get("record")
        entry = None
        if isinstance(record, dict):
            reading = record.get("reading") if isinstance(record.get("reading"), dict) else {}
            advice = record.get("advice") if isinstance(record.get("advice"), dict) else {}
            entry = {"cycle": record.get("cycle"), "started_utc": record.get("started_utc"),
                     "direction": record.get("direction"), "commanded_deg": record.get("commanded_deg"),
                     "pos_before_deg": record.get("pos_before_deg"), "pos_after_deg": record.get("pos_after_deg"),
                     "pole_error_deg": reading.get("pole_error_deg"),
                     "pole_sigma_deg": reading.get("pole_sigma_deg"),
                     "rate_ratio": reading.get("rate_ratio"),
                     "advice": advice.get("status"), "advice_reason": advice.get("reason"),
                     "move": advice.get("move")}
            self.cycles.append(entry)
            if entry.get("pole_error_deg") is not None:
                # night.alignment (3.2): the Tonight checklist's alignment step
                try:
                    record_alignment(self.app, entry["pole_error_deg"], entry.get("advice"),
                                     self.job.id)
                except Exception as exc:      # a status record must never break the cycle
                    LOG.warning("storing the alignment result failed: %s", exc)
            try:
                delta = float(record["pos_after_deg"]) - float(record["pos_before_deg"])
                self.app.travel.add_move(delta, f"slew cycle {record.get('cycle')}")
            except (KeyError, TypeError, ValueError):
                pass
        self.job.set_result({"cycles": list(self.cycles), "last_cycle": entry,
                             "position_deg": (entry or {}).get("pos_after_deg")})

    def _abort(self, event: dict) -> None:
        result = self.job.result if isinstance(self.job.result, dict) else {}
        result = dict(result)
        result["abort"] = {"cycle": event.get("cycle"), "reason": event.get("reason")}
        result["cycles"] = list(self.cycles)
        self.job.set_result(result)


# --- job starters ----------------------------------------------------------------------------------

def record_alignment(app, pole_error_deg, advice=None, job_id=None) -> bool:
    """Write ``night.alignment`` when a cycle brought a pole error (night-start 3.2).

    Called by the slew controller on every ``cycle_result`` and by the watch/align exits with the
    newest reading their run wrote.  The record is keyed by boot id (stale after a reboot) and is
    what ``status.night.alignment`` shows.  True when a record was written."""
    try:
        value = float(pole_error_deg)
    except (TypeError, ValueError):
        return False
    if app is None or value != value:                       # NaN: no usable reading
        return False
    try:
        boot = app.clock.boot_id()
    except Exception:
        boot = ""
    app.state.set(NIGHT_ALIGN_STATE_KEY,
                  {"pole_error_deg": round(value, 4), "advice": str(advice) if advice else None,
                   "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                   "job_id": job_id, "boot_id": boot})
    return True


def _record_last_alignment(app, points, job_id) -> None:
    """Record the newest usable pole error of a trend point list (watch/align exits)."""
    newest = None
    for point in points or []:
        if isinstance(point, dict) and point.get("pole_error_deg") is not None:
            newest = point
    if newest is not None:
        try:
            record_alignment(app, newest.get("pole_error_deg"), newest.get("advice"), job_id)
        except Exception as exc:      # a status record must never lose the job's result
            LOG.warning("storing the alignment result failed: %s", exc)


def _ctl_dir(app, job_hint: str) -> Path:
    """A per-start scratch directory for the tool's control/marks/events files (removed at job end)."""
    root = app.paths.root / "align"
    root.mkdir(parents=True, exist_ok=True)
    token = f"{time.strftime('%Y%m%dT%H%M%S', time.gmtime())}-{job_hint}-{uuid.uuid4().hex[:6]}"
    path = root / token
    path.mkdir(parents=True, exist_ok=True)
    return path


def _cleanup_ctl(ctl_dir: Path) -> None:
    try:
        shutil.rmtree(ctl_dir, ignore_errors=True)
    except OSError:
        pass


def _start_capture(app, params: dict):
    obj = _text(params, "object", required=True)
    preset = params.get("preset", "slew")
    if preset not in CAPTURE_PRESETS:
        raise ApiError(400, "bad_request", f"unknown preset {preset!r}",
                       detail={"presets": sorted(CAPTURE_PRESETS)})
    values = capture_values(app, preset, params)
    argv = [app.bin("dragon-capture"), obj, "--json",
            "--exposure", f"{values['exposure']:g}", "--gain", str(values["gain"]),
            "--offset", str(values["offset"]), "--frames", str(values["frames"]),
            "--interval", f"{values['interval']:g}", "--bursts", str(values["bursts"])]
    # The AstroDMx object dir the tool writes into (its ledger capture.ndjson lives there too), so a
    # running capture job can be pointed at a live capture tree (Where am I frame reuse, section 4.4).
    object_dir = capture_root(app) / time.strftime("%Y-%m-%d", time.localtime()) / obj
    public = {"object": obj, "preset": preset, "object_dir": str(object_dir),
              "ledger": str(object_dir / "capture.ndjson"),
              **{key: values[key] for key in CAPTURE_FIELDS}}
    job = app.jobs.start("capture", argv, public, locks=("camera",), output_dir=object_dir,
                         on_exit=lambda finished: _capture_exit(app, finished))
    remember_capture(app, preset, values)
    return job


def _capture_exit(app, job) -> None:
    bursts = []
    summary = None
    for line in _console_lines(job):
        if not line.startswith("{"):
            continue
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if not isinstance(record, dict):
            continue
        if record.get("tool") == "dragon-capture" and "bursts" in record:
            summary = record
        elif "burst" in record:
            bursts.append(record)
    result = {"bursts": bursts, "summary": summary}
    if job.exit_code == 2:
        line = refusal_line(job)
        if line:
            result["refused"] = line
            result["message"] = line
    job.set_result(result)


def _resolve_watch_dir(app, params: dict) -> str:
    watch_dir = _text(params, "watch_dir")
    if watch_dir is None:
        capture_id = _text(params, "capture_job_id")
        if capture_id is None:
            raise ApiError(400, "bad_request", "watch_dir or capture_job_id is required")
        source = app.jobs.get(capture_id)
        if source is None:
            raise ApiError(404, "job_not_found", f"no capture job {capture_id!r}")
        summary = (source.result or {}).get("summary") if isinstance(source.result, dict) else None
        watch_dir = summary.get("watch_dir") if isinstance(summary, dict) else None
        if not isinstance(watch_dir, str) or not watch_dir:
            raise ApiError(409, "no_watch_dir",
                           f"capture job {capture_id} has no watch dir (is it finished?)")
    path = Path(watch_dir)
    if not _reachable(app, path) or not path.is_dir():
        raise ApiError(400, "bad_request", f"{watch_dir}: not a directory")
    return str(path)


def slew_cycle_active(app) -> bool:
    """True while a slew job is running (contract 4.4: a nudge/hold/step is refused then).

    The slew job keeps the ``motion`` lock only while a ``slewing`` event is in flight (Where am I
    relies on that), so its kind and active state -- not the lock -- is the test. ``adp_mount``
    refuses arm/hold/step with 409 ``slew_running`` while this is True.
    """
    try:
        return any(job.kind == "slew" and job.state not in TERMINAL_STATES
                   for job in app.jobs.active())
    except Exception:      # a module without jobs (unit tests) simply has no slew cycle running
        return False


def _start_slew(app, params: dict):
    params = _night_site_params(app, params, height=True)
    watch_dir = _resolve_watch_dir(app, params)
    label = _label_for(app, "slew", params, watch_dir)
    output = out_dir(app, "slew", label, watch_dir)
    ctl = _ctl_dir(app, "slew")
    control = ctl / "control"
    events = ctl / "events.ndjson"
    argv = [app.bin("dragon-slew"), watch_dir, "--label", label, "--app",
            "--control", str(control), "--events", str(events)]
    argv += _hint_argv(params)
    slew_deg = _num(params, "slew_deg", minimum=0.1)
    if slew_deg is not None:
        argv += ["--slew-deg", f"{slew_deg:g}"]
    first = params.get("first")
    if first is not None:
        if first not in ("west", "east"):
            raise ApiError(400, "bad_request", "first must be west or east")
        argv += ["--first", first]
    frames = _num(params, "frames", minimum=2)
    if frames is not None:
        argv += ["--frames", str(int(frames))]
    settle = _num(params, "settle_s", minimum=0.0)
    if settle is not None:
        argv += ["--settle-s", f"{settle:g}"]
    travel = _num(params, "travel_deg", minimum=1.0)
    if travel is not None:
        argv += ["--travel-deg", f"{travel:g}"]
    argv += _site_argv(params)
    public = {"watch_dir": watch_dir, "label": label, "control": str(control), "events": str(events),
              "hint_ra": _num(params, "hint_ra"), "hint_dec": _num(params, "hint_dec")}

    holder: dict = {}

    def cycle_action(job, payload):
        holder["controller"].cycle()
        job.set_state("running", waiting_for="cycle")

    def quit_action(job, payload):
        holder["controller"].quit()

    def on_exit(job):
        # on_exit can run before _start_slew has created the controller (a job that fails during
        # start); the flag tells the tailer below not to start at all, so its thread cannot leak.
        holder["exited"] = True
        controller = holder.get("controller")
        if controller is not None:
            controller.stop()
        _cleanup_ctl(ctl)
        refused = refusal_result(app, job, "slew", params)
        if refused:
            job.set_result({**(job.result or {}), **refused})
            app.alert("align_refused", refused["message"], "warn")

    try:
        # motion=True: POST /api/stop cancels a slew job at any stage, even when a hold/step holds
        # the motion lock and the slew job itself never got it (contract 4.4/5.6, C9).
        job = app.jobs.start("slew", argv, public, output_dir=output, on_exit=on_exit,
                             input_actions={"cycle": cycle_action, "quit": quit_action},
                             motion=True)
    except ApiError:
        _cleanup_ctl(ctl)
        raise
    controller = SlewController(app, job, control, events)
    holder["controller"] = controller
    if holder.get("exited") or job.state in TERMINAL_STATES:
        controller.stop()
    else:
        controller.start()
    return job


def _start_watch(app, params: dict):
    params = _night_site_params(app, params, height=False)
    watch_dir = _resolve_watch_dir(app, params)
    label = _label_for(app, "watch", params, watch_dir)
    output = out_dir(app, "watch", label, watch_dir)
    ctl = _ctl_dir(app, "watch")
    marks = ctl / "marks"
    argv = [app.bin("dragon-watch"), watch_dir, "--label", label, "--marks-file", str(marks)]
    argv += _hint_argv(params)
    max_frames = _num(params, "max_frames", minimum=1)
    if max_frames is not None:
        argv += ["--max-frames", str(int(max_frames))]
    poll_s = _num(params, "poll_s", minimum=0.1)
    if poll_s is not None:
        argv += ["--poll-s", f"{poll_s:g}"]
    argv += _site_argv(params, height=False)
    public = {"watch_dir": watch_dir, "label": label, "marks": str(marks),
              "hint_ra": _num(params, "hint_ra"), "hint_dec": _num(params, "hint_dec")}

    # Idempotency state, one per watch job (a closure, so it dies with the job). marks are minutes
    # apart in practice, so the 2 s window only ever catches a reload/double-tap/retry.
    seen_ids: dict[str, None] = {}
    last_at: dict[str, float] = {}
    marks_lock = threading.Lock()

    def mark(job, payload, kind):
        payload = payload if isinstance(payload, dict) else {}
        mark_id = payload.get("mark_id")
        with marks_lock:
            if mark_id is not None:
                if not isinstance(mark_id, str) or not MARK_ID_RE.match(mark_id):
                    raise ApiError(400, "bad_request",
                                   "mark_id must be 1-64 characters of [A-Za-z0-9_-]")
                if mark_id in seen_ids:
                    return {"duplicate": True, "mark": kind, "mark_id": mark_id}
                seen_ids[mark_id] = None
                while len(seen_ids) > MARK_ID_MEMORY:
                    seen_ids.pop(next(iter(seen_ids)))
            else:
                now = time.monotonic()
                previous = last_at.get(kind)
                if previous is not None and (now - previous) < MARK_DUP_WINDOW_S:
                    return {"duplicate": True, "mark": kind, "mark_id": None}
                last_at[kind] = now
            _append_line(marks, kind)
        job.waiting("marks")
        return {"duplicate": False, "mark": kind, "mark_id": mark_id}

    def mark_slew(job, payload):
        return mark(job, payload, "slew")

    def mark_move(job, payload):
        return mark(job, payload, "move")

    def quit_action(job, payload):
        job.cancel("quit")

    def on_exit(job):
        _cleanup_ctl(ctl)
        result = dict(job.result) if isinstance(job.result, dict) else {}
        result["output_dir"] = str(output)
        refused = refusal_result(app, job, "watch", params)
        if refused:
            result.update(refused)
            app.alert("align_refused", refused["message"], "warn")
        else:
            # night.alignment (3.2): the newest pole error this run wrote, for the Tonight list
            points, _latest = _exit_points(app, "watch", output)
            _record_last_alignment(app, points, job.id)
        job.set_result(result)

    try:
        job = app.jobs.start("watch", argv, public, output_dir=output, on_exit=on_exit,
                             input_actions={"mark_slew": mark_slew, "mark_move": mark_move,
                                            "quit": quit_action})
    except ApiError:
        _cleanup_ctl(ctl)
        raise
    job.waiting("marks")
    return job


def _start_align(app, params: dict):
    params = _night_site_params(app, params, height=True)
    raw_dir = _text(params, "raw_dir", required=True)
    if not _reachable(app, raw_dir) or not Path(raw_dir).is_dir():
        raise ApiError(400, "bad_request", f"{raw_dir}: not a directory")
    label = _label_for(app, "align", params, raw_dir)
    blind = params.get("blind") is True
    hint = _hint_argv(params)
    if not hint:
        if blind:
            hint = ["--blind"]
        else:
            raise ApiError(400, "bad_request", "give hint_ra/hint_dec or blind=true")
    argv = [app.bin("dragon-align"), raw_dir, "--label", label, *hint]
    argv += _site_argv(params)
    output = out_dir(app, "align", label, raw_dir)
    public = {"raw_dir": raw_dir, "label": label, "blind": blind,
              "hint_ra": _num(params, "hint_ra"), "hint_dec": _num(params, "hint_dec")}

    def on_exit(job):
        points, summary = _exit_points(app, "align", output)
        result = {"output_dir": str(output), "summary": summary,
                  "corrections": [line for line in _console_lines(job) if line.startswith("correction ")]}
        refused = refusal_result(app, job, "align", params)
        if refused:
            result.update(refused)
            app.alert("align_refused", refused["message"], "warn")
        else:
            # night.alignment (3.2): the newest pair's pole error, for the Tonight list
            _record_last_alignment(app, points, job.id)
        job.set_result(result)

    return app.jobs.start("align", argv, public, locks=("solver",), output_dir=output, on_exit=on_exit)


# --- read-only helpers -----------------------------------------------------------------------------

def _load_json(path: Path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _trend_points(preset: str, out: Path) -> tuple[list[dict], dict | None]:
    """The pole-error trend: cycles.ndjson for slew, summary.json pairs for align."""
    if preset == "align":
        summary = _load_json(out / "summary.json")
        points = []
        pairs = summary.get("pairs") if isinstance(summary, dict) else None
        if isinstance(pairs, dict):
            for name, entry in pairs.items():
                pole = entry.get("pole_error_deg") if isinstance(entry, dict) else None
                value = pole[0] if isinstance(pole, (list, tuple)) and pole else pole
                points.append({"pair": name, "pole_error_deg": value})
        return points, summary
    latest = _load_json(out / "latest.json")
    points = []
    try:
        lines = (out / "cycles.ndjson").read_text(encoding="utf-8").splitlines()
    except OSError:
        lines = []
    for line in lines:
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if not isinstance(record, dict):
            continue
        reading = record.get("reading") if isinstance(record.get("reading"), dict) else {}
        advice = record.get("advice") if isinstance(record.get("advice"), dict) else {}
        points.append({"cycle": record.get("cycle"), "started_utc": record.get("started_utc"),
                       "direction": record.get("direction"), "commanded_deg": record.get("commanded_deg"),
                       "pole_error_deg": reading.get("pole_error_deg"),
                       "pole_sigma_deg": reading.get("pole_sigma_deg"),
                       "rate_ratio": reading.get("rate_ratio"),
                       "advice": advice.get("status"), "move": advice.get("move"),
                       "pos_before_deg": record.get("pos_before_deg"),
                       "pos_after_deg": record.get("pos_after_deg")})
    return points, latest


def _exit_points(app, preset: str, out: Path) -> tuple[list[dict], dict | None]:
    """:func:`_trend_points` for a job that just ended: empty when the SSD does not answer, because
    a read that never returns would keep the job from ever reaching its final state."""
    try:
        if _reachable(app, out, EXIT_SSD_WAIT_S):
            return _trend_points(preset, out)
    except ApiError as exc:
        LOG.warning("the results in %s were not read: %s", out, exc.message)
    return [], None


def capture_folders(app, limit: int = FOLDERS_LIMIT_DEFAULT) -> list[dict]:
    """The capture object folders under the capture root, newest first (GET /api/align/folders).

    Only the ``<date>/<object>/<HHhMMmSSs>/`` layout is read: at most :data:`FOLDER_SCAN_DATES`
    date directories are listed (newest first), each object directory is listed once, and the burst
    level is never entered. Hidden entries, AppleDouble ``._*`` files, the dragon-capture staging
    directory and the ``validation``/``ekos`` trees are skipped; ``newest_at`` is the ISO (UTC)
    mtime of the newest burst directory, ``None`` for an object that holds no burst yet. The order
    is newest date, then newest burst name (ties keep the name order, because the sort is stable).
    """
    entries: list[tuple[tuple[str, str], dict]] = []
    try:
        dates = sorted((entry for entry in capture_root(app).iterdir()
                        if entry.is_dir() and DATE_RE.match(entry.name)),
                       key=lambda entry: entry.name, reverse=True)
    except OSError:
        return []
    for date_dir in dates[:FOLDER_SCAN_DATES]:
        try:
            objects = sorted((entry for entry in date_dir.iterdir() if _is_object_dir(entry)),
                             key=lambda entry: entry.name)
        except OSError:
            continue
        for object_dir in objects:
            try:
                bursts = sorted(child.name for child in object_dir.iterdir()
                                if BURST_DIR_RE.match(child.name) and child.is_dir())
            except OSError:
                bursts = []
            newest = bursts[-1] if bursts else ""
            entries.append(((date_dir.name, newest),
                            {"path": str(object_dir), "date": date_dir.name, "object": object_dir.name,
                             "bursts": len(bursts),
                             "newest_at": _mtime_iso(object_dir / newest) if newest else None}))
    entries.sort(key=lambda item: item[0], reverse=True)
    return [folder for _, folder in entries[:max(0, limit)]]


def _is_object_dir(entry: Path) -> bool:
    """An object folder of a date directory (never a file, a hidden/AppleDouble entry or a skip name)."""
    name = entry.name
    return not name.startswith(".") and name not in FOLDER_SKIP and entry.is_dir()


def _mtime_iso(path: Path) -> str | None:
    try:
        moment = path.stat().st_mtime
    except OSError:
        return None
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(moment))


def _run_for_request(app, query) -> tuple[str, str, Path]:
    """Resolve (preset, label, output dir) from ?preset/&label or ?job_id."""
    job_id = str(query.get("job_id", [""])[0]).strip()
    if job_id:
        job = app.jobs.get(job_id)
        if job is None:
            raise ApiError(404, "job_not_found", f"no job {job_id!r}")
        preset = job.kind
        if preset not in PRESET_PREFIX:
            raise ApiError(400, "bad_request", f"job {job_id} is a {preset}, not an alignment run")
        label = str(job.params.get("label") or "")
        ref = _ref_dir(preset, job.params)
        if job.output_dir:
            return preset, label, Path(job.output_dir)
        # A recorded job without output_dir (an old record) rebuilds the path from its label, so the
        # label is checked like ?label= (B1) before anything is read.
        check_label(label)
        return preset, label, out_dir(app, preset, label, ref)
    preset = str(query.get("preset", ["slew"])[0]).strip() or "slew"
    if preset not in PRESET_PREFIX:
        raise ApiError(400, "bad_request", f"unknown preset {preset!r}",
                       detail={"presets": sorted(PRESET_PREFIX)})
    label = str(query.get("label", [""])[0]).strip()
    if not label:
        raise ApiError(400, "bad_request", "label or job_id is required")
    # B1: ?label= is the same path segment as the wrappers' output dir; never read outside the root.
    check_label(label)
    return preset, label, out_dir(app, preset, label)


# --- routes ----------------------------------------------------------------------------------------

def _api_presets_get(app, request) -> dict:
    stored = app.state.get(PRESETS_KEY)
    stored = stored if isinstance(stored, dict) else {}
    presets = {}
    for name, defaults in CAPTURE_PRESETS.items():
        values = dict(defaults)
        remembered = stored.get(name)
        if isinstance(remembered, dict):
            for key in CAPTURE_FIELDS:
                if remembered.get(key) is not None:
                    values[key] = remembered[key]
        presets[name] = values
    return {"presets": presets, "defaults": CAPTURE_PRESETS}


def _api_presets_post(app, request) -> dict:
    body = request.json if isinstance(request.json, dict) else {}
    preset = body.get("preset")
    if preset not in CAPTURE_PRESETS:
        raise ApiError(400, "bad_request", f"unknown preset {preset!r}",
                       detail={"presets": sorted(CAPTURE_PRESETS)})
    values = capture_values(app, preset, body)
    remember_capture(app, preset, values)
    return {"preset": preset, "values": {key: values[key] for key in CAPTURE_FIELDS}}


def _api_labels(app, request) -> dict:
    preset = str(request.query.get("preset", ["slew"])[0]).strip() or "slew"
    if preset not in PRESET_PREFIX:
        raise ApiError(400, "bad_request", f"unknown preset {preset!r}",
                       detail={"presets": sorted(PRESET_PREFIX)})
    params = {"object": str(request.query.get("object", [""])[0]).strip()}
    ref = str(request.query.get("dir", [""])[0]).strip() or None
    obj = object_for(preset, params)
    root = validation_root(app)
    used = existing_labels(app, preset, ref, root)
    label = propose_label(app, preset, obj, ref, used)
    return {"preset": preset, "prefix": PRESET_PREFIX[preset], "object": obj,
            "label": label, "next_label": alternate_label(app, preset, obj, label, ref, used),
            "root": str(root), "existing": used}


def _api_trend(app, request) -> dict:
    preset, label, out = _run_for_request(app, request.query)
    if _reachable(app, out):
        points, latest = _trend_points(preset, out)
        exists = out.is_dir()
    else:
        points, latest, exists = [], None, False
    return {"preset": preset, "label": label, "output_dir": str(out),
            "exists": exists, "count": len(points), "points": points, "latest": latest}


def _api_hint(app, request) -> dict:
    stored = app.state.get(WHEREAMI_STATE_KEY)
    if not isinstance(stored, dict) or stored.get("ra_h") is None or stored.get("dec_deg") is None:
        return {"hint": None, "source": WHEREAMI_STATE_KEY}
    solved_at = stored.get("solved_at")
    age_s = None
    if isinstance(solved_at, str):
        try:
            from datetime import datetime, timezone
            moment = datetime.fromisoformat(solved_at.replace("Z", "+00:00"))
            age_s = round(time.time() - moment.timestamp(), 1)
        except (TypeError, ValueError):
            age_s = None
    hint = {"ra_h": stored.get("ra_h"), "dec_deg": stored.get("dec_deg"),
            "solved_at": solved_at, "mono_s": stored.get("mono_s"), "age_s": age_s,
            "stale": (age_s is None or age_s > HINT_STALE_S)}
    return {"hint": hint, "source": WHEREAMI_STATE_KEY}


def _api_folders(app, request) -> dict:
    """GET /api/align/folders?limit=20 -- the Timelapse picker's capture folders (limit clamped)."""
    raw = str(request.query.get("limit", [str(FOLDERS_LIMIT_DEFAULT)])[0]).strip()
    try:
        limit = max(1, min(FOLDERS_LIMIT_MAX, int(raw)))
    except ValueError:
        limit = FOLDERS_LIMIT_DEFAULT                 # an unparsable limit falls back to the default
    return {"folders": capture_folders(app, limit)}


# --- plugin registration ---------------------------------------------------------------------------

def register(app) -> None:
    """Register the alignment routes and job kinds (called by adp_app)."""
    app.route("GET", "/api/align/presets", lambda request: _api_presets_get(app, request), gate=False)
    app.route("POST", "/api/align/presets", lambda request: _api_presets_post(app, request))
    app.route("GET", "/api/align/labels", lambda request: _api_labels(app, request), gate=False)
    app.route("GET", "/api/align/trend", lambda request: _api_trend(app, request), gate=False)
    app.route("GET", "/api/align/folders", lambda request: _api_folders(app, request), gate=False)
    app.route("GET", "/api/align/hint", lambda request: _api_hint(app, request), gate=False)

    app.job_kind("capture", lambda params: _start_capture(app, params))
    app.job_kind("slew", lambda params: _start_slew(app, params))
    app.job_kind("watch", lambda params: _start_watch(app, params))
    app.job_kind("align", lambda params: _start_align(app, params))
