#!/usr/bin/env python
"""Quick independent check for the 5-minute long ON run + new OFF (original-speed epoch).

Long run: 240 spread samples over 300 s, full-run rate, 30 s window rates/scatter,
discontinuity/recenter candidates, full sample trajectory positions.
New OFF: 60 samples, direction compared with the OLD origspd OFF (conditional, not registration).

Run: uv run --no-project --with numpy==2.5.3 --with pillow==12.3.0 python quick_origspd_long.py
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
LONG = "tracking-D-origspd-on-5min/01h25m29s"
OFF = "tracking-D-origspd-off-30s/01h31m01s"
N_LONG = 240
N_OFF = 60


def radial_stats(t, x, y):
    fx = c.ts_fit(t, x)
    fy = c.ts_fit(t, y)
    rx = x - (fx["slope"] * t + fx["intercept"])
    ry = y - (fy["slope"] * t + fy["intercept"])
    r = np.hypot(rx, ry)
    return {"radial_robust_px": float(1.4826 * np.median(np.abs(r - np.median(r)))),
            "radial_rms_px": float(np.sqrt((r ** 2).mean())),
            "radial_p95_px": float(np.percentile(r, 95))}


def measure_run(rel, n_sample):
    d = BASE / rel
    files = sorted(d.glob("*.fits"), key=lambda p: int(p.name.split("__")[1]))
    headers = [(p, *c.read_header(p)) for p in files]
    headers.sort(key=lambda x: datetime.fromisoformat(x[1]["DATE-OBS"]))
    n = len(headers)
    idx = sorted(set(int(round(i)) for i in np.linspace(0, n - 1, n_sample)))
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
            row.update({"valid": False, "x": m["x"] if m else None, "y": m["y"] if m else None,
                        "near_edge": bool(m and m["near_edge"])})
        rows.append(row)
    return {"n_frames": n, "span_s": (datetime.fromisoformat(headers[-1][1]["DATE-OBS"]) - t0).total_seconds(),
            "samples": rows}


def fit_of(rows, seed):
    good = [r for r in rows if r["valid"]]
    t = np.array([r["t_rel_s"] for r in good])
    x = np.array([r["x"] for r in good])
    y = np.array([r["y"] for r in good])
    fx = c.ts_fit(t, x)
    fy = c.ts_fit(t, y)
    res = {"n_used": len(good), "vx_px_s": fx["slope"], "vy_px_s": fy["slope"],
           "speed_px_s": float(np.hypot(fx["slope"], fy["slope"])),
           "vx_ci95": c.boot_ci(t, x), "vy_ci95": c.boot_ci(t, y),
           "scatter_x_y_px": [fx["residual_scatter"], fy["residual_scatter"]],
           "radial": radial_stats(t, x, y),
           "residuals": {"t": t.tolist(), "rx": (x - (fx["slope"] * t + fx["intercept"])).tolist(),
                         "ry": (y - (fy["slope"] * t + fy["intercept"])).tolist()},
           "fit_points": {"t": t.tolist(), "x": x.tolist(), "y": y.tolist()}}
    return res


def windows_of(rows, win_s=30.0):
    good = [r for r in rows if r["valid"]]
    t = np.array([r["t_rel_s"] for r in good])
    x = np.array([r["x"] for r in good])
    y = np.array([r["y"] for r in good])
    out = []
    tmax = float(t[-1]) if len(t) else 0.0
    start = 0.0
    while start < tmax:
        m = (t >= start) & (t < start + win_s)
        if m.sum() >= 5:
            fx = c.ts_fit(t[m], x[m])
            fy = c.ts_fit(t[m], y[m])
            out.append({"t_span_s": [float(t[m][0]), float(t[m][-1])],
                        "vector_px_s": [fx["slope"], fy["slope"]],
                        "norm_px_s": float(np.hypot(fx["slope"], fy["slope"])),
                        "scatter_x_px": fx["residual_scatter"], "scatter_y_px": fy["residual_scatter"]})
        start += win_s
    return out


def main():
    out = {}
    long_rows = measure_run(LONG, N_LONG)["samples"]
    long_fit = fit_of(long_rows, 1701)
    out["long_run"] = {"n_frames": 3502, "sampled": len(long_rows), "fit": {k: v for k, v in long_fit.items() if k != "residuals"},
                       "windows_30s": windows_of(long_rows), "samples": long_rows}
    print(f"LONG: sampled={len(long_rows)} used={long_fit['n_used']} vx={long_fit['vx_px_s']:.4f} vy={long_fit['vy_px_s']:.4f} "
          f"|v|={long_fit['speed_px_s']:.4f} ci=({long_fit['vx_ci95']},{long_fit['vy_ci95']}) "
          f"scatter=({long_fit['scatter_x_y_px'][0]:.2f},{long_fit['scatter_x_y_px'][1]:.2f}) radial_rms={long_fit['radial']['radial_rms_px']:.2f}", flush=True)

    # discontinuity / recenter candidates on consecutive sampled steps
    good = [r for r in long_rows if r["valid"]]
    t = np.array([r["t_rel_s"] for r in good])
    x = np.array([r["x"] for r in good])
    y = np.array([r["y"] for r in good])
    sx, sy = long_fit["vx_px_s"], long_fit["vy_px_s"]
    steps = []
    for i in range(len(t) - 1):
        dt = t[i + 1] - t[i]
        if dt <= 0:
            continue
        vx = (x[i + 1] - x[i]) / dt
        vy = (y[i + 1] - y[i]) / dt
        steps.append((t[i + 1], dt, vx - sx, vy - sy, np.hypot(vx - sx, vy - sy)))
    arr = np.array([s[4] for s in steps]) if steps else np.array([0.0])
    rob = float(1.4826 * np.median(np.abs(arr - np.median(arr)))) if len(arr) else 0.0
    events = [{"t_s": float(s[0]), "dt_s": float(s[1]), "dvx_px_s": float(s[2]), "dvy_px_s": float(s[3]), "dnorm_px_s": float(s[4])}
              for s in steps if rob > 0 and s[4] > 5 * rob]
    out["long_run"]["step_robust_sigma_px_s"] = rob
    out["long_run"]["discontinuity_candidates"] = events
    print(f"discontinuity candidates (>5 sigma of step residuals, sigma={rob:.3f} px/s): {len(events)}")
    for ev in events[:12]:
        print("  ", ev)

    off_rows = measure_run(OFF, N_OFF)["samples"]
    off_fit = fit_of(off_rows, 1703)
    old = json.loads((HERE.parent / "original_speed" / "origspd_quick.json").read_text())
    old_off = np.array([old["runs"]["orig-OFF"]["vx_px_s"], old["runs"]["orig-OFF"]["vy_px_s"]])
    offv = np.array([off_fit["vx_px_s"], off_fit["vy_px_s"]])
    ang = float(np.degrees(np.arccos(np.clip(float(np.dot(old_off, offv) / (np.linalg.norm(old_off) * np.linalg.norm(offv))), -1, 1))))
    out["new_off"] = {"n_frames": 357, "sampled": len(off_rows), "fit": {k: v for k, v in off_fit.items() if k != "residuals"},
                      "samples": off_rows, "old_off_vector": old_off.tolist(), "angle_vs_old_off_deg": ang}
    print(f"OFF: used={off_fit['n_used']} vx={off_fit['vx_px_s']:.4f} vy={off_fit['vy_px_s']:.4f} |v|={off_fit['speed_px_s']:.4f} "
          f"angle_vs_old_off={ang:.2f} deg", flush=True)

    (HERE / "long_quick.json").write_text(json.dumps(out, indent=1, default=str))
    print("wrote", HERE / "long_quick.json")


if __name__ == "__main__":
    main()
