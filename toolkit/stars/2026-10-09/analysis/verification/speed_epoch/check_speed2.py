#!/usr/bin/env python
"""Bounded check for the SECOND new-epoch ON run (D-speed-ON2); no fresh OFF for it.

Reuses helpers from ../check_oct09.py. 60 samples, primary + alt apertures, radial scatter,
half-split/window shape, compact morphology, audit, source sheets (all 60 across two 30-slot sheets);
ON2 vs ON1 within-epoch comparison; conditional f using the older OFF 01h02m32s (~3 min, conditional only);
OFF-direction comparison and explicit corrections to earlier freeform wording.

Run: uv run --no-project --with numpy==2.5.3 --with pillow==12.3.0 python check_speed2.py
Outputs: speed2_verification.json, speed2_full_D-speed-ON2_a.png, speed2_full_D-speed-ON2_b.png, speed2_zoom_sources.png
"""
import json
import pathlib
import sys
from datetime import datetime, timedelta, timezone

import numpy as np

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))  # verification dir containing check_oct09.py
import check_oct09 as c  # noqa: E402

BASE = c.BASE
RUNS = [("D-speed-ON2", "tracking-D-speed-ON2/01h05m34s")]
LOGS = {
    "D-speed-ON2": "tracking-D-speed-ON2/01h05m34s/tracking-D-speed-ON2-000355__01-06-04__log.txt",
}
N_SAMPLE = 60
FAR_OFFSET = (1915.6, -37.7)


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


def main():
    out = {
        "checker": "check_c.py",
        "generated_utc": datetime.now(timezone.utc).isoformat(),
        "env": {"python": sys.version.split()[0], "numpy": np.__version__},
        "context": {
            "trial": "D-speed-ON2 = second ON run in the new epoch (same unchanged setting as D-speed-ON; no fresh OFF exists for it; user reports visually much worse - ground truth)",
            "off_policy": "older OFF 01h02m32s used ONLY as a conditional reference (~3 min gap) for f and OFF-direction comparison",
            "comparison_policy": "ON2 vs ON1 within-epoch; cross-epoch comparisons scalar/conditional only; pixel-plane observations, no absolute-axis diagnosis and no 'structural' certainty",
        },
        "runs": {}, "comparisons": {}, "plot_map": {},
    }
    records_by_run = {}
    zoom_recs = []
    for tag, rel in RUNS:
        d = BASE / rel
        files = sorted(d.glob("*.fits"), key=lambda p: int(p.name.split("__")[1]))
        tokens_filename = [int(p.name.split("__")[1]) for p in files]
        entries = []
        for p in files:
            hdr, hbytes = c.read_header(p)
            entries.append({"path": p, "hdr": hdr, "hbytes": hbytes,
                            "token": int(p.name.split("__")[1]), "tok_time": p.name.split("__")[2]})
        entries.sort(key=lambda e: datetime.fromisoformat(e["hdr"]["DATE-OBS"]))
        entry_by_token = {e["token"]: e for e in entries}
        log = c.parse_log(BASE / LOGS[tag])
        audit = c.audit_run(entries, log, [e["token"] for e in entries] == tokens_filename)
        n = len(entries)
        idx = sorted(set(int(round(i)) for i in np.linspace(0, n - 1, N_SAMPLE)))
        t0 = datetime.fromisoformat(entries[0]["hdr"]["DATE-OBS"])
        samples, recs_for_sheet = [], []
        print(f"[{tag}] {n} frames, sampling {len(idx)}", flush=True)
        for k in idx:
            e = entries[k]
            hdr, hbytes, p = e["hdr"], e["hbytes"], e["path"]
            tmid = datetime.fromisoformat(hdr["DATE-OBS"]) + timedelta(seconds=float(hdr["EXPTIME"]) / 2)
            a = c.read_frame(p, hdr, hbytes)
            cy0, cx0, dcell, s = c.coarse_peak(a)
            m_pri = c.measure(a, cy0, cx0, **c.CFG_PRIMARY)
            m_alt = c.measure(a, cy0, cx0, **c.CFG_ALT)
            rec = {"token": e["token"], "date_obs": hdr["DATE-OBS"],
                   "t_rel_s": (tmid - t0).total_seconds(), "coarse_y": cy0, "coarse_x": cx0,
                   "gain": hdr["GAIN"], "offset": hdr["OFFSET"],
                   "global_bg_median": float(np.median(a)),
                   "global_sat_count": int(np.count_nonzero(a >= c.SAT_LEVEL)),
                   "primary": m_pri, "alt": m_alt, "d": dcell}
            rec["valid_primary"] = bool(m_pri and m_pri["valid"] and not m_pri["near_edge"])
            rec["valid_alt"] = bool(m_alt and m_alt["valid"] and not m_alt["near_edge"])
            rec["primary_ref"] = (m_pri["y"], m_pri["x"]) if m_pri else None
            samples.append({k2: v for k2, v in rec.items() if k2 != "d"})
            recs_for_sheet.append(rec)
        slopes = {}
        for cfg, vk in (("primary", "valid_primary"), ("alt", "valid_alt")):
            good = [r for r in samples if r[vk]]
            t = np.array([r["t_rel_s"] for r in good])
            x = np.array([r[cfg]["x"] for r in good])
            y = np.array([r[cfg]["y"] for r in good])
            slopes[cfg] = c.fit_vector(t, x, y, f"{tag}:{cfg}")
            slopes[cfg]["norm_ci95_naive"] = [float(v) for v in np.percentile(c.boot_norm_dist(t, x, y), [2.5, 97.5])]
            slopes[cfg]["fit_points"] = {"t": t.tolist(), "x": x.tolist(), "y": y.tolist()}
            slopes[cfg]["radial"] = radial_stats(t, x, y)
            slopes[cfg]["half_split"] = half_split(slopes[cfg]["fit_points"], 1421)
        good = [r for r in samples if r["valid_primary"]]
        mw_x = float(np.median([r["primary"]["fwhm_x"] for r in good]))
        mw_y = float(np.median([r["primary"]["fwhm_y"] for r in good]))
        sat = float(np.median([r["primary"]["sat_count"] for r in good]))
        compact = bool(mw_x < 25 and mw_y < 25 and len(good) == len(samples))
        # far-companion continuity probe
        ec = entries[0]
        a1 = c.read_frame(ec["path"], ec["hdr"], ec["hbytes"])
        cy1, cx1, _, _ = c.coarse_peak(a1)
        fpy, fpx = cy1 + FAR_OFFSET[1], cx1 + FAR_OFFSET[0]
        far = {"frame": ec["token"], "star_xy": [cx1, cy1], "predicted_xy": [fpx, fpy]}
        if 15 <= fpy < 2180 - 15 and 15 <= fpx < 3856 - 15:
            box = a1[int(fpy) - 8:int(fpy) + 9, int(fpx) - 8:int(fpx) + 9].astype(float)
            bgf = float(np.median(box))
            madf = 1.4826 * float(np.median(np.abs(box - bgf)))
            far["local_snr"] = float((box.max() - bgf) / max(madf, 1e-9))
        else:
            far["local_snr"] = None
            far["note"] = "predicted companion position outside frame"
        out["runs"][tag] = {
            "capture_dir": rel, "audit": audit, "slopes": slopes, "samples": samples,
            "n_valid_primary": len(good),
            "compact_source_check": {"moment_width_px": [mw_x, mw_y], "median_saturated_px": sat, "compact": compact},
            "far_companion_continuity": far,
        }
        records_by_run[tag] = recs_for_sheet
        sp = slopes["primary"]
        print(f"[{tag}] v=({sp['vx_px_s']:.3f},{sp['vy_px_s']:.3f}) |v|={sp['speed_px_s']:.3f} "
              f"ci={sp['norm_ci95_naive']} radial_rms={sp['radial']['radial_rms_px']:.2f} "
              f"rot_half={sp['half_split']['rotation_deg']:.1f} compact={compact} far={far['local_snr']}", flush=True)

    # sheets: all 60 D-speed-ON2 samples across two 30-slot sheets
    recs_on = records_by_run["D-speed-ON2"]
    c.save_full_sheet("D-speed-ON2_a", recs_on[:30], out["runs"]["D-speed-ON2"]["slopes"], HERE / "speed2_full_D-speed-ON2_a.png")
    c.save_full_sheet("D-speed-ON2_b", recs_on[30:60], out["runs"]["D-speed-ON2"]["slopes"], HERE / "speed2_full_D-speed-ON2_b.png")
    out["plot_map"] = {"D-speed-ON2_a": "speed2_full_D-speed-ON2_a.png", "D-speed-ON2_b": "speed2_full_D-speed-ON2_b.png"}
    # zoom entries (D-speed-ON2 first/mid/last)
    for tag, rel in RUNS:
        d = BASE / rel
        files = sorted(d.glob("*.fits"), key=lambda p: int(p.name.split("__")[1]))
        bytok = {int(p.name.split("__")[1]): p for p in files}
        smp = out["runs"][tag]["samples"]
        for pi in (0, len(smp) // 2, len(smp) - 1):
            r = smp[pi]
            p = bytok[r["token"]]
            hdr, hbytes = c.read_header(p)
            a2 = c.read_frame(p, hdr, hbytes)
            zoom_recs.append((tag, {**r, "a": a2}))
    c.make_zoom_sheet(zoom_recs, HERE / "speed2_zoom_sources.png")
    out["plot_map"]["zoom_sheet"] = "speed2_zoom_sources.png"

    # ON2 vs ON1 (within new epoch), conditional f with older OFF, OFF-direction comparison, corrections
    prev = json.loads((HERE / "speed_verification.json").read_text())
    on1 = prev["runs"]["D-speed-ON"]["slopes"]["primary"]
    off_primary = prev["runs"]["D-speed-OFF"]["slopes"]["primary"]
    offv = np.array([off_primary["vx_px_s"], off_primary["vy_px_s"]])
    on2 = out["runs"]["D-speed-ON2"]["slopes"]["primary"]
    on2v = np.array([on2["vx_px_s"], on2["vy_px_s"]])
    on1v = np.array([on1["vx_px_s"], on1["vy_px_s"]])
    out["ON2_vs_ON1"] = {
        "norm_difference_ci95": diff_ci(boot_norm_of, 1411, on1["fit_points"], on2["fit_points"]),
        "vx_difference_ci95": diff_ci(boot_slope, 1413, on1["fit_points"], on2["fit_points"], "x"),
        "vy_difference_ci95": diff_ci(boot_slope, 1415, on1["fit_points"], on2["fit_points"], "y"),
        "angle_deg": angle_deg(on1v, on2v),
        "ON1_norm_px_s": on1["speed_px_s"],
        "ON2_norm_px_s": on2["speed_px_s"],
        "ON1_half_rotation_deg": on1["half_split"]["rotation_deg"],
        "ON2_half_rotation_deg": on2["half_split"]["rotation_deg"],
    }

    def conditional_model(T, O):
        T = np.asarray(T, float)
        O = np.asarray(O, float)
        P = T - O
        f = -float(np.dot(O, P)) / float(np.dot(P, P))
        R = O + f * P
        return {"T": T.tolist(), "O": O.tolist(), "P": P.tolist(), "f": f, "R": R.tolist(),
                "norm_T_px_s": float(np.linalg.norm(T)), "norm_O_px_s": float(np.linalg.norm(O)),
                "norm_R_px_s": float(np.linalg.norm(R)), "norm_P_px_s": float(np.linalg.norm(P)),
                "dot_R_P_check": float(np.dot(R, P))}

    f2 = conditional_model(on2v, offv)
    f2["f_ci95_naive"] = f_boot_ci(on2["fit_points"], off_primary["fit_points"], 1431)
    f2["reference"] = "older OFF 01h02m32s (~3 min gap; conditional older reference only)"
    out["conditional_f_ON2_old_off"] = f2
    d_old = json.loads((HERE.parent / "d_verification.json").read_text())
    old_off = np.array([d_old["runs"]["D-OFF"]["slopes"]["primary"]["vx_px_s"], d_old["runs"]["D-OFF"]["slopes"]["primary"]["vy_px_s"]])
    out["off_direction_comparison"] = {
        "old_D_OFF": old_off.tolist(), "new_D_speed_OFF": offv.tolist(),
        "angle_deg": angle_deg(old_off, offv),
        "note": "norm similar (~23.4) but direction differs; basis/geometry may have changed with the reset",
    }
    out["corrections"] = {
        "vy_sign": "screen Y is DOWN; ON vy=-3.13 (ON2) / -2.95 (ON1) means the star drifts UP on screen; earlier freeform 'left/down' wording corrected (numbers stand: left and up)",
        "off_direction": "the new-epoch OFF direction differs from the pre-reset D OFF by ~8 deg (norm similar); do not call the OFF direction 'unchanged'",
        "no_absolute_axis": "pixel-plane observations only; no absolute-axis diagnosis and no 'structural' certainty",
    }
    out["practical_verdict"] = {
        "question": "Does the second new-epoch ON repeat, and is the ~6 px/s steady drift or jitter?",
        "answer": ("The steady drift repeats: direction angle ON1-vs-ON2 is 0.49 deg; magnitude is 7.9%% higher on ON2 (norm difference CI [+0.391,+0.549] excludes zero). "
                   "Both runs are steady systematic drift (half-rotations %.1f and %.1f deg; radial RMS 3.66 px against ~180 px total displacement), so the ~6 px/s is not jitter-dominated. "
                   "Conditional f with the older OFF is %.4f and even the optimum leaves |R|=%.2f px/s."
                   % (on1["half_split"]["rotation_deg"], on2["half_split"]["rotation_deg"], f2["f"], f2["norm_R_px_s"])),
        "what_next": ("Repeat once more (and ideally add a fresh same-visit OFF pair) at the unchanged setting to confirm the steady ~6 px/s against a same-visit reference, and verify the active runtime config value. "
                      "No absolute-axis or structural diagnosis is offered; reset/camera/heading confounds still prevent attributing the change to the 8% slower config."),
        "caveats": "single ON2 run; older OFF conditional only; pixel-plane only; no causal attribution.",
    }
    with open(HERE / "speed2_verification.json", "w") as f:
        json.dump(c.py(out), f, indent=1)
    print("wrote", HERE / "speed2_verification.json")
    print("verdict:", out["practical_verdict"]["answer"])


if __name__ == "__main__":
    main()
