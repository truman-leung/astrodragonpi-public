#!/usr/bin/env python
"""Quick independent check for the original-speed restoration trial (D heading, 191100 restored).

Three runs: ON, OFF (shared reference), ON2. Thin wrapper over ../check_oct09 helpers.
60 samples/run; rates + CIs + scatter/radial; f vs shared OFF with shared-OFF covariance noted;
scalar comparisons vs the 175812 post-reset epoch and the pre-reset D runs (separate context).

Run: uv run --no-project --with numpy==2.5.3 --with pillow==12.3.0 python quick_origspd.py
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
RUNS = [("orig-ON", "tracking-D-origspd-ON/01h22m24s"),
        ("orig-OFF", "tracking-D-origspd-off/01h23m09s"),
        ("orig-ON2", "tracking-D-origspd-on2/01h24m24s")]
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


def boot_slope(points, axis, seed, n=1000):
    t = np.array(points["t"])
    v = np.array(points[axis])
    rng = np.random.default_rng(seed)
    vals = []
    for _ in range(n):
        ix = rng.integers(0, len(t), len(t))
        if len(np.unique(t[ix])) < 3:
            continue
        vals.append(c.theil_sen(t[ix], v[ix]))
    return np.array(vals)


def boot_norm_of(points, seed):
    return c.boot_norm_dist(np.array(points["t"]), np.array(points["x"]), np.array(points["y"]), 1000, seed)


def diff_ci(fn, seed, a, b, *args):
    da = fn(a, *args, seed)
    db = fn(b, *args, seed + 1)
    m = min(len(da), len(db))
    d = db[:m] - da[:m]
    return [float(np.percentile(d, 2.5)), float(np.percentile(d, 97.5))]


def angle_deg(u, v):
    return float(np.degrees(np.arccos(np.clip(float(np.dot(u, v) / (np.linalg.norm(u) * np.linalg.norm(v))), -1, 1))))


def f_of(T, O):
    P = T - O
    dpp = float(np.dot(P, P))
    if dpp <= 0:
        return float("nan")
    return -float(np.dot(O, P)) / dpp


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
        res = {"n_frames": n, "n_used": len(good),
               "vx_px_s": fx["slope"], "vy_px_s": fy["slope"],
               "speed_px_s": float(np.hypot(fx["slope"], fy["slope"])),
               "vx_ci95": c.boot_ci(t, x), "vy_ci95": c.boot_ci(t, y),
               "norm_ci95": [float(v) for v in np.percentile(boot_norm_of(points, 1500), [2.5, 97.5])],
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

    T1 = np.array([out["runs"]["orig-ON"]["vx_px_s"], out["runs"]["orig-ON"]["vy_px_s"]])
    T2 = np.array([out["runs"]["orig-ON2"]["vx_px_s"], out["runs"]["orig-ON2"]["vy_px_s"]])
    O = np.array([out["runs"]["orig-OFF"]["vx_px_s"], out["runs"]["orig-OFF"]["vy_px_s"]])
    # f per ON with shared-OFF covariance preserved in the joint bootstrap
    bO = boot_vec(out["runs"]["orig-OFF"]["fit_points"], 1501)
    bT1 = boot_vec(out["runs"]["orig-ON"]["fit_points"], 1502)
    bT2 = boot_vec(out["runs"]["orig-ON2"]["fit_points"], 1503)
    m = min(len(bO), len(bT1), len(bT2))
    f1s = np.array([f_of(bT1[i], bO[i]) for i in range(m)])
    f2s = np.array([f_of(bT2[i], bO[i]) for i in range(m)])
    model = {}
    for name, T, fs in (("orig-ON", T1, f1s), ("orig-ON2", T2, f2s)):
        f = f_of(T, O)
        P = T - O
        R = O + f * P
        model[name] = {"f": f, "f_ci95_naive_shared_off": [float(np.percentile(fs, 2.5)), float(np.percentile(fs, 97.5))],
                       "T": T.tolist(), "O": O.tolist(), "P": P.tolist(), "R": R.tolist(),
                       "norm_T_px_s": float(np.linalg.norm(T)), "norm_O_px_s": float(np.linalg.norm(O)),
                       "norm_R_px_s": float(np.linalg.norm(R)),
                       "reduction_percent": float(100 * (1 - np.linalg.norm(T) / np.linalg.norm(O))),
                       "dot_R_P_check": float(np.dot(R, P))}
    df = f2s - f1s
    comp = {
        "ON2_minus_ON_norm_ci95": diff_ci(boot_norm_of, 1511, out["runs"]["orig-ON"]["fit_points"], out["runs"]["orig-ON2"]["fit_points"]),
        "angle_ON_vs_ON2_deg": angle_deg(T1, T2),
        "f2_minus_f1_ci95_shared_off": [float(np.percentile(df, 2.5)), float(np.percentile(df, 97.5))],
        "residual_direction_angles_vs_OFF_deg": {"ON": angle_deg(T1, O), "ON2": angle_deg(T2, O)},
    }
    print("models:", json.dumps(model, indent=1))
    print("comparisons:", json.dumps(comp, indent=1))

    # scalar comparison with the prior epochs (separate context)
    ctx = {}
    try:
        sp = json.loads((HERE.parent / "speed_epoch" / "speed_verification.json").read_text())
        sp2 = json.loads((HERE.parent / "speed_epoch" / "speed2_verification.json").read_text())
        ctx = {
            "postreset_175812_ON_norms_px_s": [sp["runs"]["D-speed-ON"]["slopes"]["primary"]["speed_px_s"],
                                               sp2["runs"]["D-speed-ON2"]["slopes"]["primary"]["speed_px_s"]],
            "postreset_175812_OFF_norm_px_s": sp["runs"]["D-speed-OFF"]["slopes"]["primary"]["speed_px_s"],
            "postreset_175812_f": [sp["new_epoch_pair_model"]["f"], sp2["conditional_f_ON2_old_off"]["f"]],
            "restored_ON_norms_px_s": [out["runs"]["orig-ON"]["speed_px_s"], out["runs"]["orig-ON2"]["speed_px_s"]],
            "restored_OFF_norm_px_s": out["runs"]["orig-OFF"]["speed_px_s"],
            "prereset_D_ON_norms_px_s": [json.loads((HERE.parent / "d_verification.json").read_text())["runs"]["D-ON"]["slopes"]["primary"]["speed_px_s"],
                                         json.loads((HERE.parent / "d2_verification.json").read_text())["runs"]["D2-ON"]["slopes"]["primary"]["speed_px_s"]],
            "note": "SCALAR ONLY across epochs; resets/camera/re-acquisition confound comparisons; separation of speed from geometry is not possible",
        }
    except Exception as e:  # noqa: BLE001
        ctx = {"error": str(e)}
    out["scalar_context"] = ctx
    print("scalar context:", json.dumps(ctx, indent=1))
    (HERE / "origspd_quick.json").write_text(json.dumps(out, indent=1, default=str))
    print("wrote", HERE / "origspd_quick.json")


if __name__ == "__main__":
    main()
