#!/usr/bin/env python
"""Bounded D trial check (displayed 4degN, heading-only with speed unchanged, ON+OFF pair) for 2026-10-09.

Reuses helpers from check_oct09.py. 60 spread samples per run, primary + alt apertures,
per-axis and radial residual scatter, half-split rotation, compact clipped morphology,
capture audit, source contact sheets (all 60 ON samples across two 30-slot sheets),
comparisons vs stored B1/B2/B3/C/A1/A2 points, and a CONDITIONAL paired speed model
(T=ON, O=own matched OFF, P=T-O, f=-(O.P)/(P.P), R=O+f.P) for D and context states.

Run: uv run --no-project --with numpy==2.5.3 --with pillow==12.3.0 python check_d.py
Outputs: d_verification.json, d_full_D-ON_a.png, d_full_D-ON_b.png, d_full_D-OFF.png, d_zoom_sources.png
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
RUNS = [("D-ON", "tracking-D-ON/00h44m27s"), ("D-OFF", "tracking-D-OFF/00h45m15s")]
LOGS = {
    "D-ON": "tracking-D-ON/00h44m27s/tracking-D-ON-000357__00-44-57__log.txt",
    "D-OFF": "tracking-D-OFF/00h45m15s/tracking-D-OFF-000357__00-45-45__log.txt",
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
            "trial": "D = displayed 4degN (rounded Compass indication); heading-only trial with speed explicitly unchanged; no speed trial applied; ON+OFF pair exists; for D the user flushed the phone against the platform side on a flat surface, giving a better-defined phone-base orientation but NOT verified true azimuth",
            "heading_note": "Rounded Compass indication only: no drift-per-degree fitting, no decimal heading recommendation, no causal attribution; C's nominal 3deg association is uncertain (possible phone movement) but C's measured motion is retained",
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
            slopes[cfg]["half_split"] = half_split(slopes[cfg]["fit_points"], 961 if tag == "D-ON" else 963)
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

    # sheets: all 60 D-ON samples across two 30-slot sheets; D-OFF 30 evenly spaced display records
    recs_on = records_by_run["D-ON"]
    c.save_full_sheet("D-ON_a", recs_on[:30], out["runs"]["D-ON"]["slopes"], HERE / "d_full_D-ON_a.png")
    c.save_full_sheet("D-ON_b", recs_on[30:60], out["runs"]["D-ON"]["slopes"], HERE / "d_full_D-ON_b.png")
    recs_off = records_by_run["D-OFF"]
    c.save_full_sheet("D-OFF", recs_off[::2][:30], out["runs"]["D-OFF"]["slopes"], HERE / "d_full_D-OFF.png")
    out["plot_map"] = {"D-ON_a": "d_full_D-ON_a.png", "D-ON_b": "d_full_D-ON_b.png", "D-OFF": "d_full_D-OFF.png"}
    # zoom entries (D-ON and D-OFF first/mid/last)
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
    c.make_zoom_sheet(zoom_recs, HERE / "d_zoom_sources.png")
    out["plot_map"]["zoom_sheet"] = "d_zoom_sources.png"

    # comparisons vs stored runs
    p_oct09 = json.loads((HERE / "oct09_verification.json").read_text())
    p_c = json.loads((HERE / "c_verification.json").read_text())
    p_b2 = json.loads((HERE / "b2_verification.json").read_text())
    refs = {"B1": p_oct09["runs"]["B-ON"]["slopes"]["primary"]["fit_points"],
            "A2": p_oct09["runs"]["A2-ON"]["slopes"]["primary"]["fit_points"],
            "A1": p_oct09["runs"]["A1-ON"]["slopes"]["primary"]["fit_points"],
            "B2": p_b2["runs"]["B2-ON"]["slopes"]["primary"]["fit_points"],
            "B3": json.loads((HERE / "b3_verification.json").read_text())["runs"]["B3-ON"]["slopes"]["primary"]["fit_points"],
            "C": p_c["runs"]["C-ON"]["slopes"]["primary"]["fit_points"]}
    dp = out["runs"]["D-ON"]["slopes"]["primary"]["fit_points"]
    dv = np.array([out["runs"]["D-ON"]["slopes"]["primary"]["vx_px_s"], out["runs"]["D-ON"]["slopes"]["primary"]["vy_px_s"]])
    comp = {}
    for i, (name, refp) in enumerate(refs.items()):
        seed0 = 980 + 20 * i
        rv = np.array([c.ts_fit(np.array(refp["t"]), np.array(refp["x"]))["slope"],
                       c.ts_fit(np.array(refp["t"]), np.array(refp["y"]))["slope"]])
        comp[f"D_vs_{name}"] = {
            "norm_ref_px_s": float(np.linalg.norm(rv)),
            "norm_d_px_s": out["runs"]["D-ON"]["slopes"]["primary"]["speed_px_s"],
            "norm_difference_ci95": diff_ci(boot_norm_of, seed0, refp, dp),
            "vx_difference_ci95": diff_ci(boot_slope, seed0 + 3, refp, dp, "x"),
            "vy_difference_ci95": diff_ci(boot_slope, seed0 + 5, refp, dp, "y"),
            "angle_deg": angle_deg(rv, dv),
        }
    comp["note"] = "difference intervals from independent-run bootstrap samples; supports a direction only if it excludes zero; single run per state"
    out["comparisons"] = comp

    # CONDITIONAL paired speed model (T=ON, O=own matched OFF; single runs; parent computes independently)
    def conditional_model(T, O):
        T = np.asarray(T, float)
        O = np.asarray(O, float)
        P = T - O
        dpp = float(np.dot(P, P))
        res = {"T": T.tolist(), "O": O.tolist(), "P": P.tolist(),
               "norm_T_px_s": float(np.linalg.norm(T)), "norm_O_px_s": float(np.linalg.norm(O)),
               "norm_P_px_s": float(np.linalg.norm(P)),
               "reduction_percent": float(100 * (1 - np.linalg.norm(T) / np.linalg.norm(O)))}
        if dpp > 0:
            f = -float(np.dot(O, P)) / dpp
            R = O + f * P
            res.update({"f": f, "R": R.tolist(), "norm_R_px_s": float(np.linalg.norm(R)),
                        "predicted_norm_change_px_s": float(np.linalg.norm(T) - np.linalg.norm(R)),
                        "dot_R_P_check": float(np.dot(R, P))})
        return res

    cond = {}
    cond["D"] = conditional_model(dv, np.array([out["runs"]["D-OFF"]["slopes"]["primary"]["vx_px_s"],
                                                out["runs"]["D-OFF"]["slopes"]["primary"]["vy_px_s"]]))
    cond["C"] = conditional_model(np.array([p_c["runs"]["C-ON"]["slopes"]["primary"]["vx_px_s"], p_c["runs"]["C-ON"]["slopes"]["primary"]["vy_px_s"]]),
                                  np.array([p_c["runs"]["C-OFF"]["slopes"]["primary"]["vx_px_s"], p_c["runs"]["C-OFF"]["slopes"]["primary"]["vy_px_s"]]))
    cond["B2"] = conditional_model(np.array([p_b2["runs"]["B2-ON"]["slopes"]["primary"]["vx_px_s"], p_b2["runs"]["B2-ON"]["slopes"]["primary"]["vy_px_s"]]),
                                   np.array([p_b2["runs"]["B2-OFF"]["slopes"]["primary"]["vx_px_s"], p_b2["runs"]["B2-OFF"]["slopes"]["primary"]["vy_px_s"]]))
    out["conditional_paired_speed_model"] = {
        "models": cond,
        "label": "CONDITIONAL ONLY: the state's own matched OFF pair defines O; f is a scalar speed multiplier; single runs, no exhaustive registration, rounded headings; the parent computes f independently.",
    }
    out["practical_verdict"] = {
        "question": "Is the displayed-4degN trial better than the 2degN state, and what remains next?",
        "answer": "No: D-ON |v| 2.476 px/s is higher than every B measurement (B1/B2/B3 = 1.692/1.501/1.427) and higher than C (2.122; angle between C and D only 3.5 deg), with intervals excluding zero; D also shows the largest ON radial scatter measured so far (RMS 4.92 px). The ordering (B best, worsening through C to D) is monotone on single runs, but headings are rounded and C's nominal association is uncertain.",
        "what_next": "The conditional model suggests a ~5-10% SLOWER scalar speed (f=0.905 D / 0.919 C / 0.941 B2) would shrink the residual to ~0.36-0.44 px/s IF the model holds, but f varies by state, the perpendicular remainder cannot be removed by speed changes, and the model is single-run and unregistered. The more consistent practical step is returning toward the 2deg mark and repeating the paired ON/OFF scope there (optionally also at the 1deg mark) rather than adding further one-off heading increments. No speed trial applied or recommended by this check; f values provided as a conditional cross-check only.",
        "caveats": "single run per state; rounded heading indications; image-plane only; no causal attribution; OFF controls normal (D-OFF 23.330 px/s).",
    }
    with open(HERE / "d_verification.json", "w") as f:
        json.dump(c.py(out), f, indent=1)
    print("wrote", HERE / "d_verification.json")
    print("verdict:", out["practical_verdict"]["answer"])


if __name__ == "__main__":
    main()
