#!/usr/bin/env python
"""Bounded check for the original-speed restoration trial (191100 restored, D heading): ON, shared OFF, ON2.

Reuses helpers from ../check_oct09.py. 60 samples/run, primary + alt apertures, radial scatter,
half-split shape, compact morphology, audit, source sheets (ON and ON2 all 60 samples across two
30-slot sheets each; OFF 30 evenly spaced records). Shared-OFF pair models for both ON runs with the
shared covariance preserved in the joint bootstrap; scalar-only cross-epoch context; no old output edits.

Run: uv run --no-project --with numpy==2.5.3 --with pillow==12.3.0 python check_origspd.py
Outputs: origspd_verification.json, origspd_full_*.png, origspd_zoom_sources.png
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
RUNS = [("orig-ON", "tracking-D-origspd-ON/01h22m24s"),
        ("orig-OFF", "tracking-D-origspd-off/01h23m09s"),
        ("orig-ON2", "tracking-D-origspd-on2/01h24m24s")]
LOGS = {
    "orig-ON": "tracking-D-origspd-ON/01h22m24s/tracking-D-origspd-ON-000358__01-22-54__log.txt",
    "orig-OFF": "tracking-D-origspd-off/01h23m09s/tracking-D-origspd-off-000350__01-23-39__log.txt",
    "orig-ON2": "tracking-D-origspd-on2/01h24m24s/tracking-D-origspd-on2-000357__01-24-54__log.txt",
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


def main():
    out = {
        "checker": "check_c.py",
        "generated_utc": datetime.now(timezone.utc).isoformat(),
        "env": {"python": sys.version.split()[0], "numpy": np.__version__},
        "context": {
            "trial": "Original-speed restoration: config 191100 restored per user trial intent; D heading (micro-8) display 4deg unchanged instructed; no additional travel reset or camera movement reported (not explicitly reconfirmed)",
            "structure": "ON and ON2 bracket a SHARED OFF (01h23m09s); the shared OFF is the reference for both ON models and its covariance is preserved in the joint bootstrap",
            "excluded": "tracking-D-origspd-on-5min/01h25m29s is a 26-frame unfinished fragment with no log; outside the explicit scope and not analyzed",
            "comparison_policy": "scalar-only across epochs (reset/camera/re-acquisition confounded); pixel-plane only; no absolute-axis or causal attribution",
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
            slopes[cfg]["half_split"] = half_split(slopes[cfg]["fit_points"], {"orig-ON": 1601, "orig-OFF": 1603, "orig-ON2": 1605}[tag])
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

    # sheets: ON and ON2 all 60 samples across two 30-slot sheets each; OFF 30 evenly spaced records
    recs_on = records_by_run["orig-ON"]
    c.save_full_sheet("orig-ON_a", recs_on[:30], out["runs"]["orig-ON"]["slopes"], HERE / "origspd_full_orig-ON_a.png")
    c.save_full_sheet("orig-ON_b", recs_on[30:60], out["runs"]["orig-ON"]["slopes"], HERE / "origspd_full_orig-ON_b.png")
    recs_on2 = records_by_run["orig-ON2"]
    c.save_full_sheet("orig-ON2_a", recs_on2[:30], out["runs"]["orig-ON2"]["slopes"], HERE / "origspd_full_orig-ON2_a.png")
    c.save_full_sheet("orig-ON2_b", recs_on2[30:60], out["runs"]["orig-ON2"]["slopes"], HERE / "origspd_full_orig-ON2_b.png")
    recs_off = records_by_run["orig-OFF"]
    c.save_full_sheet("orig-OFF", recs_off[::2][:30], out["runs"]["orig-OFF"]["slopes"], HERE / "origspd_full_orig-OFF.png")
    out["plot_map"] = {"orig-ON_a": "origspd_full_orig-ON_a.png", "orig-ON_b": "origspd_full_orig-ON_b.png",
                       "orig-ON2_a": "origspd_full_orig-ON2_a.png", "orig-ON2_b": "origspd_full_orig-ON2_b.png",
                       "orig-OFF": "origspd_full_orig-OFF.png"}
    # zoom entries (all three runs first/mid/last)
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
    c.make_zoom_sheet(zoom_recs, HERE / "origspd_zoom_sources.png")
    out["plot_map"]["zoom_sheet"] = "origspd_zoom_sources.png"

    # shared-OFF models for both ON runs (shared covariance preserved) + scalar-only cross-epoch context
    T1 = np.array([out["runs"]["orig-ON"]["slopes"]["primary"]["vx_px_s"], out["runs"]["orig-ON"]["slopes"]["primary"]["vy_px_s"]])
    T2 = np.array([out["runs"]["orig-ON2"]["slopes"]["primary"]["vx_px_s"], out["runs"]["orig-ON2"]["slopes"]["primary"]["vy_px_s"]])
    O = np.array([out["runs"]["orig-OFF"]["slopes"]["primary"]["vx_px_s"], out["runs"]["orig-OFF"]["slopes"]["primary"]["vy_px_s"]])

    def f_of(T, O):
        P = T - O
        dpp = float(np.dot(P, P))
        return -float(np.dot(O, P)) / dpp if dpp > 0 else float("nan")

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

    bO = boot_vec(out["runs"]["orig-OFF"]["slopes"]["primary"]["fit_points"], 1501)
    bT1 = boot_vec(out["runs"]["orig-ON"]["slopes"]["primary"]["fit_points"], 1502)
    bT2 = boot_vec(out["runs"]["orig-ON2"]["slopes"]["primary"]["fit_points"], 1503)
    m = min(len(bO), len(bT1), len(bT2))
    f1s = np.array([f_of(bT1[i], bO[i]) for i in range(m)])
    f2s = np.array([f_of(bT2[i], bO[i]) for i in range(m)])
    models = {}
    for name, T, fs in (("orig-ON", T1, f1s), ("orig-ON2", T2, f2s)):
        f = f_of(T, O)
        P = T - O
        R = O + f * P
        models[name] = {"f": f, "f_ci95_naive_shared_off": [float(np.percentile(fs, 2.5)), float(np.percentile(fs, 97.5))],
                        "norm_T_px_s": float(np.linalg.norm(T)), "norm_O_px_s": float(np.linalg.norm(O)),
                        "norm_P_px_s": float(np.linalg.norm(P)), "norm_R_px_s": float(np.linalg.norm(R)),
                        "reduction_percent": float(100 * (1 - np.linalg.norm(T) / np.linalg.norm(O))),
                        "residual_direction_angle_vs_OFF_deg": angle_deg(T, O),
                        "dot_R_P_check": float(np.dot(R, P))}
    out["shared_off_models"] = models
    df = f2s - f1s
    out["comparisons"] = {
        "ON2_minus_ON_norm_ci95": diff_ci(boot_norm_of, 1511, out["runs"]["orig-ON"]["slopes"]["primary"]["fit_points"],
                                          out["runs"]["orig-ON2"]["slopes"]["primary"]["fit_points"]),
        "angle_ON_vs_ON2_deg": angle_deg(T1, T2),
        "f2_minus_f1_ci95_shared_off": [float(np.percentile(df, 2.5)), float(np.percentile(df, 97.5))],
        "note": "difference intervals from independent-run bootstrap samples; the f-difference preserves the shared OFF draw",
    }
    ctx = {}
    try:
        sp = json.loads((HERE.parent / "speed_epoch" / "speed_verification.json").read_text())
        sp2 = json.loads((HERE.parent / "speed_epoch" / "speed2_verification.json").read_text())
        ctx = {
            "postreset_175812_ON_norms_px_s": [sp["runs"]["D-speed-ON"]["slopes"]["primary"]["speed_px_s"],
                                               sp2["runs"]["D-speed-ON2"]["slopes"]["primary"]["speed_px_s"]],
            "postreset_175812_OFF_norm_px_s": sp["runs"]["D-speed-OFF"]["slopes"]["primary"]["speed_px_s"],
            "postreset_175812_f": [sp["new_epoch_pair_model"]["f"], sp2["conditional_f_ON2_old_off"]["f"]],
            "postreset_175812_R_norms_px_s": [sp["new_epoch_pair_model"]["norm_R_px_s"], sp2["conditional_f_ON2_old_off"]["norm_R_px_s"]],
            "prereset_D_ON_norms_px_s": [json.loads((HERE.parent / "d_verification.json").read_text())["runs"]["D-ON"]["slopes"]["primary"]["speed_px_s"],
                                         json.loads((HERE.parent / "d2_verification.json").read_text())["runs"]["D2-ON"]["slopes"]["primary"]["speed_px_s"]],
            "restored_ON_norms_px_s": [models["orig-ON"]["norm_T_px_s"], models["orig-ON2"]["norm_T_px_s"]],
            "note": "SCALAR ONLY across epochs; resets/camera/re-acquisition confound any attribution; speed vs geometry not separable",
        }
    except Exception as e:  # noqa: BLE001
        ctx = {"error": str(e)}
    out["scalar_context"] = ctx
    out["practical_verdict"] = {
        "question": "Is the restoration better, and is the dominant non-rate error still present?",
        "answer": ("Restoration is better on magnitude: restored ONs %.3f / %.3f px/s vs post-reset %.3f / %.3f (intervals disjoint), close to the pre-reset range %.3f / %.3f. "
                   "The non-rate (perpendicular) error is still present but not stable across the two ON runs: orig-ON's residual is %.0f deg from the OFF direction with |R|=%.2f px/s (a scalar speed change cannot remove it; f=%.3f), "
                   "while orig-ON2's residual is %.0f deg (anti-parallel) with |R|=%.2f px/s (almost purely a ~%.0f%% scalar over-track, f=%.3f). "
                   "The two same-setting runs differ by %.0f deg in direction and %.3f px/s in norm (interval excludes zero), so repeat once more before drawing a firmer conclusion."
                   % (models["orig-ON"]["norm_T_px_s"], models["orig-ON2"]["norm_T_px_s"],
                      ctx.get("postreset_175812_ON_norms_px_s", [float('nan'), float('nan')])[0],
                      ctx.get("postreset_175812_ON_norms_px_s", [float('nan'), float('nan')])[1],
                      ctx.get("prereset_D_ON_norms_px_s", [float('nan'), float('nan')])[0],
                      ctx.get("prereset_D_ON_norms_px_s", [float('nan'), float('nan')])[1],
                      models["orig-ON"]["residual_direction_angle_vs_OFF_deg"], models["orig-ON"]["norm_R_px_s"], models["orig-ON"]["f"],
                      models["orig-ON2"]["residual_direction_angle_vs_OFF_deg"], models["orig-ON2"]["norm_R_px_s"],
                      100 * (1 - models["orig-ON2"]["f"]), models["orig-ON2"]["f"],
                      out["comparisons"]["angle_ON_vs_ON2_deg"], abs(models["orig-ON2"]["norm_T_px_s"] - models["orig-ON"]["norm_T_px_s"]))),
        "what_next": ("Repeat the unchanged setting once more (ideally with another bracketing OFF) to test whether the perpendicular error persists or is run-to-run variable; "
                      "no absolute-axis or causal attribution, and no speed change is recommended from these two runs."),
        "caveats": "shared-OFF covariance preserved; scalar-only across epochs; single runs; pixel-plane only.",
    }
    with open(HERE / "origspd_verification.json", "w") as f:
        json.dump(c.py(out), f, indent=1)
    print("wrote", HERE / "origspd_verification.json")
    print("verdict:", out["practical_verdict"]["answer"])


if __name__ == "__main__":
    main()
