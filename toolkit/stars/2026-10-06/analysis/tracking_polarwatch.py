"""Semi-automated polar alignment: burst discovery, platform-axis readings and base-move advice.

The user leaves AstroDMx capturing short bursts (timelapse) while the platform tracks.
Each burst is plate-solved (copies only, via tracking_platesolve.solve_frame); consecutive
bursts measure the platform's own rotation, whose axis is the platform polar axis.

Segments: a base move (lift-and-place, push bolts, feet) invalidates any pair that spans
it. A segment ends at a user move mark or when a pair's rotation rate is implausible for
tracking (``RATE_PLAUSIBLE``), which is what a move or bump between bursts produces.
A user slew mark (the user pressed the Ekos slew buttons between bursts) replaces the rate
check for that pair with a platform-rotation check: rotation within ``SLEW_THETA_RANGE``
and an axis within ``tp.AXIS_FROM_POLE_LIMIT_DEG`` of the pole (a lift-and-place turns
the base about the zenith, which fails it). Slew pairs give a large rotation in seconds,
so the 1'/theta axis floor drops quickly. Within a segment the reading uses the longest
baseline (first burst -> newest burst), because the axis uncertainty falls as 1'/theta.

Advice (user preferences, 2026-10-24): one full correction (heading and tilt together),
no half steps unless the measurement is shaky, and no move below ``move_threshold_deg``.
A tilt or heading component smaller than twice its own uncertainty is left alone.
Nothing here commands the controller.
"""
from __future__ import annotations

import math
from pathlib import Path

import numpy as np

import tracking_platesolve as tp

FRAME_SETTLE_S = 3.0          # a frame is ready once unmodified this long and full-sized
BURST_QUIET_S = 8.0           # a burst is ready once no frame arrived for this long
LOOSE_BURST_GAP_S = 20.0      # loose frames further apart than this start a new burst
MAX_FRAMES_PER_BURST = 3
RATE_PLAUSIBLE = (0.8, 1.2)   # rotation/sidereal outside this: base moved or bumped between bursts
RATE_SHAKY = (0.9, 1.1)       # inside RATE_PLAUSIBLE but outside this: a stall or jump; reading shaky
ALIGNED_DEG = tp.TARGET_TOTAL_ERROR_DEG
MOVE_THRESHOLD_DEG = 2.0
SHAKY_ABS_DEG = 1.0
SHAKY_REL = 0.35
SLEW_THETA_RANGE = (0.5, 12.0)   # deg: plausible platform rotation for a marked slew pair
CONSISTENCY_NSIGMA = 3.0         # consecutive-pair axes vs the longest-baseline axis


# --- burst discovery -------------------------------------------------------------------------

def _expected_size(path):
    keywords, header_bytes = tp.read_fits_header(path)
    width = int(float(keywords["NAXIS1"]))
    height = int(float(keywords["NAXIS2"]))
    depth = abs(int(float(keywords["BITPIX"]))) // 8
    data = width * height * depth
    return header_bytes + data + (-data % 2880), data


def frame_ready(path, now, settle_s=FRAME_SETTLE_S):
    """True when the frame is a complete original capture that has stopped changing."""
    path = Path(path)
    try:
        stat = path.stat()
        if now - stat.st_mtime < settle_s:
            return False
        padded, data = _expected_size(path)
    except (OSError, ValueError, KeyError):
        return False
    return stat.st_size in (padded, padded - (-data % 2880))


def discover_bursts(watch_dir, now, *, settle_s=FRAME_SETTLE_S, quiet_s=BURST_QUIET_S,
                    loose_gap_s=LOOSE_BURST_GAP_S):
    """Ready bursts under ``watch_dir``: one per subfolder, loose frames grouped by time gap.

    Returns a list of {"id", "frames": [paths], "newest_mtime"} sorted by first-frame time.
    AppleDouble ``._`` files and non-original names are ignored; incomplete bursts are left out.
    """
    watch_dir = Path(watch_dir)
    groups = {}
    loose = []
    for path in sorted(watch_dir.rglob("*")):
        if not path.is_file() or path.name.startswith(tp._APPLEDOUBLE_PREFIX):
            continue
        if not tp.is_original_frame_name(path.name):
            continue
        if path.parent == watch_dir:
            loose.append(path)
        else:
            groups.setdefault(str(path.parent.relative_to(watch_dir)), []).append(path)
    if loose:
        stamped = sorted((tp.frame_metadata(p)["time_unix"], p) for p in loose)
        current, last_t, index = [], None, 0
        for t, p in stamped:
            if last_t is not None and t - last_t > loose_gap_s:
                groups[f"loose-{index:03d}"] = current
                current, index = [], index + 1
            current.append(p)
            last_t = t
        groups[f"loose-{index:03d}"] = current
    bursts = []
    for burst_id, paths in groups.items():
        newest = max(p.stat().st_mtime for p in paths)
        if now - newest < quiet_s or not all(frame_ready(p, now, settle_s) for p in paths):
            continue
        frames = sorted(paths, key=lambda p: tp.frame_metadata(p)["time_unix"])
        bursts.append({"id": burst_id, "frames": frames, "newest_mtime": newest,
                       "first_time_unix": tp.frame_metadata(frames[0])["time_unix"]})
    return sorted(bursts, key=lambda b: b["first_time_unix"])


# --- solving -------------------------------------------------------------------------------

def solve_burst(burst, solver, *, max_frames=MAX_FRAMES_PER_BURST, hint=None,
                expected_scale=tp.CAMERA_DEFAULTS["expected_scale_arcsec_px"]):
    """Solve up to ``max_frames`` frames of a burst with ``solver(meta, hint) -> record``.

    Frames with an ASTAP warning/error, a failed solve or a scale outside tolerance are kept
    as failures with a reason, never used. Returns (solved burst dict, last good hint).
    """
    good, failed = [], []
    for path in burst["frames"][:max_frames]:
        meta = tp.frame_metadata(path)
        try:
            record = solver(meta, hint)
        except Exception as exc:  # recorded, never silently dropped
            failed.append({"frame": meta["name"], "reason": str(exc)[:300]})
            continue
        wcs = record["wcs"]
        scale = math.sqrt(abs(float(np.linalg.det(np.asarray(wcs["cd"], dtype=float))))) * 3600.0
        if wcs.get("astap_warning") or wcs.get("astap_error"):
            failed.append({"frame": meta["name"], "reason": f"ASTAP warning: {wcs.get('astap_warning') or wcs.get('astap_error')}"})
            continue
        if abs(scale / expected_scale - 1.0) > tp.SCALE_TOLERANCE:
            failed.append({"frame": meta["name"], "reason": f"scale {scale:.4f}\"/px outside 0.5% of {expected_scale}"})
            continue
        good.append({"frame": meta["name"], "time_unix": meta["time_unix"], "time_utc": meta["time_utc"],
                     "wcs": wcs, "scale_arcsec_px": scale, "stars": record.get("detected_stars")})
        hint = (wcs["crval"][0] / 15.0, wcs["crval"][1])
    solved = {"id": burst["id"], "good": good, "failed": failed,
              "time_unix": float(np.median([g["time_unix"] for g in good])) if good else burst["first_time_unix"]}
    return solved, hint


# --- readings ------------------------------------------------------------------------------

def pair_reading(burst_a, burst_b, site):
    """Median and scatter over every good frame pair spanning two solved bursts."""
    outs = [tp.rotation_and_axis(x["wcs"], x["time_unix"], y["wcs"], y["time_unix"], site)
            for x in burst_a["good"] for y in burst_b["good"]]
    if not outs:
        return None

    def stat(key):
        values = [o[key] for o in outs]
        return float(np.median(values)), float(np.std(values))

    theta, theta_sd = stat("theta_deg")
    interval = float(np.median([o["interval_s"] for o in outs]))
    rate = tp.rate_ratio(theta, interval)
    floor = tp.axis_uncertainty_deg(theta)
    pole, pole_sd = stat("pole_error_deg")
    alt, alt_sd = stat("alt_error_deg")
    az, az_sd = stat("az_error_angle_deg_west")
    az_sky, _ = stat("az_error_sky_deg_west")
    return {
        "from": burst_a["id"], "to": burst_b["id"], "n_pairs": len(outs),
        "interval_s": interval, "theta_deg": theta, "theta_sd_deg": theta_sd, "rate_ratio": rate,
        "axis_uncertainty_floor_deg": floor,
        "pole_error_deg": pole, "pole_sigma_deg": max(pole_sd, floor),
        "alt_error_deg": alt, "alt_sigma_deg": max(alt_sd, floor),
        "az_error_angle_deg_west": az, "az_sigma_deg": max(az_sd, floor),
        "az_error_sky_deg_west": az_sky,
        "ut1": max((o["ut1"] for o in outs), key=lambda u: u["prediction_age_days"]),
    }


def segments(solved_bursts, move_marks_unix=(), site=None, rate_plausible=RATE_PLAUSIBLE, slew_marks_unix=()):
    """Split solved bursts into segments with no base move inside.

    Breaks at user move marks (a mark between two bursts) and at any consecutive pair whose
    rate ratio is outside ``rate_plausible``, unless a slew mark lies between them; a marked
    slew pair must instead pass the platform-rotation check. Bursts with no good solve are
    skipped. Returns (segments as lists of bursts, break records, ids of bursts reached by a slew).
    """
    site = site or tp.SITE_DEFAULTS
    usable = [b for b in sorted(solved_bursts, key=lambda b: b["time_unix"]) if b["good"]]
    marks = sorted(float(m) for m in move_marks_unix)
    slews = sorted(float(m) for m in slew_marks_unix)
    result, breaks, slewed = [], [], set()
    current = []
    for burst in usable:
        if current:
            previous = current[-1]

            def between(times):
                return next((m for m in times if previous["time_unix"] < m <= burst["time_unix"]), None)
            mark, slew = between(marks), between(slews)
            reason = None
            if mark is not None:
                reason = f"user marked a base move at {tp.iso_utc(mark)}"
            else:
                reading = pair_reading(previous, burst, site)
                if slew is not None:
                    if not (SLEW_THETA_RANGE[0] <= reading["theta_deg"] <= SLEW_THETA_RANGE[1]
                            and reading["pole_error_deg"] < tp.AXIS_FROM_POLE_LIMIT_DEG):
                        reason = (f"marked slew between {previous['id']} and {burst['id']} is not a platform "
                                  f"rotation (turned {reading['theta_deg']:.1f} deg about an axis "
                                  f"{reading['pole_error_deg']:.0f} deg from the pole): base moved or bumped")
                    else:
                        slewed.add(burst["id"])
                elif not rate_plausible[0] <= reading["rate_ratio"] <= rate_plausible[1]:
                    reason = (f"rotation {reading['rate_ratio']:.2f}x sidereal between {previous['id']} and "
                              f"{burst['id']}: base moved or bumped")
            if reason:
                breaks.append({"after": previous["id"], "before": burst["id"], "reason": reason})
                result.append(current)
                current = []
        current.append(burst)
    if current:
        result.append(current)
    return result, breaks, slewed


def advise(reading, geometry, *, move_threshold_deg=MOVE_THRESHOLD_DEG, aligned_deg=ALIGNED_DEG):
    """Plain-word verdict and base move for one reading (status dict)."""
    if reading is None:
        return {"status": "unavailable", "reason": "need two solved bursts without a base move between them",
                "move": None}
    pole, sigma = reading["pole_error_deg"], reading["pole_sigma_deg"]
    rate = reading["rate_ratio"]
    includes_slew = bool(reading.get("includes_slew"))
    shaky_reasons = list(reading.get("consistency_problems") or [])
    if sigma > max(SHAKY_ABS_DEG, SHAKY_REL * pole):
        shaky_reasons.append(f"uncertainty {sigma:.1f} deg is large for a {pole:.1f} deg error "
                             f"(longer gap between bursts or more stars needed)")
    if not includes_slew and not RATE_SHAKY[0] <= rate <= RATE_SHAKY[1]:
        shaky_reasons.append(f"tracking ran at {rate:.2f}x during the pair (stall, jump or early-travel creep)")
    base = {"pole_error_deg": pole, "pole_sigma_deg": sigma, "rate_ratio": rate, "move": None}
    if pole <= aligned_deg and not shaky_reasons:
        return {**base, "status": "aligned", "reason": f"pole error {pole:.2f} deg is within {aligned_deg} deg: image"}
    if shaky_reasons:
        return {**base, "status": "withheld", "reason": "measurement shaky, take another burst before moving: "
                + "; ".join(shaky_reasons)}
    if pole < move_threshold_deg:
        return {**base, "status": "no_move",
                "reason": f"pole error {pole:.2f} deg is below the {move_threshold_deg} deg move threshold: image"}
    if geometry is None:
        return {**base, "status": "unavailable",
                "reason": "no platform geometry stored: angles only (store L_az/L_alt with platesolve_alignment)"}
    az, az_sigma = reading["az_error_angle_deg_west"], reading["az_sigma_deg"]
    alt, alt_sigma = reading["alt_error_deg"], reading["alt_sigma_deg"]
    move = {}
    if abs(az) > 2.0 * az_sigma:
        mm = float(geometry["l_az_mm"]) * math.tan(math.radians(abs(az)))
        side = "EAST" if az > 0 else "WEST"
        turn = "clockwise" if az > 0 else "anticlockwise"
        move["heading"] = {"deg": abs(az), "mm": mm, "direction": side,
                           "text": f"north end {mm:.0f} mm {side} (a {abs(az):.1f} deg {turn} turn seen from above; "
                                   f"south feet stay put)"}
    else:
        move["heading"] = {"deg": 0.0, "mm": 0.0, "direction": None,
                           "text": f"heading {az:+.1f} deg is within its uncertainty ({az_sigma:.1f}): leave it"}
    if abs(alt) > 2.0 * alt_sigma:
        # Tilting the base about its east-west line changes the axis altitude by the same angle;
        # the user sets tilt with an inclinometer, so degrees lead and mm is for reference.
        mm = float(geometry["l_alt_mm"]) * math.tan(math.radians(abs(alt)))
        verb = "LOWER" if alt > 0 else "RAISE"
        move["tilt"] = {"deg": abs(alt), "mm": mm, "direction": verb,
                        "text": f"{verb} the north end by {abs(alt):.1f} deg (inclinometer, north-south; "
                                f"about {mm:.0f} mm)"}
    else:
        move["tilt"] = {"deg": 0.0, "mm": 0.0, "direction": None,
                        "text": f"tilt {alt:+.1f} deg is within its uncertainty ({alt_sigma:.1f}): leave it"}
    if move["heading"]["direction"] is None and move["tilt"]["direction"] is None:
        return {**base, "status": "withheld",
                "reason": "error above threshold but neither component exceeds twice its uncertainty: re-measure"}
    return {**base, "status": "move", "reason": "one full correction (heading and tilt together), then re-measure",
            "move": move}


def _axis_disagreement_deg(a, b, lat_deg):
    """Small-angle separation of two readings' axes from their alt and azimuth-angle errors."""
    d_alt = a["alt_error_deg"] - b["alt_error_deg"]
    d_az = (a["az_error_angle_deg_west"] - b["az_error_angle_deg_west"]) * math.cos(math.radians(lat_deg))
    return math.hypot(d_alt, d_az)


def consistency_problems(segment, longest, site, nsigma=CONSISTENCY_NSIGMA):
    """Each consecutive pair's axis must agree with the longest-baseline axis.

    A platform that is still settling (tilt changing after a rewind or move) or was nudged
    between bursts gives consecutive pairs that disagree; one averaged reading would hide it.
    The limit is the larger of nsigma combined uncertainty and SHAKY_REL of the error, so a
    wobble that cannot change the size of the move (3 deg on a 15 deg error) does not block it.
    """
    problems = []
    for first, second in zip(segment, segment[1:]):
        pair = pair_reading(first, second, site)
        separation = _axis_disagreement_deg(pair, longest, float(site["lat_deg"]))
        bound = max(nsigma * math.hypot(pair["pole_sigma_deg"], longest["pole_sigma_deg"]),
                    SHAKY_REL * longest["pole_error_deg"])
        if separation > bound:
            problems.append(f"axis changed between bursts: {first['id']}->{second['id']} reads "
                            f"{pair['pole_error_deg']:.1f} deg, {separation:.1f} deg from the overall axis "
                            f"(limit {bound:.1f}); platform settling, nudged or tilt changing")
    return problems


def latest_reading(solved_bursts, *, site=None, move_marks_unix=(), slew_marks_unix=(), geometry=None,
                   move_threshold_deg=MOVE_THRESHOLD_DEG):
    """Reading and advice for the newest segment's longest baseline."""
    site = site or tp.SITE_DEFAULTS
    segs, breaks, slewed = segments(solved_bursts, move_marks_unix, site, slew_marks_unix=slew_marks_unix)
    if not segs or len(segs[-1]) < 2:
        reading = None
    else:
        reading = pair_reading(segs[-1][0], segs[-1][-1], site)
        reading["includes_slew"] = any(b["id"] in slewed for b in segs[-1][1:])
        reading["consistency_problems"] = (consistency_problems(segs[-1], reading, site)
                                           if len(segs[-1]) >= 3 else [])
    return {"reading": reading, "advice": advise(reading, geometry, move_threshold_deg=move_threshold_deg),
            "segments": [[b["id"] for b in s] for s in segs], "breaks": breaks}


def format_line(result):
    """One terminal line per update."""
    reading, advice = result["reading"], result["advice"]
    if reading is None:
        if result.get("breaks"):
            return (f"waiting: {result['breaks'][-1]['reason']}; "
                    f"one more burst without moving the base gives a fresh reading")
        return f"waiting: {advice['reason']}"
    motion = (f"includes a slew, platform turned {reading['theta_deg']:.1f} deg" if reading.get("includes_slew")
              else f"speed {reading['rate_ratio']:.2f}x")
    head = (f"{reading['from']} -> {reading['to']} ({reading['interval_s'] / 60:.1f} min): pole error "
            f"{reading['pole_error_deg']:.1f} +/- {reading['pole_sigma_deg']:.1f} deg, {motion}")
    if advice["status"] == "move":
        return head + "\n  MOVE: " + "; ".join(advice["move"][k]["text"] for k in ("heading", "tilt"))
    return head + f"\n  {advice['status'].upper()}: {advice['reason']}"
