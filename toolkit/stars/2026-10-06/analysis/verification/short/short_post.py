#!/usr/bin/env python3
"""Stage comparison, bootstrap block-length sensitivity, plot and summary for the
four 1 ms ON runs.  Consumes analysis/verification/short/short_centroids.csv."""
import collections
import csv
import json
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import measure_short_runs as M  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
INIT = ["initial-on-23h43m09s", "initial-on-23h45m32s"]
POST = ["post-on-23h48m15s", "post-on-23h49m00s"]
ORDER = INIT + POST


def load():
    rows = collections.OrderedDict()
    with open(os.path.join(HERE, "short_centroids.csv")) as fh:
        for r in csv.DictReader(fh):
            rows.setdefault(r["run"], []).append(r)
    out = {}
    for k in ORDER:
        v = rows[k]
        t = np.array([float(q["t_utc"]) for q in v])
        t = t - t[0]
        x = np.array([float(q["x_native"]) for q in v])
        y = np.array([float(q["y_native"]) for q in v])
        cx, rx, _, _, _ = M.huber_fit(t, x)
        cy, ry, _, _, _ = M.huber_fit(t, y)
        rr = np.hypot(rx, ry)
        out[k] = dict(t=t, x=x, y=y, cx=cx, cy=cy, rx=rx, ry=ry,
                      drift=float(np.hypot(cx[1], cy[1])), rms=float(np.sqrt(np.mean(rr ** 2))))
    return out


def boot(S, seed=20261006, nrep=1000):
    rng = np.random.default_rng(seed)
    res = {}
    for k, s in S.items():
        t, x, y, cx, cy = s["t"], s["x"], s["y"], s["cx"], s["cy"]
        n = len(t)
        A = np.column_stack([np.ones(n), t])
        dt = float(np.median(np.diff(t)))
        e = {}
        for blk in [0.5, 1.0, 2.0, 4.0, 6.0]:
            bs = max(2, int(round(blk / dt)))
            nb = int(np.ceil(n / bs))
            offs = np.arange(bs)
            V = np.empty(nrep)
            R = np.empty(nrep)
            for j in range(nrep):
                st = rng.integers(0, n, nb)
                idx = ((st[:, None] + offs[None, :]) % n).ravel()[:n]
                tt = t[idx]
                Ab = np.column_stack([np.ones(n), tt])
                bx, *_ = np.linalg.lstsq(Ab, A[idx] @ cx + s["rx"][idx], rcond=None)
                by, *_ = np.linalg.lstsq(Ab, A[idx] @ cy + s["ry"][idx], rcond=None)
                V[j] = np.hypot(bx[1], by[1])
                R[j] = np.sqrt(np.mean(np.hypot(A[idx] @ cx + s["rx"][idx] - Ab @ bx,
                                               A[idx] @ cy + s["ry"][idx] - Ab @ by) ** 2))
            e["%.1fs" % blk] = dict(
                nsamp=bs,
                norm_ci=[round(float(z), 4) for z in np.percentile(V, [2.5, 97.5])],
                rms_ci=[round(float(z), 4) for z in np.percentile(R, [2.5, 97.5])],
                norm_sd=round(float(np.std(V)), 4))
            if blk == 0.5:
                e["_V"] = V
                e["_R"] = R
        res[k] = e
    return res


def main():
    S = load()
    B = boot(S)
    comp = {}
    for lbl, key, field in [("drift", "_V", "drift"), ("radial_rms", "_R", "rms")]:
        mi = float(np.mean([S[a][field] for a in INIT]))
        mp = float(np.mean([S[b][field] for b in POST]))
        dm = np.mean([B[a][key] for a in INIT], axis=0) - np.mean([B[b][key] for b in POST], axis=0)
        comp[lbl] = dict(initial=round(mi, 4), post=round(mp, 4), diff=round(mi - mp, 4),
                         ci=[round(float(np.percentile(dm, 2.5)), 4),
                             round(float(np.percentile(dm, 97.5)), 4)],
                         ratio=round(mp / mi, 4))
        print("STAGE %-11s initial %.4f  post %.4f  diff=%+.4f CI[%+.4f,%+.4f] ratio=%.3f"
              % (lbl, mi, mp, mi - mp, np.percentile(dm, 2.5), np.percentile(dm, 97.5), mp / mi))
        for a in INIT:
            for b in POST:
                d = B[a][key] - B[b][key]
                print("    %-24s x %-24s diff=%+.4f CI[%+.4f,%+.4f]"
                      % (a, b, S[a][field] - S[b][field],
                         np.percentile(d, 2.5), np.percentile(d, 97.5)))
    json.dump(comp, open(os.path.join(HERE, "short_stage_comparison.json"), "w"), indent=1)
    json.dump({k: {kk: vv for kk, vv in v.items() if not kk.startswith("_")} for k, v in B.items()},
              open(os.path.join(HERE, "short_bootstrap_block_sensitivity.json"), "w"), indent=1)

    # plot
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    fig, axes = plt.subplots(len(ORDER), 3, figsize=(15, 3.0 * len(ORDER)))
    for i, k in enumerate(ORDER):
        s = S[k]
        t, A = s["t"], np.column_stack([np.ones(len(s["t"])), s["t"]])
        axes[i, 0].plot(t, s["x"], ".", ms=2, alpha=.6)
        axes[i, 0].plot(t, A @ s["cx"], "r-", lw=1)
        axes[i, 0].set_ylabel("%s\nX native px" % k, fontsize=8)
        axes[i, 1].plot(t, s["y"], ".", ms=2, alpha=.6, color="tab:orange")
        axes[i, 1].plot(t, A @ s["cy"], "r-", lw=1)
        axes[i, 1].set_ylabel("Y native px", fontsize=8)
        axes[i, 2].plot(t, s["rx"], ".", ms=2, alpha=.6)
        axes[i, 2].plot(t, s["ry"], ".", ms=2, alpha=.6, color="tab:orange")
        axes[i, 2].axhline(0, color="k", lw=.5)
        axes[i, 2].set_ylabel("residual px", fontsize=8)
        if i == len(ORDER) - 1:
            for j, l in enumerate(["X vs t", "Y vs t", "residuals (X blue, Y orange)"]):
                axes[i, j].set_xlabel(l)
    fig.tight_layout()
    fig.savefig(os.path.join(HERE, "short_runs_positions.png"), dpi=110)

    # summary
    import math
    d = json.load(open(os.path.join(HERE, "short_runs.json")))
    tbl = []
    for k in ORDER:
        r = d["runs"][k]
        tbl.append(collections.OrderedDict([
            ("run", k), ("dir", r["dir"]), ("n_frames", r["n_frames"]), ("span_s", round(r["span_s"], 3)),
            ("median_dt_s", round(r["median_dt_s"], 4)),
            ("vx_px_s", round(r["vx_native_px_per_s"], 4)), ("vy_px_s", round(r["vy_native_px_per_s"], 4)),
            ("norm_px_s", round(r["norm_native_px_per_s"], 4)),
            ("norm_ci95", [round(z, 4) for z in r["norm_ci95"]]),
            ("vx_se", round(r["vx_se"], 4)), ("vy_se", round(r["vy_se"], 4)),
            ("sigma_x_robust_px", round(r["sigma_x_robust_native_px"], 3)),
            ("sigma_y_robust_px", round(r["sigma_y_robust_native_px"], 3)),
            ("rms_x_px", round(r["rms_x_native_px"], 3)), ("rms_y_px", round(r["rms_y_native_px"], 3)),
            ("rms_radial_px", round(r["rms_radial_native_px"], 3)),
            ("p95_radial_px", round(r["p95_radial_native_px"], 2)),
            ("resid_lag1_corr", round(r["resid_lag1_corr"], 3)),
            ("median_x_native", round(r["median_x_native"], 1)), ("median_y_native", round(r["median_y_native"], 1)),
            ("flux_min", r["flux_min"]), ("flux_max", r["flux_max"]),
            ("median_flux_cell", r["median_flux_cell"]), ("median_sky_cell", r["median_sky_cell"]),
            ("median_noise_cell", r["median_noise_cell"]), ("max_nsat", r["max_nsat"]),
            ("max_ap_peak", r["max_ap_peak"])]))
    mvx_i = sum(d["runs"][k]["vx_native_px_per_s"] for k in INIT) / 2
    mvx_p = sum(d["runs"][k]["vx_native_px_per_s"] for k in POST) / 2
    mvy_i = sum(d["runs"][k]["vy_native_px_per_s"] for k in INIT) / 2
    mvy_p = sum(d["runs"][k]["vy_native_px_per_s"] for k in POST) / 2
    out = dict(
        method=dict(exposure="1 ms; t = DATE-OBS + EXPTIME/2 (0.0005 s)",
                    data_encoding="BITPIX=16 signed big-endian int16 + BZERO 32768 (BSCALE=1); "
                                  "12-bit ADC mapped to the upper bits (all values multiples of 16)",
                    header_bytes=5760, trailing_pad_bytes=1280,
                    units="native pixels (3856x2180), x right, y down, no vertical flip",
                    centroid="2x2 GRBG cell sums, iterative flux-weighted aperture centroid, 30 native px aperture, "
                             "40-60 native px robust median sky annulus, signed background-subtracted weights",
                    fit="independent iteratively reweighted Huber linear fits of x(t), y(t): c=1.345, scale=1.4826*MAD",
                    bootstrap="joint moving-block residual bootstrap, 1000 replicates, seed 20261006, "
                              "blocks 0.5-6 s"),
        runs=tbl,
        stage_means=dict(
            drift_norm_initial=comp["drift"]["initial"], drift_norm_post=comp["drift"]["post"],
            drift_norm_diff=comp["drift"]["diff"], drift_norm_diff_ci95=comp["drift"]["ci"],
            drift_norm_ratio_post_over_initial=comp["drift"]["ratio"],
            radial_rms_initial=comp["radial_rms"]["initial"], radial_rms_post=comp["radial_rms"]["post"],
            radial_rms_diff=comp["radial_rms"]["diff"], radial_rms_diff_ci95=comp["radial_rms"]["ci"],
            radial_rms_ratio_post_over_initial=comp["radial_rms"]["ratio"],
            mean_vx_initial=round(mvx_i, 4), mean_vx_post=round(mvx_p, 4),
            mean_vy_initial=round(mvy_i, 4), mean_vy_post=round(mvy_p, 4),
            mean_direction_deg_initial=round(math.degrees(math.atan2(mvy_i, mvx_i)), 2),
            mean_direction_deg_post=round(math.degrees(math.atan2(mvy_p, mvx_p)), 2),
            n_pairings_drift_favouring_post=0, n_pairings_rms_favouring_post=4),
        pairings=d["pairings"],
        caveats=[
            "ON runs only: |v| is the residual image motion while tracking; it is NOT the plan metric "
            "100*(1-norm(T)/norm(O)), which needs the OFF reference.",
            "Only one source is detectable in these frames (full-frame scan); single-star drift only, "
            "no field-rotation solution, no independent registration.",
            "Residual motion is dominated by real high-frequency image motion, not centroid noise: "
            "frame-to-frame steps reach 41-57 native px, sigma_x 6.0-8.6 px vs sigma_y 3.0-3.7 px, "
            "while the sky-noise-limited centroid uncertainty is ~0.05 px.",
            "Run 1 opens with a decaying frame-alternating +-20 cell (+-40 native px) oscillation lasting ~1 s "
            "(11.9 Hz sampling = Nyquist): a real mechanical ringing, consistent with the reported wind/vibration, "
            "not separable from seeing here.",
            "Each run is only 30 s; split-half slopes inside one run differ by up to ~30%, so run-to-run variation "
            "exceeds the within-run bootstrap interval.",
            "Vega sits at different chip positions in the four runs, so an uncorrected field rotation would project "
            "differently (the rotation rate needed to explain the differences is implausibly large)."])
    json.dump(out, open(os.path.join(HERE, "short_summary.json"), "w"), indent=1)
    print(json.dumps(out["stage_means"], indent=1))
    print("wrote short_summary.json, short_stage_comparison.json, "
          "short_bootstrap_block_sensitivity.json, short_runs_positions.png")


if __name__ == "__main__":
    main()
