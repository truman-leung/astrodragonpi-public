#!/usr/bin/env python
"""Quick independent drift for the NEW-EPOCH D-speed ON/OFF pair, thin wrapper over check_oct09 helpers.

60 spread samples per run; vx/vy/norm + CIs, radial residual RMS, tracking reduction
100*(1-|T|/|O|) from the fresh matched pair, conditional f = -(O.P)/(P.P) with |R|,
source/morphology check. Prior-epoch comparisons are SCALAR ONLY (reset/camera confounded).

Run: uv run --no-project --with numpy==2.5.3 --with pillow==12.3.0 python quick_speed.py
"""
import json
import pathlib
import sys
from datetime import datetime, timedelta

import numpy as np

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))  # verification dir containing check_oct09.py
import check_oct09 as c  # noqa: E402

BASE = c.BASE
RUNS = [("D-speed-ON", "tracking-D-speed-ON/01h01m48s"), ("D-speed-OFF", "tracking-D-speed-OFF/01h02m32s")]
N_SAMPLE = 60


def radial_stats(t, x, y):
    fx = c.ts_fit(t, x)
    fy = c.ts_fit(t, y)
    rx = x - (fx["slope"] * t + fx["intercept"])
    ry = y - (fy["slope"] * t + fy["intercept"])
    r = np.hypot(rx, ry)
    return {"radial_robust_px": float(1.4826 * np.median(np.abs(r - np.median(r)))),
            "radial_rms_px": float(np.sqrt((r ** 2).mean())),
            "radial_p95_px": float(np.percentile(r, 95))}


def boot_vec(points, seed, n=1000):
    t = np.array(points["t"])
    x = np.array(points["x"])
    y = np.array(points["y"])
    rng = np.random.default_rng(seed)
    vs = []
    for _ in range(n):
        ix = rng.integers(0, len(t), len(t))
        if len(np.unique(t[ix])) < 3:
            continue
        vs.append([c.theil_sen(t[ix], x[ix]), c.theil_sen(t[ix], y[ix])])
    return np.array(vs)


def main():
    out = {"runs": {}}
    for tag, rel in RUNS:
        d = BASE / rel
        files = sorted(d.glob("*.fits"), key=lambda p: int(p.name.split("__")[1]))
        headers = [(p, *c.read_header(p)) for p in files]
        headers.sort(key=lambda x: datetime.fromisoformat(x[1]["DATE-OBS"]))
        n = len(headers)
        idx = sorted(set(int(round(i)) for i in np.linspace(0, n - 1, N_SAMPLE)))
        t0 = datetime.fromisoformat(headers[0][1]["DATE-OBS"])
        rows = []
        for k in idx:
            p, hdr, hbytes = headers[k]
            tmid = datetime.fromisoformat(hdr["DATE-OBS"]) + timedelta(seconds=float(hdr["EXPTIME"]) / 2)
            a = c.read_frame(p, hdr, hbytes)
            cy0, cx0, dcell, s = c.coarse_peak(a)
            m = c.measure(a, cy0, cx0)
            row = {"frame": int(p.name.split("__")[1]), "t_rel_s": (tmid - t0).total_seconds(), "date_obs": hdr["DATE-OBS"]}
            if m and m["valid"] and not m["near_edge"]:
                row.update({"valid": True, "x": m["x"], "y": m["y"], "sat": m["sat_count"],
                            "mw_x": m["fwhm_x"], "mw_y": m["fwhm_y"], "peak": m["peak"], "bg": m["bg"]})
            else:
                row["valid"] = False
            rows.append(row)
        good = [r for r in rows if r["valid"]]
        t = np.array([r["t_rel_s"] for r in good])
        x = np.array([r["x"] for r in good])
        y = np.array([r["y"] for r in good])
        fx = c.ts_fit(t, x)
        fy = c.ts_fit(t, y)
        points = {"t": t.tolist(), "x": x.tolist(), "y": y.tolist()}
        res = {"n_frames": n, "n_used": len(good), "date_obs_first": headers[0][1]["DATE-OBS"],
               "vx_px_s": fx["slope"], "vy_px_s": fy["slope"],
               "speed_px_s": float(np.hypot(fx["slope"], fy["slope"])),
               "vx_ci95": c.boot_ci(t, x), "vy_ci95": c.boot_ci(t, y),
               "norm_ci95": [float(v) for v in np.percentile(c.boot_norm_dist(t, x, y), [2.5, 97.5])],
               "scatter_x_y_px": [fx["residual_scatter"], fy["residual_scatter"]],
               "radial": radial_stats(t, x, y),
               "median_mw_x": float(np.median([r["mw_x"] for r in good])),
               "median_mw_y": float(np.median([r["mw_y"] for r in good])),
               "median_sat": float(np.median([r["sat"] for r in good])),
               "star_start_xy": [good[0]["x"], good[0]["y"]],
               "fit_points": points, "samples": rows}
        out["runs"][tag] = res
        print(f"{tag}: used {len(good)} vx={res['vx_px_s']:.4f} vy={res['vy_px_s']:.4f} |v|={res['speed_px_s']:.4f} "
              f"ci={res['norm_ci95']} scatter=({res['scatter_x_y_px'][0]:.2f},{res['scatter_x_y_px'][1]:.2f}) "
              f"radial_rms={res['radial']['radial_rms_px']:.2f} mw=({res['median_mw_x']:.1f},{res['median_mw_y']:.1f}) sat={res['median_sat']:.0f}", flush=True)

    # fresh matched-pair metrics (within the new epoch only)
    Tp = out["runs"]["D-speed-ON"]["fit_points"]
    Op = out["runs"]["D-speed-OFF"]["fit_points"]
    Tv = np.array([out["runs"]["D-speed-ON"]["vx_px_s"], out["runs"]["D-speed-ON"]["vy_px_s"]])
    Ov = np.array([out["runs"]["D-speed-OFF"]["vx_px_s"], out["runs"]["D-speed-OFF"]["vy_px_s"]])
    P = Tv - Ov
    f = -float(np.dot(Ov, P)) / float(np.dot(P, P))
    R = Ov + f * P
    reduction = float(100 * (1 - np.linalg.norm(Tv) / np.linalg.norm(Ov)))
    # bootstrap CI for f and reduction using both runs' resamples
    bT = boot_vec(Tp, 1201)
    bO = boot_vec(Op, 1202)
    m = min(len(bT), len(bO))
    fs = []
    reds = []
    for i in range(m):
        p = bT[i] - bO[i]
        dpp = float(np.dot(p, p))
        if dpp <= 0:
            continue
        fs.append(-float(np.dot(bO[i], p)) / dpp)
        nt = float(np.linalg.norm(bT[i]))
        no = float(np.linalg.norm(bO[i]))
        if no > 0:
            reds.append(100 * (1 - nt / no))
    f_ci = [float(np.percentile(fs, 2.5)), float(np.percentile(fs, 97.5))]
    red_ci = [float(np.percentile(reds, 2.5)), float(np.percentile(reds, 97.5))]
    pair = {"T": Tv.tolist(), "O": Ov.tolist(), "P": P.tolist(), "f": f, "f_ci95_naive": f_ci,
            "R": R.tolist(), "norm_T_px_s": float(np.linalg.norm(Tv)), "norm_O_px_s": float(np.linalg.norm(Ov)),
            "norm_P_px_s": float(np.linalg.norm(P)), "norm_R_px_s": float(np.linalg.norm(R)),
            "reduction_percent": reduction, "reduction_ci95_naive": red_ci,
            "dot_R_P_check": float(np.dot(R, P))}
    out["new_epoch_pair_model"] = pair
    print("new-epoch pair:", json.dumps(pair, indent=1))

    # scalar-only comparison with the prior epoch (reset/camera confounded; no vector subtraction across epochs)
    prior = {}
    try:
        d1 = json.loads((HERE.parent / "d_verification.json").read_text())["runs"]["D-ON"]["slopes"]["primary"]["speed_px_s"]
        d2 = json.loads((HERE.parent / "d2_verification.json").read_text())["runs"]["D2-ON"]["slopes"]["primary"]["speed_px_s"]
        prior = {"prior_D1_ON_norm_px_s": d1, "prior_D2_ON_norm_px_s": d2,
                 "new_ON_norm_px_s": out["runs"]["D-speed-ON"]["speed_px_s"],
                 "note": "SCALAR ONLY; the platform travel was physically reset and the camera USB was reconnected between epochs, so the speed change cannot be isolated from the reset"}
        print("prior-epoch scalar context:", json.dumps(prior, indent=1))
    except Exception as e:  # noqa: BLE001
        prior = {"error": str(e)}
    out["prior_epoch_scalar_context"] = prior

    (HERE / "speed_quick.json").write_text(json.dumps(out, indent=1, default=str))
    print("wrote", HERE / "speed_quick.json")


if __name__ == "__main__":
    main()
