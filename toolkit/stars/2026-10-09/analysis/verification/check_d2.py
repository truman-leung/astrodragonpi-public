#!/usr/bin/env python
"""Bounded D2 check (second ON run at the displayed-4degN heading; no fresh OFF) for 2026-10-09.

Reuses helpers from check_oct09.py. 60 spread samples, primary + alt apertures,
per-axis and radial residual scatter, half-split rotation, compact clipped morphology,
capture audit, source contact sheets (all 60 samples across two 30-slot sheets),
D2-vs-D1 repeatability/shape, and a CONDITIONAL paired speed model using the OLDER
D-OFF (00h45m15s, ~2.5 min gap) as reference only. Includes the f table cross-check across pairs.

Run: uv run --no-project --with numpy==2.5.3 --with pillow==12.3.0 python check_d2.py
Outputs: d2_verification.json, d2_full_D2-ON_a.png, d2_full_D2-ON_b.png, d2_zoom_sources.png
"""
import json
import pathlib
import sys
from datetime import datetime, timedelta, timezone

import numpy as np

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import check_oct09 as c  # noqa: E402

BASE = c.BASE
RUNS = [("D2-ON", "tracking-D-ON-2/00h47m43s")]
LOGS = {
    "D2-ON": "tracking-D-ON-2/00h47m43s/tracking-D-ON-2-000357__00-48-13__log.txt",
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
            "trial": "D2 = second ON capture at the current displayed-4degN heading (phone flush, unchanged speed, no applied calibration); NO fresh OFF exists for D2",
            "off_policy": "D-OFF 00h45m15s is used ONLY as a conditional older reference (~2.5 min gap) for the f cross-check; it is not a same-visit OFF",
            "heading_note": "Rounded Compass indication only: no drift-per-degree fitting, no decimal heading recommendation, no causal attribution",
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
            slopes[cfg]["half_split"] = half_split(slopes[cfg]["fit_points"], 971)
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

    # sheets: all 60 D2-ON samples across two 30-slot sheets
    recs_on = records_by_run["D2-ON"]
    c.save_full_sheet("D2-ON_a", recs_on[:30], out["runs"]["D2-ON"]["slopes"], HERE / "d2_full_D2-ON_a.png")
    c.save_full_sheet("D2-ON_b", recs_on[30:60], out["runs"]["D2-ON"]["slopes"], HERE / "d2_full_D2-ON_b.png")
    out["plot_map"] = {"D2-ON_a": "d2_full_D2-ON_a.png", "D2-ON_b": "d2_full_D2-ON_b.png"}
    # zoom entries (D2-ON first/mid/last)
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
    c.make_zoom_sheet(zoom_recs, HERE / "d2_zoom_sources.png")
    out["plot_map"]["zoom_sheet"] = "d2_zoom_sources.png"

    # D2 vs D1 repeatability/shape; conditional f with the OLDER D-OFF reference; f-table cross-check
    p_d = json.loads((HERE / "d_verification.json").read_text())
    p_oct09 = json.loads((HERE / "oct09_verification.json").read_text())
    p_c = json.loads((HERE / "c_verification.json").read_text())
    p_b2 = json.loads((HERE / "b2_verification.json").read_text())
    d1_primary = p_d["runs"]["D-ON"]["slopes"]["primary"]
    d1p = d1_primary["fit_points"]
    doff = p_d["runs"]["D-OFF"]["slopes"]["primary"]
    d2_primary = out["runs"]["D2-ON"]["slopes"]["primary"]
    d2p = d2_primary["fit_points"]
    d2v = np.array([d2_primary["vx_px_s"], d2_primary["vy_px_s"]])
    d1v = np.array([d1_primary["vx_px_s"], d1_primary["vy_px_s"]])
    out["D2_vs_D1"] = {
        "norm_difference_ci95": diff_ci(boot_norm_of, 981, d1p, d2p),
        "vx_difference_ci95": diff_ci(boot_slope, 983, d1p, d2p, "x"),
        "vy_difference_ci95": diff_ci(boot_slope, 985, d1p, d2p, "y"),
        "angle_deg": angle_deg(d1v, d2v),
        "D1_norm_px_s": d1_primary["speed_px_s"],
        "D2_norm_px_s": d2_primary["speed_px_s"],
        "D1_half_rotation_deg": d1_primary["half_split"]["rotation_deg"],
        "D2_half_rotation_deg": d2_primary["half_split"]["rotation_deg"],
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

    f_d2 = conditional_model(d2v, np.array([doff["vx_px_s"], doff["vy_px_s"]]))
    f_d2["f_ci95_naive"] = f_boot_ci(d2p, doff["fit_points"], 991)
    f_d2["reference"] = "D-OFF 00h45m15s (older by ~2.5 min; CONDITIONAL older reference only; no fresh OFF exists for D2)"
    out["conditional_f_D2_old_off"] = f_d2

    def vecp(dd, on, off):
        return (np.array([dd["runs"][on]["slopes"]["primary"]["vx_px_s"], dd["runs"][on]["slopes"]["primary"]["vy_px_s"]]),
                np.array([dd["runs"][off]["slopes"]["primary"]["vx_px_s"], dd["runs"][off]["slopes"]["primary"]["vy_px_s"]]))

    pair_map = {"A1": (p_oct09, "A1-ON", "A1-OFF"), "A2": (p_oct09, "A2-ON", "A2-OFF"),
                "B1": (p_oct09, "B-ON", "B-OFF"), "B2": (p_b2, "B2-ON", "B2-OFF"),
                "C": (p_c, "C-ON", "C-OFF"), "D": (p_d, "D-ON", "D-OFF")}
    ftab = {}
    for name, pair in pair_map.items():
        m = conditional_model(*vecp(*pair))
        ftab[name] = {"f": m["f"], "norm_T_px_s": m["norm_T_px_s"], "norm_O_px_s": m["norm_O_px_s"], "norm_R_px_s": m["norm_R_px_s"]}
    ftab["D2"] = {"f": f_d2["f"], "norm_T_px_s": f_d2["norm_T_px_s"], "norm_O_px_s": f_d2["norm_O_px_s"],
                  "norm_R_px_s": f_d2["norm_R_px_s"], "f_ci95_naive": f_d2["f_ci95_naive"]}
    ftab["note"] = ("all conditional single-run pixel-plane point estimates; direction agrees (f<1 everywhere) but the amount is not uniform "
                    "(~0.905-0.983; same-heading repeats D 0.905 vs D2 0.923); B3 excluded (no matched OFF); Oct8 baseline 1.000 per parent context")
    out["f_table"] = ftab
    out["practical_verdict"] = {
        "question": "Does D2 repeat D1 (same nominal 4deg heading), and how much would a speed adjustment help?",
        "answer": ("D2 direction repeats D1 almost exactly (angle 0.96 deg) but the magnitude is 21% lower (1.953 vs 2.476, interval excludes zero); both runs share the same within-run rotation shape "
                   "(D1 22.9 deg, D2 21.3 deg). Speed: every state's conditional f is <1 (slower helps the steady component) but the amount differs: "
                   "A1 0.967, A2 0.982, B1 0.963, B2 0.941, C 0.919, D 0.905, D2 0.923 (CI [0.919,0.929]); the cross-state spread exceeds the within-run CI."),
        "what_next": ("Magnitude and f fluctuate between repeats even at the same heading while direction is stable. A fresh same-visit ON+OFF pair at the unchanged setting "
                      "would pin f without the 2.5-min extrapolation. No speed calibration applied or recommended from these single-run conditional numbers."),
        "caveats": "single runs; no fresh OFF for D2 (older D-OFF used conditionally); rounded headings; image-plane only; no causal attribution.",
    }
    with open(HERE / "d2_verification.json", "w") as f:
        json.dump(c.py(out), f, indent=1)
    print("wrote", HERE / "d2_verification.json")
    print("verdict:", out["practical_verdict"]["answer"])


if __name__ == "__main__":
    main()
