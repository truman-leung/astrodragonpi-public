#!/usr/bin/env python
"""Quick independent drift for the second new-epoch ON run (D-speed-ON2), thin wrapper over ../check_oct09 helpers.

60 samples; ON2 vs ON1 within-epoch comparison; conditional f using the OLDER OFF 01h02m32s (~3 min gap);
OFF-direction comparison; corrections to earlier freeform wording.

Run: uv run --no-project --with numpy==2.5.3 --with pillow==12.3.0 python quick_speed2.py
"""
import json
import pathlib
import sys
from datetime import datetime, timedelta

import numpy as np

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import check_oct09 as c  # noqa: E402

BASE = c.BASE
REL = "tracking-D-speed-ON2/01h05m34s"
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
           "norm_ci95": [float(v) for v in np.percentile(boot_norm_of(points, 1401), [2.5, 97.5])],
           "scatter_x_y_px": [fx["residual_scatter"], fy["residual_scatter"]],
           "radial": radial_stats(t, x, y),
           "median_mw_x": float(np.median([r["mw_x"] for r in good])),
           "median_mw_y": float(np.median([r["mw_y"] for r in good])),
           "median_sat": float(np.median([r["sat"] for r in good])),
           "star_start_xy": [good[0]["x"], good[0]["y"]],
           "half_split": half_split(points, 1403),
           "fit_points": points, "samples": rows}
    print(f"ON2: used {len(good)} vx={res['vx_px_s']:.4f} vy={res['vy_px_s']:.4f} |v|={res['speed_px_s']:.4f} ci={res['norm_ci95']} "
          f"scatter=({res['scatter_x_y_px'][0]:.2f},{res['scatter_x_y_px'][1]:.2f}) radial_rms={res['radial']['radial_rms_px']:.2f} "
          f"mw=({res['median_mw_x']:.1f},{res['median_mw_y']:.1f}) sat={res['median_sat']:.0f} rot_half={res['half_split']['rotation_deg']:.1f}deg", flush=True)

    prev = json.loads((HERE / "speed_quick.json").read_text())
    on1p = prev["runs"]["D-speed-ON"]["fit_points"]
    on1v = np.array([prev["runs"]["D-speed-ON"]["vx_px_s"], prev["runs"]["D-speed-ON"]["vy_px_s"]])
    on2v = np.array([res["vx_px_s"], res["vy_px_s"]])
    offv = np.array([prev["runs"]["D-speed-OFF"]["vx_px_s"], prev["runs"]["D-speed-OFF"]["vy_px_s"]])
    try:
        prev_full = json.loads((HERE / "speed_verification.json").read_text())
        on1_halves = prev_full["runs"]["D-speed-ON"]["slopes"]["primary"]["half_split"]
    except Exception:  # noqa: BLE001
        on1_halves = None
    on2_vs_on1 = {
        "norm_difference_ci95": diff_ci(boot_norm_of, 1411, on1p, points),
        "vx_difference_ci95": diff_ci(boot_slope, 1413, on1p, points, "x"),
        "vy_difference_ci95": diff_ci(boot_slope, 1415, on1p, points, "y"),
        "angle_deg": angle_deg(on1v, on2v),
        "ON1_norm_px_s": prev["runs"]["D-speed-ON"]["speed_px_s"],
        "ON2_norm_px_s": res["speed_px_s"],
        "ON1_halves": on1_halves,
        "ON2_halves": res["half_split"],
    }
    f_on2 = model(on2v, offv)
    f_on2["reference"] = "older OFF 01h02m32s (~3 min gap; conditional older reference only)"
    d_old = json.loads((HERE.parent / "d_verification.json").read_text())
    old_off = np.array([d_old["runs"]["D-OFF"]["slopes"]["primary"]["vx_px_s"], d_old["runs"]["D-OFF"]["slopes"]["primary"]["vy_px_s"]])
    off_compare = {"old_D_OFF": old_off.tolist(), "new_D_speed_OFF": offv.tolist(),
                   "angle_deg": angle_deg(old_off, offv),
                   "note": "norm similar (~23.4 px/s) but direction differs; camera/geometry basis may have changed with the reset"}
    corrections = {
        "vy_sign": "screen Y is DOWN, so ON vy=-2.95 px/s means the star drifts UP on screen (my earlier freeform 'left/down' wording was wrong; only the sign language was wrong, the numbers stand)",
        "off_direction": "the new-epoch OFF direction is NOT identical to the pre-reset D OFF: ~8 deg apart in the image plane; norm alone is similar",
        "no_absolute_axis_claim": "no absolute/compass-axis or 'structural' certainty is asserted; statements are pixel-plane observations only",
    }
    out = {"run": {"D-speed-ON2": res}, "ON2_vs_ON1": on2_vs_on1, "conditional_f_ON2_old_off": f_on2,
           "off_direction_comparison": off_compare, "corrections": corrections}
    print("ON2 vs ON1:", json.dumps({k: v for k, v in on2_vs_on1.items() if k not in ("ON1_halves",)}, indent=1))
    print("conditional f ON2 (older OFF):", json.dumps(f_on2, indent=1))
    print("OFF direction compare:", json.dumps(off_compare, indent=1))
    (HERE / "speed2_quick.json").write_text(json.dumps(out, indent=1, default=str))
    print("wrote", HERE / "speed2_quick.json")


if __name__ == "__main__":
    main()
