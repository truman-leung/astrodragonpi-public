"""vega_measure.py -- Step-2 native-pixel measurement for the 2026-10-06 Vega dataset.

Interface (called by analysis/vega_tracking.py):

    rows, diagnostics = measure(root, output, manifest)

* ``manifest`` is the frozen list[dict] produced by ``vega_tracking.freeze`` with
  keys at least: path (relative), run (relative capture dir), state, stage, frame,
  date_obs, time (float Unix UTC mid-exposure), exposure (seconds), usable_time.
* ``rows`` is a list of per-frame centroid dicts.  Required keys:
    path, run, time, x, y, usable, error, flux, peak, background, noise, width,
    ellipticity, saturation, x20, y20, x40, y40, xmoffat, ymoffat,
    xgreen1, ygreen1, xgreen2, ygreen2
  Extra audit keys: star_id, frame, state, stage, exposure, usable_time,
    date_obs, segment, segment_online, move_excluded, method, flags, n_iter, snr,
    xmoffat12, ymoffat12, moffat_rms, saturation_full_frame.
  The primary star is star_id == "vega".
* ``diagnostics`` is a JSON-serialisable dict with manifest validation, per-run
  quality, long-run segmentation, coadd inventory (segments and 30 s windows),
  candidates with odd/even and cross-unit evidence, and the ``registration``
  block consumed by vega_performance/vega_report (status, confirmed_star_count,
  matches, transform/native_to_common, field_support, scale_support with explicit
  rationales and the user-confirmed conditional identity basis).

Long-run segmentation
---------------------
The long run (tracking-on-long/23h52m32s) is measured in two passes:

1. pass A measures every frame from small FITS cutouts tracking a predicted ROI
   (full-frame reacquisition only at start / after large steps);
2. the accepted Vega positions are handed to ``vega_stats.detect_long_move``
   (FitMotion's stats module) so that segment ids ``<run>#segment-k`` match the
   per-segment fits in vega_stats; if the import or the call fails, the module's
   own detector (same rule family) is used and that fallback is recorded;
3. pass B re-reads full frames only for frames inside the returned stable
   intervals and accumulates one Vega-centred coadd per segment (with odd/even
   halves) plus 30 s window coadds inside each segment.  No coadd spans the
   manual recentering.

Registration vs conditional identity
------------------------------------
``registration.native_to_common``/``transform`` holds *measured* transforms and
is populated only when >= 3 non-collinear candidates match across units with a
tested parity (bootstrap draws included).  ``registration.conditional_native_to_common``
and ``registration.identity_basis`` record the user's explicit confirmation that
the camera orientation and native-focus optics were unchanged across every
capture.  That confirmation authorizes conditional common-pixel-coordinate
vector subtraction and physical-speed f, but it is NOT a measured registration:
residual registration uncertainty is unquantified and no covariance draws are
fabricated for it.

Outputs written under ``output/measure/``: centroids.csv, diagnostics.json,
plots/, coadds/ (npz + diagnostic pngs), masks/, cache/ (per-run JSON reusable
on reruns so parents can rerun plotting/stats without re-reading the 174 GB).

Method sampling: the primary (float 2x2 cell-sum flux-weighted), the 20/40 px
aperture variants and both raw-green sublattice centroids are measured on every
frame.  The elliptical Moffat secondary is fitted on every clipped frame and on a
deterministic numeric frame-token sample (token modulo
``MeasureSettings.moffat_sample_mod``, default 10); other frames leave the Moffat
fields NaN, so a fresh canonical run and the selective repaired overlay
(``repair_overlay``) are reproducible.

Conventions
-----------
* Coordinates are zero-based native pixels, X right, Y down (TOP-DOWN rows,
  origin='upper', no flip).
* Pixel values are decoded explicitly (do_not_scale_image_data=True plus
  stored * BSCALE + BZERO) into true ADU: background ~3376, saturation 65520.
  Sections are normalised the same way; BZERO is never subtracted twice.
* 2x2 GRBG cell sums are analysis resampling only; cell index c maps to native
  (2*c + 0.5).  Moffat fits run on the cell-sum image with scale radii in cell
  units; centres are mapped back to native pixels.
* Streaming: one frame or cutout is decoded at a time; coadds are accumulated in
  fixed-size float64 buffers.  The dataset is never held in memory.

Deterministic (only the seeded registration-draw bootstrap uses RNG).
Python 3.10+, numpy, scipy, astropy required; matplotlib only for diagnostic
PNGs (lazily imported; absence is recorded, not fatal).
"""
from __future__ import annotations

import csv
import hashlib
import json
import math
import sys
import time as _time
from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from itertools import combinations, permutations
from pathlib import Path
from typing import Any, Callable, Optional

import numpy as np
from scipy import ndimage, optimize

MODULE_NAME = "vega_measure"
MODULE_VERSION = "1.3.0"
CACHE_SCHEMA = 4

REQUIRED_KEYS = [
    "path", "run", "time", "x", "y", "usable", "error", "flux", "peak",
    "background", "noise", "width", "ellipticity", "saturation",
    "x20", "y20", "x40", "y40", "xmoffat", "ymoffat",
    "xgreen1", "ygreen1", "xgreen2", "ygreen2",
]
EXTRA_KEYS = [
    "star_id", "frame", "state", "stage", "exposure", "usable_time", "date_obs",
    "segment", "segment_online", "move_excluded", "method", "flags", "n_iter",
    "snr", "xmoffat12", "ymoffat12", "moffat_rms", "moffat_sampled",
    "saturation_full_frame",
]
ROW_KEYS = REQUIRED_KEYS + EXTRA_KEYS

SUPPORT_KEYS = ["x", "y", "x20", "y20", "x40", "y40", "xmoffat", "ymoffat",
                "xgreen1", "ygreen1", "xgreen2", "ygreen2"]

NAN = float("nan")


# --------------------------------------------------------------------------
# settings
# --------------------------------------------------------------------------
@dataclass
class MeasureSettings:
    # centroid geometry (native px)
    win_half: int = 110
    read_half: int = 134              # two-pass pass-A cutout half-size
    measure_slack: float = 22.0       # reuse cutoff: |coarse - cutout centre|
    ap_primary: float = 30.0
    ap_alt1: float = 20.0
    ap_alt2: float = 40.0
    ann_in: float = 40.0
    ann_out: float = 60.0
    plane_clip: float = 4.0
    plane_iters: int = 3
    centroid_tol: float = 0.01
    centroid_max_iter: int = 10
    green_ap: float = 30.0
    # coarse detection
    search_half_cells: int = 55
    detect_smooth_cells: float = 1.8
    detect_min_snr: float = 8.0
    detect_broadness_max: float = 0.7
    det_full_topk: int = 8
    # Moffat (cell units)
    moffat_R: float = 15.0
    moffat_R_alt: float = 12.0
    moffat_center_tol_cells: float = 5.0
    moffat_rmin: float = 0.5
    moffat_rmax: float = 15.0
    moffat_beta_min: float = 1.2
    moffat_beta_max: float = 8.0
    moffat_rms_max: float = 8.0        # informational flag threshold (normalized rms)
    moffat_accept_center_sigma_px: float = 1.5   # identifiability: centre 1-sigma bound
    moffat_accept_rms_fallback: float = 25.0     # only when covariance is unavailable
    moffat_sample_mod: int = 10   # fit Moffat secondaries when numeric frame token % mod == 0
                                  # (clipped frames are always fitted); 0/1 = every frame
    moffat_max_nfev: int = 200
    # coadd detection
    mf_sigma_cells: float = 1.2
    mf_truncate: float = 4.0
    coadd_thresh_sigma: float = 5.0
    coadd_half_min_sigma: float = 3.0
    coadd_cov_min_frac: float = 0.5
    coadd_halo_cells: float = 40.0
    coadd_border_cells: int = 5
    coadd_bg_smooth_cells: float = 8.0
    max_candidates_per_unit: int = 40
    max_suppressed_halo: int = 20
    min_coadd_frames: int = 20
    min_window_frames: int = 5
    max_coadd_units: int = 12
    window_coadd_s: float = 30.0
    segment_min_frames: int = 1500
    two_pass_long: bool = True
    segmentation_source: str = "vega_stats.detect_long_move"
    # move detection (px, s)
    move_step_k: float = 6.0
    move_step_floor_px: float = 1.2
    move_hard_px: float = 25.0
    move_speed_k: float = 6.0
    move_speed_floor: float = 3.0
    move_hold_s: float = 1.2
    move_merge_s: float = 2.0
    move_guard_s: float = 1.0
    move_guard_sensitivity_s: float = 2.0
    move_settle_window_s: float = 5.0
    move_settle_factor: float = 2.0
    move_quiet_window_s: float = 20.0
    move_settle_max_s: float = 60.0
    # flags / tracking
    flux_drop_frac: float = 0.5
    flux_drop_window: int = 20
    big_step_full_px: float = 30.0
    max_reacquire_log: int = 50
    # cross-unit candidate evidence
    cand_pos_sigma_cells: float = 0.8
    cand_gate_k: float = 3.0
    cand_rec_min_snr: float = 4.5
    cand_margin: float = 1.5
    cand_min_sep_cells: float = 5.0
    cand_triangle_max_pts: int = 12
    cand_triangle_max_hypotheses: int = 400
    matrix_draws: int = 200
    # candidate time series / windows
    ts_enabled: bool = True
    ts_half: int = 40
    ts_ap: float = 20.0
    ts_ann_in: float = 25.0
    ts_ann_out: float = 40.0
    ts_window_s: float = 30.0
    ts_max_reads: int = 60000
    # toggles / cache
    do_coadds: bool = True
    do_annotations: bool = True
    cache_enabled: bool = True
    validate_cache_sources: bool = True
    max_frames_per_run: Optional[int] = None
    run_filter: Optional[tuple] = None
    verbose: bool = True

    def signature(self) -> str:
        payload = {"module": MODULE_NAME, "version": MODULE_VERSION,
                   "schema": CACHE_SCHEMA, "settings": asdict(self)}
        blob = json.dumps(payload, sort_keys=True, default=str).encode()
        return hashlib.sha256(blob).hexdigest()[:16]


# --------------------------------------------------------------------------
# small utilities
# --------------------------------------------------------------------------
def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _finite(x: Any) -> bool:
    try:
        return bool(math.isfinite(float(x)))
    except Exception:
        return False


def _median_mad(v: Any) -> tuple[float, float]:
    a = np.asarray(v, dtype=np.float64)
    a = a[np.isfinite(a)]
    if a.size == 0:
        return NAN, NAN
    med = float(np.median(a))
    if a.size == 1:
        return med, 0.0
    return med, 1.4826 * float(np.median(np.abs(a - med)))


def _nanmedian(v: Any) -> float:
    a = np.asarray(v, dtype=np.float64)
    a = a[np.isfinite(a)]
    return float(np.median(a)) if a.size else NAN


def _to_float(x: Any, default: float = NAN) -> float:
    try:
        f = float(x)
        return f if math.isfinite(f) else default
    except Exception:
        return default


def _to_int(x: Any, default: Optional[int] = None) -> Optional[int]:
    try:
        return int(str(x).strip())
    except Exception:
        return default


def _ols_slope(t: Any, v: Any) -> Optional[float]:
    t = np.asarray(t, dtype=np.float64)
    v = np.asarray(v, dtype=np.float64)
    m = np.isfinite(t) & np.isfinite(v)
    t = t[m]
    v = v[m]
    if t.size < 10 or float(np.ptp(t)) <= 0:
        return None
    tc = t - t.mean()
    den = float((tc * tc).sum())
    if den <= 0:
        return None
    return float((tc * (v - v.mean())).sum() / den)


def sanitize_id(s: str) -> str:
    return str(s).replace("/", "__").replace("#", "__").replace(" ", "_")


def _sanitize_for_json(obj: Any, depth: int = 0) -> Any:
    if depth > 40:
        return None
    if obj is None or isinstance(obj, (bool, int, str)):
        return obj
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, np.floating):
        f = float(obj)
        return f if math.isfinite(f) else None
    if isinstance(obj, np.integer):
        return int(obj)
    if isinstance(obj, np.bool_):
        return bool(obj)
    if isinstance(obj, np.ndarray):
        if obj.size > 20000:
            raise ValueError(f"refusing to JSON-serialise large array ({obj.size})")
        return [_sanitize_for_json(v, depth + 1) for v in obj.tolist()]
    if isinstance(obj, dict):
        return {str(k): _sanitize_for_json(v, depth + 1) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_sanitize_for_json(v, depth + 1) for v in obj]
    return str(obj)


def _nan_row(entry: dict, run_id: str, reason: str) -> dict:
    row = {k: NAN for k in REQUIRED_KEYS}
    row.update({k: None for k in EXTRA_KEYS})
    row["path"] = entry.get("path", "")
    row["run"] = run_id
    row["time"] = _to_float(entry.get("time"))
    row["usable"] = False
    row["star_id"] = "vega"
    row["frame"] = _to_int(entry.get("frame"))
    row["state"] = entry.get("state")
    row["stage"] = entry.get("stage")
    row["exposure"] = _to_float(entry.get("exposure"))
    row["usable_time"] = bool(entry.get("usable_time", True))
    row["date_obs"] = entry.get("date_obs")
    row["flags"] = reason
    return row


# --------------------------------------------------------------------------
# FITS access
# --------------------------------------------------------------------------
def _resolve(root: Path, relpath: str) -> Path:
    p = Path(relpath)
    return p if p.is_absolute() else (root / p)


def _decode_raw(values: Any, bzero: float, bscale: float) -> np.ndarray:
    """Decode stored FITS values to true ADU (background ~3376, saturation 65520).

    Files are opened with ``do_not_scale_image_data=True`` because astropy cannot
    memory-map an image that needs BSCALE/BZERO scaling; the stored signed
    integers are decoded explicitly as ``stored * BSCALE + BZERO``.  Values that
    arrive already unsigned/float are used as-is: BZERO is never subtracted
    twice.
    """
    a = np.asarray(values)
    if a.dtype.kind == "i":
        return a.astype(np.float32) * np.float32(bscale) + np.float32(bzero)
    return a.astype(np.float32)


def _header_meta(hdr) -> dict:
    bz = hdr.get("BZERO")
    bs = hdr.get("BSCALE")
    bzf = float(bz) if bz is not None else 0.0
    bsf = float(bs) if (bs is not None and float(bs) != 0) else 1.0
    return dict(exptime=_to_float(hdr.get("EXPTIME")),
                date_obs=hdr.get("DATE-OBS") or hdr.get("DATEOBS"),
                gain=_to_float(hdr.get("GAIN")), bitpix=hdr.get("BITPIX"),
                bzero=bz, bscale=bs, bzero_value=bzf, bscale_value=bsf,
                roworder=hdr.get("ROWORDER"),
                sat_value=float(hdr.get("SATURATE") or 65520.0))


def load_frame(path: Path) -> tuple[np.ndarray, dict]:
    """Decode one full FITS frame to true-ADU float32; return (arr, meta)."""
    from astropy.io import fits
    with fits.open(path, memmap=True, do_not_scale_image_data=True) as hdul:
        hdu = hdul[0]
        if hdu.data is None:
            raise ValueError("empty primary HDU")
        hdr = hdu.header
        if int(hdr.get("NAXIS", 0)) != 2:
            raise ValueError(f"unexpected NAXIS {hdr.get('NAXIS')}")
        meta = _header_meta(hdr)
        meta["shape"] = (int(hdr.get("NAXIS2")), int(hdr.get("NAXIS1")))
        meta["dtype"] = str(hdu.data.dtype)
        arr = _decode_raw(hdu.data, meta["bzero_value"], meta["bscale_value"])
        if arr.ndim != 2:
            raise ValueError(f"unexpected image ndim {arr.ndim}")
    return arr, meta


def load_frame_window(path: Path, xc: float, yc: float, half: int
                      ) -> tuple[np.ndarray, dict, int, int, bool]:
    """Read a native cutout around (xc, yc) from a FITS frame (section read).

    Dimensions come from NAXIS1/NAXIS2; only the requested section is read and
    decoded to true ADU.  Returns (sub, meta, x0, y0, clipped) with (x0, y0)
    the absolute native origin of ``sub``; ``clipped`` is True when the request
    touched the frame border.
    """
    from astropy.io import fits
    with fits.open(path, memmap=True, do_not_scale_image_data=True) as hdul:
        hdu = hdul[0]
        hdr = hdu.header
        if int(hdr.get("NAXIS", 0)) != 2:
            raise ValueError(f"unexpected NAXIS {hdr.get('NAXIS')}")
        nx = int(hdr.get("NAXIS1"))
        ny = int(hdr.get("NAXIS2"))
        meta = _header_meta(hdr)
        meta["shape"] = (ny, nx)
        x0 = int(math.floor(xc - half))
        y0 = int(math.floor(yc - half))
        x1 = int(math.ceil(xc + half))
        y1 = int(math.ceil(yc + half))
        clipped = bool(x0 < 0 or y0 < 0 or x1 > nx or y1 > ny)
        x0 = max(0, min(nx - 1, x0))
        y0 = max(0, min(ny - 1, y0))
        x1 = max(x0 + 1, min(nx, x1))
        y1 = max(y0 + 1, min(ny, y1))
        vals = np.asarray(hdu.section[y0:y1, x0:x1])
        if vals.size == 0:
            raise ValueError("empty section")
        meta["dtype"] = str(vals.dtype)
        sub = _decode_raw(vals, meta["bzero_value"], meta["bscale_value"])
    return sub, meta, x0, y0, clipped


def cell_image(arr: np.ndarray) -> np.ndarray:
    """2x2 GRBG cell sums (float32), cells aligned to absolute even coordinates."""
    h, w = arr.shape
    h2, w2 = h // 2, w // 2
    core = arr[: h2 * 2, : w2 * 2]
    return core.reshape(h2, 2, w2, 2).sum(axis=(1, 3)).astype(np.float32)


def cells_from_window(sub: np.ndarray, x0: int, y0: int,
                      satwin: Optional[np.ndarray] = None
                      ) -> tuple[np.ndarray, int, int, Optional[np.ndarray]]:
    """Parity-correct 2x2 cell sums from a native window.

    Returns (cells, cx0, cy0, satcell_dilated); absolute cell index
    (cx0 + j, cy0 + i) corresponds to cells_from_window(sub)[i, j].
    """
    sy = (-y0) % 2
    sx = (-x0) % 2
    core = sub[sy:, sx:]
    h2 = core.shape[0] // 2
    w2 = core.shape[1] // 2
    core = core[: h2 * 2, : w2 * 2]
    cells = core.reshape(h2, 2, w2, 2).sum(axis=(1, 3)).astype(np.float32)
    satcell = None
    if satwin is not None:
        s = satwin[sy:, sx:]
        s = s[: h2 * 2, : w2 * 2]
        cell_sat = s.reshape(h2, 2, w2, 2).any(axis=(1, 3))
        if bool(cell_sat.any()):
            satcell = ndimage.binary_dilation(cell_sat, structure=np.ones((3, 3), bool),
                                              iterations=1)
    return cells, (x0 + sx) // 2, (y0 + sy) // 2, satcell


def cell_coord_to_native(c: float) -> float:
    return 2.0 * c + 0.5


def native_to_cell_float(x: float) -> float:
    return (x - 0.5) / 2.0


def sat_info(arr: np.ndarray, sat_value: float) -> tuple[int, Optional[np.ndarray], Optional[np.ndarray]]:
    """(full-frame count, native sat mask or None, dilated cell mask or None).

    ``sat_value`` is the true-ADU saturation level (65520 for these files).
    """
    if float(arr.max()) < sat_value - 0.5:
        return 0, None, None
    sat = arr == np.float32(sat_value)
    count = int(sat.sum())
    h, w = arr.shape
    h2, w2 = h // 2, w // 2
    cell_sat = sat[: h2 * 2, : w2 * 2].reshape(h2, 2, w2, 2).any(axis=(1, 3))
    cell_dil = ndimage.binary_dilation(cell_sat, structure=np.ones((3, 3), bool), iterations=1)
    return count, sat, cell_dil


def _native_window(arr: np.ndarray, xc: float, yc: float, half: int):
    H, W = arr.shape
    x0 = int(max(0, math.floor(xc - half)))
    y0 = int(max(0, math.floor(yc - half)))
    x1 = int(min(W, math.ceil(xc + half) + 1))
    y1 = int(min(H, math.ceil(yc + half) + 1))
    if x1 <= x0 or y1 <= y0:
        return None, x0, y0
    return arr[y0:y1, x0:x1], x0, y0


def _cell_window(cells: np.ndarray, xc: float, yc: float, half: int):
    H, W = cells.shape
    x0 = int(max(0, math.floor(xc - half)))
    y0 = int(max(0, math.floor(yc - half)))
    x1 = int(min(W, math.ceil(xc + half) + 1))
    y1 = int(min(H, math.ceil(yc + half) + 1))
    if x1 <= x0 or y1 <= y0:
        return None, x0, y0
    return cells[y0:y1, x0:x1], x0, y0


# --------------------------------------------------------------------------
# background plane and centroid primitives
# --------------------------------------------------------------------------
def plane_fit(sub: np.ndarray, x0: int, y0: int, xc: float, yc: float,
              s: MeasureSettings) -> dict:
    """Robust local background plane (a, b, c) in the 40-60 px annulus."""
    yy, xx = np.mgrid[y0: y0 + sub.shape[0], x0: x0 + sub.shape[1]]
    xr = xx.astype(np.float64) - xc
    yr = yy.astype(np.float64) - yc
    rr = np.hypot(xr, yr)
    ann = (rr >= s.ann_in) & (rr <= s.ann_out)
    n_ann = int(ann.sum())
    z = sub.astype(np.float64)
    out = dict(ok=False, a=0.0, b=0.0, c=_nanmedian(z), noise=NAN, n=n_ann)
    if n_ann < 20:
        if ann.any():
            out["c"] = _nanmedian(z[ann])
            out["noise"] = _median_mad(z[ann])[1]
            out["ok"] = True
        return out
    xa = xr[ann]
    ya = yr[ann]
    za = z[ann]
    keep = np.ones_like(za, dtype=bool)
    coef = np.array([0.0, 0.0, float(np.median(za))])
    A = np.column_stack([xa, ya, np.ones_like(xa)])
    for _ in range(max(1, s.plane_iters)):
        if keep.sum() < 12:
            break
        w = keep.astype(np.float64)
        try:
            sol, *_ = np.linalg.lstsq(A * w[:, None], za * w, rcond=None)
        except np.linalg.LinAlgError:
            break
        coef = sol
        resid = za - A @ coef
        _, sigma = _median_mad(resid)
        if not _finite(sigma) or sigma <= 0:
            keep = np.ones_like(za, dtype=bool)
            break
        keep = np.abs(resid - np.median(resid)) <= s.plane_clip * sigma
    resid = za - A @ coef
    _, sigma = _median_mad(resid)
    out.update(ok=True, a=float(coef[0]), b=float(coef[1]), c=float(coef[2]),
               noise=float(sigma) if _finite(sigma) and sigma > 0 else NAN,
               n=int(keep.sum()))
    return out


def plane_values(XX: np.ndarray, YY: np.ndarray, coef: tuple[float, float, float],
                 xc: float, yc: float) -> np.ndarray:
    a, b, c = coef
    return a * (XX - xc) + b * (YY - yc) + c


def _centroid_ap(XX: np.ndarray, YY: np.ndarray, Z: np.ndarray, xc: float, yc: float,
                 ap: float, noise: float, s: MeasureSettings,
                 extra_mask: Optional[np.ndarray] = None) -> dict:
    """Iterative background-subtracted flux-weighted centroid (signed pixels)."""
    x, y = float(xc), float(yc)
    out = dict(ok=False, converged=False, x=NAN, y=NAN, n_iter=0, flux=NAN,
               peak=NAN, sigx=NAN, sigy=NAN, width=NAN, ellipticity=NAN, n_ap=0)
    for it in range(1, s.centroid_max_iter + 1):
        dx = XX - x
        dy = YY - y
        m = (dx * dx + dy * dy) <= ap * ap
        if extra_mask is not None:
            m = m & extra_mask
        n_ap = int(m.sum())
        if n_ap < 8:
            out["n_iter"] = it
            return out
        w = Z[m]
        F = float(w.sum())
        if not _finite(F) or F <= 0:
            out["n_iter"] = it
            return out
        xs = XX[m]
        ys = YY[m]
        xn = float((w * xs).sum() / F)
        yn = float((w * ys).sum() / F)
        moved = math.hypot(xn - x, yn - y)
        x, y = xn, yn
        out["n_iter"] = it
        if moved < s.centroid_tol:
            out["converged"] = True
            break
    dx = XX - x
    dy = YY - y
    m = (dx * dx + dy * dy) <= ap * ap
    if extra_mask is not None:
        m = m & extra_mask
    if not m.any():
        return out
    w = Z[m]
    F = float(w.sum())
    if not _finite(F) or F <= 0:
        return out
    xs = XX[m]
    ys = YY[m]
    out.update(ok=True, x=x, y=y, flux=F, peak=float(w.max()), n_ap=int(m.sum()))
    if _finite(noise) and noise > 0:
        out["sigx"] = float(noise * math.sqrt(float(((xs - x) ** 2).sum())) / F)
        out["sigy"] = float(noise * math.sqrt(float(((ys - y) ** 2).sum())) / F)
    wp = np.maximum(w, 0.0)
    S = float(wp.sum())
    if S > 0:
        sxx = float((wp * (xs - x) ** 2).sum() / S)
        syy = float((wp * (ys - y) ** 2).sum() / S)
        sxy = float((wp * (xs - x) * (ys - y)).sum() / S)
        tr = sxx + syy
        det = sxx * syy - sxy * sxy
        disc = max(0.0, tr * tr / 4.0 - det)
        l1 = tr / 2.0 + math.sqrt(disc)
        l2 = tr / 2.0 - math.sqrt(disc)
        out["width"] = float(math.sqrt(max(0.0, (l1 + l2) / 2.0)))
        if l1 > 0 and l2 > 0:
            out["ellipticity"] = float(1.0 - math.sqrt(l2 / l1))
    return out


def green_centroids(Z: np.ndarray, XX: np.ndarray, YY: np.ndarray,
                    x0: int, y0: int, xc: float, yc: float, s: MeasureSettings,
                    satwin: Optional[np.ndarray] = None, noise: float = NAN) -> dict:
    """Flux-weighted centroids on the two raw green sublattices (native coords).

    GRBG: green sites are (absolute even row, even col) and (odd row, odd col).
    """
    out = {k: NAN for k in ("xgreen1", "ygreen1", "xgreen2", "ygreen2")}
    for name, (py, px) in (("1", (0, 0)), ("2", (1, 1))):
        sy = (py - (y0 % 2)) % 2
        sx = (px - (x0 % 2)) % 2
        if sy >= Z.shape[0] or sx >= Z.shape[1]:
            continue
        Zs = Z[sy::2, sx::2]
        Xs = XX[sy::2, sx::2]
        Ys = YY[sy::2, sx::2]
        em = ~satwin[sy::2, sx::2] if satwin is not None else None
        r = _centroid_ap(Xs, Ys, Zs, xc, yc, s.green_ap, noise, s, extra_mask=em)
        if r["ok"] and r["converged"]:
            out[f"xgreen{name}"] = r["x"]
            out[f"ygreen{name}"] = r["y"]
    return out


def _gaussian_kernel2d(sigma: float, truncate: float = 4.0) -> np.ndarray:
    n = int(max(1, math.ceil(truncate * sigma)))
    x = np.arange(-n, n + 1, dtype=np.float64)
    k1 = np.exp(-0.5 * (x / sigma) ** 2)
    k1 /= k1.sum()
    return np.outer(k1, k1)


def moffat_fit_cells(cells: np.ndarray, satcell: Optional[np.ndarray],
                     xc: float, yc: float, sig_cell: float, R: float,
                     s: MeasureSettings, origin: tuple[int, int] = (0, 0)) -> dict:
    """Elliptical Moffat fit on the cell-sum image within R cell pixels.

    ``origin`` is the absolute cell index of ``cells[0, 0]``.  Parameters:
    centre, positive amplitude, local background, two scale radii (cell units,
    0.5..15), angle, beta (1.2..8).  Centre is returned in native pixels.
    """
    out = dict(ok=False, x=NAN, y=NAN, params=None, rms=NAN, n_fit=0, n_inside=0,
               reason="not_run", at_bound=False, sigx=NAN, sigy=NAN,
               solver_success=None)
    H, W = cells.shape
    ic = int(math.floor(yc + 0.5)) - origin[1]
    jc = int(math.floor(xc + 0.5)) - origin[0]
    m = int(math.ceil(R)) + 2
    x0 = max(0, jc - m)
    x1 = min(W, jc + m + 1)
    y0 = max(0, ic - m)
    y1 = min(H, ic + m + 1)
    if x1 - x0 < 5 or y1 - y0 < 5:
        out["reason"] = "edge"
        return out
    sub = cells[y0:y1, x0:x1].astype(np.float64)
    Xc, Yc = np.meshgrid(np.arange(origin[0] + x0, origin[0] + x1, dtype=np.float64),
                         np.arange(origin[1] + y0, origin[1] + y1, dtype=np.float64))
    rr = np.hypot(Xc - xc, Yc - yc)
    inside = rr <= R
    n_inside = int(inside.sum())
    fitm = inside.copy()
    if satcell is not None:
        fitm &= ~satcell[y0:y1, x0:x1]
    n_fit = int(fitm.sum())
    out.update(n_fit=n_fit, n_inside=n_inside)
    if n_fit < max(30, int(0.35 * max(1, n_inside))):
        out["reason"] = "too_few_pixels"
        return out
    zz = sub[fitm]
    b0 = float(np.median(zz))
    sig = float(sig_cell) if (_finite(sig_cell) and sig_cell and sig_cell > 0) else NAN
    if not _finite(sig) or sig <= 0:
        sig = _median_mad(zz)[1]
    if not _finite(sig) or sig <= 0:
        sig = 1.0
    Xf = Xc[fitm]
    Yf = Yc[fitm]
    dxm = Xf - xc
    dym = Yf - yc
    w = np.maximum(zz - b0, 0.0)
    sw = float(w.sum())
    if sw > 0:
        r0x = max(0.7, min(6.0, math.sqrt(max(0.01, float((w * dxm * dxm).sum() / sw)))))
        r0y = max(0.7, min(6.0, math.sqrt(max(0.01, float((w * dym * dym).sum() / sw)))))
    else:
        r0x = r0y = 1.5
    A0 = max(1.0, float(zz.max()) - b0)
    bspan = max(3000.0, 10.0 * sig)
    lb = np.array([xc - s.moffat_center_tol_cells, yc - s.moffat_center_tol_cells,
                   1e-3, b0 - bspan, s.moffat_rmin, s.moffat_rmin, -math.pi / 2.0,
                   s.moffat_beta_min])
    ub = np.array([xc + s.moffat_center_tol_cells, yc + s.moffat_center_tol_cells,
                   4e5, b0 + bspan, s.moffat_rmax, s.moffat_rmax, math.pi / 2.0,
                   s.moffat_beta_max])
    x0v = np.clip(np.array([xc, yc, A0, b0, r0x, r0y, 0.0, 2.5]), lb + 1e-9, ub - 1e-9)

    def resid(p: np.ndarray) -> np.ndarray:
        ddx = Xf - p[0]
        ddy = Yf - p[1]
        ct = math.cos(p[6])
        st = math.sin(p[6])
        u = ct * ddx + st * ddy
        v = -st * ddx + ct * ddy
        q = (u / p[4]) ** 2 + (v / p[5]) ** 2
        return (zz - (p[2] * (1.0 + q) ** (-p[7]) + p[3])) / sig

    try:
        res = optimize.least_squares(resid, x0v, bounds=(lb, ub), loss="soft_l1",
                                     f_scale=3.0, max_nfev=s.moffat_max_nfev,
                                     xtol=1e-8, ftol=1e-8, gtol=1e-8, x_scale="jac")
    except Exception as ex:
        out["reason"] = "exception:" + type(ex).__name__
        return out
    p = np.asarray(res.x, dtype=np.float64)
    out["solver_success"] = bool(getattr(res, "success", False))
    if not np.all(np.isfinite(p)):
        out["reason"] = "bad_fit"
        return out
    # raw normalized residuals of the best-fit parameters (res.fun is loss-transformed)
    try:
        rraw = np.asarray(resid(p), dtype=np.float64)
        rms = float(np.sqrt(np.mean(rraw ** 2))) if rraw.size else NAN
    except Exception:
        rraw = np.asarray([], dtype=np.float64)
        rms = NAN
    out["rms"] = rms
    if p[2] <= 0:
        out["reason"] = "nonpositive_amplitude"
        return out
    if abs(p[0] - xc) > s.moffat_center_tol_cells or abs(p[1] - yc) > s.moffat_center_tol_cells:
        out["reason"] = "center_out_of_bounds"
        return out
    span = ub - lb
    atb = bool(np.any(np.abs(p - lb) < 0.01 * span) or np.any(np.abs(p - ub) < 0.01 * span))
    sigx = sigy = NAN
    try:
        jac = np.asarray(res.jac, dtype=np.float64)
        cov = np.linalg.inv(jac.T @ jac)
        dof = max(1, rraw.size - p.size)
        vd = np.diag(cov) * float(np.sum(rraw ** 2) / dof)
        if np.all(np.isfinite(vd)) and vd[0] >= 0 and vd[1] >= 0:
            sigx = float(2.0 * math.sqrt(vd[0]))
            sigy = float(2.0 * math.sqrt(vd[1]))
    except Exception:
        pass
    out.update(params=dict(xc=float(p[0]), yc=float(p[1]), A=float(p[2]), B=float(p[3]),
                           rx=float(p[4]), ry=float(p[5]), theta=float(p[6]),
                           beta=float(p[7])),
               at_bound=atb, sigx=sigx, sigy=sigy)
    # Evidence-based identifiability: the wing-fit centre uncertainty decides;
    # the normalized residual rms is retained for flagging only, because bright
    # non-Moffat morphology (halo, saturation wings) keeps rms high even for a
    # well-constrained centre.
    centre_sig = max(sigx, sigy) if (_finite(sigx) and _finite(sigy)) else NAN
    if _finite(centre_sig):
        identifiable = centre_sig <= s.moffat_accept_center_sigma_px
    else:
        identifiable = bool(_finite(rms) and rms <= s.moffat_accept_rms_fallback)
    if not identifiable:
        out["reason"] = "not_identifiable"
        return out
    out.update(ok=True, x=cell_coord_to_native(p[0]), y=cell_coord_to_native(p[1]),
               reason="ok")
    return out


def measure_window(sub: np.ndarray, x0: int, y0: int, coarse_x: float, coarse_y: float,
                   cells: np.ndarray, cx0: int, cy0: int,
                   satwin: Optional[np.ndarray], satcell: Optional[np.ndarray],
                   s: MeasureSettings, do_moffat: bool = True) -> dict:
    """Full centroid method suite for one source.

    Primary/20/40 centroids are iterative background-subtracted flux-weighted
    blends on the float 2x2 GRBG cell-sum image (analysis resampling only),
    evaluated on the native coordinates of the cell centres and therefore
    mapped back with native = 2*cell + 0.5, per the plan.  Raw-native pixels are
    used only for the two green-sublattice checks and the saturation count.
    ``cells`` is the cell image covering the source; (cx0, cy0) is the absolute
    cell index of cells[0, 0].  Returns the shared measurement dict.
    """
    plane = plane_fit(sub, x0, y0, coarse_x, coarse_y, s)
    noise = plane["noise"] if _finite(plane["noise"]) else NAN
    yy, xx = np.mgrid[y0: y0 + sub.shape[0], x0: x0 + sub.shape[1]]
    XX = xx.astype(np.float64)
    YY = yy.astype(np.float64)
    Z = sub.astype(np.float64) - plane_values(XX, YY,
                                              (plane["a"], plane["b"], plane["c"]),
                                              coarse_x, coarse_y)
    emask = ~satwin if satwin is not None else None
    # float 2x2 cell-sum image with native coordinates of the cell centres
    yy_c, xx_c = np.mgrid[cy0: cy0 + cells.shape[0], cx0: cx0 + cells.shape[1]]
    XC = 2.0 * xx_c.astype(np.float64) + 0.5
    YC = 2.0 * yy_c.astype(np.float64) + 0.5
    ZC = cells.astype(np.float64) - 4.0 * plane_values(
        XC, YC, (plane["a"], plane["b"], plane["c"]), coarse_x, coarse_y)
    emask_cell = ~satcell if satcell is not None else None
    noise_cell = 2.0 * noise if (_finite(noise) and noise > 0) else NAN
    prim = _centroid_ap(XC, YC, ZC, coarse_x, coarse_y, s.ap_primary, noise_cell, s,
                        extra_mask=emask_cell)
    a20 = _centroid_ap(XC, YC, ZC, coarse_x, coarse_y, s.ap_alt1, noise_cell, s,
                       extra_mask=emask_cell)
    a40 = _centroid_ap(XC, YC, ZC, coarse_x, coarse_y, s.ap_alt2, noise_cell, s,
                       extra_mask=emask_cell)
    gre = green_centroids(Z, XX, YY, x0, y0, coarse_x, coarse_y, s, satwin=satwin, noise=noise)
    if do_moffat:
        mof = moffat_fit_cells(cells, satcell, native_to_cell_float(coarse_x),
                               native_to_cell_float(coarse_y), noise_cell, s.moffat_R, s,
                               origin=(cx0, cy0))
        mof12 = moffat_fit_cells(cells, satcell, native_to_cell_float(coarse_x),
                                 native_to_cell_float(coarse_y), noise_cell,
                                 s.moffat_R_alt, s, origin=(cx0, cy0)) \
            if satwin is not None else None
    else:
        mof = dict(ok=False, x=NAN, y=NAN, params=None, rms=NAN, n_fit=0, n_inside=0,
                   reason="not_sampled", at_bound=False, sigx=NAN, sigy=NAN,
                   solver_success=None)
        mof12 = None
    return dict(plane=plane, prim=prim, a20=a20, a40=a40, green=gre,
                moffat=mof, moffat12=mof12, moffat_sampled=bool(do_moffat),
                window=(x0, y0, tuple(sub.shape)),
                emask=emask, XX=XX, YY=YY, Z=Z, ZC=ZC, XC=XC, YC=YC,
                noise=noise, noise_cell=noise_cell)


# --------------------------------------------------------------------------
# coarse source detection on the cell image
# --------------------------------------------------------------------------
def _peak_validation(cells: np.ndarray, bg: float, xc: float, yc: float,
                     sig_cell: float, s: MeasureSettings) -> dict:
    H, W = cells.shape
    jc = int(math.floor(xc + 0.5))
    ic = int(math.floor(yc + 0.5))
    j0 = max(0, jc - 1)
    j1 = min(W, jc + 2)
    i0 = max(0, ic - 1)
    i1 = min(H, ic + 2)
    s1 = float(cells[i0:i1, j0:j1].sum()) - bg * (i1 - i0) * (j1 - j0)
    j0 = max(0, jc - 3)
    j1 = min(W, jc + 4)
    i0 = max(0, ic - 3)
    i1 = min(H, ic + 4)
    s6 = float(cells[i0:i1, j0:j1].sum()) - bg * (i1 - i0) * (j1 - j0)
    n6 = (i1 - i0) * (j1 - j0)
    out = dict(s1=s1, s6=s6, n6=n6, snr6=NAN, broadness=NAN, ok=False)
    if n6 >= 9 and _finite(sig_cell) and sig_cell > 0:
        out["snr6"] = float(s6 / (sig_cell * math.sqrt(n6)))
    if s6 > 0:
        out["broadness"] = float(s1 / s6)
    out["ok"] = bool(_finite(out["snr6"]) and out["snr6"] >= s.detect_min_snr
                     and out["broadness"] <= s.detect_broadness_max)
    return out


def _topk_indices(arr: np.ndarray, k: int) -> list[tuple[int, int]]:
    flat = arr.ravel()
    k = min(k, flat.size)
    idx = np.argpartition(flat, -k)[-k:]
    idx = idx[np.argsort(flat[idx])[::-1]]
    return [tuple(int(v) for v in np.unravel_index(i, arr.shape)) for i in idx]


def detect_full(cells: np.ndarray, sig_cell: float, s: MeasureSettings) -> Optional[dict]:
    sub_bg = float(np.median(cells[::3, ::3]))
    sm = ndimage.gaussian_filter(cells - sub_bg, s.detect_smooth_cells, mode="nearest")
    for (iy, ix) in _topk_indices(sm, s.det_full_topk):
        xc = float(ix)
        yc = float(iy)
        val = _peak_validation(cells, sub_bg, xc, yc, sig_cell, s)
        if val["ok"]:
            return dict(x_cell=xc, y_cell=yc, mode="full", snr6=val["snr6"],
                        broadness=val["broadness"], smooth_value=float(sm[iy, ix]))
    return None


def detect_local(cells: np.ndarray, sig_cell: float, xc_pred: float, yc_pred: float,
                 s: MeasureSettings, origin: tuple[int, int] = (0, 0)) -> Optional[dict]:
    """Local (ROI) detection; coordinates are absolute cell indices using origin."""
    H, W = cells.shape
    jc = int(math.floor(xc_pred + 0.5)) - origin[0]
    ic = int(math.floor(yc_pred + 0.5)) - origin[1]
    half = s.search_half_cells
    j0 = max(0, jc - half)
    j1 = min(W, jc + half + 1)
    i0 = max(0, ic - half)
    i1 = min(H, ic + half + 1)
    if j1 - j0 < 9 or i1 - i0 < 9:
        return None
    sub = cells[i0:i1, j0:j1]
    bg = float(np.median(sub[::3, ::3]))
    sm = ndimage.gaussian_filter(sub - bg, s.detect_smooth_cells, mode="nearest")
    iy, ix = np.unravel_index(int(np.argmax(sm)), sm.shape)
    if (ix <= 1 and j0 > 0) or (ix >= sm.shape[1] - 2 and j1 < W) \
       or (iy <= 1 and i0 > 0) or (iy >= sm.shape[0] - 2 and i1 < H):
        return None
    xc = float(origin[0] + j0 + ix)
    yc = float(origin[1] + i0 + iy)
    val = _peak_validation(cells, bg, xc, yc, sig_cell, s)
    if not val["ok"]:
        return None
    return dict(x_cell=xc, y_cell=yc, mode="local", snr6=val["snr6"],
                broadness=val["broadness"], smooth_value=float(sm[iy, ix]))


# --------------------------------------------------------------------------
# move detection
# --------------------------------------------------------------------------
class MoveWatcher:
    """Causal move detector used to force reacquisition while streaming."""

    def __init__(self, s: MeasureSettings):
        self.s = s
        self.hist: list[tuple[float, float, float]] = []
        self.steps: list[tuple[float, float]] = []
        self.speeds: list[tuple[float, float]] = []
        self.last_trigger_t: Optional[float] = None
        self.event_start_t: Optional[float] = None
        self.event_start_i: Optional[int] = None
        self.max_step = NAN
        self.events: list[dict] = []

    def _local_thr(self, series: list[tuple[float, float]], t: float,
                   k: float, floor: float) -> float:
        win = [v for (tt, v) in series if t - 8.0 <= tt <= t - 1.0]
        if len(win) >= 8:
            med, sig = _median_mad(win)
            if _finite(sig):
                return max(med + k * sig, floor)
        return 2.5 * floor if floor > 0 else NAN

    def update(self, idx: int, t: float, x: float, y: float) -> dict:
        step = NAN
        if self.hist and _finite(t) and _finite(x) and _finite(y):
            pt, px, py = self.hist[-1]
            if _finite(pt) and _finite(px) and _finite(py) and t > pt:
                step = math.hypot(x - px, y - py)
        self.hist.append((t, x, y))
        if len(self.hist) > 400:
            self.hist = self.hist[-400:]
        trig = False
        if _finite(step):
            self.steps.append((t, step))
            if len(self.steps) > 400:
                self.steps = self.steps[-400:]
            thr = self._local_thr(self.steps, t, self.s.move_step_k, self.s.move_step_floor_px)
            trig = bool(step > thr) if _finite(thr) else bool(step > 2.5)
            if step > self.s.move_hard_px:
                trig = True
            self.max_step = step if not _finite(self.max_step) else max(self.max_step, step)
            m1 = self._median_xy(t - 2.0, t - 1.0)
            m2 = self._median_xy(t - 1.0, t)
            if m1 and m2:
                disp = math.hypot(m2[0] - m1[0], m2[1] - m1[1])
                self.speeds.append((t, disp))
                if len(self.speeds) > 400:
                    self.speeds = self.speeds[-400:]
                sthr = self._local_thr(self.speeds, t, self.s.move_speed_k, self.s.move_speed_floor)
                if _finite(sthr) and disp > sthr:
                    trig = True
        if trig:
            self.last_trigger_t = t
            if self.event_start_t is None:
                self.event_start_t = t
                self.event_start_i = idx
        exclude = bool(self.last_trigger_t is not None
                       and t - self.last_trigger_t <= self.s.move_hold_s)
        if not exclude and self.event_start_t is not None:
            self.events.append(dict(i0=self.event_start_i, i1=idx,
                                    t0=self.event_start_t, t1=float(self.last_trigger_t),
                                    max_step_px=float(self.max_step) if _finite(self.max_step) else None))
            self.event_start_t = None
            self.event_start_i = None
            self.max_step = NAN
        return dict(exclude=exclude, trigger=bool(trig), step=step)

    def _median_xy(self, ta: float, tb: float) -> Optional[tuple[float, float]]:
        pts = [(x, y) for (t, x, y) in self.hist if ta <= t <= tb and _finite(x) and _finite(y)]
        if len(pts) < 3:
            return None
        arr = np.asarray(pts, dtype=np.float64)
        return float(np.median(arr[:, 0])), float(np.median(arr[:, 1]))


def _segments_from_exclusions(n: int, exclusions: list[dict]) -> list[tuple[int, int]]:
    excl_idx = np.zeros(n, dtype=bool)
    for ex in exclusions:
        a = int(ex.get("i0", 0))
        b = int(ex.get("i1", -1))
        if b >= a >= 0:
            excl_idx[max(0, a): min(n, b + 1)] = True
    segs = []
    i = 0
    while i < n:
        if excl_idx[i]:
            i += 1
            continue
        j = i
        while j + 1 < n and not excl_idx[j + 1]:
            j += 1
        segs.append((i, j))
        i = j + 1
    return segs


def offline_move_analysis(t: np.ndarray, x: np.ndarray, y: np.ndarray,
                          usable: np.ndarray, s: MeasureSettings) -> dict:
    """Fallback move detector (same rule family as vega_stats.detect_long_move).

    Step and 1 s median rules vs lagged robust local sigmas; events merged
    within 2 s; settling extension against quiet 20 s windows; +1 s guard and
    +2 s guard sensitivity.  Used only when the stats module is unavailable.
    """
    out = dict(status="not_run", reason="too_few_frames", n_good=0, n_candidates=0,
               detected=False, separated=False, events=[], exclusions=[],
               exclusions_sensitivity=[], segments=[], quiet_scatter=None,
               max_step_px=None, guard_s=s.move_guard_s,
               sensitivity_s=s.move_guard_sensitivity_s, sensitivity_changed=None,
               notes=[])
    n = len(t)
    good = np.asarray(usable, dtype=bool) & np.isfinite(t) & np.isfinite(x) & np.isfinite(y)
    out["n_good"] = int(good.sum())
    if out["n_good"] < 40:
        return out
    gidx = np.where(good)[0]
    tg = np.asarray(t)[good]
    order = np.argsort(tg, kind="stable")
    gidx = gidx[order]
    tg = tg[order]
    xg = np.asarray(x)[good][order]
    yg = np.asarray(y)[good][order]
    ng = len(tg)
    step = np.full(ng, NAN)
    step[1:] = np.hypot(np.diff(xg), np.diff(yg))
    cand = np.zeros(ng, dtype=bool)
    for i in range(1, ng):
        win = step[max(0, i - 68): max(0, i - 8)]
        win = win[np.isfinite(win)]
        if win.size >= 10:
            med, sig = _median_mad(win)
            thr = max(med + s.move_step_k * sig, s.move_step_floor_px) if _finite(sig) else 2.5
        else:
            thr = 2.5
        if _finite(step[i]) and (step[i] > thr or step[i] > s.move_hard_px):
            cand[i] = True
    disp = np.full(ng, NAN)
    for i in range(ng):
        i1 = int(np.searchsorted(tg, tg[i] - 2.0))
        i2 = int(np.searchsorted(tg, tg[i] - 1.0))
        i3 = int(np.searchsorted(tg, tg[i]))
        if i2 - i1 >= 3 and i3 - i2 >= 3:
            mx1 = float(np.median(xg[i1:i2]))
            my1 = float(np.median(yg[i1:i2]))
            mx2 = float(np.median(xg[i2:i3]))
            my2 = float(np.median(yg[i2:i3]))
            disp[i] = math.hypot(mx2 - mx1, my2 - my1)
    for i in range(ng):
        win = disp[max(0, i - 68): max(0, i - 8)]
        win = win[np.isfinite(win)]
        if win.size >= 10:
            med, sig = _median_mad(win)
            thr = max(med + s.move_speed_k * sig, s.move_speed_floor) if _finite(sig) \
                else 2.5 * s.move_speed_floor
        else:
            thr = 2.5 * s.move_speed_floor
        if _finite(disp[i]) and disp[i] > thr:
            cand[i] = True
    out["n_candidates"] = int(cand.sum())
    ct = tg[cand]
    events: list[dict] = []
    if ct.size:
        start = float(ct[0])
        last = float(ct[0])
        for v in ct[1:]:
            if v - last <= s.move_merge_s:
                last = float(v)
            else:
                events.append(dict(t0=start, t1=last))
                start = float(v)
                last = float(v)
        events.append(dict(t0=start, t1=last))
    out["detected"] = bool(events)
    scatters = []
    t_end = float(tg[-1])
    tstart = float(tg[0])
    while tstart + s.move_quiet_window_s <= t_end:
        a = int(np.searchsorted(tg, tstart))
        b = int(np.searchsorted(tg, tstart + s.move_quiet_window_s))
        touch = bool(ct.size and np.any((ct >= tstart - 2.0)
                                        & (ct <= tstart + s.move_quiet_window_s + 2.0)))
        if not touch and b - a >= 10:
            w = step[a:b]
            w = w[np.isfinite(w)]
            if w.size >= 10:
                _, sig = _median_mad(w)
                if _finite(sig):
                    scatters.append(sig)
        tstart += 1.0
    quiet = float(np.median(scatters)) if scatters else NAN
    out["quiet_scatter"] = quiet if _finite(quiet) else None
    mx = float(np.nanmax(step)) if np.any(np.isfinite(step)) else NAN
    out["max_step_px"] = mx if _finite(mx) else None
    exclusions = []
    for ev in events:
        end_t = float(ev["t1"])
        limit = end_t + s.move_settle_max_s
        while _finite(quiet) and quiet > 0:
            w0 = int(np.searchsorted(tg, end_t))
            w1 = int(np.searchsorted(tg, end_t + s.move_settle_window_s))
            if w1 - w0 < 5 or end_t + s.move_settle_window_s > float(tg[-1]) or end_t + 1.0 > limit:
                break
            w = step[w0:w1]
            w = w[np.isfinite(w)]
            if w.size < 5:
                break
            _, sig = _median_mad(w)
            if _finite(sig) and sig > s.move_settle_factor * quiet:
                end_t += 1.0
            else:
                break
        ev["t_settle_end"] = float(end_t)
        exclusions.append(dict(t0=float(ev["t0"] - s.move_guard_s),
                               t1=float(end_t + s.move_guard_s), event=ev))
    out["exclusions"] = exclusions
    out["exclusions_sensitivity"] = [dict(t0=float(ex["t0"] - s.move_guard_sensitivity_s),
                                          t1=float(ex["t1"] + s.move_guard_sensitivity_s))
                                     for ex in exclusions]
    for ex in out["exclusions"]:
        k0 = min(max(0, int(np.searchsorted(tg, ex["t0"], side="left"))), ng - 1)
        j = min(max(0, int(np.searchsorted(tg, ex["t1"], side="right")) - 1), ng - 1)
        ex["i0"] = int(gidx[k0])
        ex["i1"] = int(gidx[j])
    for ex in out["exclusions_sensitivity"]:
        k0 = min(max(0, int(np.searchsorted(tg, ex["t0"], side="left"))), ng - 1)
        j = min(max(0, int(np.searchsorted(tg, ex["t1"], side="right")) - 1), ng - 1)
        ex["i0"] = int(gidx[k0])
        ex["i1"] = int(gidx[j])
    plain = [(a, b) for (a, b) in _segments_from_exclusions(n, out["exclusions"])
             if good[a: b + 1].sum() > 0]
    sens = [(a, b) for (a, b) in _segments_from_exclusions(n, out["exclusions_sensitivity"])
            if good[a: b + 1].sum() > 0]
    out["sensitivity_changed"] = bool(sens != plain)
    ti = np.asarray(t)
    out["segments"] = [dict(index=k, i0=int(a), i1=int(b), n=int(b - a + 1),
                            t0=float(ti[a]), t1=float(ti[b]),
                            guard_t0=float(ti[a]), guard_t1=float(ti[b]),
                            n_usable=int(good[a: b + 1].sum()))
                       for k, (a, b) in enumerate(plain, start=1)]
    if out["segments"]:
        out["separated"] = True
        out["status"] = "ok"
        out["reason"] = "ok"
    else:
        out["status"] = "not_separated"
        out["reason"] = "no stable segment survives exclusion"
    if not events:
        out["notes"].append("no move event detected by the fallback offline detector")
    return out


# --------------------------------------------------------------------------
# coadds
# --------------------------------------------------------------------------
def _shift_slices(dst_shape: tuple[int, int], src_shape: tuple[int, int],
                  sy: int, sx: int):
    H, W = src_shape
    Hy, Wx = dst_shape
    ty0 = max(0, sy)
    ty1 = min(Hy, H + sy)
    tx0 = max(0, sx)
    tx1 = min(Wx, W + sx)
    if ty1 <= ty0 or tx1 <= tx0:
        return None
    y0 = ty0 - sy
    x0 = tx0 - sx
    return (slice(y0, y0 + (ty1 - ty0)), slice(x0, x0 + (tx1 - tx0)),
            slice(ty0, ty1), slice(tx0, tx1))


class _Accum:
    """Frame accumulator in Vega-centred cell coordinates.

    Segment accumulators keep independent odd/even halves for the independent
    support check; window accumulators skip them (``parity=False``).
    """

    __slots__ = ("sum", "var", "cov", "mask", "odd_sum", "odd_var", "odd_cov",
                 "even_sum", "even_var", "even_cov", "parity", "n", "ref",
                 "t0", "t1", "i0", "i1", "xs", "ys", "n_sat")

    def __init__(self, shape: tuple[int, int], ref: tuple[int, int], parity: bool = True,
                 t_phase: float = NAN):
        self.sum = np.zeros(shape, dtype=np.float64)
        self.var = np.zeros(shape, dtype=np.float64)
        self.cov = np.zeros(shape, dtype=np.uint16)
        self.mask = np.zeros(shape, dtype=np.uint16)
        self.parity = parity
        if parity:
            self.odd_sum = np.zeros(shape, dtype=np.float64)
            self.odd_var = np.zeros(shape, dtype=np.float64)
            self.odd_cov = np.zeros(shape, dtype=np.uint16)
            self.even_sum = np.zeros(shape, dtype=np.float64)
            self.even_var = np.zeros(shape, dtype=np.float64)
            self.even_cov = np.zeros(shape, dtype=np.uint16)
        else:
            self.odd_sum = self.odd_var = self.odd_cov = None
            self.even_sum = self.even_var = self.even_cov = None
        self.n = 0
        self.ref = ref
        self.t0 = float(t_phase) if _finite(t_phase) else NAN
        self.t1 = NAN
        self.i0 = -1
        self.i1 = -1
        self.xs: list[float] = []
        self.ys: list[float] = []
        self.n_sat = 0

    def add(self, t: float, idx: int, x: float, y: float, cells_off: np.ndarray,
            sigma_cell: float, satcell: Optional[np.ndarray], first_half: bool) -> None:
        if not (_finite(x) and _finite(y)):
            return
        icx = int(math.floor(native_to_cell_float(x) + 0.5))
        icy = int(math.floor(native_to_cell_float(y) + 0.5))
        sy = self.ref[1] - icy
        sx = self.ref[0] - icx
        sl = _shift_slices(self.sum.shape, cells_off.shape, sy, sx)
        if sl is None:
            return
        ssy, ssx, dsy, dsx = sl
        src = cells_off[ssy, ssx]
        if self.parity:
            if first_half:
                dst_sum, dst_var, dst_cov = self.odd_sum, self.odd_var, self.odd_cov
            else:
                dst_sum, dst_var, dst_cov = self.even_sum, self.even_var, self.even_cov
        else:
            dst_sum = dst_var = dst_cov = None
        sig2 = float(sigma_cell) ** 2 if (_finite(sigma_cell) and sigma_cell > 0) else None
        one = np.uint16(1)
        if satcell is None:
            self.sum[dsy, dsx] += src
            if sig2 is not None:
                self.var[dsy, dsx] += sig2
            self.cov[dsy, dsx] += one
            if dst_sum is not None:
                dst_sum[dsy, dsx] += src
                if sig2 is not None:
                    dst_var[dsy, dsx] += sig2
                dst_cov[dsy, dsx] += one
        else:
            m = satcell[ssy, ssx]
            self.sum[dsy, dsx] += np.where(m, 0.0, src)
            if sig2 is not None:
                self.var[dsy, dsx] += np.where(m, 0.0, sig2)
            nv = (~m).astype(np.uint16)
            self.cov[dsy, dsx] += nv
            self.mask[dsy, dsx] += m.astype(np.uint16)
            self.n_sat += int(m.sum())
            if dst_sum is not None:
                dst_sum[dsy, dsx] += np.where(m, 0.0, src)
                if sig2 is not None:
                    dst_var[dsy, dsx] += np.where(m, 0.0, sig2)
                dst_cov[dsy, dsx] += nv
        self.n += 1
        if _finite(self.t0):
            self.t0 = min(self.t0, t)
        else:
            self.t0 = t
        self.t1 = t
        self.i0 = idx if self.i0 < 0 else min(self.i0, idx)
        self.i1 = idx if self.i1 < 0 else max(self.i1, idx)
        self.xs.append(float(x))
        self.ys.append(float(y))

    def coverage_stats(self) -> dict:
        cov = self.cov.astype(np.float64)
        pos = cov[cov > 0]
        return dict(n_cells_pos=int(pos.size),
                    cov_median=float(np.median(pos)) if pos.size else None,
                    cov_min=float(pos.min()) if pos.size else None,
                    cov_max=float(cov.max()) if cov.size else None,
                    masked_cells=int((self.mask > 0).sum()),
                    masked_contributions=int(self.mask.sum()),
                    n_summed=int(self.n))


class CoaddManager:
    """Segment coadds (full + odd/even) and 30 s window coadds for long runs."""

    def __init__(self, run_id: str, shape: tuple[int, int], s: MeasureSettings,
                 long_run: bool, saver: Callable[[str, _Accum, bool], dict]):
        self.run_id = run_id
        self.shape = shape
        self.s = s
        self.long_run = long_run
        self.saver = saver
        self.active: Optional[_Accum] = None
        self.active_unit_id: Optional[str] = None
        self.units: list[dict] = []
        self.seg_counter = 0
        self.dropped_short = 0
        self.truncated = False
        self.window: Optional[_Accum] = None
        self.windows_meta: list[dict] = []
        self.window_counter = 0
        self.window_dropped = 0
        self.window_phase = NAN
        self._window_first = True

    def _open(self, ref: tuple[int, int]) -> _Accum:
        self.seg_counter += 1
        unit_id = f"{self.run_id}#segment-{self.seg_counter}" if self.long_run else self.run_id
        self.active = _Accum(self.shape, ref, parity=True)
        self.active_unit_id = unit_id
        if self.long_run:
            self._open_window(ref)
        return self.active

    def _close(self) -> None:
        if self.active is None:
            return
        acc = self.active
        uid = self.active_unit_id
        self.active = None
        self.active_unit_id = None
        if acc.n >= self.s.min_coadd_frames:
            self.units.append(self.saver(uid, acc, True))
        else:
            self.dropped_short += 1

    def close_segment(self) -> None:
        """Explicit segment boundary (two-pass mode)."""
        self._close()
        self._close_window()

    def add(self, idx: int, t: float, x: float, y: float, cells_off: np.ndarray,
            sigma_cell: float, satcell: Optional[np.ndarray], exclude: bool) -> Optional[str]:
        if exclude:
            self._close()
            self._close_window()
            return None
        if not self.s.do_coadds:
            return None
        if not (_finite(x) and _finite(y)):
            return None
        if self.active is None:
            if len(self.units) >= self.s.max_coadd_units:
                self.truncated = True
                return None
            self._open((int(math.floor(native_to_cell_float(x) + 0.5)),
                        int(math.floor(native_to_cell_float(y) + 0.5))))
        acc = self.active
        acc.add(t, idx, x, y, cells_off, sigma_cell, satcell, first_half=(acc.n % 2 == 0))
        self._add_window(idx, t, x, y, cells_off, sigma_cell, satcell)
        return self.active_unit_id

    def set_window_phase(self, t0: Optional[float]) -> None:
        """Clock the next segment's first 30 s window from the base interval start.

        FitMotion's per-segment 30 s windows start at the base interval's first
        accepted time; using the same phase keeps bin boundaries aligned even
        though frames in the guard zone are not accumulated here.
        """
        self.window_phase = t0 if (t0 is not None and _finite(t0)) else NAN
        self._window_first = True

    def _open_window(self, ref: tuple[int, int]) -> None:
        self.window_counter += 1
        phase = self.window_phase if self._window_first else NAN
        self.window = _Accum(self.shape, ref, parity=False, t_phase=phase)
        self._window_first = False

    def _add_window(self, idx: int, t: float, x: float, y: float, cells_off: np.ndarray,
                    sigma_cell: float, satcell: Optional[np.ndarray]) -> None:
        if not self.long_run:
            return
        if self.window is None:
            return
        if self.window.n > 0 and (t - self.window.t0) >= self.s.window_coadd_s:
            self._close_window()
            self._open_window((int(math.floor(native_to_cell_float(x) + 0.5)),
                               int(math.floor(native_to_cell_float(y) + 0.5))))
        if self.window is None:
            return
        self.window.add(t, idx, x, y, cells_off, sigma_cell, satcell, first_half=True)

    def _close_window(self) -> None:
        if self.window is None:
            return
        acc = self.window
        uid = self.active_unit_id
        self.window = None
        if acc.n < self.s.min_window_frames:
            self.window_dropped += 1
            return
        meta = self.saver(f"{uid or self.run_id}#window-{self.window_counter:02d}", acc, False)
        self.windows_meta.append(meta)

    def finish(self) -> tuple[list[dict], list[dict]]:
        self._close()
        self._close_window()
        return self.units, self.windows_meta


# --------------------------------------------------------------------------
# coadd SNR maps and candidate search
# --------------------------------------------------------------------------
def snr_map_from_arrays(sum32: np.ndarray, cov16: np.ndarray, var32: np.ndarray,
                        s: MeasureSettings) -> tuple[np.ndarray, np.ndarray, np.ndarray, float]:
    """Exact-variance matched-filter SNR map (unit noise per cell)."""
    covf = cov16.astype(np.float32)
    pos = covf[covf > 0]
    med = float(np.median(pos)) if pos.size else 0.0
    valid = covf >= max(1.0, s.coadd_cov_min_frac * med)
    bg = ndimage.gaussian_filter(sum32, s.coadd_bg_smooth_cells, mode="reflect")
    z = sum32 - bg
    k = _gaussian_kernel2d(s.mf_sigma_cells, s.mf_truncate).astype(np.float32)
    num = ndimage.correlate(z, k, mode="reflect")
    vv = np.where(valid, var32, 0.0).astype(np.float32)
    den2 = ndimage.correlate(vv, (k * k).astype(np.float32), mode="reflect")
    with np.errstate(divide="ignore", invalid="ignore"):
        snr = num / np.sqrt(den2)
    snr = np.where(np.isfinite(snr) & (den2 > 0), snr, 0.0).astype(np.float32)
    return snr, valid, z, med


def _border_mask(shape: tuple[int, int], b: int) -> np.ndarray:
    m = np.zeros(shape, dtype=bool)
    m[:b, :] = True
    m[-b:, :] = True
    m[:, :b] = True
    m[:, -b:] = True
    return m


def _morphology(z: np.ndarray, cx: float, cy: float, r: float = 5.0) -> dict:
    H, W = z.shape
    x0 = max(0, int(math.floor(cx - r)))
    x1 = min(W, int(math.ceil(cx + r)) + 1)
    y0 = max(0, int(math.floor(cy - r)))
    y1 = min(H, int(math.ceil(cy + r)) + 1)
    if x1 <= x0 or y1 <= y0:
        return dict(fwhm_cells=None, ellipticity=None, core_fraction=None,
                    sharpness=None, n_prof_cells=0)
    yy, xx = np.mgrid[y0:y1, x0:x1]
    rr = np.hypot(xx - cx, yy - cy)
    m = rr <= r
    zz = z[y0:y1, x0:x1]
    w = np.maximum(zz, 0.0) * m
    S = float(w.sum())
    out = dict(fwhm_cells=None, ellipticity=None, core_fraction=None,
               sharpness=None, n_prof_cells=int(m.sum()))
    if S <= 0:
        return out
    dx = xx - cx
    dy = yy - cy
    sxx = float((w * dx * dx).sum() / S)
    syy = float((w * dy * dy).sum() / S)
    sxy = float((w * dx * dy).sum() / S)
    tr = sxx + syy
    det = sxx * syy - sxy * sxy
    disc = max(0.0, tr * tr / 4.0 - det)
    l1 = tr / 2.0 + math.sqrt(disc)
    l2 = tr / 2.0 - math.sqrt(disc)
    if l1 > 0:
        out["fwhm_cells"] = float(2.3548 * math.sqrt(max(1e-6, (l1 + l2) / 2.0)))
        if l2 >= 0:
            out["ellipticity"] = float(1.0 - math.sqrt(max(0.0, l2) / l1))
    core = float((np.maximum(zz, 0.0) * (rr <= 1.5)).sum())
    out["core_fraction"] = float(core / S)
    peak = float(np.max(np.maximum(zz, 0.0) * m))
    out["sharpness"] = float(peak / max(1e-9, S / max(1, int(m.sum()))))
    return out


def find_candidates(snr: np.ndarray, valid: np.ndarray, z: np.ndarray,
                    s: MeasureSettings, halo_center: Optional[tuple[float, float]] = None
                    ) -> tuple[list[dict], list[dict]]:
    H, W = snr.shape
    border = _border_mask(snr.shape, s.coadd_border_cells)
    base = valid & ~border
    halo = np.zeros(snr.shape, dtype=bool)
    if halo_center is not None:
        xs = np.arange(W, dtype=np.float32)
        ys = np.arange(H, dtype=np.float32)
        r2 = (xs - np.float32(halo_center[0]))[None, :] ** 2 + \
             (ys - np.float32(halo_center[1]))[:, None] ** 2
        halo = r2 <= np.float32(s.coadd_halo_cells ** 2)
    cands: list[dict] = []
    struct = np.ones((3, 3), dtype=bool)
    m = base & ~halo & (snr >= s.coadd_thresh_sigma)
    if m.any():
        lab, n = ndimage.label(m, structure=struct)
        objs = ndimage.find_objects(lab)
        for i, sl in enumerate(objs):
            if sl is None:
                continue
            cy0, cx0 = sl
            x0 = max(0, cx0.start - 4)
            x1 = min(W, cx0.stop + 4)
            y0 = max(0, cy0.start - 4)
            y1 = min(H, cy0.stop + 4)
            sub = snr[y0:y1, x0:x1]
            iy, ix = np.unravel_index(int(np.argmax(sub)), sub.shape)
            peak = float(sub[iy, ix])
            cx = float(x0 + ix)
            cy = float(y0 + iy)
            sx0 = max(0, int(cx - 3))
            sx1 = min(W, int(cx + 4))
            sy0 = max(0, int(cy - 3))
            sy1 = min(H, int(cy + 4))
            ss = np.maximum(snr[sy0:sy1, sx0:sx1], 0.0)
            if ss.sum() > 0:
                yy, xx = np.mgrid[sy0:sy1, sx0:sx1]
                cx = float((ss * xx).sum() / ss.sum())
                cy = float((ss * yy).sum() / ss.sum())
            morph = _morphology(z, cx, cy)
            sigma_cells = 0.35
            if morph.get("fwhm_cells"):
                sigma_src = max(0.3, morph["fwhm_cells"] / 2.3548)
                sigma_cells = float(min(1.5, max(0.15, sigma_src / max(peak, 1.0))))
            cands.append(dict(x_cell=cx, y_cell=cy, snr_peak=peak,
                              n_cells=int((lab[sl] == (i + 1)).sum()),
                              sigma_cells=sigma_cells, morphology=morph,
                              support_odd=None, support_even=None,
                              supported_odd_even=False, cross_unit=[],
                              classification="unclassified"))
        cands.sort(key=lambda c: -c["snr_peak"])
    suppressed: list[dict] = []
    if halo_center is not None:
        m2 = base & halo & (snr >= s.coadd_thresh_sigma)
        if m2.any():
            lab2, _ = ndimage.label(m2, structure=struct)
            for sl in ndimage.find_objects(lab2):
                if sl is None:
                    continue
                sub = snr[sl]
                iy, ix = np.unravel_index(int(np.argmax(sub)), sub.shape)
                suppressed.append(dict(x_cell=float(sl[1].start + ix),
                                       y_cell=float(sl[0].start + iy),
                                       snr_peak=float(sub[iy, ix]),
                                       reason="inside_vega_halo_mask"))
            suppressed = suppressed[:s.max_suppressed_halo]
    if len(cands) > s.max_candidates_per_unit:
        cands = cands[:s.max_candidates_per_unit]
    return cands, suppressed


def _local_max_box(m: np.ndarray, v: np.ndarray, cx: float, cy: float, r: int) -> tuple[float, bool]:
    H, W = m.shape
    x0 = int(max(0, math.floor(cx - r)))
    x1 = int(min(W, math.ceil(cx + r) + 1))
    y0 = int(max(0, math.floor(cy - r)))
    y1 = int(min(H, math.ceil(cy + r) + 1))
    if x1 <= x0 or y1 <= y0:
        return NAN, False
    sub = m[y0:y1, x0:x1]
    vs = v[y0:y1, x0:x1]
    if not bool(vs.any()):
        return NAN, False
    return float(np.max(np.where(vs, sub, -np.inf))), True


def _annulus_max(m: np.ndarray, v: np.ndarray, cx: float, cy: float,
                 rad: float, band: float) -> tuple[float, bool, Optional[tuple[float, float]]]:
    H, W = m.shape
    xs = np.arange(W, dtype=np.float32)
    ys = np.arange(H, dtype=np.float32)
    r2 = (xs - np.float32(cx))[None, :] ** 2 + (ys - np.float32(cy))[:, None] ** 2
    lo = np.float32(max(0.0, rad - band)) ** 2
    hi = np.float32(rad + band) ** 2
    sel = v & (r2 >= lo) & (r2 <= hi)
    if not bool(sel.any()):
        return NAN, False, None
    vals = np.where(sel, m, -np.inf)
    idx = int(np.argmax(vals))
    iy, ix = np.unravel_index(idx, m.shape)
    return float(vals[iy, ix]), True, (float(ix), float(iy))


# --------------------------------------------------------------------------
# cross-unit candidate matching and registration
# --------------------------------------------------------------------------
def _sim_from_pairs(a1, a2, b1, b2, mirror: bool):
    za1 = complex(a1[0], -a1[1]) if mirror else complex(a1[0], a1[1])
    za2 = complex(a2[0], -a2[1]) if mirror else complex(a2[0], a2[1])
    zb1 = complex(b1[0], b1[1])
    zb2 = complex(b2[0], b2[1])
    den = za2 - za1
    if abs(den) < 1e-9:
        return None
    w = (zb2 - zb1) / den
    return w, zb1 - w * za1


def _matrix_from_w(w: complex, mirror: bool) -> list[list[float]]:
    if mirror:
        return [[float(w.real), float(w.imag)], [float(w.imag), float(-w.real)]]
    return [[float(w.real), float(-w.imag)], [float(w.imag), float(w.real)]]


def _tri_signatures(pts: np.ndarray):
    triples = list(combinations(range(len(pts)), 3))
    sig = np.zeros((len(triples), 2), dtype=np.float64)
    for k, (i, j, m) in enumerate(triples):
        a, b, c = pts[i], pts[j], pts[m]
        sides = sorted([float(np.hypot(*(a - b))), float(np.hypot(*(b - c))),
                        float(np.hypot(*(c - a)))], reverse=True)
        if sides[0] > 0:
            sig[k, 0] = sides[1] / sides[0]
            sig[k, 1] = sides[2] / sides[0]
    return triples, sig


def triangle_match(pa: np.ndarray, pb: np.ndarray, s: MeasureSettings) -> dict:
    """RANSAC-style similarity registration of two candidate sets.

    Matched-triangle hypotheses (side signatures), both parities, a
    three-combined-position-sigma mutual-nearest inlier gate, and a
    least-squares refit.  Returns status + transform + inlier indices.
    """
    out = dict(status="insufficient_candidates", n_matched=0, rotation_deg=None,
                scale=None, parity=None, rms_resid_cells=None, inlier_a=[],
                inlier_b=[], matrix=None, noncollinear=False, reason="")
    if len(pa) < 3 or len(pb) < 3:
        out["reason"] = f"candidate counts a={len(pa)} b={len(pb)}"
        return out
    ta, sa = _tri_signatures(pa)
    tb, sb = _tri_signatures(pb)
    if not ta or not tb:
        return out
    cost = np.abs(sa[:, None, :] - sb[None, :, :]).max(axis=2)
    if len(pa) > 1:
        med_side = float(np.median([np.hypot(*(pa[i] - pa[j]))
                                    for i, j in combinations(range(len(pa)), 2)]))
    else:
        med_side = 1.0
    gate = s.cand_gate_k * math.sqrt(2.0) * s.cand_pos_sigma_cells
    sig_tol = min(0.10, max(0.01, gate / max(med_side, 1.0) * 2.0))
    pairs = np.argwhere(cost <= sig_tol)
    if pairs.size == 0:
        out["reason"] = "no triangle signature match"
        return out
    order = np.argsort(cost[pairs[:, 0], pairs[:, 1]])
    pairs = pairs[order][: s.cand_triangle_max_hypotheses]
    best = None
    for (ia, ib) in pairs:
        a3 = [pa[i] for i in ta[ia]]
        b3 = [pb[i] for i in tb[ib]]
        for mirror in (False, True):
            for perm in permutations(range(3)):
                bp = [b3[perm[0]], b3[perm[1]], b3[perm[2]]]
                r = _sim_from_pairs(a3[0], a3[1], bp[0], bp[1], mirror)
                if r is None:
                    continue
                w, t = r
                if not (0.8 <= abs(w) <= 1.25):
                    continue
                za2 = complex(a3[2][0], -a3[2][1]) if mirror else complex(a3[2][0], a3[2][1])
                if abs(w * za2 + t - complex(bp[2][0], bp[2][1])) > 2.5 * gate:
                    continue
                za = np.array([complex(v[0], -v[1]) if mirror else complex(v[0], v[1]) for v in pa])
                zb = np.array([complex(v[0], v[1]) for v in pb])
                zt = w * za + t
                dmat = np.abs(zt[:, None] - zb[None, :])
                nn_a = np.argmin(dmat, axis=1)
                nn_b = np.argmin(dmat, axis=0)
                ia_, ib_ = [], []
                for i in range(len(pa)):
                    j = int(nn_a[i])
                    if int(nn_b[j]) == i and dmat[i, j] <= gate:
                        ia_.append(i)
                        ib_.append(j)
                if len(ia_) >= 2:
                    am = za[ia_]
                    bm = zb[ib_]
                    abar = am.mean()
                    bbar = bm.mean()
                    den = float(np.sum(np.abs(am - abar) ** 2))
                    if den > 0:
                        w2 = np.sum((am - abar) * np.conj(bm - bbar)) / den
                        t2 = bbar - w2 * abar
                        zt2 = w2 * za + t2
                        dmat2 = np.abs(zt2[:, None] - zb[None, :])
                        nn_a2 = np.argmin(dmat2, axis=1)
                        nn_b2 = np.argmin(dmat2, axis=0)
                        ia2, ib2 = [], []
                        for i in range(len(pa)):
                            j = int(nn_a2[i])
                            if int(nn_b2[j]) == i and dmat2[i, j] <= gate:
                                ia2.append(i)
                                ib2.append(j)
                        if len(ia2) >= len(ia_):
                            ia_, ib_ = ia2, ib2
                            w, t = w2, t2
                if len(ia_) < 3:
                    continue
                rms = float(np.sqrt(np.mean([
                    abs(w * za[i] + t - zb[j]) ** 2 for i, j in zip(ia_, ib_)])))
                score = (len(ia_), -rms)
                if best is None or score > best[0]:
                    best = (score, dict(n_in=len(ia_), ia=list(ia_), ib=list(ib_),
                                        w=w, t=t, rms=rms, mirror=mirror))
    if best is None:
        out["status"] = "no_consistent_transform"
        out["reason"] = "no hypothesis with >=3 mutual inliers"
        return out
    info = best[1]
    a_pts = pa[info["ia"]]
    if len(a_pts) >= 3:
        area = 0.0
        for (i, j, k) in combinations(range(len(a_pts)), 3):
            v1 = a_pts[j] - a_pts[i]
            v2 = a_pts[k] - a_pts[i]
            area = max(area, abs(v1[0] * v2[1] - v1[1] * v2[0]) / 2.0)
        out["noncollinear"] = bool(area >= 4.0)
    w = info["w"]
    out.update(status="matched", n_matched=info["n_in"], inlier_a=info["ia"],
               inlier_b=info["ib"],
               rotation_deg=float(math.degrees(math.atan2(w.imag, w.real))),
               scale=float(abs(w)), parity="reflected" if info["mirror"] else "direct",
               rms_resid_cells=info["rms"], matrix=_matrix_from_w(w, info["mirror"]),
               reason="ok")
    return out


def bootstrap_transform(pa: np.ndarray, pb: np.ndarray, ia: list, ib: list,
                        s: MeasureSettings, n_draws: int, seed: int) -> Optional[np.ndarray]:
    """Registration covariance draws for a matched similarity transform.

    Resamples matched star positions with per-candidate sigma and refits.
    Returns (n_draws, 2, 2) or None when the bootstrap fails.
    """
    if len(ia) < 3:
        return None
    rng = np.random.default_rng(seed)
    a = pa[ia]
    b = pb[ib]
    sig = s.cand_pos_sigma_cells
    draws = np.zeros((n_draws, 2, 2), dtype=np.float64)
    ok = 0
    for d in range(n_draws):
        am = a + rng.normal(0.0, sig, size=a.shape)
        bm = b + rng.normal(0.0, sig, size=b.shape)
        best = None
        for mirror in (False, True):
            za = np.array([complex(v[0], -v[1]) if mirror else complex(v[0], v[1]) for v in am])
            zb = np.array([complex(v[0], v[1]) for v in bm])
            abar = za.mean()
            bbar = zb.mean()
            den = float(np.sum(np.abs(za - abar) ** 2))
            if den <= 0:
                continue
            w = np.sum((za - abar) * np.conj(zb - bbar)) / den
            t = bbar - w * abar
            r = float(np.sqrt(np.mean(np.abs(w * za + t - zb) ** 2)))
            if best is None or r < best[0]:
                best = (r, w, mirror)
        if best is None:
            continue
        draws[d] = _matrix_from_w(best[1], best[2])
        ok += 1
    return draws if ok >= n_draws // 2 else None


# --------------------------------------------------------------------------
# candidate time series (flux persistence evidence)
# --------------------------------------------------------------------------
def candidate_timeseries(unit: dict, cands: list[dict], entries: list[dict],
                         rows: dict[str, dict], root: Path, out_path: Path,
                         s: MeasureSettings) -> Optional[dict]:
    """Per-frame aperture SNR at each candidate's predicted detector position.

    Uses small FITS section reads only, restricted to the unit's accumulated
    index range.  Section values are background-subtracted within the aperture,
    so the scaled/unscaled section space does not bias the SNR.  Returns a
    summary dict, or None when disabled/budgeted out/no frames qualify.
    """
    if not cands or not s.ts_enabled:
        return None
    i0 = unit.get("i0")
    i1 = unit.get("i1")
    if i0 is None or i1 is None:
        return None
    frames = []
    for i, e in enumerate(entries):
        if i < int(i0) or i > int(i1):
            continue
        row = rows.get(e["path"])
        if row is None or not _finite(row.get("x")):
            continue
        frames.append((i, e, row))
    if not frames:
        return None
    if len(frames) * len(cands) > s.ts_max_reads:
        return dict(status="skipped", reason="read_budget",
                    n_frames=len(frames), n_candidates=len(cands))
    from astropy.io import fits
    vega0 = unit.get("vega_ref_native") or [0.0, 0.0]
    series: dict[str, dict[str, list]] = {c["candidate_id"]: dict(t=[], snr=[], flux=[], move=[])
                                          for c in cands}
    for (i, e, row) in frames:
        path = _resolve(root, e["path"])
        dx = float(row["x"]) - float(vega0[0])
        dy = float(row["y"]) - float(vega0[1])
        move = bool(row.get("move_excluded"))
        try:
            with fits.open(path, memmap=True) as hdul:
                hdu = hdul[0]
                for c in cands:
                    xn = cell_coord_to_native(c["x_cell"]) + dx
                    yn = cell_coord_to_native(c["y_cell"]) + dy
                    x0 = int(math.floor(xn - s.ts_half))
                    y0 = int(math.floor(yn - s.ts_half))
                    sec = hdu.section[max(0, y0): max(0, y0) + 2 * s.ts_half,
                                      max(0, x0): max(0, x0) + 2 * s.ts_half]
                    sub = np.asarray(sec, dtype=np.float32)
                    if sub.size == 0 or sub.shape[0] < 2 * s.ts_half - 2:
                        continue
                    yy, xx = np.mgrid[0:sub.shape[0], 0:sub.shape[1]]
                    rr = np.hypot(xx - (xn - x0), yy - (yn - y0))
                    ann = (rr >= s.ts_ann_in) & (rr <= s.ts_ann_out)
                    if int(ann.sum()) < 20:
                        continue
                    bg = float(np.median(sub[ann]))
                    noise = _median_mad(sub[ann])[1]
                    ap = rr <= s.ts_ap
                    n_ap = int(ap.sum())
                    if n_ap < 20:
                        continue
                    F = float((sub[ap] - bg).sum())
                    snr = F / (noise * math.sqrt(n_ap)) if (_finite(noise) and noise > 0) else NAN
                    ser = series[c["candidate_id"]]
                    ser["t"].append(float(row["time"]))
                    ser["snr"].append(float(snr) if _finite(snr) else NAN)
                    ser["flux"].append(F)
                    ser["move"].append(bool(move))
        except Exception:
            continue
    out = dict(status="ok", n_frames=len(frames), window_s=s.ts_window_s,
               per_30s=[], overall={})
    for cid, ser in series.items():
        t = np.asarray(ser["t"], dtype=np.float64)
        snr = np.asarray(ser["snr"], dtype=np.float64)
        mvf = np.asarray(ser["move"], dtype=bool)
        if t.size == 0:
            out["per_30s"].append(dict(candidate_id=cid, n=0, windows=[]))
            continue
        win = []
        t_start = float(t.min())
        while t_start < float(t.max()):
            sel = (t >= t_start) & (t < t_start + s.ts_window_s)
            if sel.sum() >= 5:
                med = float(np.nanmedian(snr[sel]))
                win.append(dict(t0=t_start, t1=t_start + s.ts_window_s, n=int(sel.sum()),
                                median_snr=med if _finite(med) else None,
                                frac_snr_ge3=float(np.mean(snr[sel] >= 3.0))))
            t_start += s.ts_window_s
        good = snr[np.isfinite(snr)]
        out["per_30s"].append(dict(candidate_id=cid, n=int(t.size), windows=win))
        out["overall"][cid] = dict(
            n=int(t.size),
            median_snr=float(np.median(good)) if good.size else None,
            frac_snr_ge3=float(np.mean(good >= 3.0)) if good.size else None,
            n_move_excluded=int(mvf.sum()))
    try:
        keys = {f"{sanitize_id(cid)}__{k}": np.asarray(v)
                for cid, ser in series.items() for k, v in ser.items()}
        np.savez_compressed(out_path, **keys)
        out["file"] = out_path.name
    except Exception as ex:
        out["file_error"] = type(ex).__name__
    return out


# --------------------------------------------------------------------------
# plotting (matplotlib optional)
# --------------------------------------------------------------------------
def _pyplot():
    try:
        import matplotlib
        matplotlib.use("Agg", force=True)
        import matplotlib.pyplot as plt
        return plt
    except Exception:
        return None


def _stretch(img: np.ndarray) -> np.ndarray:
    v = np.asarray(img, dtype=np.float64)
    med = float(np.median(v))
    mad = 1.4826 * float(np.median(np.abs(v - med)))
    scale = max(1.0, 4.0 * mad)
    return np.arcsinh((v - med) / scale)


def plot_frame(plt, arr: np.ndarray, sat: Optional[np.ndarray], row: dict,
               unit_label: str, png: Path, candidates_native: list[tuple[float, float]],
               s: MeasureSettings) -> bool:
    try:
        fig, axes = plt.subplots(1, 2, figsize=(15, 5.6), dpi=110)
        ax = axes[0]
        ax.imshow(_stretch(arr[::2, ::2]), cmap="gray", origin="upper")
        ax.set_title(f"{unit_label} full frame (x2 downsample)", fontsize=9)
        if _finite(row.get("x")):
            ax.plot([row["x"] / 2.0], [row["y"] / 2.0], "+", color="red", ms=12, mew=1.4)
        for (cx, cy) in candidates_native:
            ax.plot([cx / 2.0], [cy / 2.0], "o", mfc="none", mec="yellow", ms=10)
        ax.text(0.01, 0.98, f"frame {row.get('frame')}  t={row.get('time')}",
                transform=ax.transAxes, color="yellow", fontsize=8, va="top")
        ax = axes[1]
        if _finite(row.get("x")):
            x0 = int(max(0, math.floor(row["x"] - s.win_half)))
            y0 = int(max(0, math.floor(row["y"] - s.win_half)))
            sub = arr[y0:y0 + 2 * s.win_half, x0:x0 + 2 * s.win_half]
            ax.imshow(_stretch(sub), cmap="gray", origin="upper",
                      extent=[x0, x0 + sub.shape[1], y0 + sub.shape[0], y0])
            if sat is not None:
                sub_sat = sat[y0:y0 + sub.shape[0], x0:x0 + sub.shape[1]]
                ys, xs = np.where(sub_sat)
                if ys.size:
                    ax.plot(xs + x0, ys + y0, "s", mfc="none", mec="red", ms=4, mew=0.5,
                            label=f"clipped {int(ys.size)}")
            th = np.linspace(0, 2 * math.pi, 181)
            for ap, col, lab in ((s.ap_alt1, "cyan", "20"), (s.ap_primary, "white", "30"),
                                 (s.ap_alt2, "blue", "40")):
                ax.plot(row["x"] + ap * np.cos(th), row["y"] + ap * np.sin(th),
                        "-", color=col, lw=0.6, alpha=0.65, label=f"ap {lab}")
            th = np.linspace(0, 2 * math.pi, 361)
            for r in (s.ann_in, s.ann_out):
                ax.plot(row["x"] + r * np.cos(th), row["y"] + r * np.sin(th),
                        "--", color="orange", lw=0.5, alpha=0.5)
            for key, col, mk, lab in (("xmoffat", "magenta", "+", "moffat"),
                                      ("xgreen1", "lime", "x", "green1"),
                                      ("xgreen2", "gold", "x", "green2")):
                yk = key.replace("xmoffat", "ymoffat").replace("xgreen1", "ygreen1") \
                        .replace("xgreen2", "ygreen2")
                if _finite(row.get(key)) and _finite(row.get(yk)):
                    ax.plot([row[key]], [row[yk]], mk, color=col, ms=8, mew=1.2, label=lab)
            ax.plot([row["x"]], [row["y"]], "+", color="white", ms=14, mew=1.6, label="primary")
            ax.legend(loc="lower right", fontsize=6, ncol=2)
            ax.set_title("native cutout, circles = apertures, dashed = bkg annulus", fontsize=9)
        else:
            ax.text(0.5, 0.5, "no centroid", ha="center", transform=ax.transAxes)
            ax.set_title("native cutout unavailable", fontsize=9)
        txt = (f"{unit_label} frame {row.get('frame')}  method={row.get('method')}  "
               f"x={row.get('x')} y={row.get('y')} err={row.get('error')}\n"
               f"flags={row.get('flags')}")
        fig.text(0.01, 0.01, txt, fontsize=7, family="monospace")
        ax.set_xlabel("native x (right) / native y (down)", fontsize=7)
        fig.tight_layout(rect=(0, 0.05, 1, 1))
        fig.savefig(png)
        plt.close(fig)
        return True
    except Exception:
        try:
            plt.close("all")
        except Exception:
            pass
        return False


def plot_coadd(plt, unit: dict, sum32: np.ndarray, cov16: np.ndarray,
               snr: np.ndarray, valid: np.ndarray, png: Path, s: MeasureSettings) -> bool:
    try:
        fig = plt.figure(figsize=(15, 10), dpi=100)
        ax1 = fig.add_subplot(2, 2, 1)
        ax1.imshow(_stretch(sum32[::2, ::2]), cmap="gray", origin="upper")
        ax1.set_title(f"{unit['id']} coadd sum (x2 decimated), n={unit.get('n_accumulated')}",
                      fontsize=9)
        ref = unit["ref"]
        for c in unit.get("candidates", []):
            ax1.plot([c["x_cell"] / 2.0], [c["y_cell"] / 2.0], "o", mfc="none",
                     mec="yellow", ms=9)
            ax1.annotate(f"c{c.get('index_in_unit')}:{c['snr_peak']:.1f}",
                         (c["x_cell"] / 2.0, c["y_cell"] / 2.0), color="yellow", fontsize=7)
        th = np.linspace(0, 2 * math.pi, 361)
        ax1.plot((ref[0] + s.coadd_halo_cells * np.cos(th)) / 2.0,
                 (ref[1] + s.coadd_halo_cells * np.sin(th)) / 2.0, "--", color="red",
                 lw=0.6, alpha=0.6)
        ax2 = fig.add_subplot(2, 2, 2)
        ax2.imshow(snr[::2, ::2], cmap="magma", origin="upper", vmin=0, vmax=8)
        ax2.set_title(f"matched-filter SNR (threshold {s.coadd_thresh_sigma} sigma)", fontsize=9)
        ax3 = fig.add_subplot(2, 2, 3)
        ax3.imshow(cov16[::2, ::2], cmap="viridis", origin="upper")
        ax3.set_title("coverage (frames per cell)", fontsize=9)
        ax4 = fig.add_subplot(2, 2, 4)
        if unit.get("candidates"):
            c = unit["candidates"][0]
            cx, cy = c["x_cell"], c["y_cell"]
            x0 = int(max(0, cx - 20))
            y0 = int(max(0, cy - 20))
            x1 = int(min(sum32.shape[1], cx + 21))
            y1 = int(min(sum32.shape[0], cy + 21))
            ax4.imshow(_stretch(sum32[y0:y1, x0:x1]), cmap="gray", origin="upper")
            ax4.set_title(f"candidate {c.get('candidate_id')} zoom  SNR={c['snr_peak']:.2f}  "
                          f"odd/even={c.get('support_odd')}/{c.get('support_even')}", fontsize=8)
        else:
            ax4.text(0.5, 0.5, "no candidates", ha="center", transform=ax4.transAxes)
        if unit.get("suppressed_by_halo"):
            ax4.text(0.02, 0.02, f"halo-suppressed: {len(unit['suppressed_by_halo'])}",
                     transform=ax4.transAxes, color="red", fontsize=7)
        fig.suptitle(f"{unit['id']}  ref=[{ref[0]},{ref[1]}]  t=[{unit.get('t0')},"
                     f"{unit.get('t1')}]", fontsize=10)
        fig.tight_layout(rect=(0, 0, 1, 0.97))
        fig.savefig(png)
        plt.close(fig)
        return True
    except Exception:
        try:
            plt.close("all")
        except Exception:
            pass
        return False


def plot_registration(plt, units: list[dict], edges: list[dict], png: Path,
                      identity_note: str = "") -> bool:
    try:
        lines = ["unit candidate counts (matched-filter SNR >= 5 sigma):"]
        for u in units:
            lines.append(f"  {u['id']:<46s} n_cand={len(u.get('candidates', [])):3d} "
                         f"n_confirmed={u.get('n_confirmed', 0):3d}")
        lines.append("")
        lines.append("pairwise candidate matching:")
        if not edges:
            lines.append("  (no unit pair with >=3 candidates on both sides)")
        for e in edges:
            extra = ""
            if e.get("status") == "matched":
                extra = (f" n_matched={e['n_matched']} rot={e.get('rotation_deg'):.2f}deg "
                         f"scale={e.get('scale'):.4f} parity={e.get('parity')}")
            lines.append(f"  {e['a']} <-> {e['b']}: {e['status']}{extra}")
        lines.append("")
        if identity_note:
            lines.append(identity_note)
        fig = plt.figure(figsize=(15, 0.26 * len(lines) + 1.6), dpi=100)
        ax = fig.add_axes([0, 0, 1, 1])
        ax.axis("off")
        ax.text(0.01, 0.99, "\n".join(lines), va="top", family="monospace", fontsize=8)
        fig.savefig(png, bbox_inches="tight")
        plt.close(fig)
        return True
    except Exception:
        try:
            plt.close("all")
        except Exception:
            pass
        return False


# --------------------------------------------------------------------------
# long-run segmentation (authoritative: vega_stats.detect_long_move)
# --------------------------------------------------------------------------
def segment_long_run(entries: list[dict], rows: list[dict], s: MeasureSettings,
                     run_id: str) -> dict:
    """Authoritative long-run segmentation for coadd splitting and row assignment.

    Calls ``vega_stats.detect_long_move`` (FitMotion) on the accepted primary-star
    positions so segment ids ``<run>#segment-k`` match the per-segment fits.
    vega_stats returns guard bounds *inside* the t0..t1 intervals (e.g. the
    pre-move segment has guard_t1 = t1 - 2 s) and fits the base intervals
    (long_move.fit_interval_note = base).  Row segment ids therefore follow the
    base interval [t0, t1] so they match the fitted frames, while coadds and
    30 s windows are built only inside the guarded inner interval
    [max(t0, guard_t0), min(t1, guard_t1)] and window bins are clocked from the
    base interval start to keep phase aligned with vega_stats windows.  Frames
    outside the base intervals are move_excluded.  Falls back to this module's
    ``offline_move_analysis`` (same rule family) when the stats module is
    unavailable, recording the fallback.
    """
    n = len(entries)
    times = np.array([_to_float(r.get("time")) for r in rows], dtype=np.float64)
    xs = np.array([_to_float(r.get("x")) for r in rows], dtype=np.float64)
    ys = np.array([_to_float(r.get("y")) for r in rows], dtype=np.float64)
    acc = (np.array([bool(r.get("usable")) for r in rows], dtype=bool)
           & np.array([bool(r.get("usable_time", True)) for r in rows], dtype=bool)
           & np.isfinite(times) & np.isfinite(xs) & np.isfinite(ys))
    out = dict(source=None, available=False, detected=None, separated=None,
               move_start=None, move_end=None, settle_end=None,
               quiet_median_px=None, status=None, n_accepted=int(acc.sum()),
               accepted_span_s=None, events=[], notes=[], error=None,
               fallback=None, segments=[], coadd_intervals=[], rows_assigned=0)
    if out["n_accepted"] >= 2:
        tt = times[acc]
        out["accepted_span_s"] = float(tt.max() - tt.min())
    raw = None
    try:
        from vega_stats import detect_long_move
        res = detect_long_move(times[acc], xs[acc], ys[acc])
        if isinstance(res, dict):
            raw = res
            out["source"] = s.segmentation_source
            out["available"] = True
    except Exception as ex:
        out["error"] = f"{type(ex).__name__}: {ex}"
    if raw is None:
        out["source"] = "vega_measure.offline_move_analysis"
        fb = offline_move_analysis(times, xs, ys, acc, s)
        evs = fb.get("events") or []
        raw = dict(detected=fb.get("detected"), separated=fb.get("separated"),
                   status=fb.get("status"),
                   move_start=(evs[0]["t0"] if evs else None),
                   move_end=(evs[-1]["t1"] if evs else None),
                   settle_end=(evs[-1].get("t_settle_end") if evs else None),
                   quiet_median_px=fb.get("quiet_scatter"),
                   events=evs, notes=fb.get("notes") or [],
                   segments=[dict(index=sg["index"], t0=sg["t0"], t1=sg["t1"],
                                  guard_t0=sg["guard_t0"], guard_t1=sg["guard_t1"])
                             for sg in (fb.get("segments") or [])])
        out["fallback"] = dict(status=fb.get("status"),
                               sensitivity_changed=fb.get("sensitivity_changed"),
                               n_candidates=fb.get("n_candidates"),
                               quiet_scatter=fb.get("quiet_scatter"),
                               exclusions=fb.get("exclusions"))
    for k in ("detected", "separated", "move_start", "move_end", "settle_end",
              "quiet_median_px", "status"):
        if k in raw:
            out[k] = raw.get(k)
    out["notes"] = [str(v) for v in (raw.get("notes") or [])]
    out["events"] = raw.get("events") or []
    segs_in = list(raw.get("segments") or [])
    out["unlocalized_move"] = False
    out["unresolved_move"] = None
    if not segs_in:
        detected = out.get("detected")
        movable = out.get("move_start") is not None
        if (detected is False or detected is None) or not movable:
            finite_t = times[np.isfinite(times)]
            if finite_t.size:
                segs_in = [dict(t0=float(finite_t.min()), t1=float(finite_t.max()))]
                out["unlocalized_move"] = bool(detected is True and movable is False)
                out["notes"].append(
                    "no move separated (status={}): treated the whole run as one stable "
                    "segment{}".format(
                        raw.get("status"),
                        "; possible unlocalized move, no stats rate produced"
                        if out["unlocalized_move"] else ""))
        else:
            out["unresolved_move"] = dict(move_start=out.get("move_start"),
                                          move_end=out.get("move_end"),
                                          settle_end=out.get("settle_end"))
            out["notes"].append(
                "move detected but not separated (status={}): no segment/window coadds "
                "for this run (move-spanning aggregation withheld); detected interval "
                "move_start..move_end reported for masking".format(raw.get("status")))
    order = np.argsort(times, kind="stable")
    tsorted = times[order]

    def frame_range(t_lo: float, t_hi: float):
        if not (_finite(t_lo) and _finite(t_hi)) or t_hi < t_lo:
            return None
        a = int(np.searchsorted(tsorted, t_lo, side="left"))
        b = int(np.searchsorted(tsorted, t_hi, side="right")) - 1
        if b < a or a >= n or b < 0:
            return None
        a = max(0, a)
        b = min(n - 1, b)
        idx = order[a: b + 1]
        return int(idx.min()), int(idx.max()), int(idx.size)

    segs = []
    for sg in segs_in:
        t0 = _to_float(sg.get("t0"))
        t1 = _to_float(sg.get("t1"))
        if not (_finite(t0) and _finite(t1)) or t1 <= t0:
            continue
        g0 = _to_float(sg.get("guard_t0"), t0)
        g1 = _to_float(sg.get("guard_t1"), t1)
        co_lo = max(t0, g0)
        co_hi = min(t1, g1)
        fr = frame_range(co_lo, co_hi) if co_hi > co_lo else None
        frs = frame_range(t0, t1)
        segs.append(dict(index=0, t0=t0, t1=t1, guard_t0=g0, guard_t1=g1,
                         coadd_t0=co_lo if fr else None, coadd_t1=co_hi if fr else None,
                         i0=fr[0] if fr else None, i1=fr[1] if fr else None,
                         n=fr[2] if fr else 0,
                         n_usable=int(acc[fr[0]: fr[1] + 1].sum()) if fr else 0,
                         stable_i0=frs[0] if frs else None,
                         stable_i1=frs[1] if frs else None))
    segs.sort(key=lambda z: z["t0"])
    segs = [sg for sg in segs if sg.get("i0") is not None]
    for k, sg in enumerate(segs, start=1):
        sg["index"] = k
    out["segments"] = segs
    out["coadd_intervals"] = [dict(index=sg["index"], i0=sg["i0"], i1=sg["i1"],
                                   t0=sg["coadd_t0"], t1=sg["coadd_t1"],
                                   window_t0=sg["t0"]) for sg in segs]
    seg_of = np.zeros(n, dtype=np.int64)
    for sg in segs:
        # Rows take the base stable interval [t0, t1]: vega_stats fits exactly these
        # frames (long_move.fit_interval_note = base).  Coadds are built only inside
        # the guarded inner interval [max(t0, guard_t0), min(t1, guard_t1)], so a few
        # guard-zone frames per segment are in the fits but not in that coadd.
        a = sg.get("stable_i0")
        b = sg.get("stable_i1")
        if a is None or b is None:
            continue
        seg_of[a: b + 1] = sg["index"]
    unresolved = bool(out.get("detected") and out.get("separated") is False)
    for i, row in enumerate(rows):
        row["segment"] = int(seg_of[i]) if seg_of[i] > 0 else None
        row["move_excluded"] = bool(seg_of[i] == 0)
        if seg_of[i] == 0:
            fl = str(row.get("flags") or "")
            extra = ";move_excluded" + (";segmentation_unresolved" if unresolved else "")
            row["flags"] = (fl + extra).strip(";")
    out["rows_assigned"] = int((seg_of > 0).sum())
    return out


# --------------------------------------------------------------------------
# caching
# --------------------------------------------------------------------------
def _run_signature(entries: list[dict], s: MeasureSettings) -> str:
    payload = {"settings": s.signature(), "schema": CACHE_SCHEMA,
               "frames": [[e.get("path"), _to_int(e.get("frame")), _to_float(e.get("time")),
                           _to_float(e.get("exposure")), bool(e.get("usable_time", True))]
                          for e in entries]}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()


def _cache_path(cache_dir: Path, run_id: str) -> Path:
    return cache_dir / (sanitize_id(run_id) + ".json")


def load_cache(cache_dir: Path, run_id: str, signature: str,
               s: MeasureSettings) -> Optional[dict]:
    p = _cache_path(cache_dir, run_id)
    if not p.exists():
        return None
    try:
        obj = json.loads(p.read_text())
    except Exception:
        return None
    if obj.get("schema") != CACHE_SCHEMA or obj.get("version") != MODULE_VERSION:
        return None
    if obj.get("signature") != signature:
        return None
    if s.validate_cache_sources:
        sizes = obj.get("source_sizes") or {}
        for path, size in sizes.items():
            fp = Path(path)
            try:
                if not fp.exists() or (size and int(fp.stat().st_size) != int(size)):
                    return None
            except Exception:
                return None
    return obj


def cache_files_present(obj: dict, measure_dir: Path) -> bool:
    """Verify that coadd npz files referenced by a cache entry still exist."""
    for meta in list(obj.get("units") or []) + list(obj.get("windows") or []):
        rel = meta.get("file")
        if not rel:
            return False
        if not (measure_dir / rel).exists():
            return False
    return True


def save_cache(cache_dir: Path, run_id: str, obj: dict) -> None:
    p = _cache_path(cache_dir, run_id)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(obj, allow_nan=True, default=str))
    tmp.replace(p)


# --------------------------------------------------------------------------
# manifest handling
# --------------------------------------------------------------------------
def _normalize_manifest(manifest: list[dict], root: Path) -> list[dict]:
    out = []
    for e in manifest:
        p = dict(e)
        rel = str(p.get("path", ""))
        p["path"] = rel
        dirpath = str(Path(rel).parent)
        run = p.get("run")
        if not run:
            p["run"] = dirpath
        else:
            run = str(run)
            if rel.startswith(run + "/"):
                p["run"] = run
            elif Path(run).name == Path(dirpath).name:
                p["run"] = dirpath
            else:
                p["run"] = dirpath
        p["frame"] = _to_int(p.get("frame"))
        p["time"] = _to_float(p.get("time"))
        if not _finite(p["time"]) and p.get("date_obs"):
            try:
                p["time"] = datetime.fromisoformat(
                    str(p["date_obs"]).replace("Z", "+00:00")).replace(
                    tzinfo=timezone.utc).timestamp()
            except Exception:
                p["time"] = NAN
        p["exposure"] = _to_float(p.get("exposure"))
        p["usable_time"] = bool(p.get("usable_time", True))
        out.append(p)
    return out


def _group_runs(entries: list[dict]) -> list[tuple[str, list[dict]]]:
    order: list[str] = []
    groups: dict[str, list[dict]] = {}
    for e in entries:
        r = e["run"]
        if r not in groups:
            groups[r] = []
            order.append(r)
        groups[r].append(e)
    out = []
    for r in order:
        g = groups[r]
        g.sort(key=lambda e: (_to_float(e.get("time"), float("inf")), e.get("frame") or 0))
        out.append((r, g))
    return out


def _validate_manifest(entries: list[dict], runs: list[tuple[str, list[dict]]],
                       root: Path) -> dict:
    missing = []
    for e in entries:
        if not _resolve(root, e["path"]).exists():
            missing.append(e["path"])
            if len(missing) >= 20:
                break
    per_run = {}
    for run_id, g in runs:
        times = np.array([e.get("time", NAN) for e in g], dtype=np.float64)
        frames = [e.get("frame") for e in g]
        expo = sorted({round(_to_float(e.get("exposure")), 6) for e in g})
        ft = times[np.isfinite(times)]
        mono = bool(np.all(np.diff(ft) >= 0)) if ft.size > 1 else True
        per_run[run_id] = dict(
            n=len(g), frame_first=frames[0] if frames else None,
            frame_last=frames[-1] if frames else None,
            time_first=float(ft[0]) if ft.size else None,
            time_last=float(ft[-1]) if ft.size else None,
            span_seconds=float(ft[-1] - ft[0]) if ft.size > 1 else None,
            exposure_values=expo, state=g[0].get("state"), stage=g[0].get("stage"),
            time_monotonic=mono,
            n_time_ambiguous=int(sum(1 for e in g if not bool(e.get("usable_time", True)))),
            n_duplicate_frames=int(len(g) - len(set(frames))),
            n_nonfinite_time=int(len(g) - ft.size))
    return dict(n_entries=len(entries), n_runs=len(runs), runs=per_run,
                missing_files=missing, missing_count=len(missing),
                total_time_ambiguous=int(sum(1 for e in entries
                                             if not bool(e.get("usable_time", True)))))


def _load_manifest_csv(path: Path) -> list[dict]:
    out = []
    with path.open() as f:
        for row in csv.DictReader(f):
            row["frame"] = _to_int(row.get("frame"))
            row["time"] = _to_float(row.get("time"))
            row["exposure"] = _to_float(row.get("exposure"))
            row["usable_time"] = str(row.get("usable_time", "True")).strip().lower() \
                in ("true", "1", "yes")
            out.append(row)
    return out


# --------------------------------------------------------------------------
# per-run processing
# --------------------------------------------------------------------------
def _crop_window(big: np.ndarray, bx0: int, by0: int, xc: float, yc: float, half: int):
    """Crop +-half around (xc, yc) from ``big`` (origin bx0, by0).

    Returns (sub, x0, y0) or (None, 0, 0) when the crop is not fully contained.
    """
    H, W = big.shape
    x0 = int(math.floor(xc - half))
    y0 = int(math.floor(yc - half))
    x1 = int(math.ceil(xc + half))
    y1 = int(math.ceil(yc + half))
    if x0 < bx0 or y0 < by0 or x1 > bx0 + W or y1 > by0 + H:
        return None, 0, 0
    return big[y0 - by0: y1 - by0, x0 - bx0: x1 - bx0], x0, y0


def _crop_bool(mask: Optional[np.ndarray], bx0: int, by0: int, x0: int, y0: int,
               shape: tuple[int, int]) -> Optional[np.ndarray]:
    if mask is None:
        return None
    H, W = mask.shape
    if x0 < bx0 or y0 < by0 or x0 + shape[1] > bx0 + W or y0 + shape[0] > by0 + H:
        return None
    return mask[y0 - by0: y0 - by0 + shape[0], x0 - bx0: x0 - bx0 + shape[1]]


def _method_slopes_for(rows: list[dict], keys: list[str]) -> dict:
    out = {}
    for k in keys:
        tt = []
        vv = []
        for r in rows:
            if not r.get("usable") or not r.get("usable_time", True):
                continue
            if _finite(r.get(k)) and _finite(r.get("time")):
                tt.append(r["time"])
                vv.append(r[k])
        out[k] = _ols_slope(tt, vv)
    return out


def _method_checks_for(rows: list[dict]) -> dict:
    out = {}
    for k in ("x20", "y20", "x40", "y40", "xmoffat", "ymoffat",
              "xgreen1", "ygreen1", "xgreen2", "ygreen2"):
        base = "x" if k[0] == "x" else "y"
        dx = []
        dt = []
        for r in rows:
            if not r.get("usable") or r.get("method") != "flux30":
                continue
            if _finite(r.get(k)) and _finite(r.get(base)) and _finite(r.get("time")):
                dx.append(float(r[k] - r[base]))
                dt.append(float(r["time"]))
        med, mad = _median_mad(dx)
        entry = dict(n=len(dx))
        if dx:
            entry.update(median=med, mad=mad, slope_diff_px_s=_ols_slope(dt, dx))
        out[k] = entry
    gx = [(r["xgreen1"] - r["xgreen2"], r["ygreen1"] - r["ygreen2"]) for r in rows
          if _finite(r.get("xgreen1")) and _finite(r.get("xgreen2"))
          and _finite(r.get("ygreen1")) and _finite(r.get("ygreen2"))]
    if gx:
        mx, sx = _median_mad([v[0] for v in gx])
        my, sy = _median_mad([v[1] for v in gx])
        out["green1_minus_green2"] = dict(n=len(gx), median_dx=mx, mad_dx=sx,
                                          median_dy=my, mad_dy=sy)
    return out


def _derived_summary(rows: list[dict]) -> dict:
    seg_ids = [r.get("segment") for r in rows if isinstance(r.get("segment"), int)]
    segments = []
    for k in sorted(set(seg_ids)):
        sub = [r for r in rows if r.get("segment") == k]
        st = [r["time"] for r in sub if _finite(r.get("time"))]
        segments.append(dict(
            index=int(k), n=len(sub),
            n_usable=sum(1 for r in sub if r.get("usable")),
            t0=float(min(st)) if st else None,
            t1=float(max(st)) if st else None,
            span_seconds=float(max(st) - min(st)) if len(st) > 1 else None,
            method_slopes=_method_slopes_for(sub, SUPPORT_KEYS)))
    return dict(method_checks=_method_checks_for(rows),
                method_slopes=_method_slopes_for(rows, SUPPORT_KEYS),
                segments=segments)


class RunProcessor:
    def __init__(self, run_id: str, entries: list[dict], root: Path, dirs: dict,
                 s: MeasureSettings):
        self.run_id = run_id
        self.entries = entries
        self.root = root
        self.dirs = dirs
        self.s = s
        self.n_frames = len(entries)
        self.is_long = len(entries) >= s.segment_min_frames
        self.two_pass = bool(self.is_long and s.two_pass_long)
        self.rows: list[dict] = []
        self.flags_list: list[list[str]] = []
        self.warnings: list[str] = []
        self.frame_exceptions: list[str] = []
        self.header_mismatch: dict[str, int] = {}
        self.first_detail: dict[str, Any] = {}
        self.reacquire_log: list[dict] = []
        self.lost_frames: list[Any] = []
        self.read_errors = 0
        self.force_full = 0
        self.track: list[tuple[float, float, float]] = []
        self.last_pos: Optional[tuple[float, float]] = None
        self._shape: Optional[tuple[int, int]] = None
        self.cells_shape: Optional[tuple[int, int]] = None
        self.mean_sigma: list[float] = []
        self.expected: dict = {}
        self.watcher = MoveWatcher(s)
        self.manager: Optional[CoaddManager] = None
        self._coadd_meta: list[dict] = []
        self.segmentation: Optional[dict] = None

    # ------------------------------------------------------------------
    # shared helpers
    # ------------------------------------------------------------------
    def _note_mismatch(self, key: str, got: Any, want: Any) -> None:
        if str(got) != str(want):
            self.header_mismatch[key] = self.header_mismatch.get(key, 0) + 1
            self.first_detail.setdefault(key, f"got={got!r} want={want!r}")

    def _check_meta(self, meta: dict) -> None:
        if self._shape is None:
            self._shape = tuple(int(v) for v in meta["shape"])
            self.cells_shape = (self._shape[0] // 2, self._shape[1] // 2)
            self.expected = dict(meta)
            return
        for k in ("shape", "bitpix", "bzero", "bscale", "roworder", "dtype"):
            self._note_mismatch(k, meta.get(k), self.expected.get(k))

    def _median_dt(self) -> float:
        tt = [t for (t, _, _) in self.track if _finite(t)]
        if len(tt) < 2:
            return NAN
        return float(np.median(np.diff(tt)))

    def _predict(self, t: float) -> Optional[tuple[float, float]]:
        pts = [(tt, xx, yy) for (tt, xx, yy) in self.track
               if _finite(tt) and _finite(xx) and _finite(yy)]
        if not pts:
            return None
        last = pts[-1]
        if not _finite(t) or t <= last[0]:
            return last[1], last[2]
        dt = t - last[0]
        vx = vy = 0.0
        if len(pts) >= 3:
            tt = np.array([p[0] for p in pts[-15:]])
            xx = np.array([p[1] for p in pts[-15:]])
            yy = np.array([p[2] for p in pts[-15:]])
            tt = tt - tt.mean()
            den = float((tt * tt).sum())
            if den > 0:
                vx = float((tt * (xx - xx.mean())).sum() / den)
                vy = float((tt * (yy - yy.mean())).sum() / den)
                vx = max(-600.0, min(600.0, vx))
                vy = max(-600.0, min(600.0, vy))
        mdt = self._median_dt()
        dt_cap = min(dt, 5.0 * mdt) if (_finite(mdt) and mdt > 0) else dt
        return last[1] + vx * dt_cap, last[2] + vy * dt_cap

    def _moffat_selected(self, e: dict, sff: int) -> bool:
        """Canonical Moffat secondary sampling: all clipped frames, plus a
        deterministic numeric frame-token modulo sample (0/1 = every frame)."""
        mod = int(getattr(self.s, "moffat_sample_mod", 0) or 0)
        if sff > 0 or mod <= 1:
            return True
        tok = _to_int(e.get("frame"))
        if tok is None:
            return True
        return (int(tok) % mod) == 0

    def _detect_sigma(self, cells: Optional[np.ndarray] = None) -> float:
        """Cell-noise sigma for detection gating.

        Uses recent measured pixel noise when available; otherwise a robust
        cell-image estimate for the current frame (so the first frame of a run
        is not gated more permissively than later frames).
        """
        vals = [v for v in self.mean_sigma[-21:] if _finite(v)]
        if vals:
            return 2.0 * float(np.median(vals))
        if cells is not None and cells.size:
            _, sig = _median_mad(cells[::4, ::4].astype(np.float64))
            if _finite(sig) and sig > 0:
                return max(2.0 * float(sig), 1.0)
        return 5.0

    @staticmethod
    def _window_sat(sub: np.ndarray, sat_value: float):
        if sub.size == 0:
            return 0, None
        if float(sub.max()) < sat_value - 0.5:
            return 0, None
        m = sub == np.float32(sat_value)
        return int(m.sum()), m

    def _common_row(self, e: dict) -> dict:
        row = {k: NAN for k in REQUIRED_KEYS}
        row.update({k: None for k in EXTRA_KEYS})
        row.update(dict(path=e.get("path"), run=self.run_id, time=_to_float(e.get("time")),
                        star_id="vega", frame=_to_int(e.get("frame")),
                        state=e.get("state"), stage=e.get("stage"),
                        exposure=_to_float(e.get("exposure")),
                        usable_time=bool(e.get("usable_time", True)),
                        date_obs=e.get("date_obs"), segment=None, segment_online=None,
                        move_excluded=False, flags=""))
        row["usable"] = False  # never leave NaN here: NaN is truthy downstream
        return row

    def _log_reacquire(self, e: dict, last_pos, coarse: dict) -> None:
        if len(self.reacquire_log) < self.s.max_reacquire_log:
            self.reacquire_log.append(dict(
                frame=e.get("frame"), time=_to_float(e.get("time")),
                from_x=last_pos[0] if last_pos else None,
                from_y=last_pos[1] if last_pos else None,
                to_x=cell_coord_to_native(coarse["x_cell"]),
                to_y=cell_coord_to_native(coarse["y_cell"]), mode=coarse.get("mode")))

    def _read_error_notes(self, e: dict, ex: Exception) -> None:
        self.read_errors += 1
        if len(self.frame_exceptions) < 20:
            self.frame_exceptions.append(f"{e.get('path')}: {type(ex).__name__}: {ex}")

    def _flux_drop_check(self, row: dict, flags: list[str]) -> None:
        s = self.s
        hist = [r["flux"] for r in self.rows[-s.flux_drop_window:]
                if _finite(r.get("flux")) and r.get("star_id") == "vega"]
        if len(hist) >= max(5, s.flux_drop_window // 4):
            med = float(np.median(hist))
            if med > 0 and row["flux"] < s.flux_drop_frac * med:
                flags.append("flux_drop")

    def _finish_row(self, row: dict, m: dict, flags: list[str], sff: int,
                    seg_online: Optional[str], sat_scope_window: bool = False) -> None:
        s = self.s
        prim = m["prim"]
        mof = m["moffat"]
        mof12 = m.get("moffat12")
        saturated = sff > 0
        method = "none"
        x = y = err = NAN
        us = False
        if (not saturated) and prim["ok"]:
            x, y = prim["x"], prim["y"]
            method = "flux30"
            us = True
            if not prim["converged"]:
                flags.append("centroid_no_converge")
            if _finite(prim["sigx"]) and _finite(prim["sigy"]):
                err = math.hypot(prim["sigx"], prim["sigy"])
        elif mof["ok"]:
            x, y = mof["x"], mof["y"]
            method = "moffat_wing"
            us = True
            if saturated:
                flags.append("saturated_moffat_primary")
            if _finite(mof["sigx"]) and _finite(mof["sigy"]):
                err = math.hypot(mof["sigx"], mof["sigy"])
        elif saturated:
            flags.append("saturated_moffat_failed")
        else:
            flags.append("centroid_failed")
        if not mof["ok"] and mof.get("reason") not in ("not_run", "not_sampled"):
            flags.append("moffat_fail_" + str(mof["reason"]).replace(":", "_")[:40])
        elif mof["ok"]:
            if _finite(mof["rms"]) and mof["rms"] > s.moffat_rms_max:
                flags.append("moffat_rms_high")
            if mof.get("at_bound"):
                flags.append("moffat_at_bound")
            if mof.get("solver_success") is False:
                flags.append("moffat_solver_incomplete")
        if _finite(x) and self._shape is not None:
            H, W = self._shape
            if (x < s.ap_primary or x > W - s.ap_primary
                    or y < s.ap_primary or y > H - s.ap_primary):
                flags.append("edge_aperture")
                us = False
            elif (x < s.ann_out or x > W - s.ann_out or y < s.ann_out or y > H - s.ann_out):
                flags.append("annulus_clipped")
        sat_count = 0
        if _finite(x) and m.get("emask") is not None:
            XX, YY = m["XX"], m["YY"]
            apm = ((XX - x) ** 2 + (YY - y) ** 2) <= s.ap_primary ** 2
            sat_count = int((apm & (~m["emask"])).sum())
        snr = NAN
        if (_finite(prim["flux"]) and _finite(m.get("noise_cell"))
                and m["noise_cell"] > 0 and prim["n_ap"] > 0):
            snr = float(prim["flux"] / (m["noise_cell"] * math.sqrt(prim["n_ap"])))
        row.update({
            "x": x, "y": y, "usable": bool(us), "error": err,
            "flux": prim["flux"] if _finite(prim["flux"]) else NAN,
            "peak": prim["peak"] if _finite(prim["peak"]) else NAN,
            "background": m["plane"]["c"], "noise": m["noise"],
            "width": prim["width"], "ellipticity": prim["ellipticity"],
            "saturation": sat_count,
            "x20": m["a20"]["x"], "y20": m["a20"]["y"],
            "x40": m["a40"]["x"], "y40": m["a40"]["y"],
            "xmoffat": mof["x"], "ymoffat": mof["y"],
            "xgreen1": m["green"]["xgreen1"], "ygreen1": m["green"]["ygreen1"],
            "xgreen2": m["green"]["xgreen2"], "ygreen2": m["green"]["ygreen2"],
            "method": method, "n_iter": prim["n_iter"], "snr": snr,
            "xmoffat12": mof12["x"] if (mof12 and mof12["ok"]) else NAN,
            "ymoffat12": mof12["y"] if (mof12 and mof12["ok"]) else NAN,
            "moffat_rms": mof["rms"],
            "moffat_sampled": bool(m.get("moffat_sampled", False)),
            "saturation_full_frame": int(sff),
            "segment_online": seg_online,
        })
        if sat_scope_window and sff > 0:
            flags.append("sat_count_window_scoped")

    def _record_measurement(self, idx: int, e: dict, row: dict, flags: list[str],
                            m: dict, sff: int, t: float, mode: str,
                            cells_full: Optional[np.ndarray] = None,
                            satcell_full: Optional[np.ndarray] = None) -> dict:
        s = self.s
        self.mean_sigma.append(m["noise"] if _finite(m["noise"]) else NAN)
        px = py = NAN
        if m["prim"]["ok"]:
            px, py = m["prim"]["x"], m["prim"]["y"]
        elif m["moffat"]["ok"]:
            px, py = m["moffat"]["x"], m["moffat"]["y"]
        ret = {}
        if _finite(px) and _finite(py):
            if _finite(t):
                ret = self.watcher.update(idx, t, px, py)
            if ret.get("trigger"):
                self.force_full = 2
                if (self.last_pos and math.hypot(px - self.last_pos[0],
                                                 py - self.last_pos[1]) > s.big_step_full_px):
                    self.force_full = 3
                flags.append("watcher_trigger")
            self.track.append((t, px, py))
            if len(self.track) > 40:
                self.track = self.track[-40:]
            self.last_pos = (px, py)
        seg_online = None
        exclude = bool(ret.get("exclude"))
        if mode == "single" and self.manager is not None and cells_full is not None \
                and _finite(px) and _finite(py):
            bg = m["plane"]["c"] if _finite(m["plane"]["c"]) else 0.0
            cells_full -= np.float32(4.0 * bg)
            sig_cell = m.get("noise_cell") if _finite(m.get("noise_cell")) else NAN
            seg_online = self.manager.add(idx, t, px, py, cells_full, sig_cell,
                                          satcell_full, exclude)
        self._finish_row(row, m, flags, sff, seg_online,
                         sat_scope_window=(mode != "single"))
        if exclude:
            row["move_excluded"] = True
        if _finite(row.get("flux")):
            self._flux_drop_check(row, flags)
        row["flags"] = ";".join(flags)
        self.rows.append(row)
        self.flags_list.append(flags)
        return row

    # ------------------------------------------------------------------
    # single-pass frame processing (short runs, and long runs if two-pass off)
    # ------------------------------------------------------------------
    def _process_single(self, idx: int, e: dict) -> dict:
        s = self.s
        row = self._common_row(e)
        flags: list[str] = []
        if not bool(e.get("usable_time", True)):
            flags.append("time_ambiguous")
        path = _resolve(self.root, e["path"])
        try:
            arr, meta = load_frame(path)
        except Exception as ex:
            self._read_error_notes(e, ex)
            flags.append("load_error")
            self.lost_frames.append(e.get("frame"))
            row["flags"] = ";".join(flags)
            self.rows.append(row)
            self.flags_list.append(flags)
            return row
        self._check_meta(meta)
        if self.manager is None and self.cells_shape is not None and s.do_coadds:
            self.manager = CoaddManager(self.run_id, self.cells_shape, s,
                                        long_run=self.is_long, saver=self._save_coadd)
        exp = _to_float(e.get("exposure"))
        if _finite(exp) and _finite(meta.get("exptime")) and abs(exp - meta["exptime"]) > 1e-6:
            self._note_mismatch("exptime_vs_manifest", meta["exptime"], exp)
        if meta.get("date_obs") is None:
            self._note_mismatch("date_obs_missing", None, "present")
        sff, sat, satcell = sat_info(arr, meta["sat_value"])
        if sff > 0:
            flags.append("saturated")
        cells = cell_image(arr)
        sig_est = self._detect_sigma(cells)
        t = row["time"]
        force = self.force_full > 0 or self.last_pos is None
        mdt = self._median_dt()
        if (not force) and _finite(t) and _finite(mdt) and mdt > 0 and self.track:
            if (t - self.track[-1][0]) > 10.0 * mdt:
                force = True
        coarse = None
        if force:
            coarse = detect_full(cells, sig_est, s)
            if coarse is not None and self.last_pos is not None:
                self._log_reacquire(e, self.last_pos, coarse)
        else:
            pred = self._predict(t)
            if pred is not None:
                coarse = detect_local(cells, sig_est, native_to_cell_float(pred[0]),
                                      native_to_cell_float(pred[1]), s)
            if coarse is None:
                coarse = detect_full(cells, sig_est, s)
                if coarse is not None and self.last_pos is not None:
                    self._log_reacquire(e, self.last_pos, coarse)
        if coarse is None:
            flags.append("source_lost")
            self.lost_frames.append(e.get("frame"))
            self.force_full = 2
            row["flags"] = ";".join(flags)
            self.rows.append(row)
            self.flags_list.append(flags)
            return row
        self.force_full = max(0, self.force_full - 1)
        cx = cell_coord_to_native(coarse["x_cell"])
        cy = cell_coord_to_native(coarse["y_cell"])
        sub, x0, y0 = _native_window(arr, cx, cy, s.win_half)
        if sub is None:
            flags.append("source_lost")
            row["flags"] = ";".join(flags)
            self.rows.append(row)
            self.flags_list.append(flags)
            return row
        satwin = sat[y0: y0 + sub.shape[0], x0: x0 + sub.shape[1]] if sat is not None else None
        m = measure_window(sub, x0, y0, cx, cy, cells, 0, 0, satwin, satcell, s,
                           do_moffat=self._moffat_selected(e, sff))
        return self._record_measurement(idx, e, row, flags, m, sff, t, "single",
                                        cells_full=cells, satcell_full=satcell)

    # ------------------------------------------------------------------
    # two-pass long-run processing
    # ------------------------------------------------------------------
    def _process_long_pass_a(self, idx: int, e: dict) -> dict:
        s = self.s
        row = self._common_row(e)
        flags: list[str] = []
        if not bool(e.get("usable_time", True)):
            flags.append("time_ambiguous")
        path = _resolve(self.root, e["path"])
        t = row["time"]
        mdt = self._median_dt()
        need_full = self.last_pos is None or self.force_full > 0
        if (_finite(t) and _finite(mdt) and mdt > 0 and self.track
                and (t - self.track[-1][0]) > 10.0 * mdt):
            need_full = True
        # ---- full-frame reacquisition path ----
        if need_full:
            try:
                arr, meta = load_frame(path)
            except Exception as ex:
                self._read_error_notes(e, ex)
                flags.append("load_error")
                self.lost_frames.append(e.get("frame"))
                row["flags"] = ";".join(flags)
                self.rows.append(row)
                self.flags_list.append(flags)
                return row
            self._check_meta(meta)
            sff, sat, satcell = sat_info(arr, meta["sat_value"])
            if sff > 0:
                flags.append("saturated")
            cells = cell_image(arr)
            sig_est = self._detect_sigma(cells)
            coarse = detect_full(cells, sig_est, s)
            if coarse is None:
                flags.append("source_lost")
                self.lost_frames.append(e.get("frame"))
                self.force_full = 2
                row["flags"] = ";".join(flags)
                self.rows.append(row)
                self.flags_list.append(flags)
                return row
            if self.last_pos is not None:
                self._log_reacquire(e, self.last_pos, coarse)
            self.force_full = max(0, self.force_full - 1)
            cx = cell_coord_to_native(coarse["x_cell"])
            cy = cell_coord_to_native(coarse["y_cell"])
            sub, x0, y0 = _native_window(arr, cx, cy, s.win_half)
            if sub is None:
                flags.append("source_lost")
                row["flags"] = ";".join(flags)
                self.rows.append(row)
                self.flags_list.append(flags)
                return row
            satwin = sat[y0: y0 + sub.shape[0], x0: x0 + sub.shape[1]] if sat is not None else None
            m = measure_window(sub, x0, y0, cx, cy, cells, 0, 0, satwin, satcell, s,
                               do_moffat=self._moffat_selected(e, sff))
            return self._record_measurement(idx, e, row, flags, m, sff, t, "longA")
        # ---- cutout prediction path ----
        pred = self._predict(t)
        if pred is None:
            self.force_full = 1
            return self._process_long_pass_a(idx, e)
        try:
            sub0, meta0, x00, y00, _clip0 = load_frame_window(path, pred[0], pred[1], s.read_half)
        except Exception as ex:
            self._read_error_notes(e, ex)
            flags.append("load_error")
            self.lost_frames.append(e.get("frame"))
            row["flags"] = ";".join(flags)
            self.rows.append(row)
            self.flags_list.append(flags)
            return row
        self._check_meta(meta0)
        sff0, satwin0 = self._window_sat(sub0, meta0["sat_value"])
        cells0, cx00, cy00, satcell0 = cells_from_window(sub0, x00, y00, satwin0)
        sig_est = self._detect_sigma(cells0)
        coarse = detect_local(cells0, sig_est, native_to_cell_float(pred[0]),
                              native_to_cell_float(pred[1]), s, origin=(cx00, cy00))
        if coarse is None:
            self.force_full = 1
            return self._process_long_pass_a(idx, e)
        self.force_full = max(0, self.force_full - 1)
        cx = cell_coord_to_native(coarse["x_cell"])
        cy = cell_coord_to_native(coarse["y_cell"])
        sub, x0, y0 = _crop_window(sub0, x00, y00, cx, cy, s.win_half)
        if sub is not None:
            satwin = _crop_bool(satwin0, x00, y00, x0, y0, sub.shape)
            sff = int(satwin.sum()) if satwin is not None else 0
            cells_m, cx0, cy0, satcell_m = cells_from_window(sub, x0, y0, satwin)
            m = measure_window(sub, x0, y0, cx, cy, cells_m, cx0, cy0,
                               satwin, satcell_m, s,
                               do_moffat=self._moffat_selected(e, sff))
        else:
            try:
                sub, meta2, x0, y0, _clip = load_frame_window(path, cx, cy, s.win_half + 6)
            except Exception as ex:
                self._read_error_notes(e, ex)
                flags.append("load_error")
                self.lost_frames.append(e.get("frame"))
                row["flags"] = ";".join(flags)
                self.rows.append(row)
                self.flags_list.append(flags)
                return row
            self._check_meta(meta2)
            sff, satwin = self._window_sat(sub, meta2["sat_value"])
            cells_m, cx0, cy0, satcell_m = cells_from_window(sub, x0, y0, satwin)
            m = measure_window(sub, x0, y0, cx, cy, cells_m, cx0, cy0,
                               satwin, satcell_m, s,
                               do_moffat=self._moffat_selected(e, sff))
        if sff > 0:
            flags.append("saturated")
        if _clip0:
            flags.append("cutout_clipped")
        return self._record_measurement(idx, e, row, flags, m, sff, t, "longA")

    def repair_selected(self, entries: list[dict],
                        priors: dict[str, tuple[float, float]]) -> list[dict]:
        """Re-measure only selected frames using prior positions as ROI seeds.

        Used for the selective repair of previously unusable/clipped/missing
        rows: each frame is measured from a predicted cutout around the prior
        position; only a genuine detection failure triggers a full-frame
        reacquisition and is then reported as source_lost.
        """
        out = []
        for i, e in enumerate(entries):
            pri = priors.get(str(e.get("path"))) or priors.get(str(e.get("frame")))
            seeded = bool(pri is not None and _finite(pri[0]) and _finite(pri[1]))
            if seeded:
                t0 = _to_float(e.get("time"), 0.0)
                self.last_pos = (float(pri[0]), float(pri[1]))
                self.track = [(t0, float(pri[0]), float(pri[1]))]
            else:
                self.last_pos = None
                self.track = []
            self.force_full = 0
            row = self._process_long_pass_a(i, e)
            row["repair_seeded"] = seeded
            row["prior_x"] = float(pri[0]) if seeded else NAN
            row["prior_y"] = float(pri[1]) if seeded else NAN
            out.append(row)
        return out

    def _pass_coadd(self, intervals: list[dict]) -> tuple[list[dict], list[dict]]:
        s = self.s
        if not intervals or not s.do_coadds or self.cells_shape is None:
            self.warnings.append("long-run coadds skipped: "
                                 + ("no stable intervals returned" if not intervals
                                    else "coadds disabled"))
            return [], []
        self.manager = CoaddManager(self.run_id, self.cells_shape, s, long_run=True,
                                    saver=self._save_coadd)
        for iv in intervals:
            self.manager.set_window_phase(iv.get("window_t0"))
            for i in range(int(iv["i0"]), int(iv["i1"]) + 1):
                if i < 0 or i >= len(self.rows):
                    continue
                row = self.rows[i]
                x = row.get("x")
                y = row.get("y")
                t = row.get("time")
                if not (_finite(x) and _finite(y) and _finite(t)):
                    continue
                path = _resolve(self.root, self.entries[i]["path"])
                try:
                    arr, meta = load_frame(path)
                except Exception as ex:
                    self._read_error_notes(self.entries[i], ex)
                    continue
                self._check_meta(meta)
                _sff, _sat, satcell = sat_info(arr, meta["sat_value"])
                cells = cell_image(arr)
                bg = row.get("background")
                bg = float(bg) if _finite(bg) else 0.0
                cells -= np.float32(4.0 * bg)
                noise = row.get("noise")
                sig_cell = 2.0 * float(noise) if (_finite(noise) and float(noise) > 0) else NAN
                self.manager.add(i, float(t), float(x), float(y), cells, sig_cell,
                                 satcell, exclude=False)
            self.manager.close_segment()
        units, windows = self.manager.finish()
        self._relabel_units(units, windows)
        seg = self.segmentation or {}
        src = seg.get("source")
        unloc = bool(seg.get("unlocalized_move"))
        note = ("coadd built over a possible unlocalized move; no stats rate is produced "
                "for this run" if unloc else None)
        for meta in list(units) + list(windows):
            meta["segmentation_source"] = src
            meta["unlocalized_move"] = unloc
            if note:
                meta["stats_note"] = note
        self._window_measurement_stats(windows)
        return units, windows

    def _relabel_units(self, units: list[dict], windows: list[dict]) -> None:
        units.sort(key=lambda u: _to_float(u.get("t0"), 0.0))
        mapping = []
        for k, u in enumerate(units, start=1):
            old = u.get("unit_id")
            new = f"{self.run_id}#segment-{k}"
            u["unit_id"] = new
            u["id"] = new
            for j, c in enumerate(u.get("candidates", []), start=1):
                c["candidate_id"] = f"{new}#cand-{j}"
                c["unit_id"] = new
            mapping.append((old, new, u.get("i0"), u.get("i1")))
        for w in windows:
            wi0 = w.get("i0")
            for (old, new, i0, i1) in mapping:
                if i0 is None or i1 is None or wi0 is None:
                    continue
                if i0 <= wi0 <= i1:
                    w["unit_id"] = new
                    break

    def _window_measurement_stats(self, windows: list[dict]) -> None:
        for w in windows:
            i0 = w.get("i0")
            i1 = w.get("i1")
            if i0 is None or i1 is None:
                continue
            rws = self.rows[max(0, int(i0)): int(i1) + 1]
            pos = [(r["x"], r["y"]) for r in rws
                   if r.get("usable") and _finite(r.get("x"))]
            noise = [r["noise"] for r in rws if _finite(r.get("noise"))]
            flux = [r["flux"] for r in rws if _finite(r.get("flux"))]
            w["measurement_stats"] = dict(
                n=len(rws),
                n_usable=len(pos),
                median_x=float(np.median([p[0] for p in pos])) if pos else None,
                median_y=float(np.median([p[1] for p in pos])) if pos else None,
                median_pixel_noise=float(np.median(noise)) if noise else None,
                median_flux=float(np.median(flux)) if flux else None,
                n_saturated=int(sum(1 for r in rws if (r.get("saturation_full_frame") or 0) > 0)))

    def _save_coadd(self, unit_id: str, acc: _Accum, is_segment: bool) -> dict:
        s = self.s
        name = sanitize_id(unit_id)
        npz = self.dirs["coadds"] / f"{name}.npz"
        sum32 = acc.sum.astype(np.float32)
        var32 = acc.var.astype(np.float32)
        rel = None
        try:
            np.savez(npz, sum=sum32, var=var32, cov=acc.cov, mask=acc.mask)
            rel = str(npz.relative_to(self.dirs["measure"]))
        except Exception as ex:
            self.warnings.append(f"coadd save failed {name}: {type(ex).__name__}")
        cands: list[dict] = []
        suppressed: list[dict] = []
        snr_summary = None
        vega_med = None
        if acc.xs:
            vega_med = [native_to_cell_float(float(np.median(np.asarray(acc.xs)))),
                        native_to_cell_float(float(np.median(np.asarray(acc.ys))))]
        if is_segment:
            try:
                snr, valid, z, med_cov = snr_map_from_arrays(sum32, acc.cov, var32, s)
                halo = (vega_med[0], vega_med[1]) if vega_med else \
                    (float(acc.ref[0]), float(acc.ref[1]))
                cands, suppressed = find_candidates(snr, valid, z, s, halo)
                odd_snr = odd_valid = even_snr = even_valid = None
                if (acc.odd_cov is not None and acc.even_cov is not None
                        and int(acc.odd_cov.sum()) > 0 and int(acc.even_cov.sum()) > 0):
                    odd_snr, odd_valid, _, _ = snr_map_from_arrays(
                        acc.odd_sum.astype(np.float32), acc.odd_cov,
                        acc.odd_var.astype(np.float32), s)
                    even_snr, even_valid, _, _ = snr_map_from_arrays(
                        acc.even_sum.astype(np.float32), acc.even_cov,
                        acc.even_var.astype(np.float32), s)
                for k, c in enumerate(cands, start=1):
                    c["candidate_id"] = f"{unit_id}#cand-{k}"
                    c["index_in_unit"] = k
                    c["unit_id"] = unit_id
                    if odd_snr is not None:
                        so, ok1 = _local_max_box(odd_snr, odd_valid, c["x_cell"], c["y_cell"], 2)
                        se, ok2 = _local_max_box(even_snr, even_valid, c["x_cell"], c["y_cell"], 2)
                        c["support_odd"] = so if ok1 else None
                        c["support_even"] = se if ok2 else None
                        c["supported_odd_even"] = bool(
                            ok1 and ok2 and _finite(so) and _finite(se)
                            and so > s.coadd_half_min_sigma and se > s.coadd_half_min_sigma)
                    else:
                        c["supported_odd_even"] = False
                snr_summary = dict(median_cov=med_cov, n_valid_cells=int(valid.sum()),
                                   max_snr=float(snr.max()) if snr.size else None,
                                   n_saturated_cells=int((acc.mask > 0).sum()))
            except Exception as ex:
                self.warnings.append(f"candidate detection failed {unit_id}: "
                                     f"{type(ex).__name__}")
        sig_vals = [v for v in self.mean_sigma if _finite(v)]
        meta = dict(id=unit_id, unit_id=unit_id,
                    kind="segment" if is_segment else "window", run=self.run_id,
                    file=rel, ref=[int(acc.ref[0]), int(acc.ref[1])], n=int(acc.n),
                    n_accumulated=int(acc.n), t0=acc.t0, t1=acc.t1,
                    i0=acc.i0, i1=acc.i1, n_sat_contributions=int(acc.n_sat),
                    coverage=acc.coverage_stats(),
                    vega_ref_native=([float(acc.xs[0]), float(acc.ys[0])]
                                     if acc.xs else None),
                    vega_cell_med=vega_med, candidates=cands,
                    suppressed_by_halo=suppressed, snr_summary=snr_summary,
                    median_pixel_noise=(float(np.median(sig_vals)) if sig_vals else None),
                    n_confirmed=0)
        self._coadd_meta.append(meta)
        return meta

    # ------------------------------------------------------------------
    # orchestration
    # ------------------------------------------------------------------
    def run(self) -> dict:
        self._coadd_meta = []
        t_start = _time.perf_counter()
        n = len(self.entries)
        limit = min(n, int(self.s.max_frames_per_run)) if self.s.max_frames_per_run else n
        if self.two_pass:
            for i in range(limit):
                self._process_long_pass_a(i, self.entries[i])
                if self.s.verbose and (i + 1) % 1000 == 0:
                    print(f"  {self.run_id}: pass A {i + 1}/{limit}", flush=True)
            self.segmentation = segment_long_run(self.entries[:limit], self.rows, self.s,
                                                 self.run_id)
            self.segmentation["online_events"] = self.watcher.events
            units, windows = self._pass_coadd(self.segmentation.get("coadd_intervals") or [])
        else:
            for i in range(limit):
                self._process_single(i, self.entries[i])
                if self.s.verbose and (i + 1) % 1000 == 0:
                    print(f"  {self.run_id}: {i + 1}/{limit} frames", flush=True)
            units, windows = self.manager.finish() if self.manager else ([], [])
            if self.is_long:
                seg_of = np.zeros(len(self.rows), dtype=np.int64)
                ev = self.watcher.events
                k = 0
                excl = np.zeros(len(self.rows), dtype=bool)
                for evt in ev:
                    a = max(0, int(evt.get("i0") or 0))
                    b = min(len(self.rows) - 1, int(evt.get("i1") or 0))
                    excl[a: b + 1] = True
                for i in range(len(self.rows)):
                    if excl[i]:
                        self.rows[i]["segment"] = None
                        self.rows[i]["move_excluded"] = True
                        fl = str(self.rows[i].get("flags") or "")
                        self.rows[i]["flags"] = (fl + ";move_excluded").strip(";")
                    else:
                        if i == 0 or excl[i - 1]:
                            k += 1
                        self.rows[i]["segment"] = k
                        self.rows[i]["move_excluded"] = False
                self.segmentation = dict(source="vega_measure.online_watcher",
                                         detected=bool(ev), separated=bool(ev),
                                         events=ev, segments=None, coadd_intervals=None,
                                         notes=["online watcher splitting used "
                                                "(two_pass_long disabled)"])
            else:
                for row in self.rows:
                    row["segment"] = 1
                    row["move_excluded"] = False
                self.segmentation = dict(source="none", detected=False, separated=True,
                                         events=[], segments=[],
                                         notes=["short run: single segment"])
        summary = self._summary(units, windows)
        summary["wall_seconds"] = _time.perf_counter() - t_start
        return dict(rows=self.rows, flags=self.flags_list, units=units,
                    windows=windows, move=self.segmentation, summary=summary)

    def _summary(self, units: list[dict], windows: list[dict]) -> dict:
        s = self.s
        rows = self.rows
        flags = self.flags_list

        def count(flag: str) -> int:
            return sum(1 for f in flags if flag in f)

        times = np.array([r["time"] if _finite(r.get("time")) else NAN for r in rows])
        ft = times[np.isfinite(times)]
        span = float(ft.max() - ft.min()) if ft.size else None
        acc_t = times[np.isfinite(times)
                      & np.array([bool(r.get("usable_time", True)) for r in rows])]
        span_acc = float(acc_t.max() - acc_t.min()) if acc_t.size else None
        dts = np.diff(ft) if ft.size > 1 else np.array([])
        pos = np.array([[r["x"], r["y"]] for r in rows
                        if r.get("usable") and _finite(r.get("x"))])
        fluxes = np.array([r["flux"] if _finite(r.get("flux")) else NAN for r in rows])
        noise = np.array([r["noise"] if _finite(r.get("noise")) else NAN for r in rows])
        snr = np.array([r["snr"] if _finite(r.get("snr")) else NAN for r in rows])
        summ = dict(
            run=self.run_id,
            n_frames=len(rows),
            n_usable=int(sum(1 for r in rows if r.get("usable"))),
            n_time_usable=int(sum(1 for r in rows if r.get("usable_time"))),
            n_saturated=int(count("saturated")),
            n_saturated_frames_full=int(sum(1 for r in rows
                                            if (r.get("saturation_full_frame") or 0) > 0)),
            n_lost=count("source_lost"),
            n_edge=count("edge_aperture"),
            n_annulus_clipped=count("annulus_clipped"),
            n_moffat_sampled=int(sum(1 for r in rows if r.get("moffat_sampled"))),
            n_moffat_failed=int(sum(1 for r in rows if r.get("moffat_sampled")
                                      and not _finite(r.get("xmoffat")))),
            n_no_converge=count("centroid_no_converge"),
            n_flux_drop=count("flux_drop"),
            n_time_ambiguous=count("time_ambiguous"),
            n_watcher_triggers=count("watcher_trigger"),
            n_reacquired=len(self.reacquire_log),
            n_read_errors=self.read_errors,
            n_frame_exceptions=len(self.frame_exceptions),
            span_seconds=span,
            accepted_span_seconds=span_acc,
            cadence_median_s=float(np.median(dts)) if dts.size else None,
            cadence_min_s=float(np.min(dts)) if dts.size else None,
            cadence_max_s=float(np.max(dts)) if dts.size else None,
            n_gaps_over_0p2s=int((dts > 0.2).sum()) if dts.size else 0,
            median_snr=float(np.nanmedian(snr)) if np.isfinite(snr).any() else None,
            median_noise=float(np.nanmedian(noise)) if np.isfinite(noise).any() else None,
            median_flux=float(np.nanmedian(fluxes)) if np.isfinite(fluxes).any() else None,
            first_position=([float(pos[0][0]), float(pos[0][1])] if pos.size else None),
            last_position=([float(pos[-1][0]), float(pos[-1][1])] if pos.size else None),
            net_displacement_px=(float(math.hypot(*(pos[-1] - pos[0])))
                                 if pos.size >= 2 else None),
            **_derived_summary(rows),
            segmentation_summary=(dict(source=self.segmentation.get("source"),
                                       detected=self.segmentation.get("detected"),
                                       separated=self.segmentation.get("separated"),
                                       n_segments=len(self.segmentation.get("segments") or []),
                                       n_coadd_intervals=len(self.segmentation.get("coadd_intervals") or []),
                                       rows_assigned=self.segmentation.get("rows_assigned"),
                                       notes=self.segmentation.get("notes"))
                                  if self.segmentation else None),
            reacquire_log=self.reacquire_log,
            lost_frames=self.lost_frames[:50],
            lost_frames_count=len(self.lost_frames),
            frame_exceptions=self.frame_exceptions,
            header_mismatch=self.header_mismatch,
            header_first_mismatch_detail=self.first_detail,
            warnings=self.warnings,
            coadd_units=[u["unit_id"] for u in units],
            coadd_windows=[w.get("id") for w in windows],
            n_coadd_windows=len(windows),
            two_pass=bool(self.two_pass),
            shape=list(self._shape) if self._shape else None,
            segmentation=self.segmentation,
        )
        return summ


# --------------------------------------------------------------------------
# cross-unit evidence, classification and registration block
# --------------------------------------------------------------------------
def _load_unit_arrays(unit: dict, measure_dir: Path) -> Optional[dict]:
    rel = unit.get("file")
    if not rel:
        return None
    p = Path(rel)
    if not p.is_absolute():
        p = measure_dir / p
    if not p.exists():
        return None
    try:
        z = np.load(p, allow_pickle=False)
        return dict(sum=np.asarray(z["sum"]), var=np.asarray(z["var"]),
                    cov=np.asarray(z["cov"]), mask=np.asarray(z["mask"]))
    except Exception:
        return None


def _cross_unit_evidence(units: list[dict], measure_dir: Path, s: MeasureSettings) -> list[dict]:
    """Sample every candidate in every other unit's SNR map.

    Two discrimination probes (translation model, documented limitation):

    * detector spot: the same absolute cell coordinates (coadd coordinates are
      detector coordinates at each unit's reference epoch);
    * field spot / radius circle: the same offset from Vega (candidate
      recurrence), the circle scan being rotation-tolerant.

    A source persisting at the detector spot while Vega moved is defect
    evidence; recurrence at the field spot / on the radius circle is star
    evidence.  Pairwise triangle matching is attempted for unit pairs with
    >= 3 candidates each and can promote candidates to measured registration.
    """
    edges: list[dict] = []
    cand_units = [u for u in units if len(u.get("candidates") or []) >= 3]
    for i in range(len(cand_units)):
        for j in range(i + 1, len(cand_units)):
            ua, ub = cand_units[i], cand_units[j]
            pa_all = np.array([[c["x_cell"], c["y_cell"]] for c in ua["candidates"]],
                              dtype=np.float64)
            pb_all = np.array([[c["x_cell"], c["y_cell"]] for c in ub["candidates"]],
                              dtype=np.float64)
            keep_a = np.argsort([-c["snr_peak"] for c in ua["candidates"]])[: s.cand_triangle_max_pts]
            keep_b = np.argsort([-c["snr_peak"] for c in ub["candidates"]])[: s.cand_triangle_max_pts]
            m = triangle_match(pa_all[keep_a], pb_all[keep_b], s)
            edge = dict(a=ua["id"], b=ub["id"], status=m["status"],
                        n_matched=int(m["n_matched"]),
                        rotation_deg=m.get("rotation_deg"), scale=m.get("scale"),
                        parity=m.get("parity"), rms_resid_cells=m.get("rms_resid_cells"),
                        noncollinear=bool(m.get("noncollinear")),
                        inlier_candidates=[], reason=m.get("reason"))
            if m["status"] == "matched":
                edge["inlier_candidates"] = [
                    dict(a=ua["candidates"][int(keep_a[k])]["candidate_id"],
                         b=ub["candidates"][int(keep_b[l])]["candidate_id"])
                    for k, l in zip(m["inlier_a"], m["inlier_b"])]
                draws = bootstrap_transform(pa_all[keep_a], pb_all[keep_b],
                                            m["inlier_a"], m["inlier_b"], s,
                                            s.matrix_draws, seed=20261006 + 17 * i + j)
                if draws is not None and m.get("matrix") is not None:
                    edge["matrix"] = m["matrix"]
                    edge["matrix_draws"] = draws.tolist()
                    edge["basis"] = ua["id"]
                    edge["parity_tested"] = True
                    edge["matches"] = int(m["n_matched"])
                else:
                    edge["status"] = "matched_no_covariance"
                    edge["reason"] = "registration bootstrap failed"
            edges.append(edge)
    for j, uj in enumerate(units):
        arrays = _load_unit_arrays(uj, measure_dir)
        if arrays is None:
            for ui in units:
                if ui is uj:
                    continue
                for c in ui.get("candidates") or []:
                    c["cross_unit"].append(dict(unit=uj["id"], status="no_coadd"))
            continue
        snr_j, valid_j, _, _ = snr_map_from_arrays(arrays["sum"], arrays["cov"],
                                                   arrays["var"], s)
        vega_j = uj.get("vega_cell_med") or [float(uj["ref"][0]), float(uj["ref"][1])]
        for ui in units:
            if ui is uj:
                continue
            vega_i = ui.get("vega_cell_med") or [float(ui["ref"][0]), float(ui["ref"][1])]
            dx_cells = float(vega_j[0]) - float(vega_i[0])
            dy_cells = float(vega_j[1]) - float(vega_i[1])
            det_shift_cells = 0.5 * math.hypot(2.0 * dx_cells, 2.0 * dy_cells)
            for c in ui.get("candidates") or []:
                cx, cy = float(c["x_cell"]), float(c["y_cell"])
                field_x = cx + dx_cells
                field_y = cy + dy_cells
                rec, rec_ok, _ = _local_max_box(snr_j, valid_j, field_x, field_y, 2)
                det, det_ok, _ = _local_max_box(snr_j, valid_j, cx, cy, 2)
                rad = math.hypot(cx - float(vega_i[0]), cy - float(vega_i[1]))
                circ, circ_ok, circ_pos = _annulus_max(snr_j, valid_j,
                                                       float(vega_j[0]), float(vega_j[1]),
                                                       rad, 2.0)
                c["cross_unit"].append(dict(
                    unit=uj["id"], kind=uj.get("kind"),
                    detector_shift_cells=det_shift_cells,
                    field_spot_snr=rec if rec_ok else None,
                    field_spot_valid=bool(rec_ok),
                    detector_spot_snr=det if det_ok else None,
                    detector_spot_valid=bool(det_ok),
                    radius_cells=rad,
                    circle_max_snr=circ if circ_ok else None,
                    circle_max_angle_deg=(math.degrees(math.atan2(
                        circ_pos[1] - float(vega_j[1]), circ_pos[0] - float(vega_j[0])))
                        if circ_ok else None),
                    informative=bool(det_shift_cells >= 5.0)))
    return edges


def _classify_candidates(units: list[dict], edges: list[dict], s: MeasureSettings) -> int:
    confirmed: set[str] = set()
    for e in edges:
        if e.get("status") == "matched" and int(e.get("n_matched") or 0) >= 3 \
                and e.get("noncollinear"):
            for pair in e.get("inlier_candidates", []):
                confirmed.add(pair["a"])
                confirmed.add(pair["b"])
    n_conf = 0
    for u in units:
        u_conf = 0
        for c in u.get("candidates") or []:
            fields = [e for e in c.get("cross_unit", []) if e.get("field_spot_snr") is not None]
            dets = [e for e in c.get("cross_unit", []) if e.get("detector_spot_snr") is not None]
            field_ev = [e for e in fields
                        if e["field_spot_snr"] >= s.cand_rec_min_snr
                        and (e.get("detector_spot_snr") is None
                             or e["field_spot_snr"] > e["detector_spot_snr"] + s.cand_margin)]
            det_ev = [e for e in dets
                      if e["detector_spot_snr"] >= s.cand_rec_min_snr
                      and (e.get("field_spot_snr") is None
                           or e["detector_spot_snr"] > e["field_spot_snr"] + s.cand_margin)]
            circle_ev = [e for e in c.get("cross_unit", [])
                         if e.get("circle_max_snr") is not None
                         and e["circle_max_snr"] >= s.cand_rec_min_snr]
            if c["candidate_id"] in confirmed:
                c["classification"] = "confirmed_cross_run"
                n_conf += 1
                u_conf += 1
            elif len(det_ev) >= 2 and not field_ev and not circle_ev:
                c["classification"] = "detector_fixed_suspect"
            elif field_ev or circle_ev:
                c["classification"] = "recurring_rotation_unresolved"
            elif c.get("supported_odd_even"):
                c["classification"] = "single_unit_candidate"
            else:
                c["classification"] = "unconfirmed"
            c["evidence"] = dict(n_field_units=len(field_ev), n_detector_units=len(det_ev),
                                 n_circle_units=len(circle_ev),
                                 informative_units=int(sum(1 for e in c.get("cross_unit", [])
                                                           if e.get("informative"))))
        u["n_confirmed"] = u_conf
    return n_conf


def _registration_block(units: list[dict], edges: list[dict], field_support: bool,
                        scale_support: bool, field_rationale: str,
                        scale_rationale: str, s: MeasureSettings) -> dict:
    matched = [e for e in edges if e.get("status") == "matched"
               and int(e.get("n_matched") or 0) >= 3 and e.get("noncollinear")]
    adj: dict[str, list] = {}
    for e in matched:
        if e.get("matrix") is None or e.get("matrix_draws") is None:
            continue
        a, b = e["a"], e["b"]
        m_ab = np.asarray(e["matrix"], dtype=np.float64)
        d_ab = np.asarray(e["matrix_draws"], dtype=np.float64)
        adj.setdefault(a, []).append((b, m_ab, d_ab, int(e["n_matched"])))
        try:
            if d_ab.ndim == 3 and d_ab.shape[0] >= 2:
                inv_draws = np.linalg.inv(d_ab)
            else:
                inv_draws = None
            adj.setdefault(b, []).append((a, np.linalg.inv(m_ab), inv_draws,
                                          int(e["n_matched"])))
        except np.linalg.LinAlgError:
            continue
    n_draws = int(s.matrix_draws)
    ident = [[1.0, 0.0], [0.0, 1.0]]
    ident_draws = np.tile(np.eye(2, dtype=np.float64), (n_draws, 1, 1))
    transforms: dict[str, dict] = {}
    seen: set[str] = set()
    components: list[list[str]] = []
    for node in [u["id"] for u in units]:
        if node in seen or node not in adj:
            continue
        basis = node
        comp = [node]
        seen.add(node)
        transforms[basis] = dict(
            basis=basis, matches=0, parity_tested=True, matrix=ident,
            matrix_draws=ident_draws.tolist(),
            note="component basis: identity by definition (no registration step)")
        queue = [(node, np.eye(2, dtype=np.float64), ident_draws, 0)]
        while queue:
            cur, cur_m, cur_draws, cur_n = queue.pop(0)
            for (nxt, m_edge, d_edge, n_edge) in adj.get(cur, []):
                if nxt in seen:
                    continue
                seen.add(nxt)
                comp.append(nxt)
                m_new = cur_m @ np.linalg.inv(m_edge)
                if cur_draws is not None and d_edge is not None and d_edge.ndim == 3:
                    try:
                        d_new = cur_draws @ np.linalg.inv(d_edge)
                    except np.linalg.LinAlgError:
                        d_new = None
                else:
                    d_new = None
                if d_new is None:
                    continue
                n_new = n_edge if cur_n == 0 else min(cur_n, n_edge)
                entry = dict(basis=basis, matches=int(n_new), parity_tested=True,
                             matrix=[[float(m_new[0, 0]), float(m_new[0, 1])],
                                     [float(m_new[1, 0]), float(m_new[1, 1])]],
                             matrix_draws=(d_new.tolist() if d_new is not None else None))
                transforms[nxt] = entry
                queue.append((nxt, m_new, d_new, n_new))
        components.append(comp)
    n_measured = sum(1 for k, v in transforms.items() if int(v.get("matches") or 0) > 0)
    transformed_ids = set()
    for e in matched:
        for pair in e.get("inlier_candidates", []):
            transformed_ids.add(pair["a"])
            transformed_ids.add(pair["b"])
    n_confirmed = int(sum(1 for u in units for c in (u.get("candidates") or [])
                          if c.get("classification") == "confirmed_cross_run"))
    if n_measured > 0:
        status = "registered_measured"
    elif matched:
        status = "matched_but_no_transform"
    elif units:
        status = "conditional_identity_only"
    else:
        status = "no_coadds"
    identity_entry = dict(
        basis="identity-common-pixels", matches=0, parity_tested=False, matrix=ident,
        matrix_draws=None, uncertainty="unquantified",
        provenance=("user confirms the camera orientation and native-focus optics were "
                    "unchanged across every capture"),
        note=("identity linear part only (translation is not applied to vectors); "
              "authorizes conditional common-pixel-coordinate vector subtraction and "
              "physical-speed f, but is NOT a measured registration"),
    )
    identity_basis = dict(
        authorized=True, basis="identity-common-pixels", linear_part_identity=True,
        independent_registration=bool(n_measured > 0),
        residual_registration_uncertainty="unquantified",
        provenance=identity_entry["provenance"],
        scope=("conditional common-pixel-coordinate vector subtraction and physical-speed "
               "f; not a measured transform and not a claim of registration precision"),
    )
    block = dict(
        status=status,
        confirmed_star_count=n_confirmed,
        n_candidates_total=int(sum(len(u.get("candidates") or []) for u in units)),
        stars_per_unit={u["id"]: dict(n_candidates=len(u.get("candidates") or []),
                                      n_confirmed=int(u.get("n_confirmed") or 0))
                        for u in units},
        matches=[{k: v for k, v in e.items() if k != "matrix_draws"} for e in matched],
        transform=transforms,
        native_to_common=transforms,
        conditional_native_to_common={u["id"]: dict(identity_entry) for u in units},
        identity_basis=identity_basis,
        components=components,
        units=[u["id"] for u in units],
        three_noncollinear_confirmed=bool(n_measured > 0),
        vector_transforms_produced=sorted(transformed_ids),
        field_support=bool(field_support),
        field_support_rationale=field_rationale,
        scale_support=bool(scale_support),
        scale_support_rationale=scale_rationale,
        limitations=[
            "Measured transforms require >=3 non-collinear matched stars with tested "
            "parity; conditional identity subtraction rests on the user confirmation "
            "above and its residual registration uncertainty is unquantified.",
            "field_support records the user-confirmed single-target session and "
            "on-sensor Vega presence; it is not an image-registered field overlap.",
            "scale_support records identical sensor/binning/frame geometry and "
            "unchanged native-focus optics; there is no independent plate solution, so "
            "the 0.498473 arcsec/px scale is nominal optics.",
        ],
    )
    return block


# --------------------------------------------------------------------------
# annotations
# --------------------------------------------------------------------------
def _annotate_run(plt, run_id: str, group: list[dict], rows_by_path: dict,
                  units: list[dict], dirs: dict, s: MeasureSettings,
                  name_map: dict, files: list[str], warnings: list[str],
                  root: Path, move: Optional[dict]) -> None:
    cand_native = []
    for u in units:
        for c in u.get("candidates") or []:
            cand_native.append((cell_coord_to_native(c["x_cell"]),
                                cell_coord_to_native(c["y_cell"])))
    picks: list[tuple[int, str]] = []
    usable_idx = [i for i, e in enumerate(group)
                  if rows_by_path.get(e["path"], {}).get("usable")]
    if not usable_idx:
        usable_idx = list(range(len(group)))
    if usable_idx:
        picks.append((usable_idx[0], "first"))
        picks.append((usable_idx[len(usable_idx) // 2], "middle"))
        picks.append((usable_idx[-1], "last"))
    for u in units:
        i0 = u.get("i0")
        i1 = u.get("i1")
        if i0 is None or i1 is None:
            continue
        tag = str(u.get("unit_id") or u.get("id")).rsplit("#", 1)[-1]
        picks.append((int(i0), f"{tag}-first"))
        picks.append((int(i1), f"{tag}-last"))
    if move:
        segs = move.get("segments") or []
        for k in range(len(segs) - 1):
            picks.append((int(segs[k]["i1"]), f"pre-move-{k + 1}"))
            picks.append((int(segs[k + 1]["i0"]), f"post-move-{k + 1}"))
    seen: set[int] = set()
    for (i, kind) in picks:
        if i in seen or i < 0 or i >= len(group):
            continue
        seen.add(i)
        e = group[i]
        row = rows_by_path.get(e["path"])
        if row is None:
            continue
        try:
            arr, meta = load_frame(_resolve(root, e["path"]))
            _sff, sat, _satcell = sat_info(arr, meta["sat_value"])
        except Exception as ex:
            warnings.append(f"annotation read failed {e.get('path')}: {type(ex).__name__}")
            continue
        png = dirs["plots"] / (sanitize_id(f"{run_id}__{kind}__f{row.get('frame')}") + ".png")
        ok = plot_frame(plt, arr, sat, row, run_id, png, cand_native, s)
        if ok:
            files.append(str(png.relative_to(dirs["measure"])))
            name_map[png.stem] = f"{run_id}#{kind}"
        else:
            warnings.append(f"annotation plot failed {png.name}")


# --------------------------------------------------------------------------
# selective repair of previously unusable/clipped/missing rows
# --------------------------------------------------------------------------
def load_prior_rows(cache_dir: Path) -> dict[str, dict]:
    """Read prior per-run caches (read-only); returns prior rows keyed by path."""
    out: dict[str, dict] = {}
    for p in sorted(Path(cache_dir).glob("*.json")):
        try:
            obj = json.loads(p.read_text())
        except Exception:
            continue
        for r in obj.get("rows") or []:
            out[str(r.get("path"))] = r
    return out


def repair_rows(root, output, manifest: list, cache_dir, settings=None,
                flag_filter: str = "saturated|moffat|edge|source_lost|unusable",
                max_frames_per_run: Optional[int] = None) -> dict:
    """Selectively re-measure previously unusable/clipped/missing rows.

    Selection: old rows whose ``usable`` is not exactly True, or whose flags
    match ``flag_filter`` (case-insensitive regex).  Only selected frames are
    re-measured, each seeded by that row's best prior position (x/y, then
    x20/y20, xmoffat/ymoffat, x40/y40) from the previous caches.  No coadds,
    no plots, no writes outside ``<output>/measure``.  Writes
    ``repair_rows.csv`` and ``repair_diagnostics.json``.
    """
    import re
    root = Path(root).resolve()
    output = Path(output).resolve()
    out_dir = output / "measure"
    out_dir.mkdir(parents=True, exist_ok=True)
    if isinstance(settings, MeasureSettings):
        s = settings
    elif isinstance(settings, dict):
        s = MeasureSettings()
        for k, v in settings.items():
            if hasattr(s, k):
                setattr(s, k, v)
    else:
        s = MeasureSettings()
    s.do_coadds = False
    s.do_annotations = False
    priors = load_prior_rows(cache_dir)
    pat = re.compile(flag_filter, re.I)
    entries = _normalize_manifest(manifest, root)
    groups = _group_runs(entries)
    if getattr(s, "run_filter", None):
        keep = set(s.run_filter)
        groups = [(r, g) for (r, g) in groups if r in keep]
    rows_out: list[dict] = []
    per_run: list[dict] = []
    for run_id, group in groups:
        sel = [(e, priors[str(e.get("path"))]) for e in group
               if str(e.get("path")) in priors
               and ((priors[str(e.get("path"))].get("usable") is not True)
                    or pat.search(str(priors[str(e.get("path"))].get("flags") or "")))]
        if max_frames_per_run:
            sel = sel[: int(max_frames_per_run)]
        old_usable = int(sum(1 for _, o in sel if o.get("usable") is True))
        if not sel:
            per_run.append(dict(run=run_id, n_selected=0, n_repaired_usable=0,
                                old_usable=0))
            continue
        proc = RunProcessor(run_id, [e for e, _ in sel], root, dict(
            measure=out_dir, plots=out_dir, coadds=out_dir, cache=out_dir, masks=out_dir), s)
        prior_map: dict[str, tuple[float, float]] = {}
        for e, old in sel:
            px = py = NAN
            for kx, ky in (("x", "y"), ("x20", "y20"), ("xmoffat", "ymoffat"),
                           ("x40", "y40")):
                if _finite(old.get(kx)) and _finite(old.get(ky)):
                    px, py = float(old[kx]), float(old[ky])
                    break
            prior_map[str(e.get("path"))] = (px, py)
        repaired = proc.repair_selected([e for e, _ in sel], prior_map)
        old_by_path = {str(e.get("path")): old for e, old in sel}
        n_usable = 0
        for r in repaired:
            old = old_by_path.get(str(r.get("path"))) or {}
            r["old_flags"] = old.get("flags")
            r["old_usable"] = old.get("usable")
            r["old_method"] = old.get("method")
            r["repair_output"] = "repair_rows.csv"
            if r.get("usable") is True:
                n_usable += 1
            rows_out.append(r)
        per_run.append(dict(run=run_id, n_selected=len(sel), n_repaired_usable=n_usable,
                            old_usable=old_usable))
    csv_path = out_dir / "repair_rows.csv"
    keys = list(dict.fromkeys(ROW_KEYS + ["old_flags", "old_usable", "old_method",
                                          "repair_seeded", "prior_x", "prior_y",
                                          "repair_output"]))
    with csv_path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=keys, extrasaction="ignore", restval="")
        w.writeheader()
        for r in rows_out:
            w.writerow({k: r.get(k) for k in keys})
    diag = dict(module=MODULE_NAME, version=MODULE_VERSION, mode="selective_repair",
                generated_utc=_now_iso(), cache_dir=str(cache_dir),
                flag_filter=flag_filter, n_repaired=len(rows_out),
                n_repaired_usable=int(sum(1 for r in rows_out if r.get("usable") is True)),
                per_run=per_run,
                outputs=dict(repair_rows_csv=str(csv_path.relative_to(output))))
    (out_dir / "repair_diagnostics.json").write_text(
        json.dumps(_sanitize_for_json(diag), indent=1))
    print(f"{MODULE_NAME}: selective repair wrote {csv_path} ({len(rows_out)} rows, "
          f"{diag['n_repaired_usable']} usable)", flush=True)
    return diag


def moffat_probe(root: Path, entry: dict, row: dict, s: MeasureSettings) -> dict:
    """Refresh ONLY the Moffat secondary of a previously-good frame.

    Reads a small cutout around the prior primary position; does not touch the
    primary, aperture variants or green centroids.
    """
    out = dict(ok=False, x=NAN, y=NAN, rms=NAN, reason="no_position", sigx=NAN,
               sigy=NAN, solver_success=None, at_bound=False, n_fit=0)
    x = row.get("x")
    y = row.get("y")
    if not (_finite(x) and _finite(y)):
        return out
    try:
        sub, meta, x0, y0, _clip = load_frame_window(
            _resolve(root, entry["path"]), float(x), float(y), s.win_half)
    except Exception as ex:
        out["reason"] = "read_error:" + type(ex).__name__
        return out
    _sff, satwin = RunProcessor._window_sat(sub, meta["sat_value"])
    cells, cx0, cy0, satcell = cells_from_window(sub, x0, y0, satwin)
    noise = row.get("noise")
    sig = 2.0 * float(noise) if (_finite(noise) and float(noise) > 0) else NAN
    m = moffat_fit_cells(cells, satcell, native_to_cell_float(float(x)),
                         native_to_cell_float(float(y)), sig, s.moffat_R, s,
                         origin=(cx0, cy0))
    out.update(ok=bool(m["ok"]), x=m["x"], y=m["y"], rms=m["rms"],
               reason=m.get("reason"), sigx=m["sigx"], sigy=m["sigy"],
               solver_success=m.get("solver_success"), at_bound=m.get("at_bound"),
               n_fit=m.get("n_fit"))
    return out


def repair_overlay(root, output, manifest: list, cache_dir,
                   settings=None, moffat_sample_per_run: int = 0,
                   repair_flag_filter: str = "saturated|moffat|edge|source_lost|unusable",
                   max_frames_per_run: Optional[int] = None) -> dict:
    """Selective repaired overlay + representative Moffat method sample.

    * Repaired rows: previously unusable / clipped / missing rows are fully
      re-measured (primary + methods) from predicted cutouts seeded by the prior
      position; provenance records that the primary was refreshed.
    * Good rows are NOT re-measured: their primary and aperture-variant fields
      stay exactly as in the prior caches.  Only the Moffat secondary is
      refreshed, for the canonical deterministic sample (numeric frame token
      modulo ``MeasureSettings.moffat_sample_mod``; clipped frames are repaired
      anyway), because the previous acceptance criterion failed that method
      almost everywhere while the primary centroids are independently confirmed.
      All other rows are cleared to NaN Moffat fields so the merged cache equals
      a fresh canonical run (see ``moffat_clear`` in the JSON).
    * Outputs (all under ``<output>/measure``): ``repair_rows.csv``,
      ``moffat_sample.csv`` and ``repair_overlay.json`` with explicit sampling
      scope and algorithm provenance for merge into the canonical cache.
    """
    import re
    root = Path(root).resolve()
    output = Path(output).resolve()
    out_dir = output / "measure"
    out_dir.mkdir(parents=True, exist_ok=True)
    if isinstance(settings, MeasureSettings):
        s = settings
    elif isinstance(settings, dict):
        s = MeasureSettings()
        for k, v in settings.items():
            if hasattr(s, k):
                setattr(s, k, v)
    else:
        s = MeasureSettings()
    s.do_coadds = False
    s.do_annotations = False
    priors = load_prior_rows(cache_dir)
    pat = re.compile(repair_flag_filter, re.I)
    entries = _normalize_manifest(manifest, root)
    groups = _group_runs(entries)
    if getattr(s, "run_filter", None):
        keep = set(s.run_filter)
        groups = [(r, g) for (r, g) in groups if r in keep]
    repaired_rows: list[dict] = []
    sample_rows: list[dict] = []
    per_run: list[dict] = []
    mod = int(getattr(s, "moffat_sample_mod", 0) or 0)
    cap_flags: list[bool] = []
    for run_id, group in groups:
        old_rows = [(e, priors[str(e.get("path"))]) for e in group
                    if str(e.get("path")) in priors]
        if not old_rows:
            continue
        sel = [(e, o) for e, o in old_rows
               if (o.get("usable") is not True) or pat.search(str(o.get("flags") or ""))]
        if max_frames_per_run:
            sel = sel[: int(max_frames_per_run)]
        n_old_usable = int(sum(1 for _, o in old_rows if o.get("usable") is True))
        n_old_moffat_ok = int(sum(1 for _, o in old_rows if _finite(o.get("xmoffat"))))
        rep_tokens: list[Any] = []
        if sel:
            proc = RunProcessor(run_id, [e for e, _ in sel], root, dict(
                measure=out_dir, plots=out_dir, coadds=out_dir, cache=out_dir,
                masks=out_dir), s)
            prior_map: dict[str, tuple[float, float]] = {}
            for e, old in sel:
                px = py = NAN
                for kx, ky in (("x", "y"), ("x20", "y20"), ("xmoffat", "ymoffat"),
                               ("x40", "y40")):
                    if _finite(old.get(kx)) and _finite(old.get(ky)):
                        px, py = float(old[kx]), float(old[ky])
                        break
                prior_map[str(e.get("path"))] = (px, py)
            repaired = proc.repair_selected([e for e, _ in sel], prior_map)
            old_by_path = {str(e.get("path")): o for e, o in sel}
            for r in repaired:
                old = old_by_path.get(str(r.get("path"))) or {}
                r["old_flags"] = old.get("flags")
                r["old_usable"] = old.get("usable")
                r["old_method"] = old.get("method")
                r["provenance_primary"] = "repaired"
                r["provenance_methods"] = "repaired"
                r["repair_algo_version"] = MODULE_VERSION
                rep_tokens.append(r.get("frame"))
                repaired_rows.append(r)
        # canonical deterministic Moffat sample over previously good rows:
        # numeric token % mod == 0 (clipped frames are in the repaired set and are
        # always fitted by the canonical sampler)
        def _selected(tok):
            if mod <= 1:
                return True
            t = _to_int(tok)
            return True if t is None else (int(t) % mod == 0)

        usable_old = [(e, o) for e, o in old_rows
                      if o.get("usable") is True and _finite(o.get("x")) and _finite(o.get("y"))]
        sampled = [(e, o) for e, o in usable_old if _selected(o.get("frame"))]
        sample_capped = False
        if moffat_sample_per_run and len(sampled) > int(moffat_sample_per_run):
            sampled = sampled[: int(moffat_sample_per_run)]
            sample_capped = True
        cap_flags.append(sample_capped)
        for (e, old) in sampled:
            probe = moffat_probe(root, e, old, s)
            rec = dict(path=e.get("path"), run=run_id, frame=e.get("frame"),
                       time=_to_float(e.get("time")), x=old.get("x"), y=old.get("y"),
                       old_xmoffat=old.get("xmoffat"), old_ymoffat=old.get("ymoffat"),
                       old_moffat_rms=old.get("moffat_rms"),
                       xmoffat=probe["x"], ymoffat=probe["y"], moffat_rms=probe["rms"],
                       moffat_ok=probe["ok"], moffat_reason=probe["reason"],
                       sigx=probe["sigx"], sigy=probe["sigy"],
                       solver_success=probe["solver_success"],
                       at_bound=probe["at_bound"], n_fit=probe["n_fit"],
                       provenance_primary="reused_from_cache",
                       provenance_methods="refreshed_moffat_only",
                       repair_algo_version=MODULE_VERSION)
            sample_rows.append(rec)
        per_run.append(dict(
            run=run_id, n_old=len(old_rows), n_old_usable=n_old_usable,
            n_old_moffat_ok=n_old_moffat_ok,
            n_repaired=len(sel),
            repaired_usable=int(sum(1 for r in repaired_rows
                                    if r.get("run") == run_id and r.get("usable") is True)),
            n_moffat_sampled=len(sampled), moffat_sample_capped=sample_capped,
            moffat_sample_ok=int(sum(1 for r in sample_rows
                                     if r.get("run") == run_id and r.get("moffat_ok")))))
    csv_path = out_dir / "repair_rows.csv"
    keys = list(dict.fromkeys(ROW_KEYS + ["old_flags", "old_usable", "old_method",
                                          "repair_seeded", "prior_x", "prior_y",
                                          "provenance_primary", "provenance_methods",
                                          "repair_algo_version"]))
    with csv_path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=keys, extrasaction="ignore", restval="")
        w.writeheader()
        for r in repaired_rows:
            w.writerow({k: r.get(k) for k in keys})
    sample_path = out_dir / "moffat_sample.csv"
    skeys = ["path", "run", "frame", "time", "x", "y", "old_xmoffat", "old_ymoffat",
             "old_moffat_rms", "xmoffat", "ymoffat", "moffat_rms", "moffat_ok",
             "moffat_reason", "sigx", "sigy", "solver_success", "at_bound", "n_fit",
             "provenance_primary", "provenance_methods", "repair_algo_version"]
    with sample_path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=skeys, extrasaction="ignore", restval="")
        w.writeheader()
        for r in sample_rows:
            w.writerow({k: r.get(k) for k in skeys})
    overlay = dict(
        module=MODULE_NAME, version=MODULE_VERSION, mode="selective_overlay",
        generated_utc=_now_iso(), cache_dir=str(cache_dir),
        repair_flag_filter=repair_flag_filter,
        algorithm=dict(
            reused_primary=("prior cache rows: primary and aperture-variant fields "
                            "(x,y,error,flux,peak,background,noise,width,ellipticity,"
                            "saturation,x20,y20,x40,y40,greens) are NOT recomputed for "
                            "good rows"),
            repaired_primary=f"{MODULE_NAME} {MODULE_VERSION} (usable default False; "
                             "identifiability-based Moffat acceptance)",
            refreshed_method=f"{MODULE_NAME} {MODULE_VERSION} Moffat-on-cell-sums "
                             "(secondary method only, cutout reads)"),
        method_sampling_scope=dict(
            mod=int(mod),
            rule=("numeric frame token modulo mod == 0, plus every clipped/repaired "
                  "frame; " + ("no cap (full canonical sample)"
                               if not any(cap_flags)
                               else "a deterministic cap was applied (non-canonical); "
                                    "see per_run")),
            note=("xmoffat/ymoffat are refreshed ONLY for frames matching the canonical "
                  "sampler (and for repaired/clipped rows). All other rows are cleared "
                  "to NaN so the merged cache equals a fresh canonical run; "
                  "x20/y20/x40/y40 and raw-green centroids remain per-frame alternative "
                  "checks and are reused unchanged from the prior caches."),
            applied={r["run"]: r["n_moffat_sampled"] for r in per_run}),
        moffat_clear=dict(
            rule=("set xmoffat, ymoffat, xmoffat12, ymoffat12 and moffat_rms to NaN "
                  "(and drop moffat_* flags) for every row that is neither in "
                  "repair_rows.csv nor in moffat_sample.csv; the canonical sampler fits "
                  "only token % mod == 0 plus all clipped frames").replace(
                      "% mod", "modulo %d" % int(mod)),
            mod=int(mod), clipped_always_fitted=True,
            sampling_capped=bool(any(cap_flags))),
        merge_instructions=dict(
            repaired_rows="replace/add rows in the canonical cache by (path); "
                          "provenance_primary=repaired",
            moffat_sample="update only xmoffat,ymoffat,moffat_rms (and method flags) for "
                          "the listed frames; keep all other fields",
            files=dict(repaired_rows=str(csv_path.relative_to(output)),
                       moffat_sample=str(sample_path.relative_to(output)))),
        per_run=per_run,
        totals=dict(n_repaired=len(repaired_rows),
                    n_repaired_usable=int(sum(1 for r in repaired_rows
                                              if r.get("usable") is True)),
                    n_moffat_sampled=len(sample_rows),
                    n_moffat_sample_ok=int(sum(1 for r in sample_rows if r.get("moffat_ok")))))
    (out_dir / "repair_overlay.json").write_text(
        json.dumps(_sanitize_for_json(overlay), indent=1))
    print(f"{MODULE_NAME}: overlay wrote {csv_path} ({len(repaired_rows)} repaired rows, "
          f"{overlay['totals']['n_repaired_usable']} usable) and {sample_path} "
          f"({len(sample_rows)} Moffat samples)", flush=True)
    return overlay


# --------------------------------------------------------------------------
# top-level measure()
# --------------------------------------------------------------------------
def measure(root, output, manifest: list, settings: Optional[MeasureSettings] = None,
            progress: Optional[Callable[[str, int, int], None]] = None,
            session: Optional[dict] = None
            ) -> tuple[list[dict], dict]:
    root = Path(root).resolve()
    output = Path(output).resolve()
    if isinstance(settings, dict):
        s = MeasureSettings()
        for k, v in settings.items():
            if hasattr(s, k):
                setattr(s, k, v)
    elif isinstance(settings, MeasureSettings):
        s = settings
    else:
        s = MeasureSettings()
    S = session or {}
    measure_dir = output / "measure"
    dirs = dict(measure=measure_dir, plots=measure_dir / "plots",
                coadds=measure_dir / "coadds", cache=measure_dir / "cache",
                masks=measure_dir / "masks")
    for d in dirs.values():
        d.mkdir(parents=True, exist_ok=True)
    warnings: list[str] = []
    entries = _normalize_manifest(manifest, root)
    runs = _group_runs(entries)
    if s.run_filter:
        keep = set(s.run_filter)
        runs = [(r, g) for (r, g) in runs if r in keep]
    validation = _validate_manifest(entries, runs, root)
    if validation["missing_count"]:
        warnings.append(f"{validation['missing_count']} manifest files not found under root")
    import scipy as _scipy
    import astropy as _astropy
    versions = dict(python=sys.version.split()[0], numpy=np.__version__,
                    scipy=_scipy.__version__, astropy=_astropy.__version__)
    print(f"{MODULE_NAME} {MODULE_VERSION}: {len(entries)} frames in {len(runs)} runs", flush=True)

    rows_all: list[dict] = []
    summaries: list[dict] = []
    units_all: list[dict] = []
    windows_all: list[dict] = []
    moves: dict[str, dict] = {}
    cache_hits: list[str] = []
    cache_misses: list[str] = []
    for run_id, group in runs:
        sig = _run_signature(group, s)
        cached = load_cache(dirs["cache"], run_id, sig, s) if s.cache_enabled else None
        if cached is not None and not cache_files_present(cached, measure_dir):
            cached = None
        if cached is not None:
            # Rows are authoritative, including caches updated by measurement repairs.
            cached["summary"].update(_derived_summary(cached["rows"]))
            rows_all.extend(cached["rows"])
            summaries.append(cached["summary"])
            units_all.extend(cached.get("units") or [])
            windows_all.extend(cached.get("windows") or [])
            if cached.get("move"):
                moves[run_id] = cached["move"]
            cache_hits.append(run_id)
            print(f"  {run_id}: cache hit ({len(group)} frames)", flush=True)
            if progress:
                progress(run_id, len(group), len(group))
            continue
        cache_misses.append(run_id)
        proc = RunProcessor(run_id, group, root, dirs, s)
        try:
            res = proc.run()
        except Exception as ex:
            warnings.append(f"run {run_id} failed: {type(ex).__name__}: {ex}")
            res = dict(rows=[_nan_row(e, run_id, f"run_error:{type(ex).__name__}") for e in group],
                       flags=[["run_error"] for _ in group], units=[], windows=[],
                       move=None, summary=dict(run=run_id, n_frames=len(group), n_usable=0,
                                               error=f"{type(ex).__name__}: {ex}",
                                               wall_seconds=None))
        rows_all.extend(res["rows"])
        summaries.append(res["summary"])
        units_all.extend(res.get("units") or [])
        windows_all.extend(res.get("windows") or [])
        if res.get("move"):
            moves[run_id] = res["move"]
        if s.cache_enabled:
            source_sizes = {}
            for e in group:
                fp = _resolve(root, e.get("path", ""))
                try:
                    source_sizes[str(fp)] = int(fp.stat().st_size)
                except Exception:
                    pass
            try:
                save_cache(dirs["cache"], run_id, dict(
                    schema=CACHE_SCHEMA, version=MODULE_VERSION, module=MODULE_NAME,
                    signature=sig, run=run_id, rows=res["rows"],
                    summary=_sanitize_for_json(res["summary"]),
                    units=_sanitize_for_json(res.get("units") or []),
                    windows=_sanitize_for_json(res.get("windows") or []),
                    move=_sanitize_for_json(res.get("move")),
                    source_sizes=source_sizes))
            except Exception as ex:
                warnings.append(f"cache write failed {run_id}: {type(ex).__name__}")
        print(f"  {run_id}: processed {len(group)} frames "
              f"({(res['summary'].get('wall_seconds') or 0):.0f} s)", flush=True)
        if progress:
            progress(run_id, len(group), len(group))

    # ---------------- cross-unit evidence and registration ----------------
    coadd_pngs: list[str] = []
    annotation_files: list[str] = []
    name_map: dict[str, str] = {}
    ts_summaries: dict[str, dict] = {}
    registration: dict
    if units_all and s.do_coadds:
        edges = _cross_unit_evidence(units_all, measure_dir, s)
        _classify_candidates(units_all, edges, s)
        n_confirmed = int(sum(1 for u in units_all for c in (u.get("candidates") or [])
                              if c.get("classification") == "confirmed_cross_run"))
        recurrence = any(c.get("classification") == "recurring_rotation_unresolved"
                         for u in units_all for c in (u.get("candidates") or []))
        field_support = True
        field_rationale = (
            "User confirms the camera orientation and native-focus optics were unchanged "
            "across every capture, and the same target (Vega) is on-sensor in all runs of "
            "one continuous session (2026-10-06 23:40 to 2026-10-07 00:03 UTC). This is a "
            "user-confirmed identity basis for common-field comparisons, not an "
            "image-registered field overlap; parity and relative orientation remain "
            "unverified and any residual registration uncertainty is unquantified."
            + (f" Independent candidate recurrence was observed in "
               f"{sum(1 for u in units_all for c in (u.get('candidates') or []) if c.get('classification') == 'recurring_rotation_unresolved')} "
               f"candidate classification(s)." if recurrence else
               " No independent multi-star registration was achieved."))
        scale_support = True
        scale_reasons = ["all runs share one camera/binning/frame geometry (3856x2180, "
                         "GRBG, 1x1) and the user confirms native focus throughout"]
        matched_scales = [e.get("scale") for e in edges
                          if e.get("status") == "matched" and e.get("scale")]
        if matched_scales and any(abs(float(v) - 1.0) > 0.02 for v in matched_scales):
            scale_support = False
            scale_reasons.append("a candidate-based transform contradicts unit scale")
        scale_rationale = ("; ".join(scale_reasons) + ". No plate solution exists, so "
                           "0.498473 arcsec/px is nominal optics rather than an "
                           "independent calibration; focal-length uncertainty is a common "
                           "systematic. Identical pixel scale supports scalar magnitude "
                           "ratios.")
        registration = _registration_block(units_all, edges, field_support, scale_support,
                                           field_rationale, scale_rationale, s)
    else:
        # Fast path: coadds/candidate search disabled.  The user-confirmed identity
        # basis is independent of coadds and is still reported; no measured transform
        # is claimed.  Keys cover runs and, when known, long-run segments.
        unit_keys: list[str] = []
        for run_id, _g in runs:
            unit_keys.append(run_id)
            for sg in ((moves.get(run_id) or {}).get("segments") or []):
                unit_keys.append(f"{run_id}#segment-{sg.get('index')}")
        identity_entry = dict(
            basis="identity-common-pixels", matches=0, parity_tested=False,
            matrix=[[1.0, 0.0], [0.0, 1.0]], matrix_draws=None,
            uncertainty="unquantified",
            provenance=S.get("identity_provenance",
                             ("user confirms the camera orientation and native-focus optics "
                              "were unchanged across every capture")),
            note=S.get("identity_note",
                       ("identity linear part only (translation is not applied to vectors); "
                        "authorizes conditional common-pixel-coordinate vector subtraction and "
                        "physical-speed f, but is NOT a measured registration")))
        field_rationale = S.get("field_rationale", (
            "User confirms the camera orientation and native-focus optics were unchanged "
            "across every capture, and the same target (Vega) is on-sensor in all runs of "
            "one continuous session. A user-confirmed identity basis for common-field "
            "comparisons, not an image-registered field overlap; parity and relative "
            "orientation remain unverified and residual registration uncertainty is "
            "unquantified. (coadds/candidate search disabled: no independent registration "
            "attempted in this run)"))
        scale_rationale = S.get("scale_rationale", (
            "All runs share one camera/binning/frame geometry (3856x2180, GRBG, 1x1) and "
            "the user confirms native focus throughout; 0.498473 arcsec/px is nominal "
            "optics, not an independent calibration. Identical pixel scale supports "
            "scalar magnitude ratios. (coadds disabled: no candidate-based scale check "
            "ran)"))
        registration = dict(
            status="conditional_identity_only", confirmed_star_count=0,
            n_candidates_total=0, stars_per_unit={}, matches=[],
            transform={}, native_to_common={},
            conditional_native_to_common={k: dict(identity_entry) for k in unit_keys},
            identity_basis=dict(
                authorized=True, basis="identity-common-pixels",
                linear_part_identity=True, independent_registration=False,
                residual_registration_uncertainty="unquantified",
                provenance=identity_entry["provenance"],
                scope=("conditional common-pixel-coordinate vector subtraction and "
                       "physical-speed f; not a measured transform")),
            components=[], units=unit_keys, three_noncollinear_confirmed=False,
            vector_transforms_produced=[], field_support=True,
            field_support_rationale=field_rationale, scale_support=True,
            scale_support_rationale=scale_rationale,
            limitations=S.get("registration_limitations", [
                "Coadds/candidate search disabled: measured registration not "
                "attempted; conditional identity rests on the user confirmation "
                "and its residual uncertainty is unquantified."]))

    # ---------------- move mask files ----------------
    for run_id, mv in moves.items():
        try:
            (dirs["masks"] / (sanitize_id(run_id) + "__move_mask.json")).write_text(
                json.dumps(_sanitize_for_json(mv), indent=1))
        except Exception as ex:
            warnings.append(f"mask write failed {run_id}: {type(ex).__name__}")

    # ---------------- annotations and coadd plots ----------------
    plt = _pyplot() if s.do_annotations else None
    if s.do_annotations and plt is None:
        warnings.append("matplotlib unavailable: annotated PNGs skipped")
    unit_by_run: dict[str, list[dict]] = {}
    for u in units_all:
        unit_by_run.setdefault(u["run"], []).append(u)
    if plt is not None:
        for run_id, group in runs:
            group_units = unit_by_run.get(run_id) or []
            if not group_units:
                continue
            rows_by_path = {r["path"]: r for r in rows_all if r["run"] == run_id}
            try:
                _annotate_run(plt, run_id, group, rows_by_path, group_units, dirs, s,
                              name_map, annotation_files, warnings, root,
                              moves.get(run_id))
            except Exception as ex:
                warnings.append(f"annotations failed {run_id}: {type(ex).__name__}")
        for u in units_all:
            arrays = _load_unit_arrays(u, measure_dir)
            if arrays is None:
                warnings.append(f"coadd arrays missing for {u['id']}")
                continue
            snr, valid, _, _ = snr_map_from_arrays(arrays["sum"], arrays["cov"],
                                                   arrays["var"], s)
            png = dirs["plots"] / (sanitize_id(u["id"]) + "__coadd.png")
            if plot_coadd(plt, u, arrays["sum"], arrays["cov"], snr, valid, png, s):
                coadd_pngs.append(str(png.relative_to(measure_dir)))
                name_map[png.stem] = u["id"]
        reg_png = dirs["plots"] / "registration-summary.png"
        ident_note = (S.get("registration_plot_prefix",
                            "conditional identity basis authorized by user confirmation")
                      + "; independent registration: "
                      + ("measured" if registration.get("status") == "registered_measured"
                         else "not achieved"))
        if plot_registration(plt, units_all, registration.get("matches") or [], reg_png,
                             identity_note=ident_note):
            coadd_pngs.append(str(reg_png.relative_to(measure_dir)))
            name_map[reg_png.stem] = "registration-summary"

    # ---------------- candidate time series ----------------
    if units_all and s.ts_enabled and s.do_coadds:
        for u in units_all:
            cands = u.get("candidates") or []
            if not cands:
                continue
            group = dict(runs).get(u["run"], [])
            if not group:
                continue
            rows_by_path = {r["path"]: r for r in rows_all if r["run"] == u["run"]}
            out_npz = dirs["coadds"] / (sanitize_id(u["id"]) + "__timeseries.npz")
            try:
                ts = candidate_timeseries(u, cands, group, rows_by_path, root, out_npz, s)
            except Exception as ex:
                ts = dict(status="error", error=type(ex).__name__)
            if ts is not None:
                if ts.get("file"):
                    ts["file"] = str(out_npz.relative_to(measure_dir))
                ts_summaries[u["id"]] = ts

    # ---------------- outputs ----------------
    centroids_csv = measure_dir / "centroids.csv"
    with centroids_csv.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=ROW_KEYS, extrasaction="ignore", restval="")
        w.writeheader()
        for row in rows_all:
            w.writerow({k: row.get(k) for k in ROW_KEYS})
    context = S.get("context", dict(
        target="Vega (user-confirmed; FITS OBJECT uninformative)",
        camera=("SVBONY SV705C / IMX585, 2.9 um, native focus, camera orientation "
                "unchanged across every capture (user)"),
        platform=("DIY Reiner-Vogel-style VNS equatorial platform: aluminium-strip northern "
                  "wood sectors, 8 mm friction drive, ~99.05:1 geared stepper, POSB8 south "
                  "bearing with threaded bolt/sleeve; design latitude 45.28 deg and virtual "
                  "radius 480 mm are intended, not measured"),
        travel=dict(no_resets=True, off_means_stopped_motor=True,
                    note=("successive captures sample different sector positions; "
                          "geometry/traction are candidate explanations for changing drift, "
                          "not diagnosed causes")),
        slipping=("user observed sector slipping during manual telescope movement; "
                  "post-move repeatability is a key check"),
        motor_setting=("same motor-speed setting for every ON run; no numeric firmware "
                       "recommendation without verified active parameters"),
        interventions=["whole-platform left/right heading turn between initial and "
                       "post-adjustment captures",
                       "manual recentering of Vega during the long ON recording"],
        observing=("eighth-floor balcony, windy; vibration observed (possible contributor, "
                   "not a measured diagnosis)"),
    ))
    robustness = S.get("robustness", dict(
        method_fields=("rows carry x/y (primary, flux-weighted on float 2x2 Bayer cell "
                       "sums), x20/y20, x40/y40, xmoffat/ymoffat and both raw-green "
                       "sublattice centroids for every frame; run/segment summaries carry "
                       "per-method offsets, scatter and indicative OLS slopes"),
        method_note=("slopes here are indicative OLS on correlated ~12 Hz samples; the "
                     "stats module owns authoritative Huber fits and bootstrap intervals"),
        reference_note=("OFF references are reused by design (nearest compatible OFF by "
                        "accepted mid-time); shared-reference covariance must be preserved "
                        "by the stats module"),
        long_segment_note=("long-run segments are separate units; no slope is fitted across "
                           "the manual recentering; segment identifiers are "
                           "vega_stats.detect_long_move based and also exported in masks/. "
                           "Row segment ids follow the base fitted intervals [t0, t1] "
                           "(long_move.fit_interval_note = base); coadds and windows are "
                           "built only inside the guarded inner interval, so a few "
                           "guard-zone frames per segment are in the fits but not in the "
                           "corresponding coadd, and window bins are clocked from the base "
                           "interval start"),
        repeatability_note=("repeatability between same-stage runs is computed by the stats "
                            "module from these rows; all centroid methods are provided so "
                            "centroid-method systematics can be separated from run-to-run "
                            "variation"),
        identity_basis_note=("user-confirmed unchanged camera orientation and native-focus "
                             "optics authorize conditional common-pixel-coordinate vector "
                             "subtraction; independent registration remains unverified and "
                             "its residual uncertainty is unquantified"),
        nonstationarity_note=("travel-position sensitivity is probed by comparing 30 s "
                              "window coadds/measurement stats inside each stable segment "
                              "(supplied here) with the stats module's per-window slopes"),
    ))
    diagnostics = dict(
        module=MODULE_NAME, version=MODULE_VERSION, cache_schema=CACHE_SCHEMA,
        generated_utc=_now_iso(), root=str(root), output=str(output), versions=versions,
        coordinate_convention="zero-based native px, X right, Y down, TOP-DOWN, no flip",
        adu_convention=S.get("adu_convention", (
            "true ADU = stored int16 * BSCALE + BZERO (BZERO 32768), "
            "do_not_scale_image_data=True with explicit decoding; background "
            "~3376, saturation mask uses decoded 65520")),
        resampling=("2x2 GRBG float cell sums for detection, primary/20/40 centroids and "
                    "Moffat; native = 2*cell + 0.5; raw native pixels for the two green "
                    "sublattice checks and the saturation count"),
        settings=_sanitize_for_json(asdict(s)),
        context=context,
        manifest_validation=validation,
        row_count=len(rows_all),
        usable_count=int(sum(1 for r in rows_all if r.get("usable"))),
        run_summaries=summaries,
        long_run=dict(
            runs=[r for r in moves],
            segmentation={k: dict(source=v.get("source"), detected=v.get("detected"),
                                  separated=v.get("separated"),
                                  n_segments=len(v.get("segments") or []),
                                  n_coadd_intervals=len(v.get("coadd_intervals") or []),
                                  rows_assigned=v.get("rows_assigned"),
                                  unlocalized_move=v.get("unlocalized_move"),
                                  unresolved_move=v.get("unresolved_move"),
                                  notes=v.get("notes"), error=v.get("error"),
                                  fallback=v.get("fallback"))
                         for k, v in moves.items()},
        ),
        coadds=dict(units=[{k: v for k, v in u.items() if k != "candidates"}
                           for u in units_all],
                    windows=windows_all,
                    candidate_support_files={k: v.get("file")
                                             for k, v in ts_summaries.items()}),
        candidates=[{**{k: v for k, v in c.items() if k != "cross_unit"},
                     "cross_unit": c.get("cross_unit") or [],
                     "unit_id": u["id"], "run": u["run"], "kind": u.get("kind"),
                     "classification": c.get("classification")}
                    for u in units_all for c in (u.get("candidates") or [])],
        suppressed_by_halo=[dict(unit=u["id"], **sp) for u in units_all
                            for sp in (u.get("suppressed_by_halo") or [])],
        registration=registration,
        field_support=registration.get("field_support", False),
        scale_support=registration.get("scale_support", False),
        robustness=robustness,
        method_sampling=dict(
            moffat_secondary=dict(
                rule=("fitted for all clipped frames (saturation_full_frame > 0) plus "
                      "numeric frame token modulo mod == 0; otherwise not fitted "
                      "(xmoffat/ymoffat/xmoffat12/ymoffat12/moffat_rms NaN and no "
                      "moffat_* failure flag)"),
                mod=int(s.moffat_sample_mod),
                note=("deterministic and reproducible: a fresh canonical run and the "
                      "selective repaired overlay (repair_overlay) produce the same "
                      "Moffat sampling scope; primary, x20/y20, x40/y40 and both "
                      "raw-green centroids remain per-frame measurements")),
            other_methods=("cell-sum primary (30 px), 20 px and 40 px apertures and both "
                           "raw-green sublattices are measured for every frame"),
        ),
        candidate_timeseries=ts_summaries,
        annotations=dict(images=annotation_files, name_map=name_map,
                         note=("first/middle/last per run or segment; per-segment "
                               "first/last; move-bracketing frames for the long run; "
                               "regenerated on every call")),
        cache=dict(hits=cache_hits, misses=cache_misses, dir=str(dirs["cache"]),
                   note=("per-run JSON keyed by manifest-frame signature and settings; "
                         "source sizes revalidated on load; outputs under output/measure "
                         "are self-contained for plotting/stats reruns without re-reading "
                         "the full dataset")),
        outputs=dict(centroids_csv=str(centroids_csv.relative_to(output)),
                     diagnostics_json=str((measure_dir / "diagnostics.json").relative_to(output)),
                     coadd_pngs=coadd_pngs,
                     plots_dir=str(dirs["plots"].relative_to(output)),
                     coadds_dir=str(dirs["coadds"].relative_to(output))),
        warnings=warnings,
        limitations=S.get("limitations", [
            "The 10 ms ON run has only 89 frames; its statistics are weak.",
            "Moffat is fitted on 2x2 cell sums (scale radii in cell units); agreement "
            "with the cell-based flux centroids is ~1 native px in sampled frames and is "
            "reported as a method systematic, not as formal uncertainty.",
            "Cross-unit coadd comparison assumes a fixed camera relative to the OTA; "
            "field rotation between units is not modelled without matched stars.",
            "Residual image scatter is not attributed to wind; within-exposure motion "
            "cannot be bounded at ~12 Hz sampling.",
            "Candidate time-series SNRs use a 20 px aperture at a predicted position; "
            "they are persistence evidence, not per-frame astrometry.",
            "saturation_full_frame is a full-frame count in single-pass (short) runs and "
            "a read-window count in the two-pass long run (flagged "
            "sat_count_window_scoped when nonzero).",
        ]),
    )
    diagnostics_json = measure_dir / "diagnostics.json"
    try:
        payload = _sanitize_for_json(diagnostics)
    except Exception as ex:
        warnings.append(f"diagnostics sanitisation fallback: {type(ex).__name__}")
        diagnostics["run_summaries"] = [
            {k: v for k, v in summ.items()
             if k not in ("segmentation", "reacquire_log", "frame_exceptions")}
            for summ in summaries]
        payload = _sanitize_for_json(diagnostics)
    diagnostics_json.write_text(json.dumps(payload, indent=1))
    print(f"{MODULE_NAME}: wrote {centroids_csv} ({len(rows_all)} rows) and "
          f"{diagnostics_json}", flush=True)
    return rows_all, diagnostics


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------
def main(argv: Optional[list[str]] = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="Step-2 pixel measurement (vega_measure)")
    ap.add_argument("--root", type=Path, default=Path("."))
    ap.add_argument("--output", type=Path, default=Path("analysis/results"))
    ap.add_argument("--manifest", type=Path, default=None,
                    help="manifest.csv from vega_tracking.freeze")
    ap.add_argument("--max-frames-per-run", type=int, default=None)
    ap.add_argument("--runs", default=None, help="comma-separated run ids (debug)")
    ap.add_argument("--repair", action="store_true",
                    help="selective repair of unusable/clipped rows from prior caches")
    ap.add_argument("--overlay", action="store_true",
                    help="repaired overlay + representative Moffat sample (keeps good "
                         "primaries unchanged)")
    ap.add_argument("--moffat-sample-per-run", type=int, default=0,
                    help="cap on canonical Moffat samples per run (0 = no cap)")
    ap.add_argument("--cache-dir", type=Path, default=None,
                    help="prior cache directory for --repair")
    ap.add_argument("--flag-filter", default="saturated|moffat|edge|source_lost|unusable",
                    help="regex selecting prior rows for --repair")
    ap.add_argument("--no-cache", action="store_true")
    ap.add_argument("--no-plots", action="store_true")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args(argv)
    if args.manifest is None:
        print("--manifest is required (the parent entrypoint owns the frozen manifest)",
              file=sys.stderr)
        return 2
    s = MeasureSettings()
    if args.max_frames_per_run:
        s.max_frames_per_run = int(args.max_frames_per_run)
    if args.runs:
        s.run_filter = tuple(x.strip() for x in args.runs.split(",") if x.strip())
    if args.no_cache:
        s.cache_enabled = False
    if args.no_plots:
        s.do_annotations = False
    if args.quiet:
        s.verbose = False
    manifest = _load_manifest_csv(args.manifest)
    if args.repair or args.overlay:
        cache_dir = args.cache_dir or (args.output.resolve() / "measure" / "cache")
        if args.overlay:
            repair_overlay(args.root, args.output, manifest, cache_dir, settings=s,
                           moffat_sample_per_run=args.moffat_sample_per_run,
                           repair_flag_filter=args.flag_filter,
                           max_frames_per_run=args.max_frames_per_run)
            return 0
        repair_rows(args.root, args.output, manifest, cache_dir, settings=s,
                    flag_filter=args.flag_filter,
                    max_frames_per_run=args.max_frames_per_run)
        return 0
    measure(args.root, args.output, manifest, settings=s)
    return 0


if __name__ == "__main__":
    sys.exit(main())
