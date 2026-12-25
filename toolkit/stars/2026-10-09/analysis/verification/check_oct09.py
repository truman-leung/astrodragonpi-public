#!/usr/bin/env python
"""Independent bounded raw-image verification of the 2026-10-09 A-B-A heading experiment (7 short runs).

Standalone: does NOT import any main analysis code.
Reads actual FITS pixels (~30 spread frames per run), parses AstroDMx fixed-card headers,
measures the dominant source with robust flux-weighted centroids (two aperture configs),
fits Theil-Sen and clipped-OLS slopes against actual DATE-OBS mid-exposure times,
audits timestamps/headers/logs, checks a limited secondary-feature set (co-moving vs
fixed-in-detector), and writes contact sheets. The long run (tracking-on-long/00h03m48s)
is intentionally excluded.

Run (pinned environment, from any cwd):
  uv run --no-project --with numpy==2.5.3 --with pillow==12.3.0 \
      python /Volumes/DragonSSD/Astrophotography/stars/2026-10-09/analysis/verification/check_oct09.py

Outputs (next to this script):
  oct09_verification.json
  sheet_full_<run>.png (x7)
  sheet_zoom_sources.png
  sheet_median_fields.png
"""
import json
import pathlib
import sys
from datetime import datetime, timedelta, timezone

import numpy as np
from PIL import Image, ImageDraw

HERE = pathlib.Path(__file__).resolve().parent
BASE = HERE.parents[1]  # <root>/2026-10-08

RUNS = [
    ("A1-ON", "tracking-A-ON/00h11m08s"),
    ("A1-OFF-diag-54", "tracking-A-OFF/00h11m52s"),
    ("A1-OFF", "tracking-A-OFF/00h12m10s"),
    ("B-ON", "tracking-B-ON/00h14m29s"),
    ("B-OFF", "tracking-B-OFF/00h15m13s"),
    ("A2-ON", "tracking-A2-ON/00h17m21s"),
    ("A2-OFF", "tracking-A2-OFF/00h18m04s"),
]
LOG_FILES = {
    "A1-ON": "tracking-A-ON/00h11m08s/tracking-A-ON-000357__00-11-38__log.txt",
    "A1-OFF-diag-54": "tracking-A-OFF/00h11m52s/tracking-A-OFF-000054__00-11-58__log.txt",
    "A1-OFF": "tracking-A-OFF/00h12m10s/tracking-A-OFF-000357__00-12-40__log.txt",
    "B-ON": "tracking-B-ON/00h14m29s/tracking-B-ON-000357__00-14-59__log.txt",
    "B-OFF": "tracking-B-OFF/00h15m13s/tracking-B-OFF-000357__00-15-43__log.txt",
    "A2-ON": "tracking-A2-ON/00h17m21s/tracking-A2-ON-000357__00-17-51__log.txt",
    "A2-OFF": "tracking-A2-OFF/00h18m04s/tracking-A2-OFF-000357__00-18-34__log.txt",
}
N_SAMPLE = 30
SEED = 20261009
SAT_LEVEL = 65520.0  # 12-bit ADC max 4095 mapped to the upper bits of RAW16
CFG_PRIMARY = dict(r_ap=40.0, r_in=55.0, r_out=75.0)   # captures broad mask-run halo
CFG_ALT = dict(r_ap=30.0, r_in=45.0, r_out=65.0)       # tighter aperture sensitivity
CFG_COMP = dict(r_ap=12.0, r_in=20.0, r_out=30.0)      # second-source tracking aperture

USER_CONTEXT = {
    "experiment": "A-B-A heading experiment: A1 = user-reported heading 1degN, B = 2degN, A2 = returned to the physical 1degN mark; user states no travel reset across the sequence.",
    "excluded": "tracking-on-long/00h03m48s (long run) excluded per instruction.",
    "state_labels": "ON/OFF states come from directory/log names only; the A1-OFF 54-frame (6 s) diagnostic measures an ON-like drift, flagged in summary.state_flags.",
    "positioning": "Pointings differ between states (star start positions differ by hundreds of pixels); no multi-star registration attempted.",
    "compass": "Heading values are user-reported verbatim and are not calibrated true azimuth.",
}

PITFALLS_STATIC = [
    "AstroDMx FITS headers store cards as fixed 80-byte fields WITHOUT newline separators; any line-based regex parser silently finds nothing. Parse cards positionally.",
    "Naive substring search for b'END' stops at the 'EXTEND' keyword inside block 1; the real END card must be matched as an exact 8-char keyword. Header here is 2 blocks = 5760 bytes.",
    "BITPIX=16 with BZERO=32768: decode as big-endian signed int16 and apply physical = BSCALE*stored + BZERO. Reading as unsigned would corrupt every value below 32768.",
    "DATE-OBS is UTC; LOCALTIM is local; the filename second is local time. Offset is exactly +4 h here; never mix the three axes.",
    "Gain/offset differ between mask runs (150/40) and no-mask runs (100/54). ON/OFF within each pair share settings; cross-pair brightness/noise comparisons are not apples-to-apples.",
    "50 ms exposures at 23.3 px/s sky rate still trail ~1.2 px during the exposure; drift slopes remain valid but within-exposure smear bounds cannot be inferred from ~12 Hz sampled positions.",
    "Screen coordinates: X right, Y down (ROWORDER TOP-DOWN, no vertical flip). 'Star moves down on screen' = +Y.",
    "No sky calibration: pixel-plane vectors only. No RA/Dec, polar-axis angle, or compass direction can be derived without a plate solution; compass '1 degree N' is user-reported, uncalibrated.",
    "Saturated core (~80-120 px at 65520) is included with linear weights; symmetric clipping is benign for the centroid, but flux is a lower bound.",
    "All seven 2026-10-09 short runs share 50 ms / gain 100 / offset 54 and a compact star profile (moment width ~14-15 px); no mask state is labelled for this session.",
    "State pointings differ (star start positions differ by hundreds of pixels between the A/B/A2 states); cross-state comparisons are image-plane translations, and no multi-star registration is attempted.",
    "Raw Bayer GRBG frame: mono-sum centroid can wobble slightly with sub-pixel colour phase; residual scatter includes that term.",
    "Only ~30 of 357/358 frames are sampled; naive frame-bootstrap CIs understate correlated motion of undiagnosed origin; difference intervals are computed only from independent-run bootstrap samples and each supports a claim only if it excludes zero.",
    "Second-source check is deliberately bounded (up to 3 secondary candidate features on the mid sampled frame, tracked across samples); it is not an exhaustive star search. Star-attached structures (spikes/ghosts/mask images) are classified only as co-moving vs detector-fixed; the optical mechanism is not determined here.",
]


def py(v):
    if isinstance(v, dict):
        return {k: py(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [py(x) for x in v]
    if isinstance(v, (np.floating, np.integer)):
        return v.item()
    if isinstance(v, np.bool_):
        return bool(v)
    if isinstance(v, np.ndarray):
        return py(v.tolist())
    return v


def read_header(path):
    with open(path, "rb") as f:
        raw = b""
        end = None
        while end is None:
            blk = f.read(2880)
            if len(blk) < 2880:
                raise ValueError(f"truncated header: {path}")
            raw += blk
            cards = [raw[i:i + 80] for i in range(0, len(raw), 80)]
            for i, c in enumerate(cards):
                if c[:8].strip() == b"END":
                    end = i
                    break
    hbytes = ((end + 1) * 80 + 2879) // 2880 * 2880
    hdr = {}
    for c in cards[:end + 1]:
        if len(c) < 80 or c[8:10] != b"= ":
            continue
        key = c[:8].decode().strip()
        val = c[10:].decode("latin1").rstrip()
        if val.startswith("'"):
            j = val.find("'", 1)
            v = val[1:j] if j > 0 else val[1:]
        else:
            v = val.split("/")[0].strip()
        hdr[key] = v.strip()
    return hdr, hbytes


def read_frame(path, hdr, hbytes):
    nx = int(hdr["NAXIS1"])
    ny = int(hdr["NAXIS2"])
    with open(path, "rb") as f:
        f.seek(hbytes)
        buf = f.read(nx * ny * 2)
    a = np.frombuffer(buf, dtype=">i2").astype(np.float32).reshape(ny, nx)
    return a * float(hdr.get("BSCALE", 1.0)) + float(hdr.get("BZERO", 0.0))


def box_sum(a, k=5):
    p = np.pad(a, k // 2, mode="edge")
    c = p.cumsum(0, dtype=np.float64).cumsum(1, dtype=np.float64)
    c2 = np.pad(c, ((1, 0), (1, 0)))
    H, W = a.shape
    return c2[k:k + H, k:k + W] - c2[0:H, k:k + W] - c2[k:k + H, 0:W] + c2[0:H, 0:W]


def coarse_peak(a):
    h, w = a.shape
    hd, wd = h // 4, w // 4
    d = a[:hd * 4, :wd * 4].reshape(hd, 4, wd, 4).sum(axis=(1, 3))
    s = box_sum(d, 5) / 25.0
    iy, ix = np.unravel_index(int(np.argmax(s)), s.shape)
    return iy * 4 + 2.0, ix * 4 + 2.0, d, s


def measure(a, cy0, cx0, r_ap=40.0, r_in=55.0, r_out=75.0):
    H, W = a.shape
    R = int(np.ceil(r_out)) + 2
    y1 = max(0, int(np.floor(cy0)) - R)
    y2 = min(H, int(np.ceil(cy0)) + R + 1)
    x1 = max(0, int(np.floor(cx0)) - R)
    x2 = min(W, int(np.ceil(cx0)) + R + 1)
    cut = a[y1:y2, x1:x2].astype(np.float64)
    yy, xx = np.mgrid[y1:y2, x1:x2]
    dist0 = np.hypot(yy - cy0, xx - cx0)
    ring = cut[(dist0 >= r_in) & (dist0 <= r_out)]
    if ring.size >= 50:
        bg = float(np.median(ring))
        noise = 1.4826 * float(np.median(np.abs(ring - bg)))
    else:
        bg = float(np.median(cut))
        noise = 0.0
    w = np.maximum(cut - bg, 0.0)
    cy, cx = float(cy0), float(cx0)
    step = np.inf
    iters = 0
    for iters in range(15):
        dd = np.hypot(yy - cy, xx - cx)
        Wt = np.where(dd <= r_ap, w, 0.0)
        S = Wt.sum()
        if S <= 0:
            return None
        ncy = float((Wt * yy).sum() / S)
        ncx = float((Wt * xx).sum() / S)
        step = float(np.hypot(ncy - cy, ncx - cx))
        cy, cx = ncy, ncx
        if step < 0.01:
            break
    dd = np.hypot(yy - cy, xx - cx)
    Wt = np.where(dd <= r_ap, w, 0.0)
    S = float(Wt.sum())
    var_y = float((Wt * yy * yy).sum() / S) - cy * cy
    var_x = float((Wt * xx * xx).sum() / S) - cx * cx
    cov_xy = float((Wt * yy * xx).sum() / S) - cy * cx
    peak = float(cut.max())
    edge = (y1 == 0) or (x1 == 0) or (y2 == H) or (x2 == W)
    valid = (S > 0) and (noise > 0) and (peak > bg + 5 * noise) and (ring.size >= 50)
    return {
        "x": cx, "y": cy, "bg": bg, "noise": noise, "flux": S, "peak": peak,
        "sat_count": int((cut >= SAT_LEVEL).sum()),
        "fwhm_x": 2.3548 * np.sqrt(max(var_x, 0.0)),
        "fwhm_y": 2.3548 * np.sqrt(max(var_y, 0.0)),
        "ell_ratio": float(np.sqrt(max(var_x, 1e-9) / max(var_y, 1e-9))),
        "cov_xy": cov_xy,
        "iters": iters + 1, "final_step": step,
        "near_edge": bool(edge), "valid": bool(valid),
    }


def theil_sen(t, v):
    dt = t[:, None] - t[None, :]
    dv = v[:, None] - v[None, :]
    iu = np.triu_indices(len(t), 1)
    dts = dt[iu]
    m = np.abs(dts) > 1e-9
    return float(np.median(dv[iu][m] / dts[m]))


def ts_fit(t, v):
    s = theil_sen(t, v)
    b = float(np.median(v - s * t))
    res = v - (s * t + b)
    sc = 1.4826 * float(np.median(np.abs(res - np.median(res))))
    return dict(slope=s, intercept=b, residual_scatter=sc,
                residual_rms=float(np.sqrt((res ** 2).mean())), residuals=res)


def ols_clip(t, v, clip=3.0, iters=4):
    keep = np.ones(len(t), bool)
    slope = intercept = float("nan")
    res = v * 0.0
    for _ in range(iters):
        if keep.sum() < 3:
            break
        slope, intercept = np.polyfit(t[keep], v[keep], 1)
        res = v - (slope * t + intercept)
        rob = 1.4826 * float(np.median(np.abs(res[keep] - np.median(res[keep]))))
        if rob <= 0:
            break
        new = np.abs(res - np.median(res[keep])) <= clip * rob
        if (new == keep).all():
            break
        keep = new
    return dict(slope=float(slope), intercept=float(intercept),
                n_used=int(keep.sum()), residual_scatter=1.4826 * float(np.median(np.abs(res[keep] - np.median(res[keep])))) if keep.sum() else None)


def boot_ci(t, v, n=1000, seed=SEED):
    rng = np.random.default_rng(seed)
    vals = []
    N = len(t)
    for _ in range(n):
        idx = rng.integers(0, N, N)
        if len(np.unique(t[idx])) < 3:
            continue
        vals.append(theil_sen(t[idx], v[idx]))
    if len(vals) < 50:
        return None
    lo, hi = np.percentile(vals, [2.5, 97.5])
    return [float(lo), float(hi)]


def boot_norm_dist(t, x, y, n=1000, seed=SEED):
    rng = np.random.default_rng(seed)
    vals = []
    N = len(t)
    for _ in range(n):
        idx = rng.integers(0, N, N)
        if len(np.unique(t[idx])) < 3:
            continue
        vals.append(float(np.hypot(theil_sen(t[idx], x[idx]), theil_sen(t[idx], y[idx]))))
    return np.array(vals)


def fit_vector(t, x, y, label):
    fx = ts_fit(t, x)
    fy = ts_fit(t, y)
    bx = boot_ci(t, x)
    by = boot_ci(t, y)
    ox = ols_clip(t, x)
    oy = ols_clip(t, y)
    out = {
        "label": label,
        "n_used": int(len(t)),
        "vx_px_s": fx["slope"], "vy_px_s": fy["slope"],
        "speed_px_s": float(np.hypot(fx["slope"], fy["slope"])),
        "angle_deg_screen_y_down": float(np.degrees(np.arctan2(fy["slope"], fx["slope"]))),
        "theil_sen": {"x": {k: v for k, v in fx.items() if k != "residuals"},
                      "y": {k: v for k, v in fy.items() if k != "residuals"}},
        "ols_clip": {"x": ox, "y": oy},
        "vx_ci95_naive": bx, "vy_ci95_naive": by,
    }
    return out


def parse_log(path):
    info = {}
    for line in path.read_text().splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            info[k.strip()] = v.strip()
    return info


def scan_run(rel):
    d = BASE / rel
    files = sorted(d.glob("*.fits"), key=lambda p: int(p.name.split("__")[1]))
    entries = []
    for p in files:
        hdr, hbytes = read_header(p)
        entries.append({"path": p, "hdr": hdr, "hbytes": hbytes,
                        "token": int(p.name.split("__")[1]),
                        "tok_time": p.name.split("__")[2]})
    token_order = [e["token"] for e in entries]
    entries.sort(key=lambda e: datetime.fromisoformat(e["hdr"]["DATE-OBS"]))
    return {"entries": entries, "token_order_matches_time_order": [e["token"] for e in entries] == token_order}


def audit_run(entries, log, token_order_ok):
    ts = [datetime.fromisoformat(e["hdr"]["DATE-OBS"]) for e in entries]
    gaps = [(ts[i + 1] - ts[i]).total_seconds() for i in range(len(ts) - 1)]
    span = (ts[-1] - ts[0]).total_seconds()
    locs = [datetime.fromisoformat(e["hdr"]["LOCALTIM"]) for e in entries]
    off = sorted({round((a - b).total_seconds(), 3) for a, b in zip(ts, locs)})
    tok_diff = []
    for e, lo in zip(entries, locs):
        hh, mm, ss = (int(x) for x in e["tok_time"].split("-"))
        fsec = hh * 3600 + mm * 60 + ss
        lsec = lo.hour * 3600 + lo.minute * 60 + lo.second + lo.microsecond / 1e6
        tok_diff.append(fsec - lsec)
    uniq = {k: sorted({e["hdr"].get(k, "<absent>") for e in entries})
            for k in ("GAIN", "OFFSET", "EXPTIME", "ROWORDER", "BAYERPAT", "OBJECT",
                      "NAXIS1", "NAXIS2", "BITPIX", "BZERO", "BSCALE", "IMAGETYP")}
    counts = {"n_fits": len(entries), "log_frames_captured": int(log.get("Frames Captured", -1)),
              "log_gain": log.get("Gain"), "log_offset": log.get("Offset"),
              "log_exposure": log.get("Exposure"), "log_object_name": log.get("Object Name"),
              "log_started": log.get("Capture Started"), "log_ended": log.get("Capture Ended"),
              "log_average_fps": log.get("Average Frame Rate"),
              "log_flip": log.get("Flip Position")}
    return {
        "first_date_obs": entries[0]["hdr"]["DATE-OBS"], "last_date_obs": entries[-1]["hdr"]["DATE-OBS"],
        "raw_span_s": span, "frame_cadence_s": {"min": min(gaps), "median": float(np.median(gaps)), "max": max(gaps)},
        "first_gap_s": gaps[0],
        "n_gaps_gt_0p5s": int(sum(1 for g in gaps if g > 0.5)),
        "gaps_gt_0p5s": [{"after_frame": entries[i + 1]["token"], "gap_s": g} for i, g in enumerate(gaps) if g > 0.5],
        "monotonic": bool(all(g >= 0 for g in gaps)), "n_duplicate_times": int(sum(1 for g in gaps if g == 0)),
        "token_order_matches_time_order": bool(token_order_ok),
        "fps_from_times": (len(entries) - 1) / span if span > 0 else None,
        "dateobs_minus_localtim_s": off,
        "filename_second_vs_localtim_s": {"min": min(tok_diff), "max": max(tok_diff),
                                          "n_gt_2s": int(sum(1 for x in tok_diff if abs(x) > 2))},
        "header_unique_values": uniq, "log": counts,
        "log_crosscheck": {
            "frames_match": counts["n_fits"] == counts["log_frames_captured"],
            "gain_match": uniq["GAIN"][0] == counts["log_gain"],
            "offset_match": uniq["OFFSET"][0] == counts["log_offset"],
            "exposure_match": abs(float(uniq["EXPTIME"][0]) * 1000 - float(str(counts["log_exposure"]).split()[0])) < 1e-6,
        },
    }


def stretch(img, lo, hi, gamma=1.0):
    a = np.clip((img - lo) / max(hi - lo, 1e-6), 0.0, 1.0)
    if gamma != 1.0:
        a = a ** gamma
    return (a * 255).astype(np.uint8)


def tile_u8(d):
    lo = float(np.median(d))
    hi = float(np.percentile(d, 99.99))
    if hi < lo + 50:
        hi = lo + 50
    return stretch(d, lo, hi)


def save_full_sheet(tag, records, slopes, out_path):
    cols, rows_n = 6, 5
    tw, th, margin, head = 240, 136, 6, 46
    W = cols * tw + (cols + 1) * margin
    H = head + rows_n * (th + margin) + margin
    sheet = Image.new("RGB", (W, H), (20, 20, 20))
    dr = ImageDraw.Draw(sheet)
    rec0 = records[0]
    sp = slopes.get("primary", {})
    vx = sp.get("vx_px_s", float("nan"))
    vy = sp.get("vy_px_s", float("nan"))
    spd = sp.get("speed_px_s", float("nan"))
    scx = sp.get("theil_sen", {}).get("x", {}).get("residual_scatter", float("nan"))
    scy = sp.get("theil_sen", {}).get("y", {}).get("residual_scatter", float("nan"))
    dr.text((8, 6), f"{tag}  gain={rec0['gain']} offset={rec0['offset']}  full-frame 30 samples (4x4 mean, own stretch)", fill=(255, 255, 0))
    dr.text((8, 22), f"slope v=({vx:.3f},{vy:.3f}) px/s  |v|={spd:.3f}  scatter=({scx:.2f},{scy:.2f}) px  X right, Y down (PIXEL-PLANE ONLY, uncalibrated)", fill=(200, 200, 200))
    for i, rec in enumerate(records):
        r, c = divmod(i, cols)
        x0 = margin + c * (tw + margin)
        y0 = head + r * (th + margin)
        t = tile_u8(rec["d"])
        tile = Image.fromarray(np.ascontiguousarray(t), mode="L").resize((tw, th), Image.BILINEAR).convert("RGB")
        sheet.paste(tile, (x0, y0))
        # crosshair at measured position (primary cfg if valid else coarse)
        pos = rec["primary_ref"] if rec["primary_ref"] else (rec["coarse_y"], rec["coarse_x"])
        sy = th / rec["d"].shape[0]
        sx = tw / rec["d"].shape[1]
        cy = pos[0] / 4.0 * sy
        cx = pos[1] / 4.0 * sx
        if 0 <= cx < tw and 0 <= cy < th:
            dr.line([(x0 + cx - 12, y0 + cy), (x0 + cx + 12, y0 + cy)], fill=(255, 60, 60))
            dr.line([(x0 + cx, y0 + cy - 12), (x0 + cx, y0 + cy + 12)], fill=(255, 60, 60))
        dr.text((x0 + 3, y0 + 3), f"{rec['token']} t={rec['t_rel_s']:.1f}s", fill=(255, 255, 0))
        if not rec.get("valid_primary", True):
            dr.text((x0 + 3, y0 + th - 12), "PRIMARY INVALID", fill=(255, 80, 80))
    sheet.save(out_path)


def zoom_tile(a, m, fallback, size=260):
    if m and m.get("valid") and not m.get("near_edge"):
        cy, cx = m["y"], m["x"]
    else:
        cy, cx = fallback
    H, W = a.shape
    y1 = int(round(cy)) - size // 2
    x1 = int(round(cx)) - size // 2
    y1 = max(0, min(H - size, y1))
    x1 = max(0, min(W - size, x1))
    cut = a[y1:y1 + size, x1:x1 + size]
    if m:
        lo = m["bg"] - 3 * max(m["noise"], 1.0)
        hi = m["bg"] + max(40 * max(m["noise"], 1.0), 0.5 * (m["peak"] - m["bg"]))
    else:
        lo, hi = float(np.median(cut)), float(np.percentile(cut, 99.9))
    return stretch(cut, lo, hi, gamma=0.6), (y1, x1)


def make_zoom_sheet(zoom_entries, out_path):
    cols = 3
    rows_n = max(1, (len(zoom_entries) + cols - 1) // cols)
    tw, th, margin, head = 260, 260, 6, 30
    W = cols * tw + (cols + 1) * margin
    H = head + rows_n * (th + 16 + margin) + margin
    sheet = Image.new("RGB", (W, H), (20, 20, 20))
    dr = ImageDraw.Draw(sheet)
    dr.text((8, 8), "dominant source, native 260x260 cutouts, first/mid/last sampled frame per run (gamma 0.6); mw = moment-derived width, NOT fitted core FWHM", fill=(255, 255, 0))
    for i, (run_tag, rec) in enumerate(zoom_entries):
        r, c = divmod(i, cols)
        x0 = margin + c * (tw + margin)
        y0 = head + r * (th + 16 + margin)
        tile, (y1, x1) = zoom_tile(rec["a"], rec["primary"], (rec["coarse_y"], rec["coarse_x"]))
        sheet.paste(Image.fromarray(np.ascontiguousarray(tile), mode="L").convert("RGB"), (x0, y0))
        m = rec["primary"]
        if m and m.get("valid"):
            dr.line([(x0 + (m["x"] - x1 - 15), y0 + (m["y"] - y1)), (x0 + (m["x"] - x1 + 15), y0 + (m["y"] - y1))], fill=(255, 60, 60))
            dr.line([(x0 + (m["x"] - x1), y0 + (m["y"] - y1 - 15)), (x0 + (m["x"] - x1), y0 + (m["y"] - y1 + 15))], fill=(255, 60, 60))
        dr.text((x0 + 3, y0 + th + 1), f"{run_tag} f{rec['token']} t={rec['t_rel_s']:.1f}s "
                                       f"sat={m['sat_count'] if m else -1} mw=({m['fwhm_x']:.1f},{m['fwhm_y']:.1f})" if m else f"{run_tag} f{rec['token']} INVALID",
                fill=(255, 255, 0))
    sheet.save(out_path)


def make_median_sheet(medians, out_meta, out_path):
    tw, th, margin, head = 480, 272, 6, 30
    cols = 2
    rows_n = max(1, (len(out_meta) + cols - 1) // cols)
    W = cols * tw + (cols + 1) * margin
    H = head + rows_n * (th + 16 + margin) + margin
    sheet = Image.new("RGB", (W, H), (20, 20, 20))
    dr = ImageDraw.Draw(sheet)
    dr.text((8, 8), "median of 30 sampled downsampled frames per run (per-run stretch; gains differ between the pairs)", fill=(255, 255, 0))
    runs_order = [t for t, _ in RUNS]
    for i, t in enumerate(runs_order):
        r, c = divmod(i, cols)
        x0 = margin + c * (tw + margin)
        y0 = head + r * (th + 16 + margin)
        lo = float(np.median(medians[t]))
        hi = float(np.percentile(medians[t], 99.9))
        if hi < lo + 50:
            hi = lo + 50
        tile = stretch(medians[t], lo, hi)
        sheet.paste(Image.fromarray(np.ascontiguousarray(tile), mode="L").convert("RGB"), (x0, y0))
        meta = out_meta[t]
        dr.text((x0 + 3, y0 + th + 1),
                f"{t} gain={meta['gain']} offset={meta['offset']} bg_med={meta['bg_median']:.0f} p99.9={meta['p999']:.0f}",
                fill=(255, 255, 0))
    sheet.save(out_path)


def main():
    out = {
        "checker": "check_oct09.py",
        "generated_utc": datetime.now(timezone.utc).isoformat(),
        "env": {"python": sys.version.split()[0], "numpy": np.__version__},
        "command": "uv run --no-project --with numpy==2.5.3 --with pillow==12.3.0 python "
                   "/Volumes/DragonSSD/Astrophotography/stars/2026-10-09/analysis/verification/check_oct09.py",
        "base": str(BASE),
        "user_context": USER_CONTEXT,
        "method": {
            "sampling": f"{N_SAMPLE} spread frames per run (linspace over time-sorted frames, endpoints included)",
            "time_axis": "DATE-OBS (UTC, ms) + EXPTIME/2 as exposure midpoint; elapsed seconds relative to first frame DATE-OBS",
            "dominant_source": "robust 4x4-mean downsample, 5x5 box-sum peak, iterative flux-weighted centroid",
            "apertures_primary": CFG_PRIMARY, "apertures_alt": CFG_ALT,
            "slope_fit": "per-axis Theil-Sen median slope + 3-sigma clipped OLS; residuals reported",
            "secondary_features": "up to 3 smoothed peaks beyond 80 px of the dominant source on the mid sampled frame; each probed at co-move and detector-fixed hypotheses in the first/last valid-primary frames (hypothesis separability baseline reported)",
            "width_metric": "2.3548*sqrt(second moment) within the aperture: a MOMENT-DERIVED width, not a fitted true core FWHM",
            "bootstrap": f"naive frame resampling, {1000} reps, seed {SEED} (correlated motion not resolved; treat as lower bound on uncertainty)",
            "saturation_level": SAT_LEVEL,
        },
        "runs": {}, "plot_map": {}, "pitfalls": list(PITFALLS_STATIC), "summary": {},
    }
    medians = {}
    run_data = {}
    zoom_recs = []
    for tag, rel in RUNS:
        scan = scan_run(rel)
        entries = scan["entries"]
        log = parse_log(BASE / LOG_FILES[tag])
        audit = audit_run(entries, log, scan["token_order_matches_time_order"])
        entry_by_token = {e["token"]: e for e in entries}
        n = len(entries)
        idx = sorted(set(int(round(i)) for i in np.linspace(0, n - 1, N_SAMPLE)))
        t0 = datetime.fromisoformat(entries[0]["hdr"]["DATE-OBS"])
        samples = []
        ds = []
        recs_for_sheet = []
        print(f"[{tag}] {n} frames, sampling {len(idx)}", flush=True)
        for k in idx:
            e = entries[k]
            hdr, hbytes, p = e["hdr"], e["hbytes"], e["path"]
            exptime = float(hdr["EXPTIME"])
            tmid = datetime.fromisoformat(hdr["DATE-OBS"]) + timedelta(seconds=exptime / 2)
            a = read_frame(p, hdr, hbytes)
            g_med = float(np.median(a))
            g_mad = float(np.median(np.abs(a - g_med)))
            g_sat = int(np.count_nonzero(a >= SAT_LEVEL))
            cy0, cx0, d, s = coarse_peak(a)
            m_pri = measure(a, cy0, cx0, **CFG_PRIMARY)
            m_alt = measure(a, cy0, cx0, **CFG_ALT)
            rec = {
                "token": e["token"], "date_obs": hdr["DATE-OBS"],
                "t_rel_s": (tmid - t0).total_seconds(),
                "coarse_y": cy0, "coarse_x": cx0,
                "gain": hdr["GAIN"], "offset": hdr["OFFSET"],
                "global_bg_median": g_med, "global_bg_madn": 1.4826 * g_mad,
                "global_sat_count": g_sat, "global_max": float(a.max()),
            }
            if m_pri:
                rec["primary"] = m_pri
                rec["valid_primary"] = m_pri["valid"] and not m_pri["near_edge"]
                rec["primary_ref"] = (m_pri["y"], m_pri["x"])
                if m_pri["near_edge"]:
                    rec["invalid_reason"] = "near_frame_edge (aperture/annulus truncated)"
                elif not m_pri["valid"]:
                    rec["invalid_reason"] = "low_snr_or_no_flux"
            else:
                rec["primary"] = None
                rec["valid_primary"] = False
                rec["primary_ref"] = None
                rec["invalid_reason"] = "centroid_no_positive_flux"
            if m_alt:
                rec["alt"] = m_alt
                rec["valid_alt"] = m_alt["valid"] and not m_alt["near_edge"]
            else:
                rec["alt"] = None
                rec["valid_alt"] = False
            if rec["primary_ref"] and m_pri:
                rec["coarse_offset_px"] = float(np.hypot(m_pri["y"] - cy0, m_pri["x"] - cx0))
            samples.append(rec)
            ds.append(d)
            recs_for_sheet.append({**rec, "d": d})
        # slope fits
        slopes = {}
        for cfg, valid_key in (("primary", "valid_primary"), ("alt", "valid_alt")):
            good = [r for r in samples if r[valid_key]]
            t = np.array([r["t_rel_s"] for r in good])
            x = np.array([r[cfg]["x"] for r in good])
            y = np.array([r[cfg]["y"] for r in good])
            slopes[cfg] = fit_vector(t, x, y, f"{tag}:{cfg}") if len(good) >= 5 else {"n_used": len(good), "error": "too few valid"}
            if len(good) >= 5:
                slopes[cfg]["vx_ci95_excl_first"] = boot_ci(t[1:], x[1:]) if len(good) > 5 else None
                slopes[cfg]["vy_ci95_excl_first"] = boot_ci(t[1:], y[1:]) if len(good) > 5 else None
                slopes[cfg]["vx_excl_first_px_s"] = ts_fit(t[1:], x[1:])["slope"] if len(good) > 5 else None
                slopes[cfg]["vy_excl_first_px_s"] = ts_fit(t[1:], y[1:])["slope"] if len(good) > 5 else None
                slopes[cfg]["norm_ci95_naive"] = [float(v) for v in np.percentile(boot_norm_dist(t, x, y), [2.5, 97.5])]
                slopes[cfg]["fit_points"] = {"t": t.tolist(), "x": x.tolist(), "y": y.tolist()}
                slopes[cfg]["first_excluded_reason"] = "sensitivity check (first sampled frame)" if audit["first_gap_s"] <= 0.5 else "sensitivity check; first inter-frame gap is anomalous"
        # jump scan on primary residuals
        jumps = []
        good = [r for r in samples if r["valid_primary"]]
        if len(good) >= 5:
            fx, fy = slopes["primary"]["theil_sen"]["x"], slopes["primary"]["theil_sen"]["y"]
            for i in range(len(good) - 1):
                dt = good[i + 1]["t_rel_s"] - good[i]["t_rel_s"]
                if dt <= 0:
                    continue
                vx = (good[i + 1]["primary"]["x"] - good[i]["primary"]["x"]) / dt
                vy = (good[i + 1]["primary"]["y"] - good[i]["primary"]["y"]) / dt
                dvx = vx - fx["slope"]
                dvy = vy - fy["slope"]
                sx_ = max(fx["residual_scatter"], 1e-3)
                sy_ = max(fy["residual_scatter"], 1e-3)
                sig = float(np.hypot(dvx * dt / sx_, dvy * dt / sy_))
                if sig > 5:
                    jumps.append({"from_token": good[i]["token"], "to_token": good[i + 1]["token"],
                                  "dt_s": dt, "step_x_px": good[i + 1]["primary"]["x"] - good[i]["primary"]["x"],
                                  "step_y_px": good[i + 1]["primary"]["y"] - good[i]["primary"]["y"],
                                  "resid_sigma": float(sig)})
        # bounded secondary-feature check (star-attached vs detector-fixed; no mask-type assumption)
        companion = {"status": "not_detected", "candidates": [], "brightest_beyond_radius": []}
        mid = samples[len(samples) // 2]
        emid = entry_by_token[mid["token"]]
        a_mid = read_frame(emid["path"], emid["hdr"], emid["hbytes"])
        _, _, d_mid, s_mid = coarse_peak(a_mid)
        hd, wd = d_mid.shape
        Yc = (np.arange(hd)[:, None] * 4 + 2.0)
        Xc = (np.arange(wd)[None, :] * 4 + 2.0)
        dist_c = np.hypot(Yc - mid["coarse_y"], Xc - mid["coarse_x"])
        work = np.where((dist_c > 80) & (Yc > 40) & (Yc < 2180 - 40) & (Xc > 40) & (Xc < 3856 - 40), s_mid, -np.inf).copy()
        cand_list = []
        for _ in range(3):
            iy, ix = np.unravel_index(int(np.argmax(work)), work.shape)
            if not np.isfinite(work[iy, ix]):
                break
            cand_y, cand_x = iy * 4 + 2.0, ix * 4 + 2.0
            m_cand = measure(a_mid, cand_y, cand_x, **CFG_COMP)
            snr_mid = ((m_cand["peak"] - m_cand["bg"]) / max(m_cand["noise"], 1e-9)) if m_cand else 0.0
            cand_list.append((m_cand, snr_mid))
            y0 = max(0, iy - 15); y1 = min(hd, iy + 16)
            x0 = max(0, ix - 15); x1 = min(wd, ix + 16)
            work[y0:y1, x0:x1] = -np.inf
        def probe(a, cy, cx, half=8):
            H, W = a.shape
            if not (half <= cy < H - half and half <= cx < W - half):
                return None
            box = a[int(cy) - half:int(cy) + half + 1, int(cx) - half:int(cx) + half + 1].astype(np.float64)
            bgl = float(np.median(box))
            madl = 1.4826 * float(np.median(np.abs(box - bgl)))
            return {"max": float(box.max()), "snr": (float(box.max()) - bgl) / max(madl, 1e-9)}

        valid_samples = [r for r in samples if r["valid_primary"]]
        endpoints = [valid_samples[0], valid_samples[-1]] if len(valid_samples) >= 2 else [samples[0], samples[-1]]
        frame_cache = {}

        def frame_of(r):
            if r["token"] not in frame_cache:
                e2 = entry_by_token[r["token"]]
                frame_cache[r["token"]] = read_frame(e2["path"], e2["hdr"], e2["hbytes"])
            return frame_cache[r["token"]]

        for m_cand, snr_mid in cand_list:
            if not m_cand or snr_mid < 4.0:
                continue
            entry = {"initial": {"x": m_cand["x"], "y": m_cand["y"]}, "snr_mid": snr_mid}
            if mid["valid_primary"]:
                entry["offset_from_dominant_mid"] = [m_cand["x"] - mid["primary"]["x"], m_cand["y"] - mid["primary"]["y"]]
                entry["dist_from_dominant_mid_px"] = float(np.hypot(m_cand["y"] - mid["primary"]["y"], m_cand["x"] - mid["primary"]["x"]))
            end_checks = []
            for r in endpoints:
                if not r["valid_primary"] or not mid["valid_primary"]:
                    end_checks.append({"token": r["token"], "note": "endpoint or mid frame lacks a valid dominant centroid"})
                    continue
                pred_y = m_cand["y"] + (r["primary"]["y"] - mid["primary"]["y"])
                pred_x = m_cand["x"] + (r["primary"]["x"] - mid["primary"]["x"])
                a2 = frame_of(r)
                pr_cm = probe(a2, pred_y, pred_x)
                pr_fx = probe(a2, m_cand["y"], m_cand["x"])
                too_close = np.hypot(pred_y - r["primary"]["y"], pred_x - r["primary"]["x"]) < 45.0
                m_cm = None
                if pr_cm and pr_cm["snr"] >= 4.0 and not too_close:
                    m_cm = measure(a2, pred_y, pred_x, **CFG_COMP)
                end_checks.append({
                    "token": r["token"],
                    "pred_co_move": [pred_x, pred_y],
                    "hypothesis_baseline_px": float(np.hypot(r["primary"]["y"] - mid["primary"]["y"], r["primary"]["x"] - mid["primary"]["x"])),
                    "snr_co_move_hypothesis": pr_cm["snr"] if pr_cm else None,
                    "snr_fixed_hypothesis": pr_fx["snr"] if pr_fx else None,
                    "too_close_to_dominant": bool(too_close),
                    "measured_co_move": {"x": m_cm["x"], "y": m_cm["y"],
                                         "offset_from_dominant": [m_cm["x"] - r["primary"]["x"], m_cm["y"] - r["primary"]["y"]]}
                    if (m_cm and m_cm["valid"] and not m_cm["near_edge"]) else None,
                })
            entry["end_checks"] = end_checks
            cms = [e for e in end_checks if e.get("snr_co_move_hypothesis") is not None]
            entry["max_hypothesis_baseline_px"] = float(max([e.get("hypothesis_baseline_px", 0.0) for e in cms], default=0.0))
            separable = entry["max_hypothesis_baseline_px"] >= 30.0
            sep_ok_cm = [e for e in cms if e["snr_co_move_hypothesis"] >= 4.0 and e["hypothesis_baseline_px"] >= 30.0]
            sep_ok_fx = [e for e in cms if e.get("snr_fixed_hypothesis") and e["snr_fixed_hypothesis"] >= 4.0 and e["hypothesis_baseline_px"] >= 30.0]
            entry["co_move_supported"] = bool(sep_ok_cm and not sep_ok_fx)
            entry["fixed_hypothesis_supported"] = bool(sep_ok_fx and not sep_ok_cm)
            if not separable:
                entry["class_hint"] = (f"not separable in this run: dominant moved only {entry['max_hypothesis_baseline_px']:.0f} px between mid and endpoint frames, "
                                       "so co-move and detector-fixed probe positions overlap; cf. the OFF runs for the separable case")
            elif entry["co_move_supported"]:
                entry["class_hint"] = ("co-moving, star-attached (feature found at the star-relative offset in separable endpoint frames; "
                                       "optical mechanism not determined here)")
            elif entry["fixed_hypothesis_supported"]:
                entry["class_hint"] = "detector-fixed (feature found at the same detector location in separable endpoint frames)"
            else:
                entry["class_hint"] = "ambiguous (mixed or insufficient endpoint evidence)"
            ms = [e["measured_co_move"]["offset_from_dominant"] for e in end_checks
                  if e.get("measured_co_move") and (e.get("snr_co_move_hypothesis") or 0) >= 4.0]
            if len(ms) >= 2:
                entry["sep_angle_first_vs_last_deg"] = float(np.degrees(np.arctan2(ms[1][1], ms[1][0]) - np.arctan2(ms[0][1], ms[0][0])))
            companion["candidates"].append(entry)
        companion["status"] = "candidates_found" if companion["candidates"] else "not_detected"
        # ridge-vs-discrete diagnostic: brightest smoothed feature beyond increasing radii
        for rad in (60, 80, 100, 150, 200, 300, 400):
            mm = dist_c > rad
            sm = np.where(mm, s_mid / 25.0, -np.inf)
            iy, ix = np.unravel_index(int(np.argmax(sm)), sm.shape)
            fty, ftx = iy * 4 + 2.0, ix * 4 + 2.0
            box = a_mid[int(fty) - 15:int(fty) + 16, int(ftx) - 15:int(ftx) + 16].astype(np.float64)
            bgl = float(np.median(box))
            madl = 1.4826 * float(np.median(np.abs(box - bgl)))
            companion["brightest_beyond_radius"].append({
                "radius_px": rad, "x": ftx, "y": fty,
                "dist_from_dominant_px": float(np.hypot(fty - mid["coarse_y"], ftx - mid["coarse_x"])),
                "local_max": float(box.max()),
                "local_snr": (float(box.max()) - bgl) / max(madl, 1e-9)})
        medians[tag] = np.median(np.stack(ds, axis=0), axis=0)
        rec0 = samples[0]
        good_t = [r["t_rel_s"] for r in samples if r["valid_primary"]]
        run_data[tag] = {
            "capture_dir": rel, "audit": audit, "slopes": slopes, "jumps": jumps,
            "companion": companion, "samples": samples,
            "n_valid_primary": int(len(good_t)),
            "n_valid_alt": int(sum(1 for r in samples if r["valid_alt"])),
            "valid_time_window_s": [min(good_t), max(good_t)] if good_t else None,
            "median_field": {"bg_median": float(np.median(medians[tag])),
                             "p999": float(np.percentile(medians[tag], 99.9))},
            "gain": entries[0]["hdr"]["GAIN"], "offset": entries[0]["hdr"]["OFFSET"],
        }
        out["runs"][tag] = run_data[tag]
        out["plot_map"][tag] = f"sheet_full_{tag}.png"
        sheet_path = HERE / f"sheet_full_{tag}.png"
        save_full_sheet(tag, recs_for_sheet, slopes, sheet_path)
        # zoom entries: first/mid/last sampled frames
        picks = [0, len(samples) // 2, len(samples) - 1]
        for pi in picks:
            r = samples[pi]
            e2 = entry_by_token[r["token"]]
            a2 = read_frame(e2["path"], e2["hdr"], e2["hbytes"])
            zoom_recs.append((tag, {**r, "a": a2}))
        print(f"[{tag}] primary v=({slopes['primary']['vx_px_s']:.3f},{slopes['primary']['vy_px_s']:.3f}) "
              f"|v|={slopes['primary']['speed_px_s']:.3f} px/s alt|v|="
              f"{slopes['alt'].get('speed_px_s', float('nan')):.3f} companion={companion['status']}", flush=True)
    make_zoom_sheet(zoom_recs, HERE / "sheet_zoom_sources.png")
    median_meta = {t: {"gain": run_data[t]["gain"], "offset": run_data[t]["offset"],
                       "bg_median": run_data[t]["median_field"]["bg_median"],
                       "p999": run_data[t]["median_field"]["p999"]} for t, _ in RUNS}
    make_median_sheet(medians, median_meta, HERE / "sheet_median_fields.png")
    out["plot_map"].update({
        "zoom_sheet": "sheet_zoom_sources.png",
        "median_fields_sheet": "sheet_median_fields.png",
    })
    # cross-run comparison (screen-plane only)
    vecs = {t: np.array([run_data[t]["slopes"]["primary"]["vx_px_s"], run_data[t]["slopes"]["primary"]["vy_px_s"]]) for t, _ in RUNS}

    def ang(a, b):
        c = float(np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b)))
        return float(np.degrees(np.arccos(np.clip(c, -1, 1))))

    def norm_of(tag):
        return run_data[tag]["slopes"]["primary"]["speed_px_s"]

    def boot_component(tag, axis, seed):
        p = run_data[tag]["slopes"]["primary"]["fit_points"]
        t = np.array(p["t"])
        v = np.array(p[axis])
        rng = np.random.default_rng(seed)
        vals = []
        N = len(t)
        for _ in range(1000):
            idx = rng.integers(0, N, N)
            if len(np.unique(t[idx])) < 3:
                continue
            vals.append(theil_sen(t[idx], v[idx]))
        return np.array(vals)

    def boot_norm_of(tag, seed):
        p = run_data[tag]["slopes"]["primary"]["fit_points"]
        return boot_norm_dist(np.array(p["t"]), np.array(p["x"]), np.array(p["y"]), 1000, seed)

    def diff_norm_ci(a, b, seed):
        da = boot_norm_of(a, seed)
        db = boot_norm_of(b, seed + 1)
        n = min(len(da), len(db))
        d = db[:n] - da[:n]
        return [float(np.percentile(d, 2.5)), float(np.percentile(d, 97.5))]

    def diff_comp_ci(a, b, axis, seed):
        da = boot_component(a, axis, seed)
        db = boot_component(b, axis, seed + 1)
        n = min(len(da), len(db))
        d = db[:n] - da[:n]
        return [float(np.percentile(d, 2.5)), float(np.percentile(d, 97.5))]

    on_runs = ["A1-ON", "B-ON", "A2-ON"]
    off_runs = [t for t, _ in RUNS if t.endswith("OFF")]
    diag = "A1-OFF-diag-54"
    off_med = float(np.median([norm_of(t) for t in off_runs]))
    state_flags = {}
    if diag in run_data and norm_of(diag) < 0.5 * off_med:
        state_flags[diag] = (f"label-inconsistent: measures {norm_of(diag):.3f} px/s, an ON-like rate, versus the OFF sky rate ~{off_med:.2f} px/s; "
                             "the actual switch state is unconfirmed — do not use it as an OFF reference without resolving this")
    out["summary"] = {
        "run_vectors_px_s": {t: [float(vecs[t][0]), float(vecs[t][1])] for t in vecs},
        "run_speeds_px_s": {t: float(np.linalg.norm(vecs[t])) for t in vecs},
        "star_start_positions_frame1": {t: ([run_data[t]["samples"][0]["primary"]["x"], run_data[t]["samples"][0]["primary"]["y"]]
                                            if run_data[t]["samples"][0]["valid_primary"] else None) for t in run_data},
        "aba_on_comparison": {
            "norms": {t: norm_of(t) for t in on_runs},
            "norm_ci95_naive": {t: run_data[t]["slopes"]["primary"].get("norm_ci95_naive") for t in on_runs},
            "B_minus_A1_norm_ci95": diff_norm_ci("A1-ON", "B-ON", 11),
            "B_minus_A2_norm_ci95": diff_norm_ci("A2-ON", "B-ON", 22),
            "A2_minus_A1_norm_ci95": diff_norm_ci("A1-ON", "A2-ON", 33),
            "A1_vs_A2_vx_difference_ci95": diff_comp_ci("A1-ON", "A2-ON", "x", 41),
            "A1_vs_A2_vy_difference_ci95": diff_comp_ci("A1-ON", "A2-ON", "y", 43),
            "angles_deg": {"A1_vs_A2": ang(vecs["A1-ON"], vecs["A2-ON"]),
                           "A1_vs_B": ang(vecs["A1-ON"], vecs["B-ON"]),
                           "A2_vs_B": ang(vecs["A2-ON"], vecs["B-ON"])},
            "note": "difference intervals are independent-run bootstrap differences; each interval supports a direction only if it excludes zero. Single runs per state; no wind/mechanical attribution.",
        },
        "off_consistency": {
            "norms": {t: norm_of(t) for t in off_runs},
            "angles_deg": {t: float(np.degrees(np.arctan2(vecs[t][1], vecs[t][0]))) for t in off_runs},
        },
        "state_flags": state_flags,
        "observed_nonrepeatability_As": {
            "A2_minus_A1_norm_px_s": float(norm_of("A2-ON") - norm_of("A1-ON")),
            "A2_minus_A1_vy_px_s": float(run_data["A2-ON"]["slopes"]["primary"]["vy_px_s"] - run_data["A1-ON"]["slopes"]["primary"]["vy_px_s"]),
            "note": "returning to the physical 1degN mark did not reproduce A1 exactly; retained as observed non-repeatability",
        },
        "secondary_feature_offsets": {
            tag: [{"dist_px": c.get("dist_from_dominant_mid_px"),
                   "offset_xy_px": c.get("offset_from_dominant_mid"),
                   "class": c.get("class_hint")}
                  for c in run_data[tag]["companion"]["candidates"]]
            for tag, _ in RUNS
        },
    }
    with open(HERE / "oct09_verification.json", "w") as f:
        json.dump(py(out), f, indent=1)
    print("wrote", HERE / "oct09_verification.json")
    print("summary:", json.dumps(py(out["summary"]), indent=1))


if __name__ == "__main__":
    main()
