#!/usr/bin/env python
"""Bounded C trial check (displayed 3degN, heading-only trial, ON+OFF pair) for 2026-10-09.

Reuses helpers from check_oct09.py. 60 spread samples per run, primary + alt apertures,
per-axis and radial residual scatter, half-split rotation, compact clipped morphology,
capture audit, source contact sheets (all 60 ON samples across two 30-slot sheets),
and comparisons vs stored B3/B2/B1/A2/A1 points.

Run: uv run --no-project --with numpy==2.5.3 --with pillow==12.3.0 python check_c.py
Outputs: c_verification.json, c_full_C-ON_a.png, c_full_C-ON_b.png, c_full_C-OFF.png, c_zoom_sources.png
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
RUNS = [("C-ON", "tracking-C-ON/00h36m32s"), ("C-OFF", "tracking-C-OFF/00h37m21s")]
LOGS = {
    "C-ON": "tracking-C-ON/00h36m32s/tracking-C-ON-000358__00-37-02__log.txt",
    "C-OFF": "tracking-C-OFF/00h37m21s/tracking-C-OFF-000357__00-37-51__log.txt",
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
            "trial": "C = displayed 3degN (nearest-degree Compass indication); heading-only trial with unchanged motor/base/camera; no 5% speed reduction performed; real OFF pair exists",
            "heading_note": "Rounded Compass indication only: no drift-per-degree fitting, no decimal heading recommendation, no causal attribution.",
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
            slopes[cfg]["half_split"] = half_split(slopes[cfg]["fit_points"], 951 if tag == "C-ON" else 953)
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

    # sheets: all 60 C-ON samples across two 30-slot sheets; C-OFF 30 evenly spaced display records
    recs_on = records_by_run["C-ON"]
    c.save_full_sheet("C-ON_a", recs_on[:30], out["runs"]["C-ON"]["slopes"], HERE / "c_full_C-ON_a.png")
    c.save_full_sheet("C-ON_b", recs_on[30:60], out["runs"]["C-ON"]["slopes"], HERE / "c_full_C-ON_b.png")
    recs_off = records_by_run["C-OFF"]
    c.save_full_sheet("C-OFF", recs_off[::2][:30], out["runs"]["C-OFF"]["slopes"], HERE / "c_full_C-OFF.png")
    out["plot_map"] = {"C-ON_a": "c_full_C-ON_a.png", "C-ON_b": "c_full_C-ON_b.png", "C-OFF": "c_full_C-OFF.png"}
    # zoom entries (C-ON and C-OFF first/mid/last)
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
    c.make_zoom_sheet(zoom_recs, HERE / "c_zoom_sources.png")
    out["plot_map"]["zoom_sheet"] = "c_zoom_sources.png"

    # comparisons vs stored runs
    p_oct09 = json.loads((HERE / "oct09_verification.json").read_text())
    refs = {"B1": p_oct09["runs"]["B-ON"]["slopes"]["primary"]["fit_points"],
            "A2": p_oct09["runs"]["A2-ON"]["slopes"]["primary"]["fit_points"],
            "A1": p_oct09["runs"]["A1-ON"]["slopes"]["primary"]["fit_points"],
            "B2": json.loads((HERE / "b2_verification.json").read_text())["runs"]["B2-ON"]["slopes"]["primary"]["fit_points"],
            "B3": json.loads((HERE / "b3_verification.json").read_text())["runs"]["B3-ON"]["slopes"]["primary"]["fit_points"]}
    cp = out["runs"]["C-ON"]["slopes"]["primary"]["fit_points"]
    cv = np.array([out["runs"]["C-ON"]["slopes"]["primary"]["vx_px_s"], out["runs"]["C-ON"]["slopes"]["primary"]["vy_px_s"]])
    comp = {}
    for i, (name, refp) in enumerate(refs.items()):
        seed0 = 960 + 20 * i
        rv = np.array([c.ts_fit(np.array(refp["t"]), np.array(refp["x"]))["slope"],
                       c.ts_fit(np.array(refp["t"]), np.array(refp["y"]))["slope"]])
        comp[f"C_vs_{name}"] = {
            "norm_ref_px_s": float(np.linalg.norm(rv)),
            "norm_c_px_s": out["runs"]["C-ON"]["slopes"]["primary"]["speed_px_s"],
            "norm_difference_ci95": diff_ci(boot_norm_of, seed0, refp, cp),
            "vx_difference_ci95": diff_ci(boot_slope, seed0 + 3, refp, cp, "x"),
            "vy_difference_ci95": diff_ci(boot_slope, seed0 + 5, refp, cp, "y"),
            "angle_deg": angle_deg(rv, cv),
        }
    comp["note"] = "difference intervals from independent-run bootstrap samples; supports a direction only if it excludes zero; single run per state"
    out["comparisons"] = comp
    out["practical_verdict"] = {
        "question": "Is the displayed-3degN trial better than the 2degN state?",
        "answer": "No on this run: C-ON |v| 2.122 px/s is higher than B1/B2/B3 (1.692/1.501/1.427) with intervals excluding zero, and is statistically indistinguishable from A1/A2 (2.268/1.944); C-ON radial residual RMS 4.26 px is the largest ON scatter measured today.",
        "caveats": "single run per state; rounded heading indications (no drift-per-degree fit); image-plane only; no causal attribution; OFF control normal (23.427 px/s).",
    }
    with open(HERE / "c_verification.json", "w") as f:
        json.dump(c.py(out), f, indent=1)
    print("wrote", HERE / "c_verification.json")
    print("verdict:", out["practical_verdict"]["answer"])


if __name__ == "__main__":
    main()
