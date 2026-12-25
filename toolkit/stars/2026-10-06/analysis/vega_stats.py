#!/usr/bin/env python3
"""Motion statistics for the Vega tracking analysis (plan sections 2-4 motion parts).

Interface
---------
``analyse(rows, output) -> dict``

``rows`` are centroid records from ``analysis.vega_measure.measure`` plus the
manifest fields copied onto each row by the entry point (``usable_time``,
``stage``, ``state``, ``exposure``).  Each row is one measurement of one star in
one frame; keys used here: ``path``, ``run``, ``time`` (Unix UTC mid-exposure
seconds), ``x``, ``y`` (native px, X right / Y down), ``usable``,
``usable_time``, ``error`` (native px), and the alternative centroid columns
``x20/y20``, ``x40/y40``, ``xmoffat/ymoffat``, ``xgreen1/ygreen1``,
``xgreen2/ygreen2``.

Returns a dict with keys ``units`` (run/stable-segment results), ``long_move``
(pointing-episode audit for the long ON run: multiple episodes, per-episode
conservative settling, audited verified brackets with provenance, no cause
classification), ``before_after`` (equal-weight
initial-vs-post short 1 ms ON comparison, with separate speed and radial-scatter
conclusions), ``travel_position`` (one row per fitted run/segment travel
position plus window nonstationarity), ``uncertainty`` (all regression and
bootstrap settings), plus ``timing_audit``, ``runs``, ``plot_map``, ``warnings``
and ``generated``.

Estimator selection: units export the straight shared-slope robust line by
default; when persistent non-manual steps are resolved, the primary exported
``vx``/``vy``, residuals, scatter statistics, method fits and bootstrap all
follow the Huber slope+intercept-steps fit, and the all-frame straight slope is
reported only as ``straight_sensitivity`` / ``step_fit.straight_*``.

Contract details consumed by the entry point/report/performance modules:

* A unit that has a fitted translation velocity carries the keys ``id``,
  ``run``, ``indices``, ``vx``, ``vy``, ``speed``, ``ci_vx``, ``ci_vy``,
  ``ci_speed``, ``radial_rms``, ``ci_radial_rms``, ``span``, ``midtime``,
  ``n``, ``bootstrap_file``, ``method_sensitivity``.  Units without a reliable
  velocity (insufficient data, displacement-only short segment, disagreeing
  per-star slopes) deliberately omit ``vx`` so consumers using ``'vx' in u``
  skip them; they carry ``status`` + ``note`` instead.
* ``ci_*`` are the base moving-block 95% percentile intervals; ``ci_env_*``
  widen them to the envelope over block durations at half and twice the base.
* ``bootstrap_file`` points at ``bootstrap/<id>.npz`` containing draws
  ``vx``, ``vy``, ``speed``, ``radial_rms`` (plus ``*_half``/``*_double``
  variants, block durations, settings, elapsed times and residuals).  Each unit
  runs an independent deterministic RNG stream (seed 20261006 + CRC32(unit id));
  replicate index ``i`` is aligned across units, so reusing one unit's draws
  (e.g. a shared OFF reference) retains shared-reference covariance.
* No usable position is deleted for being a large residual; Huber IRLS only
  downweights.  Exclusions are limited to flagged times/unusable measurements.

Only ``numpy`` is imported at module import time; ``astropy`` (Lomb-Scargle)
and ``matplotlib`` (plots) are imported lazily so this module can be imported
by the measurement stage for :func:`detect_long_move`.
"""

from __future__ import annotations

import math
import re
import zlib
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

__all__ = ["analyse", "detect_long_move"]

# --------------------------------------------------------------------------
# Settings (all recorded in the returned ``uncertainty`` dict)
# --------------------------------------------------------------------------
SEED = 20261006
N_BOOT = 2000
CI_LO, CI_HI = 2.5, 97.5
HUBER_C = 1.345
MAD_K = 1.4826
SIGMA_FLOOR_PX = 0.02
PRIMARY_IRLS_ITERS = 60
BOOT_IRLS_ITERS = 6
PRIMARY_TOL = 1e-9
BOOT_TOL = 1e-7
BOOT_BLOCK_FLOOR_S = 0.5
BOOT_BLOCK_CAP_FRAC = 0.2
ACF_SUB_MAX = 1500
MIN_SEG_SPAN_S = 10.0
MIN_SEG_N = 30
MIN_STAR_N = 20
WINDOW_S = 30.0
WINDOW_MIN_N = 10
WINDOW_MIN_SPAN_S = 10.0
JUMP_SIGMA = 5.0
JUMP_MIN_PERSIST = 3
JUMP_MERGE_S = 2.0
JUMP_BASELINE_WINDOW_S = 1.0
JUMP_BASELINE_MIN_FRAMES = 3
MOVE_SIGMA = 5.0
MOVE_LOCAL_HALF_S = 10.0
MOVE_MERGE_S = 2.0
MOVE_MIN_STEP_PX = 0.5
MOVE_MIN_NET_PX = 2.0
MOVE_MEDIAN_WINDOW_S = 1.0
SETTLE_WINDOW_S = 5.0
SETTLE_FACTOR = 2.0
QUIET_WINDOW_S = 20.0
GUARD_SENSITIVITY_S = 2.0
EPISODE_MERGE_GAP_S = 2.0
EPISODE_SETTLE_MERGE_S = 5.0
NOMINAL_ARCSEC_PER_PX = 206264.80624709636 * 0.0029 / 1200.0

# Independently verified large pointing episodes inside the long ON run.
# These are audited seeds, not a classifier: automatic local-step detection is
# unioned with these brackets, which carry explicit provenance. The second
# episode is a measured pointing discontinuity of unknown cause and is NOT
# classified as intentional or manual. Times are UTC DATE-OBS mid-exposure
# brackets as verified from analysis/verification/long/long-trajectory-sparse.png.
VERIFIED_LONG_RUN_EPISODES = (
    {
        "t0_utc": "2026-10-07T03:56:50.122", "t1_utc": "2026-10-07T03:57:00.553",
        "frame_first": 3055, "frame_last": 3179, "elapsed_s": [258.04, 268.47],
        "label": "pointing episode 1",
        "classification": "known hand recentering of the telescope (user-confirmed)",
        "provenance": "UTC bracket and frame tokens independently verified from "
                      "analysis/verification/long/long-trajectory-sparse.png",
    },
    {
        "t0_utc": "2026-10-07T03:58:52.486", "t1_utc": "2026-10-07T03:58:55.358",
        "frame_first": 4502, "frame_last": 4534, "elapsed_s": [380.40, 383.27],
        "label": "pointing episode 2",
        "classification": "large pointing discontinuity, cause unknown; NOT classified as "
                          "intentional or manual",
        "provenance": "UTC bracket and frame tokens independently verified from the same "
                      "sparse trajectory PNG by the main agent",
    },
)

METHOD_COLUMNS = (
    ("aperture30", "x", "y"),
    ("aperture20", "x20", "y20"),
    ("aperture40", "x40", "y40"),
    ("moffat", "xmoffat", "ymoffat"),
    ("green1", "xgreen1", "ygreen1"),
    ("green2", "xgreen2", "ygreen2"),
)

# Frozen capture registry from the approved plan (stage/state/exposure/role).
RUN_REGISTRY = {
    "tracking-off/23h40m03s": {"stage": "initial", "state": "OFF", "exposure_ms": 10.0, "role": "initial-off-10ms", "frames": 305},
    "tracking-off-off/23h41m04s": {"stage": "initial", "state": "OFF", "exposure_ms": 10.0, "role": "initial-off-10ms", "frames": 357},
    "tracking-off-on/23h41m53s": {"stage": "initial", "state": "ON", "exposure_ms": 10.0, "role": "initial-on-10ms", "frames": 89},
    "tracking-on/23h43m09s": {"stage": "initial", "state": "ON", "exposure_ms": 1.0, "role": "initial-on-1ms", "frames": 356},
    "tracking-off/23h43m56s": {"stage": "initial", "state": "OFF", "exposure_ms": 1.0, "role": "initial-off-1ms", "frames": 357},
    "tracking-on/23h45m32s": {"stage": "initial", "state": "ON", "exposure_ms": 1.0, "role": "initial-on-1ms", "frames": 357},
    "tracking-on-polaraligned/23h48m15s": {"stage": "post", "state": "ON", "exposure_ms": 1.0, "role": "post-on-1ms", "frames": 357},
    "tracking-on-polaraligned/23h49m00s": {"stage": "post", "state": "ON", "exposure_ms": 1.0, "role": "post-on-1ms", "frames": 357},
    "tracking-off-polaraligned/23h49m44s": {"stage": "post", "state": "OFF", "exposure_ms": 1.0, "role": "post-off-1ms", "frames": 357},
    "tracking-off-polaraligned/23h50m18s": {"stage": "post", "state": "OFF", "exposure_ms": 1.0, "role": "post-off-1ms", "frames": 357},
    "tracking-on-long/23h52m32s": {"stage": "post", "state": "ON", "exposure_ms": 1.0, "role": "post-on-long", "frames": 7092},
}
INITIAL_ON_1MS_ROLE = "initial-on-1ms"
POST_ON_1MS_ROLE = "post-on-1ms"
LONG_ROLE = "post-on-long"

_PLT = None


# --------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------
def _as_float(v, default=np.nan):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return default
    return f


def _san(name):
    s = re.sub(r"[^A-Za-z0-9._-]+", "_", str(name))
    return s.strip("_") or "unit"


def _unit_seed(unit_id):
    """Deterministic independent RNG stream per unit: base seed + CRC32(unit id).

    Using a distinct stream per unit avoids replaying the same random numbers in
    different runs (which would spuriously correlate draws for similar residuals)
    while keeping replicate index ``i`` aligned across units so a shared
    reference run's draw can be reused in several comparisons.
    """
    crc = zlib.crc32(str(unit_id).encode("utf-8")) % (2 ** 31 - 1)
    return int((SEED + crc) % (2 ** 31))


def _clean(obj):
    """Convert numpy scalars/arrays and non-finite floats to plain JSON values."""
    if obj is None or isinstance(obj, (str, bool)):
        return obj
    if isinstance(obj, np.bool_):
        return bool(obj)
    if isinstance(obj, (np.floating, float)):
        v = float(obj)
        return v if math.isfinite(v) else None
    if isinstance(obj, (np.integer, int)):
        return int(obj)
    if isinstance(obj, np.ndarray):
        return _clean(obj.tolist())
    if isinstance(obj, dict):
        return {str(k): _clean(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_clean(v) for v in obj]
    return obj


def _ci(a):
    a = np.asarray(a, float)
    a = a[np.isfinite(a)]
    if a.size < 20:
        return None
    lo, hi = np.percentile(a, [CI_LO, CI_HI])
    return [float(lo), float(hi)]


def _envelope(cis):
    ok = [c for c in cis if c]
    if not ok:
        return None
    return [min(c[0] for c in ok), max(c[1] for c in ok)]


def _iso_to_unix(s):
    return datetime.fromisoformat(str(s)).replace(tzinfo=timezone.utc).timestamp()


def _mad(v):
    """1.4826 * median(|v - median(v)|): the MAD definition used everywhere."""
    v = np.asarray(v, float)
    v = v[np.isfinite(v)]
    if v.size == 0:
        return 0.0
    return MAD_K * float(np.median(np.abs(v - float(np.median(v)))))


def _std_scale(v):
    v = np.asarray(v, float)
    v = v[np.isfinite(v)]
    if v.size == 0:
        return 0.05
    return max(_mad(v), 0.05)


def _sigma_eff(err):
    err = np.asarray(err, float)
    good = err[np.isfinite(err) & (err > 0)]
    fallback = float(np.median(good)) if good.size else 0.1
    out = np.where(np.isfinite(err) & (err > 0), err, fallback)
    return np.maximum(out, SIGMA_FLOOR_PX)


def _median_dt(t):
    t = np.asarray(t, float)
    if t.size < 2:
        return 0.084
    d = np.diff(t)
    d = d[np.isfinite(d) & (d > 0)]
    if d.size == 0:
        return 0.084
    return float(np.median(d))


def _linfit(t, v):
    if t.size < 3:
        return float(np.mean(v)), 0.0
    A = np.column_stack([np.ones_like(t), t])
    coef, *_ = np.linalg.lstsq(A, v, rcond=None)
    return float(coef[0]), float(coef[1])


def _window_scatter(t, x, y):
    if t.size < 5:
        return float("inf")
    ax, bx = _linfit(t, x)
    ay, by = _linfit(t, y)
    rx = x - (ax + bx * t)
    ry = y - (ay + by * t)
    return math.hypot(_mad(rx), _mad(ry))


def _pyplot():
    global _PLT
    if _PLT is None:
        try:
            import matplotlib
            try:
                matplotlib.use("Agg")
            except Exception:
                pass
            import matplotlib.pyplot as plt
            _PLT = plt
        except Exception:
            _PLT = False
    return _PLT or None


# --------------------------------------------------------------------------
# Robust regression: Huber IRLS, c=1.345, scale 1.4826*MAD, 1/sigma^2 weights
# --------------------------------------------------------------------------
def _huber_shared(t, xs, ys, sig, star_of=None, *, c=HUBER_C,
                  max_iter=PRIMARY_IRLS_ITERS, tol=PRIMARY_TOL, warm=None):
    """Joint X/Y Huber regression: per-star intercepts, shared translation velocity.

    Model (t centred by the caller at the unit midtime = (first accepted + last accepted)/2,
    the same definition used for pair ranking):
        X_s = ax_s + ux*t,  Y_s = ay_s + uy*t.
    Residual scale per axis is 1.4826*MAD, MAD = median(|r - median(r)|); base weights
    are 1/sigma^2.
    ``warm`` may supply (wx, wy, params) from a previous fit (bootstrap restart).
    """
    t = np.asarray(t, float)
    xs = np.asarray(xs, float)
    ys = np.asarray(ys, float)
    sig = np.asarray(sig, float)
    n = t.size
    if n == 0:
        return {"ok": False, "reason": "empty selection"}
    if star_of is None:
        star_of = np.zeros(n, dtype=int)
    else:
        star_of = np.asarray(star_of, dtype=int)
    S = int(star_of.max()) + 1
    K = 2 * S + 2
    ix_ux, ix_uy = 2 * S, 2 * S + 1
    w0 = 1.0 / np.maximum(sig, SIGMA_FLOOR_PX) ** 2
    if warm is None:
        wx = w0.copy()
        wy = w0.copy()
        p = None
    else:
        wx = np.array(warm[0], float).copy()
        wy = np.array(warm[1], float).copy()
        p = np.array(warm[2], float).copy()
        if wx.size != n or wy.size != n or p.size != K:
            wx = w0.copy()
            wy = w0.copy()
            p = None

    def assemble(wx_, wy_):
        A = np.zeros((K, K))
        b = np.zeros(K)
        for s in range(S):
            m = star_of == s
            wxm = wx_[m]
            wym = wy_[m]
            tm = t[m]
            xm = xs[m]
            ym = ys[m]
            ix, iy = s, S + s
            swx = float(wxm.sum())
            swxt = float((wxm * tm).sum())
            A[ix, ix] += swx
            A[ix, ix_ux] += swxt
            A[ix_ux, ix] += swxt
            A[ix_ux, ix_ux] += float((wxm * tm * tm).sum())
            b[ix] += float((wxm * xm).sum())
            b[ix_ux] += float((wxm * tm * xm).sum())
            swy = float(wym.sum())
            swyt = float((wym * tm).sum())
            A[iy, iy] += swy
            A[iy, ix_uy] += swyt
            A[ix_uy, iy] += swyt
            A[ix_uy, ix_uy] += float((wym * tm * tm).sum())
            b[iy] += float((wym * ym).sum())
            b[ix_uy] += float((wym * tm * ym).sum())
        return A, b

    p_new = None
    n_it = 0
    sx = sy = float("nan")
    for it in range(max(1, int(max_iter))):
        n_it = it + 1
        A, b = assemble(wx, wy)
        try:
            p_new = np.linalg.solve(A, b)
        except np.linalg.LinAlgError:
            return {"ok": False, "reason": "singular weighted normal matrix", "n": n}
        if not np.all(np.isfinite(p_new)):
            return {"ok": False, "reason": "non-finite solution", "n": n}
        rxp = xs - (p_new[star_of] + p_new[ix_ux] * t)
        ryp = ys - (p_new[S + star_of] + p_new[ix_uy] * t)
        sx_new = _mad(rxp)
        sy_new = _mad(ryp)
        if not (np.isfinite(sx_new) and sx_new > 0):
            sx_new = float(np.sqrt(np.mean(rxp ** 2))) or 1e-12
        if not (np.isfinite(sy_new) and sy_new > 0):
            sy_new = float(np.sqrt(np.mean(ryp ** 2))) or 1e-12
        ux_ = rxp / sx_new
        uy_ = ryp / sy_new
        fx = np.where(np.abs(ux_) <= c, 1.0, c / np.maximum(np.abs(ux_), 1e-12))
        fy = np.where(np.abs(uy_) <= c, 1.0, c / np.maximum(np.abs(uy_), 1e-12))
        conv = False
        if p is not None:
            dp = float(np.max(np.abs(p_new - p)))
            conv = dp <= tol * (1.0 + float(np.max(np.abs(p_new))))
        p = p_new
        wx = w0 * fx
        wy = w0 * fy
        sx = sx_new
        sy = sy_new
        if conv and it > 0:
            break
    A_final, _ = assemble(wx, wy)
    rx = xs - (p[star_of] + p[ix_ux] * t)
    ry = ys - (p[S + star_of] + p[ix_uy] * t)
    return {
        "ok": True, "n": int(n), "S": int(S), "K": int(K),
        "ux": float(p[ix_ux]), "uy": float(p[ix_uy]),
        "params": p, "wx": wx, "wy": wy, "A": A_final,
        "sx": float(sx), "sy": float(sy), "rx": rx, "ry": ry,
        "n_iter": int(n_it), "converged": bool((conv if p is not None else False)),
    }


def _slope_sigmas(fit, sig):
    """Approximate asymptotic sigmas of the shared velocity components."""
    if not fit.get("ok") or fit.get("A") is None:
        return float("nan"), float("nan")
    try:
        invA = np.linalg.pinv(fit["A"])
    except np.linalg.LinAlgError:
        return float("nan"), float("nan")
    sig = np.asarray(sig, float)
    se_x = _std_scale(fit["rx"] / np.maximum(sig, SIGMA_FLOOR_PX))
    se_y = _std_scale(fit["ry"] / np.maximum(sig, SIGMA_FLOOR_PX))
    i = 2 * fit["S"]
    return (float(math.sqrt(max(invA[i, i], 0.0)) * se_x),
            float(math.sqrt(max(invA[i + 1, i + 1], 0.0)) * se_y))


def _fit_stars(tc, xs, ys, sig, star_of):
    """Shared-velocity fit, with a per-star agreement test when >1 star."""
    shared = _huber_shared(tc, xs, ys, sig, star_of)
    if not shared.get("ok"):
        return {"ok": False, "model": "failed", "reason": shared.get("reason")}
    out = {
        "ok": True, "model": "shared", "S": shared["S"], "fit": shared,
        "params": shared["params"], "ux": shared["ux"], "uy": shared["uy"],
        "per_star": {}, "per_star_params": {},
        "agreement": {"checked": False, "consistent": True, "stars": []},
    }
    codes = np.unique(star_of)
    if codes.size > 1:
        sux_sig, suy_sig = _slope_sigmas(shared, sig)
        consistent = True
        for cc in codes:
            m = star_of == cc
            entry = {"star": int(cc), "n": int(m.sum()), "used": False}
            if int(m.sum()) >= MIN_STAR_N:
                pf = _huber_shared(tc[m], xs[m], ys[m], sig[m])
                if pf.get("ok"):
                    vx_sig, vy_sig = _slope_sigmas(pf, sig[m])
                    ex = math.hypot(vx_sig, sux_sig)
                    ey = math.hypot(vy_sig, suy_sig)
                    chi2 = ((pf["ux"] - shared["ux"]) / ex) ** 2 + ((pf["uy"] - shared["uy"]) / ey) ** 2
                    entry.update(used=True, vx=pf["ux"], vy=pf["uy"],
                                 sigma_vx=vx_sig, sigma_vy=vy_sig,
                                 chi2=chi2, consistent=bool(chi2 <= 9.0))
                    out["per_star_params"][int(cc)] = pf["params"]
                    if not entry["consistent"]:
                        consistent = False
                else:
                    entry["reason"] = pf.get("reason", "per-star fit failed")
            else:
                entry["reason"] = f"fewer than {MIN_STAR_N} observations"
            out["per_star"][int(cc)] = entry
            out["agreement"]["stars"].append(entry)
        out["agreement"]["checked"] = True
        out["agreement"]["consistent"] = bool(consistent)
        if not consistent:
            out["model"] = "per-star"
    return out


def _model_residuals(x, y, star, tc, fr):
    if fr.get("model") == "shared":
        p = fr["params"]
        S = fr["S"]
        return x - (p[star] + p[2 * S] * tc), y - (p[S + star] + p[2 * S + 1] * tc)
    rx = np.full_like(x, np.nan)
    ry = np.full_like(y, np.nan)
    for c, pp in fr.get("per_star_params", {}).items():
        m = star == c
        rx[m] = x[m] - (pp[0] + pp[2] * tc[m])
        ry[m] = y[m] - (pp[1] + pp[3] * tc[m])
    return rx, ry


def _huber_design(t, y, sig, extra):
    """Huber IRLS for y ~ 1 + t + sum(beta_k * indicator_k); used for step fits."""
    t = np.asarray(t, float)
    y = np.asarray(y, float)
    sig = np.asarray(sig, float)
    cols = [np.ones_like(t), t] + [np.asarray(c, float) for c in extra]
    X = np.column_stack(cols)
    w0 = 1.0 / np.maximum(sig, SIGMA_FLOOR_PX) ** 2
    w = w0.copy()
    p = None
    p_prev = None
    for _ in range(40):
        Xw = X * w[:, None]
        A = Xw.T @ X
        b = Xw.T @ y
        try:
            p = np.linalg.solve(A, b)
        except np.linalg.LinAlgError:
            return None
        r = y - X @ p
        s = _mad(r)
        if not (np.isfinite(s) and s > 0):
            break
        u = r / s
        w = w0 * np.where(np.abs(u) <= HUBER_C, 1.0, HUBER_C / np.maximum(np.abs(u), 1e-12))
        if p_prev is not None and float(np.max(np.abs(p - p_prev))) <= 1e-10 * (1.0 + float(np.max(np.abs(p)))):
            break
        p_prev = p
    if p is None:
        return None
    Xw = X * w[:, None]
    A = Xw.T @ X
    r = y - X @ p
    s_eff = _std_scale(r / np.maximum(sig, SIGMA_FLOOR_PX))
    try:
        cov = np.linalg.pinv(A) * (s_eff ** 2)
        sigmas = [float(math.sqrt(max(cov[i, i], 0.0))) for i in range(cov.shape[0])]
    except np.linalg.LinAlgError:
        sigmas = [float("nan")] * (2 + len(extra))
    return {"params": [float(v) for v in p], "sigma": sigmas,
            "xhat": X @ p, "res": r}


def _fit_predict(fit, t_abs):
    """Predicted (x, y) of a unit's exported model (straight or step-adjusted)."""
    t = np.asarray(t_abs, float)
    x = fit["ax"] + fit["vx"] * (t - fit["t_ref"])
    y = fit["ay"] + fit["vy"] * (t - fit["t_ref"])
    for s in fit.get("steps_x") or []:
        x = x + float(s["cx"]) * (t >= float(s["time"]))
    for s in fit.get("steps_y") or []:
        y = y + float(s["cy"]) * (t >= float(s["time"]))
    return x, y


def _residual_stats(rx, ry):
    if rx.size == 0:
        return {}
    r = np.hypot(rx, ry)
    return {
        "sigma_x_robust": _mad(rx),
        "sigma_y_robust": _mad(ry),
        "rms_x": float(np.sqrt(np.mean(rx ** 2))),
        "rms_y": float(np.sqrt(np.mean(ry ** 2))),
        "radial_rms": float(np.sqrt(np.mean(r ** 2))),
        "radial_p95": float(np.percentile(r, 95)),
        "max_residual_px": float(np.max(r)),
    }


# --------------------------------------------------------------------------
# Jump / step detection (large coherent residual steps, non-manual mask)
# --------------------------------------------------------------------------
def _merge_flagged_steps(tstep, flags, gap_s, rx, ry):
    idx = np.where(flags)[0]
    if idx.size == 0:
        return []
    events = []
    cur = []
    for i in idx:
        if cur and tstep[i] - tstep[cur[-1]] > gap_s:
            events.append(cur)
            cur = []
        cur.append(int(i))
    if cur:
        events.append(cur)
    out = []
    for e in events:
        i0, i1 = e[0], e[-1]
        net = float(np.hypot(rx[i1 + 1] - rx[i0], ry[i1 + 1] - ry[i0]))
        peak = max(float(np.hypot(rx[i + 1] - rx[i], ry[i + 1] - ry[i])) for i in e)
        out.append({"i0": i0, "i1": i1, "steps": len(e), "t0": float(tstep[i0]),
                    "t1": float(tstep[i1]), "net_px": net, "peak_step_px": peak})
    return out


def _detect_jumps(t, rx, ry, row_idx, paths):
    """Candidate residual-step bursts with a robust-baseline evidence gate.

    A flagged burst is promoted to a usable persistent step only when the robust
    median shift between a >=3-frame post-event window and a >=3-frame pre-event
    window exceeds the existing 5 sigma step threshold AND the first three accepted
    frames after the burst stay displaced by at least half that shift relative to
    the robust pre-baseline. All candidates are retained in the audit and in the
    residual/jitter statistics; only confirmed steps feed the intercept-step model.
    """
    n = t.size
    if n < 8:
        return {"events": [], "sigma_step_px": None, "threshold_px": None,
                "candidate_count": 0, "confirmed_count": 0,
                "note": "fewer than eight accepted positions"}
    dx = np.diff(rx)
    dy = np.diff(ry)
    sx = _mad(dx)
    sy = _mad(dy)
    sig = math.hypot(sx, sy)
    if not (np.isfinite(sig) and sig > 0):
        return {"events": [], "sigma_step_px": None, "threshold_px": None,
                "candidate_count": 0, "confirmed_count": 0,
                "note": "degenerate step scale"}
    norm = np.hypot(dx, dy)
    threshold = JUMP_SIGMA * sig
    raw = _merge_flagged_steps(t[:-1], norm > threshold, JUMP_MERGE_S, rx, ry)
    events = []
    for e in raw:
        i0, j0 = e["i0"], e["i1"] + 1
        pre_idx = np.where(t >= t[i0] - JUMP_BASELINE_WINDOW_S)[0]
        pre_idx = pre_idx[pre_idx <= i0]
        post_idx = np.where((t >= t[j0]) & (t <= t[j0] + JUMP_BASELINE_WINDOW_S))[0]
        ev = {
            "accepted_position": int(i0),
            "row_index": int(row_idx[i0]),
            "path": paths[i0],
            "time": float(t[i0]),
            "end_time": float(t[j0]),
            "step_px": [float(rx[j0] - rx[i0]), float(ry[j0] - ry[i0])],
            "step_norm_px": float(e["net_px"]),
            "candidate_threshold_px": float(threshold),
            "pre_baseline_n": int(pre_idx.size),
            "post_baseline_n": int(post_idx.size),
        }
        if pre_idx.size < JUMP_BASELINE_MIN_FRAMES or post_idx.size < JUMP_BASELINE_MIN_FRAMES:
            ev.update(confirmed=False, persistence_frames=0,
                      baseline_shift_px=None, baseline_shift_norm_px=None,
                      rejection_reason="fewer than three accepted frames in a robust pre/post "
                                       "baseline window")
            events.append(ev)
            continue
        pre_x = float(np.median(rx[pre_idx]))
        pre_y = float(np.median(ry[pre_idx]))
        post_x = float(np.median(rx[post_idx]))
        post_y = float(np.median(ry[post_idx]))
        shift_x = post_x - pre_x
        shift_y = post_y - pre_y
        shift = math.hypot(shift_x, shift_y)
        ev.update(pre_baseline_px=[pre_x, pre_y], post_baseline_px=[post_x, post_y],
                  baseline_shift_px=[float(shift_x), float(shift_y)],
                  baseline_shift_norm_px=float(shift))
        if shift <= threshold:
            ev.update(confirmed=False, persistence_frames=0,
                      rejection_reason=f"robust baseline shift {shift:.2f} px <= 5 sigma "
                                       f"{threshold:.2f} px")
            events.append(ev)
            continue
        ux, uy = shift_x / shift, shift_y / shift
        pers = 0
        for q in range(j0, min(j0 + JUMP_MIN_PERSIST, n)):
            if t[q] - t[j0] > 2.0:
                break
            proj = (rx[q] - pre_x) * ux + (ry[q] - pre_y) * uy
            if proj >= 0.5 * shift:
                pers += 1
            else:
                break
        confirmed = bool(pers >= JUMP_MIN_PERSIST)
        ev.update(
            persistence_frames=int(pers), confirmed=confirmed,
            rejection_reason=None if confirmed else
            f"only {pers} of the first {JUMP_MIN_PERSIST} accepted frames after the burst stayed "
            f"displaced by >= half the robust baseline shift ({shift:.2f} px)")
        events.append(ev)
    return {"events": events, "sigma_step_px": float(sig), "threshold_px": float(threshold),
            "candidate_count": int(len(events)),
            "confirmed_count": int(sum(1 for ev in events if ev["confirmed"])),
            "note": "candidates are every flagged local step burst; a candidate becomes a usable "
                    "persistent step only through the robust pre/post baseline gate. Rejected "
                    "candidates stay in the event audit and in residual/jitter statistics."}


def _step_fit(tc, t_mid, rx, ry, sig, events, vx, vy):
    """Huber slope + intercept steps at confirmed persistent jumps.

    When it converges this is the *primary* exported estimator for the unit:
    the fit residuals, scatter statistics and bootstrap all follow from it, and
    the all-frame straight-line slope is retained only as a sensitivity result.
    Returns arrays ``rx``/``ry`` (fit residuals) for internal use; the unit JSON
    keeps only the scalar payload.
    """
    conf = [e for e in events if e["confirmed"]]
    if not conf:
        return None
    times = np.asarray([e["end_time"] for e in conf], float)
    tc = np.asarray(tc, float)
    cols = [(tc >= (x - t_mid)).astype(float) for x in times]
    fx = _huber_design(tc, rx, sig, cols)
    fy = _huber_design(tc, ry, sig, cols)
    if fx is None or fy is None:
        return None
    px = np.asarray(fx["params"], float)
    py = np.asarray(fy["params"], float)
    xhat = px[0] + px[1] * tc
    yhat = py[0] + py[1] * tc
    for i in range(len(times)):
        xhat = xhat + px[2 + i] * cols[i]
        yhat = yhat + py[2 + i] * cols[i]
    return {
        "steps": [{"time": float(times[i]), "cx": float(px[2 + i]), "cy": float(py[2 + i]),
                   "sigma_cx": fx["sigma"][2 + i], "sigma_cy": fy["sigma"][2 + i]}
                  for i in range(len(times))],
        "vx": float(px[1]), "vy": float(py[1]),
        "sigma_vx": fx["sigma"][1], "sigma_vy": fy["sigma"][1],
        "ax": float(px[0]), "ay": float(py[0]), "t_mid": float(t_mid),
        "rx": rx - xhat, "ry": ry - yhat,
        "straight_vx": float(vx), "straight_vy": float(vy),
        "dvx": float(px[1] - vx), "dvy": float(py[1] - vy),
        "note": "Primary exported velocity when persistent non-manual steps are resolved; "
                "the all-frame straight-line slope is the sensitivity result.",
    }


# --------------------------------------------------------------------------
# Residual autocorrelation and Lomb-Scargle
# --------------------------------------------------------------------------
def _acf_curve(t, r, max_lag_frac=0.25, sub_max=ACF_SUB_MAX):
    t = np.asarray(t, float)
    r = np.asarray(r, float)
    m0 = t.size
    if m0 < 20:
        return {"status": "too-few", "reason": f"{m0} positions"}
    step = max(1, int(math.ceil(m0 / float(sub_max))))
    ts = t[::step]
    rs = r[::step]
    if ts.size < 10:
        return {"status": "too-few-after-subsample"}
    span = float(ts[-1] - ts[0])
    if span <= 0:
        return {"status": "degenerate-time"}
    dtm = _median_dt(t)
    max_lag = max(span * max_lag_frac, 2 * dtm)
    iu, ju = np.triu_indices(ts.size, k=1)
    lag = ts[ju] - ts[iu]
    keep = lag <= max_lag
    if not np.any(keep):
        return {"status": "no-pairs"}
    rm = float(np.mean(rs))
    prod = (rs[iu][keep] - rm) * (rs[ju][keep] - rm)
    var = float(np.mean((rs - rm) ** 2))
    if not (var > 0):
        return {"status": "zero-variance"}
    binw = max(2.0 * dtm, min(span / 120.0, 0.5))
    nb = max(1, int(math.ceil(max_lag / binw)))
    b = np.minimum((lag[keep] / binw).astype(int), nb - 1)
    cnt = np.bincount(b, minlength=nb).astype(float)
    sums = np.bincount(b, weights=prod, minlength=nb)
    acf = np.full(nb, np.nan)
    good = cnt > 0
    acf[good] = sums[good] / cnt[good] / var
    return {"status": "ok", "lags": (np.arange(nb) + 0.5) * binw, "acf": acf,
            "binw": float(binw), "subsample": int(step), "max_lag": float(max_lag),
            "n": int(ts.size)}


def _efold_from_curve(c):
    if not isinstance(c, dict) or c.get("status") != "ok":
        return None
    acf = np.asarray(c["acf"], float)
    lags = np.asarray(c["lags"], float)
    val = 1.0 / math.e
    idx = np.where(np.isfinite(acf) & (acf <= val))[0]
    if idx.size == 0:
        return None
    i = int(idx[0])
    if i == 0:
        return float(lags[0])
    y0, y1 = float(acf[i - 1]), float(acf[i])
    x0, x1 = float(lags[i - 1]), float(lags[i])
    if not np.isfinite(y0) or y1 == y0:
        return float(x1)
    return float(x0 + (x1 - x0) * (val - y0) / (y1 - y0))


def _curve_for_json(c, limit=48):
    if not isinstance(c, dict) or c.get("status") != "ok":
        return {"status": c.get("status") if isinstance(c, dict) else "missing"}
    lags = np.asarray(c["lags"], float)
    acf = np.asarray(c["acf"], float)
    step = max(1, int(math.ceil(lags.size / limit)))
    return {"lag_s": [float(v) for v in lags[::step]],
            "acf": [float(v) if np.isfinite(v) else None for v in acf[::step]],
            "binw_s": float(c["binw"]), "subsample": int(c["subsample"])}


def _acf_e_folding(t, rx, ry):
    cx = _acf_curve(t, rx)
    cy = _acf_curve(t, ry)
    ex = _efold_from_curve(cx)
    ey = _efold_from_curve(cy)
    vals = [v for v in (ex, ey) if v is not None]
    return {
        "efold_s": float(max(vals)) if vals else None,
        "efold_s_x": ex, "efold_s_y": ey,
        "curve_x": _curve_for_json(cx), "curve_y": _curve_for_json(cy),
        "note": "E-folding of the residual autocorrelation (even subsample <= %d); "
                "used only to choose the moving-block duration." % ACF_SUB_MAX,
    }


def _lomb_scargle(t, r):
    r = np.asarray(r, float)
    t = np.asarray(t, float)
    if t.size < 30:
        return {"available": False, "reason": "fewer than 30 positions"}
    span = float(t[-1] - t[0])
    med = _median_dt(t)
    if span <= 0 or med <= 0:
        return {"available": False, "reason": "degenerate time base"}
    fmin = 1.0 / (span / 3.0)
    fmax = 1.0 / (3.0 * med)
    if fmax <= fmin:
        return {"available": False, "reason": "empty frequency band"}
    try:
        from astropy.timeseries import LombScargle
    except Exception as exc:  # pragma: no cover - environment dependent
        return {"available": False, "reason": f"astropy unavailable: {exc}"}
    try:
        ls = LombScargle(t - t[0], r, fit_mean=True, center_data=True)
        freq, power = ls.autopower(minimum_frequency=fmin, maximum_frequency=fmax,
                                   samples_per_peak=5, normalization="psd")
    except Exception as exc:  # pragma: no cover - environment dependent
        return {"available": False, "reason": f"LombScargle failed: {exc}"}
    peaks = []
    for i in np.argsort(power)[::-1]:
        if 0 < i < power.size - 1 and power[i] >= power[i - 1] and power[i] >= power[i + 1]:
            peaks.append(int(i))
        if len(peaks) >= 3:
            break
    out = []
    for i in peaks:
        f = float(freq[i])
        pw = float(power[i])
        fap = None
        try:
            fap = float(ls.false_alarm_probability(pw, method="baluev"))
        except Exception:
            fap = None
        out.append({"frequency_hz": f, "period_s": 1.0 / f, "power": pw,
                    "false_alarm_probability": fap, "status": "candidate"})
    return {"available": True, "n_frequencies": int(freq.size),
            "period_min_s": float(1.0 / fmax), "period_max_s": float(1.0 / fmin),
            "peaks": out}


def _mark_repetition(t, r, ls):
    """Test whether each full-series peak recurs as a top peak in both halves."""
    peaks = ls.get("peaks") if isinstance(ls, dict) else None
    if not peaks:
        return
    half = t[0] + (t[-1] - t[0]) / 2.0
    halves = {}
    for name, sel in (("early", t <= half), ("late", t > half)):
        tt = t[sel]
        rr = r[sel]
        if tt.size < 50 or (tt[-1] - tt[0]) < 5.0:
            halves[name] = None
        else:
            halves[name] = _lomb_scargle(tt, rr)
    for pk in peaks:
        P = pk["period_s"]
        rep = {}
        for name in ("early", "late"):
            got = halves[name]
            hit = None
            if isinstance(got, dict) and got.get("available"):
                for q in got.get("peaks", []):
                    if abs(math.log(q["period_s"] / P)) <= math.log(1.25):
                        hit = q
                        break
            rep[name] = bool(hit)
            if hit is not None:
                rep[name + "_fap"] = hit.get("false_alarm_probability")
        pk["repeated_halves"] = rep
        pk["repeated_windows"] = bool(rep.get("early") and rep.get("late"))
        pk["status"] = "repeated-in-both-halves" if pk["repeated_windows"] else "candidate"


def _spectra(t, rx, ry):
    acf = _acf_e_folding(t, rx, ry)
    return {
        "acf": acf,
        "lomb_scargle": {"available": False,
                         "note": "Omitted by user priority: practical adjustment decision."},
    }, acf["efold_s"]


# --------------------------------------------------------------------------
# Moving-block residual bootstrap (elapsed-time blocks)
# --------------------------------------------------------------------------
def _block_index_sample(t, B, rng, med_dt):
    n = t.size
    if n == 0:
        return np.zeros(0, dtype=int)
    if n < 4:
        return rng.integers(0, n, size=n)
    span = float(t[-1] - t[0])
    if span <= B or med_dt <= 0:
        return np.arange(n)
    k_mean = max(2.0, B / med_dt)
    parts = []
    total = 0
    guard = 0
    while total < n and guard < 4 * n:
        guard += 1
        s = rng.uniform(t[0], t[-1] - B)
        i0 = int(np.searchsorted(t, s, side="left"))
        i1 = int(np.searchsorted(t, s + B, side="right"))
        if i1 <= i0:
            i0 = min(max(i0, 0), n - 1)
            i1 = i0 + 1
        parts.append(np.arange(i0, i1))
        total += i1 - i0
    if not parts:
        return rng.integers(0, n, size=n)
    idx = np.concatenate(parts)
    if idx.size < n:
        idx = np.tile(idx, int(math.ceil(n / idx.size)))
    return idx[:n]


def _bootstrap_draws(tc, xs, ys, sig, star, fit, block_s, n_boot, seed):
    rng = np.random.default_rng(int(seed))
    S = fit["S"]
    p = fit["params"]
    iux, iuy = 2 * S, 2 * S + 1
    xhat = p[star] + p[iux] * tc
    yhat = p[S + star] + p[iuy] * tc
    rx0 = xs - xhat
    ry0 = ys - yhat
    med = _median_dt(tc)
    out = {k: np.full(int(n_boot), np.nan) for k in ("vx", "vy", "speed", "radial_rms")}
    warm = (fit["wx"], fit["wy"], p.copy())
    for b in range(int(n_boot)):
        idx = _block_index_sample(tc, block_s, rng, med)
        xb = xhat + rx0[idx]
        yb = yhat + ry0[idx]
        fb = _huber_shared(tc, xb, yb, sig, star, max_iter=BOOT_IRLS_ITERS,
                           tol=BOOT_TOL, warm=warm)
        if not fb.get("ok"):
            continue
        pb = fb["params"]
        out["vx"][b] = float(pb[iux])
        out["vy"][b] = float(pb[iuy])
        out["speed"][b] = float(math.hypot(pb[iux], pb[iuy]))
        rxb = xb - (pb[star] + pb[iux] * tc)
        ryb = yb - (pb[S + star] + pb[iuy] * tc)
        out["radial_rms"][b] = float(np.sqrt(np.mean(rxb ** 2 + ryb ** 2)))
    return out


def _bootstrap_draws_step(tc, xs, ys, sig, step, cols, block_s, n_boot, seed):
    """Moving-block residual bootstrap for the slope+intercept-steps estimator."""
    rng = np.random.default_rng(int(seed))
    med = _median_dt(tc)
    xhat = np.full(tc.size, float(step["ax"])) + float(step["vx"]) * tc
    yhat = np.full(tc.size, float(step["ay"])) + float(step["vy"]) * tc
    for i, s in enumerate(step["steps"]):
        xhat = xhat + float(s["cx"]) * cols[i]
        yhat = yhat + float(s["cy"]) * cols[i]
    rx0 = xs - xhat
    ry0 = ys - yhat
    out = {k: np.full(int(n_boot), np.nan) for k in ("vx", "vy", "speed", "radial_rms")}
    for b in range(int(n_boot)):
        idx = _block_index_sample(tc, block_s, rng, med)
        xb = xhat + rx0[idx]
        yb = yhat + ry0[idx]
        fx = _huber_design(tc, xb, sig, cols)
        fy = _huber_design(tc, yb, sig, cols)
        if fx is None or fy is None:
            continue
        out["vx"][b] = fx["params"][1]
        out["vy"][b] = fy["params"][1]
        out["speed"][b] = float(math.hypot(fx["params"][1], fy["params"][1]))
        out["radial_rms"][b] = float(np.sqrt(np.mean(fx["res"] ** 2 + fy["res"] ** 2)))
    return out


def _bootstrap_unit(tc, x, y, sig, star, fit, efold, step=None, n_boot=N_BOOT, seed=SEED):
    span = float(tc[-1] - tc[0])
    med = _median_dt(tc)
    cap = max(span * BOOT_BLOCK_CAP_FRAC, 2 * med)
    if efold is None or not np.isfinite(efold):
        B = cap
    else:
        B = min(max(BOOT_BLOCK_FLOOR_S, float(efold)), cap)
    B = max(B, min(2 * med, cap))
    B_half = min(max(B / 2.0, min(2 * med, cap)), cap)
    B_double = min(2.0 * B, cap)
    step_cols = None
    if step is not None:
        step_cols = [(tc >= (s["time"] - step["t_mid"])).astype(float) for s in step["steps"]]
    draws = {}
    n_ok = {}
    for tag, bb, sseed in (("", B, seed), ("_half", B_half, seed + 1), ("_double", B_double, seed + 2)):
        if step is None:
            d = _bootstrap_draws(tc, x, y, sig, star, fit, bb, n_boot, sseed)
        else:
            d = _bootstrap_draws_step(tc, x, y, sig, step, step_cols, bb, n_boot, sseed)
        for k, v in d.items():
            draws[k + tag] = v
        draws["block_s" + tag] = np.array(float(bb))
        n_ok[{"": "base", "_half": "half", "_double": "double"}[tag]] = int(np.isfinite(d["speed"]).sum())
    meta = {
        "n": int(n_boot), "seed": int(seed),
        "estimator": "step-adjusted" if step is not None else "straight",
        "block_s": float(B), "block_half_s": float(B_half), "block_double_s": float(B_double),
        "effective_blocks": float(span / B) if B > 0 else None,
        "acf_efold_s": None if efold is None else float(efold),
        "n_ok": n_ok,
        "weak": bool((efold is None) or (B <= 0) or (span / B < 5.0) or (n_ok.get("base", 0) < 0.5 * n_boot)),
        "note": "Joint moving-block residual bootstrap on elapsed time; the refit repeats the "
                "unit's primary estimator (straight shared-slope line, or slope+intercept-steps) "
                "from primary weights or from the step model; ci_* are base-block percentile "
                "intervals, ci_env_* span the half/base/double block envelope. Replicate index is "
                "reproducible across units (per-unit stream derived from seed %d)." % SEED,
    }
    return draws, meta


def _save_draws(boot_dir, unit_id, draws, meta, t_rel, rx, ry, indices):
    name = _san(unit_id) + ".npz"
    payload = {}
    for k, v in draws.items():
        arr = np.asarray(v, float)
        payload[k] = arr if arr.ndim else np.array(float(arr))
    payload.update({
        "t_rel_s": np.asarray(t_rel, float),
        "residual_x_px": np.asarray(rx, float),
        "residual_y_px": np.asarray(ry, float),
        "indices": np.asarray(indices, np.int64),
        "huber_c": np.array(HUBER_C),
        "mad_scale": np.array(MAD_K),
        "sigma_floor_px": np.array(SIGMA_FLOOR_PX),
        "n_boot": np.array(int(meta["n"])),
        "seed_base": np.array(int(meta["seed"])),
        "block_s_base": np.array(float(meta["block_s"])),
        "block_s_half": np.array(float(meta["block_half_s"])),
        "block_s_double": np.array(float(meta["block_double_s"])),
        "effective_blocks": np.array(float(meta["effective_blocks"] or np.nan)),
        "weak": np.array(bool(meta["weak"])),
        "estimator": np.array(str(meta.get("estimator", "straight"))),
    })
    np.savez_compressed(boot_dir / name, **payload)
    return "bootstrap/" + name


# --------------------------------------------------------------------------
# Manual recentering detection (exported for the measurement stage)
# --------------------------------------------------------------------------
def _local_step_sigma(tstep, dx, dy, half=MOVE_LOCAL_HALF_S):
    n = tstep.size
    if n == 0:
        return np.zeros(0)
    gx = np.empty(n)
    gy = np.empty(n)
    lo = np.searchsorted(tstep, tstep - half, side="left")
    hi = np.searchsorted(tstep, tstep + half, side="right")
    for i in range(n):
        sx = dx[lo[i]:hi[i]]
        sy = dy[lo[i]:hi[i]]
        gx[i] = _mad(sx)
        gy[i] = _mad(sy)
    return np.hypot(gx, gy)


def _running_median(t, v, half):
    n = t.size
    out = np.empty(n)
    lo = np.searchsorted(t, t - half, side="left")
    hi = np.searchsorted(t, t + half, side="right")
    for i in range(n):
        out[i] = np.median(v[lo[i]:hi[i]])
    return out


def _running_nanmedian(t, v, half):
    n = t.size
    out = np.full(n, np.nan)
    lo = np.searchsorted(t, t - half, side="left")
    hi = np.searchsorted(t, t + half, side="right")
    for i in range(n):
        s = v[lo[i]:hi[i]]
        s = s[np.isfinite(s)]
        if s.size:
            out[i] = float(np.median(s))
    return out


def _settle_after(tt, xx, yy, t_start, t_end, exclude_spans=(),
                  settle_window_s=SETTLE_WINDOW_S, settle_factor=SETTLE_FACTOR,
                  quiet_window_s=QUIET_WINDOW_S):
    """First window after ``t_end`` whose robust scatter is back within factor*quiet.

    Quiet reference uses only windows that clear every span in ``exclude_spans``
    (defaults to this episode's own bracket): a window counts as quiet when it ends
    at least one window before a span's start or begins at least three windows
    after its end.
    """
    t0, t1 = float(tt[0]), float(tt[-1])
    spans = tuple(exclude_spans) if exclude_spans else ((t_start, t_end),)
    strict = []
    loose = []
    s = t0
    w = float(quiet_window_s)
    while s + w <= t1:
        strict_ok = True
        loose_ok = True
        for (a, b) in spans:
            if not ((s + w <= a - w) or (s >= b + 3.0 * w)):
                strict_ok = False
            if not ((s + w <= a) or (s >= b)):
                loose_ok = False
        m = (tt >= s) & (tt <= s + w)
        if int(m.sum()) >= 10:
            sc = _window_scatter(tt[m], xx[m], yy[m])
            if np.isfinite(sc):
                if strict_ok:
                    strict.append(sc)
                elif loose_ok:
                    loose.append(sc)
        s += w
    quiet_note = None
    if len(strict) >= 3:
        ref = float(np.median(strict))
        n_quiet = len(strict)
    elif len(loose) >= 5:
        ref = float(np.percentile(loose, 25))
        n_quiet = len(loose)
        quiet_note = ("fewer than three strict quiet windows; reference is the 25th percentile of "
                      "non-overlapping windows (conservative low-scatter reference)")
    else:
        return None, {"reason": "no usable quiet reference windows outside the episode masks",
                      "n_strict": len(strict), "n_loose": len(loose)}
    s = t_end
    while s + settle_window_s <= t1:
        m = (tt >= s) & (tt <= s + settle_window_s)
        if int(m.sum()) >= 5:
            sc = _window_scatter(tt[m], xx[m], yy[m])
            if np.isfinite(sc) and sc <= settle_factor * ref:
                return float(min(s + settle_window_s, t1)), {
                    "quiet_median_px": ref, "n_quiet_windows": n_quiet, "quiet_note": quiet_note,
                    "settle_window_start": float(s), "settle_window_scatter_px": float(sc)}
        s += 1.0
    return None, {"reason": "no 5 s window recovered to twice the quiet scatter before run end",
                  "quiet_median_px": ref, "n_quiet_windows": n_quiet, "quiet_note": quiet_note}


def _position_shift_gate(t, x, y, t0, t1, min_net_px=MOVE_MIN_NET_PX,
                         window=JUMP_BASELINE_WINDOW_S, min_frames=JUMP_BASELINE_MIN_FRAMES,
                         factor=JUMP_SIGMA):
    """Robust baseline-shift evidence gate for a candidate pointing episode.

    Compares the median position in a >=3-frame window after ``t1`` with the
    median in a >=3-frame window before ``t0``. Requires the shift to clear
    ``factor`` times the local position scatter (with a small absolute floor) and
    the first three accepted frames after ``t1`` to stay displaced by at least
    half the shift relative to the pre-baseline.
    """
    pre = np.where((t >= t0 - window) & (t < t0))[0]
    post = np.where((t > t1) & (t <= t1 + window))[0]
    info = {"pre_frames": int(pre.size), "post_frames": int(post.size)}
    if pre.size < min_frames or post.size < min_frames:
        info.update(ok=False, shift_px=None, shift_norm_px=None, sigma_px=None,
                    threshold_px=None, persistence_frames=0,
                    reason="fewer than three accepted frames in a robust pre/post baseline window")
        return info
    pre_x = float(np.median(x[pre]))
    pre_y = float(np.median(y[pre]))
    post_x = float(np.median(x[post]))
    post_y = float(np.median(y[post]))
    shift_x = post_x - pre_x
    shift_y = post_y - pre_y
    shift = math.hypot(shift_x, shift_y)
    sig = max(math.hypot(_mad(x[pre]), _mad(y[pre])), math.hypot(_mad(x[post]), _mad(y[post])))
    thr = max(factor * sig, min_net_px)
    info.update(pre_baseline_px=[pre_x, pre_y], post_baseline_px=[post_x, post_y],
                shift_px=[float(shift_x), float(shift_y)], shift_norm_px=float(shift),
                sigma_px=float(sig), threshold_px=float(thr))
    if shift <= thr:
        info.update(ok=False, persistence_frames=0,
                    reason=f"robust baseline shift {shift:.2f} px <= threshold {thr:.2f} px")
        return info
    ux, uy = shift_x / shift, shift_y / shift
    pers = 0
    for q in np.where(t > t1)[0]:
        if t[q] - t1 > 2.0:
            break
        proj = (x[q] - pre_x) * ux + (y[q] - pre_y) * uy
        if proj >= 0.5 * shift:
            pers += 1
        else:
            break
        if pers >= JUMP_MIN_PERSIST:
            break
    ok = bool(pers >= JUMP_MIN_PERSIST)
    info.update(persistence_frames=int(pers), ok=ok,
                reason=None if ok else f"only {pers} of the first {JUMP_MIN_PERSIST} accepted "
                                       f"frames after the episode stayed displaced by >= half the shift")
    return info


def _audited_events_for_span(tt, margin_s=120.0):
    """Verified long-run brackets whose absolute time falls inside this run's span."""
    out = []
    for spec in VERIFIED_LONG_RUN_EPISODES:
        try:
            a = _iso_to_unix(spec["t0_utc"])
            b = _iso_to_unix(spec["t1_utc"])
        except (KeyError, TypeError, ValueError):
            continue
        if not (tt.size and tt[0] - margin_s <= a <= tt[-1] + margin_s and b >= a):
            continue
        out.append({"t0": a, "t1": b, "label": spec.get("label"),
                    "classification": spec.get("classification"),
                    "provenance": spec.get("provenance"),
                    "frame_first": spec.get("frame_first"), "frame_last": spec.get("frame_last"),
                    "elapsed_s": spec.get("elapsed_s")})
    return out


def detect_long_move(t, x, y, *, sigma=MOVE_SIGMA, local_half_s=MOVE_LOCAL_HALF_S,
                     merge_s=MOVE_MERGE_S, min_step_px=MOVE_MIN_STEP_PX,
                     min_net_px=MOVE_MIN_NET_PX, median_window_s=MOVE_MEDIAN_WINDOW_S,
                     settle_window_s=SETTLE_WINDOW_S, settle_factor=SETTLE_FACTOR,
                     quiet_window_s=QUIET_WINDOW_S, guard_s=GUARD_SENSITIVITY_S,
                     known_events="auto"):
    """Locate large pointing episodes inside the long ON run.

    ``t, x, y`` are accepted (measurable, timing-usable) primary-star positions in
    seconds/native px; any order (sorted internally). Automatic local-step
    detection is unioned with any ``known_events``
    ({"t0","t1","label","classification","provenance"}) whose bracket lies inside
    the run; those are audited seeds with explicit provenance, not a classifier.
    Each episode receives its own conservative settling window; episodes whose
    masks overlap or whose settling does not recover before the next episode are
    merged; the stable intervals between masks are reported as ``segments`` with a
    +/-2 s guard for the sensitivity comparison.

    Returns ``episodes`` (per-episode move_start/move_end/settle_end with
    provenance/classification), ``segments``, ``mask_spans``, the merged
    ``events`` audit and notes. ``move_start``/``move_end``/``settle_end`` remain
    the first episode's values for backwards compatibility. No cause is assigned
    to any episode.
    """
    t = np.asarray(t, float)
    x = np.asarray(x, float)
    y = np.asarray(y, float)
    order = np.argsort(t, kind="stable")
    tt, xx, yy = t[order], x[order], y[order]
    out = {"detected": False, "separated": False, "status": "not-evaluated",
           "move_start": None, "move_end": None, "settle_end": None,
           "episodes": [], "episode_count": 0, "mask_spans": [],
           "segments": [], "events": [], "quiet_median_px": None, "notes": []}
    n = tt.size
    if n < 200:
        out["status"] = "insufficient"
        out["notes"].append(f"{n} accepted positions (<200)")
        return out
    span = float(tt[-1] - tt[0])
    if span < 60.0:
        out["status"] = "insufficient"
        out["notes"].append(f"span {span:.1f} s (<60 s)")
        return out
    smx = _running_median(tt, xx, median_window_s / 2.0)
    smy = _running_median(tt, yy, median_window_s / 2.0)
    lag_s = float(median_window_s)
    j = np.searchsorted(tt, tt - lag_s, side="right") - 1
    valid = j >= 0
    dx_lag = np.full(tt.size, np.nan)
    dy_lag = np.full(tt.size, np.nan)
    dx_lag[valid] = smx[valid] - smx[j[valid]]
    dy_lag[valid] = smy[valid] - smy[j[valid]]
    base_dx = _running_nanmedian(tt, dx_lag, local_half_s)
    base_dy = _running_nanmedian(tt, dy_lag, local_half_s)
    rdx = dx_lag - base_dx
    rdy = dy_lag - base_dy
    sig_loc = _local_step_sigma(tt, rdx, rdy, local_half_s)
    norm_res = np.hypot(rdx, rdy)
    flags = valid & (norm_res > np.maximum(sigma * sig_loc, min_step_px))
    idx = np.where(flags)[0]
    groups = []
    cur = []
    for i in idx:
        if cur and tt[i] - tt[cur[-1]] > merge_s:
            groups.append(cur)
            cur = []
        cur.append(int(i))
    if cur:
        groups.append(cur)
    out["events"] = []
    for grp in groups:
        i0, i1 = grp[0], grp[-1]
        out["events"].append({
            "t0": float(max(tt[0], tt[i0] - lag_s)), "t1": float(tt[i1]),
            "samples": int(len(grp)),
            "peak_displacement_px": float(max(np.hypot(rdx[i], rdy[i]) for i in grp)),
            "threshold_px": float(max(sigma * max(float(sig_loc[i0]), 1e-12), min_step_px)),
            "promoted": False, "gate": None, "rejection_reason": None,
        })
    out["threshold_note"] = (
        "candidate threshold: %.1f robust local (%.0f s) sigmas of the %.1f s-lagged running-median "
        "displacement after subtracting its local steady baseline, with a %.2f px absolute floor; "
        "merge gap <%.0f s" % (sigma, local_half_s, lag_s, min_step_px, merge_s))
    if known_events == "auto" or known_events is None:
        known = _audited_events_for_span(tt)
    else:
        known = list(known_events)
    ignored = []
    seeds = []
    audited_entries = []
    for kv in known:
        try:
            a, b = float(kv["t0"]), float(kv["t1"])
        except (KeyError, TypeError, ValueError):
            ignored.append({"event": {k: kv.get(k) for k in ("label", "t0_utc", "t1_utc")},
                            "reason": "missing/invalid t0/t1"})
            continue
        if not (tt[0] - 120.0 <= a <= tt[-1] + 120.0 and b >= a):
            ignored.append({"event": {k: kv.get(k) for k in ("label", "t0_utc", "t1_utc",
                                                             "frame_first", "frame_last")},
                            "reason": "bracket outside this run's span"})
            continue
        entry = {"t0": a, "t1": b, "sources": ["verified-bracket"],
                 "label": kv.get("label"), "classification": kv.get("classification"),
                 "provenance": kv.get("provenance"),
                 "frames": [kv.get("frame_first"), kv.get("frame_last")],
                 "elapsed_s": kv.get("elapsed_s"),
                 "baseline_gate": _position_shift_gate(tt, xx, yy, a, b, min_net_px)}
        audited_entries.append(entry)
        seeds.append(entry)
    promoted_auto = 0
    for c in out["events"]:
        gate = _position_shift_gate(tt, xx, yy, c["t0"], c["t1"], min_net_px)
        c["gate"] = gate
        c["promoted"] = bool(gate["ok"])
        if gate["ok"]:
            promoted_auto += 1
            seeds.append({"t0": c["t0"], "t1": c["t1"], "sources": ["automatic-gated"],
                          "net_px": c["peak_displacement_px"],
                          "peak_step_px": c["peak_displacement_px"],
                          "baseline_gate": gate})
        else:
            c["rejection_reason"] = gate.get("reason")
    out["audited_seeds"] = audited_entries
    out["automatic_candidates"] = int(len(out["events"]))
    out["automatic_candidates_promoted"] = int(promoted_auto)
    out["detected"] = bool(out["events"]) or bool(audited_entries)
    if ignored:
        out["ignored_known_events"] = ignored
    if not out["detected"]:
        out["status"] = "no-large-steps"
        out["notes"].append("no lagged-displacement candidate and no audited bracket; "
                            "cannot locate a move")
        return out
    if not seeds:
        out["status"] = "no-promoted-episode"
        out["notes"].append("candidates were flagged but none cleared the robust baseline-shift gate; "
                            "they remain candidates for review and create no exclusions")
        return out

    def _merge_seeds(items, gap):
        items = sorted(items, key=lambda e: e["t0"])
        merged = []
        for e in items:
            if merged and e["t0"] <= merged[-1]["t1"] + gap:
                tgt = merged[-1]
                tgt["t1"] = max(tgt["t1"], e["t1"])
                tgt["sources"] = list(dict.fromkeys(tgt["sources"] + e["sources"]))
                for k in ("label", "classification", "provenance", "frames", "elapsed_s",
                          "net_px", "peak_step_px", "baseline_gate", "gate"):
                    if k in e and k not in tgt:
                        tgt[k] = e[k]
                gk = e.get("baseline_gate") or e.get("gate")
                cur = tgt.get("baseline_gate") or tgt.get("gate")
                if gk and (not cur or (gk.get("ok") and not cur.get("ok"))):
                    tgt["baseline_gate"] = gk
            else:
                merged.append(dict(e))
        return merged

    episodes = _merge_seeds(seeds, EPISODE_MERGE_GAP_S)
    if not episodes:
        out["detected"] = bool(events)
        out["status"] = "sub-pixel-only" if events else "no-large-steps"
        out["notes"].append("no usable episode seed (automatic detection or verified bracket)")
        return out

    def _settles(eps):
        spans = [(e["t0"], e["t1"]) for e in eps]
        return [_settle_after(tt, xx, yy, e["t0"], e["t1"], exclude_spans=spans,
                              settle_window_s=settle_window_s, settle_factor=settle_factor,
                              quiet_window_s=quiet_window_s) for e in eps]

    settled = _settles(episodes)
    for _ in range(8):
        merged_now = False
        for i in range(len(episodes) - 1):
            se, _info = settled[i]
            if se is None or (episodes[i + 1]["t0"] - se) <= EPISODE_SETTLE_MERGE_S:
                tgt = episodes[i]
                nxt = episodes.pop(i + 1)
                tgt["t1"] = max(tgt["t1"], nxt["t1"])
                tgt["sources"] = list(dict.fromkeys(tgt["sources"] + nxt["sources"]))
                for k in ("label", "classification", "provenance", "frames", "elapsed_s"):
                    if k in nxt and k not in tgt:
                        tgt[k] = nxt[k]
                settled = _settles(episodes)
                merged_now = True
                break
        if not merged_now:
            break
    if any(se is None for se, _ in settled):
        out.update(status="settling-not-recovered", move_start=float(episodes[0]["t0"]),
                   move_end=float(episodes[0]["t1"]), settle_end=None,
                   episodes=[{"index": i + 1,
                              "label": e.get("label") or f"pointing episode {i + 1}",
                              "classification": e.get("classification",
                                                      "auto-detected pointing discontinuity, cause unknown"),
                              "provenance": e.get("provenance", "automatic local-step detection"),
                              "sources": e["sources"], "frames": e.get("frames"),
                              "elapsed_s": e.get("elapsed_s"),
                              "move_start": float(e["t0"]), "move_end": float(e["t1"]),
                              "settle_end": None, "settle_info": info}
                             for i, (e, (se, info)) in enumerate(zip(episodes, settled))])
        out["notes"].append("at least one episode did not recover to twice the quiet scatter; "
                            "no stable-segment fit is issued for the long run")
        return out
    eps_out = []
    for i, (e, (se, info)) in enumerate(zip(episodes, settled)):
        n_masked = int(((tt > e["t0"]) & (tt < se)).sum())
        eps_out.append({
            "index": i + 1, "label": e.get("label") or f"pointing episode {i + 1}",
            "classification": e.get("classification",
                                   "auto-detected large pointing discontinuity, cause unknown"),
            "provenance": e.get("provenance", "automatic local-step detection"),
            "sources": e["sources"], "frames": e.get("frames"), "elapsed_s": e.get("elapsed_s"),
            "detected_step_px": e.get("net_px"), "peak_step_px": e.get("peak_step_px"),
            "baseline_gate": e.get("baseline_gate") or e.get("gate"),
            "move_start": float(e["t0"]), "move_end": float(e["t1"]), "settle_end": float(se),
            "settle_info": info, "n_frames_masked": n_masked,
        })
    out.update(separated=True, status="separated", episodes=eps_out, episode_count=len(eps_out),
               move_start=eps_out[0]["move_start"], move_end=eps_out[0]["move_end"],
               settle_end=eps_out[0]["settle_end"],
               quiet_median_px=eps_out[0]["settle_info"].get("quiet_median_px"))
    spans = sorted([[float(e["move_start"]), float(e["settle_end"])] for e in eps_out])
    merged_spans = []
    for a, b in spans:
        if merged_spans and a <= merged_spans[-1][1]:
            merged_spans[-1][1] = max(merged_spans[-1][1], b)
        else:
            merged_spans.append([a, b])
    segments = []
    cursor = float(tt[0])
    for a, b in merged_spans:
        if a > cursor:
            segments.append({"t0": cursor, "t1": a, "guard_t0": cursor,
                             "guard_t1": float(a - guard_s),
                             "label": f"stable-{len(segments) + 1}"})
        cursor = max(cursor, float(b))
    if cursor < float(tt[-1]):
        segments.append({"t0": cursor, "t1": float(tt[-1]), "guard_t0": float(cursor + guard_s),
                         "guard_t1": float(tt[-1]), "label": f"stable-{len(segments) + 1}"})
    out["segments"] = segments
    out["mask_spans"] = merged_spans
    out["excluded_frames"] = int(sum(1 for tv in tt if any(a < tv < b for a, b in merged_spans)))
    out["cause_note"] = ("Pointing episodes are measured discontinuities in image position; no cause "
                         "is assigned to any episode. An episode with unknown cause is not classified "
                         "as intentional or manual.")
    if not segments:
        out["status"] = "separated-but-empty"
        out["notes"].append("episode masks cover the whole run; no stable segment remains")
    return out


# --------------------------------------------------------------------------
# Row parsing / run classification
# --------------------------------------------------------------------------
def _row_run(row):
    r = row.get("run")
    if isinstance(r, str) and r.strip():
        return r.strip().strip("/")
    p = row.get("path")
    if isinstance(p, str) and p:
        return str(Path(p).parent).replace("\\", "/").strip("./")
    return ""


def _row_star_key(row):
    for k in ("star_id", "star_name", "star", "object_id"):
        if k not in row or row[k] is None:
            continue
        v = row[k]
        try:
            fv = float(v)
            if math.isfinite(fv):
                return "star_%d" % int(fv)
        except (TypeError, ValueError):
            s = str(v).strip()
            if s:
                return s
    return "vega"


def _row_reason(row):
    for k in ("exclusion_reason", "exclusion", "reason", "note", "time_note"):
        v = row.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return None


def _classify_run(run, n_rows, span, stage_row, state_row, exposure_s):
    key = str(run).strip().strip("/")
    reg = None
    if key in RUN_REGISTRY:
        reg = dict(RUN_REGISTRY[key])
    else:
        for k, v in RUN_REGISTRY.items():
            if key.endswith(k):
                reg = dict(v)
                break
    if reg is None:
        toks = [t for t in key.split("/")[0].split("-") if t and t != "polaraligned"]
        state = "ON" if toks and toks[-1] == "on" else ("OFF" if toks and toks[-1] == "off" else "UNKNOWN")
        stage = "post" if "polaraligned" in key else "initial"
        reg = {"stage": stage, "state": state, "exposure_ms": None, "role": "unknown", "frames": None}
    if isinstance(state_row, str) and state_row in ("ON", "OFF"):
        reg["state"] = state_row
    if isinstance(stage_row, str) and stage_row in ("initial", "post"):
        reg["stage"] = stage_row
    ex = _as_float(exposure_s)
    if np.isfinite(ex) and ex > 0:
        reg["exposure_ms"] = float(ex * 1000.0)
    reg["is_long"] = (reg.get("role") == LONG_ROLE) or bool(span > 120.0)
    reg["run"] = run
    return reg


def _parse_run(run, entries):
    n = len(entries)
    row_idx = np.empty(n, dtype=int)
    time = np.full(n, np.nan)
    x = np.full(n, np.nan)
    y = np.full(n, np.nan)
    err = np.full(n, np.nan)
    usable = np.zeros(n, dtype=bool)
    usable_time = np.ones(n, dtype=bool)
    have_usable_time = False
    paths = []
    reasons = []
    star_raw = []
    stage_row = state_row = None
    exposure_row = np.nan
    for i, (ri, row) in enumerate(entries):
        row_idx[i] = int(ri)
        time[i] = _as_float(row.get("time"))
        x[i] = _as_float(row.get("x"))
        y[i] = _as_float(row.get("y"))
        err[i] = _as_float(row.get("error"))
        usable[i] = bool(row.get("usable", False))
        if "usable_time" in row:
            have_usable_time = True
        usable_time[i] = bool(row.get("usable_time", True))
        paths.append(str(row.get("path", "")))
        reasons.append(_row_reason(row))
        star_raw.append(_row_star_key(row))
        if stage_row is None:
            stage_row = row.get("stage")
        if state_row is None:
            state_row = row.get("state")
        if not np.isfinite(exposure_row):
            exposure_row = _as_float(row.get("exposure"))
    codes, star_of = np.unique(np.asarray(star_raw, dtype=object), return_inverse=True)
    counts = np.bincount(star_of)
    pref = [i for i, c in enumerate(codes) if ("vega" in str(c).lower()) or ("target" in str(c).lower())]
    primary_code = int(pref[0]) if pref else int(np.argmax(counts))
    finite_t = np.isfinite(time)
    order = np.argsort(np.where(finite_t, time, np.inf), kind="stable")
    take = lambda a: a[order]
    row_idx, time, x, y, err = take(row_idx), take(time), take(x), take(y), take(err)
    usable, usable_time = take(usable), take(usable_time)
    star_of = take(star_of)
    paths = [paths[i] for i in order]
    reasons = [reasons[i] for i in order]
    ok0 = usable & finite_t & np.isfinite(x) & np.isfinite(y)
    fallback_flags = []
    if int(ok0.sum()) >= 2:
        idx = np.where(ok0)[0]
        i0, j0 = int(idx[0]), int(idx[1])
        if time[j0] - time[i0] > 2.0 and usable_time[i0] and bool(np.all(ok0[i0:j0])):
            # No unusable measurement between the first two measurable frames:
            # this is a genuine leading timestamp gap (the known 4.468 s anomaly),
            # not a run of failed centroids.
            usable_time[i0] = False
            if not reasons[i0]:
                reasons[i0] = ("first-frame DATE-OBS precedes the next measurable frame by >2 s; "
                               "ambiguous timing (stats fallback)")
            fallback_flags.append(i0)
    span_all = float(np.nanmax(time) - np.nanmin(time)) if finite_t.any() else 0.0
    meta = _classify_run(run, n, span_all, stage_row, state_row, exposure_row)
    methods = {}
    for name, kx, ky in METHOD_COLUMNS:
        if not any((kx in row) or (ky in row) for _, row in entries):
            continue
        mx = np.full(n, np.nan)
        my = np.full(n, np.nan)
        for i, (_, row) in enumerate(entries):
            mx[i] = _as_float(row.get(kx))
            my[i] = _as_float(row.get(ky))
        methods[name] = (take(mx), take(my))
    return {
        "run": run, "meta": meta, "n": n,
        "row_idx": row_idx, "time": time, "x": x, "y": y, "error": err,
        "usable": usable, "usable_time": usable_time,
        "paths": paths, "reasons": reasons,
        "star_codes": [str(c) for c in codes], "star_of": star_of,
        "primary_code": primary_code, "primary_star": str(codes[primary_code]),
        "methods": methods, "have_usable_time": have_usable_time,
        "fallback_flags": fallback_flags,
        "pos_by_row": {int(ri): i for i, ri in enumerate(row_idx)},
    }


def _sel_time(pr, t0, t1):
    t = pr["time"]
    m = ((t >= t0) & (t <= t1) & pr["usable"] & pr["usable_time"] &
         np.isfinite(t) & np.isfinite(pr["x"]) & np.isfinite(pr["y"]))
    return np.where(m)[0]


def _accepted_sel(pr):
    return _sel_time(pr, -np.inf, np.inf)


def _excluded_rows(pr, accepted, t0, t1):
    out = []
    for i in range(pr["time"].size):
        if pr["star_of"][i] != pr["primary_code"]:
            continue
        t = pr["time"][i]
        if not (np.isfinite(t) and t0 <= t <= t1):
            continue
        if int(pr["row_idx"][i]) in accepted:
            continue
        if not (np.isfinite(pr["x"][i]) and np.isfinite(pr["y"][i])):
            continue
        if not pr["usable"][i]:
            reason = pr["reasons"][i] or "measurement flagged unusable"
        elif not pr["usable_time"][i]:
            reason = pr["reasons"][i] or "timestamp flagged unusable by manifest (usable_time)"
        else:
            reason = pr["reasons"][i] or "excluded"
        out.append({"index": int(pr["row_idx"][i]), "path": pr["paths"][i],
                    "time": float(t), "reason": reason})
    return out


# --------------------------------------------------------------------------
# Method sensitivity, windows, per-unit builder
# --------------------------------------------------------------------------
def _method_sensitivity(pr, acc, base_vx, base_vy, step_times=None, t_mid=None):
    out = {"primary_method": "aperture30", "methods": {},
           "step_adjusted": bool(step_times),
           "note": "Centroid-method variants are systematics, not independent noise; method fits "
                   "are not bootstrapped. Each method is compared with the primary x/y series on "
                   "the EXACT same finite rows (matched_primary_*), because sparse methods (for "
                   "example Moffat on clipped frames plus frame token % 10) sample a different "
                   "cadence; the paired delta controls for that sampling difference. "
                   "systematic_adjusted_* = full primary + paired delta is the controlled value "
                   "for method-shift checks; raw method slope/n are preserved."}
    t = pr["time"][acc]
    sig = _sigma_eff(pr["error"][acc])
    base_speed = float(math.hypot(base_vx, base_vy))

    def _series_fit(tt, xs_m, ys_m, sg_m):
        ref = 0.5 * (tt[0] + tt[-1]) if t_mid is None else float(t_mid)
        tc = tt - ref
        if step_times:
            ind = [(tc >= (x - ref)).astype(float) for x in step_times]
            fx = _huber_design(tc, xs_m, sg_m, ind)
            fy = _huber_design(tc, ys_m, sg_m, ind)
            if fx is None or fy is None:
                return None
            return {"vx": float(fx["params"][1]), "vy": float(fy["params"][1]),
                    "rx": fx["res"], "ry": fy["res"]}
        fr = _huber_shared(tc, xs_m, ys_m, sg_m)
        if not fr.get("ok"):
            return None
        return {"vx": float(fr["ux"]), "vy": float(fr["uy"]),
                "rx": xs_m - (fr["params"][0] + fr["params"][2] * tc),
                "ry": ys_m - (fr["params"][1] + fr["params"][3] * tc)}

    for name, _, _ in METHOD_COLUMNS:
        cols = pr["methods"].get(name)
        if cols is None:
            continue
        xs = cols[0][acc]
        ys = cols[1][acc]
        m = np.isfinite(xs) & np.isfinite(ys)
        entry = {"n": int(m.sum())}
        if int(m.sum()) < 30:
            entry["status"] = "insufficient"
        elif float(t[m][-1] - t[m][0]) < 5.0:
            entry["status"] = "span-too-short"
        else:
            tt = t[m]
            matched_sel = np.asarray(acc, dtype=int)[m]
            raw = _series_fit(tt, xs[m], ys[m], sig[m])
            match = _series_fit(tt, pr["x"][matched_sel], pr["y"][matched_sel], sig[m])
            if raw is None or match is None:
                entry["status"] = "fit-failed"
            else:
                raw_speed = float(math.hypot(raw["vx"], raw["vy"]))
                match_speed = float(math.hypot(match["vx"], match["vy"]))
                paired_vx = float(raw["vx"] - match["vx"])
                paired_vy = float(raw["vy"] - match["vy"])
                adj_vx = float(base_vx + paired_vx)
                adj_vy = float(base_vy + paired_vy)
                raw_rms = float(np.sqrt(np.mean(raw["rx"] ** 2 + raw["ry"] ** 2)))
                match_rms = float(np.sqrt(np.mean(match["rx"] ** 2 + match["ry"] ** 2)))
                entry.update(
                    status="ok",
                    vx=raw["vx"], vy=raw["vy"], speed=raw_speed,
                    matched_primary_vx=match["vx"], matched_primary_vy=match["vy"],
                    matched_primary_speed=match_speed,
                    paired_delta_vx=paired_vx, paired_delta_vy=paired_vy,
                    paired_delta_speed=float(raw_speed - match_speed),
                    systematic_adjusted_vx=adj_vx, systematic_adjusted_vy=adj_vy,
                    systematic_adjusted_speed=float(math.hypot(adj_vx, adj_vy)),
                    dvx=float(raw["vx"] - base_vx), dvy=float(raw["vy"] - base_vy),
                    dspeed=float(raw_speed - base_speed),
                    raw_dvx=float(raw["vx"] - base_vx), raw_dvy=float(raw["vy"] - base_vy),
                    raw_dspeed=float(raw_speed - base_speed),
                    sigma_x_robust=_mad(raw["rx"]), sigma_y_robust=_mad(raw["ry"]),
                    radial_rms=raw_rms,
                    matched_primary_radial_rms=match_rms,
                    paired_delta_radial_rms=float(raw_rms - match_rms),
                )
        out["methods"][name] = entry
    speeds = [e["speed"] for e in out["methods"].values() if isinstance(e.get("speed"), float)]
    if speeds:
        out.update(speed_min_px_per_s=float(min(speeds)),
                   speed_max_px_per_s=float(max(speeds)),
                   speed_spread_px_per_s=float(max(speeds) - min(speeds)))
    adjusted = [e["systematic_adjusted_speed"] for e in out["methods"].values()
                if isinstance(e.get("systematic_adjusted_speed"), float)]
    if adjusted:
        out.update(adjusted_speed_min_px_per_s=float(min(adjusted)),
                   adjusted_speed_max_px_per_s=float(max(adjusted)),
                   adjusted_speed_spread_px_per_s=float(max(adjusted) - min(adjusted)))
    g1 = out["methods"].get("green1")
    g2 = out["methods"].get("green2")
    if g1 and g2 and "speed" in g1 and "speed" in g2:
        out["bayer_green1_minus_green2"] = {
            "dvx": float(g1["vx"] - g2["vx"]), "dvy": float(g1["vy"] - g2["vy"]),
            "dspeed": float(g1["speed"] - g2["speed"])}
        if "systematic_adjusted_vx" in g1 and "systematic_adjusted_vx" in g2:
            out["bayer_green1_minus_green2_adjusted"] = {
                "dvx": float(g1["systematic_adjusted_vx"] - g2["systematic_adjusted_vx"]),
                "dvy": float(g1["systematic_adjusted_vy"] - g2["systematic_adjusted_vy"]),
                "dspeed": float(g1["systematic_adjusted_speed"] - g2["systematic_adjusted_speed"])}
    return out


def _nonstationarity(windows):
    """Within-unit window dispersion/trend: measured nonstationarity only, no cause assigned."""
    ok = [w for w in windows if w.get("status") == "ok" and isinstance(w.get("speed"), float)]
    if len(ok) < 3:
        return {"n_windows": len(ok), "status": "insufficient",
                "note": "fewer than three comparable windows"}
    times = np.array([0.5 * (w["t0"] + w["t1"]) for w in ok], float)
    speeds = np.array([w["speed"] for w in ok], float)
    rms = np.array([w["radial_rms"] for w in ok], float)
    tc = times - times.mean()
    A = np.column_stack([np.ones_like(tc), tc])
    coef, *_ = np.linalg.lstsq(A, speeds, rcond=None)
    resid = speeds - A @ coef
    dof = max(1, len(ok) - 2)
    s2 = float(np.sum(resid ** 2) / dof)
    denom = float(np.sum(tc ** 2))
    se = math.sqrt(s2 / denom) if denom > 0 else float("nan")
    return {
        "n_windows": len(ok),
        "window_speed_median_px_per_s": float(np.median(speeds)),
        "window_speed_min_px_per_s": float(np.min(speeds)),
        "window_speed_max_px_per_s": float(np.max(speeds)),
        "window_speed_robust_sigma_px_per_s": _mad(speeds),
        "window_radial_rms_median_px": float(np.median(rms)),
        "speed_trend_px_per_s_per_s": float(coef[1]),
        "speed_trend_sigma": float(se) if np.isfinite(se) else None,
        "speed_trend_abs_over_sigma": (float(abs(coef[1]) / se) if np.isfinite(se) and se > 0 else None),
        "note": "Within-travel-position window dispersion/trend. A nonzero trend is measured "
                "image-plane nonstationarity only; it is not attributed to travel position, slip, "
                "wind, geometry or alignment.",
    }


def _windows(t, x, y, sig):
    out = []
    if t.size < 2:
        return out
    t0 = float(t[0])
    tN = float(t[-1])
    while t0 < tN:
        t1 = t0 + WINDOW_S
        m = (t >= t0) & (t < t1)
        w = {"t0": float(t0), "t1": float(min(t1, tN)), "n": int(m.sum())}
        if int(m.sum()) >= 2:
            w["span_s"] = float(t[m][-1] - t[m][0])
        else:
            w["span_s"] = 0.0
        if int(m.sum()) >= WINDOW_MIN_N and w["span_s"] >= WINDOW_MIN_SPAN_S:
            tc = t[m] - t[m].mean()
            fr = _huber_shared(tc, x[m], y[m], sig[m], max_iter=30)
            if fr.get("ok"):
                rx = x[m] - (fr["params"][0] + fr["params"][2] * tc)
                ry = y[m] - (fr["params"][1] + fr["params"][3] * tc)
                w.update(status="ok", comparable=True, vx=float(fr["ux"]), vy=float(fr["uy"]),
                         speed=float(math.hypot(fr["ux"], fr["uy"])),
                         radial_rms=float(np.sqrt(np.mean(rx ** 2 + ry ** 2))))
            else:
                w.update(status="fit-failed", comparable=False)
        else:
            disp = ([float(x[m][-1] - x[m][0]), float(y[m][-1] - y[m][0])] if int(m.sum()) >= 2 else None)
            w.update(status="short", comparable=False, displacement=disp,
                     note="remainder shorter than 10 s: displacement only, not compared")
        out.append(w)
        t0 = t1
    return out


def _common_motion(pr, x, y, star, tc, fr, mid):
    codes = np.unique(star)
    if codes.size < 2:
        return {"available": False, "reason": "single measured star; common motion is the star's own motion"}
    pm = star == pr["primary_code"]
    rx, ry = _model_residuals(x, y, star, tc, fr)
    tp = tc[pm]
    others_x, others_y = [], []
    for c in codes:
        m = star == c
        if int(m.sum()) < 10:
            continue
        tcm = tc[m]
        o = np.argsort(tcm)
        tcm = tcm[o]
        valid = (tp >= tcm[0]) & (tp <= tcm[-1])
        if int(valid.sum()) < 5:
            continue
        arr_x = np.full(tp.size, np.nan)
        arr_y = np.full(tp.size, np.nan)
        arr_x[valid] = np.interp(tp[valid], tcm, rx[m][o])
        arr_y[valid] = np.interp(tp[valid], tcm, ry[m][o])
        others_x.append(arr_x)
        others_y.append(arr_y)
    if not others_x:
        return {"available": False, "reason": "no overlapping second-star series"}
    stack_x = np.vstack(others_x)
    stack_y = np.vstack(others_y)
    com_x = np.nanmean(stack_x, axis=0)
    com_y = np.nanmean(stack_y, axis=0)
    common_rms = float(np.sqrt(np.nanmean(com_x ** 2 + com_y ** 2)))
    per_star = [float(np.sqrt(np.nanmean((ix - com_x) ** 2 + (iy - com_y) ** 2)))
                for ix, iy in zip(stack_x, stack_y)]
    return {"available": True, "common_rms_px": common_rms,
            "per_star_relative_rms_px_median": float(np.median(per_star)),
            "note": "Common component interpolated onto the primary star's times."}


def _quick_fit(pr, sel):
    if sel.size < 2:
        return None
    order = np.argsort(pr["time"][sel], kind="stable")
    sel = sel[order]
    t = pr["time"][sel]
    x = pr["x"][sel]
    y = pr["y"][sel]
    sig = _sigma_eff(pr["error"][sel])
    star = pr["star_of"][sel]
    tc = t - t.mean()
    fr = _fit_stars(tc, x, y, sig, star)
    if not fr.get("ok") or fr["model"] != "shared":
        return None
    return {"vx": float(fr["ux"]), "vy": float(fr["uy"]),
            "speed": float(math.hypot(fr["ux"], fr["uy"])),
            "n": int(sel.size), "span": float(t[-1] - t[0]),
            "midtime": float(0.5 * (t[0] + t[-1]))}


def _make_unit(pr, sel, unit_id, *, is_segment=False, seg_meta=None, plots_dir=None,
               n_boot=N_BOOT, seed=SEED, boot_dir=None):
    unit = {
        "id": unit_id, "run": pr["run"],
        "stage": pr["meta"]["stage"], "state": pr["meta"]["state"],
        "role": pr["meta"]["role"], "exposure_ms": pr["meta"]["exposure_ms"],
        "is_segment": bool(is_segment), "n_rows_run": int(pr["time"].size),
        "status": "insufficient",
    }
    notes = []
    sel = np.asarray(sel, dtype=int)
    sel = sel[np.isfinite(pr["time"][sel]) & np.isfinite(pr["x"][sel]) & np.isfinite(pr["y"][sel])]
    if sel.size:
        sel = sel[np.argsort(pr["time"][sel], kind="stable")]
    t = pr["time"][sel]
    x = pr["x"][sel]
    y = pr["y"][sel]
    sig = _sigma_eff(pr["error"][sel])
    star = pr["star_of"][sel]
    pm = star == pr["primary_code"]
    acc = sel[pm]  # positions into the parsed run arrays (global row positions)
    n_p = int(pm.sum())
    t_p = t[pm]
    span = float(t_p[-1] - t_p[0]) if n_p >= 2 else 0.0
    midtime = float(0.5 * (t_p[0] + t_p[-1])) if n_p else None
    unit.update({
        "span": span, "midtime": midtime, "n": n_p, "n_obs_fit": int(sel.size),
        "indices": [int(v) for v in pr["row_idx"][sel][pm]],
        "indices_all_stars": [int(v) for v in pr["row_idx"][sel]],
        "time_first": float(t_p[0]) if n_p else None,
        "time_last": float(t_p[-1]) if n_p else None,
        "primary_star": pr["primary_star"], "n_stars_fit": int(np.unique(star).size),
    })
    if seg_meta is not None:
        unit["segment"] = {"t0": seg_meta.get("t0"), "t1": seg_meta.get("t1")}
    accepted_rows = set(int(v) for v in pr["row_idx"][sel][pm])
    t_lo = float(seg_meta["t0"]) if seg_meta else -np.inf
    t_hi = float(seg_meta["t1"]) if seg_meta else np.inf
    unit["excluded"] = _excluded_rows(pr, accepted_rows, t_lo, t_hi)
    plot_file = None
    plot_error = None
    if n_p < 2 or span <= 0:
        unit["status"] = "insufficient"
        unit["note"] = "fewer than two measurable primary-star positions"
        unit["displacement"] = [0.0, 0.0] if n_p == 1 else None
        if n_p == 1 and plots_dir is not None:
            plot_file, plot_error = _plot_unit(pr, unit, acc, [], plots_dir)
        if plot_file:
            unit["plot"] = plot_file
        if plot_error:
            notes.append(plot_error)
        if notes:
            unit["notes"] = notes
        return unit, None

    if is_segment and (span < MIN_SEG_SPAN_S or n_p < MIN_SEG_N):
        px = pr["x"][sel][pm]
        py = pr["y"][sel][pm]
        dx = float(px[-1] - px[0])
        dy = float(py[-1] - py[0])
        unit.update(status="displacement-only",
                    displacement=[dx, dy],
                    displacement_px=float(math.hypot(dx, dy)),
                    note="segment too short for a fit (needs >=10 s and >=30 positions); displacement only")
        if plots_dir is not None:
            plot_file, plot_error = _plot_unit(pr, unit, acc, [], plots_dir)
            if plot_file:
                unit["plot"] = plot_file
            if plot_error:
                notes.append(plot_error)
        if notes:
            unit["notes"] = notes
        return unit, None

    tc = t - midtime
    fr = _fit_stars(tc, x, y, sig, star)
    if not fr.get("ok"):
        unit.update(status="fit-failed", note=fr.get("reason", "Huber regression failed"))
        return unit, None

    if fr["model"] != "shared":
        stats = _residual_stats(*_model_residuals(x[pm], y[pm], star[pm], tc[pm], fr))
        unit.update(status="per-star-velocity", **stats,
                    per_star_velocities=[fr["per_star"].get(int(c)) for c in np.unique(star)],
                    agreement=fr["agreement"],
                    note="individual-star slopes disagree; no single translation velocity is reported")
        return unit, None

    S = fr["S"]
    p = fr["params"]
    vx = float(fr["ux"])
    vy = float(fr["uy"])
    speed = float(math.hypot(vx, vy))
    unit["status"] = "ok"
    rx, ry = _model_residuals(x, y, star, tc, fr)
    rxp, ryp = rx[pm], ry[pm]
    stats = _residual_stats(rxp, ryp)
    unit["residuals_common"] = _common_motion(pr, x, y, star, tc, fr, midtime)

    # Residual jumps outside any manual-move mask (segments already exclude it).
    jumps = _detect_jumps(t_p, rxp, ryp, pr["row_idx"][sel][pm], [pr["paths"][i] for i in sel[pm]])
    unit["jumps"] = jumps
    step_fit = None
    if jumps.get("confirmed_count"):
        if S == 1:
            step_fit = _step_fit(tc[pm], midtime, x[pm], y[pm], sig[pm], jumps["events"], vx, vy)
        else:
            notes.append("confirmed non-manual steps present but the step-adjusted estimator is "
                         "implemented for a single measured star; the exported rate is the shared "
                         "straight fit and the step fit is unavailable")
    if step_fit is not None:
        straight = {"vx": float(vx), "vy": float(vy), "speed": float(math.hypot(vx, vy))}
        vx = float(step_fit["vx"])
        vy = float(step_fit["vy"])
        speed = float(math.hypot(vx, vy))
        rxp = step_fit["rx"]
        ryp = step_fit["ry"]
        stats = _residual_stats(rxp, ryp)
        unit["estimator"] = "slope+intercept-steps (persistent non-manual jumps resolved)"
        unit["fit"] = {"estimator": "step-adjusted", "vx": vx, "vy": vy,
                       "ax": float(step_fit["ax"]), "ay": float(step_fit["ay"]), "t_ref": midtime,
                       "steps_x": [{"time": s["time"], "cx": s["cx"]} for s in step_fit["steps"]],
                       "steps_y": [{"time": s["time"], "cy": s["cy"]} for s in step_fit["steps"]],
                       "straight": straight,
                       "sigma_x_robust": stats["sigma_x_robust"],
                       "sigma_y_robust": stats["sigma_y_robust"]}
        unit["straight_sensitivity"] = dict(
            straight, note="All-frame straight-line slope (sensitivity only; it does not model "
                           "the resolved persistent jumps).")
    else:
        unit["estimator"] = "straight robust line"
        unit["fit"] = {"estimator": "straight", "vx": vx, "vy": vy,
                       "ax": float(p[pr["primary_code"]]), "ay": float(p[S + pr["primary_code"]]),
                       "t_ref": midtime, "straight": None,
                       "sigma_x_robust": stats["sigma_x_robust"],
                       "sigma_y_robust": stats["sigma_y_robust"]}
        unit["straight_sensitivity"] = None
    unit.update(vx=vx, vy=vy, speed=speed, **stats)
    unit["step_fit"] = ({k: v for k, v in step_fit.items() if k not in ("rx", "ry")}
                        if step_fit is not None else None)

    spectra, efold = _spectra(t_p, rxp, ryp)
    unit["acf"] = spectra["acf"]
    unit["lomb_scargle"] = spectra["lomb_scargle"]

    draws_entry = None
    boot_ok = bool(t.size >= 8 and np.isfinite(span) and span > 0)
    if boot_ok:
        draws_entry, bmeta = _bootstrap_unit(tc, x, y, sig, star, fr["fit"], efold,
                                             step=step_fit, n_boot=n_boot, seed=_unit_seed(unit_id))
        cis = {}
        for tag, name in (("", "base"), ("_half", "half"), ("_double", "double")):
            cis[name] = {k: _ci(draws_entry[k + tag]) for k in ("vx", "vy", "speed", "radial_rms")}
        env = {k: _envelope([cis[t][k] for t in ("base", "half", "double")]) for k in ("vx", "vy", "speed", "radial_rms")}
        if step_fit is not None:
            svx = float(step_fit["sigma_vx"])
            svy = float(step_fit["sigma_vy"])
        else:
            svx, svy = _slope_sigmas(fr["fit"], sig)
        ci_status = "weak" if bmeta["weak"] else "ok"
        base = cis["base"]
        fallback = False
        for key, val, sdev in (("vx", vx, svx), ("vy", vy, svy),
                               ("speed", speed, float(math.hypot(vx * svx, vy * svy) / max(speed, 1e-12)))):
            if base.get(key) is None:
                base[key] = [float(val - 1.96 * sdev), float(val + 1.96 * sdev)] if np.isfinite(sdev) else [float(val), float(val)]
                fallback = True
        if base.get("radial_rms") is None:
            base["radial_rms"] = [stats["radial_rms"], stats["radial_rms"]]
            fallback = True
        for key in ("vx", "vy", "speed", "radial_rms"):
            if env.get(key) is None:
                env[key] = base[key]
        if fallback:
            ci_status = "asymptotic-fallback" if ci_status == "ok" else ci_status
        unit.update(ci_vx=base["vx"], ci_vy=base["vy"], ci_speed=base["speed"],
                    ci_radial_rms=base["radial_rms"],
                    ci_env_vx=env["vx"], ci_env_vy=env["vy"],
                    ci_env_speed=env["speed"], ci_env_radial_rms=env["radial_rms"],
                    ci_block={"base": cis["base"], "half": cis["half"], "double": cis["double"]},
                    ci_status=ci_status, bootstrap=bmeta)
        if boot_dir is not None:
            unit["bootstrap_file"] = _save_draws(
                boot_dir, unit_id, draws_entry, bmeta,
                t_p - t_p[0], rxp, ryp, pr["row_idx"][sel][pm])
    else:
        unit["ci_status"] = "unavailable"
        unit["note"] = "too few observations for a bootstrap interval"
        for key in ("ci_vx", "ci_vy", "ci_speed", "ci_radial_rms",
                    "ci_env_vx", "ci_env_vy", "ci_env_speed", "ci_env_radial_rms"):
            unit[key] = None

    if boot_ok:
        unit["method_sensitivity"] = _method_sensitivity(
            pr, acc, vx, vy,
            step_times=([s["time"] for s in step_fit["steps"]] if step_fit is not None else None),
            t_mid=midtime)
    else:
        for key in ("vx", "vy", "speed"):
            unit.pop(key, None)
        unit["status"] = "insufficient"
        unit["note"] = "too few observations; velocity withheld (no bootstrap interval)"
    if is_segment:
        unit["windows"] = _windows(t_p, pr["x"][sel][pm], pr["y"][sel][pm], sig[pm])
        unit["nonstationarity"] = _nonstationarity(unit["windows"])
    if notes:
        unit["notes"] = notes
    if plots_dir is not None:
        excl_pos = np.array([pr["pos_by_row"][e["index"]] for e in unit["excluded"]
                             if e["index"] in pr["pos_by_row"]], dtype=int)
        plot_file, plot_error = _plot_unit(pr, unit, acc, excl_pos, plots_dir)
        if plot_file:
            unit["plot"] = plot_file
        if plot_error:
            unit.setdefault("notes", []).append(plot_error)
    return unit, draws_entry


# --------------------------------------------------------------------------
# Plots
# --------------------------------------------------------------------------
def _plot_unit(pr, unit, acc, excl_pos, plots_dir):
    plt = _pyplot()
    if plt is None:
        return None, "matplotlib unavailable; trajectory plot not written"
    t0 = unit["time_first"]
    excl_pos = np.asarray(excl_pos, dtype=int)
    ta = pr["time"][acc] - t0
    xa = pr["x"][acc]
    ya = pr["y"][acc]
    fit = unit.get("fit")
    fig, axs = plt.subplots(2, 2, figsize=(11.5, 7.0))
    for ax, val, name, key in ((axs[0, 0], xa, "X", "x"), (axs[0, 1], ya, "Y", "y")):
        ax.plot(ta, val, "o", ms=2, color="tab:blue")
        if fit:
            lo = float(np.min(ta))
            hi = float(np.max(ta))
            tt = np.array([lo, hi])
            xl, yl = _fit_predict(fit, tt + t0)
            ax.plot(tt, xl if key == "x" else yl, "-", color="k", lw=1.2, label="robust fit")
            ax.legend(fontsize=7, loc="best")
        if excl_pos.size:
            ax.plot(pr["time"][excl_pos] - t0, pr[key][excl_pos], "x", color="red", ms=5,
                    mew=1.2, label="excluded")
        ax.set_ylabel(f"{name} native px")
        ax.set_xlabel("elapsed s")
        ax.grid(alpha=0.25, lw=0.4)
    if fit:
        px_all, py_all = _fit_predict(fit, pr["time"][acc])
        rx = xa - px_all
        ry = ya - py_all
        for ax, res, sd, name in ((axs[1, 0], rx, fit.get("sigma_x_robust"), "X"),
                                  (axs[1, 1], ry, fit.get("sigma_y_robust"), "Y")):
            ax.plot(ta, res, "o", ms=2, color="tab:orange")
            if sd:
                ax.axhline(0, color="k", lw=0.6)
                ax.axhline(sd, color="k", lw=0.5, ls="--")
                ax.axhline(-sd, color="k", lw=0.5, ls="--")
            ax.set_ylabel(f"{name} residual px")
            ax.set_xlabel("elapsed s")
            ax.grid(alpha=0.25, lw=0.4)
    else:
        for ax in (axs[1, 0], axs[1, 1]):
            ax.text(0.5, 0.5, "no velocity fit (displacement-only / insufficient)",
                    ha="center", va="center", transform=ax.transAxes, fontsize=9)
            ax.set_axis_off()
    bits = [f"n={unit['n']}  span={unit['span']:.2f} s"]
    if fit:
        bits.append(f"vx={fit['vx']:.4f}  vy={fit['vy']:.4f} px/s")
        if unit.get("ci_speed"):
            sp = math.hypot(fit["vx"], fit["vy"])
            bits.append(f"|v|={sp:.4f} [{unit['ci_speed'][0]:.4f}, {unit['ci_speed'][1]:.4f}] px/s")
        if unit.get("radial_rms") is not None:
            bits.append(f"radial RMS={unit['radial_rms']:.3f} px")
        if unit.get("ci_status"):
            bits.append(f"ci:{unit['ci_status']}")
        if fit.get("estimator") == "step-adjusted":
            bits.append("estimator: slope+steps (straight slope = sensitivity)")
    if unit.get("excluded"):
        bits.append(f"excluded rows: {len(unit['excluded'])}")
    fig.suptitle(unit["id"] + "\n" + "\n".join(bits), fontsize=10)
    fig.tight_layout(rect=(0, 0, 1, 0.94))
    path = plots_dir / (_san(unit["id"]) + "-positions-residuals.png")
    try:
        fig.savefig(path, dpi=110, bbox_inches="tight")
    except Exception as exc:  # pragma: no cover
        plt.close(fig)
        return None, f"plot failed: {exc}"
    plt.close(fig)
    return "plots/" + path.name, None


def _seg_fits_for_plot(units):
    out = []
    for u in units:
        if u.get("is_segment") and u.get("fit"):
            out.append({"id": u["id"], "fit": u["fit"], "n": u["n"],
                        "time_first": u["time_first"], "time_last": u["time_last"]})
    return out


def _plot_long_full(pr, long_move, seg_units, plots_dir):
    plt = _pyplot()
    if plt is None:
        return None, "matplotlib unavailable; full long-run trajectory not written"
    pm = pr["star_of"] == pr["primary_code"]
    finite = np.isfinite(pr["x"]) & np.isfinite(pr["y"])
    allp = np.where(pm & finite)[0]
    allp = allp[np.argsort(pr["time"][allp], kind="stable")]
    if allp.size < 4:
        return None, "fewer than four plottable positions in the long run"
    t0 = float(pr["time"][allp][0])
    tt = pr["time"][allp] - t0
    xx = pr["x"][allp]
    yy = pr["y"][allp]
    inc = pr["usable"][allp] & pr["usable_time"][allp]
    fig, axs = plt.subplots(3, 1, figsize=(12.5, 9.5), sharex=True)
    for ax, val, name in ((axs[0], xx, "X"), (axs[1], yy, "Y")):
        ax.plot(tt[~inc], val[~inc], "x", color="red", ms=4, label="flagged/unusable")
        ax.plot(tt[inc], val[inc], "o", ms=1.5, color="tab:blue", label="accepted position")
        for su in _seg_fits_for_plot(seg_units):
            f = su["fit"]
            xs = np.linspace(su["time_first"] - t0, su["time_last"] - t0, 256)
            xl, yl = _fit_predict(f, xs + t0)
            ax.plot(xs, xl if name == "X" else yl, "-", color="k", lw=1.0)
        ax.set_ylabel(f"{name} native px")
        ax.grid(alpha=0.25, lw=0.4)
    step = np.hypot(np.diff(xx), np.diff(yy))
    tmid = 0.5 * (tt[:-1] + tt[1:])
    axs[2].plot(tmid, np.maximum(step, 1e-6), ".", ms=2, color="tab:green")
    axs[2].set_yscale("log")
    axs[2].set_ylabel("inter-frame step px")
    axs[2].set_xlabel("elapsed s from first usable long-run frame")
    axs[2].grid(alpha=0.25, lw=0.4)
    episodes = long_move.get("episodes") or []
    colors = ("tab:red", "tab:purple", "tab:brown", "tab:pink")
    if episodes:
        for i, ep in enumerate(episodes):
            col = colors[i % len(colors)]
            a = float(ep["move_start"]) - t0
            b = float(ep["settle_end"]) - t0
            for ax in axs:
                ax.axvspan(a, b, color=col, alpha=0.16, lw=0)
                ax.axvline(a, color=col, lw=1.0)
                ax.axvline(b, color=col, lw=1.0)
            tag = ep.get("label") or f"pointing episode {i + 1}"
            cls = str(ep.get("classification", ""))
            cause = "cause unknown" if "unknown" in cls.lower() else cls
            axs[0].text(a, 0.96 - 0.08 * i, f" {tag}: {cause}"[:80], color=col, fontsize=8,
                        va="top", transform=axs[0].get_xaxis_transform())
    else:
        ms, me = long_move.get("move_start"), long_move.get("move_end")
        if ms is not None:
            for ax in axs:
                ax.axvline(ms - t0, color="tab:red", lw=1.0, ls="--")
                if me is not None:
                    ax.axvline(me - t0, color="tab:red", lw=1.0, ls="--")
            axs[0].text(ms - t0, 0.96, " candidate episode (settling not separated)",
                        color="tab:red", fontsize=8, va="top", transform=axs[0].get_xaxis_transform())
    axs[0].legend(fontsize=7, loc="best")
    status = long_move.get("status", "unknown")
    if episodes:
        eps_txt = "; ".join(
            f"ep{k + 1} {float(e['move_start']) - t0:.2f}..{float(e['settle_end']) - t0:.2f} s"
            for k, e in enumerate(episodes))
    else:
        ms, me = long_move.get("move_start"), long_move.get("move_end")
        eps_txt = ("move=" + ("None" if ms is None else f"{round(float(ms), 3)}..")
                   + ("None" if me is None else f"{round(float(me), 3)} s"))
    fig.suptitle(f"{pr['run']} full trajectory ({status}; {eps_txt}; "
                 f"{int(long_move.get('episode_count', 0))} pointing episode(s))", fontsize=10)
    fig.tight_layout(rect=(0, 0, 1, 0.96))
    path = plots_dir / (_san(pr["run"]) + "-full-trajectory.png")
    try:
        fig.savefig(path, dpi=110, bbox_inches="tight")
    except Exception as exc:  # pragma: no cover
        plt.close(fig)
        return None, f"plot failed: {exc}"
    plt.close(fig)
    return "plots/" + path.name, None


def _plot_long_detail(pr, long_move, plots_dir, episode=0):
    episodes = long_move.get("episodes") or []
    if episodes:
        if episode >= len(episodes):
            return None, None
        ep = episodes[episode]
    else:
        ms0 = long_move.get("move_start")
        if ms0 is None:
            return None, None
        ep = {"index": 1, "label": "candidate episode", "classification": "settling not separated",
              "move_start": ms0, "move_end": long_move.get("move_end"),
              "settle_end": long_move.get("settle_end")}
    ms = float(ep["move_start"])
    me = float(ep["move_end"]) if ep.get("move_end") is not None else ms
    se = float(ep["settle_end"]) if ep.get("settle_end") is not None else None
    lo, hi = ms - 30.0, me + 30.0
    if se is not None:
        hi = max(hi, se + 30.0)
    plt = _pyplot()
    if plt is None:
        return None, "matplotlib unavailable; episode-detail plot not written"
    pm = pr["star_of"] == pr["primary_code"]
    m = pm & np.isfinite(pr["x"]) & np.isfinite(pr["y"]) & (pr["time"] >= lo) & (pr["time"] <= hi)
    idx = np.where(m)[0]
    idx = idx[np.argsort(pr["time"][idx], kind="stable")]
    if idx.size < 4:
        return None, None
    tt = pr["time"][idx]
    xx = pr["x"][idx]
    yy = pr["y"][idx]
    inc = pr["usable"][idx] & pr["usable_time"][idx]
    col = ("tab:red", "tab:purple", "tab:brown", "tab:pink")[(int(ep.get("index", episode + 1)) - 1) % 4]
    fig, axs = plt.subplots(2, 1, figsize=(11.5, 6.0), sharex=True)
    for ax, val, name in ((axs[0], xx, "X"), (axs[1], yy, "Y")):
        ax.plot(tt[~inc], val[~inc], "x", color="red", ms=5)
        ax.plot(tt[inc], val[inc], "o-", ms=3, lw=0.6, color="tab:blue")
        if se is not None:
            ax.axvspan(ms, se, color=col, alpha=0.16, lw=0)
        ax.axvline(ms, color=col, lw=1.0)
        ax.axvline(me, color=col, lw=1.0, ls="--")
        if se is not None:
            ax.axvline(se, color=col, lw=1.0)
        ax.set_ylabel(f"{name} native px")
        ax.grid(alpha=0.25, lw=0.4)
    tag = ep.get("label") or f"pointing episode {ep.get('index', 1)}"
    cls = str(ep.get("classification", ""))
    cause = "cause unknown" if "unknown" in cls.lower() else cls
    axs[0].set_title(f"{pr['run']} {tag} detail (move {round(ms, 3)}..{round(me, 3)} s; "
                     f"settle end {'None' if se is None else round(se, 3)} s; {cause})")
    axs[1].set_xlabel("Unix UTC mid-exposure time s")
    fig.tight_layout()
    path = plots_dir / (_san(pr["run"]) + f"-move-detail-{int(ep.get('index', episode + 1))}.png")
    try:
        fig.savefig(path, dpi=110, bbox_inches="tight")
    except Exception as exc:  # pragma: no cover
        plt.close(fig)
        return None, f"plot failed: {exc}"
    plt.close(fig)
    return "plots/" + path.name, None


# --------------------------------------------------------------------------
# Timing audit and before/after comparison
# --------------------------------------------------------------------------
def _timing_audit(parsed):
    flagged = []
    for run, pr in parsed.items():
        for i in range(pr["time"].size):
            if pr["usable_time"][i]:
                continue
            src = "fallback" if i in set(pr["fallback_flags"]) else ("usable_time" if pr["have_usable_time"] else "fallback")
            flagged.append({
                "run": run, "index": int(pr["row_idx"][i]), "path": pr["paths"][i],
                "time": float(pr["time"][i]) if np.isfinite(pr["time"][i]) else None,
                "measurable": bool(pr["usable"][i] and np.isfinite(pr["x"][i]) and np.isfinite(pr["y"][i])),
                "source": src, "reason": pr["reasons"][i] or "timestamp flagged unusable",
            })
    out = {"flagged": flagged, "sensitivity": {},
           "notes": ["Primary fits exclude timing-flagged frames via row usable_time. "
                     "A labelled sensitivity fit re-includes flagged frames at their original "
                     "header times; no timestamp is reconstructed from an assumed rate.",
                     "Ordinary cadence gaps are retained; a gap is not a bad timestamp."]}
    return out


def _unit_metrics(pr, sel):
    if sel.size < 2:
        return None
    order = np.argsort(pr["time"][sel], kind="stable")
    sel = sel[order]
    t = pr["time"][sel]
    x = pr["x"][sel]
    y = pr["y"][sel]
    sig = _sigma_eff(pr["error"][sel])
    star = pr["star_of"][sel]
    tc = t - t.mean()
    fr = _fit_stars(tc, x, y, sig, star)
    if not fr.get("ok") or fr["model"] != "shared":
        return {"status": "not-estimable", "n": int(sel.size)}
    return {"vx": float(fr["ux"]), "vy": float(fr["uy"]),
            "speed": float(math.hypot(fr["ux"], fr["uy"])),
            "n": int(sel.size), "span": float(t[-1] - t[0]),
            "status": "ok"}


def _before_after(units, draws_by_id):
    by_id = {u["id"]: u for u in units}
    init_ids = [u["id"] for u in units if u.get("role") == INITIAL_ON_1MS_ROLE and "vx" in u and not u.get("is_segment")]
    post_ids = [u["id"] for u in units if u.get("role") == POST_ON_1MS_ROLE and "vx" in u and not u.get("is_segment")]
    init_ids.sort(key=lambda i: by_id[i]["time_first"] or 0.0)
    post_ids.sort(key=lambda i: by_id[i]["time_first"] or 0.0)
    out = {
        "primary": {"initial_runs": init_ids, "post_runs": post_ids,
                    "definition": "Equal-weight mean of the two initial 1 ms short ON runs "
                                  "minus the equal-weight mean of the two post-adjustment 1 ms "
                                  "short ON runs; positive means the post state drifted less.",
                    "metrics": ["speed_px_per_s", "radial_rms_px"]},
        "runs": [], "pairings": [], "criteria": {}, "diagnostics": {},
        "bootstrap": {"n": N_BOOT, "seed": SEED, "joint": True,
                      "note": "Replicate index is shared across runs; each unique run is drawn "
                              "once per replicate so shared-reference covariance is retained.",
                      "file": None, "draw_keys": {}},
        "notes": ["Intervals describe the recorded runs, not all wind conditions.", "Run-to-run variation is reported; frames are not pooled into one stage fit."],
    }
    if not init_ids or not post_ids:
        out["criteria"] = {"available": False, "reason": "required short 1 ms ON runs missing or unfitted"}
        return out
    for uid in init_ids + post_ids:
        d = draws_by_id.get(uid)
        u = by_id[uid]
        out["runs"].append({
            "id": uid, "role": u["role"], "state": u["state"], "stage": u["stage"],
            "n": u["n"], "span": u["span"], "midtime": u["midtime"],
            "speed": u["speed"], "ci_speed": u.get("ci_speed"), "ci_env_speed": u.get("ci_env_speed"),
            "radial_rms": u["radial_rms"], "ci_radial_rms": u.get("ci_radial_rms"),
            "ci_env_radial_rms": u.get("ci_env_radial_rms"),
            "has_draws": bool(d and np.isfinite(d.get("speed", np.array([]))).any()),
        })
    if not all(draws_by_id.get(u) is not None for u in init_ids + post_ids):
        out["criteria"] = {"available": False, "reason": "bootstrap draws missing for at least one required run"}
        return out

    def mean_draw(ids, key):
        arrs = [np.asarray(draws_by_id[i][key], float) for i in ids]
        n = min(a.size for a in arrs)
        return np.mean([a[:n] for a in arrs], axis=0)

    diff_draws = {}
    for tag in ("", "_half", "_double"):
        di = mean_draw(init_ids, "speed" + tag) - mean_draw(post_ids, "speed" + tag)
        dr = mean_draw(init_ids, "radial_rms" + tag) - mean_draw(post_ids, "radial_rms" + tag)
        diff_draws["speed" + tag] = di
        diff_draws["radial_rms" + tag] = dr
    point_speed = float(np.mean([by_id[i]["speed"] for i in init_ids]) - np.mean([by_id[i]["speed"] for i in post_ids]))
    point_rms = float(np.mean([by_id[i]["radial_rms"] for i in init_ids]) - np.mean([by_id[i]["radial_rms"] for i in post_ids]))
    ci_speed = _ci(diff_draws["speed"])
    ci_speed_half = _ci(diff_draws["speed_half"])
    ci_speed_double = _ci(diff_draws["speed_double"])
    ci_rms = _ci(diff_draws["radial_rms"])
    ci_rms_half = _ci(diff_draws["radial_rms_half"])
    ci_rms_double = _ci(diff_draws["radial_rms_double"])
    env_speed = _envelope([ci_speed, ci_speed_half, ci_speed_double]) or [None, None]
    env_rms = _envelope([ci_rms, ci_rms_half, ci_rms_double]) or [None, None]
    for a in init_ids:
        for b in post_ids:
            sp = float(by_id[a]["speed"] - by_id[b]["speed"])
            rm = float(by_id[a]["radial_rms"] - by_id[b]["radial_rms"])
            out["pairings"].append({
                "initial": a, "post": b,
                "speed_difference": sp, "radial_rms_difference": rm,
                "ci_speed_difference": _ci(np.asarray(draws_by_id[a]["speed"], float) - np.asarray(draws_by_id[b]["speed"], float)),
                "ci_radial_rms_difference": _ci(np.asarray(draws_by_id[a]["radial_rms"], float) - np.asarray(draws_by_id[b]["radial_rms"], float)),
            })
    signs_ok_speed = all(p["speed_difference"] > 0 for p in out["pairings"])
    signs_ok_rms = all(p["radial_rms_difference"] > 0 for p in out["pairings"])
    pos_speed = bool(env_speed[0] is not None and env_speed[0] > 0)
    pos_rms = bool(env_rms[0] is not None and env_rms[0] > 0)
    speed_improvement = bool(pos_speed and signs_ok_speed)
    rms_improvement = bool(pos_rms and signs_ok_rms)
    speed_conclusion = (
        "Drift magnitude (speed): the post-adjustment short 1 ms ON runs drifted less than the "
        "initial runs - positive 95% envelope interval on the equal-weight mean difference and the "
        "same sign in all four initial/post pairings."
        if speed_improvement else
        "Drift magnitude (speed): mixed or inconclusive - the positive 95% envelope interval on the "
        "equal-weight mean difference and/or the same sign in all four pairings is not satisfied.")
    if env_speed[1] is not None and env_speed[1] < 0 and all(p["speed_difference"] < 0 for p in out["pairings"]):
        speed_conclusion = ("Drift magnitude (speed): higher after the adjustment; the initial-minus-post "
                            "95% envelope is negative and all four matched comparisons agree.")
    rms_conclusion = (
        "Residual scatter (radial RMS): lower after the adjustment - positive 95% envelope interval "
        "and the same sign in all four pairings."
        if rms_improvement else
        "Residual scatter (radial RMS): mixed or inconclusive - the envelope difference interval "
        "and/or the pairing signs do not establish a consistent reduction.")
    out["criteria"] = {
        "available": True,
        "speed_difference_mean": point_speed,
        "speed_difference_ci": ci_speed, "speed_difference_env": env_speed,
        "radial_rms_difference_mean": point_rms,
        "radial_rms_difference_ci": ci_rms, "radial_rms_difference_env": env_rms,
        "speed_ci_positive": bool(ci_speed and ci_speed[0] > 0),
        "speed_env_positive": pos_speed,
        "speed_pairing_signs_consistent": signs_ok_speed,
        "radial_rms_ci_positive": bool(ci_rms and ci_rms[0] > 0),
        "radial_rms_env_positive": pos_rms,
        "radial_rms_pairing_signs_consistent": signs_ok_rms,
        "speed_improvement": speed_improvement,
        "radial_rms_improvement": rms_improvement,
        "speed_conclusion": speed_conclusion,
        "radial_rms_conclusion": rms_conclusion,
        "consistent_improvement": bool(speed_improvement and rms_improvement),
        "interval_for_claim": "envelope over half/base/double block durations (conservative)",
        "statement": speed_conclusion + " " + rms_conclusion + " The two metrics are reported "
                     "separately and either may be used independently.",
    }
    diag = {"10ms_initial_on": None, "long_stable_segments": []}
    for u in units:
        if u.get("role") == "initial-on-10ms" and "vx" in u:
            diag["10ms_initial_on"] = {"id": u["id"], "speed": u["speed"], "ci_speed": u.get("ci_speed"),
                                       "radial_rms": u["radial_rms"], "n": u["n"], "span": u["span"],
                                       "note": "10 ms exposure: separate diagnostic, not the primary comparison"}
        if u.get("is_segment") and "vx" in u:
            diag["long_stable_segments"].append({
                "id": u["id"], "speed": u["speed"], "ci_speed": u.get("ci_speed"),
                "radial_rms": u["radial_rms"], "n": u["n"], "span": u["span"],
                "conditional": "long time gap from the post-adjustment OFF reference; segment-specific field overlap"})
    out["diagnostics"] = diag
    return out


# --------------------------------------------------------------------------
# Top-level
# --------------------------------------------------------------------------
def _run_summary(pr):
    t = pr["time"]
    finite = np.isfinite(t)
    raw = float(np.nanmax(t) - np.nanmin(t)) if finite.any() else None
    acc = _accepted_sel(pr)
    pm = pr["star_of"] == pr["primary_code"]
    acc_p = acc[pm[acc]] if acc.size else acc
    span = float(t[acc_p][-1] - t[acc_p][0]) if acc_p.size >= 2 else None
    return {
        "run": pr["run"], "stage": pr["meta"]["stage"], "state": pr["meta"]["state"],
        "role": pr["meta"]["role"], "exposure_ms": pr["meta"]["exposure_ms"],
        "is_long": bool(pr["meta"]["is_long"]),
        "rows": int(pr["time"].size), "n_usable": int(np.sum(pr["usable"])),
        "n_usable_time": int(np.sum(pr["usable_time"])),
        "n_accepted_primary": int(acc_p.size),
        "raw_span_s": raw, "accepted_span_s": span,
        "median_interval_s": _median_dt(t),
        "stars": list(pr["star_codes"]), "primary_star": pr["primary_star"],
    }


def _uncertainty_settings():
    return {
        "seed": SEED,
        "bootstrap": {
            "type": "joint moving-block residual bootstrap on elapsed time",
            "n": N_BOOT,
            "block_rule": "max(0.5 s, first residual-autocorrelation e-folding time), capped at "
                          "one fifth of the unit span; irregular time retained by drawing block "
                          "start times uniformly in elapsed time and taking all observations in "
                          "[start, start+B]",
            "block_scales": ["base", "half", "double (capped)"],
            "refit": "Huber IRLS c=1.345, scale 1.4826*MAD, restarted from the primary weights, "
                     "up to %d iterations; fixed design, block-resampled residual vectors for "
                     "all stars and X/Y together" % BOOT_IRLS_ITERS,
            "percentiles": [CI_LO, CI_HI],
            "ci_reporting": "ci_* = base block; ci_env_* = envelope over base/half/double; "
                            "claims use the envelope",
            "draw_semantics": "independent deterministic RNG stream per unit "
                              "(seed 20261006 + CRC32(unit id)); replicate index is aligned "
                              "across units so reusing one unit's draws (e.g. a shared OFF "
                              "reference) retains shared-reference covariance; half/double use "
                              "stream+1/stream+2",
            "weak_rule": "fewer than five effective blocks (span/B) or undetermined ACF e-folding "
                         "or <50%% successful refits => ci_status weak; interval cannot support a "
                         "precise significance claim",
        },
        "huber": {"c": HUBER_C, "scale": "1.4826*MAD with MAD = median(|r - median(r)|), "
                                          "applied identically to the primary fit, bootstrap refits, "
                                          "step fits and reported robust sigmas",
                  "weights": "base 1/centroid_error^2 with Huber factors",
                  "centre": "time is centred at the unit midtime = (first accepted + last accepted)/2 "
                            "(same definition as pair ranking); slope invariant to the origin",
                  "estimator_selection": "Straight shared-slope robust line is the default exported "
                                         "estimator. When persistent non-manual steps are resolved, the "
                                         "primary exported vx/vy, residuals, scatter, method fits and "
                                         "bootstrap all follow the Huber slope+intercept-steps fit; the "
                                         "all-frame straight slope is reported as straight_sensitivity and "
                                         "step_fit.straight_* only."},
        "mechanics_context": {
            "provided_by_user": "VNS equatorial platform with northern wood sectors and aluminium strips, "
                                "8 mm friction drive, 99.05:1 geared stepper, POSB8 south bearing revised to "
                                "a threaded bolt/sleeve; intended latitude 45.28 deg and virtual radius "
                                "480 mm, not measured on the finished axis; OFF captures stop the motor "
                                "(not necessarily unpowered) and ON captures run it continuously with no "
                                "travel resets, so each run occupies a different sector travel position; "
                                "manual telescope movement has previously caused sector slipping; the "
                                "firmware steps-per-degree value is an unverified placeholder and no numeric "
                                "firmware recommendation is made.",
            "inference_policy": "Cross-run and within-run window nonstationarity is reported "
                                "quantitatively (travel_position table, per-segment nonstationarity, "
                                "long_move repeatability) but is not attributed to travel position, slip, "
                                "wind, geometry or alignment.",
        },
        "centroid_errors": {"unit": "native px", "floor_px": SIGMA_FLOOR_PX,
                            "missing_fallback": "median finite error or 0.1 px"},
        "position_policy": "All usable positions enter the fit; no observation is removed for a "
                           "large residual. Huber downweighting only. Coherent large residuals "
                           "remain in scatter/jump statistics.",
        "jumps": {"sigma": JUMP_SIGMA, "min_persistence_frames": JUMP_MIN_PERSIST,
                  "merge_gap_s": JUMP_MERGE_S,
                  "baseline_window_s": JUMP_BASELINE_WINDOW_S,
                  "baseline_min_frames": JUMP_BASELINE_MIN_FRAMES,
                  "evidence_gate": "candidate step bursts are promoted only when the robust median "
                                   "shift between a >=3-frame post-event and a >=3-frame pre-event "
                                   "window clears the 5 sigma step threshold and the first three "
                                   "accepted frames after the burst stay displaced by >= half that "
                                   "shift relative to the robust pre-baseline; rejected candidates "
                                   "remain in the event audit and in jitter statistics",
                  "note": "only confirmed persistent steps enter the primary Huber slope + "
                          "intercept-step model; otherwise the straight robust line stays primary "
                          "and any step fit is sensitivity only"},
        "long_move": {"local_sigma_window_s": MOVE_LOCAL_HALF_S, "sigma": MOVE_SIGMA,
                      "min_step_px": MOVE_MIN_STEP_PX, "min_net_px": MOVE_MIN_NET_PX,
                      "median_window_s": MOVE_MEDIAN_WINDOW_S, "merge_gap_s": MOVE_MERGE_S,
                      "settle_window_s": SETTLE_WINDOW_S, "settle_factor": SETTLE_FACTOR,
                      "quiet_window_s": QUIET_WINDOW_S, "guard_sensitivity_s": GUARD_SENSITIVITY_S,
                      "episode_merge_gap_s": EPISODE_MERGE_GAP_S,
                      "episode_settle_merge_s": EPISODE_SETTLE_MERGE_S,
                      "episode_policy": "the mask set is the union of independently verified audited "
                                        "bracket seeds (default for standalone and analyse calls, "
                                        "filtered by absolute time span) and automatic candidates that "
                                        "clear the robust pre/post baseline-shift gate; unconfirmed "
                                        "automatic candidates remain in the event audit for review and "
                                        "create no exclusions; causes are not classified and an "
                                        "unknown-cause episode is not called intentional/manual",
                      "detection": "candidate signal is the 1 s-lagged running-median displacement "
                                   "with its local steady displacement baseline subtracted, "
                                   "thresholded at 5 robust local (10 s) sigmas with a 0.5 px floor; "
                                   "adjacent-frame plateau differences are deliberately not used",
                      "promotion_gate": "robust median shift between >=3-frame post-event and "
                                        ">=3-frame pre-event position windows must clear 5 sigma of "
                                        "the local position scatter (with the 2 px floor) and the "
                                        "first three accepted frames after the episode must stay "
                                        "displaced relative to the pre-baseline"},
        "segments": {"min_span_s": MIN_SEG_SPAN_S, "min_frames": MIN_SEG_N,
                     "shorter": "displacement-only"},
        "windows": {"length_s": WINDOW_S, "min_frames": WINDOW_MIN_N,
                    "min_span_s": WINDOW_MIN_SPAN_S,
                    "note": "remainder shorter than 10 s reported as displacement only"},
        "spectra": {"acf_subsample_max": ACF_SUB_MAX,
                    "acf_purpose": "residual autocorrelation e-folding time, used to choose the "
                                   "moving-block duration",
                    "lomb_scargle": "omitted by user priority for the practical adjustment decision; "
                                    "the implemented helper remains dormant and its unit key reports "
                                    "available=false",
                    "repetition": "not applicable while Lomb-Scargle is dormant; the helper would label "
                                  "peaks candidates unless repeated in independent time windows"},
        "method_sensitivity": {"methods": [m[0] for m in METHOD_COLUMNS],
                               "note": "systematic check, not bootstrapped; each method is fitted on "
                                       "its own finite rows and paired against the primary x/y series "
                                       "on the SAME rows, so sparse sampling (e.g. Moffat on clipped "
                                       "frames plus frame token % 10) is controlled; paired_delta_* is "
                                       "method minus matched-rows primary, systematic_adjusted_* = full "
                                       "primary + paired delta, and raw slopes/n are preserved"},
        "before_after": {"weighting": "equal-weight run means, joint bootstrap draws",
                         "claim_rule": "positive 95% envelope difference interval and the same sign "
                                       "across all four initial/post pairings"},
        "cross_run_basis": {
            "note": "Units report native-run pixel velocities and bootstrap draws. Cross-run "
                    "vector subtraction/f are computed by the pair stage, either with independently "
                    "measured multi-star similarity transforms or with the user-confirmed unchanged "
                    "camera orientation (identity in common pixel coordinates). The identity basis "
                    "rests on user confirmation, not on a measured transform; the residual "
                    "registration uncertainty it leaves is not quantified here and is labelled by "
                    "the pair stage. Multi-star registration remains the preferred independent check.",
            "user_confirmed_identity": "camera orientation and native-focus optics unchanged across "
                                       "every capture (user confirmation, superseding strict "
                                       "withholding for vector metrics)",
        },
        "time_axis": "DATE-OBS + EXPTIME/2 from the manifest; elapsed time within each unit; "
                     "gaps retained; per-frame times never substituted or reconstructed",
        "plate_scale": {"nominal_arcsec_per_px": NOMINAL_ARCSEC_PER_PX,
                        "provenance": "206264.80624709636*0.0029/1200; nominal 1200 mm and 2.9 um, "
                                      "not a plate solution; focal-length uncertainty is a common "
                                      "angular systematic"},
        "units": "pixels per second in native display coordinates (X right, Y down)",
    }


def analyse(rows, output):
    """See module docstring for the full contract."""
    output = Path(output)
    plots_dir = output / "plots"
    boot_dir = output / "bootstrap"
    plots_dir.mkdir(parents=True, exist_ok=True)
    boot_dir.mkdir(parents=True, exist_ok=True)
    warnings = []
    if not isinstance(rows, (list, tuple)):
        raise TypeError("rows must be a list of centroid dicts")
    groups = {}
    for ri, row in enumerate(rows):
        groups.setdefault(_row_run(row), []).append((ri, row))
    parsed = {run: _parse_run(run, groups[run]) for run in sorted(groups)}
    runs_summary = [_run_summary(pr) for pr in parsed.values()]
    timing_audit = _timing_audit(parsed)

    long_runs = [run for run, pr in parsed.items() if pr["meta"]["is_long"]]
    long_run = max(long_runs, key=lambda r: parsed[r]["time"].size) if long_runs else None
    long_move = {"run": None, "detected": False, "separated": False, "status": "no-long-run",
                 "episodes": [], "episode_count": 0, "mask_spans": [],
                 "segments": [], "events": [], "notes": ["no long ON run present"]}
    long_pr = None
    if long_run is not None:
        long_pr = parsed[long_run]
        acc_long = _accepted_sel(long_pr)
        pm_long = long_pr["star_of"] == long_pr["primary_code"]
        acc_long = acc_long[pm_long[acc_long]]
        acc_long = acc_long[np.argsort(long_pr["time"][acc_long], kind="stable")]
        known_events = []
        for spec in VERIFIED_LONG_RUN_EPISODES:
            try:
                known_events.append({
                    "t0": _iso_to_unix(spec["t0_utc"]), "t1": _iso_to_unix(spec["t1_utc"]),
                    "label": spec.get("label"), "classification": spec.get("classification"),
                    "provenance": spec.get("provenance"), "frame_first": spec.get("frame_first"),
                    "frame_last": spec.get("frame_last"), "elapsed_s": spec.get("elapsed_s")})
            except (KeyError, TypeError, ValueError) as exc:
                warnings.append(f"verified long-run episode bracket unusable: {exc}")
        long_move = detect_long_move(long_pr["time"][acc_long], long_pr["x"][acc_long],
                                     long_pr["y"][acc_long], known_events=known_events)
        long_move["run"] = long_run
        long_move["guard_sensitivity"] = {}

    units = []
    draws_by_id = {}
    unit_by_id = {}
    run_order = sorted(parsed, key=lambda r: (parsed[r]["time"][0] if parsed[r]["time"].size else np.inf, r))
    for run in run_order:
        pr = parsed[run]
        if run == long_run:
            if long_move.get("separated"):
                for k, seg in enumerate(long_move["segments"]):
                    sel = _sel_time(pr, seg["t0"], seg["t1"])
                    uid = f"{run}#segment-{k + 1}"
                    if sel.size < 1:
                        continue
                    unit, dre = _make_unit(pr, sel, uid, is_segment=True, seg_meta=seg,
                                           plots_dir=plots_dir, boot_dir=boot_dir)
                    units.append(unit)
                    unit_by_id[uid] = unit
                    if dre is not None:
                        draws_by_id[uid] = dre
            # no long-run aggregate unit when the move cannot be separated (withheld)
        else:
            sel = _accepted_sel(pr)
            unit, dre = _make_unit(pr, sel, run, plots_dir=plots_dir, boot_dir=boot_dir)
            units.append(unit)
            unit_by_id[run] = unit
            if dre is not None:
                draws_by_id[run] = dre

    # Guard sensitivity for the long segments (+2 s each side of the mask).
    if long_pr is not None and long_move.get("separated"):
        for k, seg in enumerate(long_move["segments"]):
            uid = f"{long_run}#segment-{k + 1}"
            unit = unit_by_id.get(uid)
            sel_g = _sel_time(long_pr, seg["guard_t0"], seg["guard_t1"])
            q = _quick_fit(long_pr, sel_g)
            entry = {"id": uid, "base_speed": unit.get("speed") if unit else None,
                     "guard_speed": q["speed"] if q else None,
                     "guard_span_s": q["span"] if q else None, "guard_n": q["n"] if q else None}
            if unit and "vx" in unit and q:
                entry.update(dvx=float(q["vx"] - unit["vx"]), dvy=float(q["vy"] - unit["vy"]),
                             dspeed=float(q["speed"] - unit["speed"]))
                half = (unit["ci_env_speed"][1] - unit["ci_env_speed"][0]) / 2.0 if unit.get("ci_env_speed") else None
                entry["within_reported_uncertainty"] = bool(half is not None and abs(entry["dspeed"]) <= half)
            else:
                entry["note"] = "guard fit not estimable"
            long_move["guard_sensitivity"][uid] = entry

    # Segment audit rows (including displacement-only), for the report.
    audit_segments = []
    for k, seg in enumerate(long_move.get("segments", [])):
        uid = f"{long_run}#segment-{k + 1}"
        u = unit_by_id.get(uid)
        row = {"id": uid, "t0": seg["t0"], "t1": seg["t1"],
               "n": u["n"] if u else 0,
               "span_s": u["span"] if u else max(0.0, seg["t1"] - seg["t0"]),
               "status": u["status"] if u else "too-short"}
        if u and u.get("displacement"):
            row["displacement"] = u["displacement"]
            row["displacement_px"] = u.get("displacement_px")
        audit_segments.append(row)
    long_move["segment_audit"] = audit_segments
    long_move["fit_interval_note"] = (
        "Per-segment units are fitted on the full base interval [t0, t1], which includes the "
        "2 s guard zone adjacent to an episode mask; the guarded interval [guard_t0, guard_t1] is "
        "used only for the separate guard-sensitivity comparison fit, never for exported values. "
        "The segment 30 s windows start at the base interval's first accepted time.")
    long_move["withheld_unit"] = not bool(long_move.get("separated"))
    if long_move.get("separated"):
        segs = []
        for k in range(len(long_move["segments"])):
            u = unit_by_id.get(f"{long_run}#segment-{k + 1}")
            if u is not None and "vx" in u and u["id"] in draws_by_id:
                segs.append(u)
        if len(segs) >= 2:
            pairs = []
            for i in range(len(segs) - 1):
                a, b = segs[i], segs[i + 1]
                da = np.asarray(draws_by_id[a["id"]]["speed"], float)
                db = np.asarray(draws_by_id[b["id"]]["speed"], float)
                n = min(da.size, db.size)
                diff = da[:n] - db[:n]
                ci = _ci(diff)
                pairs.append({
                    "first": a["id"], "second": b["id"],
                    "speed_difference_px_per_s": float(a["speed"] - b["speed"]),
                    "ci_speed_difference": ci,
                    "approx_sigma_px_per_s": float(np.nanstd(diff)) if n else None,
                    "consistent_within_uncertainty": bool(ci is not None and ci[0] <= 0.0 <= ci[1]),
                })
            first = pairs[0]
            long_move["repeatability"] = {
                "segments": [first["first"], first["second"]],
                "speed_difference_px_per_s": first["speed_difference_px_per_s"],
                "ci_speed_difference": first["ci_speed_difference"],
                "approx_sigma_px_per_s": first["approx_sigma_px_per_s"],
                "consistent_within_uncertainty": first["consistent_within_uncertainty"],
                "n_segments": len(segs),
                "pairs": pairs,
                "note": "Repeatability across consecutive stable segments (different sector travel "
                        "positions). Top-level fields describe the first pair; every consecutive pair "
                        "is in ``pairs``. Differences use independent per-unit bootstrap draws and are "
                        "measured nonstationarity, not an identified cause (slip, wind, geometry or "
                        "alignment).",
            }
        else:
            long_move["repeatability"] = {"status": "insufficient",
                                          "note": "fewer than two fitted stable segments"}
    else:
        long_move["repeatability"] = {"status": "not-separated"}
    if long_move.get("separated"):
        long_move["withheld_reason"] = None
    else:
        long_move["withheld_reason"] = ("Pointing episodes not separated reliably; no long-run unit "
                                        "(neither stable segments nor a whole-run aggregate) is "
                                        "produced and no long-run drift/performance verdict is issued; "
                                        "only the full-trajectory diagnostics and episode audit are "
                                        "retained. A whole-run straight fit would mix travel positions "
                                        "across episodes.")

    # Timing-flagged sensitivity fits (original header times, no reconstruction).
    for run, pr in parsed.items():
        flagged = sorted(set(list(pr["fallback_flags"]) +
                             [i for i in range(pr["time"].size) if not pr["usable_time"][i]]))
        flagged = [i for i in flagged if pr["usable"][i] and np.isfinite(pr["x"][i]) and np.isfinite(pr["y"][i])]
        if not flagged:
            continue
        base_sel = _accepted_sel(pr)
        with_sel = np.union1d(base_sel, np.array(flagged, dtype=int))
        primary = _unit_metrics(pr, base_sel)
        withf = _unit_metrics(pr, with_sel)
        entry = {"flagged_count": len(flagged), "primary": primary, "with_flagged": withf}
        if primary and withf and primary.get("status") == "ok" and withf.get("status") == "ok":
            entry["delta"] = {"vx": float(withf["vx"] - primary["vx"]),
                              "vy": float(withf["vy"] - primary["vy"]),
                              "speed": float(withf["speed"] - primary["speed"])}
        unit = unit_by_id.get(run)
        if unit is not None and "vx" in unit:
            unit["timing_sensitivity"] = entry
        timing_audit["sensitivity"][run] = entry
    for fl in timing_audit["flagged"]:
        if not fl["measurable"]:
            continue
        pr = parsed[fl["run"]]
        i = None
        for p in range(pr["time"].size):
            if int(pr["row_idx"][p]) == fl["index"]:
                i = p
                break
        if i is None:
            continue
        opm = np.where((pr["star_of"] == pr["star_of"][i]) & pr["usable"] & pr["usable_time"] &
                       np.isfinite(pr["time"]) & (pr["time"] > pr["time"][i]))[0]
        if opm.size == 0:
            continue
        nxt = opm[np.argmin(pr["time"][opm])]
        disp = float(math.hypot(pr["x"][nxt] - pr["x"][i], pr["y"][nxt] - pr["y"][i]))
        dt = float(pr["time"][nxt] - pr["time"][i])
        accepted_star = np.where((pr["star_of"] == pr["star_of"][i]) & pr["usable"] & pr["usable_time"] &
                                 np.isfinite(pr["time"]))[0]
        acc_sorted = accepted_star[np.argsort(pr["time"][accepted_star], kind="stable")]
        if acc_sorted.size >= 2:
            dd = np.hypot(np.diff(pr["x"][acc_sorted]), np.diff(pr["y"][acc_sorted]))
            med_disp = float(np.median(dd))
        else:
            med_disp = None
        timing_audit.setdefault("anomalous_frame_displacement", []).append({
            "run": fl["run"], "index": fl["index"], "path": fl["path"],
            "displacement_to_next_px": disp, "header_dt_s": dt,
            "median_accepted_frame_displacement_px": med_disp,
            "ratio_to_median": (disp / med_disp) if med_disp else None,
            "note": "measured displacement retained; header time not repaired or reconstructed",
        })

    before_after = _before_after(units, draws_by_id)
    ba_path = boot_dir / "before_after_joint.npz"
    ba_payload = {}
    init_ids = [u["id"] for u in units if u.get("role") == INITIAL_ON_1MS_ROLE and u["id"] in draws_by_id]
    post_ids = [u["id"] for u in units if u.get("role") == POST_ON_1MS_ROLE and u["id"] in draws_by_id]
    if init_ids and post_ids:
        for tag in ("", "_half", "_double"):
            arrs = {i: np.asarray(draws_by_id[i]["speed" + tag], float) for i in init_ids + post_ids}
            n = min(a.size for a in arrs.values())
            for i, a in arrs.items():
                ba_payload[f"speed_{_san(i)}{tag}"] = a[:n]
                ba_payload[f"radial_rms_{_san(i)}{tag}"] = np.asarray(draws_by_id[i]["radial_rms" + tag], float)[:n]
            ba_payload["diff_speed_mean" + tag] = np.mean([arrs[i][:n] for i in init_ids], axis=0) - \
                np.mean([arrs[i][:n] for i in post_ids], axis=0)
            ba_payload["diff_radial_rms_mean" + tag] = np.mean(
                [np.asarray(draws_by_id[i]["radial_rms" + tag], float)[:n] for i in init_ids], axis=0) - \
                np.mean([np.asarray(draws_by_id[i]["radial_rms" + tag], float)[:n] for i in post_ids], axis=0)
        ba_payload["initial_ids"] = np.array(init_ids)
        ba_payload["post_ids"] = np.array(post_ids)
        ba_payload["seed"] = np.array(SEED)
        np.savez_compressed(ba_path, **ba_payload)
        before_after["bootstrap"]["file"] = "bootstrap/before_after_joint.npz"
        before_after["bootstrap"]["draw_keys"] = {
            "speed_<run>[_half|_double]": "per-run speed draws",
            "radial_rms_<run>[_half|_double]": "per-run radial-RMS draws",
            "diff_speed_mean[_half|_double]": "initial-minus-post equal-weight mean difference draws",
            "diff_radial_rms_mean[_half|_double]": "same for radial RMS",
        }

    travel_rows = []
    for u in units:
        if "vx" not in u:
            continue
        row = {"id": u["id"], "run": u["run"], "role": u["role"], "stage": u["stage"],
               "state": u["state"], "time_first": u["time_first"], "midtime": u["midtime"],
               "span": u["span"], "n": u["n"], "vx": u["vx"], "vy": u["vy"], "speed": u["speed"],
               "ci_speed": u.get("ci_speed"), "radial_rms": u["radial_rms"],
               "estimator": u.get("estimator")}
        ns = u.get("nonstationarity")
        if isinstance(ns, dict) and ns.get("status") != "insufficient":
            row["nonstationarity"] = ns
        jc = (u.get("jumps") or {}).get("confirmed_count")
        if jc:
            row["confirmed_jumps"] = int(jc)
        travel_rows.append(row)
    travel_rows.sort(key=lambda r: (r["time_first"] if r["time_first"] is not None else 0.0, r["id"]))
    travel_position = {
        "note": "One row per fitted run/segment travel position. OFF captures stop the motor without a "
                "travel reset and ON captures run it continuously, so rows occupy different sector travel "
                "positions; differences between rows are measured image-plane nonstationarity, not an "
                "identified cause (slip, wind, geometry or alignment).",
        "rows": travel_rows,
    }

    plot_map = {}
    if long_pr is not None:
        full_file, full_err = _plot_long_full(long_pr, long_move,
                                              [u for u in units if u.get("run") == long_run], plots_dir)
        if full_file:
            plot_map[full_file] = {"unit": f"{long_run}#full-trajectory", "kind": "full-trajectory"}
        if full_err:
            warnings.append(full_err)
        eps = long_move.get("episodes") or []
        if eps:
            for i, ep in enumerate(eps):
                detail_file, detail_err = _plot_long_detail(long_pr, long_move, plots_dir, episode=i)
                if detail_file:
                    plot_map[detail_file] = {"unit": f"{long_run}#move-detail-{ep.get('index', i + 1)}",
                                             "kind": "move-detail"}
                if detail_err:
                    warnings.append(detail_err)
        else:
            detail_file, detail_err = _plot_long_detail(long_pr, long_move, plots_dir)
            if detail_file:
                plot_map[detail_file] = {"unit": f"{long_run}#move-detail", "kind": "move-detail"}
            if detail_err:
                warnings.append(detail_err)
    for u in units:
        if u.get("plot"):
            plot_map[u["plot"]] = {"unit": u["id"], "kind": "positions-residuals"}

    weak = [u["id"] for u in units if u.get("ci_status") == "weak"]
    if weak:
        warnings.append("weak bootstrap intervals (fewer than five effective blocks or "
                        "undetermined ACF e-folding): " + ", ".join(weak))
    if long_pr is not None and not long_move.get("separated"):
        warnings.append("long-run pointing episodes not separated: " + long_move.get("status", "unknown"))
    if any(isinstance(pr["methods"], dict) and not pr["methods"] for pr in parsed.values()):
        warnings.append("some runs expose no alternative centroid-method columns")

    try:
        from importlib.metadata import version as _v
        astro_v = _v("astropy")
    except Exception:
        astro_v = None
    try:
        from importlib.metadata import version as _v
        mpl_v = _v("matplotlib")
    except Exception:
        mpl_v = None

    result = {
        "units": units,
        "long_move": long_move,
        "before_after": before_after,
        "uncertainty": _uncertainty_settings(),
        "timing_audit": timing_audit,
        "runs": runs_summary,
        "travel_position": travel_position,
        "plot_map": plot_map,
        "warnings": warnings,
        "generated": {
            "module": "analysis/vega_stats.py",
            "interface": "analyse(rows, output)",
            "created_utc": datetime.now(timezone.utc).isoformat(),
            "input_rows": len(rows), "input_runs": len(groups),
            "numpy": np.__version__, "astropy": astro_v, "matplotlib": mpl_v,
        },
    }
    if long_run is not None and not any(u.get("run") == long_run and not u.get("is_segment") for u in units):
        result["generated"]["long_run_unit"] = ("withheld; stable segments only"
                                                if long_move.get("separated") else "withheld (not separated)")
    return _clean(result)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit("vega_stats is a library module; run analysis/vega_tracking.py")
