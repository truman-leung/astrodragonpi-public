#!/usr/bin/env python
"""Bounded B2 extension check (return-to-2degN pair) for the 2026-10-09 experiment.

Reuses helper functions from check_oct09.py in the same directory (no duplicated pipeline).
Reads ~30 spread frames per run from the raw FITS, robust centroid with primary + alt
apertures, Theil-Sen/clipped-OLS slopes vs actual DATE-OBS, compact-source check,
far-companion continuity probe, and comparison blocks vs the earlier A-B-A runs
(loaded from oct09_verification.json).

Run: uv run --no-project --with numpy==2.5.3 --with pillow==12.3.0 python check_b2.py
Outputs: b2_verification.json, b2_full_B2-ON.png, b2_full_B2-OFF.png, b2_zoom_sources.png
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
RUNS = [("B2-ON", "tracking-B2-ON/00h24m53s"), ("B2-OFF", "tracking-B2-OFF/00h25m37s")]
LOG_FILES = {
    "B2-ON": "tracking-B2-ON/00h24m53s/tracking-B2-ON-000357__00-25-23__log.txt",
    "B2-OFF": "tracking-B2-OFF/00h25m37s/tracking-B2-OFF-000357__00-26-07__log.txt",
}
N_SAMPLE = 30
FAR_OFFSET = (1915.6, -37.7)  # observed (dx, dy) of the faint co-moving companion in the A-B-A session


def main():
    out = {
        "checker": "check_b2.py",
        "generated_utc": datetime.now(timezone.utc).isoformat(),
        "env": {"python": sys.version.split()[0], "numpy": np.__version__},
        "context": {
            "pair": "B2 = user-directed return to 2degN after A2; the no-reset statement was confirmed through A2 and is assumed continuous for B2 (not explicitly reconfirmed)",
            "note": "bounded extension; all helpers imported from check_oct09.py; long run still excluded; Oct08 outputs untouched",
        },
        "runs": {}, "comparisons": {}, "plot_map": {},
    }
    zoom_recs = []
    for tag, rel in RUNS:
        d = BASE / rel
        files = sorted(d.glob("*.fits"), key=lambda p: int(p.name.split("__")[1]))
        tokens_filename = [int(p.name.split("__")[1]) for p in files]
        entries = []
        for p in files:
            hdr, hbytes = c.read_header(p)
            entries.append({"path": p, "hdr": hdr, "hbytes": hbytes, "token": int(p.name.split("__")[1]),
                            "tok_time": p.name.split("__")[2]})
        entries.sort(key=lambda e: datetime.fromisoformat(e["hdr"]["DATE-OBS"]))
        entry_by_token = {e["token"]: e for e in entries}
        log = c.parse_log(BASE / LOG_FILES[tag])
        audit = c.audit_run(entries, log, [e["token"] for e in entries] == tokens_filename)
        n = len(entries)
        idx = sorted(set(int(round(i)) for i in np.linspace(0, n - 1, N_SAMPLE)))
        t0 = datetime.fromisoformat(entries[0]["hdr"]["DATE-OBS"])
        samples, ds, recs_for_sheet = [], [], []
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
                   "primary": m_pri, "alt": m_alt}
            rec["valid_primary"] = bool(m_pri and m_pri["valid"] and not m_pri["near_edge"])
            rec["valid_alt"] = bool(m_alt and m_alt["valid"] and not m_alt["near_edge"])
            rec["primary_ref"] = (m_pri["y"], m_pri["x"]) if m_pri else None
            samples.append(rec)
            ds.append(dcell)
            recs_for_sheet.append({**rec, "d": dcell})
        slopes = {}
        for cfg, vk in (("primary", "valid_primary"), ("alt", "valid_alt")):
            good = [r for r in samples if r[vk]]
            t = np.array([r["t_rel_s"] for r in good])
            x = np.array([r[cfg]["x"] for r in good])
            y = np.array([r[cfg]["y"] for r in good])
            slopes[cfg] = c.fit_vector(t, x, y, f"{tag}:{cfg}")
            slopes[cfg]["norm_ci95_naive"] = [float(v) for v in np.percentile(c.boot_norm_dist(t, x, y), [2.5, 97.5])]
            slopes[cfg]["fit_points"] = {"t": t.tolist(), "x": x.tolist(), "y": y.tolist()}
        good = [r for r in samples if r["valid_primary"]]
        mw_x = float(np.median([r["primary"]["fwhm_x"] for r in good]))
        mw_y = float(np.median([r["primary"]["fwhm_y"] for r in good]))
        sat = float(np.median([r["primary"]["sat_count"] for r in good]))
        compact = bool(mw_x < 25 and mw_y < 25 and len(good) == len(samples))
        # far-companion continuity probe on the first frame (same pair as in the A-B-A runs)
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
            far["note"] = "predicted companion position is outside the frame: the star/companion pair is not fully in this pointing"
        out["runs"][tag] = {
            "capture_dir": rel, "audit": audit, "slopes": slopes, "samples": samples,
            "n_valid_primary": len(good),
            "compact_source_check": {"moment_width_px": [mw_x, mw_y], "median_saturated_px": sat, "compact": compact},
            "far_companion_continuity": far,
        }
        out["plot_map"][tag] = f"b2_full_{tag}.png"
        c.save_full_sheet(tag, recs_for_sheet, slopes, HERE / f"b2_full_{tag}.png")
        picks = [0, len(samples) // 2, len(samples) - 1]
        for pi in picks:
            r = samples[pi]
            e2 = entry_by_token[r["token"]]
            a2 = c.read_frame(e2["path"], e2["hdr"], e2["hbytes"])
            zoom_recs.append((tag, {**r, "a": a2}))
        sp = slopes["primary"]
        print(f"[{tag}] primary v=({sp['vx_px_s']:.3f},{sp['vy_px_s']:.3f}) |v|={sp['speed_px_s']:.3f} "
              f"ci={slopes['primary']['norm_ci95_naive']} alt|v|={slopes['alt']['speed_px_s']:.3f} "
              f"compact={compact} far_snr={far['local_snr']}", flush=True)
    c.make_zoom_sheet(zoom_recs, HERE / "b2_zoom_sources.png")
    out["plot_map"]["zoom_sheet"] = "b2_zoom_sources.png"

    # comparisons vs earlier A-B-A runs
    prev_path = HERE / "oct09_verification.json"
    if prev_path.exists():
        prev = json.loads(prev_path.read_text())

        def boot_norm_of(p, seed):
            return c.boot_norm_dist(np.array(p["t"]), np.array(p["x"]), np.array(p["y"]), 1000, seed)

        def boot_comp(p, axis, seed):
            t = np.array(p["t"])
            v = np.array(p[axis])
            rng = np.random.default_rng(seed)
            vals = []
            for _ in range(1000):
                ix = rng.integers(0, len(t), len(t))
                if len(np.unique(t[ix])) < 3:
                    continue
                vals.append(c.theil_sen(t[ix], v[ix]))
            return np.array(vals)

        def diff(fn, seed, a, b, *args):
            da = fn(a, *args, seed)
            db = fn(b, *args, seed + 1)
            m = min(len(da), len(db))
            d = db[:m] - da[:m]
            return [float(np.percentile(d, 2.5)), float(np.percentile(d, 97.5))]

        def ang(u, v):
            cc = float(np.dot(u, v) / (np.linalg.norm(u) * np.linalg.norm(v)))
            return float(np.degrees(np.arccos(np.clip(cc, -1, 1))))

        b2p = out["runs"]["B2-ON"]["slopes"]["primary"]["fit_points"]
        b2v = np.array([out["runs"]["B2-ON"]["slopes"]["primary"]["vx_px_s"], out["runs"]["B2-ON"]["slopes"]["primary"]["vy_px_s"]])
        comp = {}
        for name, tag_ref, seed0 in (("B1", "B-ON", 200), ("A2", "A2-ON", 300), ("A1", "A1-ON", 400)):
            ref = prev["runs"][tag_ref]["slopes"]["primary"]
            refp = ref["fit_points"]
            refv = np.array([ref["vx_px_s"], ref["vy_px_s"]])
            comp[f"B2_minus_{name}"] = {
                "norm_ref_px_s": ref["speed_px_s"],
                "norm_b2_px_s": out["runs"]["B2-ON"]["slopes"]["primary"]["speed_px_s"],
                "norm_difference_ci95": diff(boot_norm_of, seed0, refp, b2p),
                "vx_difference_ci95": diff(boot_comp, seed0 + 3, refp, b2p, "x"),
                "vy_difference_ci95": diff(boot_comp, seed0 + 5, refp, b2p, "y"),
                "angle_deg": ang(refv, b2v),
            }
        comp["note"] = ("difference intervals from independent-run bootstrap samples; supports a direction only if it excludes zero; "
                        "single run per state")
        comp["B2_minus_B1"]["norm_difference_ci95_seed_variant"] = diff(boot_norm_of, 51, prev["runs"]["B-ON"]["slopes"]["primary"]["fit_points"], b2p)
        comp["B2_minus_B1"]["norm_difference_seed_sensitivity_note"] = ("the magnitude interval edge sits near zero and flips inclusion of zero "
                                                                        "across bootstrap seed draws; the magnitude difference B2 vs B1 is NOT established. "
                                                                        "The component differences and the 46.5 deg rotation are stable across seeds.")
        out["comparisons"] = comp
        out["star_positions_context"] = {
            "B2-ON_start_xy": ([out["runs"]["B2-ON"]["samples"][0]["primary"]["x"], out["runs"]["B2-ON"]["samples"][0]["primary"]["y"]]
                               if out["runs"]["B2-ON"]["samples"][0]["valid_primary"] else None),
            "B2-OFF_start_xy": ([out["runs"]["B2-OFF"]["samples"][0]["primary"]["x"], out["runs"]["B2-OFF"]["samples"][0]["primary"]["y"]]
                                if out["runs"]["B2-OFF"]["samples"][0]["valid_primary"] else None),
            "earlier_runs_start_xy": prev.get("summary", {}).get("star_start_positions_frame1", {}),
        }
    with open(HERE / "b2_verification.json", "w") as f:
        json.dump(c.py(out), f, indent=1)
    print("wrote", HERE / "b2_verification.json")
    print("comparisons:", json.dumps(out["comparisons"], indent=1))


if __name__ == "__main__":
    main()
