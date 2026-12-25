#!/usr/bin/env python3
"""True-north floor line from a building-edge bearing (library).

Turns two Google Maps satellite-view clicks along a long straight building edge
that is parallel to the balcony wall/railing into:

* the edge bearing (0-180 deg east of true north), its length and the
  worst-case click-error uncertainty, averaged over one or more coordinate
  pairs; and
* a reproducible floor marking -- measure ``D`` along the wall, then offset
  ``s = D*tan(alpha)`` perpendicular to the wall, away from the wall onto the
  balcony -- whose line A->C points along true north-south (or east-west).

The result is a coarse platform heading (roughly 1-2 deg), enough to set the
platform before drift/plate-solve alignment (``platesolve_alignment.py``,
``tracking_platesolve.py``) refines what is left.

Everything the tool was told is labelled ``measured``, ``computed`` or
``assumption``.  The map clicks, the wall/railing-parallel statement and the
balcony side are user assertions, recorded as such; the flat-earth bearing
formula is a documented approximation (fine below about 1 km) and is checked
against an independent geodesic (``pyproj`` when available, else a stdlib
Vincenty inverse).

Library only; the CLI is ``north_line.py``.
"""
from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from pathlib import Path

# --- flat-earth metres-per-degree coefficients (prompt formula) -------------
M_LAT_COS2 = 559.82
M_LAT_COS4 = 1.175
M_LAT_CONST = 111132.92
M_LON_COS1 = 111412.84
M_LON_COS3 = 93.5

CLICK_ERROR_M_DEFAULT = 0.5      # right-click placement error per coordinate
BASELINE_MM_DEFAULT = 1000.0     # mark A->B baseline along the wall
OFFSET_ERROR_MM_DEFAULT = 3.0    # measuring error delta in the offset s
SITE_LAT_DEG = 45.394            # site latitude quoted in the prompt
DESIGN_LAT_DEG = 45.27889        # platform design latitude quoted in the prompt
WGS84_A = 6378137.0
WGS84_F = 1.0 / 298.257223563

COMPASS_8 = ("north", "north-east", "east", "south-east",
             "south", "south-west", "west", "north-west")
CARDINAL_4 = {"N": 0.0, "E": 90.0, "S": 180.0, "W": 270.0}
CARDINAL_DEG = ((0.0, "north"), (90.0, "east"), (180.0, "south"), (270.0, "west"))

GEOMETRY_PATH_DEFAULT = Path(__file__).resolve().parents[3] / "platform_controller" / "platform_geometry.json"

# Weighting note: each pair's likely bearing error falls as 1/L, so the inverse
# variance weight is proportional to L**2.  Documented, and used throughout.
WEIGHTING = "L^2 (inverse-variance equivalent: sigma_proportional_to_1/L)"


class NorthLineError(ValueError):
    """Bad input or a request that cannot be honoured safely."""


# --------------------------------------------------------------------------- #
# Flat-earth geometry
# --------------------------------------------------------------------------- #
def metres_per_degree_lat(phi_rad):
    """Metres per degree of latitude at ``phi_rad`` (prompt formula)."""
    return (M_LAT_CONST - M_LAT_COS2 * math.cos(2 * phi_rad)
            + M_LAT_COS4 * math.cos(4 * phi_rad))


def metres_per_degree_lon(phi_rad):
    """Metres per degree of longitude at ``phi_rad`` (prompt formula)."""
    return M_LON_COS1 * math.cos(phi_rad) - M_LON_COS3 * math.cos(3 * phi_rad)


def axial_deg(bearing_deg):
    """Normalise a bearing to an undirected line, 0-180 deg (an edge has no ends)."""
    return bearing_deg % 180.0


def directed_diff_deg(a, b):
    """Signed smallest difference ``a - b`` in (-180, 180]."""
    return ((a - b + 180.0) % 360.0) - 180.0


def axial_diff_deg(a, b):
    """Smallest angle between two *lines* (unsigned), 0-90 deg."""
    return abs(directed_diff_deg(2.0 * a, 2.0 * b)) / 2.0


def bearing_of_vector(east_m, north_m):
    """Compass bearing (deg clockwise from north) of an (East, North) vector."""
    bearing = math.degrees(math.atan2(east_m, north_m)) % 360.0
    return 0.0 if bearing > 360.0 - 1e-7 else bearing    # keep due north at 0.00, not 360.00


def worst_case_uncertainty_deg(click_error_m, length_m):
    """Prompt's worst case: ``atan(sqrt(2)*e / L)`` (both clicks move)."""
    if length_m <= 0:
        raise NorthLineError("edge length must be positive")
    return math.degrees(math.atan(math.sqrt(2.0) * click_error_m / length_m))


def single_click_uncertainty_deg(click_error_m, length_m):
    """``atan(e / L)`` -- the convention behind the prompt's quoted +/-4 deg and
    +/-1.8 deg regression figures (see the note in the report)."""
    if length_m <= 0:
        raise NorthLineError("edge length must be positive")
    return math.degrees(math.atan(click_error_m / length_m))


def parse_point(text):
    """Parse ``"lat,lon"`` decimal degrees into a ``(lat, lon)`` float tuple."""
    if not isinstance(text, str) or "," not in text:
        raise NorthLineError(f"expected 'lat,lon' decimal degrees, got {text!r}")
    lat_s, lon_s = text.split(",", 1)
    try:
        lat = float(lat_s.strip())
        lon = float(lon_s.strip())
    except ValueError as exc:
        raise NorthLineError(f"unreadable coordinate {text!r}: {exc}") from exc
    if not (-90.0 <= lat <= 90.0) or not (-180.0 <= lon <= 180.0):
        raise NorthLineError(f"coordinate out of range: {text!r}")
    return lat, lon


# --------------------------------------------------------------------------- #
# Independent geodesic cross-check
# --------------------------------------------------------------------------- #
def vincenty_inverse(lat1, lon1, lat2, lon2, a=WGS84_A, f=WGS84_F, max_iter=200, tol=1e-12):
    """Stdlib Vincenty inverse: ``(distance_m, forward_azimuth_deg, back_azimuth_deg)``."""
    b = (1.0 - f) * a
    L = math.radians(lon2 - lon1)
    U1 = math.atan((1.0 - f) * math.tan(math.radians(lat1)))
    U2 = math.atan((1.0 - f) * math.tan(math.radians(lat2)))
    sinU1, cosU1 = math.sin(U1), math.cos(U1)
    sinU2, cosU2 = math.sin(U2), math.cos(U2)
    lam = L
    for _ in range(max_iter):
        sinLam, cosLam = math.sin(lam), math.cos(lam)
        sinSigma = math.hypot(cosU2 * sinLam, cosU1 * sinU2 - sinU1 * cosU2 * cosLam)
        if sinSigma == 0.0:
            return 0.0, 0.0, 0.0
        cosSigma = sinU1 * sinU2 + cosU1 * cosU2 * cosLam
        sigma = math.atan2(sinSigma, cosSigma)
        sinAlpha = cosU1 * cosU2 * sinLam / sinSigma
        cos2Alpha = 1.0 - sinAlpha * sinAlpha
        cos2SigmaM = 0.0 if cos2Alpha == 0.0 else cosSigma - 2.0 * sinU1 * sinU2 / cos2Alpha
        C = f / 16.0 * cos2Alpha * (4.0 + f * (4.0 - 3.0 * cos2Alpha))
        lam_prev = lam
        lam = L + (1.0 - C) * f * sinAlpha * (
            sigma + C * sinSigma * (cos2SigmaM + C * cosSigma * (-1.0 + 2.0 * cos2SigmaM ** 2)))
        if abs(lam - lam_prev) < tol:
            break
    else:
        raise NorthLineError("Vincenty inverse did not converge")
    u2 = cos2Alpha * (a * a - b * b) / (b * b)
    A = 1.0 + u2 / 16384.0 * (4096.0 + u2 * (-768.0 + u2 * (320.0 - 175.0 * u2)))
    B = u2 / 1024.0 * (256.0 + u2 * (-128.0 + u2 * (74.0 - 47.0 * u2)))
    dsigma = B * sinSigma * (cos2SigmaM + B / 4.0 * (
        cosSigma * (-1.0 + 2.0 * cos2SigmaM ** 2)
        - B / 6.0 * cos2SigmaM * (-3.0 + 4.0 * sinSigma ** 2) * (-3.0 + 4.0 * cos2SigmaM ** 2)))
    dist = b * A * (sigma - dsigma)
    az1 = math.degrees(math.atan2(cosU2 * sinLam, cosU1 * sinU2 - sinU1 * cosU2 * cosLam)) % 360.0
    az2 = (math.degrees(math.atan2(cosU1 * sinLam,
                                   -sinU1 * cosU2 + cosU1 * sinU2 * cosLam)) + 180.0) % 360.0
    return dist, az1, az2


def geodesic_check(lat1, lon1, lat2, lon2):
    """Independent geodesic azimuth from P1 to P2 (pyproj if importable, else Vincenty)."""
    try:
        import pyproj  # noqa: F401  (optional; not always cached offline)

        geod = pyproj.Geod(ellps="WGS84")
        az12, az21, dist = geod.inv(lon1, lat1, lon2, lat2)
        return {"method": f"pyproj.Geod WGS84 (pyproj {pyproj.__version__})",
                "available": True,
                "distance_m": float(dist), "azimuth_deg_east_of_north": float(az12) % 180.0}
    except ImportError:
        dist, az1, _ = vincenty_inverse(lat1, lon1, lat2, lon2)
        return {"method": "vincenty_inverse (stdlib fallback; pyproj not available offline)",
                "available": True,
                "distance_m": dist, "azimuth_deg_east_of_north": az1 % 180.0}


# --------------------------------------------------------------------------- #
# Per-pair and multi-pair bearing
# --------------------------------------------------------------------------- #
def measure_pair(index, p1, p2, click_error_m=CLICK_ERROR_M_DEFAULT):
    """Flat-earth bearing/length/uncertainty for one coordinate pair, plus a check."""
    lat1, lon1 = p1
    lat2, lon2 = p2
    mean_lat = math.radians((lat1 + lat2) / 2.0)
    d_north = (lat2 - lat1) * metres_per_degree_lat(mean_lat)
    d_east = (lon2 - lon1) * metres_per_degree_lon(mean_lat)
    length = math.hypot(d_north, d_east)
    if length <= 0:
        raise NorthLineError(f"pair {index}: the two clicks are the same point")
    bearing = axial_deg(bearing_of_vector(d_east, d_north))
    geo = geodesic_check(lat1, lon1, lat2, lon2)
    return {
        "index": index,
        "p1": [lat1, lon1],
        "p2": [lat2, lon2],
        "mean_lat_deg": (lat1 + lat2) / 2.0,
        "delta_north_m": d_north,
        "delta_east_m": d_east,
        "length_m": length,
        "bearing_deg_east_of_north": bearing,
        "angle_from_east_west_deg": (bearing - 90.0) if bearing > 45.0 else None,
        "uncertainty_worst_case_deg": worst_case_uncertainty_deg(click_error_m, length),
        "uncertainty_single_click_deg": single_click_uncertainty_deg(click_error_m, length),
        "geodesic": geo,
        "geodesic_agreement_deg": axial_diff_deg(bearing, geo["azimuth_deg_east_of_north"]),
        "geodesic_distance_difference_m": geo["distance_m"] - length,
    }


def combine_pairs(pairs, click_error_m=CLICK_ERROR_M_DEFAULT):
    """L^2-weighted axial mean bearing, spread, combined uncertainty and a flag.

    A line bearing is axial (0-180 deg), so the mean is taken by doubling the
    angles onto the circle before averaging and halving again, which is stable
    across the 0/180 boundary.  The spread is the largest individual deviation
    from the mean; the combined uncertainty propagates each pair's uncertainty
    with the same L^2 weights.
    """
    if not pairs:
        raise NorthLineError("no coordinate pairs to combine")
    weights = [p["length_m"] ** 2 for p in pairs]
    total = sum(weights)
    x = sum(w * math.cos(math.radians(2.0 * p["bearing_deg_east_of_north"]))
            for w, p in zip(weights, pairs))
    y = sum(w * math.sin(math.radians(2.0 * p["bearing_deg_east_of_north"]))
            for w, p in zip(weights, pairs))
    if math.hypot(x, y) == 0.0:
        raise NorthLineError("the pairs point in opposite directions; average is undefined")
    bearing = axial_deg(0.5 * math.degrees(math.atan2(y, x)))
    spread = max(axial_diff_deg(p["bearing_deg_east_of_north"], bearing) for p in pairs)
    sigma_worst = math.sqrt(sum((w / total) ** 2 * p["uncertainty_worst_case_deg"] ** 2
                                for w, p in zip(weights, pairs)))
    sigma_single = math.sqrt(sum((w / total) ** 2 * p["uncertainty_single_click_deg"] ** 2
                                 for w, p in zip(weights, pairs)))
    max_geo_mismatch = max(p["geodesic_agreement_deg"] for p in pairs)
    return {
        "bearing_deg_east_of_north": bearing,
        "angle_from_east_west_deg": (bearing - 90.0) if bearing > 45.0 else None,
        "pair_count": len(pairs),
        "pair_bearings_deg": [p["bearing_deg_east_of_north"] for p in pairs],
        "pair_lengths_m": [p["length_m"] for p in pairs],
        "weighting": WEIGHTING,
        "spread_deg": spread,
        "combined_uncertainty_worst_case_deg": sigma_worst,
        "combined_uncertainty_single_click_deg": sigma_single,
        "pairs_agree_within_uncertainty": spread <= sigma_worst,
        "agreement_threshold_deg": 0.1 if len(pairs) == 1 else sigma_worst,
        "max_geodesic_agreement_deg": max_geo_mismatch,
        "max_geodesic_agreement_ok": max_geo_mismatch <= 0.01,
        "total_length_m": sum(p["length_m"] for p in pairs),
    }


# --------------------------------------------------------------------------- #
# Wall -> floor-line direction logic (fully general)
# --------------------------------------------------------------------------- #
def choose_axis(bearing_deg):
    """Pick the true axis the wall is closest to, and the wall-to-axis angle alpha."""
    ns = min(bearing_deg, 180.0 - bearing_deg)
    ew = abs(bearing_deg - 90.0)
    if ns <= ew:
        return "north-south", ns
    return "east-west", ew


def _nearest_cardinal(bearing_deg):
    return min(CARDINAL_DEG, key=lambda c: abs(directed_diff_deg(bearing_deg, c[0])))


def _nearest_compass_8(bearing_deg):
    idx = int(round(bearing_deg / 45.0)) % 8
    return COMPASS_8[idx]


def direction_plan(bearing_deg, balcony_side, baseline_mm=BASELINE_MM_DEFAULT,
                   offset_error_mm=OFFSET_ERROR_MM_DEFAULT):
    """Generalised A/B/C floor construction for any wall bearing and balcony side.

    Works for a wall east *or* west of north, a wall closer to north-south *or*
    east-west, and a balcony on any of the four sides.  The offset direction is
    always the perpendicular that points away from the wall onto the balcony
    floor; the along-wall direction is whichever of the two wall ends makes
    A->C land exactly on the true axis.  All coordinates are a local
    (East, North) frame in millimetres with A at the origin.
    """
    if balcony_side not in CARDINAL_4:
        raise NorthLineError(f"balcony side must be one of {sorted(CARDINAL_4)}")
    if baseline_mm <= 0:
        raise NorthLineError("baseline D must be positive")
    th = math.radians(bearing_deg)
    u = (math.sin(th), math.cos(th))                 # (East, North) toward bearing's end
    perp_plus = (math.cos(th), -math.sin(th))        # bearing + 90
    perp_minus = (-math.cos(th), math.sin(th))       # bearing + 270 (= bearing - 90)
    side_bearing = CARDINAL_4[balcony_side]
    side_vec = (math.sin(math.radians(side_bearing)), math.cos(math.radians(side_bearing)))

    bp = bearing_of_vector(*perp_plus)
    bm = bearing_of_vector(*perp_minus)
    if abs(directed_diff_deg(bp, side_bearing)) <= abs(directed_diff_deg(bm, side_bearing)):
        offset_vec, offset_bearing = perp_plus, bp
    else:
        offset_vec, offset_bearing = perp_minus, bm
    side_misalignment = abs(directed_diff_deg(offset_bearing, side_bearing))

    axis, alpha_deg = choose_axis(bearing_deg)
    offset_mm = baseline_mm * math.tan(math.radians(alpha_deg))
    target_axis_deg = 0.0 if axis == "north-south" else 90.0

    def candidate(sign):
        """A->C vector with A at the origin for a wall stepped toward ``sign*u``."""
        return (sign * u[0], sign * u[1]), (
            baseline_mm * sign * u[0] + offset_mm * offset_vec[0],
            baseline_mm * sign * u[1] + offset_mm * offset_vec[1])

    c_plus = candidate(1)
    c_minus = candidate(-1)
    if axial_diff_deg(bearing_of_vector(*c_plus[1]), target_axis_deg) <= \
            axial_diff_deg(bearing_of_vector(*c_minus[1]), target_axis_deg):
        along_vec, a_to_c_vec = c_plus
    else:
        along_vec, a_to_c_vec = c_minus

    a = (0.0, 0.0)
    b = (baseline_mm * along_vec[0], baseline_mm * along_vec[1])
    c = a_to_c_vec

    a_to_b = bearing_of_vector(*along_vec)
    a_to_c = bearing_of_vector(*a_to_c_vec)
    true_dir_deg, true_dir = _nearest_cardinal(a_to_c)

    return {
        "axis": axis,
        "alpha_deg": alpha_deg,
        "offset_mm": offset_mm,
        "baseline_mm": baseline_mm,
        "a_to_b_bearing_deg": a_to_b,
        "a_to_b_end": _nearest_cardinal(a_to_b)[1],
        "offset_bearing_deg": offset_bearing,
        "offset_cardinal": _nearest_cardinal(offset_bearing)[1],
        "offset_compass_8": _nearest_compass_8(offset_bearing),
        "true_direction": true_dir,
        "true_direction_bearing_deg": a_to_c,
        "true_direction_axis_error_deg": directed_diff_deg(a_to_c, true_dir_deg),
        "points_mm_en": {"A": list(a), "B": list(b), "C": list(c)},
        "wall_unit_en": list(u),
        "offset_unit_en": list(offset_vec),
        "side_misalignment_deg": side_misalignment,
        "side_perpendicular_enough": side_misalignment <= 45.0,
        "side_vec_en": list(side_vec),
        "offset_sensitivity_mm_per_deg": (baseline_mm * math.radians(1.0)
                                          / math.cos(math.radians(alpha_deg)) ** 2),
    }


def marking_steps(bearing_deg, plan):
    """Plain-language marking steps for one baseline length."""
    d = plan["baseline_mm"]
    axis_word = "north-south" if plan["axis"] == "north-south" else "east-west"
    return [
        f"Mark A on the floor against the wall (the wall runs at {bearing_deg:.2f} deg east of north).",
        f"Measure D = {d:.0f} mm along the wall from A toward the wall's {plan['a_to_b_end']} end "
        f"(bearing {plan['a_to_b_bearing_deg']:.1f} deg); mark B.",
        f"At B measure s = {plan['offset_mm']:.1f} mm perpendicular to the wall, toward "
        f"{plan['offset_compass_8']} (bearing {plan['offset_bearing_deg']:.1f} deg), "
        f"away from the wall onto the balcony floor; mark C.",
        f"Line A->C is the true {axis_word} line (points true {plan['true_direction']}, "
        f"bearing {plan['true_direction_bearing_deg']:.2f} deg). Run a string or tape along A->C.",
    ]


# --------------------------------------------------------------------------- #
# ASCII sketch
# --------------------------------------------------------------------------- #
def ascii_sketch(plan, cols=63, rows=19, title="schematic (N up, E right)"):
    """Small ASCII sketch of A-B (wall) and B-C (offset) in the local EN frame.

    Character cells are about twice as tall as wide, so the east scale is twice
    the north scale; the sketch is schematic, not to scale, and the printed
    millimetre scale lines below the grid carry the numbers.
    """
    a = plan["points_mm_en"]["A"]
    b = plan["points_mm_en"]["B"]
    c = plan["points_mm_en"]["C"]
    pts = [a, b, c]
    es = [p[0] for p in pts]
    ns = [p[1] for p in pts]
    w_e = max(max(es) - min(es), 1.0)
    h_n = max(max(ns) - min(ns), 1.0)
    sx = min((cols - 3) / w_e, 2.0 * (rows - 3) / h_n)
    sy = sx / 2.0
    pad_e = (cols - 1 - w_e * sx) / 2.0
    pad_n = (rows - 1 - h_n * sy) / 2.0

    def cell(p):
        col = int(round(pad_e + (p[0] - min(es)) * sx))
        row = (rows - 1) - int(round(pad_n + (p[1] - min(ns)) * sy))
        return max(0, min(rows - 1, row)), max(0, min(cols - 1, col))

    grid = [[" "] * cols for _ in range(rows)]

    def draw(p, q, ch):
        steps = max(2, int(4 * max(abs(q[0] - p[0]), abs(q[1] - p[1]))))
        for k in range(steps + 1):
            t = k / steps
            grid[cell((p[0] + t * (q[0] - p[0]), p[1] + t * (q[1] - p[1])))[0]]\
                [cell((p[0] + t * (q[0] - p[0]), p[1] + t * (q[1] - p[1])))[1]] = ch

    draw(a, b, "#")
    draw(b, c, ".")
    for name, p in (("A", a), ("B", b), ("C", c)):
        r, col = cell(p)
        grid[r][col] = name

    lines = [title,
             f"  A->B wall/railing {plan['baseline_mm']:.0f} mm (toward the {plan['a_to_b_end']} end); "
             f"B->C offset {plan['offset_mm']:.1f} mm toward {plan['offset_cardinal']}"]
    lines += ["  " + "".join(row).rstrip() for row in grid]
    lines += [f"  scale: 1 char ~ {1.0 / sx:.0f} mm east, {1.0 / sy:.0f} mm north; "
              f"A->C points true {plan['true_direction']}"]
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# Geometry JSON recording (explicit flag only; existing keys preserved)
# --------------------------------------------------------------------------- #
def record_wall_bearing(path, *, bearing_deg, uncertainty_deg, pair_count, source, update=False):
    """Merge the measured wall bearing into ``platform_geometry.json``.

    Existing keys are preserved; only a ``fields.wall_bearing`` entry is added
    (or, with ``update=True``, refreshed).  The base-geometry fields
    (``l_az_mm``/``l_alt_mm``) used by the plate-solve tool are never touched.
    """
    path = Path(path)
    data = {}
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise NorthLineError(f"{path}: unreadable platform geometry JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise NorthLineError(f"{path}: top-level JSON must be an object")
    fields = data.get("fields")
    if fields is not None and not isinstance(fields, dict):
        raise NorthLineError(f"{path}: 'fields' must be an object")
    fields = fields or {}
    if "wall_bearing" in fields and not update:
        raise NorthLineError(f"{path} already records a wall_bearing; pass --wall-bearing-update to refresh it")
    fields["wall_bearing"] = {
        "name": "balcony wall/railing bearing (undirected line, 0-180 deg east of true north)",
        "value": round(bearing_deg, 3),
        "unit": "deg",
        "uncertainty": round(uncertainty_deg, 3),
        "basis": "measured",
        "source": source,
        "pair_count": pair_count,
    }
    data["fields"] = fields
    data.setdefault("schema_version", 1)
    data.setdefault("tool", "north_line")
    data["updated_utc"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    data["wall_bearing_note"] = ("Measured from Google Maps satellite-view edge clicks; a coarse platform "
                                 "heading only -- plate-solve alignment refines it. Base-geometry fields "
                                 "(l_az_mm/l_alt_mm) are unchanged.")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return data


# --------------------------------------------------------------------------- #
# Assembly
# --------------------------------------------------------------------------- #
def build_results(*, points, balcony_side=None, parallel_confirmed=False, click_error_m=CLICK_ERROR_M_DEFAULT,
                  baselines_mm=(BASELINE_MM_DEFAULT,), offset_error_mm=OFFSET_ERROR_MM_DEFAULT,
                  parallel_assertion=None, coordinate_source=None, extra_assumptions=(),
                  generated_utc=None):
    """Assemble the full results dict (measured / computed / assumptions / warnings)."""
    if len(points) < 2:
        raise NorthLineError("need at least one coordinate pair (two 'lat,lon' points)")
    if len(points) % 2:
        raise NorthLineError("coordinate points must come in pairs; got an odd number")
    pairs = [measure_pair(i + 1, points[2 * i], points[2 * i + 1], click_error_m)
             for i in range(len(points) // 2)]
    combined = combine_pairs(pairs, click_error_m)
    bearing = combined["bearing_deg_east_of_north"]

    warnings = []
    if not parallel_confirmed:
        warnings.append("The wall/railing being parallel to the building edge is NOT confirmed by the user; "
                        "the whole construction assumes it and has not been verified here.")
    if combined["spread_deg"] > combined["combined_uncertainty_worst_case_deg"]:
        warnings.append(f"Pairs disagree by {combined['spread_deg']:.2f} deg, beyond the combined "
                        f"{combined['combined_uncertainty_worst_case_deg']:.2f} deg uncertainty; re-click the "
                        "edge ends before trusting the bearing.")
    if not combined["max_geodesic_agreement_ok"]:
        warnings.append(f"Planar bearing and independent geodesic differ by "
                        f"{combined['max_geodesic_agreement_deg']:.4f} deg (expected <= 0.01 deg).")

    plans = {}
    if balcony_side is not None:
        for d in baselines_mm:
            plan = direction_plan(bearing, balcony_side, d, offset_error_mm)
            plan["steps"] = marking_steps(bearing, plan)
            plan["marking_angle_error_deg"] = math.degrees(math.atan(offset_error_mm / d))
            plan["total_angle_error_deg"] = math.hypot(
                combined["combined_uncertainty_worst_case_deg"], plan["marking_angle_error_deg"])
            plan["offset_change_per_deg_mm"] = plan["offset_sensitivity_mm_per_deg"]
            plan["sketch"] = ascii_sketch(plan)
            plans[f"D={d:g}mm"] = plan
            if not plan["side_perpendicular_enough"]:
                warnings.append(
                    f"Balcony side {balcony_side} is {plan['side_misalignment_deg']:.0f} deg from perpendicular "
                    "to the wall; check that the stated side is right.")

    design_lat_delta = SITE_LAT_DEG - DESIGN_LAT_DEG
    assumptions = {
        "flat_earth_bearing": ("Metres-per-degree flat-earth approximation from the prompt; fine below about "
                               "1 km, and cross-checked against an independent geodesic."),
        "click_error_m": {"value": click_error_m, "unit": "m",
                          "basis": "assumed (prompt default for zoomed-in right-click)"},
        "balcony_side": {"value": balcony_side, "basis": "user assertion" if balcony_side else "not supplied"},
        "wall_parallel_to_edge": {
            "value": bool(parallel_confirmed),
            "basis": "user assertion" if parallel_confirmed else "NOT confirmed",
            "statement": parallel_assertion or
                         ("recorded as a user assertion that the balcony wall/railing is parallel to the "
                          "building edge; not measured here"),
        },
        "coordinate_source": coordinate_source or "user-supplied Google Maps satellite-view right-click coordinates",
        "map_imagery": ("Google satellite imagery can carry its own georeferencing/orthorectification offset and "
                        "building lean. A common offset applied to both clicks cancels in the bearing; a "
                        "rotation of the imagery would rotate the derived bearing directly and is not detectable "
                        "from the clicks alone."),
        "design_latitude": {
            "site_lat_deg": SITE_LAT_DEG,
            "design_lat_deg": DESIGN_LAT_DEG,
            "difference_deg": design_lat_delta,
            "difference_arcmin": design_lat_delta * 60.0,
            "statement": ("Assumption from the prompt: the platform was designed for latitude 45.27889 deg while "
                          "the site is about 45.394 deg, so the polar axis is about 0.115 deg (7 arcmin) low; "
                          "the base tilt absorbs this during drift/plate-solve alignment."),
            "basis": "assumption from the user's prompt, not measured here",
        },
        "uncertainty_convention_note": (
            "Two click-error conventions are reported: the prompt's stated worst case "
            "atan(sqrt(2)*e/L), and atan(e/L), which is the convention behind the prompt's quoted "
            "+/-4 deg (6.6 m) and +/-1.8 deg (16.0 m) regression figures."),
    }
    for note in extra_assumptions:
        assumptions.setdefault("extra", []).append(note)

    return {
        "tool": "tracking_northline",
        "schema_version": 1,
        "generated_utc": generated_utc or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
        "inputs": {
            "points_lat_lon": [list(p) for p in points],
            "point_tokens": [f"{lat:.10f},{lon:.10f}" for lat, lon in points],
            "click_error_m": click_error_m,
            "balcony_side": balcony_side,
            "parallel_confirmed": bool(parallel_confirmed),
            "baselines_mm": list(baselines_mm),
            "offset_error_mm": offset_error_mm,
        },
        "measured": {
            "pairs": pairs,
            "click_error_m": click_error_m,
        },
        "computed": {
            "bearing": combined,
            "direction": plans,
            "recommended_bearing_deg_east_of_north": bearing,
            "recommended_offset_mm": {k: v["offset_mm"] for k, v in plans.items()},
            "reminders": [
                "Tape the platform's foot positions on the floor once the heading is set, so it can be "
                "returned to the same place.",
                "This line gives a coarse heading (about 1-2 deg); drift or two-frame plate-solve alignment "
                "(platesolve_alignment.py) refines what is left.",
                "A measuring error of about 3 mm in the offset over a 1000 mm baseline is about 0.2 deg; the "
                "map bearing error usually dominates.",
            ],
        },
        "assumptions": assumptions,
        "warnings": warnings,
    }


def render_markdown(results):
    """Human-readable report: bearing table, steps, sketch, error budget."""
    comp = results["computed"]
    combined = comp["bearing"]
    lines = ["# True-north floor line from the building-edge bearing", "",
             f"Generated: {results['generated_utc']}", "",
             "## Bearing (measured from the map clicks, combined)",
             "",
             f"- Edge bearing: **{combined['bearing_deg_east_of_north']:.2f} deg east of true north** "
             f"(undirected line, 0-180 deg)",
             f"- Pairs: {combined['pair_count']}  |  weighting: {combined['weighting']}",
             f"- Pair bearings: {', '.join(f'{b:.3f}' for b in combined['pair_bearings_deg'])} deg  |  "
             f"lengths: {', '.join(f'{l:.2f}' for l in combined['pair_lengths_m'])} m",
             f"- Spread between pairs: {combined['spread_deg']:.3f} deg; "
             f"agreement within uncertainty: {combined['pairs_agree_within_uncertainty']}",
             f"- Combined uncertainty (worst case atan(sqrt2*e/L)): "
             f"{combined['combined_uncertainty_worst_case_deg']:.2f} deg; "
             f"(atan(e/L) convention: {combined['combined_uncertainty_single_click_deg']:.2f} deg)",
             f"- Geodesic cross-check: max planar-vs-geodesic difference "
             f"{combined['max_geodesic_agreement_deg']:.4f} deg "
             f"({'OK <= 0.01 deg' if combined['max_geodesic_agreement_ok'] else 'OUT OF TOLERANCE'})",
             ""]
    lines += ["| pair | p1 (lat, lon) | p2 (lat, lon) | dN (m) | dE (m) | L (m) | theta (deg E of N) | "
              "unc worst (deg) | unc e/L (deg) | geodesic (deg) |",
              "|---:|---|---|---:|---:|---:|---:|---:|---:|---:|"]
    for p in results["measured"]["pairs"]:
        lines.append(
            f"| {p['index']} | {p['p1'][0]:.7f}, {p['p1'][1]:.7f} | {p['p2'][0]:.7f}, {p['p2'][1]:.7f} | "
            f"{p['delta_north_m']:.3f} | {p['delta_east_m']:.3f} | {p['length_m']:.3f} | "
            f"{p['bearing_deg_east_of_north']:.3f} | {p['uncertainty_worst_case_deg']:.2f} | "
            f"{p['uncertainty_single_click_deg']:.2f} | {p['geodesic']['azimuth_deg_east_of_north']:.4f} |")
    lines.append("")
    if combined["angle_from_east_west_deg"] is not None:
        lines.append(f"Closer to east-west: the wall is {combined['angle_from_east_west_deg']:.2f} deg from true "
                     "east-west.")
        lines.append("")

    if comp["direction"]:
        for key, plan in comp["direction"].items():
            lines += [f"## Floor marking ({key})", "",
                      f"- Wall vs true axis: alpha = {plan['alpha_deg']:.3f} deg "
                      f"(axis {plan['axis']}), offset s = D*tan(alpha) = **{plan['offset_mm']:.1f} mm**",
                      f"- A->B toward the wall's {plan['a_to_b_end']} end (bearing "
                      f"{plan['a_to_b_bearing_deg']:.1f} deg); B->C offset toward "
                      f"{plan['offset_compass_8']} (bearing {plan['offset_bearing_deg']:.1f} deg), away from "
                      "the wall onto the balcony",
                      f"- **A->C points true {plan['true_direction']}** (bearing "
                      f"{plan['true_direction_bearing_deg']:.2f} deg; axis error "
                      f"{plan['true_direction_axis_error_deg']:.3f} deg)", ""]
            lines += ["Steps:", ""]
            lines += [f"{i}. {s}" for i, s in enumerate(plan["steps"], 1)]
            lines += ["", "```", plan["sketch"], "```", ""]
            lines += ["Error budget:", "",
                      f"- map bearing uncertainty: {combined['combined_uncertainty_worst_case_deg']:.2f} deg "
                      f"(atan(e/L) convention: {combined['combined_uncertainty_single_click_deg']:.2f} deg)",
                      f"- offset measuring error {results['inputs']['offset_error_mm']:.0f} mm over "
                      f"{plan['baseline_mm']:.0f} mm: {plan['marking_angle_error_deg']:.2f} deg",
                      f"- combined (RSS): {plan['total_angle_error_deg']:.2f} deg",
                      f"- offset sensitivity: {plan['offset_change_per_deg_mm']:.3f} mm per deg of bearing error",
                      ""]

    lines += ["## Assumptions (not measured here)", ""]
    dl = results["assumptions"]["design_latitude"]
    lines += [f"- **Design latitude**: site {dl['site_lat_deg']} deg vs platform design {dl['design_lat_deg']} deg "
              f"-> polar axis about {dl['difference_deg']:.3f} deg ({dl['difference_arcmin']:.1f} arcmin) low, "
              "absorbed by the base tilt during alignment. Basis: "
              f"{dl['basis']}.",
              f"- **Wall parallel to edge**: {results['assumptions']['wall_parallel_to_edge']['statement']}",
              f"- **Map imagery**: {results['assumptions']['map_imagery']}",
              f"- **Coordinate source**: {results['assumptions']['coordinate_source']}",
              f"- **Uncertainty convention**: {results['assumptions']['uncertainty_convention_note']}",
              ""]
    if results["warnings"]:
        lines += ["## Warnings", ""] + [f"- {w}" for w in results["warnings"]] + [""]
    lines += ["## Reminders", ""] + [f"- {r}" for r in comp["reminders"]] + [""]
    return "\n".join(lines)


def write_outputs(output_dir, results):
    """Write results.json and report.md into a new output directory (no overwrite)."""
    output_dir = Path(output_dir)
    if output_dir.exists() and any(output_dir.iterdir()):
        raise NorthLineError(f"{output_dir} already exists and is not empty; choose a new directory")
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "results.json").write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    (output_dir / "report.md").write_text(render_markdown(results), encoding="utf-8")
    return {"results_json": str(output_dir / "results.json"), "report_md": str(output_dir / "report.md")}
