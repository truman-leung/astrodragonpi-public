#!/usr/bin/env python
"""Quick independent drift for B3-ON (thin wrapper over check_oct09 helpers).

60 spread samples over the single 30 s ON run; full-run and half-split slopes;
comparison vs B2-ON from b2_quick.json (repeatability at unchanged B heading).

Run: uv run --no-project --with numpy==2.5.3 --with pillow==12.3.0 python quick_b3.py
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
TAG, REL = "B3-ON", "tracking-B3-ON/00h30m01s"
N_SAMPLE = 60


def boot_comp(points, axis, seed, n=1000):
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


def diff_ci(fn, seed, a, b, *args):
    da = fn(a, *args, seed)
    db = fn(b, *args, seed + 1)
    m = min(len(da), len(db))
    d = db[:m] - da[:m]
    return [float(np.percentile(d, 2.5)), float(np.percentile(d, 97.5))]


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
                        "mw_x": m["fwhm_x"], "mw_y": m["fwhm_y"], "peak": m["peak"], "bg": m["bg"], "noise": m["noise"]})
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
           "norm_ci95": [float(v) for v in np.percentile(c.boot_norm_dist(t, x, y), [2.5, 97.5])],
           "scatter_x_y_px": [fx["residual_scatter"], fy["residual_scatter"]],
           "median_mw_x": float(np.median([r["mw_x"] for r in good])),
           "median_mw_y": float(np.median([r["mw_y"] for r in good])),
           "median_sat": float(np.median([r["sat"] for r in good])),
           "star_start_xy": [good[0]["x"], good[0]["y"]],
           "fit_points": points, "samples": rows}
    h = len(t) // 2
    halves = {}
    for name, sl in (("first_half", slice(0, h)), ("second_half", slice(h, len(t)))):
        xf = c.ts_fit(t[sl], x[sl])
        yf = c.ts_fit(t[sl], y[sl])
        halves[name] = {"t_span_s": [float(t[sl][0]), float(t[sl][-1])],
                        "vx_px_s": xf["slope"], "vy_px_s": yf["slope"],
                        "norm_px_s": float(np.hypot(xf["slope"], yf["slope"])),
                        "scatter_x_y_px": [xf["residual_scatter"], yf["residual_scatter"]]}
    res["halves"] = halves
    res["half_difference_vx_ci95"] = diff_ci(boot_comp, 901, {"t": t[:h].tolist(), "x": x[:h].tolist(), "y": y[:h].tolist()},
                                             {"t": t[h:].tolist(), "x": x[h:].tolist(), "y": y[h:].tolist()}, "x")
    res["half_difference_vy_ci95"] = diff_ci(boot_comp, 903, {"t": t[:h].tolist(), "x": x[:h].tolist(), "y": y[:h].tolist()},
                                             {"t": t[h:].tolist(), "x": x[h:].tolist(), "y": y[h:].tolist()}, "y")
    out = {"run": {TAG: res}}
    print(f"{TAG}: used {res['n_used']} vx={res['vx_px_s']:.4f} vy={res['vy_px_s']:.4f} |v|={res['speed_px_s']:.4f} "
          f"ci={res['norm_ci95']} mw=({res['median_mw_x']:.1f},{res['median_mw_y']:.1f}) sat={res['median_sat']:.0f}", flush=True)
    print(f"  halves: first v=({halves['first_half']['vx_px_s']:.3f},{halves['first_half']['vy_px_s']:.3f}) "
          f"second v=({halves['second_half']['vx_px_s']:.3f},{halves['second_half']['vy_px_s']:.3f}) "
          f"diffCI vx={res['half_difference_vx_ci95']} vy={res['half_difference_vy_ci95']}", flush=True)

    b2_path = HERE / "b2_quick.json"
    if b2_path.exists():
        b2 = json.loads(b2_path.read_text())
        b2p = b2["runs"]["B2-ON"]["fit_points"]
        def boot_norm_of(p, seed):
            return c.boot_norm_dist(np.array(p["t"]), np.array(p["x"]), np.array(p["y"]), 1000, seed)
        comp = {
            "B3_norm_px_s": res["speed_px_s"],
            "B2_norm_px_s": b2["runs"]["B2-ON"]["speed_px_s"],
            "B3_minus_B2_norm_ci95": diff_ci(boot_norm_of, 911, b2p, points),
            "B3_minus_B2_vx_ci95": diff_ci(boot_comp, 913, b2p, points, "x"),
            "B3_minus_B2_vy_ci95": diff_ci(boot_comp, 915, b2p, points, "y"),
        }
        v3 = np.array([res["vx_px_s"], res["vy_px_s"]])
        v2 = np.array([b2["runs"]["B2-ON"]["vx_px_s"], b2["runs"]["B2-ON"]["vy_px_s"]])
        comp["angle_deg"] = float(np.degrees(np.arccos(np.clip(float(np.dot(v2, v3) / (np.linalg.norm(v2) * np.linalg.norm(v3))), -1, 1))))
        out["comparison_vs_B2"] = comp
        print("comparison vs B2:", json.dumps(comp, indent=1))
    (HERE / "b3_quick.json").write_text(json.dumps(out, indent=1, default=str))
    print("wrote", HERE / "b3_quick.json")


if __name__ == "__main__":
    main()
