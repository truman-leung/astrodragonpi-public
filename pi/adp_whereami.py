#!/usr/bin/env python3
"""adp_whereami -- "Where am I?" (F13) and Sync Ekos for the ADP web app (spec 09 §3.7, §4.4, §5.11).

Where am I (POST /api/whereami)
-------------------------------
One tap solves one frame and reports the pointing per spec 09 section 5.11:

    POST /api/whereami {"hint": "auto" | {"ra_h": H, "dec_deg": D} | "blind",
                        "frame": "auto" | "new" | "<fits path>", "confirm": bool}
        -> 202 {"job_id": <id>}            job kind "whereami"
        -> 409 {"error": {"code": "no_hint" | "motion_busy" | "camera_busy" | "solver_busy"
                          | "confirm_required", ...}}

Frame: "auto" follows the section 4.4 camera-holder table -- nobody -> one 1 s dragon-capture frame;
live view -> pause, capture, resume; a dragon-capture/watch/slew job -> reuse its newest complete
frame from capture.ndjson (fresh < 60 s, else wait for the next burst due within 60 s, else refuse
with the next-burst time); an Ekos sequence -> the newest complete Ekos Light frame with
``--name-check ekos``; AstroDMx -> its newest frame < 60 s, else refuse. "new" always captures (it is
refused while another capture owns the camera: the driver drops overlapping exposures); "<fits path>"
must be an original frame under the capture roots (the AstroDMx tree or the Ekos capture directory).
A slew cycle or nudge (the motion lock) refuses the whole request: "platform moving".

Hint ladder ("auto", spec 09 section 5.11 N1-N3). Every rung searches a 10 deg radius (T11), so a
wrong hint fails in about the time a 10 deg-off solve takes:
  1. the target, when it was set or chosen again after the last solve;
  2. the last solve while younger than 30 min, moved on by the INDI EQUATORIAL_EOD_COORD RA delta
     since then (tracking, slews, nudges and moves from Ekos or the OnStep app included);
  3. the target, if it was skipped in 1;
  4. one 30 deg attempt around the best of the above.
A manual hint runs 10 deg and then 30 deg around it. "blind" (180 deg) is the explicit request -- the
UI asks the user first (section 3.7) and an explicit ``"confirm": false`` is refused; "auto" never
blinds by itself and, with no usable rung, is refused with code "no_hint" so the UI can offer the
rough-area list or the blind solve.

Job result (spec 09 section 5.11): {status, reason, job_id, ra_h, dec_deg, rotation_deg,
scale_arcsec_px, solve_s, hint_source, attempts: [{source, radius_deg, solved, solve_s, hint_ra_h,
hint_dec_deg}], frame, frame_path, frame_source, solved_at, nearest: [{name, type, mag, sep_deg}],
target_offset: {name, d_ra_deg, d_dec_deg, sep_deg, cost_min} | null}. "nearest" is the offline
catalog pi/adp_catalog.json (Messier, Caldwell, named stars <= mag 3, J2000); "target_offset" is
relative to the set target: d_ra_deg < 0 means the target lies west, d_dec_deg > 0 north, cost_min is
the platform time the RA offset costs.

Sync Ekos (POST /api/mount/sync)
--------------------------------
    POST /api/mount/sync {"job_id": <a succeeded whereami job>}
        -> 200 {"success": true, "synced_at": ..., "ra_h", "dec_deg", mcp, indi, detail}
        -> 409 stale/refusals, 500 "the mount did not take the sync", 502/503 MCP errors

Preconditions: the solve is < 2 min old and the UI confirmed the Dob was not moved by hand since
(an explicit ``"confirm": false`` is refused). Refused (409) while PHD2 guides, an Ekos sequence runs
or any motion job runs (spec 09 R6). The call is ``adp_ekos.mount_sync_verify`` (MCP mount_sync with
the full token, spec 09 section 5.12) and counts only when the MCP ``mount_coords`` and INDI
``EQUATORIAL_EOD_COORD`` read back within 0.1 deg of the solve; a success reply with unchanged
coordinates is reported as a failure.

Other routes / status
----------------------
    POST /api/whereami/target {"name": "M31"} | {"ra_h": H, "dec_deg": D [, "name": L]}
                              | {"clear": true}     -> {"target": {...} | null}
    GET  /api/status -> "whereami": {available, reason, frame_plan: {source, burst, age_s} | null,
                                     last_solve, target, synced_at}
The availability object is what the UI shows: the button is disabled while another action holds the
field ("Available after the slew: the field is moving"), and on a watch it shows "uses burst N" from
frame_plan.

State keys (app.state):
  "whereami.target"     {name, ra_h, dec_deg, set_at, mono_s, source}
  "whereami.last_solve" {ra_h, dec_deg, solved_at, mono_s, mount_ra_h, frame, frame_source}
                        -- the "Use as alignment hint" data (adp_align reads it for pre-fill)
  "whereami.sync"       {job_id, ra_h, dec_deg, synced_at, mono_s, mcp, indi}

The job runs ``dragon-whereami ... --json`` once per ladder attempt (T10 CLI) through this module's
driver mode (``python adp_whereami.py --run <plan.json>``, a stdlib-only child of the job started
with the server's uv-managed interpreter), so the camera lock can be released the moment the capture
ends and every attempt stays a plain T10 invocation. The offline catalog is loaded from
``adp_catalog.json`` beside this module (``ADP_WHEREAMI_CATALOG`` overrides).

Cross-module integration (all optional, degraded gracefully):
  adp_ekos          mcp_call / mount_sync_verify / capture_dir / catalog_search (the MCP client)
  adp_liveview_api  active(app) / pause(app) / resume(app) (the section 4.4 live-view case)
The wrappers' test/deployment variables (ADP_VALIDATION, ADP_CAPTURE_ROOT, ADP_ANALYSIS, ...) flow
through the job environment; ADP_WHEREAMI_CATALOG, ADP_WHEREAMI_SOLVER_WAIT_S,
ADP_WHEREAMI_SYNC_TIMEOUT_S, ADP_ASTRODMX_MATCH, ADP_CAPTURE_CMD and the adp_ekos
ADP_EKOS_CAPTURE_DIR are read here.
"""
from __future__ import annotations

import argparse
import importlib
import json
import logging
import math
import os
import re
import shlex
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

try:  # the core module; when the server runs as a script this is a second import, so handlers
    import adp_app as _adp_app  # always resolve ApiError from type(app).__module__ instead
except Exception:  # pragma: no cover - only when the module is imported outside the app tree
    _adp_app = None

LOG = logging.getLogger("adp_whereami")

# --- constants --------------------------------------------------------------------------------------

LADDER_RADIUS_DEG = 10.0            # spec 09 section 5.11 N3: every rung's own search radius
LADDER_WIDE_RADIUS_DEG = 30.0       # rung 4 / the second try of a manual hint
BLIND_RADIUS_DEG = 180.0            # tp.ASTAP_RADIUS_BLIND_DEG
LAST_SOLVE_MAX_AGE_S = 30 * 60.0    # rung 2
REUSE_MAX_AGE_S = 60.0              # a reused dragon-capture / AstroDMx frame must be fresher
NEXT_BURST_WAIT_MAX_S = 60.0        # wait for the next burst only when it is due this soon
FRAME_SETTLE_S = 2.0                # a frame younger than this may still be written
SYNC_MAX_SOLVE_AGE_S = 120.0        # Sync Ekos precondition
SYNC_TOLERANCE_DEG = 0.1            # spec 09 section 5.11 read-back test
SYNC_READBACK_TIMEOUT_S = float(os.environ.get("ADP_WHEREAMI_SYNC_TIMEOUT_S") or 10.0)
SYNC_BUSY_MESSAGE = "a sync is already running"
PHD2_GUIDING_STATES = getattr(_adp_app, "PHD2_GUIDING_STATES",      # the core's one list
                              ("guiding", "calibrating", "lostlock"))
SOLVER_WAIT_S = float(os.environ.get("ADP_WHEREAMI_SOLVER_WAIT_S") or 60.0)
CAPTURE_TIMEOUT_S = 180.0
ATTEMPT_TIMEOUT_S = 900.0           # a blind solve measured 183 s on the Pi; leave generous room
WAIT_TIMEOUT_S = 90.0               # driver-side cap on waiting for the next burst
NEAREST_LIMIT = 5
CAPTURE_OBJECT = "whereami"
SIDEREAL_RATE_DEG_S = 15.041 / 3600.0

STATE_TARGET = "whereami.target"
STATE_LAST_SOLVE = "whereami.last_solve"
STATE_SYNC = "whereami.sync"
RESULT_NAME = "whereami-result.json"
PLAN_DIR_NAME = "whereami"
CAPTURE_DONE_PREFIX = "whereami: capture done: "
BLIND_CONFIRM_MESSAGE = ("a blind solve takes minutes on the Pi (about 3 min hot): confirm it"
                         " (\"confirm\": true) or pass a rough-area hint instead")

TERMINAL_STATES = frozenset({"succeeded", "failed", "refused", "cancelled"})
MOTION_OFF_REASON = "Available after the slew: the field is moving"
ASTRODMX_MATCH = os.environ.get("ADP_ASTRODMX_MATCH") or "astrodmx"
ASTRODMX_NAME_RE = re.compile(r"__\d{6}__\d{2}-\d{2}-\d{2}__data\.fits$", re.IGNORECASE)
# A Light frame with or without a target prefix: KStars 3.8.4 wrote ``<target>_Light_NNN.fits`` and
# the 2026-11 placeholder ``/%t/%T/%t_%T_%e_%D`` writes ``<target>_Light_30_secs_<stamp>_NNN.fits``
# (an empty target still gives ``Light_NNN.fits``). The prefix must start alphanumeric so this stays
# inside the toolkit's own ``--name-check ekos`` rule (it refuses a leading-underscore name).
EKOS_FRAME_RE = re.compile(r"^(?:[A-Za-z0-9][A-Za-z0-9_.+-]*_)?Light_\d.*\.fits?$", re.IGNORECASE)
SKIP_NAME_RE = re.compile(r"^(r_|\._)", re.IGNORECASE)
SIDEREAL_RATE_ARCSEC_S = 15.0411


# --- small helpers ----------------------------------------------------------------------------------

def utc_iso(epoch: float | None = None) -> str:
    moment = time.time() if epoch is None else epoch
    return datetime.fromtimestamp(moment, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def parse_iso(text) -> float | None:
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None


def last_json_object(text: str) -> dict | None:
    """The last JSON object in tool output (``dragon-whereami --json`` prints the payload last)."""
    for line in reversed((text or "").strip().splitlines()):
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


def last_message(text: str, limit: int = 300) -> str:
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    return lines[-1][:limit] if lines else ""


def _one_line(text) -> str:
    return " ".join(str(text).splitlines())


def core_module(app):
    """The module that defines this app's ApiError (``__main__`` when the server is a script)."""
    module = sys.modules.get(type(app).__module__)
    if module is not None and hasattr(module, "ApiError"):
        return module
    if _adp_app is not None and hasattr(_adp_app, "ApiError"):
        return _adp_app
    raise RuntimeError("adp_app is not importable: cannot build an ApiError")


def api_error(app, status: int, code: str, message: str, **kwargs):
    return core_module(app).ApiError(status, code, message, **kwargs)


def _optional_module(name: str):
    """Import a sibling feature module, or None (missing/None/import errors are normal)."""
    try:
        module = importlib.import_module(name)
    except Exception:
        return None
    return module if module is not None else None


def _provider(app, name: str):
    providers = getattr(app, "_providers", None)
    if not isinstance(providers, dict):
        return None
    fn = providers.get(name)
    return fn if callable(fn) else None


def _provider_status(app, name: str):
    """Another feature module's status provider (``app.status_value``, with a dict fallback)."""
    reader = getattr(app, "status_value", None)
    if callable(reader):
        try:
            value = reader(name)
        except Exception as exc:
            LOG.debug("status_value(%s) failed: %s", name, _one_line(exc))
            return None
        if value is not None:
            return value if isinstance(value, dict) else None
    fn = _provider(app, name)
    if fn is None:
        return None
    try:
        value = fn()
    except Exception as exc:
        LOG.debug("status provider %s failed: %s", name, _one_line(exc))
        return None
    return value if isinstance(value, dict) else None


# --- catalog and geometry ---------------------------------------------------------------------------

_catalog_cache: dict = {"path": None, "entries": None, "at": 0.0}


def catalog_path() -> Path | None:
    override = os.environ.get("ADP_WHEREAMI_CATALOG")
    if override:
        return Path(override)
    here = Path(__file__).resolve().parent / "adp_catalog.json"
    if here.is_file():
        return here
    installed = Path("/usr/local/share/astrodragonpi/adp_catalog.json")
    return installed if installed.is_file() else None


def load_catalog() -> list:
    """The offline nearest-object list (cached; empty list when the file is missing)."""
    path = catalog_path()
    now = time.monotonic()
    if _catalog_cache["entries"] is not None and _catalog_cache["path"] == path:
        return _catalog_cache["entries"]
    entries: list = []
    if path is not None:
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            rows = data.get("objects") if isinstance(data, dict) else data
            for row in rows or []:
                if isinstance(row, list) and len(row) >= 6:
                    entries.append(list(row[:7]) + [None] * max(0, 7 - len(row)))
        except (OSError, ValueError) as exc:
            LOG.error("cannot read the offline catalog %s: %s", path, _one_line(exc))
    _catalog_cache.update({"path": path, "entries": entries, "at": now})
    return entries


def angular_separation_deg(ra1_h: float, dec1_deg: float, ra2_h: float, dec2_deg: float) -> float:
    """Great-circle separation of two J2000 positions, degrees."""
    a1, d1 = math.radians(ra1_h * 15.0), math.radians(dec1_deg)
    a2, d2 = math.radians(ra2_h * 15.0), math.radians(dec2_deg)
    cos_sep = math.sin(d1) * math.sin(d2) + math.cos(d1) * math.cos(d2) * math.cos(a1 - a2)
    return math.degrees(math.acos(max(-1.0, min(1.0, cos_sep))))


def wrap_ra_hours(delta_h: float) -> float:
    """Wrap an RA difference into [-12, +12) hours."""
    return ((delta_h + 12.0) % 24.0) - 12.0


def nearest_objects(entries, ra_h: float, dec_deg: float, limit: int = NEAREST_LIMIT) -> list:
    scored = []
    for row in entries:
        try:
            sep = angular_separation_deg(ra_h, dec_deg, float(row[3]), float(row[4]))
        except (TypeError, ValueError):
            continue
        scored.append((sep, row))
    scored.sort(key=lambda item: item[0])
    out = []
    for sep, row in scored[:limit]:
        out.append({"name": row[0], "type": row[1], "mag": row[2], "sep_deg": round(sep, 3),
                    "alt": row[5] or None, "ngc": row[6] or None})
    return out


def target_offset(target, ra_h: float, dec_deg: float) -> dict | None:
    """The target's offset from the solve: d_ra_deg < 0 = target west, d_dec_deg > 0 = target north."""
    if not isinstance(target, dict):
        return None
    try:
        t_ra, t_dec = float(target["ra_h"]), float(target["dec_deg"])
    except (KeyError, TypeError, ValueError):
        return None
    d_ra = wrap_ra_hours(t_ra - ra_h) * 15.0 * math.cos(math.radians(dec_deg))
    d_dec = t_dec - dec_deg
    sep = angular_separation_deg(ra_h, dec_deg, t_ra, t_dec)
    return {"name": target.get("name") or "", "d_ra_deg": round(d_ra, 3),
            "d_dec_deg": round(d_dec, 3), "sep_deg": round(sep, 3),
            "cost_min": round(abs(d_ra) / SIDEREAL_RATE_DEG_S / 60.0, 1)}


def _clean_name(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "", str(text or "")).lower()


def lookup_offline(name: str) -> dict | None:
    """Resolve a target name against the offline list (exact name, NGC/IC, alt name; case-free)."""
    wanted = str(name or "").strip()
    if not wanted:
        return None
    flat = _clean_name(wanted)
    star = _clean_name(wanted[5:]) if wanted.lower().startswith("star:") else None
    for row in load_catalog():
        candidates = {_clean_name(row[0]), _clean_name(row[6])}
        if row[5]:
            candidates.add(_clean_name(row[5]))
        if star and _clean_name(row[0]) == star:
            return {"name": row[0], "ra_h": float(row[3]), "dec_deg": float(row[4]),
                    "type": row[1], "mag": row[2], "source": "offline"}
        if flat and flat in candidates:
            return {"name": row[0], "ra_h": float(row[3]), "dec_deg": float(row[4]),
                    "type": row[1], "mag": row[2], "source": "offline"}
    return None


def _coords_from_search(found) -> dict | None:
    """Pull ra_h/dec_deg out of an MCP catalog_search result (argument/result names unverified, R5)."""
    if isinstance(found, dict):
        for key in ("results", "objects", "matches", "items", "data"):
            if isinstance(found.get(key), list) and found[key]:
                found = found[key][0]
                break
    if isinstance(found, list) and found:
        found = found[0]
    if not isinstance(found, dict):
        return None
    ra = dec = None
    for key in ("ra_h", "ra_hours", "ra", "RA", "RA_h", "raH", "raHours"):
        if found.get(key) is not None:
            try:
                value = float(found[key])
            except (TypeError, ValueError):
                continue
            ra = value / 15.0 if value > 24.0 else value
            break
    for key in ("dec_deg", "dec", "Dec", "DEC", "decDegrees", "dec_degrees", "decDeg"):
        if found.get(key) is not None:
            try:
                dec = float(found[key])
            except (TypeError, ValueError):
                continue
            break
    if ra is None or dec is None or not (0.0 <= ra < 24.0) or not (-90.0 <= dec <= 90.0):
        return None
    name = found.get("name") or found.get("commonName") or found.get("object")
    out = {"ra_h": ra, "dec_deg": dec, "source": "mcp"}
    if isinstance(name, str) and name.strip():
        out["name"] = name.strip()
    return out


def resolve_target(app, name: str) -> dict | None:
    """Resolve a target name: MCP catalog_search first (spec 09 section 5.11), offline list second."""
    ekos = _optional_module("adp_ekos")
    search = getattr(ekos, "catalog_search", None) if ekos is not None else None
    if callable(search):
        try:
            found = search(name)
        except Exception as exc:
            LOG.debug("catalog_search(%r) failed: %s", name, _one_line(exc))
            found = None
        coords = _coords_from_search(found)
        if coords:
            coords.setdefault("name", str(name))
            return coords
    return lookup_offline(name)


def apply_sequence_target(app, name: str) -> dict | None:
    """The Where am I target a sequence start implies, under the spec's rule (3.5).

    Sets the target when none was set this boot, or when the current one predates the last START
    reset (the Dob moved since).  Otherwise the user's target stays put and the Image screen shows
    "Framing target is X, the sequence target is Y" with Use Y.  Returns the target now in effect
    (None when the name does not resolve)."""
    wanted = str(name or "").strip()
    if not wanted:
        return None
    resolved = resolve_target(app, wanted)
    if not resolved:
        return None
    current = _target_state(app)
    boot = app.clock.boot_id()
    if current is not None and current.get("boot_id") and boot \
            and current.get("boot_id") == boot:
        reset = None
        reader = getattr(getattr(app, "travel", None), "reset_boottime", None)
        if callable(reader):
            try:
                reset = reader()
            except Exception as exc:
                LOG.error("sequence target: reading the travel reset failed: %s", _one_line(exc))
                reset = None
        try:
            current_mono = float(current.get("mono_s"))
        except (TypeError, ValueError):
            current_mono = None
        if reset is None or (current_mono is not None and current_mono >= float(reset)):
            return _target_public(app)      # kept: the phone offers Use <sequence target>
    target = {"name": str(resolved.get("name") or wanted),
              "ra_h": round(float(resolved["ra_h"]), 6),
              "dec_deg": round(float(resolved["dec_deg"]), 5),
              "set_at": utc_iso(), "mono_s": round(app.boot(), 3),
              "source": "sequence", "boot_id": boot}
    app.state.set(STATE_TARGET, target)
    app.notify_status()
    LOG.info("sequence start set the Where am I target to %s", target["name"])
    return _target_public(app)


# --- capture roots, frame sources -------------------------------------------------------------------

def capture_root(app) -> Path:
    """The AstroDMx capture root (same rule as dragon-capture: ADP_CAPTURE_ROOT, SSD, else buffer)."""
    override = os.environ.get("ADP_CAPTURE_ROOT")
    if override:
        return Path(override)
    ssd = Path(app.config.ssd_root)
    if app.config.ssd_override or (ssd.is_dir() and os.path.ismount(ssd)):
        return ssd / "Astrophotography"
    return Path(app.config.buffer_root)


def ekos_capture_dirs(app) -> list[Path]:
    """Candidate Ekos capture directories (adp_ekos.capture_dir first, then the documented paths)."""
    dirs: list[Path] = []
    ekos = _optional_module("adp_ekos")
    capture_dir = getattr(ekos, "capture_dir", None) if ekos is not None else None
    if callable(capture_dir):
        try:
            value = capture_dir(app)
        except Exception as exc:
            LOG.debug("adp_ekos.capture_dir failed: %s", _one_line(exc))
            value = None
        if value:
            dirs.append(Path(value))
    ssd = Path(app.config.ssd_root)
    if app.config.ssd_override or (ssd.is_dir() and os.path.ismount(ssd)):
        dirs.append(ssd / "Astrophotography" / "ekos")
    dirs.append(Path(app.config.buffer_root) / "ekos")
    out, seen = [], set()
    for path in dirs:
        key = str(path)
        if key not in seen:
            seen.add(key)
            out.append(path)
    return out


def validation_root(app) -> Path:
    """The validation root the wrappers write into (ADP_VALIDATION, else SSD, else buffer)."""
    override = os.environ.get("ADP_VALIDATION")
    if override:
        return Path(override)
    return capture_root(app) / "validation"


def _newest(candidates: list, now: float, min_age_s: float = 0.0, max_age_s: float | None = None):
    best = None
    for path, extra in candidates:
        try:
            at = path.stat().st_mtime
        except OSError:
            continue
        age = now - at
        if age < min_age_s or (max_age_s is not None and age > max_age_s):
            continue
        if best is None or at > best[1]:
            best = (path, at, extra)
    if best is None:
        return None
    return {"frame": best[0], "at": best[1], "age_s": round(now - best[1], 3), "burst": best[2]}


def find_burst_frame(object_dir, ledger=None, now: float | None = None) -> dict | None:
    """The newest complete frame of a dragon-capture object tree (capture.ndjson first)."""
    now = time.time() if now is None else now
    object_dir = Path(object_dir)
    ledger = Path(ledger) if ledger else object_dir / "capture.ndjson"
    try:
        lines = ledger.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        lines = []
    for line in reversed(lines):
        line = line.strip()
        if not line:
            continue
        try:
            record = json.loads(line)
        except ValueError:
            continue
        frames = record.get("frames") if isinstance(record, dict) else None
        if not isinstance(frames, list) or not frames:
            continue
        name = frames[-1].get("name") if isinstance(frames[-1], dict) else None
        if not name:
            continue
        path = Path(record.get("path") or object_dir) / name
        if path.is_file():
            at = path.stat().st_mtime
            return {"frame": path, "at": at, "age_s": round(now - at, 3),
                    "burst": Path(record.get("path") or "").name or None}
        break
    candidates = []
    try:
        bursts = [entry for entry in os.scandir(object_dir)
                  if entry.is_dir(follow_symlinks=False) and not entry.name.startswith(".")]
    except OSError:
        return None

    def _dir_mtime(entry):
        try:
            return entry.stat().st_mtime
        except OSError:
            return 0.0

    bursts.sort(key=_dir_mtime, reverse=True)
    for entry in bursts[:3]:
        for root, _dirs, files in os.walk(entry.path):
            for name in files:
                if name.lower().endswith((".fits", ".fit")):
                    candidates.append((Path(root) / name, entry.name))
    return _newest(candidates, now, min_age_s=FRAME_SETTLE_S)


def find_ekos_frame(dirs, now: float | None = None) -> dict | None:
    """The newest complete Ekos Light frame (``<target>_Light_...`` or ``Light_001.fits``, never
    r_* or ._*; T11 name_check="ekos")."""
    now = time.time() if now is None else now
    candidates = []
    for directory in dirs:
        directory = Path(directory)
        if not directory.is_dir():
            continue
        for root, _dirs, files in os.walk(directory):
            for name in files:
                if SKIP_NAME_RE.match(name) or not EKOS_FRAME_RE.match(name):
                    continue
                candidates.append((Path(root) / name, None))
    return _newest(candidates, now, min_age_s=FRAME_SETTLE_S)


def find_astrodmx_frame(root, now: float | None = None) -> dict | None:
    """The newest AstroDMx frame in today's tree under ``root`` (local date, the tools' layout)."""
    now = time.time() if now is None else now
    day = datetime.now().strftime("%Y-%m-%d")
    base = Path(root) / day
    if not base.is_dir():
        return None
    candidates = []
    for root_dir, _dirs, files in os.walk(base):
        for name in files:
            if not name.lower().endswith((".fits", ".fit")) or SKIP_NAME_RE.match(name):
                continue
            candidates.append((Path(root_dir) / name, Path(root_dir).name))
    return _newest(candidates, now, min_age_s=FRAME_SETTLE_S)


def astrodmx_running(app=None) -> bool:
    """True while an AstroDMx process holds the camera (GUI-only; no API to ask it)."""
    proc = Path("/proc")
    if not proc.is_dir():
        return False
    wanted = str(ASTRODMX_MATCH).lower()
    try:
        entries = os.listdir(proc)
    except OSError:
        return False
    for entry in entries:
        if not entry.isdigit():
            continue
        try:
            comm = (proc / entry / "comm").read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            continue
        if wanted in comm.lower():
            return True
    return False


def liveview_active(app) -> bool:
    module = _optional_module("adp_liveview_api")
    active = getattr(module, "active", None) if module is not None else None
    if callable(active):
        try:
            return bool(active(app))
        except Exception as exc:
            LOG.debug("adp_liveview_api.active failed: %s", _one_line(exc))
    holder = app.locks.holder("camera") or ""
    return "live" in holder.lower()


def _liveview_pause(app) -> bool:
    module = _optional_module("adp_liveview_api")
    pause = getattr(module, "pause", None) if module is not None else None
    if not callable(pause):
        return False
    try:
        result = pause(app)
    except Exception as exc:
        LOG.error("live-view pause failed: %s", _one_line(exc))
        return False
    return bool(result.get("paused")) if isinstance(result, dict) else bool(result)


def _liveview_resume(app) -> None:
    module = _optional_module("adp_liveview_api")
    resume = getattr(module, "resume", None) if module is not None else None
    if not callable(resume):
        return
    try:
        resume(app)
    except Exception as exc:  # resume() promises not to raise; never let it break the job
        LOG.error("live-view resume failed: %s", _one_line(exc))


def ekos_sequence_running(app) -> bool:
    """True while an Ekos capture sequence runs (status provider first, lock holder second)."""
    status = _provider_status(app, "ekos") or {}
    capture = status.get("capture") if isinstance(status.get("capture"), dict) else {}
    state = str(capture.get("state") or "").strip().lower()
    if state and state not in ("idle", "stopped", "done", "complete", "completed", "aborted",
                               "failed", "cancelled", "canceled", "none"):
        return True
    holder = (app.locks.holder("camera") or "").split()
    return bool(holder) and holder[0] in ("ekos", "sequence")


def _job_object_dir(job) -> tuple:
    """(object_dir, ledger, interval) of an active capture/watch/slew job, or (None, None, None)."""
    params = job.params if isinstance(job.params, dict) else {}
    interval = params.get("interval")
    try:
        interval = float(interval) if interval is not None else None
    except (TypeError, ValueError):
        interval = None
    if job.kind == "capture":
        object_dir = params.get("object_dir") or job.output_dir
        ledger = params.get("ledger")
        if object_dir:
            object_dir = Path(object_dir)
            return object_dir, Path(ledger) if ledger else object_dir / "capture.ndjson", interval
    watch_dir = params.get("watch_dir")
    if watch_dir:
        watch_dir = Path(watch_dir)
        if (watch_dir / "capture.ndjson").is_file():
            return watch_dir, watch_dir / "capture.ndjson", interval
        # dragon-slew / dragon-watch pass a single burst folder (adp_align); the object folder
        # with the ledger and the other bursts is its parent.
        object_dir = watch_dir.parent
        return object_dir, object_dir / "capture.ndjson", interval
    return None, None, None


def _active_capture_jobs(app) -> list:
    return [job for job in app.jobs.active()
            if job.kind in ("capture", "watch", "slew") and job.params]


def next_burst_at(ledger, interval_s=None, now: float | None = None):
    """Epoch of the next burst start (interval param, else the last two ledger records' gap)."""
    now = time.time() if now is None else now
    starts = []
    try:
        for line in Path(ledger).read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except ValueError:
                continue
            at = parse_iso(record.get("started_utc")) if isinstance(record, dict) else None
            if at is not None:
                starts.append(at)
    except OSError:
        starts = []
    gap = interval_s
    if gap is None and len(starts) >= 2:
        amid = sorted(starts)[-3:]
        gaps = [b - a for a, b in zip(amid, amid[1:]) if b > a]
        gap = gaps[-1] if gaps else None
    if not starts or not gap:
        return None
    return max(starts) + float(gap)


# --- the frame plan (section 4.4 "Where am I and the camera") ---------------------------------------

def resolve_plan(app, frame_param, now: float | None = None) -> dict:
    """Decide the frame source per section 4.4. Side-effect free; raises ApiError on refusal."""
    now = time.time() if now is None else now
    if app.locks.holder("motion"):
        raise api_error(app, 409, "motion_busy", "platform moving")

    if isinstance(frame_param, str) and frame_param not in ("auto", "new"):
        path = Path(frame_param)
        if not path.is_file():
            raise api_error(app, 422, "bad_frame", f"{frame_param}: not a file")
        resolved = path.resolve()
        for directory in ekos_capture_dirs(app):
            try:
                if resolved.is_relative_to(directory.resolve()):
                    return {"source": "path", "frame": path, "name_check": "ekos",
                            "burst": None, "age_s": None, "liveview_pause": False}
            except OSError:
                continue
        try:
            under_capture = resolved.is_relative_to(capture_root(app).resolve())
        except OSError:
            under_capture = False
        if not under_capture:
            raise api_error(app, 422, "bad_frame",
                            f"{frame_param}: not under the capture roots "
                            f"({capture_root(app)}, {', '.join(str(d) for d in ekos_capture_dirs(app))})")
        return {"source": "path", "frame": path, "name_check": "astrodmx",
                "burst": None, "age_s": round(now - resolved.stat().st_mtime, 3),
                "liveview_pause": False}

    live = liveview_active(app)
    if frame_param == "new":
        holder = app.locks.holder("camera")
        if holder and not live:
            raise api_error(app, 409, "camera_busy", f"camera busy: {holder}")
        return {"source": "capture", "frame": None, "name_check": "astrodmx", "burst": None,
                "age_s": None, "liveview_pause": live}

    if live:
        return {"source": "capture", "frame": None, "name_check": "astrodmx", "burst": None,
                "age_s": None, "liveview_pause": True}

    for job in _active_capture_jobs(app):
        object_dir, ledger, interval = _job_object_dir(job)
        if object_dir is None:
            continue
        holder = f"{job.kind} {job.id}"
        info = find_burst_frame(object_dir, ledger, now)
        if info is not None and info["age_s"] <= REUSE_MAX_AGE_S:
            return {"source": "burst", "frame": info["frame"], "name_check": "astrodmx",
                    "burst": info["burst"], "age_s": info["age_s"], "liveview_pause": False,
                    "object_dir": object_dir, "ledger": ledger, "interval_s": interval}
        due = next_burst_at(ledger, interval, now) if ledger else None
        if due is not None and (due - now) <= NEXT_BURST_WAIT_MAX_S:
            return {"source": "burst", "frame": None, "name_check": "astrodmx",
                    "burst": info["burst"] if info else None,
                    "age_s": info["age_s"] if info else None, "liveview_pause": False,
                    "object_dir": object_dir, "ledger": ledger, "interval_s": interval,
                    "wait_s": round(max(0.0, due - now) + FRAME_SETTLE_S, 1)}
        when = datetime.fromtimestamp(due).strftime("%H:%M:%S") if due else "unknown"
        raise api_error(app, 409, "camera_busy",
                        f"camera busy: {holder}; no fresh frame (next burst at {when})")

    if ekos_sequence_running(app):
        info = find_ekos_frame(ekos_capture_dirs(app), now)
        if info is not None:
            return {"source": "ekos", "frame": info["frame"], "name_check": "ekos",
                    "burst": None, "age_s": info["age_s"], "liveview_pause": False}
        raise api_error(app, 409, "camera_busy",
                        "an Ekos sequence is running but no complete frame is in "
                        + ", ".join(str(d) for d in ekos_capture_dirs(app)))

    if astrodmx_running(app):
        info = find_astrodmx_frame(capture_root(app), now)
        if info is not None and info["age_s"] <= REUSE_MAX_AGE_S:
            return {"source": "astrodmx", "frame": info["frame"], "name_check": "astrodmx",
                    "burst": info["burst"], "age_s": info["age_s"], "liveview_pause": False}
        raise api_error(app, 409, "camera_busy", "AstroDMx has the camera")

    holder = app.locks.holder("camera")
    if holder:
        raise api_error(app, 409, "camera_busy", f"camera busy: {holder}")
    return {"source": "capture", "frame": None, "name_check": "astrodmx", "burst": None,
            "age_s": None, "liveview_pause": False}


# --- hint ladder (section 5.11 N1-N3) ---------------------------------------------------------------

def _target_state(app) -> dict | None:
    value = app.state.get(STATE_TARGET)
    return value if isinstance(value, dict) and value.get("ra_h") is not None else None


def _last_solve_state(app) -> dict | None:
    value = app.state.get(STATE_LAST_SOLVE)
    return value if isinstance(value, dict) and value.get("ra_h") is not None else None


def propagated_last_solve(app, last) -> dict:
    """Rung 2: the last solve moved on by the mount's RA change since it was taken (spec N2)."""
    ra_h, dec_deg = float(last["ra_h"]), float(last["dec_deg"])
    moved = False
    try:
        view = app.indi.mount_view()
        if view.get("reachable") and view.get("ra_h") is not None and last.get("mount_ra_h") is not None:
            delta = wrap_ra_hours(float(view["ra_h"]) - float(last["mount_ra_h"]))
            if abs(delta) > 1e-9:
                moved = True
            ra_h = (ra_h + delta) % 24.0
    except Exception as exc:
        LOG.debug("last-solve propagation skipped: %s", _one_line(exc))
    return {"ra_h": round(ra_h, 6), "dec_deg": round(dec_deg, 5), "propagated": moved}


def note_mount_ra_jump(app, ra_before, ra_after) -> None:
    """Move ``last_solve.mount_ra_h`` with a readback jump that is not sky motion (F7).

    Rung 2 propagates the last solve by the mount's RA change since it was taken; a Sync Ekos or
    a Reset mount position changes the RA readback without the sky moving, so the recorded mount
    RA moves by the same jump (review 2026-11-18 F7). Best effort: never raises."""
    try:
        last = app.state.get(STATE_LAST_SOLVE)
        if not isinstance(last, dict) or last.get("mount_ra_h") is None \
                or ra_before is None or ra_after is None:
            return
        delta = wrap_ra_hours(float(ra_after) - float(ra_before))
        last["mount_ra_h"] = round((float(last["mount_ra_h"]) + delta) % 24.0, 6)
        app.state.set(STATE_LAST_SOLVE, last)
    except Exception as exc:
        LOG.warning("moving the last solve with the mount readback failed: %s", _one_line(exc))


def _attempt(source: str, hint: dict, radius_deg: float) -> dict:
    return {"source": source, "hint_ra_h": float(hint["ra_h"]), "hint_dec_deg": float(hint["dec_deg"]),
            "radius_deg": float(radius_deg)}


def build_attempts(app, hint, confirm) -> list:
    """The rung list for this request; empty when no hint exists (the caller refuses "no_hint").

    ``hint == "blind"`` is the explicit request (the UI asks the user first, spec 09 section 3.7);
    an explicit ``"confirm": false`` is refused so a client cannot blindly call it by accident.
    """
    if hint == "blind":
        if confirm is False:
            raise api_error(app, 409, "confirm_required", BLIND_CONFIRM_MESSAGE)
        return [{"source": "blind", "radius_deg": BLIND_RADIUS_DEG}]
    if isinstance(hint, dict):
        try:
            ra_h, dec_deg = float(hint["ra_h"]), float(hint["dec_deg"])
        except (KeyError, TypeError, ValueError):
            raise api_error(app, 400, "bad_request",
                            "hint must be \"auto\", \"blind\" or {\"ra_h\", \"dec_deg\"}") from None
        if not (0.0 <= ra_h < 24.0 and -90.0 <= dec_deg <= 90.0):
            raise api_error(app, 400, "bad_request", "hint coordinates out of range")
        point = {"ra_h": ra_h, "dec_deg": dec_deg}
        return [_attempt("manual", point, LADDER_RADIUS_DEG),
                _attempt("manual", point, LADDER_WIDE_RADIUS_DEG)]
    if hint != "auto":
        raise api_error(app, 400, "bad_request",
                        "hint must be \"auto\", \"blind\" or {\"ra_h\", \"dec_deg\"}")

    target = _target_state(app)
    last = _last_solve_state(app)
    last_fresh = False
    if last is not None:
        last_at = parse_iso(last.get("solved_at"))
        if last_at is not None:
            last_fresh = (time.time() - last_at) < LAST_SOLVE_MAX_AGE_S
        else:
            try:  # no ISO stamp: fall back to the CLOCK_BOOTTIME marker written beside it
                last_fresh = (app.boot() - float(last["mono_s"])) < LAST_SOLVE_MAX_AGE_S
            except (KeyError, TypeError, ValueError):
                last_fresh = False
    target_newer = bool(target) and (last is None or _target_is_newer(app, target, last))

    attempts: list = []
    last_hint = propagated_last_solve(app, last) if last_fresh else None
    if target is not None and target_newer:
        attempts.append(_attempt("target", target, LADDER_RADIUS_DEG))
    if last_hint is not None:
        attempts.append(_attempt("last_solve", last_hint, LADDER_RADIUS_DEG))
    if target is not None and not target_newer:
        attempts.append(_attempt("target", target, LADDER_RADIUS_DEG))
    best = target if target_newer else (last_hint or target)
    if best is not None:
        attempts.append(_attempt("wide", best, LADDER_WIDE_RADIUS_DEG))
    return attempts


def _target_is_newer(app, target, last) -> bool:
    target_mono = target.get("mono_s")
    last_mono = last.get("mono_s")
    if target_mono is not None and last_mono is not None:
        try:
            return float(target_mono) >= float(last_mono)
        except (TypeError, ValueError):
            pass
    target_at, last_at = parse_iso(target.get("set_at")), parse_iso(last.get("solved_at"))
    if target_at is not None and last_at is not None:
        return target_at >= last_at
    return True


def wait_for_solver(app, timeout: float | None = None) -> None:
    """Spec 09 section 4.4: wait up to 60 s for a dragon-align batch solve, then refuse."""
    timeout = SOLVER_WAIT_S if timeout is None else float(timeout)
    if timeout <= 0:
        return
    deadline = time.monotonic() + timeout
    while app.locks.holder("solver") is not None:
        if time.monotonic() >= deadline:
            raise api_error(app, 409, "solver_busy", "a batch solve is running")
        time.sleep(0.25)


# --- the whereami job -------------------------------------------------------------------------------

def _plan_dir(app) -> Path:
    return Path(app.paths.root) / PLAN_DIR_NAME


def prune_plan_dir(app, max_age_s: float = 86400.0) -> int:
    directory = _plan_dir(app)
    removed = 0
    try:
        entries = list(os.scandir(directory))
    except OSError:
        return 0
    for entry in entries:
        try:
            if entry.is_file() and (time.time() - entry.stat().st_mtime) > max_age_s:
                os.unlink(entry.path)
                removed += 1
        except OSError:
            continue
    return removed


def _capture_command(app) -> list:
    override = os.environ.get("ADP_CAPTURE_CMD")
    command = shlex.split(override) if override else [app.bin("dragon-capture")]
    return command + [CAPTURE_OBJECT, "--frames", "1", "--bursts", "1", "--json"]


def _prepare_job(app, hint, frame_param, confirm, attempts):
    """Write the driver plan for this request; returns (plan, plan_path, job_params)."""
    plan = resolve_plan(app, frame_param)
    prefix = "w" + uuid.uuid4().hex[:6]
    driver_plan = {
        "tool": app.bin("dragon-whereami"),
        "name_check": plan["name_check"],
        "frame_source": plan["source"],
        "frame": {"path": str(plan["frame"])} if plan.get("frame") else None,
        "capture": {"command": _capture_command(app), "timeout_s": CAPTURE_TIMEOUT_S}
                   if plan["source"] == "capture" else None,
        "reuse": {"object_dir": str(plan.get("object_dir")), "ledger": str(plan.get("ledger"))}
                 if plan.get("wait_s") else None,
        "wait_s": float(plan.get("wait_s") or 0.0),
        "attempts": attempts,
        "label_prefix": prefix,
        "attempt_timeout_s": ATTEMPT_TIMEOUT_S,
    }
    plan_dir = _plan_dir(app)
    plan_dir.mkdir(parents=True, exist_ok=True)
    plan_path = plan_dir / f"plan-{prefix}.json"
    plan_path.write_text(json.dumps(driver_plan, indent=1) + "\n", encoding="utf-8")
    os.chmod(plan_path, 0o600)
    job_params = {"hint": hint, "frame": frame_param, "confirm": confirm,
                  "frame_source": plan["source"], "frame_plan": _frame_plan_public(plan),
                  "frame_age_s": plan.get("age_s"),
                  "hint_ra_h": attempts[0].get("hint_ra_h"),
                  "hint_dec_deg": attempts[0].get("hint_dec_deg")}
    return plan, plan_path, job_params


def start_whereami(app, params: dict):
    """The job kind starter: validate, wait for the solver lock, plan, and start the driver."""
    params = params if isinstance(params, dict) else {}
    hint = params.get("hint", "auto")
    frame_param = params.get("frame", "auto")
    confirm = params.get("confirm")   # None when the client did not send one
    if not isinstance(frame_param, str) or not frame_param:
        raise api_error(app, 400, "bad_request", "frame must be \"auto\", \"new\" or a FITS path")
    attempts = build_attempts(app, hint, confirm)
    if not attempts:
        raise api_error(app, 409, "no_hint",
                        "no usable hint (no target and no solve younger than 30 min): pick a rough "
                        "area, or confirm a blind solve")
    wait_for_solver(app)

    # The live view must be paused before the camera lock is taken; when it starts in the gap the
    # plan is recomputed once and the fresh pause is taken for the retry.
    for retry in range(2):
        plan, plan_path, job_params = _prepare_job(app, hint, frame_param, confirm, attempts)
        paused = _liveview_pause(app) if plan["liveview_pause"] else False
        flags = {"released": False, "resumed": False}

        def release_camera(job, plan=plan, flags=flags):
            if plan["source"] == "capture" and not flags["released"]:
                app.locks.release("camera", f"whereami {job.id}")
                flags["released"] = True

        def resume_liveview(job, paused=paused, flags=flags):
            if paused and not flags["resumed"]:
                _liveview_resume(app)
                flags["resumed"] = True

        def on_line(job, line, release=release_camera, resume=resume_liveview):
            if line.startswith(CAPTURE_DONE_PREFIX):
                release(job)
                resume(job)

        def on_exit(job, plan=plan, plan_path=plan_path, release=release_camera,
                    resume=resume_liveview):
            release(job)
            resume(job)
            try:
                driver_result = json.loads((job.dir / RESULT_NAME).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                driver_result = {"status": "error", "reason": "no result file: see the console",
                                 "attempts": []}
            if job.cancelled:
                driver_result = {"status": "cancelled", "reason": "stopped",
                                 "attempts": driver_result.get("attempts") or []}
            final = finalize_result(app, job, plan, driver_result)
            job.set_result(final)
            if final.get("status") == "ok":
                app.alert("whereami", f"where am I: RA {final['ra_h']:.4f} h Dec "
                                      f"{final['dec_deg']:+.3f} deg", "info")
            try:
                os.unlink(plan_path)
            except OSError:
                pass

        locks = ("camera", "solver") if plan["source"] == "capture" else ("solver",)
        try:
            return app.jobs.start("whereami",
                                  [sys.executable, str(Path(__file__).resolve()), "--run", str(plan_path)],
                                  job_params, locks=locks, on_line=on_line, on_exit=on_exit,
                                  output_dir=str(validation_root(app)))
        except Exception as exc:
            try:
                os.unlink(plan_path)
            except OSError:
                pass
            if paused and not flags["resumed"]:
                _liveview_resume(app)
            if retry == 0 and getattr(exc, "code", None) == "camera_busy":
                LOG.info("whereami: the camera went busy while planning; re-planning once")
                continue
            raise
    raise api_error(app, 500, "internal_error", "whereami could not take the camera")


def _frame_plan_public(plan: dict) -> dict | None:
    if plan["source"] in ("capture", "burst", "ekos", "astrodmx", "path"):
        return {"source": {"path": "reuse"}.get(plan["source"], plan["source"]),
                "burst": plan.get("burst"), "age_s": plan.get("age_s")}
    return None


def finalize_result(app, job, plan, driver_result) -> dict:
    """Assemble the section 5.11 result: add nearest/target_offset and record the last solve."""
    result = dict(driver_result) if isinstance(driver_result, dict) else {}
    result.setdefault("status", "error")
    result.setdefault("attempts", [])
    result["job_id"] = job.id
    result["params"] = job.params
    solved = result.get("status") == "ok" and result.get("ra_h") is not None
    if solved:
        try:
            ra_h, dec_deg = float(result["ra_h"]), float(result["dec_deg"])
        except (TypeError, ValueError):
            solved = False
    if solved:
        result["nearest"] = nearest_objects(load_catalog(), ra_h, dec_deg, NEAREST_LIMIT)
        result["target_offset"] = target_offset(_target_state(app), ra_h, dec_deg)
        view = app.indi.mount_view()
        result["mount_ra_h"] = view.get("ra_h")
        app.state.set(STATE_LAST_SOLVE, {
            "ra_h": round(ra_h, 6), "dec_deg": round(dec_deg, 5),
            "solved_at": result.get("solved_at") or utc_iso(),
            "mono_s": round(app.boot(), 3),
            "mount_ra_h": view.get("ra_h"),
            "frame": result.get("frame"), "frame_source": result.get("frame_source")})
        app.notify_status()
    else:
        result.setdefault("nearest", [])
        result.setdefault("target_offset", None)
    return result


# --- Sync Ekos (POST /api/mount/sync) ---------------------------------------------------------------

# Single-flight guard: the MCP call and its INDI read-back take seconds, so a second request (a
# reload, two phones, a retry) must not mount a second sync. Non-blocking, so the loser gets 409
# "busy" at once instead of queueing behind the first request's socket timeout.
_SYNC_INFLIGHT = threading.Lock()


def _sync_refusals(app) -> str | None:
    """The section 5.11 refusal reasons: guiding, an Ekos sequence, any motion job."""
    if app.locks.holder("motion"):
        return "the platform is moving: stop the slew/nudge first"
    phd2 = _provider_status(app, "phd2") or {}
    state = str(phd2.get("state") or "").strip().lower()
    if state in PHD2_GUIDING_STATES:
        return "PHD2 is guiding: stop guiding first"
    if ekos_sequence_running(app):
        return "an Ekos sequence is running"
    return None


def perform_sync(app, job) -> dict:
    """The read-back Synced Ekos call (spec 09 section 5.11/5.12). Raises ApiError on failure.

    Single-flight: the MCP call and its INDI read-back are one operation, so while one runs a second
    request (a reload, two phones, a retry) gets 409 "busy" at once. The guard is released even when
    a check refuses or the MCP call fails.
    """
    if not _SYNC_INFLIGHT.acquire(blocking=False):
        raise api_error(app, 409, "busy", SYNC_BUSY_MESSAGE)
    try:
        return _perform_sync(app, job)
    finally:
        _SYNC_INFLIGHT.release()


def _perform_sync(app, job) -> dict:
    """The body of ``perform_sync``, run while the single-flight guard is held."""
    result = job.result if isinstance(job.result, dict) else {}
    if job.kind != "whereami":
        raise api_error(app, 400, "bad_request", f"job {job.id} is a {job.kind} job, not a solve")
    if job.state != "succeeded" or result.get("status") != "ok" or result.get("ra_h") is None:
        raise api_error(app, 409, "no_solve", f"job {job.id} did not solve: nothing to sync")
    solved_at = parse_iso(result.get("solved_at"))
    if solved_at is None or (time.time() - solved_at) > SYNC_MAX_SOLVE_AGE_S:
        raise api_error(app, 409, "stale_solve",
                        "the solve is older than 2 min: tap Where am I again")
    refusal = _sync_refusals(app)
    if refusal:
        raise api_error(app, 409, "busy", refusal)
    ekos = _optional_module("adp_ekos")
    verify = getattr(ekos, "mount_sync_verify", None) if ekos is not None else None
    if not callable(verify):
        raise api_error(app, 503, "mcp_unavailable",
                        "Ekos MCP is not available (adp_ekos mount_sync_verify missing)")
    ra_h, dec_deg = float(result["ra_h"]), float(result["dec_deg"])
    # review 2026-11-18 F1: a sync moves the RA readback, not the platform; give the travel's
    # HA-jump guard its baseline right before it so the jump is re-based away, never counted
    sample = getattr(getattr(app, "travel", None), "sample", None)
    if callable(sample):
        try:
            sample()
        except Exception as exc:
            LOG.warning("travel sample before the sync failed: %s", _one_line(exc))
    try:
        ra_before = (app.indi.mount_view() or {}).get("ra_h")
    except Exception:
        ra_before = None
    try:
        check = verify(app, ra_h, dec_deg, tolerance_deg=SYNC_TOLERANCE_DEG,
                       timeout=SYNC_READBACK_TIMEOUT_S)
    except Exception as exc:
        raise api_error(app, 502, "mcp_error", str(exc)[:300] or "Ekos MCP call failed") from None
    check = check if isinstance(check, dict) else {}
    if not check.get("success"):
        raise api_error(app, 500, "sync_failed",
                        str(check.get("detail") or "the mount did not take the sync")[:300],
                        detail=check)
    synced_at = utc_iso()
    record = {"job_id": job.id, "ra_h": round(ra_h, 6), "dec_deg": round(dec_deg, 5),
              "synced_at": synced_at, "mono_s": round(app.boot(), 3),
              "boot_id": app.clock.boot_id(),
              "mcp": check.get("mcp"), "indi": check.get("indi")}
    app.state.set(STATE_SYNC, record)
    # F7: the readback moved, the sky did not. The RA the mount read back, not the requested one
    indi = check.get("indi") if isinstance(check.get("indi"), dict) else {}
    ra_after = indi.get("ra_h")
    note_mount_ra_jump(app, ra_before, ra_h if ra_after is None else ra_after)
    app.notify_status()
    return {"success": True, "synced_at": synced_at, "ra_h": round(ra_h, 6),
            "dec_deg": round(dec_deg, 5), "mcp": check.get("mcp"), "indi": check.get("indi"),
            "detail": check.get("detail"), "moved": check.get("moved")}


# --- status provider --------------------------------------------------------------------------------

def _last_solve_public(app) -> dict | None:
    last = _last_solve_state(app)
    if last is None:
        return None
    out = dict(last)
    at = parse_iso(out.get("solved_at"))
    out["age_s"] = round(time.time() - at, 1) if at else None
    return out


def _target_public(app) -> dict | None:
    target = _target_state(app)
    if target is None:
        return None
    out = dict(target)
    at = parse_iso(out.get("set_at"))
    out["age_s"] = round(time.time() - at, 1) if at else None
    return out


PLAN_CACHE_S = 5.0          # the status provider's plan is re-resolved at most this often
PLAN_WAIT_S = 0.5           # a status call waits at most this long for a plan refresh
PLAN_STALE_S = 5.0          # a refresh running this long: the capture folders are not answering
PLAN_STALE_REASON = ("the capture folders are not answering (is the SSD hung or gone?): "
                     "Where am I has to wait")


def make_provider(app):
    """The "whereami" availability object the UI uses for the button state and the Watch caption.

    The frame plan walks the capture folders (``ekos_capture_dirs``: ``is_dir``/``ismount`` on the
    SSD, an ``os.walk`` of the Ekos folder), which blocks for as long as the SSD hangs. It used to
    run inside every ``GET /api/status`` and every status tick, with no single-flight, so on
    2026-11-15 (H12) each status request queued behind the dead disk for minutes. The plan now
    runs on its own thread, one at a time: a status call waits at most ``PLAN_WAIT_S`` for a
    refresh it started (never for one already running), and a refresh running ``PLAN_STALE_S`` or
    more makes the button unavailable with ``PLAN_STALE_REASON``."""
    cache = {"at": 0.0, "plan": None, "error": None, "event": None, "running_since": None}
    lock = threading.Lock()

    def refresh(event, base_at):
        try:
            plan, error = resolve_plan(app, "auto"), None
        except Exception as exc:  # ApiError or an unexpected failure: the reason is enough
            plan = None
            error = getattr(exc, "message", None) or "Where am I is not available"
        with lock:
            cache["plan"], cache["error"] = plan, error
            # a reset (cache["at"] = 0.0) while this ran asks for a newer plan: keep it due
            if cache["at"] == base_at:
                cache["at"] = time.monotonic()
            cache["event"] = cache["running_since"] = None
        event.set()

    def plan_cached():
        deadline = time.monotonic() + PLAN_WAIT_S
        for _attempt in range(2):          # a reset during a run: wait for it, then run again
            with lock:
                now = time.monotonic()
                if now - cache["at"] < PLAN_CACHE_S:
                    break
                event = cache["event"]
                if event is None:
                    event = cache["event"] = threading.Event()
                    cache["running_since"] = now
                    threading.Thread(target=refresh, args=(event, cache["at"]),
                                     name="whereami-plan", daemon=True).start()
                elif now - (cache["running_since"] or now) >= PLAN_WAIT_S:
                    break                  # somebody else's run is already slow: do not queue
            if not event.wait(max(0.0, deadline - time.monotonic())):
                break
        with lock:
            running = cache["running_since"]
            if running is not None and time.monotonic() - running >= PLAN_STALE_S:
                return None, PLAN_STALE_REASON
            return cache["plan"], cache["error"]

    def provider():
        sync = app.state.get(STATE_SYNC)
        target = _target_public(app)
        # 3.5: who set the target now shown; the public vocabulary is "user" | "sequence".
        source = (target or {}).get("source")
        out = {"available": True, "reason": None, "frame_plan": None,
               "last_solve": _last_solve_public(app), "target": target,
               "target_source": ("sequence" if source == "sequence" else "user")
               if target is not None else None,
               "synced_at": sync.get("synced_at") if isinstance(sync, dict) else None}
        try:
            locks = app.locks.snapshot()
            if locks.get("motion"):
                out.update(available=False, reason=MOTION_OFF_REASON)
                return out
            if any(job.kind == "whereami" for job in app.jobs.active()):
                out.update(available=False, reason="a Where am I is already running")
                return out
            if locks.get("solver"):
                out.update(available=False, reason="a batch solve is running")
                return out
            plan, error = plan_cached()
            if plan is None:
                out.update(available=False, reason=error)
                return out
            out["frame_plan"] = _frame_plan_public(plan)
        except Exception as exc:
            LOG.error("whereami status provider: %s", _one_line(exc))
            out.update(available=False, reason="Where am I is not available")
        return out

    # The plan half of the object is cached for a few seconds (it scans capture trees); tests and
    # the UI may reset it with provider.cache["at"] = 0.0.
    provider.cache = cache
    return provider


# --- routes and registration ------------------------------------------------------------------------

def make_whereami_handler(app):
    def handler(request):
        job = start_whereami(app, request.json)
        return 202, {"job_id": job.id}

    return handler


def make_target_handler(app):
    def handler(request):
        body = request.json if isinstance(request.json, dict) else {}
        if body.get("clear") is True:
            app.state.delete(STATE_TARGET)
            app.notify_status()
            return {"target": None}
        name = body.get("name")
        ra_h, dec_deg = body.get("ra_h"), body.get("dec_deg")
        if ra_h is None or dec_deg is None:
            if not isinstance(name, str) or not name.strip():
                raise api_error(app, 400, "bad_request", "name, or ra_h + dec_deg, is required")
            found = resolve_target(app, name.strip())
            if not found:
                raise api_error(app, 422, "cannot_resolve",
                                f"cannot resolve target {name!r}: not in the offline catalog and "
                                "Ekos MCP did not answer")
            ra_h, dec_deg = found["ra_h"], found["dec_deg"]
        try:
            ra_h, dec_deg = float(ra_h), float(dec_deg)
        except (TypeError, ValueError):
            raise api_error(app, 400, "bad_request", "ra_h/dec_deg must be numbers") from None
        if not (0.0 <= ra_h < 24.0 and -90.0 <= dec_deg <= 90.0):
            raise api_error(app, 400, "bad_request", "target coordinates out of range")
        target = {"name": str(name).strip() if isinstance(name, str) else "",
                  "ra_h": round(ra_h, 6), "dec_deg": round(dec_deg, 5),
                  "set_at": utc_iso(), "mono_s": round(app.boot(), 3),
                  "source": str(body.get("source") or "app")[:40],
                  "boot_id": app.clock.boot_id()}
        app.state.set(STATE_TARGET, target)
        app.notify_status()
        return {"target": _target_public(app)}

    return handler


def make_sync_handler(app):
    def handler(request):
        body = request.json if isinstance(request.json, dict) else {}
        if body.get("confirm") is False:
            # The UI confirms before it calls (spec 09 section 5.11); an explicit "no" is honoured.
            raise api_error(app, 400, "confirm_required",
                            "confirm Sync Ekos (the Dob was not moved by hand since the solve)")
        job_id = body.get("job_id")
        if not isinstance(job_id, str) or not job_id:
            raise api_error(app, 400, "bad_request", "job_id (a succeeded whereami job) is required")
        job = app.jobs.get(job_id)
        if job is None:
            raise api_error(app, 404, "job_not_found", f"no job {job_id!r}")
        return perform_sync(app, job)

    return handler


def register(app) -> None:
    """Plugin entry point (spec 09 section 5.11): routes, the job kind and the status provider."""
    app.route("POST", "/api/whereami", make_whereami_handler(app))
    app.route("POST", "/api/whereami/target", make_target_handler(app))
    app.route("POST", "/api/mount/sync", make_sync_handler(app))
    app.job_kind("whereami", lambda params: start_whereami(app, params))
    app.status_provider("whereami", make_provider(app))
    removed = prune_plan_dir(app)
    if removed:
        LOG.info("pruned %d old whereami plan file(s)", removed)
    if catalog_path() is None:
        LOG.warning("no offline catalog (adp_catalog.json) found: nearest/target resolution is offline-less")


# --- driver mode (the job's child process) ----------------------------------------------------------
# python adp_whereami.py --run <plan.json>: run the planned capture (if any) and then
# dragon-whereami ... --json once per ladder attempt. Writes <cwd>/whereami-result.json; exit
# 0 solved, 1 unsolved/runtime error, 2 refused (the tool's own refusal line is on stderr).

def _echo(stdout: str, stderr: str) -> None:
    for text in (stdout, stderr):
        for line in (text or "").splitlines():
            print(line, flush=True)


def _run_capture(plan: dict) -> dict:
    spec = plan["capture"]
    command = [str(item) for item in spec["command"]]
    print("whereami: capturing one frame: " + " ".join(shlex.quote(item) for item in command), flush=True)
    try:
        proc = subprocess.run(command, capture_output=True, text=True, errors="replace",
                              timeout=float(spec.get("timeout_s") or CAPTURE_TIMEOUT_S))
    except OSError as exc:
        return {"error": f"cannot run {command[0]}: {exc}"}
    except subprocess.TimeoutExpired:
        return {"error": f"capture timed out after {spec.get('timeout_s')} s"}
    _echo(proc.stdout, proc.stderr)
    burst = None
    for line in (proc.stdout or "").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict) and record.get("frames"):
            burst = record
    if proc.returncode != 0 or burst is None:
        return {"error": f"capture failed (exit {proc.returncode}): "
                         f"{last_message(proc.stderr or proc.stdout) or 'no burst record'}",
                "exit_code": proc.returncode}
    frames = burst.get("frames") or []
    name = frames[-1].get("name") if isinstance(frames[-1], dict) else None
    frame = Path(burst.get("path") or "") / (name or "")
    if not name or not frame.is_file():
        return {"error": f"capture reported {frame}, which does not exist", "exit_code": 1}
    print(CAPTURE_DONE_PREFIX + str(frame), flush=True)
    return {"frame": frame}


def _attempt_command(plan: dict, attempt: dict, label: str, frame: Path) -> list:
    command = [plan["tool"], "--name-check", plan.get("name_check") or "astrodmx", str(frame)]
    if attempt.get("source") == "blind":
        command.append("--blind")
    else:
        command += ["--hint-ra", f"{float(attempt['hint_ra_h']):.6f}",
                    "--hint-dec", f"{float(attempt['hint_dec_deg']):.6f}",
                    "--radius-deg", f"{float(attempt['radius_deg']):g}"]
    command += ["--label", label, "--json"]
    return command


def _run_attempt(plan: dict, attempt: dict, label: str, frame: Path) -> dict:
    command = _attempt_command(plan, attempt, label, frame)
    started = time.monotonic()
    entry = {"source": attempt.get("source"), "radius_deg": attempt.get("radius_deg"),
             "hint_ra_h": attempt.get("hint_ra_h"), "hint_dec_deg": attempt.get("hint_dec_deg"),
             "solved": False, "solve_s": None, "exit_code": 1, "error": None}
    print("whereami: " + " ".join(shlex.quote(item) for item in command), flush=True)
    try:
        proc = subprocess.run(command, capture_output=True, text=True, errors="replace",
                              timeout=float(plan.get("attempt_timeout_s") or ATTEMPT_TIMEOUT_S))
    except OSError as exc:
        entry.update(error=f"cannot run {command[0]}: {exc}", solve_s=round(time.monotonic() - started, 3))
        return entry
    except subprocess.TimeoutExpired:
        entry.update(error=f"timed out after {plan.get('attempt_timeout_s')} s",
                     solve_s=round(time.monotonic() - started, 3))
        return entry
    wall = round(time.monotonic() - started, 3)
    _echo(proc.stdout, proc.stderr)
    entry["exit_code"] = proc.returncode
    payload = last_json_object(proc.stdout)
    if payload is not None and payload.get("status") == "ok" and payload.get("ra_h") is not None:
        entry.update(solved=True, solve_s=payload.get("solve_s") if payload.get("solve_s") is not None else wall,
                     ra_h=float(payload["ra_h"]), dec_deg=float(payload["dec_deg"]),
                     rotation_deg=payload.get("rotation_deg"),
                     scale_arcsec_px=payload.get("scale_arcsec_px"), payload=payload)
        return entry
    entry["solve_s"] = wall
    entry["error"] = (last_message(proc.stderr) or last_message(proc.stdout)
                      or f"exit {proc.returncode}, no JSON result")
    return entry


def run_driver(plan_path) -> int:
    try:
        plan = json.loads(Path(plan_path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"whereami: cannot read the plan {plan_path}: {exc}", file=sys.stderr, flush=True)
        return 1
    result = {"tool": "adp_whereami", "status": "error", "reason": None, "attempts": [],
              "frame": None, "frame_path": None, "frame_source": plan.get("frame_source"),
              "solved_at": None, "ra_h": None, "dec_deg": None, "rotation_deg": None,
              "scale_arcsec_px": None, "solve_s": None, "hint_source": None}

    def finish(code: int) -> int:
        try:
            (Path.cwd() / RESULT_NAME).write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8")
        except OSError as exc:
            print(f"whereami: cannot write the result: {exc}", file=sys.stderr, flush=True)
        print(f"whereami: {result['status']}: {result.get('reason') or 'solved'}", flush=True)
        return code

    frame = None
    if plan.get("capture"):
        captured = _run_capture(plan)
        if captured.get("error"):
            code = int(captured.get("exit_code") or 1)
            result.update(status="refused" if code == 2 else "error", reason=captured["error"])
            return finish(2 if code == 2 else 1)
        frame, result["frame_source"] = captured["frame"], "capture"
    elif plan.get("reuse"):
        wait_s = float(plan.get("wait_s") or 0.0)
        if wait_s > 0:
            print(f"whereami: waiting {wait_s:.0f} s for the next burst", flush=True)
            time.sleep(min(wait_s, WAIT_TIMEOUT_S))
        info = find_burst_frame(plan["reuse"]["object_dir"], plan["reuse"].get("ledger"))
        if info is None:
            result.update(status="error",
                          reason=f"no complete frame in {plan['reuse']['object_dir']} after waiting")
            return finish(1)
        frame, result["frame_source"], result["frame_age_s"] = info["frame"], "burst", info["age_s"]
    elif plan.get("frame"):
        frame = Path(plan["frame"]["path"])
        if not frame.is_file():
            result.update(status="error", reason=f"{frame}: no such frame")
            return finish(1)
    else:
        result.update(status="error", reason="the plan has no frame source")
        return finish(1)
    result.update(frame=frame.name, frame_path=str(frame))

    attempts = []
    winner = None
    for index, attempt in enumerate(plan.get("attempts") or []):
        label = f"{plan.get('label_prefix') or 'w'}-a{index + 1}"
        entry = _run_attempt(plan, attempt, label, frame)
        attempts.append(entry)
        if entry.get("solved"):
            winner = entry
            break
        if entry.get("exit_code") == 2:
            result.update(status="refused", reason=entry.get("error") or "refused", attempts=attempts)
            return finish(2)
    result["attempts"] = attempts
    if winner is not None:
        result.update(status="ok", hint_source=winner.get("source"), solved_at=utc_iso(),
                      ra_h=winner.get("ra_h"), dec_deg=winner.get("dec_deg"),
                      rotation_deg=winner.get("rotation_deg"),
                      scale_arcsec_px=winner.get("scale_arcsec_px"), solve_s=winner.get("solve_s"),
                      payload=winner.get("payload"))
        return finish(0)
    reason = attempts[-1].get("error") if attempts else "no attempts"
    result.update(status="unsolved", reason=f"every hint attempt failed ({reason})")
    return finish(1)


# --- entry point ------------------------------------------------------------------------------------

def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="adp_whereami (server plugin; --run is internal)")
    parser.add_argument("--run", metavar="PLAN", help="run a whereami ladder plan (used by the job)")
    args = parser.parse_args(argv)
    if args.run:
        return run_driver(args.run)
    print("adp_whereami is a server plugin: the server imports it and calls register(app).\n"
          "The job child runs it as: python adp_whereami.py --run <plan.json>", file=sys.stderr)
    return 2


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        raise SystemExit(130)
