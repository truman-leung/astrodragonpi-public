#!/usr/bin/env python
"""Quick independent drift for D-ON-2 (repeat at the 4deg heading), thin wrapper over check_oct09 helpers.

60 samples; D2 vs D1 repeatability/shape; CONDITIONAL f using the OLDER D-OFF reference (~2.5 min gap, no fresh OFF);
cross-check of the conditional f table across all available pairs.

Run: uv run --no-project --with numpy==2.5.3 --with pillow==12.3.0 python quick_d2.py
"""
import json
import pathlib
import sys
from datetime import datetime, timedelta

import numpy as np

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import check_oct09 as c  # noqa: E402

BASE = c.BASE
REL = "tracking-D-ON-2/00h47m43s"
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


def half_split(points, seed):
    t = np.array(points["t"])
    x = np.array(points["x"])
    y = np.array(points["y"])
    h = len(t) // 2
    first = {"t": t[:h].tolist(), "x": x[:h].tolist(), "y": y[:h].tolist()}
    second = {"t": t[h:].tolist(), "x": x[h:].tolist(), "y": y[h:].tolist()}
    v1 = np.array([c.ts_fit(t[:h], x[:h])["slope"], c.ts_fit(t[:h], y[:h])["slope"]])
    v2 = np.array([c.ts_fit(t[h:], x[h:])["slope"], c.ts_fit(t[h:], y[h:])["slope"]])
    return {"first_vector_px_s": v1.tolist(), "second_vector_px_s": v2.tolist(),
            "rotation_deg": angle_deg(v1, v2),
            "vx_difference_ci95": diff_ci(boot_slope, seed, first, second, "x"),
            "vy_difference_ci95": diff_ci(boot_slope, seed + 2, first, second, "y")}


def f_boot_ci(Tp, Op, seed, n=1000):
    tt = np.array(Tp["t"])
    rng = np.random.default_rng(seed)
    vals = []
    for _ in range(n):
        it = rng.integers(0, len(tt), len(tt))
        io = rng.integers(0, len(Op["t"]), len(Op["t"]))
        if len(np.unique(tt[it])) < 3:
            continue
        T = np.array([c.theil_sen(tt[it], np.array(Tp["x"])[it]), c.theil_sen(tt[it], np.array(Tp["y"])[it])])
        Ot = np.array(Op["t"])[io]
        O = np.array([c.theil_sen(Ot, np.array(Op["x"])[io]), c.theil_sen(Ot, np.array(Op["y"])[io])])
        P = T - O
        dpp = float(np.dot(P, P))
        if dpp <= 0:
            continue
        vals.append(-float(np.dot(O, P)) / dpp)
    if len(vals) < 50:
        return None
    return [float(np.percentile(vals, 2.5)), float(np.percentile(vals, 97.5))]


def model(T, O):
    P = T - O
    f = -float(np.dot(O, P)) / float(np.dot(P, P))
    R = O + f * P
    return {"T": T.tolist(), "O": O.tolist(), "P": P.tolist(), "f": f, "R": R.tolist(),
            "norm_T": float(np.linalg.norm(T)), "norm_O": float(np.linalg.norm(O)),
            "norm_R": float(np.linalg.norm(R)), "norm_P": float(np.linalg.norm(P))}


def main():
    d = BASE / REL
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
           "norm_ci95": [float(v) for v in np.percentile(boot_norm_of(points, 20261010), [2.5, 97.5])],
           "scatter_x_y_px": [fx["residual_scatter"], fy["residual_scatter"]],
           "radial": radial_stats(t, x, y),
           "median_mw_x": float(np.median([r["mw_x"] for r in good])),
           "median_mw_y": float(np.median([r["mw_y"] for r in good])),
           "median_sat": float(np.median([r["sat"] for r in good])),
           "star_start_xy": [good[0]["x"], good[0]["y"]],
           "fit_points": points, "samples": rows,
           "half_split": half_split(points, 971)}
    print(f"D2-ON: used {len(good)} vx={res['vx_px_s']:.4f} vy={res['vy_px_s']:.4f} |v|={res['speed_px_s']:.4f} ci={res['norm_ci95']} "
          f"scatter=({res['scatter_x_y_px'][0]:.2f},{res['scatter_x_y_px'][1]:.2f}) radial_rms={res['radial']['radial_rms_px']:.2f} "
          f"mw=({res['median_mw_x']:.1f},{res['median_mw_y']:.1f}) sat={res['median_sat']:.0f} rot_half={res['half_split']['rotation_deg']:.1f}deg", flush=True)

    # stored references
    p_d = json.loads((HERE / "d_verification.json").read_text())
    p_c = json.loads((HERE / "c_verification.json").read_text())
    p_b2 = json.loads((HERE / "b2_verification.json").read_text())
    p_oct09 = json.loads((HERE / "oct09_verification.json").read_text())
    d1p = p_d["runs"]["D-ON"]["slopes"]["primary"]["fit_points"]
    doff = p_d["runs"]["D-OFF"]["slopes"]["primary"]
    d1v = np.array([p_d["runs"]["D-ON"]["slopes"]["primary"]["vx_px_s"], p_d["runs"]["D-ON"]["slopes"]["primary"]["vy_px_s"]])

    # D2 vs D1 repeatability/shape
    d2v = np.array([res["vx_px_s"], res["vy_px_s"]])
    d2_vs_d1 = {
        "norm_difference_ci95": diff_ci(boot_norm_of, 981, d1p, points),
        "vx_difference_ci95": diff_ci(boot_slope, 983, d1p, points, "x"),
        "vy_difference_ci95": diff_ci(boot_slope, 985, d1p, points, "y"),
        "angle_deg": angle_deg(d1v, d2v),
        "D1_norm_px_s": p_d["runs"]["D-ON"]["slopes"]["primary"]["speed_px_s"],
        "D2_norm_px_s": res["speed_px_s"],
        "D1_halves": p_d["runs"]["D-ON"]["slopes"]["primary"]["half_split"],
        "D2_halves": res["half_split"],
    }
    print("D2 vs D1:", json.dumps({k: v for k, v in d2_vs_d1.items() if k not in ("D1_halves",)}, indent=1))

    # CONDITIONAL f with the older D-OFF reference (no fresh OFF)
    f_d2 = model(d2v, np.array([doff["vx_px_s"], doff["vy_px_s"]]))
    f_d2["f_ci95_naive"] = f_boot_ci(points, doff["fit_points"], 991)
    f_d2["reference"] = "D-OFF 00h45m15s (older by ~2.5 min; conditional)"
    print("conditional f for D2 (older D-OFF ref):", json.dumps(f_d2, indent=1))

    # f table cross-check across all available pairs
    def vecp(dd, on, off):
        return (np.array([dd["runs"][on]["slopes"]["primary"]["vx_px_s"], dd["runs"][on]["slopes"]["primary"]["vy_px_s"]]),
                np.array([dd["runs"][off]["slopes"]["primary"]["vx_px_s"], dd["runs"][off]["slopes"]["primary"]["vy_px_s"]]))
    ftab = {}
    ftab["A1"] = model(*vecp(p_oct09, "A1-ON", "A1-OFF"))
    ftab["A2"] = model(*vecp(p_oct09, "A2-ON", "A2-OFF"))
    ftab["B1"] = model(*vecp(p_oct09, "B-ON", "B-OFF"))
    ftab["B2"] = model(*vecp(p_b2, "B2-ON", "B2-OFF"))
    ftab["C"] = model(*vecp(p_c, "C-ON", "C-OFF"))
    ftab["D"] = model(*vecp(p_d, "D-ON", "D-OFF"))
    ftab["D2"] = model(d2v, np.array([doff["vx_px_s"], doff["vy_px_s"]]))
    ftab["note"] = "B3 excluded (no matched OFF). All f are conditional single-run pixel-plane point estimates; Oct8 baseline 1.000 per parent context."
    print("f table:", json.dumps({k: (v if k == 'note' else round(v['f'], 4)) for k, v in ftab.items()}, indent=1))

    out = {"run": {"D2-ON": res}, "D2_vs_D1": d2_vs_d1, "conditional_f_D2_old_off": f_d2, "f_table": ftab,
           "context": {"no_fresh_off": "no D2 OFF exists; D-OFF 00h45m15s used only as a conditional older reference (~2.5 min gap)"}}
    (HERE / "d2_quick.json").write_text(json.dumps(out, indent=1, default=str))
    print("wrote", HERE / "d2_quick.json")


if __name__ == "__main__":
    main()
