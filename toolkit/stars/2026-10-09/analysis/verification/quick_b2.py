#!/usr/bin/env python
"""Quick independent drift for B2-ON/B2-OFF (thin wrapper over check_oct09 helpers).

Run: uv run --no-project --with numpy==2.5.3 --with pillow==12.3.0 python quick_b2.py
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
RUNS = [("B2-ON", "tracking-B2-ON/00h24m53s"), ("B2-OFF", "tracking-B2-OFF/00h25m37s")]
N_SAMPLE = 30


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
            exptime = float(hdr["EXPTIME"])
            tmid = datetime.fromisoformat(hdr["DATE-OBS"]) + timedelta(seconds=exptime / 2)
            a = c.read_frame(p, hdr, hbytes)
            cy0, cx0, dcell, s = c.coarse_peak(a)
            m = c.measure(a, cy0, cx0)
            row = {"frame": int(p.name.split("__")[1]), "t_rel_s": (tmid - t0).total_seconds(), "date_obs": hdr["DATE-OBS"]}
            if m and m["valid"] and not m["near_edge"]:
                row.update({"valid": True, "x": m["x"], "y": m["y"], "sat": m["sat_count"],
                            "mw_x": m["fwhm_x"], "mw_y": m["fwhm_y"], "peak": m["peak"],
                            "bg": m["bg"], "noise": m["noise"]})
            else:
                row["valid"] = False
            rows.append(row)
        good = [r for r in rows if r["valid"]]
        t = np.array([r["t_rel_s"] for r in good])
        x = np.array([r["x"] for r in good])
        y = np.array([r["y"] for r in good])
        fx = c.ts_fit(t, x)
        fy = c.ts_fit(t, y)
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
               "fit_points": {"t": t.tolist(), "x": x.tolist(), "y": y.tolist()},
               "samples": rows}
        out["runs"][tag] = res
        print(tag, "used", res["n_used"], "vx=%.4f vy=%.4f |v|=%.4f ci=%s mw=(%.1f,%.1f) sat=%.0f" % (
            res["vx_px_s"], res["vy_px_s"], res["speed_px_s"], res["norm_ci95"],
            res["median_mw_x"], res["median_mw_y"], res["median_sat"]), flush=True)

    prev_path = HERE / "oct09_verification.json"
    if prev_path.exists():
        prev = json.loads(prev_path.read_text())

        def boot_norm_of(p, seed):
            return c.boot_norm_dist(np.array(p["t"]), np.array(p["x"]), np.array(p["y"]), 1000, seed)

        def diff_norm(a, b, seed):
            da = boot_norm_of(a, seed)
            db = boot_norm_of(b, seed + 1)
            n = min(len(da), len(db))
            d = db[:n] - da[:n]
            return [float(np.percentile(d, 2.5)), float(np.percentile(d, 97.5))]

        b2 = out["runs"]["B2-ON"]["fit_points"]
        out["comparisons"] = {
            "B2_norm": out["runs"]["B2-ON"]["speed_px_s"],
            "B1_norm": prev["runs"]["B-ON"]["slopes"]["primary"]["speed_px_s"],
            "A2_norm": prev["runs"]["A2-ON"]["slopes"]["primary"]["speed_px_s"],
            "B2_minus_B1_norm_ci95": diff_norm(prev["runs"]["B-ON"]["slopes"]["primary"]["fit_points"], b2, 51),
            "B2_minus_A2_norm_ci95": diff_norm(prev["runs"]["A2-ON"]["slopes"]["primary"]["fit_points"], b2, 61),
        }
        print("comparisons:", json.dumps(out["comparisons"], indent=1))
    (HERE / "b2_quick.json").write_text(json.dumps(out, indent=1, default=str))
    print("wrote", HERE / "b2_quick.json")


if __name__ == "__main__":
    main()
