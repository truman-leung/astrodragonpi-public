#!/usr/bin/env python3
"""Independent check of the four primary 1 ms ON runs only.

Self-contained (no shared imports with analysis/vega_measure.py or
analysis/vega_stats.py).  Reads FITS headers plus one row-band per frame.
Writes only under analysis/verification/short/.

Data layout note: every file has a 2-block (5760 byte) primary header
(END card at byte 3600), 3856x2180 big-endian uint16 with BZERO=32768,
followed by 1280 bytes of trailing padding.
"""
import glob
import json
import os
import time

import numpy as np
from scipy import ndimage

NX, NY = 3856, 2180
BZERO = 32768.0
CELLS_X, CELLS_Y = NX // 2, NY // 2  # 1928, 1090

AP_CELL = 15.0    # 30 native px aperture radius
ANN_IN = 20.0     # 40 native px sky-annulus inner radius
ANN_OUT = 30.0    # 60 native px sky-annulus outer radius
BAND = 700        # native rows read per frame
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

RUNS = [
    ("initial-on-23h43m09s", "tracking-on/23h43m09s"),
    ("initial-on-23h45m32s", "tracking-on/23h45m32s"),
    ("post-on-23h48m15s", "tracking-on-polaraligned/23h48m15s"),
    ("post-on-23h49m00s", "tracking-on-polaraligned/23h49m00s"),
]

_HDRLEN = {}


def hdr_len(path):
    if path in _HDRLEN:
        return _HDRLEN[path]
    with open(path, "rb") as fh:
        b = fh.read(2880 * 4)
    end = None
    for k in range(0, len(b) - 79, 80):
        if b[k : k + 3] == b"END" and b[k + 3 : k + 8].strip() == b"":
            end = k + 80
            break
    if end is None:
        raise RuntimeError("no END card in " + path)
    n = ((end + 2879) // 2880) * 2880
    _HDRLEN[path] = n
    return n


def read_header(path):
    with open(path, "rb") as fh:
        b = fh.read(2880 * 4)
    cards = {}
    n = hdr_len(path)
    s = b[:n].decode("ascii", "replace")
    for k in range(0, len(s) - 79, 80):
        c = s[k : k + 80]
        if c[8] == "=":
            cards[c[:8].strip()] = c[10:].split("/")[0].strip().strip("'").strip()
    return cards


def read_rows(path, r0, n):
    """physical unsigned values of rows [r0, r0+n): signed int16 storage + BZERO.

    BITPIX=16 stores a SIGNED big-endian int16; the physical value is x + 32768
    (BZERO=32768, BSCALE=1).  Reading the raw bits as '>u2' instead flips the top
    bit, turning every pixel whose physical value is >= 32768 (i.e. every core
    pixel of Vega in these frames) into a large negative outlier.
    """
    off = hdr_len(path) + r0 * NX * 2
    with open(path, "rb") as fh:
        fh.seek(off)
        b = fh.read(n * NX * 2)
    return np.frombuffer(b, dtype=">i2").reshape(len(b) // (NX * 2), NX).astype(np.float32) + BZERO


def cell_sums(raw):
    h, w = raw.shape
    return raw.reshape(h // 2, 2, w // 2, 2).sum(axis=(1, 3))


def parse_t(s):
    import datetime as dt

    y, mo, d = int(s[0:4]), int(s[5:7]), int(s[8:10])
    hh, mm, ss = int(s[11:13]), int(s[14:16]), float(s[17:])
    return dt.datetime(y, mo, d, hh, mm, tzinfo=dt.timezone.utc).timestamp() + ss


def centroid(cell, cy0, gy, gx):
    """iterative flux-weighted centroid on 2x2 cell sums (cell units)."""
    h, w = cell.shape
    cy, cx = gy, gx
    for _ in range(4):
        ly0 = int(np.floor(cy - cy0 - ANN_OUT - 1))
        ly1 = int(np.ceil(cy - cy0 + ANN_OUT + 2))
        lx0 = int(np.floor(cx - ANN_OUT - 1))
        lx1 = int(np.ceil(cx + ANN_OUT + 2))
        if ly0 < 0 or lx0 < 0 or ly1 > h or lx1 > w:
            return None
        sub = cell[ly0:ly1, lx0:lx1]
        yy, xx = np.mgrid[ly0:ly1, lx0:lx1]
        yy = yy.astype(np.float64) + cy0
        xx = xx.astype(np.float64)
        rr = np.hypot(yy - cy, xx - cx)
        ann = (rr >= ANN_IN) & (rr <= ANN_OUT)
        if ann.sum() < 50:
            return None
        sky = float(np.median(sub[ann]))
        noise = 1.4826 * float(np.median(np.abs(sub[ann] - sky)))
        apm = rr < AP_CELL
        wt = sub[apm].astype(np.float64) - sky
        s = wt.sum()
        if s <= 0:
            return None
        ncy = float((wt * yy[apm]).sum() / s)
        ncx = float((wt * xx[apm]).sum() / s)
        if not np.isfinite(ncy) or not np.isfinite(ncx):
            return None
        stop = np.hypot(ncy - cy, ncx - cx) < 0.01
        cy, cx = ncy, ncx
        if stop:
            break
    return dict(cy=cy, cx=cx, flux=s, sky=sky, noise=noise)


def peak_in_band(cell, cx_guess=None):
    sm = ndimage.gaussian_filter(cell, 2.5)
    if cx_guess is not None:
        c0 = int(max(0, cx_guess - 100))
        c1 = int(min(cell.shape[1], cx_guess + 100))
        sub = sm[:, c0:c1]
        jy, jx = np.unravel_index(np.argmax(sub), sub.shape)
        return float(jy), float(jx + c0), float(sub[jy, jx])
    jy, jx = np.unravel_index(np.argmax(sm), sm.shape)
    return float(jy), float(jx), float(sm[jy, jx])


def measure_run(name, reldir):
    files = sorted(glob.glob(os.path.join(ROOT, reldir, "*data.fits")))
    t0 = time.time()
    recs = []
    meta = read_header(files[0])
    exp = float(meta.get("EXPTIME", "0.001"))
    hdrl = hdr_len(files[0])

    got = 0
    for i, f in enumerate(files):
        hdr = read_header(f)
        ts = hdr.get("DATE-OBS")
        if ts is None:
            continue
        tmid = parse_t(ts) + exp / 2.0

        if got == 0:
            r0 = 0
            raw = read_rows(f, 0, NY)
        else:
            r0 = int(pred_y_cell * 2 - BAND / 2)
            r0 = max(0, min(NY - BAND, r0))
            r0 = r0 // 2 * 2
            raw = read_rows(f, r0, BAND)
        bandrow = r0
        cell = cell_sums(raw)
        if got == 0:
            gy, gx, pk = peak_in_band(cell)
        else:
            gy, gx, pk = peak_in_band(cell, cx_guess=pred_x_cell)
            gy += r0 // 2
        res = centroid(cell, r0 // 2, gy, gx)
        if res is None:
            continue
        # saturation / peak inside the 30-native-px aperture (raw band kept)
        ry0 = int(max(0, 2 * res["cy"] - 30 - bandrow))
        ry1 = int(min(raw.shape[0], 2 * res["cy"] + 30 - bandrow))
        rx0 = int(max(0, 2 * res["cx"] - 30))
        rx1 = int(min(NX, 2 * res["cx"] + 30))
        win = raw[ry0:ry1, rx0:rx1] if ry1 > ry0 else raw[0:0, 0:0]
        nsat = int((win >= 65520).sum()) if win.size else -1
        ap_peak = float(win.max()) if win.size else np.nan

        recs.append(
            dict(
                file=os.path.basename(f),
                t=tmid,
                x=2.0 * res["cx"] + 0.5,
                y=2.0 * res["cy"] + 0.5,
                flux=res["flux"],
                sky=res["sky"],
                noise=res["noise"],
                smpeak=pk,
                ap_peak=ap_peak,
                nsat=nsat,
                row0=bandrow,
            )
        )
        got += 1
        pred_x_cell = res["cx"]
        pred_y_cell = res["cy"]
        bandrow = r0

    return name, reldir, exp, recs, hdrl, time.time() - t0


def huber_fit(t, y, c=1.345, iters=80, tol=1e-12):
    A = np.column_stack([np.ones_like(t), t - t[0]])
    coef, *_ = np.linalg.lstsq(A, y, rcond=None)
    w = np.ones_like(t)
    s = 1.0
    for _ in range(iters):
        Aw = A * w[:, None]
        coef, *_ = np.linalg.lstsq(Aw, y * w, rcond=None)
        res = y - A @ coef
        s = 1.4826 * np.median(np.abs(res - np.median(res)))
        if s <= 0:
            break
        u = np.abs(res) / (c * s)
        wn = np.where(u <= 1.0, 1.0, 1.0 / np.maximum(u, 1e-12))
        if np.max(np.abs(wn - w)) < tol:
            w = wn
            break
        w = wn
    res = y - A @ coef
    try:
        cov = s * s * np.linalg.inv(A.T @ (A * w[:, None]))
    except np.linalg.LinAlgError:
        cov = np.full((2, 2), np.nan)
    return coef, res, s, w, cov


def efold_block(t, r):
    dt = np.median(np.diff(t))
    grid_dt = max(0.4, 6 * dt)
    g = np.arange(t[0], t[-1], grid_dt)
    if len(g) < 10:
        return 0.5
    rr = np.interp(g, t, r)
    rr = rr - rr.mean()
    denom = (rr * rr).sum()
    if denom <= 0:
        return 0.5
    for lag in range(1, len(rr) // 2):
        a = (rr[:-lag] * rr[lag:]).sum() / denom * len(rr) / (len(rr) - lag)
        if a < np.exp(-1.0):
            return max(0.4, lag * grid_dt)
    return len(rr) / 2 * grid_dt


def block_bootstrap(t, y, coef, block_samples, nrep, seed):
    rng = np.random.default_rng(seed)
    n = len(t)
    A = np.column_stack([np.ones_like(t), t - t[0]])
    res = y - A @ coef
    nb = int(np.ceil(n / block_samples))
    offs = np.arange(block_samples)
    sl = np.empty(nrep)
    for k in range(nrep):
        st = rng.integers(0, n, nb)
        idx = ((st[:, None] + offs[None, :]) % n).ravel()[:n]
        tt = t[idx]
        yy = A[idx] @ coef + res[idx]
        Ab = np.column_stack([np.ones(n), tt - t[0]])
        cb, *_ = np.linalg.lstsq(Ab, yy, rcond=None)
        sl[k] = cb[1]
    return sl


def main():
    out = {"runs": {}, "notes": []}
    allrecs = {}
    for name, reldir in RUNS:
        nm, rd, exp, recs, hdrl, dt = measure_run(name, reldir)
        allrecs[nm] = recs
        t = np.array([r["t"] for r in recs])
        x = np.array([r["x"] for r in recs])
        y = np.array([r["y"] for r in recs])
        o = np.argsort(t)
        t, x, y = t[o], x[o], y[o]
        span = t[-1] - t[0]
        cx, rx, sx, wx, cvx = huber_fit(t, x)
        cy_, ry, sy, wy, cvy = huber_fit(t, y)
        rr = np.hypot(rx, ry)
        vx, vy = float(cx[1]), float(cy_[1])
        # lag-1 residual correlation (alternation / high-frequency jitter marker)
        r1 = float(np.corrcoef(rr[:-1], rr[1:])[0, 1]) if len(rr) > 3 else np.nan
        entry = dict(
            dir=rd,
            header_bytes=hdrl,
            n_frames=len(recs),
            n_listed=len(glob.glob(os.path.join(ROOT, rd, "*data.fits"))),
            exptime_s=exp,
            t_first_utc=t[0],
            t_last_utc=t[-1],
            span_s=float(span),
            median_dt_s=float(np.median(np.diff(t))),
            max_dt_s=float(np.max(np.diff(t))),
            median_x_native=float(np.median(x)),
            median_y_native=float(np.median(y)),
            x_range_native=float(x.max() - x.min()),
            y_range_native=float(y.max() - y.min()),
            vx_native_px_per_s=vx,
            vy_native_px_per_s=vy,
            norm_native_px_per_s=float(np.hypot(vx, vy)),
            vx_se=float(np.sqrt(cvx[1, 1])),
            vy_se=float(np.sqrt(cvy[1, 1])),
            sigma_x_robust_native_px=sx,
            sigma_y_robust_native_px=sy,
            rms_x_native_px=float(np.sqrt(np.mean(rx ** 2))),
            rms_y_native_px=float(np.sqrt(np.mean(ry ** 2))),
            rms_radial_native_px=float(np.sqrt(np.mean(rr ** 2))),
            p95_radial_native_px=float(np.percentile(rr, 95)),
            resid_lag1_corr=r1,
            frac_huber_downweighted=float(np.mean(wx < 1.0)),
            median_flux_cell=float(np.median([r["flux"] for r in recs])),
            flux_min=float(min(r["flux"] for r in recs)),
            flux_max=float(max(r["flux"] for r in recs)),
            median_sky_cell=float(np.median([r["sky"] for r in recs])),
            median_noise_cell=float(np.median([r["noise"] for r in recs])),
            median_sm_peak=float(np.median([r["smpeak"] for r in recs])),
            max_ap_peak=float(np.max([r["ap_peak"] for r in recs])),
            max_nsat=int(np.max([r["nsat"] for r in recs])),
            wall_s=dt,
        )
        dtmed = float(np.median(np.diff(t)))
        blk = min(max(efold_block(t, rr), 0.5), span / 5.0)
        bs = max(2, int(round(blk / dtmed)))
        bx = block_bootstrap(t, x, cx, bs, 1000, 20261006)
        by = block_bootstrap(t, y, cy_, bs, 1000, 20261006)
        entry["block_s"] = blk
        entry["block_samples"] = bs
        entry["boot_nrep"] = 1000
        entry["vx_ci95"] = [float(np.percentile(bx, 2.5)), float(np.percentile(bx, 97.5))]
        entry["vy_ci95"] = [float(np.percentile(by, 2.5)), float(np.percentile(by, 97.5))]
        bn = np.hypot(bx, by)
        entry["norm_ci95"] = [float(np.percentile(bn, 2.5)), float(np.percentile(bn, 97.5))]
        out["runs"][nm] = entry
        print(
            f"{nm}: n={entry['n_frames']} hdr={hdrl} span={span:.3f}s "
            f"v=({vx:+.4f},{vy:+.4f}) px/s |v|={entry['norm_native_px_per_s']:.4f} "
            f"sig=({sx:.3f},{sy:.3f}) radRMS={entry['rms_radial_native_px']:.3f} "
            f"r1={r1:+.2f} block={blk:.2f}s wall={dt:.1f}s",
            flush=True,
        )

    init = ["initial-on-23h43m09s", "initial-on-23h45m32s"]
    post = ["post-on-23h48m15s", "post-on-23h49m00s"]
    pairs = []
    for a in init:
        for b in post:
            va = out["runs"][a]["norm_native_px_per_s"]
            vb = out["runs"][b]["norm_native_px_per_s"]
            ra = out["runs"][a]["rms_radial_native_px"]
            rb = out["runs"][b]["rms_radial_native_px"]
            pairs.append(
                dict(
                    initial=a,
                    post=b,
                    drift_initial=va,
                    drift_post=vb,
                    drift_diff=va - vb,
                    drift_ratio=vb / va,
                    rms_initial=ra,
                    rms_post=rb,
                    rms_diff=ra - rb,
                    rms_ratio=rb / ra,
                )
            )
    mi = float(np.mean([out["runs"][a]["norm_native_px_per_s"] for a in init]))
    mp = float(np.mean([out["runs"][b]["norm_native_px_per_s"] for b in post]))
    mri = float(np.mean([out["runs"][a]["rms_radial_native_px"] for a in init]))
    mrp = float(np.mean([out["runs"][b]["rms_radial_native_px"] for b in post]))
    out["pairings"] = pairs
    out["stage_means"] = dict(
        drift_initial=mi,
        drift_post=mp,
        drift_diff=mi - mp,
        drift_ratio=mp / mi,
        rms_initial=mri,
        rms_post=mrp,
        rms_diff=mri - mrp,
        rms_ratio=mrp / mri,
        n_drift_pairs_favouring_post=int(np.sum([p["drift_diff"] > 0 for p in pairs])),
        n_rms_pairs_favouring_post=int(np.sum([p["rms_diff"] > 0 for p in pairs])),
    )

    d = os.path.join(ROOT, "analysis/verification/short")
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "short_runs.json"), "w") as fh:
        json.dump(out, fh, indent=1)
    with open(os.path.join(d, "short_centroids.csv"), "w") as fh:
        fh.write("run,file,t_utc,x_native,y_native,flux_cell,sky_cell,noise_cell,sm_peak,ap_peak,nsat\n")
        for nm, r in allrecs.items():
            for q in r:
                fh.write(
                    f"{nm},{q['file']},{q['t']:.6f},{q['x']:.4f},{q['y']:.4f},"
                    f"{q['flux']:.1f},{q['sky']:.1f},{q['noise']:.1f},{q['smpeak']:.1f},"
                    f"{q['ap_peak']:.0f},{q['nsat']}\n"
                )
    print("\n=== stage means (equal weight over runs) ===")
    print(json.dumps(out["stage_means"], indent=1))
    print("\n=== pairings ===")
    for p in pairs:
        print(json.dumps(p))


if __name__ == "__main__":
    main()
