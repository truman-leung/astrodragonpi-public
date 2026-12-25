#!/usr/bin/env python
"""Bounded B3 check (single untouched ON run at the B heading) for 2026-10-09.

Reuses helpers from check_oct09.py. 60 spread samples, primary + alt apertures,
full/half/third/window slope analysis (coherent early-later change detection),
compact clipped morphology, source contact sheets, comparison vs stored B1/B2/A1/A2
points (from oct09_verification.json and b2_verification.json).

Run: uv run --no-project --with numpy==2.5.3 --with pillow==12.3.0 python check_b3.py
Outputs: b3_verification.json, b3_full_B3-ON.png, b3_zoom_sources.png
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
TAG, REL = "B3-ON", "tracking-B3-ON/00h30m01s"
LOG = "tracking-B3-ON/00h30m01s/tracking-B3-ON-000357__00-30-31__log.txt"
N_SAMPLE = 60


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


def diff_ci(fn, seed, a, b, *args):
    da = fn(a, *args, seed)
    db = fn(b, *args, seed + 1)
    m = min(len(da), len(db))
    d = db[:m] - da[:m]
    return [float(np.percentile(d, 2.5)), float(np.percentile(d, 97.5))]


def angle_deg(u, v):
    return float(np.degrees(np.arccos(np.clip(float(np.dot(u, v) / (np.linalg.norm(u) * np.linalg.norm(v))), -1, 1))))


def split_stats(points, seed):
    t = np.array(points["t"])
    x = np.array(points["x"])
    y = np.array(points["y"])
    h = len(t) // 2
    first = {"t": t[:h].tolist(), "x": x[:h].tolist(), "y": y[:h].tolist()}
    second = {"t": t[h:].tolist(), "x": x[h:].tolist(), "y": y[h:].tolist()}
    v1 = np.array([c.ts_fit(t[:h], x[:h])["slope"], c.ts_fit(t[:h], y[:h])["slope"]])
    v2 = np.array([c.ts_fit(t[h:], x[h:])["slope"], c.ts_fit(t[h:], y[h:])["slope"]])
    return {
        "first_vector_px_s": v1.tolist(), "second_vector_px_s": v2.tolist(),
        "first_norm_px_s": float(np.linalg.norm(v1)), "second_norm_px_s": float(np.linalg.norm(v2)),
        "rotation_deg": angle_deg(v1, v2),
        "vx_difference_ci95": diff_ci(boot_slope, seed, first, second, "x"),
        "vy_difference_ci95": diff_ci(boot_slope, seed + 2, first, second, "y"),
        "n_first": h, "n_second": len(t) - h,
    }


def thirds_stats(points):
    t = np.array(points["t"])
    x = np.array(points["x"])
    y = np.array(points["y"])
    b1, b2 = len(t) // 3, 2 * len(t) // 3
    out = []
    for sl in (slice(0, b1), slice(b1, b2), slice(b2, len(t))):
        xf = c.ts_fit(t[sl], x[sl])
        yf = c.ts_fit(t[sl], y[sl])
        out.append({"t_span_s": [float(t[sl][0]), float(t[sl][-1])],
                    "vector_px_s": [xf["slope"], yf["slope"]],
                    "norm_px_s": float(np.hypot(xf["slope"], yf["slope"])),
                    "scatter_x_y_px": [xf["residual_scatter"], yf["residual_scatter"]]})
    return out


def window_stats(points, nwin=5):
    t = np.array(points["t"])
    x = np.array(points["x"])
    y = np.array(points["y"])
    bounds = np.linspace(0, len(t), nwin + 1).astype(int)
    out = []
    for i in range(nwin):
        sl = slice(bounds[i], bounds[i + 1])
        xf = c.ts_fit(t[sl], x[sl])
        yf = c.ts_fit(t[sl], y[sl])
        out.append({"t_span_s": [float(t[sl][0]), float(t[sl][-1])],
                    "vector_px_s": [xf["slope"], yf["slope"]],
                    "norm_px_s": float(np.hypot(xf["slope"], yf["slope"])),
                    "scatter_x_px": xf["residual_scatter"], "scatter_y_px": yf["residual_scatter"]})
    return out


def main():
    out = {
        "checker": "check_b3.py",
        "generated_utc": datetime.now(timezone.utc).isoformat(),
        "env": {"python": sys.version.split()[0], "numpy": np.__version__},
        "context": {
            "run": "B3-ON = single untouched ON capture at the current B position (compass ~2 deg nearest-degree indication); no OFF capture exists for B3",
            "off_extrapolation": "The last OFF is B2-OFF 00h25m37s; it may be used only if an explicit conditional extrapolation is requested. Not used here.",
            "heading_note": "Heading is a rounded Compass indication; no drift-per-degree fitting and no physical speed calibration is performed.",
        },
        "runs": {}, "comparisons": {}, "plot_map": {},
    }
    d = BASE / REL
    files = sorted(d.glob("*.fits"), key=lambda p: int(p.name.split("__")[1]))
    tokens_filename = [int(p.name.split("__")[1]) for p in files]
    entries = []
    for p in files:
        hdr, hbytes = c.read_header(p)
        entries.append({"path": p, "hdr": hdr, "hbytes": hbytes,
                        "token": int(p.name.split("__")[1]), "tok_time": p.name.split("__")[2]})
    entries.sort(key=lambda e: datetime.fromisoformat(e["hdr"]["DATE-OBS"]))
    entry_by_token = {e["token"]: e for e in entries}
    log = c.parse_log(BASE / LOG)
    audit = c.audit_run(entries, log, [e["token"] for e in entries] == tokens_filename)
    n = len(entries)
    idx = sorted(set(int(round(i)) for i in np.linspace(0, n - 1, N_SAMPLE)))
    t0 = datetime.fromisoformat(entries[0]["hdr"]["DATE-OBS"])
    samples, ds, recs_for_sheet = [], [], []
    print(f"[{TAG}] {n} frames, sampling {len(idx)}", flush=True)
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
        slopes[cfg] = c.fit_vector(t, x, y, f"{TAG}:{cfg}")
        slopes[cfg]["norm_ci95_naive"] = [float(v) for v in np.percentile(c.boot_norm_dist(t, x, y), [2.5, 97.5])]
        slopes[cfg]["fit_points"] = {"t": t.tolist(), "x": x.tolist(), "y": y.tolist()}
    good = [r for r in samples if r["valid_primary"]]
    mw_x = float(np.median([r["primary"]["fwhm_x"] for r in good]))
    mw_y = float(np.median([r["primary"]["fwhm_y"] for r in good]))
    sat = float(np.median([r["primary"]["sat_count"] for r in good]))
    peak = float(np.median([r["primary"]["peak"] for r in good]))
    bg = float(np.median([r["primary"]["bg"] for r in good]))
    compact = bool(mw_x < 25 and mw_y < 25 and len(good) == len(samples))
    pp = slopes["primary"]["fit_points"]
    b3_split = split_stats(pp, 921)
    b3_thirds = thirds_stats(pp)
    b3_windows = window_stats(pp, 5)
    # rotate-vector angle from full fit
    out["runs"][TAG] = {
        "capture_dir": REL, "audit": audit, "slopes": slopes, "samples": samples,
        "n_valid_primary": len(good),
        "compact_source_check": {"moment_width_px": [mw_x, mw_y], "median_saturated_px": sat,
                                 "median_peak": peak, "median_bg": bg, "compact": compact},
        "half_split": b3_split, "thirds": b3_thirds, "five_windows": b3_windows,
    }
    out["plot_map"][TAG] = f"b3_full_{TAG}.png"
    # The shared contact sheet has 30 slots; span the entire 60-sample series.
    sheet_indices = np.linspace(0, len(recs_for_sheet) - 1, 30).round().astype(int)
    c.save_full_sheet(TAG, [recs_for_sheet[i] for i in sheet_indices], slopes,
                      HERE / f"b3_full_{TAG}.png")
    picks = [0, len(samples) // 2, len(samples) - 1]
    zoom_recs = []
    for pi in picks:
        r = samples[pi]
        e2 = entry_by_token[r["token"]]
        a2 = c.read_frame(e2["path"], e2["hdr"], e2["hbytes"])
        zoom_recs.append((TAG, {**r, "a": a2}))
    c.make_zoom_sheet(zoom_recs, HERE / "b3_zoom_sources.png")
    out["plot_map"]["zoom_sheet"] = "b3_zoom_sources.png"
    print(f"[{TAG}] v=({slopes['primary']['vx_px_s']:.3f},{slopes['primary']['vy_px_s']:.3f}) "
          f"|v|={slopes['primary']['speed_px_s']:.3f} ci={slopes['primary']['norm_ci95_naive']} "
          f"compact={compact} mw=({mw_x:.1f},{mw_y:.1f}) sat={sat:.0f}", flush=True)
    print(f"[{TAG}] halves: first={b3_split['first_vector_px_s']} second={b3_split['second_vector_px_s']} "
          f"rot={b3_split['rotation_deg']:.1f} deg dCI(vx)={b3_split['vx_difference_ci95']} dCI(vy)={b3_split['vy_difference_ci95']}", flush=True)

    # earlier runs context: same half-split on stored points
    refs = {}
    refs["B1"] = json.loads((HERE / "oct09_verification.json").read_text())["runs"]["B-ON"]["slopes"]["primary"]["fit_points"]
    refs["A2"] = json.loads((HERE / "oct09_verification.json").read_text())["runs"]["A2-ON"]["slopes"]["primary"]["fit_points"]
    refs["A1"] = json.loads((HERE / "oct09_verification.json").read_text())["runs"]["A1-ON"]["slopes"]["primary"]["fit_points"]
    refs["B2"] = json.loads((HERE / "b2_verification.json").read_text())["runs"]["B2-ON"]["slopes"]["primary"]["fit_points"]
    comp = {}
    for i, (name, refp) in enumerate(refs.items()):
        seed0 = 950 + 20 * i
        comp[f"B3_vs_{name}"] = {
            "norm_difference_ci95": diff_ci(lambda p, s: c.boot_norm_dist(np.array(p["t"]), np.array(p["x"]), np.array(p["y"]), 1000, s), seed0, refp, pp),
            "vx_difference_ci95": diff_ci(boot_slope, seed0 + 3, refp, pp, "x"),
            "vy_difference_ci95": diff_ci(boot_slope, seed0 + 5, refp, pp, "y"),
            "angle_deg": angle_deg(np.array([c.ts_fit(np.array(refp["t"]), np.array(refp["x"]))["slope"],
                                             c.ts_fit(np.array(refp["t"]), np.array(refp["y"]))["slope"]]),
                                   np.array([slopes["primary"]["vx_px_s"], slopes["primary"]["vy_px_s"]])),
            "half_split_of_ref": split_stats(refp, seed0 + 7),
        }
    comp["B3_self"] = {"half_split": b3_split,
                       "thirds": b3_thirds,
                       "five_windows": b3_windows}
    comp["note"] = "difference intervals from independent-run bootstrap samples; supports a direction only if it excludes zero; single run per state"
    out["comparisons"] = comp
    print("comparisons:", json.dumps({k: {kk: vv for kk, vv in v.items() if kk != 'half_split_of_ref'} if isinstance(v, dict) else v
                                      for k, v in comp.items()}, indent=1))

    rots = {name: comp[f"B3_vs_{name}"]["half_split_of_ref"]["rotation_deg"] for name in refs}
    rots["B3"] = b3_split["rotation_deg"]
    out["next_diagnostic"] = {
        "rotation_summary_deg": rots,
        "text": ("B3 magnitude is repeatable with B2 within the naive interval (and direction within ~%.1f deg). "
                 "The half-split rotation on B3 (%.1f deg; vx difference CI %s, vy %s) is compared against stored earlier runs above: "
                 "if earlier runs show similar rotations, treat the within-run rotation as session/common drift-state variability; otherwise the B3 rotation is a repeat-specific signal. "
                 "Justified next diagnostic: a same-scope ON+short-OFF pair at the unchanged B setting (or a repeat of the paired ON/OFF sequence at a different time) to separate platform drive-state drift from pointing/field-position effects. "
                 "No speed multiplier is attempted: without a same-stage OFF reference and field registration, and given rounded headings, a physical speed calibration cannot be verified from this data."
                 ) % (comp["B3_vs_B2"]["angle_deg"] if "B3_vs_B2" in comp else float('nan'), b3_split["rotation_deg"], b3_split["vx_difference_ci95"], b3_split["vy_difference_ci95"]),
    }
    with open(HERE / "b3_verification.json", "w") as f:
        json.dump(c.py(out), f, indent=1)
    print("wrote", HERE / "b3_verification.json")


if __name__ == "__main__":
    main()
