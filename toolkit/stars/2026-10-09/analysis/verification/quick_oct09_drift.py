#!/usr/bin/env python
"""Quick independent ON/OFF drift estimate for the 2026-10-09 A-B-A experiment (7 short runs).

Streamlined precursor of check_oct09.py using the same decoding/centroid logic.
Long run 00h03m48s is intentionally excluded.
Writes quick_oct09_drift.json next to this file.

Run (pinned environment):
  uv run --no-project --with numpy==2.5.3 python quick_oct09_drift.py
"""
import json
import pathlib
from datetime import datetime, timedelta

import numpy as np

HERE = pathlib.Path(__file__).resolve().parent
BASE = HERE.parents[1]  # <root>/2026-10-09

RUNS = [
    ("A1-ON", "tracking-A-ON/00h11m08s"),
    ("A1-OFF-diag-54", "tracking-A-OFF/00h11m52s"),
    ("A1-OFF", "tracking-A-OFF/00h12m10s"),
    ("B-ON", "tracking-B-ON/00h14m29s"),
    ("B-OFF", "tracking-B-OFF/00h15m13s"),
    ("A2-ON", "tracking-A2-ON/00h17m21s"),
    ("A2-OFF", "tracking-A2-OFF/00h18m04s"),
]
N_SAMPLE = 30
SAT_LEVEL = 65520.0
SEED = 20261009
CONTEXT = {
    "experiment": "A-B-A heading experiment; A1=A baseline heading 1degN, B=2degN, A2=returned to the physical 1degN mark; no travel reset",
    "note": "long run tracking-on-long/00h03m48s excluded per instruction",
}

# Helpers are duplicated from quick_on_drift.py deliberately (standalone script).


def read_header(path):
    with open(path, "rb") as f:
        raw = b""
        end = None
        while end is None:
            blk = f.read(2880)
            if len(blk) < 2880:
                raise ValueError(f"truncated header: {path}")
            raw += blk
            cards = [raw[i:i + 80] for i in range(0, len(raw), 80)]
            for i, c in enumerate(cards):
                if c[:8].strip() == b"END":
                    end = i
                    break
    hbytes = ((end + 1) * 80 + 2879) // 2880 * 2880
    hdr = {}
    for c in cards[:end + 1]:
        if len(c) < 80 or c[8:10] != b"= ":
            continue
        key = c[:8].decode().strip()
        val = c[10:].decode("latin1").rstrip()
        if val.startswith("'"):
            j = val.find("'", 1)
            v = val[1:j] if j > 0 else val[1:]
        else:
            v = val.split("/")[0].strip()
        hdr[key] = v.strip()
    return hdr, hbytes


def read_frame(path, hdr, hbytes):
    nx = int(hdr["NAXIS1"])
    ny = int(hdr["NAXIS2"])
    with open(path, "rb") as f:
        f.seek(hbytes)
        buf = f.read(nx * ny * 2)
    a = np.frombuffer(buf, dtype=">i2").astype(np.float32).reshape(ny, nx)
    return a * float(hdr.get("BSCALE", 1.0)) + float(hdr.get("BZERO", 0.0))


def box_sum(a, k=5):
    p = np.pad(a, k // 2, mode="edge")
    c = p.cumsum(0).cumsum(1)
    c2 = np.pad(c, ((1, 0), (1, 0)))
    H, W = a.shape
    return c2[k:k + H, k:k + W] - c2[0:H, k:k + W] - c2[k:k + H, 0:W] + c2[0:H, 0:W]


def coarse_peak(a):
    h, w = a.shape
    hd, wd = h // 4, w // 4
    d = a[:hd * 4, :wd * 4].reshape(hd, 4, wd, 4).sum(axis=(1, 3))
    s = box_sum(d, 5) / 25.0
    iy, ix = np.unravel_index(int(np.argmax(s)), s.shape)
    return iy * 4 + 2.0, ix * 4 + 2.0


def measure(a, cy0, cx0, r_ap=40.0, r_in=55.0, r_out=75.0):
    H, W = a.shape
    R = int(np.ceil(r_out)) + 2
    y1 = max(0, int(np.floor(cy0)) - R)
    y2 = min(H, int(np.ceil(cy0)) + R + 1)
    x1 = max(0, int(np.floor(cx0)) - R)
    x2 = min(W, int(np.ceil(cx0)) + R + 1)
    cut = a[y1:y2, x1:x2].astype(np.float64)
    yy, xx = np.mgrid[y1:y2, x1:x2]
    dist0 = np.hypot(yy - cy0, xx - cx0)
    ring = cut[(dist0 >= r_in) & (dist0 <= r_out)]
    bg = float(np.median(ring)) if ring.size >= 50 else float(np.median(cut))
    mad = float(np.median(np.abs(ring - bg))) if ring.size >= 50 else 0.0
    noise = 1.4826 * mad
    w = np.maximum(cut - bg, 0.0)
    cy, cx = float(cy0), float(cx0)
    step = np.inf
    for it in range(15):
        dd = np.hypot(yy - cy, xx - cx)
        Wt = np.where(dd <= r_ap, w, 0.0)
        S = Wt.sum()
        if S <= 0:
            return None
        ncy = float((Wt * yy).sum() / S)
        ncx = float((Wt * xx).sum() / S)
        step = float(np.hypot(ncy - cy, ncx - cx))
        cy, cx = ncy, ncx
        if step < 0.01:
            break
    dd = np.hypot(yy - cy, xx - cx)
    Wt = np.where(dd <= r_ap, w, 0.0)
    S = float(Wt.sum())
    var_y = float((Wt * yy * yy).sum() / S) - cy * cy
    var_x = float((Wt * xx * xx).sum() / S) - cx * cx
    peak = float(cut.max())
    edge = (y1 == 0) or (x1 == 0) or (y2 == H) or (x2 == W)
    valid = (S > 0) and (noise > 0) and (peak > bg + 5 * noise) and (ring.size >= 50)
    return {
        "y": cy, "x": cx, "bg": bg, "noise": noise, "flux": S, "peak": peak,
        "sat": int((cut >= SAT_LEVEL).sum()),
        "fwhm_x": 2.3548 * np.sqrt(max(var_x, 0.0)),
        "fwhm_y": 2.3548 * np.sqrt(max(var_y, 0.0)),
        "edge": bool(edge), "valid": bool(valid),
    }


def theil_sen(t, v):
    dt = t[:, None] - t[None, :]
    dv = v[:, None] - v[None, :]
    iu = np.triu_indices(len(t), 1)
    m = np.abs(dt[iu]) > 1e-9
    return float(np.median(dv[iu][m] / dt[iu][m]))


def ts_line_residuals(t, v):
    s = theil_sen(t, v)
    b = float(np.median(v - s * t))
    res = v - (s * t + b)
    sc = 1.4826 * float(np.median(np.abs(res - np.median(res))))
    return s, b, res, sc


def boot_ci(t, v, n=1000, seed=SEED):
    rng = np.random.default_rng(seed)
    vals = []
    N = len(t)
    for _ in range(n):
        idx = rng.integers(0, N, N)
        if len(np.unique(t[idx])) < 3:
            continue
        vals.append(theil_sen(t[idx], v[idx]))
    if len(vals) < 50:
        return None
    lo, hi = np.percentile(vals, [2.5, 97.5])
    return [float(lo), float(hi)]


def boot_norm_ci(t, x, y, n=1000, seed=SEED):
    rng = np.random.default_rng(seed)
    vals = []
    N = len(t)
    for _ in range(n):
        idx = rng.integers(0, N, N)
        if len(np.unique(t[idx])) < 3:
            continue
        vals.append(float(np.hypot(theil_sen(t[idx], x[idx]), theil_sen(t[idx], y[idx]))))
    if len(vals) < 50:
        return None
    lo, hi = np.percentile(vals, [2.5, 97.5])
    return [float(lo), float(hi)]


def main():
    out = {"experiment": CONTEXT, "runs": {}, "command": "uv run --no-project --with numpy==2.5.3 python quick_oct09_drift.py"}
    for tag, rel in RUNS:
        d = BASE / rel
        files = sorted(d.glob("*.fits"), key=lambda p: int(p.name.split("__")[1]))
        headers = []
        for p in files:
            hdr, hbytes = read_header(p)
            headers.append((p, hdr, hbytes))
        headers.sort(key=lambda x: datetime.fromisoformat(x[1]["DATE-OBS"]))
        n = len(headers)
        idx = sorted(set(int(round(i)) for i in np.linspace(0, n - 1, N_SAMPLE)))
        t0 = datetime.fromisoformat(headers[0][1]["DATE-OBS"])
        rows = []
        for k in idx:
            p, hdr, hbytes = headers[k]
            exptime = float(hdr["EXPTIME"])
            tmid = datetime.fromisoformat(hdr["DATE-OBS"]) + timedelta(seconds=exptime / 2)
            a = read_frame(p, hdr, hbytes)
            cy0, cx0 = coarse_peak(a)
            m = measure(a, cy0, cx0)
            row = {"frame": int(p.name.split("__")[1]), "date_obs": hdr["DATE-OBS"],
                   "t_rel_s": (tmid - t0).total_seconds(), "gain": hdr["GAIN"], "offset": hdr["OFFSET"]}
            if m is None:
                row["valid"] = False
            else:
                m["valid"] = m["valid"] and not m["edge"]
                row.update(m)
                row["coarse_y"], row["coarse_x"] = cy0, cx0
            rows.append(row)
        good = [r for r in rows if r.get("valid")]
        res = {"n_frames": n, "n_sampled": len(rows), "n_used": len(good),
               "gain": headers[0][1]["GAIN"], "offset": headers[0][1]["OFFSET"],
               "span_s": (datetime.fromisoformat(headers[-1][1]["DATE-OBS"]) - t0).total_seconds(),
               "samples": rows}
        if len(good) >= 5:
            t = np.array([r["t_rel_s"] for r in good])
            x = np.array([r["x"] for r in good])
            y = np.array([r["y"] for r in good])
            sx, bx, rx, scx = ts_line_residuals(t, x)
            sy, by, ry, scy = ts_line_residuals(t, y)
            res.update({
                "vx_px_s": sx, "vy_px_s": sy,
                "vx_ci95": boot_ci(t, x), "vy_ci95": boot_ci(t, y),
                "norm_ci95": boot_norm_ci(t, x, y),
                "speed_px_s": float(np.hypot(sx, sy)),
                "angle_deg_screen_y_down": float(np.degrees(np.arctan2(sy, sx))),
                "x_scatter_robust_px": scx, "y_scatter_robust_px": scy,
                "x_scatter_rms_px": float(np.sqrt((rx ** 2).mean())),
                "y_scatter_rms_px": float(np.sqrt((ry ** 2).mean())),
                "max_abs_resid_px": float(max(np.abs(rx).max(), np.abs(ry).max())),
                "median_sat": float(np.median([r["sat"] for r in good])),
                "median_fwhm_x": float(np.median([r["fwhm_x"] for r in good])),
                "median_fwhm_y": float(np.median([r["fwhm_y"] for r in good])),
            })
        out["runs"][tag] = res
        print(f"{tag}: n={n} used={len(good)} vx={res.get('vx_px_s')} vy={res.get('vy_px_s')} |v|={res.get('speed_px_s')} "
              f"px/s  ci_norm={res.get('norm_ci95')}  scatter=({res.get('x_scatter_robust_px')},{res.get('y_scatter_robust_px')}) "
              f"fwhm=({res.get('median_fwhm_x')},{res.get('median_fwhm_y')}) sat={res.get('median_sat')}", flush=True)
    # experiment comparison summary
    def vec(tag):
        r = out["runs"][tag]
        return np.array([r["vx_px_s"], r["vy_px_s"]])
    if all(v.get("speed_px_s") for v in out["runs"].values()):
        a1, b, a2 = vec("A1-ON"), vec("B-ON"), vec("A2-ON")
        ang = lambda u, v: float(np.degrees(np.arccos(np.clip(np.dot(u, v) / (np.linalg.norm(u) * np.linalg.norm(v)), -1, 1))))
        out["comparison"] = {
            "speed_A1": float(np.linalg.norm(a1)), "speed_B": float(np.linalg.norm(b)), "speed_A2": float(np.linalg.norm(a2)),
            "B_over_A1": float(np.linalg.norm(b) / np.linalg.norm(a1)), "B_over_A2": float(np.linalg.norm(b) / np.linalg.norm(a2)),
            "angle_A1_vs_A2_deg": ang(a1, a2), "angle_A1_vs_B_deg": ang(a1, b), "angle_A2_vs_B_deg": ang(a2, b),
            "A1_vx_ci": out["runs"]["A1-ON"]["vx_ci95"], "B_vx_ci": out["runs"]["B-ON"]["vx_ci95"], "A2_vx_ci": out["runs"]["A2-ON"]["vx_ci95"],
            "A1_vy_ci": out["runs"]["A1-ON"]["vy_ci95"], "B_vy_ci": out["runs"]["B-ON"]["vy_ci95"], "A2_vy_ci": out["runs"]["A2-ON"]["vy_ci95"],
            "A1_norm_ci": out["runs"]["A1-ON"]["norm_ci95"], "B_norm_ci": out["runs"]["B-ON"]["norm_ci95"], "A2_norm_ci": out["runs"]["A2-ON"]["norm_ci95"],
        }
        print("comparison:", json.dumps(out["comparison"], indent=1))
    with open(HERE / "quick_oct09_drift.json", "w") as f:
        json.dump(out, f, indent=1, default=str)
    print("wrote", HERE / "quick_oct09_drift.json")


if __name__ == "__main__":
    main()
