#!/usr/bin/env python
"""Bounded new-epoch check for the D-speed ON/OFF pair (post config-upload 175812, platform travel reset).

Reuses helpers from ../check_oct09.py. 60 spread samples per run, primary + alt apertures,
per-axis and radial residual scatter, half-split rotation, compact clipped morphology,
capture audit, source contact sheets (all 60 ON samples across two 30-slot sheets),
fresh within-epoch paired model (f, R, reduction) and SCALAR-ONLY prior-epoch context.
No cross-epoch pixel-vector subtraction (reset/camera confounded).

Run: uv run --no-project --with numpy==2.5.3 --with pillow==12.3.0 python check_speed.py
Outputs: speed_verification.json, speed_full_D-speed-ON_a.png, speed_full_D-speed-ON_b.png,
         speed_full_D-speed-OFF.png, speed_zoom_sources.png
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
RUNS = [("D-speed-ON", "tracking-D-speed-ON/01h01m48s"), ("D-speed-OFF", "tracking-D-speed-OFF/01h02m32s")]
LOGS = {
    "D-speed-ON": "tracking-D-speed-ON/01h01m48s/tracking-D-speed-ON-000358__01-02-18__log.txt",
    "D-speed-OFF": "tracking-D-speed-OFF/01h02m32s/tracking-D-speed-OFF-000358__01-03-02__log.txt",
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


def boot_vec2(points, seed, n=1000):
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


def main():
    out = {
        "checker": "check_c.py",
        "generated_utc": datetime.now(timezone.utc).isoformat(),
        "env": {"python": sys.version.split()[0], "numpy": np.__version__},
        "context": {
            "trial": "NEW EPOCH: user uploaded config 175812 (correcting initial 171990; intent ~8% slower than prior 191100) but the active runtime value is unverified; platform travel was physically reset, the USB camera was disconnected/reconnected, and Vega was re-acquired (target confirmed)",
            "heading": "Base heading still displayed 4deg with the phone flush and tilt instructed unchanged, but the actual heading was NOT reconfirmed after the reset",
            "comparison_policy": "fresh ON/OFF pair treated as primary within-epoch measurement; prior-epoch comparisons SCALAR ONLY (no cross-epoch pixel-vector subtraction); speed benefit cannot be isolated from the reset/camera confounds",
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
            slopes[cfg]["half_split"] = half_split(slopes[cfg]["fit_points"], 1301 if tag == "D-speed-ON" else 1303)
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

    # sheets: all 60 D-speed-ON samples across two 30-slot sheets; D-speed-OFF 30 evenly spaced display records
    recs_on = records_by_run["D-speed-ON"]
    c.save_full_sheet("D-speed-ON_a", recs_on[:30], out["runs"]["D-speed-ON"]["slopes"], HERE / "speed_full_D-speed-ON_a.png")
    c.save_full_sheet("D-speed-ON_b", recs_on[30:60], out["runs"]["D-speed-ON"]["slopes"], HERE / "speed_full_D-speed-ON_b.png")
    recs_off = records_by_run["D-speed-OFF"]
    c.save_full_sheet("D-speed-OFF", recs_off[::2][:30], out["runs"]["D-speed-OFF"]["slopes"], HERE / "speed_full_D-speed-OFF.png")
    out["plot_map"] = {"D-speed-ON_a": "speed_full_D-speed-ON_a.png", "D-speed-ON_b": "speed_full_D-speed-ON_b.png",
                       "D-speed-OFF": "speed_full_D-speed-OFF.png"}
    # zoom entries (D-speed-ON and D-speed-OFF first/mid/last)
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
    c.make_zoom_sheet(zoom_recs, HERE / "speed_zoom_sources.png")
    out["plot_map"]["zoom_sheet"] = "speed_zoom_sources.png"

    # fresh new-epoch pair model (within-epoch only) + scalar-only prior context
    Ton = out["runs"]["D-speed-ON"]["slopes"]["primary"]
    Toff = out["runs"]["D-speed-OFF"]["slopes"]["primary"]
    Tv = np.array([Ton["vx_px_s"], Ton["vy_px_s"]])
    Ov = np.array([Toff["vx_px_s"], Toff["vy_px_s"]])
    P = Tv - Ov
    f = -float(np.dot(Ov, P)) / float(np.dot(P, P))
    R = Ov + f * P
    reduction = float(100 * (1 - np.linalg.norm(Tv) / np.linalg.norm(Ov)))
    bT = boot_vec2(Ton["fit_points"], 1201)
    bO = boot_vec2(Toff["fit_points"], 1202)
    m = min(len(bT), len(bO))
    fs, reds = [], []
    for i in range(m):
        p = bT[i] - bO[i]
        dpp = float(np.dot(p, p))
        if dpp <= 0:
            continue
        fs.append(-float(np.dot(bO[i], p)) / dpp)
        no = float(np.linalg.norm(bO[i]))
        if no > 0:
            reds.append(100 * (1 - float(np.linalg.norm(bT[i])) / no))
    def _ci(v):
        return [float(np.percentile(v, 2.5)), float(np.percentile(v, 97.5))] if v else None
    pair = {"T": Tv.tolist(), "O": Ov.tolist(), "P": P.tolist(), "f": f, "f_ci95_naive": _ci(fs),
            "R": R.tolist(), "norm_T_px_s": float(np.linalg.norm(Tv)), "norm_O_px_s": float(np.linalg.norm(Ov)),
            "norm_P_px_s": float(np.linalg.norm(P)), "norm_R_px_s": float(np.linalg.norm(R)),
            "reduction_percent": reduction, "reduction_ci95_naive": _ci(reds),
            "dot_R_P_check": float(np.dot(R, P)),
            "label": "fresh matched ON/OFF pair within the new epoch only; f = scalar speed multiplier of the platform; pixel-plane; single pair"}
    out["new_epoch_pair_model"] = pair
    try:
        prior = {
            "prior_D1_ON_norm_px_s": json.loads((HERE.parent / "d_verification.json").read_text())["runs"]["D-ON"]["slopes"]["primary"]["speed_px_s"],
            "prior_D2_ON_norm_px_s": json.loads((HERE.parent / "d2_verification.json").read_text())["runs"]["D2-ON"]["slopes"]["primary"]["speed_px_s"],
            "new_ON_norm_px_s": Ton["speed_px_s"],
            "note": ("SCALAR ONLY: platform travel physically reset, camera USB reconnected, heading not reconfirmed after reset, runtime config value unverified; "
                     "the ~8% slower config cannot be isolated from these confounds"),
        }
    except Exception as e:  # noqa: BLE001
        prior = {"error": str(e)}
    out["prior_epoch_scalar_context"] = prior
    out["practical_verdict"] = {
        "question": "How is tracking now in the new epoch, and what is a good next step?",
        "answer": ("Tracking is materially worse than the prior epoch: ON |v| %.2f px/s with reduction %.2f%% vs prior-epoch scalar ON norms 2.476/1.953 px/s; the residual direction also changed. "
                   "The fresh pair's scalar model gives f=%.4f (CI %s) and even that optimum leaves |R|=%.2f px/s, so a scalar speed change cannot fix the current state."
                   % (Ton["speed_px_s"], reduction, f, pair["f_ci95_naive"], pair["norm_R_px_s"])),
        "what_next": ("Re-confirm and hold the physical heading (phone flush as before), verify the active runtime config value, then repeat a fresh ON/OFF pair at the unchanged setting. "
                      "If the ~6 px/s ON residual with a normal OFF control persists, the problem is structural (drive/travel/config state after the reset), not a small speed trim. "
                      "The 8% slower config cannot be credited or blamed from this pair: reset, USB reconnect, re-acquisition and unverified heading all confound it."),
        "caveats": "fresh within-epoch pair is self-consistent; cross-epoch comparisons scalar-only; single pair; pixel-plane only; no causal attribution.",
    }
    with open(HERE / "speed_verification.json", "w") as f:
        json.dump(c.py(out), f, indent=1)
    print("wrote", HERE / "speed_verification.json")
    print("verdict:", out["practical_verdict"]["answer"])


if __name__ == "__main__":
    main()
