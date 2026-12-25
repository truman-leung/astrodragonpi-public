#!/usr/bin/env python
"""Bounded check for the 5-minute long ON run + new 30 s OFF (original-speed epoch).

240 spread samples over the 300 s long run (full-sample trajectory exported and plotted),
30 s window rates/scatter, discontinuity candidates with a pre/post persistence test,
60-sample new OFF with direction comparison vs the old origspd OFF (conditional only),
source morphology/audit, sheets. Reuses helpers from ../check_oct09.py.

Run: uv run --no-project --with numpy==2.5.3 --with pillow==12.3.0 python check_origspd_long.py
Outputs: long_verification.json, long_full_a.png, long_full_b.png, long_full_OFF.png,
         long_zoom_sources.png, long_trajectory.png
"""
import json
import pathlib
import sys
from datetime import datetime, timedelta, timezone

import numpy as np
from PIL import Image, ImageDraw

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import check_oct09 as c  # noqa: E402

BASE = c.BASE
LONG = "tracking-D-origspd-on-5min/01h25m29s"
OFF = "tracking-D-origspd-off-30s/01h31m01s"
LOGS = {
    "long-ON": "tracking-D-origspd-on-5min/01h25m29s/tracking-D-origspd-on-5min-003502__01-30-29__log.txt",
    "new-OFF": "tracking-D-origspd-off-30s/01h31m01s/tracking-D-origspd-off-30s-000357__01-31-31__log.txt",
}
N_LONG, N_OFF = 240, 60


def radial_stats(t, x, y):
    fx = c.ts_fit(t, x)
    fy = c.ts_fit(t, y)
    rx = x - (fx["slope"] * t + fx["intercept"])
    ry = y - (fy["slope"] * t + fy["intercept"])
    r = np.hypot(rx, ry)
    return {"radial_robust_px": float(1.4826 * np.median(np.abs(r - np.median(r)))),
            "radial_rms_px": float(np.sqrt((r ** 2).mean())),
            "radial_p95_px": float(np.percentile(r, 95))}


def measure_run(rel, n_sample):
    d = BASE / rel
    files = sorted(d.glob("*.fits"), key=lambda p: int(p.name.split("__")[1]))
    tokens_filename = [int(p.name.split("__")[1]) for p in files]
    entries = []
    for p in files:
        hdr, hbytes = c.read_header(p)
        entries.append({"path": p, "hdr": hdr, "hbytes": hbytes,
                        "token": int(p.name.split("__")[1]), "tok_time": p.name.split("__")[2]})
    entries.sort(key=lambda e: datetime.fromisoformat(e["hdr"]["DATE-OBS"]))
    n = len(entries)
    idx = sorted(set(int(round(i)) for i in np.linspace(0, n - 1, n_sample)))
    t0 = datetime.fromisoformat(entries[0]["hdr"]["DATE-OBS"])
    samples, ds, recs_for_sheet = [], [], []
    for k in idx:
        e = entries[k]
        hdr, hbytes, p = e["hdr"], e["hbytes"], e["path"]
        tmid = datetime.fromisoformat(hdr["DATE-OBS"]) + timedelta(seconds=float(hdr["EXPTIME"]) / 2)
        a = c.read_frame(p, hdr, hbytes)
        cy0, cx0, dcell, s = c.coarse_peak(a)
        m_pri = c.measure(a, cy0, cx0, **c.CFG_PRIMARY)
        m_alt = c.measure(a, cy0, cx0, **c.CFG_ALT)
        rec = {"token": e["token"], "date_obs": hdr["DATE-OBS"], "t_rel_s": (tmid - t0).total_seconds(),
               "coarse_y": cy0, "coarse_x": cx0, "gain": hdr["GAIN"], "offset": hdr["OFFSET"],
               "primary": m_pri, "alt": m_alt, "d": dcell}
        rec["valid_primary"] = bool(m_pri and m_pri["valid"] and not m_pri["near_edge"])
        rec["valid_alt"] = bool(m_alt and m_alt["valid"] and not m_alt["near_edge"])
        rec["primary_ref"] = (m_pri["y"], m_pri["x"]) if m_pri else None
        samples.append({k2: v for k2, v in rec.items() if k2 != "d"})
        ds.append(dcell)
        recs_for_sheet.append(rec)
    return {"entries": entries, "samples": samples, "ds": ds, "recs": recs_for_sheet,
            "t0": t0, "n_frames": n, "span_s": (datetime.fromisoformat(entries[-1]["hdr"]["DATE-OBS"]) - t0).total_seconds(),
            "token_order_ok": [e["token"] for e in entries] == tokens_filename}


def fit_of(samples, cfg="primary"):
    good = [r for r in samples if r["valid_primary" if cfg == "primary" else "valid_alt"]]
    t = np.array([r["t_rel_s"] for r in good])
    x = np.array([r[cfg]["x"] for r in good])
    y = np.array([r[cfg]["y"] for r in good])
    fx = c.ts_fit(t, x)
    fy = c.ts_fit(t, y)
    return {"n_used": len(good), "vx_px_s": fx["slope"], "vy_px_s": fy["slope"],
            "speed_px_s": float(np.hypot(fx["slope"], fy["slope"])),
            "vx_ci95": c.boot_ci(t, x), "vy_ci95": c.boot_ci(t, y),
            "scatter_x_y_px": [fx["residual_scatter"], fy["residual_scatter"]],
            "radial": radial_stats(t, x, y),
            "fit_points": {"t": t.tolist(), "x": x.tolist(), "y": y.tolist()}}


def windows_of(samples, win_s=30.0):
    good = [r for r in samples if r["valid_primary"]]
    t = np.array([r["t_rel_s"] for r in good])
    x = np.array([r["primary"]["x"] for r in good])
    y = np.array([r["primary"]["y"] for r in good])
    out = []
    if not len(t):
        return out
    start = 0.0
    tmax = float(t[-1])
    while start < tmax:
        m = (t >= start) & (t < start + win_s)
        if m.sum() >= 5:
            fx = c.ts_fit(t[m], x[m])
            fy = c.ts_fit(t[m], y[m])
            out.append({"t_span_s": [float(t[m][0]), float(t[m][-1])], "n": int(m.sum()),
                        "vector_px_s": [fx["slope"], fy["slope"]],
                        "norm_px_s": float(np.hypot(fx["slope"], fy["slope"])),
                        "scatter_x_px": fx["residual_scatter"], "scatter_y_px": fy["residual_scatter"]})
        start += win_s
    return out


def step_events(samples, sx, sy, k_sigma=5.0):
    good = [r for r in samples if r["valid_primary"]]
    t = np.array([r["t_rel_s"] for r in good])
    x = np.array([r["primary"]["x"] for r in good])
    y = np.array([r["primary"]["y"] for r in good])
    raw = []
    for i in range(len(t) - 1):
        dt = t[i + 1] - t[i]
        if dt <= 0:
            continue
        vx = (x[i + 1] - x[i]) / dt
        vy = (y[i + 1] - y[i]) / dt
        raw.append((i, t[i + 1], dt, vx - sx, vy - sy, float(np.hypot(vx - sx, vy - sy))))
    if not raw:
        return {"sigma_px_s": None, "events": []}
    arr = np.array([r[5] for r in raw])
    rob = float(1.4826 * np.median(np.abs(arr - np.median(arr))))
    events = []
    for i, tv, dt, dvx, dvy, dn in raw:
        if rob > 0 and dn > k_sigma * rob:
            # persistence: drift-corrected median offset before vs after the step (5 samples each side)
            b = slice(max(0, i - 4), i + 1)
            a = slice(i + 1, min(len(t), i + 6))
            if a.start < a.stop:
                t_b = float(np.median(t[b]))
                t_a = float(np.median(t[a]))
                dx_after = float(np.median(x[a]) - np.median(x[b]) - sx * (t_a - t_b))
                dy_after = float(np.median(y[a]) - np.median(y[b]) - sy * (t_a - t_b))
                events.append({"t_s": float(tv), "dt_s": float(dt), "dvx_px_s": float(dvx), "dvy_px_s": float(dvy),
                               "dnorm_px_s": float(dn),
                               "persistent_offset_px": [dx_after, dy_after],
                               "persistent": bool(np.hypot(dx_after, dy_after) > 0.5 * dn * dt)})
            else:
                events.append({"t_s": float(tv), "dt_s": float(dt), "dvx_px_s": float(dvx), "dvy_px_s": float(dvy),
                               "dnorm_px_s": float(dn), "persistent_offset_px": None, "persistent": None})
    return {"sigma_px_s": rob, "events": events}


def scatter_decomposition(samples, win_s=30.0):
    good = [r for r in samples if r["valid_primary"]]
    t = np.array([r["t_rel_s"] for r in good])
    x = np.array([r["primary"]["x"] for r in good])
    y = np.array([r["primary"]["y"] for r in good])

    def rad(rx, ry):
        r = np.hypot(rx, ry)
        return {"radial_robust_px": float(1.4826 * np.median(np.abs(r - np.median(r)))),
                "radial_rms_px": float(np.sqrt((r ** 2).mean())),
                "radial_p95_px": float(np.percentile(r, 95))}

    lin_x = np.polyfit(t, x, 1)
    lin_y = np.polyfit(t, y, 1)
    rx1 = x - np.polyval(lin_x, t)
    ry1 = y - np.polyval(lin_y, t)
    q_x = np.polyfit(t, x, 2)
    q_y = np.polyfit(t, y, 2)
    rx2 = x - np.polyval(q_x, t)
    ry2 = y - np.polyval(q_y, t)
    rx3 = np.zeros_like(x)
    ry3 = np.zeros_like(y)
    start = 0.0
    while start <= t[-1]:
        m = (t >= start) & (t < start + win_s)
        if m.sum() >= 5:
            lx = np.polyfit(t[m], x[m], 1)
            ly = np.polyfit(t[m], y[m], 1)
            rx3[m] = x[m] - np.polyval(lx, t[m])
            ry3[m] = y[m] - np.polyval(ly, t[m])
        start += win_s
    return {"linear_fit": rad(rx1, ry1), "quadratic_fit": rad(rx2, ry2),
            "piecewise_30s": rad(rx3, ry3),
            "quadratic_coeffs": {"x": q_x.tolist(), "y": q_y.tolist()},
            "quadratic_implied_slope_change_over_run_px_s": [float(2 * q_x[0] * t[-1]), float(2 * q_y[0] * t[-1])],
            "note": "radial residual RMS per model; piecewise uses each 30 s window's own line"}


def make_trajectory_plot(samples, ds_list, out_path):
    W, H = 964, 545  # native / 4
    if ds_list:
        stack = np.stack(ds_list, axis=0)
        med = np.median(stack, axis=0)
        lo = float(np.median(med))
        hi = float(np.percentile(med, 99.9))
        if hi < lo + 50:
            hi = lo + 50
        base = c.stretch(med, lo, hi)
    else:
        base = np.zeros((H, W), dtype=np.uint8)
    im = Image.fromarray(np.ascontiguousarray(base), mode="L").convert("RGB")
    dr = ImageDraw.Draw(im)
    good = [r for r in samples if r["valid_primary"]]
    pts = [(r["primary"]["x"] / 4.0, r["primary"]["y"] / 4.0) for r in good]
    times = [r["t_rel_s"] for r in good]
    tmin, tmax = (min(times), max(times)) if times else (0, 1)
    for i in range(1, len(pts)):
        f = (times[i] - tmin) / max(tmax - tmin, 1e-9)
        col = (int(255 * f), 80, int(255 * (1 - f)))
        dr.line([pts[i - 1], pts[i]], fill=col, width=2)
    if pts:
        dr.ellipse([pts[0][0] - 5, pts[0][1] - 5, pts[0][0] + 5, pts[0][1] + 5], outline=(0, 255, 0), width=2)
        dr.ellipse([pts[-1][0] - 5, pts[-1][1] - 5, pts[-1][0] + 5, pts[-1][1] + 5], outline=(255, 230, 0), width=2)
        dr.text((6, 6), "long ON 300 s trajectory: green=start, yellow=end, blue=early -> red=late (color = time)", fill=(255, 255, 0))
    im.save(out_path)


def main():
    out = {"checker": "check_origspd_long.py", "generated_utc": datetime.now(timezone.utc).isoformat(),
           "env": {"python": sys.version.split()[0], "numpy": np.__version__},
           "context": {
               "runs": "tracking-D-origspd-on-5min/01h25m29s (5 min, 3502 frames, avg 11.73 fps) and tracking-D-origspd-off-30s/01h31m01s (30 s, 357 frames); original-speed (191100) restored epoch; D heading instructed unchanged",
               "policy": "bounded check; new-OFF comparison vs old origspd OFF is conditional and not a registration; pixel-plane only; no intervention claim",
           },
           "runs": {}, "plot_map": {}}
    L = measure_run(LONG, N_LONG)
    long_fit = fit_of(L["samples"])
    long_fit_alt = fit_of(L["samples"], "alt")
    out["runs"]["long-ON"] = {
        "capture_dir": LONG, "n_frames": L["n_frames"], "span_s": L["span_s"], "sampled": len(L["samples"]),
        "n_valid_primary": long_fit["n_used"],
        "fit": long_fit, "fit_alt": long_fit_alt,
        "windows_30s": windows_of(L["samples"]),
        "samples": L["samples"],
        "audit": c.audit_run(L["entries"], c.parse_log(BASE / LOGS["long-ON"]), L["token_order_ok"]),
    }
    ev = step_events(L["samples"], long_fit["vx_px_s"], long_fit["vy_px_s"])
    out["runs"]["long-ON"]["discontinuity_check"] = ev
    out["runs"]["long-ON"]["scatter_decomposition"] = scatter_decomposition(L["samples"])
    print(f"long: sampled={len(L['samples'])} used={long_fit['n_used']} v=({long_fit['vx_px_s']:.4f},{long_fit['vy_px_s']:.4f}) "
          f"|v|={long_fit['speed_px_s']:.4f} radial_rms={long_fit['radial']['radial_rms_px']:.2f} "
          f"events={len(ev['events'])} sigma={ev['sigma_px_s']}", flush=True)
    for e in ev["events"]:
        print("   ev:", e, flush=True)

    O = measure_run(OFF, N_OFF)
    off_fit = fit_of(O["samples"])
    old = json.loads((HERE.parent / "original_speed" / "origspd_quick.json").read_text())
    old_off = np.array([old["runs"]["orig-OFF"]["vx_px_s"], old["runs"]["orig-OFF"]["vy_px_s"]])
    offv = np.array([off_fit["vx_px_s"], off_fit["vy_px_s"]])
    ang_old = float(np.degrees(np.arccos(np.clip(float(np.dot(old_off, offv) / (np.linalg.norm(old_off) * np.linalg.norm(offv))), -1, 1))))
    sp = json.loads((HERE.parent / "speed_epoch" / "speed_verification.json").read_text())
    post_off = np.array([sp["runs"]["D-speed-OFF"]["slopes"]["primary"]["vx_px_s"], sp["runs"]["D-speed-OFF"]["slopes"]["primary"]["vy_px_s"]])
    ang_post = float(np.degrees(np.arccos(np.clip(float(np.dot(post_off, offv) / (np.linalg.norm(post_off) * np.linalg.norm(offv))), -1, 1))))
    out["runs"]["new-OFF"] = {
        "capture_dir": OFF, "n_frames": O["n_frames"], "span_s": O["span_s"], "sampled": len(O["samples"]),
        "n_valid_primary": off_fit["n_used"], "fit": off_fit, "samples": O["samples"],
        "angle_vs_old_origspd_OFF_deg": ang_old, "old_origspd_OFF_vector": old_off.tolist(),
        "angle_vs_postreset_175812_OFF_deg": ang_post,
        "audit": c.audit_run(O["entries"], c.parse_log(BASE / LOGS["new-OFF"]), O["token_order_ok"]),
    }
    print(f"new OFF: used={off_fit['n_used']} v=({off_fit['vx_px_s']:.4f},{off_fit['vy_px_s']:.4f}) |v|={off_fit['speed_px_s']:.4f} "
          f"angle_vs_old_origspd_OFF={ang_old:.2f} deg, angle_vs_175812_OFF={ang_post:.2f} deg", flush=True)

    # morphology summary
    def morph(samples):
        good = [r for r in samples if r["valid_primary"]]
        return {"moment_width_px": [float(np.median([r["primary"]["fwhm_x"] for r in good])),
                                    float(np.median([r["primary"]["fwhm_y"] for r in good]))],
                "median_saturated_px": float(np.median([r["primary"]["sat_count"] for r in good])),
                "n_valid": len(good), "n_sampled": len(samples)}
    out["runs"]["long-ON"]["morphology"] = morph(L["samples"])
    out["runs"]["new-OFF"]["morphology"] = morph(O["samples"])

    # sheets: 60 long tiles interleaved across the full run (two 30-slot sheets) + OFF 30 + zoom
    recs = L["recs"]

    def sheet_slopes(fit):
        return {"primary": {"vx_px_s": fit["vx_px_s"], "vy_px_s": fit["vy_px_s"], "speed_px_s": fit["speed_px_s"],
                            "theil_sen": {"x": {"residual_scatter": fit["scatter_x_y_px"][0]},
                                          "y": {"residual_scatter": fit["scatter_x_y_px"][1]}}}}

    c.save_full_sheet("long_a", recs[::8][:30], sheet_slopes(out["runs"]["long-ON"]["fit"]), HERE / "long_full_a.png")
    c.save_full_sheet("long_b", recs[4::8][:30], sheet_slopes(out["runs"]["long-ON"]["fit"]), HERE / "long_full_b.png")
    c.save_full_sheet("new-OFF", O["recs"][::2][:30], sheet_slopes(out["runs"]["new-OFF"]["fit"]), HERE / "long_full_OFF.png")
    out["plot_map"] = {"long_a": "long_full_a.png", "long_b": "long_full_b.png", "new-OFF": "long_full_OFF.png"}
    zoom_recs = []
    for tag, meas in (("long-ON", L), ("new-OFF", O)):
        smp = meas["samples"]
        for pi in (0, len(smp) // 2, len(smp) - 1):
            r = smp[pi]
            e2 = {e["token"]: e for e in meas["entries"]}[r["token"]]
            a2 = c.read_frame(e2["path"], e2["hdr"], e2["hbytes"])
            zoom_recs.append((tag, {**r, "a": a2}))
    c.make_zoom_sheet(zoom_recs, HERE / "long_zoom_sources.png")
    out["plot_map"]["zoom_sheet"] = "long_zoom_sources.png"
    make_trajectory_plot(L["samples"], L["ds"][::4], HERE / "long_trajectory.png")
    out["plot_map"]["trajectory"] = "long_trajectory.png"

    sd = out["runs"]["long-ON"]["scatter_decomposition"]
    out["practical_verdict"] = {
        "question": "What does the full 5-minute run show, and is the new OFF direction consistent?",
        "answer": ("The long run is NOT a single steady linear drift: full-run v=(%.3f,%.3f) px/s with residual scatter %.2f/%.2f px and radial RMS %.2f px. "
                   "Scatter decomposition (radial RMS): linear %.2f px, quadratic-in-time %.2f px (implied slope change over the run (%.2f,%.2f) px/s), piecewise 30 s windows %.2f px - so much of the scatter is slow curvature/time-variable slope, not only discrete steps. "
                   "There are also %d abrupt step candidates (sigma %.2f px/s): a transient opposite-sign pair at t=162.5/163.7 s (persistence False), and persistent-offset candidates around t=118/125, 248/253 and the 283-290 s cluster (per-event offsets in the JSON). "
                   "The new OFF direction matches the old origspd OFF to %.2f deg and the 175812 post-reset OFF to %.2f deg (conditional comparisons); the earlier 8 deg difference was PRE-reset D OFF vs post-reset 175812 OFF."
                   % (long_fit["vx_px_s"], long_fit["vy_px_s"], long_fit["scatter_x_y_px"][0], long_fit["scatter_x_y_px"][1],
                      long_fit["radial"]["radial_rms_px"],
                      sd["linear_fit"]["radial_rms_px"], sd["quadratic_fit"]["radial_rms_px"],
                      sd["quadratic_implied_slope_change_over_run_px_s"][0], sd["quadratic_implied_slope_change_over_run_px_s"][1],
                      sd["piecewise_30s"]["radial_rms_px"], len(ev["events"]), ev["sigma_px_s"] or float("nan"), ang_old, ang_post)),
        "what_next": ("Use the 30 s windows for steady-segment rates; treat step candidates as abrupt-motion candidates (persistence flags per event); no causal diagnosis; no further runs requested tonight."),
        "caveats": "bounded check; pixel-plane only; persistence is a heuristic; no intervention claim; no registration between runs.",
    }
    with open(HERE / "long_verification.json", "w") as f:
        json.dump(c.py(out), f, indent=1)
    print("wrote", HERE / "long_verification.json")


if __name__ == "__main__":
    main()
