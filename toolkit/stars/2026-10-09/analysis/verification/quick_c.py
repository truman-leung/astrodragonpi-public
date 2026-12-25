#!/usr/bin/env python
"""Quick independent drift for the C trial (displayed 3degN) ON+OFF, thin wrapper over check_oct09 helpers.

60 spread samples per run; full-run slopes, per-axis + radial residual scatter,
half-split rotation, comparisons vs stored B3/B2/B1/A2/A1 points.

Run: uv run --no-project --with numpy==2.5.3 --with pillow==12.3.0 python quick_c.py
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
RUNS = [("C-ON", "tracking-C-ON/00h36m32s"), ("C-OFF", "tracking-C-OFF/00h37m21s")]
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
            "first_norm_px_s": float(np.linalg.norm(v1)), "second_norm_px_s": float(np.linalg.norm(v2)),
            "rotation_deg": angle_deg(v1, v2),
            "vx_difference_ci95": diff_ci(boot_slope, seed, first, second, "x"),
            "vy_difference_ci95": diff_ci(boot_slope, seed + 2, first, second, "y")}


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
               "norm_ci95": [float(v) for v in np.percentile(boot_norm_of(points, 20261009), [2.5, 97.5])],
               "scatter_x_y_px": [fx["residual_scatter"], fy["residual_scatter"]],
               "radial": radial_stats(t, x, y),
               "median_mw_x": float(np.median([r["mw_x"] for r in good])),
               "median_mw_y": float(np.median([r["mw_y"] for r in good])),
               "median_sat": float(np.median([r["sat"] for r in good])),
               "star_start_xy": [good[0]["x"], good[0]["y"]],
               "fit_points": points, "samples": rows,
               "half_split": half_split(points, 931 if tag == "C-ON" else 941)}
        out["runs"][tag] = res
        print(f"{tag}: used {len(good)} vx={res['vx_px_s']:.4f} vy={res['vy_px_s']:.4f} |v|={res['speed_px_s']:.4f} "
              f"ci={res['norm_ci95']} scatter=({res['scatter_x_y_px'][0]:.2f},{res['scatter_x_y_px'][1]:.2f}) "
              f"radial(rms,rob95,p95)=({res['radial']['radial_rms_px']:.2f},{res['radial']['radial_robust_px']:.2f},{res['radial']['radial_p95_px']:.2f}) "
              f"mw=({res['median_mw_x']:.1f},{res['median_mw_y']:.1f}) sat={res['median_sat']:.0f} "
              f"rot_half={res['half_split']['rotation_deg']:.1f}deg", flush=True)

    refs = {}
    p_oct09 = json.loads((HERE / "oct09_verification.json").read_text())
    refs["B1"] = p_oct09["runs"]["B-ON"]["slopes"]["primary"]["fit_points"]
    refs["A2"] = p_oct09["runs"]["A2-ON"]["slopes"]["primary"]["fit_points"]
    refs["A1"] = p_oct09["runs"]["A1-ON"]["slopes"]["primary"]["fit_points"]
    refs["B2"] = json.loads((HERE / "b2_verification.json").read_text())["runs"]["B2-ON"]["slopes"]["primary"]["fit_points"]
    refs["B3"] = json.loads((HERE / "b3_verification.json").read_text())["runs"]["B3-ON"]["slopes"]["primary"]["fit_points"]
    cp = out["runs"]["C-ON"]["fit_points"]
    comp = {}
    for i, (name, refp) in enumerate(refs.items()):
        seed0 = 960 + 20 * i
        rv = np.array([c.ts_fit(np.array(refp["t"]), np.array(refp["x"]))["slope"],
                       c.ts_fit(np.array(refp["t"]), np.array(refp["y"]))["slope"]])
        cv = np.array([out["runs"]["C-ON"]["vx_px_s"], out["runs"]["C-ON"]["vy_px_s"]])
        comp[f"C_vs_{name}"] = {
            "norm_difference_ci95": diff_ci(boot_norm_of, seed0, refp, cp),
            "vx_difference_ci95": diff_ci(boot_slope, seed0 + 3, refp, cp, "x"),
            "vy_difference_ci95": diff_ci(boot_slope, seed0 + 5, refp, cp, "y"),
            "angle_deg": angle_deg(rv, cv),
        }
    comp["note"] = "difference intervals from independent-run bootstrap samples; supports a direction only if it excludes zero; single run per state"
    out["comparisons"] = comp
    print("comparisons vs refs:", json.dumps(comp, indent=1))
    (HERE / "c_quick.json").write_text(json.dumps(out, indent=1, default=str))
    print("wrote", HERE / "c_quick.json")


if __name__ == "__main__":
    main()
