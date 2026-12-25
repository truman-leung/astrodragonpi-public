#!/usr/bin/env python3
"""adp_preview -- sequence-frame preview endpoints for the ADP app (HANDOFF item 12).

Lists the newest FITS frames under the capture roots (the Ekos ``Astrophotography/ekos/...`` tree
and the AstroDMx/dragon-capture tree), and renders one to a JPEG preview with liveview's debayer +
robust stretch (the colour option from item 11 is reused). The raw file is only read: the render
runs in a nice'd numpy+pillow subprocess under the pinned uv command with a timeout and a JPEG
size cap. A cache keyed by path+mtime+size+color makes repeat views cheap.

Endpoints
---------
``GET /api/preview/frames?limit=10`` -- the newest N FITS files under the capture roots::

    {"frames": [{"name", "path", "object", "exposure", "gain", "date_obs", "frame_type",
                 "size", "mtime"}], "roots": [...]}

  ``limit`` is 1..50 (default 10). Files are ordered newest first by mtime. ``name``/``path`` are
  the file name and absolute path; the header facts come from the FITS header when readable.

``GET /api/preview/frame?path=<path>&color=0|1`` -- the JPEG preview (``image/jpeg``) with the
  frame facts in ``X-Frame-*`` headers and the render facts in ``X-Preview-*`` headers.  The
  frame's exposure numbers come from the worker's raw-pixel statistics: ``X-Frame-Sky-ADU`` (the
  green median in ADU), ``X-Frame-Sky-Pct`` (the same as a percentage of the SV705C's 65520 full
  scale) and ``X-Frame-Saturated-Pct`` (the percentage of pixels at/above 65520).  They are
  identical for the grey and the colour render of one frame (measured before any stretch) and are
  cached with the render; an older worker that sends no statistics leaves them empty.  ``path``
  must resolve inside the capture roots (400 ``bad_path``); a missing file is 404 ``not_found``; a
  failed render is 503 ``render_failed``; a slow render is 504 ``timeout``. ``color`` is ``0``/``1``
  (default 0). Repeat views are served from the cache (``X-Preview-Cache: 1``) keyed by
  path+mtime+size+color. The camera lock is never taken; raw files are never written. Only one
  render runs at a time: a request that arrives during a render waits for it (up to
  ``PREVIEW_TIMEOUT_S``, else 504 ``timeout``) and then re-checks the cache, so identical requests
  are rendered once.

The worker is ``adp_preview_worker.py`` under the same pinned uv command as ``liveview.py``
(``numpy==2.5.3``, ``pillow==12.3.0``). It reads the FITS, renders the whole frame in liveview's
``overview`` mode (8x software binning: a 3856x2180 frame becomes 482x272), lowers the JPEG quality
until it fits the size cap, and prints its metadata as JSON. The worker is nice'd and the server
kills it after the timeout.
"""
from __future__ import annotations

import heapq
import json
import logging
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
from collections import OrderedDict
from pathlib import Path

LOG = logging.getLogger("adp_app.preview")

PREVIEW_QUALITY = 84
PREVIEW_MAX_BYTES = 200_000
PREVIEW_TIMEOUT_S = 15.0
CACHE_MAX_ENTRIES = 20
# A file's mtime is when its last byte was written, its directory's when it was created: a directory
# is only skipped when it is older than the cutoff by more than a frame can take to write.
FRAME_WRITE_S = 10.0
SKIP_NAME_PREFIXES = ("r_", "._")
DATE_DIR_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# ApiError/Response are resolved from the module that defines the App class (the same pattern as
# adp_liveview_api): adp_app.py runs as __main__ under systemd, so a plain import would be a second
# copy whose ApiError the core's dispatch does not catch. register(app) binds these.
ApiError = None
Response = None


def _bind_core(app):
    """Point ApiError/Response at the core module this App instance was built from."""
    global ApiError, Response
    module = sys.modules.get(type(app).__module__)
    if module is None or not hasattr(module, "ApiError"):
        module = sys.modules.get("adp_app")
    if module is None or not hasattr(module, "ApiError"):  # pragma: no cover - tests import adp_app
        import importlib

        module = importlib.import_module("adp_app")
    ApiError = module.ApiError
    Response = module.Response


def _error(status, code, message, **extra):
    if ApiError is None:  # pragma: no cover - only before register()
        raise RuntimeError(message)
    return ApiError(status, code, message, **extra)


def _response(status, body, content_type="application/json; charset=utf-8", headers=None):
    if Response is None:  # pragma: no cover - only before register()
        raise RuntimeError("adp_preview: register(app) has not run")
    return Response(status, body, content_type, dict(headers or {}))


def _stat_header(value) -> str:
    """A statistics header value; empty when the worker sent no number (the UI shows "—")."""
    return "" if value is None else str(value)


# --- capture roots and paths -----------------------------------------------------------------------

def _roots(app):
    """The capture roots: the AstroDMx tree plus the Ekos capture directories, no subdirectory twice."""
    import adp_whereami

    candidates = [adp_whereami.capture_root(app)]
    candidates.extend(adp_whereami.ekos_capture_dirs(app))
    roots = []
    for path in candidates:
        try:
            resolved = Path(path).resolve()
        except OSError:
            resolved = Path(path)
        if any(resolved.is_relative_to(seen) for seen in roots):
            continue
        roots.append(resolved)
    return roots


def _resolve_path(app, raw):
    """Resolve a preview path and require it to sit inside a capture root (400 otherwise)."""
    path = Path(raw).resolve()
    for root in _roots(app):
        try:
            if path.is_relative_to(root):
                return path
        except OSError:
            continue
    raise _error(400, "bad_path", "path is not inside the capture roots")


def _read_header(path):
    """The FITS header cards as strings; an unreadable or malformed header gives an empty dict."""
    try:
        with open(path, "rb") as handle:
            data = handle.read(2880 * 40)
    except OSError:
        return {}
    cards = {}
    for offset in range(0, len(data), 80):
        card = data[offset:offset + 80].decode("ascii", "replace")
        key = card[:8].strip()
        if key == "END":
            break
        if card[8:10] == "= ":
            raw = card[10:].strip()
            cards[key] = raw.split("'")[1].strip() if raw.startswith("'") else raw.split("/")[0].strip()
    return cards


def _child_dirs(directory):
    """The immediate subdirectories of ``directory`` as DirEntry objects (``[]`` when unreadable)."""
    try:
        entries = os.scandir(directory)
    except OSError:
        return []
    with entries:
        out = []
        for entry in entries:
            try:
                if entry.is_dir(follow_symlinks=False):
                    out.append(entry)
            except OSError:
                continue
        return out


def _fits_here(directory, cutoff=None):
    """The FITS files directly in ``directory`` as ``(path, mtime, size)``; None when pruned.

    ``cutoff`` (the oldest mtime already held) skips a directory that has not changed since: a file
    add updates its own directory's mtime, so a directory older than the cutoff (by more than
    ``FRAME_WRITE_S``) holds nothing newer.
    Only leaf directories (the ones whose files we list here) are pruned this way -- an ancestor's
    mtime does not track adds in a subdirectory.
    """
    if cutoff is not None:
        try:
            if os.stat(directory).st_mtime < cutoff - FRAME_WRITE_S:
                return None
        except OSError:
            return []
    try:
        entries = os.scandir(directory)
    except OSError:
        return []
    out = []
    with entries:
        for entry in entries:
            name = entry.name
            if name.startswith(SKIP_NAME_PREFIXES) or not name.lower().endswith((".fits", ".fit")):
                continue
            try:
                if not entry.is_file(follow_symlinks=False):
                    continue
                stat = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            out.append((Path(entry.path), stat.st_mtime, stat.st_size))
    return out


def _cutoff(candidates, limit):
    """The oldest held mtime once ``limit`` frames are held, else None (no pruning yet)."""
    if len(candidates) < limit:
        return None
    return candidates[-1][1]


def _hold(candidates, frames, limit):
    """Add ``frames`` and keep only the newest ``limit``, newest first (ties keep the found order).

    Holding every frame would leave the cutoff at the oldest frame seen, and one folder of old
    frames would then keep every later folder from being pruned."""
    if frames:
        candidates[:] = heapq.nlargest(limit, candidates + frames, key=lambda item: item[1])


def _collect_ekos(app, candidates, limit):
    """The Ekos frames (``ekos/<target>/<type>/``); the leaf ``<type>`` dirs are mtime-pruned."""
    import adp_whereami

    for root in adp_whereami.ekos_capture_dirs(app):
        root = Path(root)
        if not root.is_dir():
            continue
        _hold(candidates, _fits_here(root), limit)
        for target in _child_dirs(root):
            target_dir = Path(target.path)
            _hold(candidates, _fits_here(target_dir), limit)
            for type_dir in _child_dirs(target_dir):
                _hold(candidates, _fits_here(Path(type_dir.path), _cutoff(candidates, limit)), limit)


def _collect_dates(app, candidates, limit):
    """The AstroDMx/dragon-capture frames (``<root>/YYYY-MM-DD/<object>/<HHhMMmSSs>/``), newest day
    first. Only date-named top-level folders are opened -- the archive folders (Siril/, validation/,
    ...) are never walked -- and the older days (which sort after by name) are skipped once the days
    read so far gave ``limit`` frames or reached one older than all the frames held, so the cost
    does not grow with the archive. Ekos frames do not count: they may be older than every day."""
    import adp_whereami

    bases, seen = [], set()
    for base in (adp_whereami.capture_root(app), Path(app.config.buffer_root)):
        base = Path(base)
        try:
            key = base.resolve()
        except OSError:
            key = base
        if key not in seen:
            seen.add(key)
            bases.append(base)
    dated = []
    for base in bases:
        for entry in _child_dirs(base):
            if DATE_DIR_RE.match(entry.name):
                dated.append((entry.name, Path(entry.path)))
    dated.sort(key=lambda item: item[0], reverse=True)
    found, pruned = 0, False
    for _name, day_dir in dated:
        for obj in _child_dirs(day_dir):
            for shot in _child_dirs(Path(obj.path)):
                frames = _fits_here(Path(shot.path), _cutoff(candidates, limit))
                if frames is None:
                    pruned = True
                    continue
                found += len(frames)
                _hold(candidates, frames, limit)
        if pruned or found >= limit:
            break


def _list_frames(app, limit):
    """The newest ``limit`` FITS files under the capture roots, with their header facts."""
    candidates = []
    _collect_ekos(app, candidates, limit)
    _collect_dates(app, candidates, limit)
    frames = []
    for path, mtime, size in candidates:                       # already the newest, newest first
        cards = _read_header(path)
        frames.append({
            "name": path.name,
            "path": str(path),
            "object": cards.get("OBJECT"),
            "exposure": cards.get("EXPTIME"),
            "gain": cards.get("GAIN"),
            "date_obs": cards.get("DATE-OBS"),
            "frame_type": cards.get("IMAGETYP") or cards.get("FRAME"),
            "size": size,
            "mtime": mtime,
        })
    return {"frames": frames, "roots": [str(root) for root in _roots(app)]}


# --- preview rendering -----------------------------------------------------------------------------

class PreviewCache:
    """A small LRU cache keyed by path+mtime+size+color: repeat views are cheap and a changed file,
    or a different render option (colour), misses."""

    def __init__(self, max_entries=CACHE_MAX_ENTRIES):
        self._lock = threading.Lock()
        self._cache = OrderedDict()
        self._max = max_entries

    def get(self, key):
        with self._lock:
            value = self._cache.get(key)
            if value is not None:
                self._cache.move_to_end(key)
            return value

    def put(self, key, value):
        with self._lock:
            self._cache[key] = value
            self._cache.move_to_end(key)
            while len(self._cache) > self._max:
                self._cache.popitem(last=False)


class PreviewService:
    """The sequence-frame preview endpoints: list the capture roots and render one frame."""

    def __init__(self, app):
        self.app = app
        self._cache = PreviewCache()
        # One render at a time (N3): each render is a uv + numpy worker on a 16.8 MB frame, and
        # four at once took 7 s each and pushed the Pi to 81.8 C during a sequence (2026-11-12).
        self._render_lock = threading.Lock()

    def _worker_command(self, path, out, color, quality):
        args = ["--path", str(path), "--out", str(out),
                "--color", "1" if color else "0", "--quality", str(quality)]
        override = os.environ.get("ADP_PREVIEW_CMD")
        if override:
            return shlex.split(override) + args
        worker = Path(os.environ.get("ADP_PREVIEW_WORKER")
                      or Path(__file__).resolve().parent / "adp_preview_worker.py")
        uv = os.environ.get("ADP_UV") or shutil.which("uv") or str(Path.home() / ".local/bin/uv")
        return [uv, "run", "--offline", "--no-project", "--python", "3.14", "--managed-python",
                "--with", "numpy==2.5.3", "--with", "pillow==12.3.0",
                "python", str(worker), *args]

    @staticmethod
    def _run_worker(command):
        """Run the worker in its own process group; on timeout the whole group is killed.

        ``uv run`` starts Python as a child, so killing only ``uv`` (what ``subprocess.run`` does on
        a timeout) would leave the numpy worker running with a whole frame in memory.
        """
        try:
            proc = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    text=True, start_new_session=True)
        except OSError as exc:
            raise _error(503, "render_failed", f"the preview worker did not start: {exc}") from None
        try:
            stdout, stderr = proc.communicate(timeout=PREVIEW_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            try:
                proc.communicate(timeout=5.0)
            except (subprocess.TimeoutExpired, OSError):
                pass
            raise _error(504, "timeout", "the preview render timed out") from None
        return proc.returncode, stdout, stderr

    def _render(self, path, color):
        try:
            stat = path.stat()
        except OSError:
            raise _error(404, "not_found", f"{path} is not readable") from None
        cache_key = f"{path}:{stat.st_mtime}:{stat.st_size}:{1 if color else 0}"
        cached = self._cache.get(cache_key)
        if cached is not None:
            jpeg, meta = cached
            return jpeg, dict(meta, cached=True)
        # Wait for the render in flight (at most the render budget), then look again: the same
        # frame asked for twice is rendered once, and the second request is a cache hit.
        if not self._render_lock.acquire(timeout=PREVIEW_TIMEOUT_S):
            raise _error(504, "timeout", "another preview render is still running: try again")
        try:
            cached = self._cache.get(cache_key)
            if cached is not None:
                jpeg, meta = cached
                return jpeg, dict(meta, cached=True)
            return self._render_locked(path, color, cache_key)
        finally:
            self._render_lock.release()

    def _render_locked(self, path, color, cache_key):
        """Run the worker for one frame; the caller holds ``_render_lock``."""
        handle = tempfile.NamedTemporaryFile(prefix="adp-preview-", suffix=".jpg", delete=False)
        out = Path(handle.name)
        handle.close()
        try:
            command = self._worker_command(path, out, color, PREVIEW_QUALITY)
            returncode, stdout, stderr = self._run_worker(command)
            if returncode != 0:
                message = (stderr or "").strip() or "the preview render failed"
                raise _error(503, "render_failed", message)
            try:
                meta = json.loads(stdout)
            except ValueError:
                meta = {}
            try:
                jpeg = out.read_bytes()
            except OSError:
                raise _error(503, "render_failed", "the preview worker wrote no JPEG") from None
            meta["jpeg_bytes"] = len(jpeg)
            meta["cached"] = False
            self._cache.put(cache_key, (jpeg, meta))
            return jpeg, meta
        finally:
            try:
                out.unlink()
            except OSError:
                pass

    # ---- endpoints
    def list_frames(self, request):
        raw = (request.query.get("limit") or ["10"])[0]
        try:
            limit = int(raw)
        except (TypeError, ValueError):
            raise _error(400, "bad_request", "limit must be an integer") from None
        limit = max(1, min(limit, 50))
        return _list_frames(self.app, limit)

    def frame(self, request):
        raw = (request.query.get("path") or [""])[0]
        if not raw:
            raise _error(400, "bad_request", "path is required")
        path = _resolve_path(self.app, raw)
        if not path.is_file():
            raise _error(404, "not_found", f"{path} is not a file")
        color = (request.query.get("color") or ["0"])[0].strip().lower() in ("1", "true", "yes", "on")
        jpeg, meta = self._render(path, color)
        headers = {
            "X-Frame-Name": str(meta.get("name") or path.name),
            "X-Frame-Object": str(meta.get("object") or ""),
            "X-Frame-Exposure": str(meta.get("exposure") or ""),
            "X-Frame-Gain": str(meta.get("gain") or ""),
            "X-Frame-Date-Obs": str(meta.get("date_obs") or ""),
            "X-Frame-Type": str(meta.get("frame_type") or ""),
            "X-Frame-Size": str(meta.get("size") or ""),
            # exposure numbers from the worker's raw-pixel statistics (green median in ADU, the
            # same as a percentage of the 65520 full scale, and the saturated fraction)
            "X-Frame-Sky-ADU": _stat_header(meta.get("sky_adu")),
            "X-Frame-Sky-Pct": _stat_header(meta.get("sky_pct")),
            "X-Frame-Saturated-Pct": _stat_header(meta.get("saturated_pct")),
            "X-Preview-Color": "1" if color else "0",
            "X-Preview-Ms": str(meta.get("render_ms", "")),
            "X-Preview-Cache": "1" if meta.get("cached") else "0",
        }
        return _response(200, jpeg, "image/jpeg", headers)


# --- plugin entry point ----------------------------------------------------------------------------

def register(app) -> None:
    """Wire the preview endpoints into the app core (called by adp_app._load_features)."""
    _bind_core(app)
    instance = PreviewService(app)
    app.preview = instance
    app.route("GET", "/api/preview/frames", lambda request: instance.list_frames(request), gate=False)
    app.route("GET", "/api/preview/frame", lambda request: instance.frame(request), gate=False)
    LOG.info("adp_preview registered")
