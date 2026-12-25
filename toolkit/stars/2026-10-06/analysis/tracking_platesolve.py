"""Two-frame (and optional three-frame) plate-solve polar-axis and tracking-rate check.

The tool measures the platform's polar-axis error (alt/az and total) and, for a
tracking pair, the drive-rate ratio, from TWO plate-solved frames. An optional
THIRD frame (usually mid-slew) adds a consistency verdict over the pairwise axes,
a joint rotation-vector axis fit and a roll-independent small-circle cross-check
(:func:`run_three_frame_alignment`). Inputs are
original AstroDMx captures (never ``r_*`` registered frames; ``solve_frame`` also
accepts an Ekos capture name with ``name_check="ekos"``), ASTAP ``.wcs`` /
``.ini`` files, pasted WCS keyword lines, or the two ASTAP GUI log lines.
Attitudes are built in an Earth-fixed HADec frame (precession/nutation applied,
no refraction) exactly as in the user's 2026-10-10 prompt; the platform
rotation is ``R = A_B A_A^T``.

Safety rules enforced here:

* ASTAP is only ever pointed at a byte-identical COPY inside a new output
  directory (no-overwrite); the raw capture's size/mtime/sha256 and its
  directory listing are re-verified unchanged around every solve.
* Frame names are validated before any solve: AstroDMx captures by default,
  Ekos captures (``Light_001.fits``) when ``name_check="ekos"`` is passed; an
  ``r_*`` (Siril) or ``._*`` (AppleDouble) name is always refused.
* The tool never commands hardware, never edits the controller configuration,
  and never writes the ASTAP settings file (it records that ASTAP may update
  its own ``~/.config/astap/astap.cfg`` learn state during a solve).
* ``slew`` mode refuses to proceed without the user's commanded slew and an
  explicit confirmation that it stays inside the physically marked interval.

Everything in the returned results object is labelled ``measured``,
``computed`` or listed under ``assumptions``. This is analysis software, not
mount-control firmware.
"""
from __future__ import annotations

import hashlib
import itertools
import json
import math
import re
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from tracking_math import robust_line

SCHEMA_VERSION = 1

ASTAP_BIN = "/Applications/ASTAP.app/Contents/MacOS/astap"      # GUI bundle binary (fallback only)
# The astap_cli command-line build is preferred for headless solves (no GUI
# session or pop-up notifier); the GUI bundle binary remains the fallback.
# The repository root copy is where the 2026-10-12 install landed.
ASTAP_CLI_CANDIDATES = ("astap_cli", "/usr/local/bin/astap_cli", "/opt/homebrew/bin/astap_cli",
                        str(Path(__file__).resolve().parents[3] / "astap_cli"))
ASTAP_DATABASE_DIR = "/usr/local/opt/astap"
ASTAP_TIMEOUT_S = 300.0
# -fov is the image HEIGHT in degrees per the ASTAP docs ("field_height_of_image"):
# 0.30 deg matches 2180 px at the ASTAP-measured 0.5001"/px scale. The astap_cli -h
# text calls it a diameter; the value passed stays the height, consistent with the
# docs and with the verified GUI solves of this camera.
ASTAP_FOV_DEG = 0.30
ASTAP_RADIUS_HINT_DEG = 30.0
ASTAP_RADIUS_BLIND_DEG = 180.0
ASTAP_DOWNSAMPLE = 2
ASTAP_EXIT_CODES = {0: "solution found", 1: "no solution", 2: "not enough stars",
                    16: "image read error", 32: "star database not found",
                    33: "star database read error", 34: "update error"}

# Verified 2026-09-17 on the M57 pair: the WCS-predicted star shift built with
# this mapping, (-773, +1812) px, matched the measured cross-correlation,
# (-760, +1818) px. With the log coefficients copied unnegated the prediction
# was (+1002, +1696), which is wrong. ASTAP's log x' axis points west.
LOG_CD_MAPPING = "CD(deg/px) = [[-a, -b], [d, e]] / 3600 from the ASTAP GUI log line (verified on 2026-09-17 M57 pair)"

SIDEREAL_RATE_ARCSEC_S = 15.0411
SITE_DEFAULTS = {
    "lat_deg": 45.394,
    "lon_deg": -75.715,
    "height_m": 100.0,
    "source": "User-supplied balcony site in the 2026-10-10 tool prompt "
              "(latitude 45.394 N, longitude 75.715 W; 100 m nominal height used by the prompt's reference implementation)",
}
CAMERA_DEFAULTS = {
    "width": 3856,
    "height": 2180,
    "expected_scale_arcsec_px": 0.5001,
    "source": "SVBONY SV705C 3856x2180 (2.9 um pixels); ASTAP-measured effective scale ~0.5001\"/px quoted by the user",
}
SCALE_TOLERANCE = 0.005                 # 0.5 % of each other and of 0.5001"/px
SLEW_MATCH_TOLERANCE = 0.10             # commanded slew vs theta, within 10 %
AXIS_FROM_POLE_LIMIT_DEG = 20.0
THETA_WARN_SLEW_DEG = 5.0               # uncertainty ~1'/theta(rad) grows below this
TRACKING_MIN_INTERVAL_S = 1200.0        # 10 min = 2.5 deg ~ 23' axis uncertainty; 20-30 min recommended
SLEW_PAIR_ADVISORY_DEG = 6.0            # 2026-10-12 guidance: keep the net slew in the 6-8 deg range
SLEW_INTERVAL_WARN_S = (30.0, 120.0)    # prompt's expected slew-pair spacing
ATTITUDE_NOISE_ARCMIN = 1.0             # prompt's ~1' attitude noise assumption
CONSISTENCY_GATE_SIGMA = 2.0            # three-frame agreement gate: 2 * sigma(difference) per direction
THREE_FRAME_RATE_SPREAD_WARN = 0.05     # per-pair rate-ratio spread flag (C4 drive rate varies about +/-2.2%)
HALF_CORRECTION_THRESHOLD_DEG = 2.0     # apply about half above this
TARGET_TOTAL_ERROR_DEG = 0.5
FULL_CORRECTION_LIMIT_DEG = 0.5         # stop once below this
SIGN_CHECK_MIN_TOLERANCE_PX = 15.0
SIGN_CHECK_RELATIVE_TOLERANCE = 0.02
JUMP_STEP_S = 30.0
JUMP_DOWNSAMPLE = 4
JUMP_THRESHOLD_PX = 6.0
JUMP_ADAPTIVE_SIGMA = 3.0   # a step must exceed 3x the robust interval-to-interval scatter
JUMP_MAX_SAMPLES = 64
MARKED_TRAVEL_DEG_DEFAULT = 17.8        # 130 mm end positions ~ 71.0 min sidereal (2026-10-12 user choice)
MARKED_TRAVEL_SOURCE_DEFAULT = ("User-chosen 130 mm operating interval end marks (about 71.0 min modelled travel, "
                                "2026-10-12); default 17.8 deg")
MARKED_TRAVEL_WARN_FRACTION = 0.15      # remaining travel below this fraction gets a strong warning

_ORIGINAL_NAME_RE = re.compile(r"^.+__\d{6}__\d{2}-\d{2}-\d{2}__data\.fit[s]?$", re.IGNORECASE)
# An Ekos capture name: KStars 3.8.4 writes <prefix>_<count>.fits, count zero-padded to three
# digits, under the job's own subfolder (e.g. ekos/Light/Light_001.fits on the Pi, 2026-11-08).
_EKOS_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.+-]*_\d{3,}\.fit[s]?$", re.IGNORECASE)
NAME_CHECKS = ("astrodmx", "ekos")
_APPLEDOUBLE_PREFIX = "._"
GEOMETRY_PATH = Path(__file__).resolve().parents[3] / "platform_controller" / "platform_geometry.json"

_ASTROPY = None


class AstapSolveError(ValueError):
    """ASTAP failed, timed out, or a raw-input safety check failed."""


def _astropy():
    """Import astropy lazily and keep IERS handling offline and deterministic.

    Offline runs cannot download fresh Earth-rotation tables, and by default astropy refuses
    IERS predictions older than 30 days. ``auto_max_age = None`` accepts older predictions
    (approved 2026-10-26): UT1 predictions drift by milliseconds, ~0.015" per ms, far below the
    ~1' attitude noise of these measurements. ``ut1_basis`` records how old the prediction was.
    """
    global _ASTROPY
    if _ASTROPY is None:
        import astropy.units as u
        from astropy.coordinates import CartesianRepresentation, HADec, EarthLocation, SkyCoord
        from astropy.time import Time
        from astropy.utils import iers
        from astropy.wcs import WCS

        iers.conf.auto_download = False
        iers.conf.auto_max_age = None
        _ASTROPY = dict(u=u, HADec=HADec, EarthLocation=EarthLocation, SkyCoord=SkyCoord,
                        CartesianRepresentation=CartesianRepresentation, Time=Time, WCS=WCS, iers=iers)
    return _ASTROPY


_IERS_LAST_MEASURED = None


def ut1_basis(time_unix):
    """Whether UT1 at ``time_unix`` comes from measured IERS values or a prediction, and its age.

    ``prediction_age_days`` is the time past the cached table's last measured day (0 when measured).
    """
    global _IERS_LAST_MEASURED
    ns = _astropy()
    if _IERS_LAST_MEASURED is None:
        table = ns["iers"].IERS_Auto.open()
        measured = np.asarray(table["UT1Flag_A"]) == "I"
        last_mjd = float(np.max(np.asarray(table["MJD"].value)[measured]))
        try:
            import astropy_iers_data
            version = astropy_iers_data.__version__
        except ImportError:  # pragma: no cover - older astropy bundles the table itself
            version = None
        _IERS_LAST_MEASURED = (ns["Time"](last_mjd, format="mjd", scale="utc").unix, version)
    last_unix, version = _IERS_LAST_MEASURED
    age_days = max(0.0, (float(time_unix) - last_unix) / 86400.0)
    return {"basis": "predicted" if age_days > 0 else "measured", "prediction_age_days": age_days,
            "iers_last_measured_utc": iso_utc(last_unix), "iers_data_version": version,
            "note": "offline IERS; predictions older than 30 days accepted (UT1 error of a few ms, "
                    "~0.01-0.1 arcsec, negligible here)"}


def iso_utc(unix_seconds):
    return datetime.fromtimestamp(unix_seconds, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def parse_iso_utc(text, where="timestamp"):
    """Parse an ISO-8601 instant; a missing zone means UTC, as in FITS DATE-OBS."""
    try:
        parsed = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{where}: invalid UTC timestamp {text!r}") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).timestamp()


def _number(value, where):
    try:
        result = float(str(value).replace("D", "E"))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{where}: not a number: {value!r}") from exc
    if not math.isfinite(result):
        raise ValueError(f"{where}: non-finite value {value!r}")
    return result


def file_sha256(path, chunk=1 << 20):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(chunk), b""):
            digest.update(block)
    return digest.hexdigest()


def source_signature(path):
    stat = Path(path).stat()
    return {"size_bytes": stat.st_size, "mtime_ns": stat.st_mtime_ns, "sha256": file_sha256(path)}


def directory_snapshot(directory):
    """Map of name -> (size, mtime_ns) for every entry, AppleDouble included."""
    return {entry.name: (entry.stat().st_size, entry.stat().st_mtime_ns)
            for entry in Path(directory).iterdir()}


def validate_original_frame_name(name, *, name_check="astrodmx"):
    """Reject Siril-registered ``r_*`` files, AppleDouble sidecars and renamed copies.

    ``name_check="astrodmx"`` (default) accepts the AstroDMx capture name only.
    ``name_check="ekos"`` accepts an Ekos capture name instead (``Light_001.fits``,
    as written under ``ekos/<job>/``); ``r_*`` and ``._*`` stay refused either way.
    """
    name = str(name)
    if name_check not in NAME_CHECKS:
        raise ValueError(f"name_check {name_check!r}: use one of {', '.join(NAME_CHECKS)}")
    if name.startswith(_APPLEDOUBLE_PREFIX):
        raise ValueError(f"{name}: AppleDouble sidecar is not a capture frame")
    if name.startswith("r_"):
        raise ValueError(f"{name}: Siril-registered r_* frames are shifted/rotated and never usable here")
    if name_check == "ekos":
        if not _EKOS_NAME_RE.match(name):
            raise ValueError(f"{name}: not an Ekos capture name; expected like 'Light_001.fits'")
        return name
    if not _ORIGINAL_NAME_RE.match(name):
        raise ValueError(
            f"{name}: not an original AstroDMx capture name; expected like "
            "'name__000400__00-56-17__data.fits'")
    return name


def is_original_frame_name(name, *, name_check="astrodmx"):
    if name_check == "ekos":
        name = str(name)
        if name.startswith(_APPLEDOUBLE_PREFIX) or name.startswith("r_"):
            return False
        return bool(_EKOS_NAME_RE.match(name))
    return bool(_ORIGINAL_NAME_RE.match(str(name)))


def read_fits_header(path):
    """Return (keywords, header_bytes) for a single-primary-HDU FITS file."""
    path = Path(path)
    keywords = {}
    offset = 0
    with path.open("rb") as handle:
        while True:
            block = handle.read(2880)
            if len(block) != 2880:
                raise ValueError(f"{path}: truncated FITS header")
            try:
                text = block.decode("ascii")
            except UnicodeDecodeError as exc:
                raise ValueError(f"{path}: non-ASCII FITS header") from exc
            offset += 2880
            for index in range(0, 2880, 80):
                record = text[index:index + 80]
                if record.startswith("END"):
                    return keywords, offset
                if record[8:9] != "=" or not record[:8].strip():
                    continue
                key = record[:8].strip()
                value = record[10:].strip()
                if value.startswith("'"):
                    end = value.find("'", 1)
                    value = value[1:end] if end > 0 else value[1:]
                else:
                    value = value.split(" /")[0]
                keywords[key] = value.strip()


def frame_metadata(path, *, name_check="astrodmx"):
    """Validated metadata for one original capture frame (no pixels read)."""
    path = Path(path)
    validate_original_frame_name(path.name, name_check=name_check)
    keywords, header_bytes = read_fits_header(path)
    for key in ("SIMPLE", "NAXIS", "NAXIS1", "NAXIS2", "BITPIX", "EXPTIME", "DATE-OBS"):
        if key not in keywords:
            raise ValueError(f"{path}: missing FITS keyword {key}")
    if keywords["SIMPLE"] != "T" or int(_number(keywords["NAXIS"], path)) != 2:
        raise ValueError(f"{path}: only uncompressed two-dimensional primary images are supported")
    exposure = _number(keywords["EXPTIME"], f"{path} EXPTIME")
    start = parse_iso_utc(keywords["DATE-OBS"], f"{path} DATE-OBS")
    stat = path.stat()
    return {
        "name": path.name,
        "path": str(path),
        "width": int(_number(keywords["NAXIS1"], path)),
        "height": int(_number(keywords["NAXIS2"], path)),
        "exposure_s": exposure,
        "date_obs": keywords["DATE-OBS"],
        "time_unix": start + exposure / 2.0,
        "time_utc": iso_utc(start + exposure / 2.0),
        "header_bytes": header_bytes,
        "size_bytes": stat.st_size,
        "mtime_ns": stat.st_mtime_ns,
    }


def _block_mean(array, factor):
    if factor <= 1:
        return np.asarray(array, dtype=np.float32)
    array = np.asarray(array)
    ny, nx = array.shape
    ny2, nx2 = (ny // factor) * factor, (nx // factor) * factor
    if ny2 == 0 or nx2 == 0:
        raise ValueError("image smaller than the downsample factor")
    return array[:ny2, :nx2].astype(np.float32).reshape(ny2 // factor, factor, nx2 // factor, factor).mean(axis=(1, 3))


def load_frame_pixels(frame, downsample=1):
    """Memory-mapped raw pixels (X right / Y down, stored value order)."""
    path = Path(frame["path"])
    keywords, header_bytes = read_fits_header(path)
    width = int(_number(keywords.get("NAXIS1"), path))
    height = int(_number(keywords.get("NAXIS2"), path))
    if int(_number(keywords.get("NAXIS"), path)) != 2 or int(_number(keywords.get("BITPIX"), path)) != 16:
        raise ValueError(f"{path}: only BITPIX=16 two-dimensional primary images are supported")
    raw = np.memmap(path, mode="r", dtype=">i2", offset=header_bytes, shape=(height, width))
    return _block_mean(raw, downsample) if downsample > 1 else np.asarray(raw, dtype=np.float32)


def _astap_cli_launches(path, timeout_s=10.0):
    """Probe an astap_cli candidate with -h; macOS code-signing failures must fall through."""
    try:
        completed = subprocess.run([str(path), "-h"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, timeout=timeout_s)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return completed.returncode == 0


def find_solver(explicit=None, candidates=ASTAP_CLI_CANDIDATES, gui_fallback=ASTAP_BIN, probe=_astap_cli_launches):
    """Resolve the solver binary: explicit flag, then astap_cli if it actually launches, then the GUI bundle.

    The astap_cli build is only used when a ``-h`` probe succeeds: on macOS it
    is gated by code signing and a blocked binary must fall back to
    ``/Applications/ASTAP.app/Contents/MacOS/astap`` rather than fail the run.
    The GUI binary is never probed this way (its ``-h`` opens the GUI).
    """
    if explicit:
        path = Path(explicit)
        if not path.is_file():
            raise ValueError(f"--astap-bin {explicit}: no such executable")
        return str(path)
    for candidate in candidates:
        found = shutil.which(candidate)
        if found and probe(found):
            return str(Path(found).resolve())
    if Path(gui_fallback).is_file():
        return gui_fallback
    raise ValueError("no ASTAP solver found (looked for astap_cli on PATH and the ASTAP.app bundle); "
                     "pass --astap-bin")


_SIGNING_HINTS = ("code sign", "codesign", "signature", "gatekeeper", "killed", "disallowed", "not allowed")


def build_astap_command(image_path, *, hint_ra_hours=None, hint_dec_deg=None, blind=False,
                        astap_bin=None, database_dir=ASTAP_DATABASE_DIR,
                        fov_deg=ASTAP_FOV_DEG, downsample=ASTAP_DOWNSAMPLE,
                        search_radius_deg=ASTAP_RADIUS_HINT_DEG):
    """The exact ASTAP command; hint mode uses -ra/-spd and -r <search radius>, blind mode -r 180."""
    command = [str(astap_bin or find_solver()), "-f", str(image_path)]
    if blind:
        if _number(search_radius_deg, "search_radius_deg") != float(ASTAP_RADIUS_HINT_DEG):
            raise ValueError("search_radius_deg applies to hinted solves only; a blind solve always "
                             f"searches {ASTAP_RADIUS_BLIND_DEG:g} deg")
        command += ["-fov", f"{fov_deg:g}", "-r", f"{ASTAP_RADIUS_BLIND_DEG:g}"]
    else:
        radius = _number(search_radius_deg, "search_radius_deg")
        if radius <= 0:
            raise ValueError(f"search_radius_deg must be > 0, got {search_radius_deg!r}")
        if hint_ra_hours is None or hint_dec_deg is None:
            raise ValueError("hint mode needs both an RA and a declination hint")
        command += ["-ra", f"{float(hint_ra_hours):.6f}", "-spd", f"{float(hint_dec_deg) + 90.0:.6f}",
                    "-fov", f"{fov_deg:g}", "-r", f"{radius:g}"]
    command += ["-z", f"{int(downsample):d}", "-wcs", "-d", str(database_dir)]
    return command


def solve_frame(frame, destination, *, hint_ra_hours=None, hint_dec_deg=None, blind=False,
                label="a", astap_bin=None, database_dir=ASTAP_DATABASE_DIR,
                timeout_s=ASTAP_TIMEOUT_S, downsample=ASTAP_DOWNSAMPLE,
                search_radius_deg=ASTAP_RADIUS_HINT_DEG, name_check="astrodmx"):
    """Solve a COPY of an original frame, verifying the raw file is never touched.

    The copy lives in ``destination`` (a new output directory); ASTAP writes its
    ``.wcs``/``.ini`` next to that copy, never next to the raw capture.
    ``search_radius_deg`` is ASTAP's hinted-search radius (``-r``, default 30 deg);
    ``name_check`` is ``"astrodmx"`` (default) or ``"ekos"`` for an Ekos frame name.
    """
    destination = Path(destination)
    if destination.exists() and not destination.is_dir():
        raise ValueError(f"{destination}: solve destination is not a directory")
    destination.mkdir(parents=True, exist_ok=True)
    source = Path(frame["path"])
    validate_original_frame_name(source.name, name_check=name_check)
    before = source_signature(source)
    raw_directory = source.parent
    directory_before = directory_snapshot(raw_directory)

    copy_path = destination / f"{label}_{source.name}"
    if copy_path.exists():
        raise ValueError(f"{copy_path}: solve copy already exists; use a new output directory")
    shutil.copyfile(source, copy_path)
    copied_sha = file_sha256(copy_path)
    if copied_sha != before["sha256"]:
        raise AstapSolveError(f"{copy_path}: copy does not match the raw capture")

    command = build_astap_command(copy_path, hint_ra_hours=hint_ra_hours, hint_dec_deg=hint_dec_deg,
                                  blind=blind, astap_bin=astap_bin, database_dir=database_dir,
                                  downsample=downsample, search_radius_deg=search_radius_deg)
    attempts = []
    completed = None
    elapsed = 0.0
    for attempt in (1, 2):
        started = datetime.now(timezone.utc)
        try:
            completed = subprocess.run(command, cwd=str(destination), stdin=subprocess.DEVNULL,
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                       errors="replace", timeout=timeout_s)
        except subprocess.TimeoutExpired as exc:
            raise AstapSolveError(
                f"{source.name}: ASTAP timed out after {timeout_s:g} s (attempt {attempt}); "
                f"command was {' '.join(command)}") from exc
        elapsed = (datetime.now(timezone.utc) - started).total_seconds()
        attempts.append({"attempt": attempt, "exit_code": completed.returncode, "elapsed_s": elapsed,
                         "stdout_tail": completed.stdout[-400:], "stderr_tail": completed.stderr[-200:]})
        if completed.returncode == 0 and copy_path.with_suffix(".wcs").is_file():
            break
        # A freshly installed astap_cli can be killed by macOS on first launch
        # (rc -9 / 137); retry exactly once before reporting a failure.
        if attempt == 1 and (completed.returncode < 0 or completed.returncode == 137):
            continue
        break

    after = source_signature(source)
    directory_after = directory_snapshot(raw_directory)
    problems = []
    if after != before:
        problems.append(f"raw capture changed during the solve: before {before}, after {after}")
    new_names = sorted(set(directory_after) - set(directory_before))
    if new_names:
        problems.append(f"new entries appeared in the raw capture directory: {new_names}")
    changed = sorted(name for name in set(directory_after) & set(directory_before)
                     if directory_after[name] != directory_before[name])
    if changed:
        problems.append(f"raw capture directory entries changed: {changed}")
    if problems:
        raise AstapSolveError(f"{source.name}: raw-data safety check failed: " + "; ".join(problems))

    wcs_path = copy_path.with_suffix(".wcs")
    exit_code = completed.returncode
    stars = re.search(r"(\d+)\s+stars", completed.stdout)
    record = {
        "frame": frame.get("name", source.name),
        "source_path": str(source),
        "copy_path": str(copy_path),
        "solver": command[0],
        "name_check": name_check,
        "search_radius_deg": None if blind else float(_number(search_radius_deg, "search_radius_deg")),
        "detected_stars": int(stars.group(1)) if stars else None,
        "command": command,
        "command_text": " ".join(command),
        "exit_code": exit_code,
        "exit_meaning": ASTAP_EXIT_CODES.get(exit_code, "unknown exit code"),
        "elapsed_s": elapsed,
        "attempts": attempts,
        "stdout": completed.stdout,
        "stderr": completed.stderr,
        "wcs_path": str(wcs_path),
        "raw_signature_before": before,
        "raw_signature_after": after,
        "raw_directory_verified_unchanged": True,
    }
    if exit_code != 0 or not wcs_path.is_file():
        message = (f"{source.name}: ASTAP exit code {exit_code} ({ASTAP_EXIT_CODES.get(exit_code, 'unknown')}) "
                   f"after {len(attempts)} attempt(s); command was {' '.join(command)}; "
                   f"stdout tail: {completed.stdout[-600:]!r}; stderr tail: {completed.stderr[-300:]!r}")
        combined = (completed.stdout + completed.stderr).lower()
        if Path(command[0]).name.startswith("astap_cli") or any(hint in combined for hint in _SIGNING_HINTS):
            message += (f"; if astap_cli is blocked by macOS code signing, use the GUI build instead: "
                        f"--astap-bin {ASTAP_BIN}")
        raise AstapSolveError(message)
    wcs_text = wcs_path.read_text(encoding="utf-8", errors="replace")
    keywords = parse_wcs_keywords(wcs_text)
    wcs = wcs_from_keywords(keywords, where=str(wcs_path))
    # The .ini carries the same solver verdict; merge any WARNING/ERROR it adds
    # (the CLI and GUI word their warnings differently, so no string matching).
    ini_path = copy_path.with_suffix(".ini")
    if ini_path.is_file():
        ini_keywords = parse_wcs_keywords(ini_path.read_text(encoding="utf-8", errors="replace"))
        for source_key, target_key in (("WARNING", "astap_warning"), ("ERROR", "astap_error")):
            parts = [wcs.get(target_key), (ini_keywords.get(source_key) or "").strip() or None]
            merged = " | ".join(dict.fromkeys(part for part in parts if part)) or None
            wcs[target_key] = merged
    record["ini_path"] = str(ini_path) if ini_path.is_file() else None
    record["wcs"] = wcs
    version = re.search(r"ASTAP v([\d.]+)", wcs_text) or \
        re.search(r"ASTAP (?:CLI )?solver version ([\d.]+)", completed.stdout)
    record["solver_version"] = version.group(1) if version else None
    record["astap_settings_note"] = ("ASTAP may update its own ~/.config/astap/astap.cfg learn state; "
                                     "this tool never edits or removes that file")
    return record


def parse_wcs_keywords(text):
    """Parse FITS-style records: fixed 80-byte lines (.wcs) or newline text (.ini/pasted)."""
    keywords = {}
    if "\n" in text:
        records = text.splitlines()
    else:
        records = [text[index:index + 80] for index in range(0, len(text), 80)]
    for record in records:
        record = record.strip("\r\n")
        record = record.split("//", 1)[0]
        if "=" not in record:
            continue
        key, value = record.split("=", 1)
        key = key.strip().upper()
        if not re.fullmatch(r"[A-Z0-9_-]{1,8}", key):
            continue
        value = value.split(" /", 1)[0].strip()
        if len(value) >= 2 and value.startswith("'") and value.endswith("'"):
            value = value[1:-1]
        keywords[key] = value.strip()
    return keywords


def wcs_from_keywords(keywords, where="WCS keywords"):
    """Standard FITS TAN WCS from CRVAL/CRPIX/CD keyword values."""
    required = ("CRVAL1", "CRVAL2", "CRPIX1", "CRPIX2", "CD1_1", "CD1_2", "CD2_1", "CD2_2")
    missing = [key for key in required if key not in keywords]
    if missing:
        raise ValueError(f"{where}: missing WCS keywords {missing}; supply the .wcs file or all eight values")
    try:
        values = {key: _number(keywords[key], f"{where} {key}") for key in required}
    except ValueError as exc:
        raise ValueError(f"{where}: {exc}") from exc
    cd = np.array([[values["CD1_1"], values["CD1_2"]], [values["CD2_1"], values["CD2_2"]]], dtype=np.float64)
    determinant = float(np.linalg.det(cd))
    if not math.isfinite(determinant) or abs(determinant) < 1e-30:
        raise ValueError(f"{where}: degenerate CD matrix")
    solved = keywords.get("PLTSOLVD")
    if solved is not None and str(solved).strip().upper() not in ("T", "TRUE", "1"):
        raise ValueError(f"{where}: PLTSOLVD={solved!r} says ASTAP did not solve this frame")
    return {
        "astap_warning": (keywords.get("WARNING") or "").strip() or None,
        "astap_error": (keywords.get("ERROR") or "").strip() or None,
        "crval": [values["CRVAL1"], values["CRVAL2"]],
        "crpix": [values["CRPIX1"], values["CRPIX2"]],
        "cd": cd.tolist(),
        "scale_arcsec_px": 3600.0 * math.sqrt(abs(determinant)),
        "date_obs": keywords.get("DATE-OBS"),
        "exposure_s": _number(keywords["EXPTIME"], f"{where} EXPTIME") if "EXPTIME" in keywords else None,
        "width": int(_number(keywords["NAXIS1"], where)) if "NAXIS1" in keywords else None,
        "height": int(_number(keywords["NAXIS2"], where)) if "NAXIS2" in keywords else None,
        "source": where,
    }


_LOG_SOLUTION_RE = re.compile(
    r"x:=\s*([-+]?[\d.]+)\*?x\+\s*([-+]?[\d.]+)\*?y\+\s*([-+]?[\d.]+)\s*,?\s*"
    r"y:=\s*([-+]?[\d.]+)\*?x\+\s*([-+]?[\d.]+)\*?y\+\s*([-+]?[\d.]+)")
_LOG_FOUND_RE = re.compile(
    r"Solution found:\s*(\d+):\s*(\d+)\s+([\d.]+)\s*([+-]\d+)\D+(\d+)\s+([\d.]+)")


def parse_astap_log(text, *, width=CAMERA_DEFAULTS["width"], height=CAMERA_DEFAULTS["height"],
                    where="ASTAP log lines"):
    """ASTAP GUI log lines to a standard TAN WCS with the verified sign mapping.

    The log coefficients are arcseconds and ASTAP's x' axis points west, so
    ``CD(deg/px) = [[-a, -b], [d, e]] / 3600``; the image centre is the reference
    pixel, ``CRPIX = (width/2 + 0.5, height/2 + 0.5)``. The ``c`` and ``f``
    constants are not used.
    """
    solution = _LOG_SOLUTION_RE.search(text)
    found = _LOG_FOUND_RE.search(text)
    if solution is None or found is None:
        raise ValueError(
            f"{where}: need both the 'Solution[\"] x:=... y:=...' line and the 'Solution found: ...' line")
    a, b, c, d, e, f = (float(value) for value in solution.groups())
    ra_hours = int(found.group(1)) + int(found.group(2)) / 60.0 + float(found.group(3)) / 3600.0
    sign = -1.0 if found.group(4).startswith("-") else 1.0
    dec_deg = sign * (abs(int(found.group(4))) + int(found.group(5)) / 60.0 + float(found.group(6)) / 3600.0)
    if not (0.0 <= ra_hours < 24.0) or not (-90.0 <= dec_deg <= 90.0):
        raise ValueError(f"{where}: implausible solution centre {ra_hours} h {dec_deg} deg")
    width = int(width)
    height = int(height)
    cd = np.array([[-a, -b], [d, e]], dtype=np.float64) / 3600.0
    return {
        "crval": [ra_hours * 15.0, dec_deg],
        "crpix": [width / 2.0 + 0.5, height / 2.0 + 0.5],
        "cd": cd.tolist(),
        "scale_arcsec_px": 3600.0 * math.sqrt(abs(float(np.linalg.det(cd)))),
        "date_obs": None,
        "exposure_s": None,
        "width": width,
        "height": height,
        "source": where,
        "log": {"a": a, "b": b, "c": c, "d": d, "e": e, "f": f,
                "ra_text": found.group(0), "mapping": LOG_CD_MAPPING},
    }


def _astropy_wcs(frame_wcs):
    ns = _astropy()
    wcs = ns["WCS"](naxis=2)
    wcs.wcs.ctype = ["RA---TAN", "DEC--TAN"]
    wcs.wcs.crval = [float(frame_wcs["crval"][0]), float(frame_wcs["crval"][1])]
    wcs.wcs.crpix = [float(frame_wcs["crpix"][0]), float(frame_wcs["crpix"][1])]
    wcs.wcs.cd = np.asarray(frame_wcs["cd"], dtype=np.float64)
    return wcs


def _site_location(site):
    ns = _astropy()
    return ns["EarthLocation"](lat=float(site["lat_deg"]) * ns["u"].deg,
                               lon=float(site["lon_deg"]) * ns["u"].deg,
                               height=float(site["height_m"]) * ns["u"].m)


def sky_pixel_to_hadec(frame_wcs, pixels, time_unix, site):
    """Map native pixels to unit vectors in the Earth-fixed HADec frame (no refraction)."""
    ns = _astropy()
    wcs = _astropy_wcs(frame_wcs)
    pixels = np.atleast_2d(np.asarray(pixels, dtype=np.float64))
    world = wcs.all_pix2world(pixels, 1)
    sky = ns["SkyCoord"](world[:, 0] * ns["u"].deg, world[:, 1] * ns["u"].deg, frame="icrs")
    hadec = sky.transform_to(ns["HADec"](obstime=ns["Time"](time_unix, format="unix", scale="utc"),
                                         location=_site_location(site)))
    return hadec.cartesian.xyz.value.T


def attitude_matrix(frame_wcs, time_unix, site, offset_px=500.0):
    """Right-handed camera attitude A = [e_x, e_y, c] in the HADec frame."""
    crpix = frame_wcs["crpix"]
    pixels = np.array([crpix,
                       (crpix[0] + offset_px, crpix[1]),
                       (crpix[0], crpix[1] + offset_px)], dtype=np.float64)
    vectors = sky_pixel_to_hadec(frame_wcs, pixels, time_unix, site)
    centre = vectors[0]
    ex = vectors[1] - centre
    ex -= centre * float(np.dot(ex, centre))
    ex /= float(np.linalg.norm(ex))
    ey = np.cross(centre, ex)
    return np.array([ex, ey, centre]).T


def predicted_shift_px(frame_wcs_a, frame_wcs_b, pixels):
    """Pixel shifts (position in B minus position in A) of common sky points."""
    wcs_a = _astropy_wcs(frame_wcs_a)
    wcs_b = _astropy_wcs(frame_wcs_b)
    pixels = np.atleast_2d(np.asarray(pixels, dtype=np.float64))
    sky = wcs_a.all_pix2world(pixels, 1)
    return wcs_b.all_world2pix(sky, 1) - pixels


def rotation_theta_axis(attitude_a, attitude_b):
    """Platform rotation angle theta and its unit axis between two attitudes (prompt step 3)."""
    rotation = attitude_b @ attitude_a.T
    theta = math.degrees(math.acos(float(np.clip((np.trace(rotation) - 1.0) / 2.0, -1.0, 1.0))))
    axis = np.array([rotation[2, 1] - rotation[1, 2],
                     rotation[0, 2] - rotation[2, 0],
                     rotation[1, 0] - rotation[0, 1]], dtype=np.float64)
    norm = float(np.linalg.norm(axis))
    if norm < 1e-12:
        raise ValueError("degenerate rotation axis (zero-length); the two frames give no rotation")
    return theta, axis / norm


def _axis_hadec_fields(axis_unit, midpoint_unix, site):
    """Prompt step 4: HA/Dec of an axis in HADec at one instant (label from the +dec sign)."""
    ns = _astropy()
    frame = ns["HADec"](obstime=ns["Time"](float(midpoint_unix), format="unix", scale="utc"),
                        location=_site_location(site))
    sky_axis = ns["SkyCoord"](ns["CartesianRepresentation"](*axis_unit), frame=frame)
    signed = np.asarray(axis_unit, dtype=np.float64)
    if sky_axis.dec.deg < 0:
        signed = -signed
        sky_axis = ns["SkyCoord"](ns["CartesianRepresentation"](*signed), frame=frame)
    hour_angle = float(sky_axis.ha.to(ns["u"].hourangle).value)
    hour_angle_rad = math.radians(hour_angle * 15.0)
    pole_error = 90.0 - float(sky_axis.dec.deg)
    latitude = math.radians(float(site["lat_deg"]))
    # Exact alt/az of the axis (spherical HADec -> horizon); the pole sits at alt = latitude, az = 0.
    # The small-angle split (eps*cos H, eps*sin H) is kept for comparison; it fails above a few degrees
    # (2026-10-18 review: +7.6 vs -1.2 deg alt at eps 32 deg).
    dec_rad = math.radians(float(sky_axis.dec.deg))
    sin_alt = (math.sin(latitude) * math.sin(dec_rad)
               + math.cos(latitude) * math.cos(dec_rad) * math.cos(hour_angle_rad))
    axis_alt = math.degrees(math.asin(max(-1.0, min(1.0, sin_alt))))
    axis_az_east = math.degrees(math.atan2(-math.cos(dec_rad) * math.sin(hour_angle_rad),
                                           math.sin(dec_rad) * math.cos(latitude)
                                           - math.cos(dec_rad) * math.cos(hour_angle_rad) * math.sin(latitude)))
    return {
        "axis_unit_hadec": np.asarray(axis_unit, dtype=np.float64).tolist(),
        "axis_unit_hadec_signed": signed.tolist(),
        "axis_ha_hours": hour_angle,
        "axis_dec_deg": float(sky_axis.dec.deg),
        "pole_error_deg": pole_error,
        "alt_error_smallangle_deg": pole_error * math.cos(hour_angle_rad),
        "az_error_sky_smallangle_deg_west": pole_error * math.sin(hour_angle_rad),
        "az_error_angle_smallangle_deg_west": pole_error * math.sin(hour_angle_rad) / math.cos(latitude),
        "axis_alt_deg": axis_alt,
        "axis_az_deg_east_of_north": axis_az_east,
        # Primary fields are exact: alt error = axis alt - latitude; azimuth = horizon angle west of north
        # (the base-turn angle); sky azimuth = that angle projected on the sky at the axis altitude.
        "alt_error_deg": axis_alt - math.degrees(latitude),
        "az_error_angle_deg_west": -axis_az_east,
        "az_error_sky_deg_west": -axis_az_east * math.cos(math.radians(axis_alt)),
        "alt_az_method": "exact spherical; small-angle values kept as *_smallangle_* for comparison",
    }


def rotation_and_axis(frame_wcs_a, time_a, frame_wcs_b, time_b, site):
    """Platform rotation theta and its axis from the two attitudes, per the prompt."""
    attitude_a = attitude_matrix(frame_wcs_a, time_a, site)
    attitude_b = attitude_matrix(frame_wcs_b, time_b, site)
    theta, axis = rotation_theta_axis(attitude_a, attitude_b)
    midpoint = 0.5 * (float(time_a) + float(time_b))
    return {
        "theta_deg": theta,
        "interval_s": float(time_b) - float(time_a),
        "sidereal_rotation_deg": (float(time_b) - float(time_a)) * SIDEREAL_RATE_ARCSEC_S / 3600.0,
        **_axis_hadec_fields(axis, midpoint, site),
        "ut1": ut1_basis(max(float(time_a), float(time_b))),
    }


def axis_separation_deg(axis_a, axis_b):
    """Angle between two undirected axes, in degrees."""
    a = np.asarray(axis_a, dtype=np.float64)
    b = np.asarray(axis_b, dtype=np.float64)
    a = a / float(np.linalg.norm(a))
    b = b / float(np.linalg.norm(b))
    return math.degrees(math.acos(float(np.clip(abs(float(np.dot(a, b))), -1.0, 1.0))))


def joint_axis_fit(pairs):
    """Joint rotation-axis fit over the three pairs: a theta^2-weighted rotation-vector average.

    Each measured pair rotation is its rotation vector ``v = theta * axis_unit``. In
    direction space a pair with rotation angle theta has axis-direction noise about
    1'/theta(rad) (the tool's attitude-noise rule), so the inverse-variance weight of a
    pair's direction is proportional to theta^2. The joint estimate is therefore

        V = sum(theta_i^3 * axis_i) / sum(theta_i^2),   axis_joint = V / |V|,

    and ``theta_weighted_mean_deg = |V|`` is the correspondingly weighted mean pair angle.
    Sign alignment follows the first pair. The estimator is a simple documented
    approximation: the three pair rotations are algebraically dependent (R_ac = R_bc R_ab)
    and share attitude noise, so this is not a maximum-likelihood fit, only a modest
    least-squares-style improvement over any single pair.
    """
    if not pairs:
        raise ValueError("the joint axis fit needs at least one pair rotation")
    reference = np.asarray(pairs[0][1], dtype=np.float64)
    weighted = np.zeros(3, dtype=np.float64)
    total_weight = 0.0
    for theta_deg, axis_unit in pairs:
        theta = float(theta_deg)
        if not math.isfinite(theta) or theta <= 0.0:
            raise ValueError("the joint axis fit needs positive finite pair angles")
        axis = np.asarray(axis_unit, dtype=np.float64)
        axis = axis / float(np.linalg.norm(axis))
        if float(np.dot(axis, reference)) < 0.0:
            axis = -axis
        weight = theta * theta
        weighted += weight * theta * axis
        total_weight += weight
    magnitude = float(np.linalg.norm(weighted))
    if magnitude < 1e-12:
        raise ValueError("degenerate joint axis (the weighted rotation vectors cancel)")
    return {
        "axis_unit": (weighted / magnitude).tolist(),
        "theta_weighted_mean_deg": magnitude / total_weight,
        "weights_sum_deg2": total_weight,
        "estimator": ("rotation-vector average of the three pair rotations with per-pair weights "
                      "proportional to theta^2 (inverse-variance in axis-direction space for the tool's "
                      "1'/theta attitude-noise rule); pairs are algebraically dependent, so this is a "
                      "modest least-squares-style improvement, not a maximum-likelihood fit"),
    }


def circle_fit_axis(centres, centre_noise_arcmin=ATTITUDE_NOISE_ARCMIN):
    """Roll-independent cross-check: the small circle through the three frame-centre vectors.

    The fitted axis is the least-squares plane normal of the three HADec centre unit
    vectors (the smallest eigenvector of their centred scatter matrix) — equivalently the
    axis of the unique circle through the centres. It uses no camera-roll information, so
    an in-plane WCS orientation error that corrupts the attitude-based axis cannot corrupt
    this one.

    First-order uncertainty of the fitted normal: with each centre carrying a 1' noise
    component along the normal, ``Cov(m) = sigma^2 (B^T B)^-1`` where the rows of ``B`` are
    the centred centres' coordinates in the plane basis (track = chord direction projected
    off the normal; radial = normal x track). Three points on a shallow arc constrain the
    plane tilt well along the travel direction and poorly across it, so both 1-sigma
    values are returned.
    """
    centres = np.atleast_2d(np.asarray(centres, dtype=np.float64))
    if centres.shape[0] < 3:
        raise ValueError("the small-circle fit needs three frame-centre vectors")
    norms = np.linalg.norm(centres, axis=1)
    if not np.all(norms > 0.0):
        raise ValueError("the small-circle fit needs nonzero centre vectors")
    centres = centres / norms[:, None]
    centroid = centres.mean(axis=0)
    scatter = (centres - centroid).T @ (centres - centroid)
    _, vectors = np.linalg.eigh(scatter)
    normal = vectors[:, 0]
    chord = centres[-1] - centres[0]
    track = chord - normal * float(np.dot(chord, normal))
    track_norm = float(np.linalg.norm(track))
    if track_norm < 1e-9:
        raise ValueError("the three centres are collinear; no small circle is defined")
    track /= track_norm
    radial = np.cross(normal, track)
    coords = np.array([[float(np.dot(centre - centroid, track)), float(np.dot(centre - centroid, radial))]
                       for centre in centres])
    scatter_2d = coords.T @ coords
    determinant = float(np.linalg.det(scatter_2d))
    if abs(determinant) < 1e-24:
        raise ValueError("the three centres give no small-circle plane (degenerate scatter)")
    sigma_rad = math.radians(float(centre_noise_arcmin) / 60.0)
    covariance = sigma_rad ** 2 * np.linalg.inv(scatter_2d)
    def _angle_deg(a, b):
        return math.degrees(math.acos(float(np.clip(float(np.dot(a, b)), -1.0, 1.0))))
    angles = [_angle_deg(centres[0], centres[1]), _angle_deg(centres[1], centres[2]),
              _angle_deg(centres[0], centres[2])]
    return {
        "axis_unit": normal.tolist(),
        "radius_deg": sum(_angle_deg(normal, centre) for centre in centres) / centres.shape[0],
        "track_unit": track.tolist(),
        "radial_unit": radial.tolist(),
        "sigma_track_deg": math.degrees(math.sqrt(max(covariance[0, 0], 0.0))),
        "sigma_radial_deg": math.degrees(math.sqrt(max(covariance[1, 1], 0.0))),
        "centre_angles_deg": {"ab": angles[0], "bc": angles[1], "ac": angles[2]},
        "estimator": ("least-squares plane normal (smallest eigenvector of the centred centre scatter), "
                      "i.e. the axis of the small circle through the three HADec centre unit vectors; "
                      "independent of camera roll; the across-arc tilt of a three-point fit is weakly "
                      "constrained, so sigma_radial_deg can be much larger than sigma_track_deg"),
        "noise_assumption_arcmin": float(centre_noise_arcmin),
    }


def axis_uncertainty_deg(theta_deg, noise_arcmin=ATTITUDE_NOISE_ARCMIN):
    """About 1' of attitude noise gives axis error ~1' / theta(rad)."""
    if not math.isfinite(theta_deg) or theta_deg <= 0:
        return float("inf")
    return (noise_arcmin / 60.0) / math.radians(theta_deg)


def rate_ratio(theta_deg, interval_s):
    if interval_s <= 0:
        raise ValueError("rate ratio needs a positive interval")
    return theta_deg * 3600.0 / (interval_s * SIDEREAL_RATE_ARCSEC_S)


def rate_note(ratio, *, active_steps_per_degree=None, active_source=None):
    """Tracking-rate note; the steps/degree suggestion needs a confirmed active value and source."""
    if ratio is None:
        return None
    note = {
        "rate_ratio": ratio,
        "sidereal_rate_arcsec_s": SIDEREAL_RATE_ARCSEC_S,
        "meaning": "above 1.0 means the platform rotated more than sidereal and is running fast",
        "scope": "local to the travel position of this pair: the C4 drive rate is modelled to vary "
                 "by about +/-2.2% across the marked 130 mm interval",
        "conditional_steps_per_degree": None,
    }
    if active_steps_per_degree is None or not str(active_source or "").strip():
        note["withheld"] = ("active steps/degree value and its source (Config.h vs NV) are not both "
                            "confirmed, so no numeric suggestion is given")
        return note
    value = float(active_steps_per_degree)
    if not math.isfinite(value) or value <= 0:
        raise ValueError("active steps/degree must be a positive finite number")
    note["conditional_steps_per_degree"] = {
        "active_value": value,
        "active_source": str(active_source),
        "suggested_new_value": value / ratio,
        "detail": (f"new = active / ratio = {value:g} / {ratio:.4f} = {value / ratio:.1f}; OnStepX steps/degree is the "
                   "only tracking scale, so it also changes commanded angular distances (goto/slew travel)"),
        "requires": "confirm the active value and its source (Config.h vs NV) on the controller before applying; "
                    "apply manually, then verify with a star run",
    }
    return note


def travel_check(commanded_slew_deg, *, marked_travel_deg=MARKED_TRAVEL_DEG_DEFAULT,
                 marked_travel_source=MARKED_TRAVEL_SOURCE_DEFAULT, confirmed_within_marks=None):
    """Slew-mode travel safety: refuse an absent confirmation or an over-range slew."""
    marked = float(marked_travel_deg)
    if not math.isfinite(marked) or marked <= 0:
        raise ValueError("marked travel must be a positive finite angle in degrees")
    if commanded_slew_deg is None:
        raise ValueError("slew mode requires the commanded platform slew in degrees")
    commanded = float(commanded_slew_deg)
    if not math.isfinite(commanded) or commanded == 0:
        raise ValueError("commanded slew must be a finite nonzero angle in degrees")
    result = {
        "marked_travel_deg": marked,
        "marked_travel_source": marked_travel_source,
        "commanded_slew_deg": commanded,
        "commanded_slew_magnitude_deg": abs(commanded),
        "remaining_travel_deg": marked - abs(commanded),
        "confirmed_within_marks": confirmed_within_marks,
        "status": "pass",
        "advice": [
            "start the pair near one end of the physically marked interval so the whole slew fits between the marks",
            "move the platform only within the marked 130 mm positions; never command the controller from this tool",
        ],
    }
    if confirmed_within_marks is not True:
        result["status"] = "refused"
        result["advice"].insert(0, "slew mode requires explicit confirmation that the commanded slew stays inside the "
                                   "physically marked interval (--confirm-within-marks)")
        return result
    if abs(commanded) > marked:
        result["status"] = "refused"
        result["advice"].insert(0, f"commanded slew {abs(commanded):.2f} deg exceeds the available marked travel "
                                   f"{marked:.2f} deg; choose a smaller slew")
        return result
    if abs(commanded) > marked * (1.0 - MARKED_TRAVEL_WARN_FRACTION):
        result["status"] = "warn"
        result["advice"].insert(0, f"only {marked - abs(commanded):.2f} deg of marked travel remains after this slew; "
                                   "start hard against the opposite end mark")
    if abs(commanded) > SLEW_PAIR_ADVISORY_DEG:
        result["status"] = "warn" if result["status"] == "pass" else result["status"]
        result["advice"].insert(0, f"a net slew of {abs(commanded):.2f} deg is large for the marked interval "
                                   f"(+/-8.9 deg from centre); about {SLEW_PAIR_ADVISORY_DEG:g}-8 deg is the "
                                   "recommended working range")
    return result


def _subpixel(index, length, row):
    low = row[(index - 1) % length]
    centre = row[index]
    high = row[(index + 1) % length]
    denominator = float(low - 2.0 * centre + high)
    if denominator == 0.0:
        return 0.0
    return float(0.5 * (low - high) / denominator)


def phase_correlation_shift(a, b, *, window=True):
    """White phase-correlation shift (b minus a) in rows/cols, subpixel, minimal signed."""
    a = np.asarray(a, dtype=np.float64)
    b = np.asarray(b, dtype=np.float64)
    if a.ndim != 2 or a.shape != b.shape or min(a.shape) < 8:
        raise ValueError("phase correlation needs two equally sized 2-D arrays of at least 8x8")
    if not np.isfinite(a).all() or not np.isfinite(b).all():
        raise ValueError("phase correlation input contains non-finite values")
    a = a - a.mean()
    b = b - b.mean()
    if not a.any() or not b.any():
        raise ValueError("phase correlation input has no signal")
    if window:
        wy = np.hanning(a.shape[0])[:, None]
        wx = np.hanning(a.shape[1])[None, :]
        a = a * wy * wx
        b = b * wy * wx
    cross = np.fft.rfft2(b) * np.conj(np.fft.rfft2(a))
    magnitude = np.abs(cross)
    phase = cross / np.where(magnitude > 0.0, magnitude, 1.0)
    correlation = np.fft.irfft2(phase, s=a.shape)
    row, column = np.unravel_index(int(np.argmax(correlation)), correlation.shape)
    offset_y = _subpixel(row, correlation.shape[0], correlation[:, column])
    offset_x = _subpixel(column, correlation.shape[1], correlation[row, :])
    shift_y = row + offset_y
    shift_x = column + offset_x
    if shift_y > correlation.shape[0] / 2.0:
        shift_y -= correlation.shape[0]
    if shift_x > correlation.shape[1] / 2.0:
        shift_x -= correlation.shape[1]
    return shift_y, shift_x, float(correlation.max())


def correlate_anchored(a, b, anchor_xy, *, downsample=2, min_overlap_fraction=0.05):
    """Measure the shift of b minus a near a predicted anchor by overlap correlation.

    FFT correlation wraps for shifts larger than half the frame, and a tracking
    pair can drift more than that; anchoring on the WCS prediction keeps the
    measured residual small relative to the overlap crop.
    """
    a = np.asarray(a)
    b = np.asarray(b)
    if a.shape != b.shape or a.ndim != 2:
        raise ValueError("anchored correlation needs two equally sized 2-D arrays")
    rows, columns = a.shape
    anchor_x, anchor_y = float(anchor_xy[0]), float(anchor_xy[1])
    dc, dr = int(round(anchor_x)), int(round(anchor_y))
    # Content at A (y, x) is expected at B (y + dr, x + dc); the overlap crop keeps the
    # pixels whose counterpart is inside the other frame (the shift walks content out).
    ay0, ay1 = max(0, -dr), rows + min(0, -dr)
    ax0, ax1 = max(0, -dc), columns + min(0, -dc)
    by0, bx0 = ay0 + dr, ax0 + dc
    overlap_rows, overlap_columns = ay1 - ay0, ax1 - ax0
    if overlap_rows < 64 or overlap_columns < 64:
        raise ValueError(f"overlap crop too small to correlate: {overlap_rows}x{overlap_columns} px")
    fraction = overlap_rows * overlap_columns / float(rows * columns)
    if fraction < min_overlap_fraction:
        raise ValueError(f"overlap fraction {fraction:.3f} below {min_overlap_fraction:.3f}")
    crop_a = np.asarray(a[ay0:ay1, ax0:ax1], dtype=np.float64)
    crop_b = np.asarray(b[by0:by0 + overlap_rows, bx0:bx0 + overlap_columns], dtype=np.float64)
    if crop_a.shape != crop_b.shape:                      # pragma: no cover - construction guard
        raise ValueError("anchored correlation crop mismatch")
    factor = max(1, min(int(downsample), overlap_rows // 32, overlap_columns // 32))
    dy, dx, peak = phase_correlation_shift(_block_mean(crop_a, factor), _block_mean(crop_b, factor))
    residual_xy = (dx * factor, dy * factor)
    measured_xy = (dc + residual_xy[0], dr + residual_xy[1])
    alias_risk = (abs(residual_xy[0]) > 0.25 * overlap_columns
                  or abs(residual_xy[1]) > 0.25 * overlap_rows)
    return {
        "method": "white phase-correlation of the overlap crop anchored on the WCS-predicted shift",
        "anchor_px": [anchor_x, anchor_y],
        "residual_px": [residual_xy[0], residual_xy[1]],
        "measured_px": [measured_xy[0], measured_xy[1]],
        "overlap_px": [overlap_columns, overlap_rows],
        "overlap_fraction": fraction,
        "correlation_peak": peak,
        "alias_risk": bool(alias_risk),
    }


def measure_frame_shift(frame_a, frame_b, predicted_xy, *, downsample=2):
    """Measured star-field shift (x right, y down) between two original frame files."""
    pixels_a = load_frame_pixels(frame_a)
    pixels_b = load_frame_pixels(frame_b)
    try:
        if pixels_a.shape != pixels_b.shape:
            raise ValueError(f"frame sizes differ: {pixels_a.shape} vs {pixels_b.shape}")
        result = correlate_anchored(pixels_a, pixels_b, predicted_xy, downsample=downsample)
    finally:
        del pixels_a, pixels_b
    result["frame_a"] = frame_a.get("name")
    result["frame_b"] = frame_b.get("name")
    return result


def jump_check(frame_a, frame_b, *, step_s=JUMP_STEP_S, downsample=JUMP_DOWNSAMPLE,
               threshold_px=JUMP_THRESHOLD_PX, max_samples=JUMP_MAX_SAMPLES):
    """Tracking-mode step check: FPN-median-subtracted cross-correlation every ~30 s.

    Samples original frames of the same capture folder between the two pair
    frames, subtracts the per-pixel median across the samples (hot pixels would
    otherwise lock the correlation at zero shift) and correlates consecutive
    samples. A step is an interval whose increment departs from the local median
    of its neighbours by more than ``threshold_px`` or three times the robust
    interval-to-interval scatter, whichever is larger. A step means the pair
    straddles a jump and the frames must be chosen on the same side of it.
    """
    folder = Path(frame_a["path"]).parent
    if Path(frame_b["path"]).parent != folder:
        raise ValueError("jump check needs both frames from the same capture folder")
    candidates = []
    for entry in sorted(folder.iterdir()):
        if entry.name.startswith(_APPLEDOUBLE_PREFIX) or not is_original_frame_name(entry.name):
            continue
        try:
            keywords, _ = read_fits_header(entry)
            start = parse_iso_utc(keywords["DATE-OBS"], entry.name)
            exposure = _number(keywords.get("EXPTIME", 0.0), f"{entry.name} EXPTIME")
        except (ValueError, KeyError, OSError):
            continue
        candidates.append({"name": entry.name, "path": str(entry), "time_unix": start + exposure / 2.0})
    candidates.sort(key=lambda item: item["time_unix"])
    time_a, time_b = float(frame_a["time_unix"]), float(frame_b["time_unix"])
    span = time_b - time_a
    if span < 3 * step_s:
        return {"status": "not_run", "reason": f"pair spans {span:.0f} s; need at least three ~{step_s:.0f} s samples",
                "cadence_s": step_s, "threshold_px": threshold_px}
    cadence = max(float(step_s), span / (max_samples - 1))
    times = [time_a]
    while times[-1] + cadence * 0.5 < time_b:
        times.append(times[-1] + cadence)
    if time_b - times[-1] < cadence * 0.5:
        times[-1] = time_b
    else:
        times.append(time_b)
    inside = [item for item in candidates if time_a - 1.0 <= item["time_unix"] <= time_b + 1.0]
    if len(inside) < len(times):
        return {"status": "not_run", "reason": "not enough original frames inside the pair interval",
                "cadence_s": cadence, "threshold_px": threshold_px}
    samples, skipped = [], []
    def _nearest(target):
        return min(inside, key=lambda item: abs(item["time_unix"] - target))
    chosen, used = [], set()
    for target in times:
        item = _nearest(target)
        if item["name"] in used:
            continue
        used.add(item["name"])
        chosen.append(item)
    for item in chosen:
        try:
            plane = load_frame_pixels(item, downsample=downsample)
        except (ValueError, OSError) as exc:
            skipped.append({"name": item["name"], "reason": str(exc)})
            continue
        samples.append({"name": item["name"], "time_unix": item["time_unix"], "plane": plane})
    if len(samples) < 4:
        return {"status": "not_run", "reason": "fewer than four usable samples", "cadence_s": cadence,
                "threshold_px": threshold_px, "skipped": skipped}
    stack = np.stack([sample["plane"] for sample in samples])
    stack -= np.median(stack, axis=0)             # fixed-pattern removal (hot pixels)
    increments = []
    for index in range(1, len(stack)):
        dy, dx, peak = phase_correlation_shift(stack[index - 1], stack[index])
        intervals = samples[index]["time_unix"] - samples[index - 1]["time_unix"]
        increments.append({"index": index, "from": samples[index - 1]["name"], "to": samples[index]["name"],
                           "interval_s": intervals, "shift_x_px": dx * downsample, "shift_y_px": dy * downsample,
                           "peak": peak})
    times_rel = np.array([sample["time_unix"] - samples[0]["time_unix"] for sample in samples])
    positions = np.zeros((len(samples), 2), dtype=np.float64)
    for index, increment in enumerate(increments, start=1):
        positions[index] = positions[index - 1] + [increment["shift_x_px"], increment["shift_y_px"]]
    fit = robust_line(times_rel, positions)
    increments_xy = np.array([[item["shift_x_px"], item["shift_y_px"]] for item in increments])
    # A step is a sudden extra displacement between two consecutive samples: the
    # interval's increment departs from the local median of its neighbours. The
    # smooth part (drift curvature, field rotation, wind jitter shared by
    # neighbours) is captured by that local baseline, and the threshold adapts to
    # the local scatter so a windy jittery run is not reported as a chain of
    # jumps: a step must exceed both threshold_px and 3x the robust scatter.
    deviations = []
    for index in range(len(increments_xy)):
        neighbours = [increments_xy[other] for other in range(max(0, index - 2), min(len(increments_xy), index + 3))
                      if other != index]
        if len(neighbours) < 2:
            deviations.append(np.zeros(2))
            continue
        deviations.append(increments_xy[index] - np.median(np.array(neighbours), axis=0))
    deviations = np.array(deviations)
    magnitudes = np.hypot(deviations[:, 0], deviations[:, 1])
    jitter_scale = float(1.4826 * float(np.median(magnitudes)))
    effective_threshold = max(float(threshold_px), JUMP_ADAPTIVE_SIGMA * jitter_scale)
    steps = []
    for index in range(len(increments_xy)):
        if magnitudes[index] > effective_threshold:
            steps.append({"index": index, "from": increments[index]["from"], "to": increments[index]["to"],
                          "time_utc": iso_utc(samples[index + 1]["time_unix"]),
                          "step_x_px": float(deviations[index][0]), "step_y_px": float(deviations[index][1]),
                          "magnitude_px": float(magnitudes[index])})
    result = {
        "status": "fail" if steps else "pass",
        "reason": ("position step(s) detected between the two frames; choose frames on the same side of the jump"
                   if steps else f"no step above {effective_threshold:.0f} px (interval-to-interval scatter "
                                 f"{jitter_scale:.0f} px)"),
        "cadence_s": cadence,
        "downsample": downsample,
        "threshold_px": threshold_px,
        "jitter_scale_px": jitter_scale,
        "effective_threshold_px": effective_threshold,
        "max_deviation_px": float(magnitudes.max()) if len(magnitudes) else None,
        "samples": [{"name": sample["name"], "time_utc": iso_utc(sample["time_unix"])} for sample in samples],
        "skipped": skipped,
        "increments": increments,
        "total_shift_px": positions[-1].tolist(),
        "drift_residual_px": fit["residuals"].tolist(),
        "steps": steps,
        "estimator": f"local_median_increment_baseline ({fit['estimator']} fit kept as residual reference)",
    }
    return result


def geometry_from_file(path):
    """Load the stored base geometry, or None when the user has not provided one yet."""
    path = Path(path)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"{path}: unreadable platform geometry JSON: {exc}") from exc
    fields = data.get("fields")
    if not isinstance(fields, dict):
        raise ValueError(f"{path}: missing 'fields' object")
    values = {}
    for key in ("l_az_mm", "l_alt_mm"):
        field = fields.get(key)
        if not isinstance(field, dict):
            raise ValueError(f"{path}: missing field {key}")
        value = _number(field.get("value"), f"{path} {key}")
        if value <= 0:
            raise ValueError(f"{path}: {key} must be positive")
        values[key] = value
    feet = fields.get("feet_adjustable")
    if not isinstance(feet, dict) or feet.get("value") not in (True, False, "unknown"):
        raise ValueError(f"{path}: missing or invalid field feet_adjustable")
    return {"path": str(path), "schema_version": data.get("schema_version"),
            "l_az_mm": values["l_az_mm"], "l_alt_mm": values["l_alt_mm"],
            "feet_adjustable": feet["value"],
            "source": ", ".join(str(fields.get(key, {}).get("source", "")) for key in
                                ("l_az_mm", "l_alt_mm", "feet_adjustable")),
            "updated_utc": data.get("updated_utc")}


def store_geometry(path, *, l_az_mm, l_alt_mm, feet_adjustable, source, update=False):
    """Create the user-supplied geometry JSON; refuse to replace one without --geometry-update."""
    path = Path(path)
    l_az_mm = _number(l_az_mm, "L_az")
    l_alt_mm = _number(l_alt_mm, "L_alt")
    if l_az_mm <= 0 or l_alt_mm <= 0:
        raise ValueError("L_az and L_alt must be positive lengths in mm")
    if feet_adjustable not in (True, False, "unknown"):
        raise ValueError("feet adjustable must be yes, no or unknown")
    if path.exists() and not update:
        raise ValueError(f"{path} already exists; pass --geometry-update to replace it, or omit the geometry "
                         "flags to reuse the stored values")
    now = iso_utc(datetime.now(timezone.utc).timestamp())
    data = {
        "schema_version": 1,
        "tool": "platesolve_alignment",
        "updated_utc": now,
        "fields": {
            "l_az_mm": {"name": "horizontal distance from the south pivot to the azimuth reference foot",
                        "value": l_az_mm, "unit": "mm", "basis": "reported", "source": source},
            "l_alt_mm": {"name": "north-south distance between the south support and the north feet line",
                         "value": l_alt_mm, "unit": "mm", "basis": "reported", "source": source},
            "feet_adjustable": {"name": "are the platform feet adjustable",
                                "value": feet_adjustable, "unit": "boolean", "basis": "reported", "source": source},
        },
        "conventions": {
            "azimuth": "prior az angle error positive = platform axis points west of the celestial pole; "
                       "correction swings the north end of the base east (a clockwise turn seen from above) "
                       "by L_az * tan(angle)",
            "altitude": "prior alt error positive = axis points too high; correction lowers the north end by "
                        "L_alt * tan(angle)",
        },
        "notes": "User-supplied base geometry for converting angular errors into foot movements; not a "
                 "certification of as-built geometry.",
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return geometry_from_file(path)


def physical_correction(axis, geometry):
    """Foot-movement corrections (mm, plain-word directions) from the angular errors."""
    l_az = float(geometry["l_az_mm"])
    l_alt = float(geometry["l_alt_mm"])
    feet = geometry["feet_adjustable"]
    az_angle = float(axis["az_error_angle_deg_west"])
    az_sky = float(axis["az_error_sky_deg_west"])
    altitude = float(axis["alt_error_deg"])
    az_mm_full = l_az * math.tan(math.radians(az_angle))
    alt_mm_full = l_alt * math.tan(math.radians(altitude))
    az_half = abs(az_angle) > HALF_CORRECTION_THRESHOLD_DEG
    alt_half = abs(altitude) > HALF_CORRECTION_THRESHOLD_DEG

    def _direction(angle, positive, negative):
        if abs(angle) < 1e-9:
            return "no movement needed"
        return positive if angle > 0 else negative

    azimuth_direction = _direction(
        az_angle,
        f"axis points {abs(az_sky):.2f} deg west of the pole: swing the north end of the base EAST by "
        f"{abs(az_mm_full if not az_half else az_mm_full / 2.0):.0f} mm about the south pivot "
        f"(turn the base clockwise as seen from above)",
        f"axis points {abs(az_sky):.2f} deg east of the pole: swing the north end of the base WEST by "
        f"{abs(az_mm_full if not az_half else az_mm_full / 2.0):.0f} mm about the south pivot "
        f"(turn the base anticlockwise as seen from above)")
    altitude_direction = _direction(
        altitude,
        f"axis is too high by {abs(altitude):.2f} deg: LOWER the north end by "
        f"{abs(alt_mm_full if not alt_half else alt_mm_full / 2.0):.0f} mm",
        f"axis is too low by {abs(altitude):.2f} deg: RAISE the north end by "
        f"{abs(alt_mm_full if not alt_half else alt_mm_full / 2.0):.0f} mm")
    if feet is False:
        shim_note = ("feet are not adjustable: change the north support height with shims or a new shim stack, "
                     "then re-measure")
    elif feet is True:
        shim_note = "use the adjustable feet for the height change, then re-measure"
    else:
        shim_note = "feet adjustability unknown: establish it before applying the height change"
    correction = {
        "geometry": dict(geometry),
        "azimuth": {
            "angle_error_deg_west": az_angle,
            "angle_error_on_sky_deg_west": az_sky,
            "l_az_mm": l_az,
            "full_mm": az_mm_full,
            "apply_mm": abs(az_mm_full / 2.0 if az_half else az_mm_full),
            "half_applied": az_half,
            "direction": azimuth_direction,
        },
        "altitude": {
            "error_deg_positive_too_high": altitude,
            "l_alt_mm": l_alt,
            "full_mm": alt_mm_full,
            "apply_mm": abs(alt_mm_full / 2.0 if alt_half else alt_mm_full),
            "half_applied": alt_half,
            "direction": altitude_direction,
            "feet_note": shim_note,
        },
        "procedure": [
            "apply ONE correction, re-measure with a new slew pair, then iterate",
            "corrections over 2 deg are applied at about half and re-measured (already reflected in apply_mm)",
            f"target total error under {TARGET_TOTAL_ERROR_DEG:.1f} deg; it is fine to stop there",
            "mark the corrected foot positions on the floor with tape so the next session starts aligned",
        ],
    }
    return correction


def _check(identifier, label, status, detail):
    return {"id": identifier, "label": label, "status": status, "detail": detail}


def _scale_checks(scale_a, scale_b, expected):
    details = []
    failed = False
    for label, scale in (("frame A", scale_a), ("frame B", scale_b)):
        relative = abs(scale - expected) / expected
        details.append(f"{label} scale {scale:.4f}\"/px differs from {expected:.4f}\"/px by {100 * relative:.3f}%")
        failed = failed or relative > SCALE_TOLERANCE
    pair_relative = abs(scale_a - scale_b) / (0.5 * (scale_a + scale_b))
    details.append(f"frame scales differ by {100 * pair_relative:.3f}%")
    failed = failed or pair_relative > SCALE_TOLERANCE
    return _check("scales", "plate scales", "fail" if failed else "pass",
                  "; ".join(details) + f" (tolerance {100 * SCALE_TOLERANCE:.1f}%)")


def _scale_checks_three(entries, expected):
    """Plate-scale check over any number of labelled frames (used by the three-frame mode)."""
    details = []
    failed = False
    scales = []
    for label, scale in entries:
        relative = abs(scale - expected) / expected
        details.append(f"frame {label} scale {scale:.4f}\"/px differs from {expected:.4f}\"/px by {100 * relative:.3f}%")
        failed = failed or relative > SCALE_TOLERANCE
        scales.append(scale)
    span_relative = (max(scales) - min(scales)) / (sum(scales) / len(scales))
    details.append(f"frame scales span {100 * span_relative:.3f}%")
    failed = failed or span_relative > SCALE_TOLERANCE
    return _check("scales", "plate scales", "fail" if failed else "pass",
                  "; ".join(details) + f" (tolerance {100 * SCALE_TOLERANCE:.1f}%)")


def _solve_frame_checks(frames):
    """ASTAP-warning and detected-star checks shared by the two- and three-frame runs."""
    checks = []
    problems = [(label, frame["wcs"].get("astap_warning"))
                for label, frame in frames
                if frame["wcs"].get("astap_warning")]
    if problems:
        # 2026-10-12 validation: with 11-24 detected stars ASTAP returned wrong
        # solutions (3.03"/px, 0.449"/px) flagged only by an "inexact scale!"
        # WARNING in the .ini; such a solve must not be trusted.
        checks.append(_check("astap_warning", "ASTAP solve warning", "fail",
                             "; ".join(f"frame {label}: {text}" for label, text in problems)))

    star_counts = [(label, frame["solve"].get("detected_stars"))
                   for label, frame in frames
                   if isinstance(frame.get("solve"), dict)]
    if star_counts:
        counts = [count for _, count in star_counts if count is not None]
        if not counts:
            checks.append(_check("detected_stars", "detected star count", "warn",
                                 "the solver did not report its star count on stdout; verify at least 30 "
                                 "detectable stars in each frame (below ~19 solves are unreliable)"))
        else:
            worst = min(counts)
            worst_label = [label for label, count in star_counts if count == worst][0]
            status = "pass" if worst >= 30 else ("warn" if worst >= 19 else "fail")
            checks.append(_check("detected_stars", "detected star count", status,
                                 f"frame {worst_label} selected {worst} stars for the solve (gate: below 19 "
                                 "unreliable and a failure; 30 or more recommended)"))
    return checks


def _wcs_sign_check(frame_a, frame_b, *, predicted_shift, measured_shift=None,
                    sign_attested=None, sign_tolerance_px=None):
    """The one-per-camera WCS sign check on one pair (returns check, measured_shift)."""
    tolerance = sign_tolerance_px if sign_tolerance_px is not None else max(
        SIGN_CHECK_MIN_TOLERANCE_PX, SIGN_CHECK_RELATIVE_TOLERANCE * math.hypot(*predicted_shift))
    if measured_shift is None and frame_a.get("path") and frame_b.get("path"):
        try:
            measured_shift = measure_frame_shift(frame_a, frame_b, predicted_shift)
        except (ValueError, OSError) as exc:
            measured_shift = {"error": str(exc)}
    if isinstance(measured_shift, dict) and "measured_px" in measured_shift:
        delta_x = measured_shift["measured_px"][0] - predicted_shift[0]
        delta_y = measured_shift["measured_px"][1] - predicted_shift[1]
        delta = math.hypot(delta_x, delta_y)
        if delta <= tolerance and not measured_shift.get("alias_risk"):
            status = "pass"
            detail = (f"predicted shift ({predicted_shift[0]:.1f}, {predicted_shift[1]:.1f}) px vs measured "
                      f"({measured_shift['measured_px'][0]:.1f}, {measured_shift['measured_px'][1]:.1f}) px "
                      f"(delta {delta:.1f} px, tolerance {tolerance:.1f} px)")
        else:
            status = "fail"
            detail = (f"predicted shift ({predicted_shift[0]:.1f}, {predicted_shift[1]:.1f}) px does not match the "
                      f"measured cross-correlation ({measured_shift['measured_px'][0]:.1f}, "
                      f"{measured_shift['measured_px'][1]:.1f}) px (delta {delta:.1f} px, tolerance {tolerance:.1f} px"
                      + ("; correlation aliasing risk" if measured_shift.get("alias_risk") else "") +
                      "); stop and re-check the camera orientation and the log-to-WCS sign mapping")
        check = _check("wcs_sign", "WCS sign check", status, detail)
    elif isinstance(measured_shift, dict) and "error" in measured_shift:
        check = _check("wcs_sign", "WCS sign check", "fail",
                       f"cannot measure the star shift ({measured_shift['error']}); supply both original "
                       "frames or attest a previously verified sign check")
    elif sign_attested and str(sign_attested).strip():
        check = _check("wcs_sign", "WCS sign check", "pass",
                       f"not re-measured (no pixels): user attestation '{sign_attested}'")
    else:
        check = _check("wcs_sign", "WCS sign check", "fail",
                       "no pixels available to verify the WCS sign; supply both original frames, or attest "
                       "with --sign-attested once per camera/orientation")
    return check, measured_shift


def run_alignment(*, mode, frame_a, frame_b, site=None, commanded_slew_deg=None,
                  marked_travel_deg=MARKED_TRAVEL_DEG_DEFAULT,
                  marked_travel_source=MARKED_TRAVEL_SOURCE_DEFAULT,
                  slew_within_marks_confirmed=None, active_steps_per_degree=None, active_source=None,
                  geometry=None, sign_attested=None, sign_tolerance_px=None, jump=None,
                  predicted_shift=None, measured_shift=None, extra_assumptions=()):
    """Evaluate one two-frame alignment pair and return labelled results.

    ``frame_a``/``frame_b`` carry: name, path (optional), wcs, wcs_source,
    time_unix, time_utc, exposure_s (optional), width, height. Image-based
    checks use ``path``; when it is missing, ``sign_attested`` must carry the
    user's attestation that the WCS sign was already verified for this camera
    and orientation.
    """
    if mode not in ("slew", "tracking"):
        raise ValueError("mode must be 'slew' or 'tracking'")
    site = dict(SITE_DEFAULTS if site is None else site)
    for key in ("lat_deg", "lon_deg", "height_m"):
        site[key] = _number(site[key], f"site {key}")
    for frame, label in ((frame_a, "A"), (frame_b, "B")):
        if "wcs" not in frame or "time_unix" not in frame:
            raise ValueError(f"frame {label}: WCS and frame time are required")
    if float(frame_a["time_unix"]) == float(frame_b["time_unix"]):
        raise ValueError("frame A and frame B have the same time; the pair interval is zero")
    if float(frame_b["time_unix"]) < float(frame_a["time_unix"]):
        raise ValueError("frame B is earlier than frame A; keep the capture order")

    computed = rotation_and_axis(frame_a["wcs"], frame_a["time_unix"], frame_b["wcs"], frame_b["time_unix"], site)
    computed["axis_uncertainty_deg"] = axis_uncertainty_deg(computed["theta_deg"])
    ratio = rate_ratio(computed["theta_deg"], computed["interval_s"]) if mode == "tracking" else None

    centre = [float(frame_a["wcs"]["crpix"][0]), float(frame_a["wcs"]["crpix"][1])]
    if predicted_shift is None:
        predicted_shift = predicted_shift_px(frame_a["wcs"], frame_b["wcs"], [centre])[0].tolist()

    checks = [_scale_checks(frame_a["wcs"]["scale_arcsec_px"], frame_b["wcs"]["scale_arcsec_px"],
                            CAMERA_DEFAULTS["expected_scale_arcsec_px"])]
    checks.extend(_solve_frame_checks([("A", frame_a), ("B", frame_b)]))

    if mode == "slew":
        if commanded_slew_deg is not None:
            deviation = abs(computed["theta_deg"] - abs(float(commanded_slew_deg))) / abs(float(commanded_slew_deg))
            status = "pass" if deviation <= SLEW_MATCH_TOLERANCE else "fail"
            checks.append(_check("theta_vs_commanded", "theta plausibility", status,
                                 f"theta {computed['theta_deg']:.3f} deg vs commanded {float(commanded_slew_deg):.3f} deg "
                                 f"({100 * deviation:.1f}% deviation; tolerance {100 * SLEW_MATCH_TOLERANCE:.0f}%)"))
        else:
            checks.append(_check("theta_vs_commanded", "theta plausibility", "fail",
                                 "slew mode needs the commanded slew to check theta"))
        if computed["theta_deg"] < THETA_WARN_SLEW_DEG:
            checks.append(_check("theta_large_enough", "theta large enough", "warn",
                                 f"theta {computed['theta_deg']:.2f} deg < {THETA_WARN_SLEW_DEG:.0f} deg: the "
                                 f"axis uncertainty of about 1'/theta grows past {axis_uncertainty_deg(computed['theta_deg']) * 60:.0f}'"))
        lo, hi = SLEW_INTERVAL_WARN_S
        if not (lo <= computed["interval_s"] <= hi):
            checks.append(_check("slew_interval", "frame spacing", "warn",
                                 f"frames are {computed['interval_s']:.0f} s apart; {lo:.0f}-{hi:.0f} s is the "
                                 "expected slew-pair spacing"))
    else:
        if computed["interval_s"] < TRACKING_MIN_INTERVAL_S:
            checks.append(_check("tracking_interval", "pair separation", "warn",
                                 f"frames are {computed['interval_s']:.0f} s apart; a 10 min pair is only 2.5 deg "
                                 f"(about {axis_uncertainty_deg(2.5) * 60:.0f}' axis uncertainty from 1' attitude "
                                 "noise), so 20-30 min is recommended"))
        if ratio is not None and not (0.8 <= ratio <= 1.3):
            checks.append(_check("rate_ratio_range", "rate ratio", "warn",
                                 f"rate ratio {ratio:.3f} is far from 1.0; check for extra motion or a severe "
                                 "misalignment before trusting it"))
        checks.append(_check("tracking_rough", "tracking-pair roughness", "warn",
                             "a tracking pair gives a rough axis estimate (stray motion of a few arcminutes over "
                             "a few degrees of rotation shifts the axis by degrees); prefer a slew pair before "
                             "physical corrections"))

    pole = computed["pole_error_deg"]
    checks.append(_check("axis_from_pole", "axis distance from pole", "pass" if pole <= AXIS_FROM_POLE_LIMIT_DEG else "fail",
                         f"axis is {pole:.2f} deg from the pole (limit {AXIS_FROM_POLE_LIMIT_DEG:.0f} deg)"))

    sign_check, measured_shift = _wcs_sign_check(frame_a, frame_b, predicted_shift=predicted_shift,
                                                 measured_shift=measured_shift, sign_attested=sign_attested,
                                                 sign_tolerance_px=sign_tolerance_px)
    checks.append(sign_check)

    if mode == "tracking" and jump is not None:
        if jump.get("status") == "fail":
            threshold = jump.get("effective_threshold_px", jump.get("threshold_px"))
            checks.append(_check("tracking_steps", "tracking jump check", "fail",
                                 f"{len(jump.get('steps', []))} position step(s) above {threshold:g} px "
                                 "inside the pair; choose frames on the same side of the jump"))
        elif jump.get("status") == "pass":
            checks.append(_check("tracking_steps", "tracking jump check", "pass", str(jump.get("reason"))))
        else:
            checks.append(_check("tracking_steps", "tracking jump check", "warn", str(jump.get("reason"))))

    travel = None
    if mode == "slew":
        travel = travel_check(commanded_slew_deg, marked_travel_deg=marked_travel_deg,
                              marked_travel_source=marked_travel_source,
                              confirmed_within_marks=slew_within_marks_confirmed)
        travel_status = {"pass": "pass", "warn": "warn", "refused": "fail"}[travel["status"]]
        checks.append(_check("travel", "travel safety", travel_status,
                             "; ".join(travel["advice"]) if travel_status != "pass"
                             else (f"commanded {travel['commanded_slew_deg']:.2f} deg inside the marked "
                                   f"{travel['marked_travel_deg']:.2f} deg interval")))

    failed = [check for check in checks if check["status"] == "fail"]
    status = "fail" if failed else "ok"

    assumptions = [
        {"label": "site", "detail": f"latitude {site['lat_deg']} deg, longitude {site['lon_deg']} deg, "
                                    f"height {site['height_m']} m", "source": site.get("source", "user-supplied")},
        {"label": "camera expectation", "detail": f"expected scale {CAMERA_DEFAULTS['expected_scale_arcsec_px']}\"/px "
                                                   f"and {CAMERA_DEFAULTS['width']}x{CAMERA_DEFAULTS['height']} px for "
                                                   "log-line CRPIX", "source": CAMERA_DEFAULTS["source"]},
        {"label": "attitude noise", "detail": f"about {ATTITUDE_NOISE_ARCMIN:.0f}' per attitude",
         "source": "2026-10-10 tool prompt"},
        {"label": "no refraction", "detail": "attitudes use HADec without refraction at the frame times",
         "source": "2026-10-10 tool prompt"},
    ]
    solver_used = next((frame["solve"] for frame in (frame_a, frame_b) if isinstance(frame.get("solve"), dict)), None)
    if solver_used:
        version = solver_used.get("solver_version")
        assumptions.append({"label": "ASTAP", "detail": f"binary {solver_used.get('solver', 'unrecorded')}"
                                                         + (f" version {version}" if version else "")
                                                         + f", database {ASTAP_DATABASE_DIR}",
                            "source": "this run's recorded solve command"})
    else:
        assumptions.append({"label": "ASTAP", "detail": f"no solve in this session; auto-detection prefers astap_cli "
                                                         f"and falls back to {ASTAP_BIN}, database "
                                                         f"{ASTAP_DATABASE_DIR}",
                            "source": "verified on this machine 2026-10-12"})
    assumptions.extend(dict(item) for item in extra_assumptions)
    if mode == "tracking":
        assumptions.append({"label": "rate scope", "detail": "rate ratio is local to the pair's travel position "
                                                             "(C4 drive-rate variation about +/-2.2%)",
                            "source": "C4 template model, user notes 2026-10-12"})

    correction = None
    withheld = None
    if geometry is None:
        withheld = "angular errors only: no base geometry supplied yet (--l-az-mm/--l-alt-mm/--feet-adjustable)"
        if mode == "slew":
            withheld += "; supply the two lengths once and they are stored for later runs"
    elif status == "fail":
        withheld = "correction withheld because a check failed; fix the failure and re-measure first"
    else:
        correction = physical_correction(computed, geometry)

    results = {
        "schema_version": SCHEMA_VERSION,
        "tool": "platesolve_alignment",
        "created_utc": iso_utc(datetime.now(timezone.utc).timestamp()),
        "mode": mode,
        "status": status,
        "frames": [
            {"label": "A", "name": frame_a.get("name"), "path": frame_a.get("path"),
             "source": frame_a.get("wcs_source", frame_a["wcs"].get("source")),
             "time_utc": frame_a.get("time_utc"), "exposure_s": frame_a.get("exposure_s"),
             "width": frame_a.get("width") or frame_a["wcs"].get("width"),
             "height": frame_a.get("height") or frame_a["wcs"].get("height"),
             "wcs": frame_a["wcs"], "solve": frame_a.get("solve")},
            {"label": "B", "name": frame_b.get("name"), "path": frame_b.get("path"),
             "source": frame_b.get("wcs_source", frame_b["wcs"].get("source")),
             "time_utc": frame_b.get("time_utc"), "exposure_s": frame_b.get("exposure_s"),
             "width": frame_b.get("width") or frame_b["wcs"].get("width"),
             "height": frame_b.get("height") or frame_b["wcs"].get("height"),
             "wcs": frame_b["wcs"], "solve": frame_b.get("solve")},
        ],
        "site": dict(site),
        "measured": {
            "interval_s": computed["interval_s"],
            "frame_scales_arcsec_px": [frame_a["wcs"]["scale_arcsec_px"], frame_b["wcs"]["scale_arcsec_px"]],
            "frame_shift_predicted_px": {"x": predicted_shift[0], "y": predicted_shift[1], "at": "image centre"},
            "frame_shift_measured_px": measured_shift,
            "jump_check": jump,
        },
        "computed": {
            "theta_deg": computed["theta_deg"],
            "sidereal_rotation_deg": computed["sidereal_rotation_deg"],
            "rate_ratio": ratio,
            "axis_ha_hours": computed["axis_ha_hours"],
            "axis_dec_deg": computed["axis_dec_deg"],
            "axis_unit_hadec": computed["axis_unit_hadec"],
            "pole_error_deg": computed["pole_error_deg"],
            "alt_error_deg": computed["alt_error_deg"],
            "az_error_sky_deg_west": computed["az_error_sky_deg_west"],
            "az_error_angle_deg_west": computed["az_error_angle_deg_west"],
            "axis_uncertainty_deg": computed["axis_uncertainty_deg"],
            "ut1": computed["ut1"],
        },
        "assumptions": assumptions,
        "checks": checks,
        "travel": travel,
        "rate_note": rate_note(ratio, active_steps_per_degree=active_steps_per_degree,
                               active_source=active_source) if mode == "tracking" else None,
        "correction": correction,
        "correction_withheld": withheld,
    }
    return results


def render_markdown(results):
    """The prompt's short table plus the pass/fail check list."""
    computed = results["computed"]
    frames = results["frames"]
    lines = [f"# Two-frame plate-solve alignment ({results['mode']} pair)", ""]
    lines += [f"Status: **{results['status'].upper()}**", ""]
    lines += ["| Field | Value |", "|---|---|",
              f"| Frame A | `{frames[0]['name']}` at {frames[0]['time_utc']} |",
              f"| Frame B | `{frames[1]['name']}` at {frames[1]['time_utc']} |",
              f"| Interval | {results['measured']['interval_s']:.1f} s |",
              f"| theta | {computed['theta_deg']:.3f} deg |",
              f"| UT1 | {computed['ut1']['basis']} ({computed['ut1']['prediction_age_days']:.0f} d past the last measured "
              f"IERS day {computed['ut1']['iers_last_measured_utc'][:10]}) |"]
    if results["mode"] == "tracking":
        lines.append(f"| Rate ratio | {computed['rate_ratio']:.4f} (vs {SIDEREAL_RATE_ARCSEC_S}\"/s sidereal) |")
    lines += [f"| Axis HA | {computed['axis_ha_hours']:+.3f} h |",
              f"| Axis Dec | {computed['axis_dec_deg']:+.3f} deg |",
              f"| Total pole error | {computed['pole_error_deg']:.2f} deg "
              f"(+/- {computed['axis_uncertainty_deg'] * 60:.1f}' from theta) |",
              f"| Altitude error | {computed['alt_error_deg']:+.2f} deg "
              f"({'too high' if computed['alt_error_deg'] >= 0 else 'too low'}) |",
              f"| Azimuth error | {computed['az_error_sky_deg_west']:+.2f} deg on the sky "
              f"({'west' if computed['az_error_sky_deg_west'] >= 0 else 'east'} of the pole), "
              f"{computed['az_error_angle_deg_west']:+.2f} deg as an angle |"]
    correction = results.get("correction")
    if correction:
        az = correction["azimuth"]
        alt = correction["altitude"]
        lines += [f"| Azimuth fix | {az['direction']} (L_az {az['l_az_mm']:.0f} mm; full {abs(az['full_mm']):.1f} mm"
                  + (", half applied)" if az["half_applied"] else ")") + " |",
                  f"| Altitude fix | {alt['direction']} (L_alt {alt['l_alt_mm']:.0f} mm; full {abs(alt['full_mm']):.1f} mm"
                  + (", half applied)" if alt["half_applied"] else ")") + " |"]
    elif results.get("correction_withheld"):
        lines.append(f"| Physical correction | withheld: {results['correction_withheld']} |")
    lines += ["", "## Checks", ""]
    for check in results["checks"]:
        lines.append(f"- **{check['status'].upper()}** {check['label']}: {check['detail']}")
    note = results.get("rate_note")
    if note:
        if note.get("conditional_steps_per_degree"):
            suggestion = note["conditional_steps_per_degree"]
            lines += ["", f"Conditional local steps/degree note: {suggestion['detail']}. "
                          f"{suggestion['requires']}"]
        else:
            lines += ["", f"Steps/degree note withheld: {note['withheld']}"]
    if correction:
        lines += ["", "## Procedure", ""] + [f"- {item}" for item in correction["procedure"]]
    if results["mode"] == "tracking":
        lines += ["", "Tracking pairs are rough (+/-1-2 deg axis); prefer a slew pair before physical corrections."]
    lines += ["", "Every value above is labelled in `results.json` under `measured`, `computed` and `assumptions`."]
    return "\n".join(lines) + "\n"


def run_three_frame_alignment(*, mode, frame_a, frame_b, frame_c, site=None, commanded_slew_deg=None,
                              marked_travel_deg=MARKED_TRAVEL_DEG_DEFAULT,
                              marked_travel_source=MARKED_TRAVEL_SOURCE_DEFAULT,
                              slew_within_marks_confirmed=None, active_steps_per_degree=None,
                              active_source=None, geometry=None, sign_attested=None,
                              sign_tolerance_px=None, jump=None, measured_shift=None,
                              extra_assumptions=()):
    """Evaluate one three-frame alignment triplet (A, B, C) and return labelled results.

    Frames carry the same fields as in :func:`run_alignment`; their times must be in
    capture order. The third frame adds two things on top of the pairwise two-frame
    computation: a consistency verdict over the pairwise axes, a joint rotation-vector
    fit and a roll-independent small-circle fit (see the estimator docstrings), and the
    roll-independent cross-check itself. For slew mode ``commanded_slew_deg`` is the
    FULL A->C span and the travel check covers that span.
    """
    if mode not in ("slew", "tracking"):
        raise ValueError("mode must be 'slew' or 'tracking'")
    site = dict(SITE_DEFAULTS if site is None else site)
    for key in ("lat_deg", "lon_deg", "height_m"):
        site[key] = _number(site[key], f"site {key}")
    labelled_frames = [("A", frame_a), ("B", frame_b), ("C", frame_c)]
    for label, frame in labelled_frames:
        if "wcs" not in frame or "time_unix" not in frame:
            raise ValueError(f"frame {label}: WCS and frame time are required")
    times = [float(frame["time_unix"]) for _, frame in labelled_frames]
    if not (times[0] < times[1] < times[2]):
        raise ValueError("three-frame mode needs three distinct frame times in capture order (A before B before C)")
    t_a, t_b, t_c = times
    attitude_a = attitude_matrix(frame_a["wcs"], t_a, site)
    attitude_b = attitude_matrix(frame_b["wcs"], t_b, site)
    attitude_c = attitude_matrix(frame_c["wcs"], t_c, site)

    pair_inputs = {
        "ab": ("A", "B", attitude_a, attitude_b, t_a, t_b),
        "bc": ("B", "C", attitude_b, attitude_c, t_b, t_c),
        "ac": ("A", "C", attitude_a, attitude_c, t_a, t_c),
    }
    pairs = {}
    for key, (first_label, second_label, first_attitude, second_attitude, first_t, second_t) in pair_inputs.items():
        theta, axis = rotation_theta_axis(first_attitude, second_attitude)
        pairs[key] = {
            "frames": [first_label, second_label],
            "theta_deg": theta,
            "interval_s": second_t - first_t,
            "sidereal_rotation_deg": (second_t - first_t) * SIDEREAL_RATE_ARCSEC_S / 3600.0,
            "axis_uncertainty_deg": axis_uncertainty_deg(theta),
            "rate_ratio": rate_ratio(theta, second_t - first_t) if mode == "tracking" else None,
            "ut1": ut1_basis(max(first_t, second_t)),
            **_axis_hadec_fields(axis, 0.5 * (first_t + second_t), site),
        }

    joint = joint_axis_fit([(pairs[key]["theta_deg"], pairs[key]["axis_unit_hadec_signed"])
                            for key in ("ab", "bc", "ac")])
    joint.update(_axis_hadec_fields(np.asarray(joint["axis_unit"]), 0.5 * (t_a + t_c), site))
    theta_rad_squares = sum(math.radians(pairs[key]["theta_deg"]) ** 2 for key in pairs)
    joint["axis_uncertainty_deg"] = (ATTITUDE_NOISE_ARCMIN / 60.0) / math.sqrt(theta_rad_squares)
    joint["interval_s"] = t_c - t_a
    joint["sidereal_rotation_deg"] = (t_c - t_a) * SIDEREAL_RATE_ARCSEC_S / 3600.0
    joint["pair_axis_residuals_deg"] = {
        key: axis_separation_deg(joint["axis_unit_hadec_signed"], pairs[key]["axis_unit_hadec_signed"])
        for key in pairs}

    circle = circle_fit_axis(np.array([attitude_a[:, 2], attitude_b[:, 2], attitude_c[:, 2]]))
    circle.update(_axis_hadec_fields(np.asarray(circle["axis_unit"]), 0.5 * (t_a + t_c), site))
    circle["separation_from_joint_deg"] = axis_separation_deg(circle["axis_unit_hadec_signed"],
                                                              joint["axis_unit_hadec_signed"])

    track_direction = np.asarray(circle["track_unit"], dtype=np.float64)
    radial_direction = np.asarray(circle["radial_unit"], dtype=np.float64)
    estimates = [
        ("pair_ab", pairs["ab"]["axis_unit_hadec_signed"], pairs["ab"]["axis_uncertainty_deg"],
         pairs["ab"]["axis_uncertainty_deg"]),
        ("pair_bc", pairs["bc"]["axis_unit_hadec_signed"], pairs["bc"]["axis_uncertainty_deg"],
         pairs["bc"]["axis_uncertainty_deg"]),
        ("pair_ac", pairs["ac"]["axis_unit_hadec_signed"], pairs["ac"]["axis_uncertainty_deg"],
         pairs["ac"]["axis_uncertainty_deg"]),
        ("joint", joint["axis_unit_hadec_signed"], joint["axis_uncertainty_deg"], joint["axis_uncertainty_deg"]),
        ("circle", circle["axis_unit_hadec_signed"], circle["sigma_track_deg"], circle["sigma_radial_deg"]),
    ]
    comparisons = []
    for (id_one, axis_one, sigma_one_track, sigma_one_radial), \
            (id_two, axis_two, sigma_two_track, sigma_two_radial) in itertools.combinations(estimates, 2):
        axis_one = np.asarray(axis_one, dtype=np.float64)
        axis_two = np.asarray(axis_two, dtype=np.float64)
        if float(np.dot(axis_one, axis_two)) < 0.0:
            axis_two = -axis_two
        delta = axis_one - axis_two
        separation = axis_separation_deg(axis_one, axis_two)
        separation_track = math.degrees(abs(float(np.dot(delta, track_direction))))
        separation_radial = math.degrees(abs(float(np.dot(delta, radial_direction))))
        bound_track = CONSISTENCY_GATE_SIGMA * math.hypot(sigma_one_track, sigma_two_track)
        bound_radial = CONSISTENCY_GATE_SIGMA * math.hypot(sigma_one_radial, sigma_two_radial)
        ratio_track = separation_track / bound_track if bound_track > 0.0 else float("inf")
        ratio_radial = separation_radial / bound_radial if bound_radial > 0.0 else float("inf")
        comparisons.append({
            "estimates": [id_one, id_two],
            "separation_deg": separation,
            "track": {"separation_deg": separation_track, "bound_deg": bound_track, "ratio": ratio_track},
            "radial": {"separation_deg": separation_radial, "bound_deg": bound_radial, "ratio": ratio_radial},
            "ratio": max(ratio_track, ratio_radial),
        })
    worst = max(comparisons, key=lambda item: item["ratio"])
    max_ratio = worst["ratio"]
    consistency_status = "pass" if max_ratio <= 1.0 else "fail"
    consistency = {
        "status": consistency_status,
        "max_ratio": max_ratio,
        "worst_comparison": worst["estimates"],
        "gate": (f"per-direction gate = {CONSISTENCY_GATE_SIGMA:g} * sqrt(sigma_i^2 + sigma_j^2) with "
                 f"sigma = {ATTITUDE_NOISE_ARCMIN:.0f}'/theta(rad) for the pair and joint axes and the plane-fit "
                 "propagation (track/radial) for the roll-independent circle fit; ratio = separation / bound; "
                 "the factor 2 keeps clean data from tripping on noise while a stray motion of a few arcminutes "
                 "over a few degrees of rotation exceeds it"),
        "comparisons": comparisons,
        "estimators": joint["estimator"] + "; " + circle["estimator"],
    }

    centre = [float(frame_a["wcs"]["crpix"][0]), float(frame_a["wcs"]["crpix"][1])]
    predicted_shift = predicted_shift_px(frame_a["wcs"], frame_b["wcs"], [centre])[0].tolist()

    checks = [_scale_checks_three([("A", frame_a["wcs"]["scale_arcsec_px"]),
                                   ("B", frame_b["wcs"]["scale_arcsec_px"]),
                                   ("C", frame_c["wcs"]["scale_arcsec_px"])],
                                  CAMERA_DEFAULTS["expected_scale_arcsec_px"])]
    checks.extend(_solve_frame_checks([("A", frame_a), ("B", frame_b), ("C", frame_c)]))

    if mode == "slew":
        if commanded_slew_deg is not None:
            deviation = abs(pairs["ac"]["theta_deg"] - abs(float(commanded_slew_deg))) / abs(float(commanded_slew_deg))
            status = "pass" if deviation <= SLEW_MATCH_TOLERANCE else "fail"
            checks.append(_check("theta_vs_commanded", "theta plausibility", status,
                                 f"theta A->C {pairs['ac']['theta_deg']:.3f} deg vs commanded full-span slew "
                                 f"{float(commanded_slew_deg):.3f} deg ({100 * deviation:.1f}% deviation; tolerance "
                                 f"{100 * SLEW_MATCH_TOLERANCE:.0f}%)"))
        else:
            checks.append(_check("theta_vs_commanded", "theta plausibility", "fail",
                                 "slew mode needs the commanded full-span slew to check theta"))
        if pairs["ac"]["theta_deg"] < THETA_WARN_SLEW_DEG:
            checks.append(_check("theta_large_enough", "theta large enough", "warn",
                                 f"theta A->C {pairs['ac']['theta_deg']:.2f} deg < {THETA_WARN_SLEW_DEG:.0f} deg: the "
                                 f"axis uncertainty of about 1'/theta grows past "
                                 f"{axis_uncertainty_deg(pairs['ac']['theta_deg']) * 60:.0f}'"))
        lo, hi = SLEW_INTERVAL_WARN_S
        for key in ("ab", "bc"):
            if not (lo <= pairs[key]["interval_s"] <= hi):
                checks.append(_check("slew_interval", "frame spacing", "warn",
                                     f"frames {pairs[key]['frames'][0]}-{pairs[key]['frames'][1]} are "
                                     f"{pairs[key]['interval_s']:.0f} s apart; {lo:.0f}-{hi:.0f} s is the expected "
                                     "slew-pair spacing"))
    else:
        span = pairs["ac"]["interval_s"]
        if span < TRACKING_MIN_INTERVAL_S:
            checks.append(_check("tracking_interval", "triplet separation", "warn",
                                 f"the triplet spans {span:.0f} s; a 10 min span is only 2.5 deg (about "
                                 f"{axis_uncertainty_deg(2.5) * 60:.0f}' pair-axis uncertainty from 1' attitude "
                                 "noise), so 20-30 min is recommended"))
        ratios = {key: pairs[key]["rate_ratio"] for key in pairs}
        out_of_range = [key for key, value in ratios.items() if not (0.8 <= value <= 1.3)]
        if out_of_range:
            checks.append(_check("rate_ratio_range", "rate ratio", "warn",
                                 "; ".join(f"{key} {ratios[key]:.3f}" for key in out_of_range)
                                 + " is far from 1.0; check for extra motion or a severe misalignment before "
                                 "trusting it"))
        spread = max(ratios.values()) - min(ratios.values())
        if spread > THREE_FRAME_RATE_SPREAD_WARN:
            checks.append(_check("rate_agreement", "per-pair rate agreement", "warn",
                                 f"the three pair rate ratios span {spread:.4f} "
                                 f"(ab {ratios['ab']:.4f}, bc {ratios['bc']:.4f}, ac {ratios['ac']:.4f}); the C4 drive "
                                 "rate is modelled to vary about +/-2.2% across the marked interval, so a larger "
                                 "spread indicates a local rate change or stray motion - report it, do not "
                                 "over-interpret a tracking triplet"))
        checks.append(_check("tracking_rough", "tracking-triplet roughness", "warn",
                             "a tracking triplet gives a rough axis estimate (stray motion of a few arcminutes over "
                             "a few degrees of rotation shifts the axis by degrees); prefer a slew triplet before "
                             "physical corrections"))

    pole = joint["pole_error_deg"]
    pair_poles = ", ".join(f"{key} {pairs[key]['pole_error_deg']:.2f} deg" for key in ("ab", "bc", "ac"))
    checks.append(_check("axis_from_pole", "axis distance from pole",
                         "pass" if pole <= AXIS_FROM_POLE_LIMIT_DEG else "fail",
                         f"joint axis is {pole:.2f} deg from the pole (limit {AXIS_FROM_POLE_LIMIT_DEG:.0f} deg); "
                         f"pair axes: {pair_poles}"))

    sign_check, measured_shift = _wcs_sign_check(frame_a, frame_b, predicted_shift=predicted_shift,
                                                 measured_shift=measured_shift, sign_attested=sign_attested,
                                                 sign_tolerance_px=sign_tolerance_px)
    checks.append(sign_check)

    if mode == "tracking" and jump is not None:
        if jump.get("status") == "fail":
            threshold = jump.get("effective_threshold_px", jump.get("threshold_px"))
            checks.append(_check("tracking_steps", "tracking jump check", "fail",
                                 f"{len(jump.get('steps', []))} position step(s) above {threshold:g} px "
                                 "inside the triplet; choose frames on the same side of the jump"))
        elif jump.get("status") == "pass":
            checks.append(_check("tracking_steps", "tracking jump check", "pass", str(jump.get("reason"))))
        else:
            checks.append(_check("tracking_steps", "tracking jump check", "warn", str(jump.get("reason"))))

    if consistency_status == "pass":
        checks.append(_check("three_frame_consistency", "three-frame axis consistency", "pass",
                             f"pairwise axes, the joint fit and the roll-independent circle fit agree within the "
                             f"noise bound (worst ratio {max_ratio:.2f}: {worst['estimates'][0]} vs "
                             f"{worst['estimates'][1]}, separation {worst['separation_deg']:.4f} deg)"))
    else:
        checks.append(_check("three_frame_consistency", "three-frame axis consistency", "fail",
                             f"non-platform motion or bad solve suspected: worst ratio {max_ratio:.2f} "
                             f"({worst['estimates'][0]} vs {worst['estimates'][1]}, separation "
                             f"{worst['separation_deg']:.4f} deg, track bound {worst['track']['bound_deg']:.4f} deg, "
                             f"radial bound {worst['radial']['bound_deg']:.4f} deg); pairwise axes, the joint fit and "
                             "the roll-independent circle fit disagree beyond the 1'/theta attitude-noise bound"))

    travel = None
    if mode == "slew":
        travel = travel_check(commanded_slew_deg, marked_travel_deg=marked_travel_deg,
                              marked_travel_source=marked_travel_source,
                              confirmed_within_marks=slew_within_marks_confirmed)
        travel_status = {"pass": "pass", "warn": "warn", "refused": "fail"}[travel["status"]]
        checks.append(_check("travel", "travel safety", travel_status,
                             ("; ".join(travel["advice"]) + " (full A->C span)") if travel_status != "pass"
                             else (f"commanded full-span {travel['commanded_slew_deg']:.2f} deg inside the marked "
                                   f"{travel['marked_travel_deg']:.2f} deg interval")))

    failed = [check for check in checks if check["status"] == "fail"]
    status = "fail" if failed else "ok"

    assumptions = [
        {"label": "site", "detail": f"latitude {site['lat_deg']} deg, longitude {site['lon_deg']} deg, "
                                    f"height {site['height_m']} m", "source": site.get("source", "user-supplied")},
        {"label": "camera expectation", "detail": f"expected scale {CAMERA_DEFAULTS['expected_scale_arcsec_px']}\"/px "
                                                   f"and {CAMERA_DEFAULTS['width']}x{CAMERA_DEFAULTS['height']} px for "
                                                   "log-line CRPIX", "source": CAMERA_DEFAULTS["source"]},
        {"label": "attitude noise", "detail": f"about {ATTITUDE_NOISE_ARCMIN:.0f}' per attitude",
         "source": "2026-10-10 tool prompt"},
        {"label": "no refraction", "detail": "attitudes use HADec without refraction at the frame times",
         "source": "2026-10-10 tool prompt"},
        {"label": "joint axis estimator", "detail": joint["estimator"],
         "source": "three-frame mode design, 2026-10-12"},
        {"label": "circle cross-check", "detail": circle["estimator"],
         "source": "three-frame mode design, 2026-10-12"},
        {"label": "consistency bound", "detail": consistency["gate"],
         "source": "three-frame mode design, 2026-10-12"},
    ]
    solver_used = next((frame["solve"] for _, frame in labelled_frames if isinstance(frame.get("solve"), dict)), None)
    if solver_used:
        version = solver_used.get("solver_version")
        assumptions.append({"label": "ASTAP", "detail": f"binary {solver_used.get('solver', 'unrecorded')}"
                                                         + (f" version {version}" if version else "")
                                                         + f", database {ASTAP_DATABASE_DIR}",
                            "source": "this run's recorded solve command"})
    else:
        assumptions.append({"label": "ASTAP", "detail": f"no solve in this session; auto-detection prefers astap_cli "
                                                         f"and falls back to {ASTAP_BIN}, database "
                                                         f"{ASTAP_DATABASE_DIR}",
                            "source": "verified on this machine 2026-10-12"})
    assumptions.extend(dict(item) for item in extra_assumptions)
    if mode == "tracking":
        assumptions.append({"label": "rate scope", "detail": "per-pair rate ratios are local to each pair's travel "
                                                             "position (C4 drive-rate variation about +/-2.2%); the "
                                                             "A->C ratio is the triplet's overall average",
                            "source": "C4 template model, user notes 2026-10-12"})

    correction = None
    withheld = None
    if geometry is None:
        withheld = "angular errors only: no base geometry supplied yet (--l-az-mm/--l-alt-mm/--feet-adjustable)"
        if mode == "slew":
            withheld += "; supply the two lengths once and they are stored for later runs"
    elif status == "fail":
        withheld = "correction withheld because a check failed; fix the failure and re-measure first"
    else:
        correction = physical_correction(joint, geometry)

    frame_records = []
    for label, frame in labelled_frames:
        frame_records.append({
            "label": label, "name": frame.get("name"), "path": frame.get("path"),
            "source": frame.get("wcs_source", frame["wcs"].get("source")),
            "time_utc": frame.get("time_utc"), "exposure_s": frame.get("exposure_s"),
            "width": frame.get("width") or frame["wcs"].get("width"),
            "height": frame.get("height") or frame["wcs"].get("height"),
            "wcs": frame["wcs"], "solve": frame.get("solve"),
        })

    results = {
        "schema_version": SCHEMA_VERSION,
        "tool": "platesolve_alignment",
        "three_frame": True,
        "created_utc": iso_utc(datetime.now(timezone.utc).timestamp()),
        "mode": mode,
        "status": status,
        "frames": frame_records,
        "site": dict(site),
        "measured": {
            "intervals_s": {key: pairs[key]["interval_s"] for key in pairs},
            "frame_scales_arcsec_px": [frame["wcs"]["scale_arcsec_px"] for _, frame in labelled_frames],
            "frame_shift_predicted_px": {"x": predicted_shift[0], "y": predicted_shift[1], "at": "image centre (A->B)"},
            "frame_shift_measured_px": measured_shift,
            "jump_check": jump,
            "centre_angles_deg": circle["centre_angles_deg"],
        },
        "computed": {
            "pairs": pairs,
            "joint": joint,
            "circle_fit": circle,
            "consistency": consistency,
        },
        "assumptions": assumptions,
        "checks": checks,
        "travel": travel,
        "rate_note": rate_note(pairs["ac"]["rate_ratio"], active_steps_per_degree=active_steps_per_degree,
                               active_source=active_source) if mode == "tracking" else None,
        "correction": correction,
        "correction_withheld": withheld,
    }
    if mode == "tracking":
        ratios = {key: pairs[key]["rate_ratio"] for key in pairs}
        results["computed"]["rate_ratios"] = ratios
        results["computed"]["rate_ratio_spread"] = max(ratios.values()) - min(ratios.values())
    return results


def render_three_frame_markdown(results):
    """Per-pair table plus the joint fit, roll-independent circle cross-check and consistency verdict."""
    computed = results["computed"]
    joint = computed["joint"]
    circle = computed["circle_fit"]
    consistency = computed["consistency"]
    lines = [f"# Three-frame plate-solve alignment ({results['mode']} triplet)", ""]
    lines += [f"Status: **{results['status'].upper()}**", ""]
    lines += ["| Frame | Name | Time (UTC) |", "|---|---|---|"]
    for frame in results["frames"]:
        lines.append(f"| {frame['label']} | `{frame['name']}` | {frame['time_utc']} |")
    lines += ["", f"Full span: {computed['pairs']['ac']['interval_s']:.1f} s (sidereal rotation "
                  f"{computed['pairs']['ac']['sidereal_rotation_deg']:.3f} deg); full-span rate ratio "
                  f"{computed['pairs']['ac']['rate_ratio']:.4f}." if results["mode"] == "tracking"
              else f"Full span: {computed['pairs']['ac']['interval_s']:.1f} s (sidereal rotation "
                   f"{computed['pairs']['ac']['sidereal_rotation_deg']:.3f} deg)."]
    lines += ["", "## Pairwise results", "",
              "| Pair | Interval s | theta deg | Rate ratio | Axis HA h | Axis Dec deg | Total error deg | +/- 1' rule deg |",
              "|---|---|---|---|---|---|---|---|"]
    for key in ("ab", "bc", "ac"):
        entry = computed["pairs"][key]
        ratio = f"{entry['rate_ratio']:.4f}" if entry.get("rate_ratio") is not None else "-"
        lines.append(f"| {entry['frames'][0]}->{entry['frames'][1]} | {entry['interval_s']:.1f} | "
                     f"{entry['theta_deg']:.3f} | {ratio} | {entry['axis_ha_hours']:+.3f} | "
                     f"{entry['axis_dec_deg']:+.3f} | {entry['pole_error_deg']:.2f} | "
                     f"{entry['axis_uncertainty_deg']:.4f} |")
    lines += ["", "## Joint least-squares axis fit", "",
              f"Estimator: {joint['estimator']}.", "",
              "| Quantity | Value |", "|---|---|",
              f"| Weighted mean pair angle | {joint['theta_weighted_mean_deg']:.3f} deg |",
              f"| Axis HA | {joint['axis_ha_hours']:+.3f} h |",
              f"| Axis Dec | {joint['axis_dec_deg']:+.3f} deg |",
              f"| Total pole error | {joint['pole_error_deg']:.2f} deg (+/- {joint['axis_uncertainty_deg'] * 60:.1f}' nominal) |",
              f"| Altitude error | {joint['alt_error_deg']:+.2f} deg "
              f"({'too high' if joint['alt_error_deg'] >= 0 else 'too low'}) |",
              f"| Azimuth error | {joint['az_error_sky_deg_west']:+.2f} deg on the sky "
              f"({'west' if joint['az_error_sky_deg_west'] >= 0 else 'east'} of the pole), "
              f"{joint['az_error_angle_deg_west']:+.2f} deg as an angle |",
              "| Pair-axis residuals | "
              + ", ".join(f"{key} {value * 60:.2f}'" for key, value in joint["pair_axis_residuals_deg"].items())
              + " |"]
    lines += ["", "## Roll-independent circle cross-check", "",
              f"Estimator: {circle['estimator']}.", "",
              "| Quantity | Value |", "|---|---|",
              f"| Small-circle radius | {circle['radius_deg']:.2f} deg |",
              f"| Axis HA | {circle['axis_ha_hours']:+.3f} h |",
              f"| Axis Dec | {circle['axis_dec_deg']:+.3f} deg |",
              f"| 1' sigma, along track / across arc | {circle['sigma_track_deg'] * 60:.2f}' / "
              f"{circle['sigma_radial_deg'] * 60:.2f}' |",
              f"| Separation from joint axis | {circle['separation_from_joint_deg']:.4f} deg |",
              f"| Centre-motion angles (A-B, B-C, A-C) | {circle['centre_angles_deg']['ab']:.3f}, "
              f"{circle['centre_angles_deg']['bc']:.3f}, {circle['centre_angles_deg']['ac']:.3f} deg |"]
    lines += ["", "## Consistency verdict", "",
              f"**{consistency['status'].upper()}** - worst ratio {consistency['max_ratio']:.2f}", "",
              f"Gate: {consistency['gate']}.", "",
              "| Estimates | Separation deg | Track sep deg | Track bound deg | Track ratio | Radial ratio |",
              "|---|---|---|---|---|---|"]
    for item in consistency["comparisons"]:
        lines.append(f"| {item['estimates'][0]} vs {item['estimates'][1]} | {item['separation_deg']:.4f} | "
                     f"{item['track']['separation_deg']:.4f} | {item['track']['bound_deg']:.4f} | "
                     f"{item['track']['ratio']:.2f} | {item['radial']['ratio']:.2f} |")
    correction = results.get("correction")
    if correction:
        az = correction["azimuth"]
        alt = correction["altitude"]
        lines += [f"| Azimuth fix | {az['direction']} (L_az {az['l_az_mm']:.0f} mm; full {abs(az['full_mm']):.1f} mm"
                  + (", half applied)" if az["half_applied"] else ")") + " |",
                  f"| Altitude fix | {alt['direction']} (L_alt {alt['l_alt_mm']:.0f} mm; full {abs(alt['full_mm']):.1f} mm"
                  + (", half applied)" if alt["half_applied"] else ")") + " |"]
    elif results.get("correction_withheld"):
        lines.append(f"| Physical correction | withheld: {results['correction_withheld']} |")
    lines += ["", "## Checks", ""]
    for check in results["checks"]:
        lines.append(f"- **{check['status'].upper()}** {check['label']}: {check['detail']}")
    note = results.get("rate_note")
    if note:
        if note.get("conditional_steps_per_degree"):
            suggestion = note["conditional_steps_per_degree"]
            lines += ["", f"Conditional local steps/degree note (from the A->C ratio): {suggestion['detail']}. "
                          f"{suggestion['requires']}"]
        else:
            lines += ["", f"Steps/degree note withheld: {note['withheld']}"]
    if correction:
        lines += ["", "## Procedure", ""] + [f"- {item}" for item in correction["procedure"]]
    if results["mode"] == "tracking":
        lines += ["", "Tracking triplets are rough (+/-1-2 deg axis); prefer a slew triplet before physical "
                      "corrections."]
    lines += ["", "Every value above is labelled in `results.json` under `measured`, `computed` and `assumptions`."]
    return "\n".join(lines) + "\n"


def write_outputs(output_dir, results):
    """Write results.json and report.md into the (new) output directory."""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "results.json").write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    renderer = render_three_frame_markdown if results.get("three_frame") else render_markdown
    (output_dir / "report.md").write_text(renderer(results), encoding="utf-8")
    return {"results_json": str(output_dir / "results.json"), "report_md": str(output_dir / "report.md")}


def solve_plan(*, output_dir, frames, hints=None, blind=False, astap_bin=ASTAP_BIN,
               database_dir=ASTAP_DATABASE_DIR):
    """Exact copy+solve commands for the user to run by hand (never on the raw path)."""
    output_dir = Path(output_dir)
    copy_dir = output_dir / "astap"
    hints = hints or {}
    entries = []
    for label, frame in zip(("a", "b", "c"), frames):
        name = validate_original_frame_name(Path(frame["path"]).name)
        copy_path = copy_dir / f"{label}_{name}"
        command = build_astap_command(copy_path, hint_ra_hours=hints.get(label, (None, None))[0],
                                      hint_dec_deg=hints.get(label, (None, None))[1], blind=blind,
                                      astap_bin=astap_bin, database_dir=database_dir)
        entries.append({
            "label": label.upper(),
            "source": str(Path(frame["path"])),
            "copy_path": str(copy_path),
            "command": command,
            "command_text": " ".join(command),
            "wcs_path": str(copy_path.with_suffix(".wcs")),
        })
    return {
        "schema_version": SCHEMA_VERSION,
        "tool": "platesolve_alignment",
        "purpose": "copy each raw capture into the output directory and solve the COPY; never solve the raw path",
        "copy_dir": str(copy_dir),
        "blind": blind,
        "entries": entries,
        "next_step": "re-run with --wcs-a <A .wcs> --wcs-b <B .wcs> (--wcs-c <C .wcs> for a third frame) "
                     "(or --solve)",
    }


def write_plan(output_dir, plan):
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "plan.json").write_text(json.dumps(plan, indent=2) + "\n", encoding="utf-8")
    lines = ["# Plate-solve plan (run by hand; never solve the raw captures)", ""]
    for entry in plan["entries"]:
        lines += [f"## Frame {entry['label']}", "", "```sh",
                  f'cp "{entry["source"]}" "{entry["copy_path"]}"',
                  entry["command_text"], "```", ""]
    lines += [plan["next_step"], ""]
    (output_dir / "plan.md").write_text("\n".join(lines), encoding="utf-8")
    return {"plan_json": str(output_dir / "plan.json"), "plan_md": str(output_dir / "plan.md")}
