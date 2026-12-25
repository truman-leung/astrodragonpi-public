#!/usr/bin/env python
"""Quick independent drift for the D trial (displayed 4degN, ON+OFF), thin wrapper over check_oct09 helpers.

60 spread samples per run; full-run slopes, per-axis + radial residual scatter, half-split rotation,
comparisons vs all B runs, C and A runs; conditional paired speed model (T,O -> P,f,R) for D and context pairs.
All model numbers are explicitly CONDITIONAL (single runs, no exhaustive registration; parent computes independently).

Run: uv run --no-project --with numpy==2.5.3 --with pillow==12.3.0 python quick_d.py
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
RUNS = [("D-ON", "tracking-D-ON/00h44m27s"), ("D-OFF", "tracking-D-OFF/00h45m15s")]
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


def conditional_model(T, O):
    """Plan-consistent conditional scalar-speed model: P=T-O, f=-(O.P)/(P.P), R=O+f*P."""
    T = np.asarray(T, float)
    O = np.asarray(O, float)
    P = T - O
    dpp = float(np.dot(P, P))
    out = {"T": T.tolist(), "O": O.tolist(), "P": P.tolist(),
           "norm_T_px_s": float(np.linalg.norm(T)), "norm_O_px_s": float(np.linalg.norm(O)),
           "norm_P_px_s": float(np.linalg.norm(P)),
           "reduction_percent": float(100 * (1 - np.linalg.norm(T) / np.linalg.norm(O)))}
    if dpp > 0:
        f = -float(np.dot(O, P)) / dpp
        R = O + f * P
        out.update({"f": f, "R": R.tolist(), "norm_R_px_s": float(np.linalg.norm(R)),
                    "predicted_norm_change_px_s": float(np.linalg.norm(T) - np.linalg.norm(R)),
                    "dot_R_P_check": float(np.dot(R, P))})
    return out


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
               "half_split": half_split(points, 961 if tag == "D-ON" else 963)}
        out["runs"][tag] = res
        print(f"{tag}: used {len(good)} vx={res['vx_px_s']:.4f} vy={res['vy_px_s']:.4f} |v|={res['speed_px_s']:.4f} "
              f"ci={res['norm_ci95']} scatter=({res['scatter_x_y_px'][0]:.2f},{res['scatter_x_y_px'][1]:.2f}) "
              f"radial(rms,rob95,p95)=({res['radial']['radial_rms_px']:.2f},{res['radial']['radial_robust_px']:.2f},{res['radial']['radial_p95_px']:.2f}) "
              f"mw=({res['median_mw_x']:.1f},{res['median_mw_y']:.1f}) sat={res['median_sat']:.0f} "
              f"rot_half={res['half_split']['rotation_deg']:.1f}deg", flush=True)

    # reference vectors + points
    p_oct09 = json.loads((HERE / "oct09_verification.json").read_text())
    p_b2 = json.loads((HERE / "b2_verification.json").read_text())
    p_b3 = json.loads((HERE / "b3_verification.json").read_text())
    p_c = json.loads((HERE / "c_quick.json").read_text())
    refs = {
        "B1": np.array([p_oct09["runs"]["B-ON"]["slopes"]["primary"]["vx_px_s"], p_oct09["runs"]["B-ON"]["slopes"]["primary"]["vy_px_s"]]),
        "B2": np.array([p_b2["runs"]["B2-ON"]["slopes"]["primary"]["vx_px_s"], p_b2["runs"]["B2-ON"]["slopes"]["primary"]["vy_px_s"]]),
        "B3": np.array([p_b3["runs"]["B3-ON"]["slopes"]["primary"]["vx_px_s"], p_b3["runs"]["B3-ON"]["slopes"]["primary"]["vy_px_s"]]),
        "C": np.array([p_c["runs"]["C-ON"]["vx_px_s"], p_c["runs"]["C-ON"]["vy_px_s"]]),
        "A1": np.array([p_oct09["runs"]["A1-ON"]["slopes"]["primary"]["vx_px_s"], p_oct09["runs"]["A1-ON"]["slopes"]["primary"]["vy_px_s"]]),
        "A2": np.array([p_oct09["runs"]["A2-ON"]["slopes"]["primary"]["vx_px_s"], p_oct09["runs"]["A2-ON"]["slopes"]["primary"]["vy_px_s"]]),
    }
    refpoints = {
        "B1": p_oct09["runs"]["B-ON"]["slopes"]["primary"]["fit_points"],
        "B2": p_b2["runs"]["B2-ON"]["slopes"]["primary"]["fit_points"],
        "B3": p_b3["runs"]["B3-ON"]["slopes"]["primary"]["fit_points"],
        "C": p_c["runs"]["C-ON"]["fit_points"],
        "A1": p_oct09["runs"]["A1-ON"]["slopes"]["primary"]["fit_points"],
        "A2": p_oct09["runs"]["A2-ON"]["slopes"]["primary"]["fit_points"],
    }
    dp = out["runs"]["D-ON"]["fit_points"]
    dv = np.array([out["runs"]["D-ON"]["vx_px_s"], out["runs"]["D-ON"]["vy_px_s"]])
    comp = {}
    for i, name in enumerate(refs):
        seed0 = 980 + 20 * i
        comp[f"D_vs_{name}"] = {
            "norm_ref_px_s": float(np.linalg.norm(refs[name])),
            "norm_d_px_s": out["runs"]["D-ON"]["speed_px_s"],
            "norm_difference_ci95": diff_ci(boot_norm_of, seed0, refpoints[name], dp),
            "vx_difference_ci95": diff_ci(boot_slope, seed0 + 3, refpoints[name], dp, "x"),
            "vy_difference_ci95": diff_ci(boot_slope, seed0 + 5, refpoints[name], dp, "y"),
            "angle_deg": angle_deg(refs[name], dv),
        }
    comp["note"] = "difference intervals from independent-run bootstrap samples; supports a direction only if it excludes zero; single run per state"
    out["comparisons"] = comp
    print("comparisons vs all Bs/C/A:", json.dumps(comp, indent=1))

    # conditional paired speed model (D and context pairs)
    def vec_from(runfile, on, off, key="slopes"):
        d = json.loads((HERE / runfile).read_text())
        if key == "slopes":
            return (np.array([d["runs"][on]["slopes"]["primary"]["vx_px_s"], d["runs"][on]["slopes"]["primary"]["vy_px_s"]]),
                    np.array([d["runs"][off]["slopes"]["primary"]["vx_px_s"], d["runs"][off]["slopes"]["primary"]["vy_px_s"]]))
    models = {}
    models["D"] = conditional_model(dv, np.array([out["runs"]["D-OFF"]["vx_px_s"], out["runs"]["D-OFF"]["vy_px_s"]]))
    models["C"] = conditional_model(np.array([p_c["runs"]["C-ON"]["vx_px_s"], p_c["runs"]["C-ON"]["vy_px_s"]]),
                                    np.array([p_c["runs"]["C-OFF"]["vx_px_s"], p_c["runs"]["C-OFF"]["vy_px_s"]]))
    models["B2"] = conditional_model(*vec_from("b2_verification.json", "B2-ON", "B2-OFF"))
    out["conditional_paired_speed_model"] = {
        "models": models,
        "label": "CONDITIONAL ONLY: P=T-O with O from the state's own matched OFF pair; f is a scalar speed multiplier; single runs, no exhaustive registration; parent computes f independently.",
    }
    print("conditional models:", json.dumps(models, indent=1))
    (HERE / "d_quick.json").write_text(json.dumps(out, indent=1, default=str))
    print("wrote", HERE / "d_quick.json")


if __name__ == "__main__":
    main()
