"""Optional, explicitly selected platform design calculations, never calibration.

An arbitrary platform ``design`` label and its provenance-only ``parameters`` do
not select these models.  Only ``platform.model.kind`` does.  Quantities use the
same value/unit/basis/source/uncertainty schema as platform_context.  These point
predictions neither certify a build nor supply a controller or alignment change.

Supported model envelopes have kind/source/basis and optional parameters,
conventions, assumptions.  Omitted prerequisites produce an unavailable result;
malformed supplied quantities or conventions raise ValueError.  Metric lengths
(m, cm, mm, um), angles (rad, deg, degree), and effective levers (metric length/rad)
are converted explicitly.  No implicit unit, angle, no-slip, or radius is used.

Vogel's latitude projection compresses the circle's vertical coordinate by
cos(latitude), then the sector yaw stretches its horizontal coordinate by
sec(yaw).  Profile X is horizontal *within the yawed segment plane*, not an
image/compass axis; Z is up.  Positive yaw is counterclockwise viewed from above,
from the unyawed east-west segment.  The parameter phi is the *template circle
parameter*, zero at its bottom and positive toward profile X; it is not a
measured table travel angle.  Static template arc length does not determine the
driven contact's rolling lever.
"""
from __future__ import annotations

from bisect import bisect_left
import copy
import math

from platform_context import _object, _quantity, _nonempty


SIDEREAL_DAY_S = 86164.0905
MEAN_SOLAR_DAY_S = 86400.0
VOGEL_PLANNING_URL = "https://www.reinervogel.net/Plattform/Planung_e.html"
VOGEL_VNS_URL = "https://www.reinervogel.net/Plattform/plattform_VNS_e.html"
VOGEL_DRIVE_URL = "https://www.reinervogel.net/Plattform/plattform_drive_e.html"
_LENGTH_UNITS = {"m": 1.0, "cm": 0.01, "mm": 0.001, "um": 0.000001}
_ANGLE_UNITS = {"rad": 1.0, "deg": math.pi / 180.0, "degree": math.pi / 180.0}
_LEVER_UNITS = {unit + "/rad": scale for unit, scale in _LENGTH_UNITS.items()}
_MODEL_FIELDS = ("kind", "source", "basis", "parameters", "conventions", "assumptions")
_PARAMETERS = {
    "circular_segment": ("polar_axis_radius", "roller_radius"),
    "measured_effective_lever": ("samples", "roller_radius", "query_positions"),
    "vogel_vns": ("polar_axis_radius", "latitude", "sector_yaw", "profile_angles", "roller_radius"),
}
_CONVENTIONS = {
    "circular_segment": {"contact": ("tangent_to_polar_circle",)},
    "measured_effective_lever": {
        "position": ("polar_rotation", "marked_travel_coordinate"),
        "lever": ("drive_distance_per_polar_radian",),
    },
    "vogel_vns": {
        "latitude": ("north_positive",),
        "sector_yaw": ("vertical_axis_rotation_from_east_west",),
        "profile_angle": ("zero_at_bottom_positive_x",),
        "profile_axes": ("x_horizontal_z_up",),
    },
}
_LIMITATIONS = [
    "Conditional point predictions, not verified as-built geometry or measured tracking performance.",
    "No load, finite-width contact, traction, slip, flexure, backlash, or safe-travel certification.",
    "No controller setting, motor rotation sign, compass direction, tilt, or fabrication change is inferred.",
    "Roller radius, polar-axis radius, profile curvature radius, and effective rolling lever are distinct quantities.",
    "Dimensional uncertainties are preserved but no confidence bounds are fabricated without their joint error model.",
    "The separate P1 ideal contact model is not an exact Vogel reproduction or supported as-built certification; its radius is never merged with another revision.",
]


def _converted(quantity, scales, where, *, positive=False):
    quantity = _quantity(quantity, where)
    unit = quantity["unit"]
    if unit not in scales:
        raise ValueError(f"{where}: unsupported unit {unit!r}; expected one of {tuple(scales)}")
    try:
        converted = float(quantity["value"]) * scales[unit]
        uncertainty = float(quantity.get("uncertainty", 0.0)) * scales[unit]
    except (OverflowError, ValueError):
        raise ValueError(f"{where}: numeric value cannot be represented in the model unit") from None
    if not math.isfinite(converted) or not math.isfinite(uncertainty):
        raise ValueError(f"{where}: converted quantity must be finite")
    if positive and converted <= 0:
        raise ValueError(f"{where}: quantity must be positive in the model unit")
    return quantity, converted


def _position(quantity, where):
    quantity = _quantity(quantity, where)
    unit = quantity["unit"]
    if unit in _ANGLE_UNITS:
        _, value = _converted(quantity, _ANGLE_UNITS, where)
        return quantity, value, "rad"
    _, value = _converted(quantity, _LENGTH_UNITS, where)
    return quantity, value, "m"


def _unknown_json(value, where):
    """Preserve unsupported model data without letting non-JSON numerics escape."""
    if isinstance(value, dict):
        _object(value, where)
        if "value" in value:
            return _quantity(value, where)
        return {key: _unknown_json(item, f"{where}.{key}") for key, item in value.items()}
    if isinstance(value, list):
        return [_unknown_json(item, f"{where}[{index}]") for index, item in enumerate(value)]
    if value is None or isinstance(value, (str, bool)) or type(value) is int:
        return value
    if type(value) is float and math.isfinite(value):
        return value
    raise ValueError(f"{where}: expected finite JSON data")


def validate_model(model, where="platform.model"):
    """Validate an optional explicit model; return independent provenance data.

    A partial supported model is legal: analyse_mechanics names its missing
    prerequisites.  Unknown kinds remain legal metadata but are not executed.
    Effective-lever samples are strictly increasing *physical* coordinates with
    one dimensional basis; compatible mixed metric/angle units are converted,
    while mixing position dimensions or substituting a length for length/radian
    is rejected.  The caller's original values/units are retained unchanged.
    """
    _object(model, where, _MODEL_FIELDS)
    for key in ("kind", "source"):
        if not _nonempty(model.get(key)):
            raise ValueError(f"{where}: {key} must be a nonempty string")
    if model.get("basis") not in ("measured", "design", "reported"):
        raise ValueError(f"{where}: basis must be measured, design, or reported")
    kind = model["kind"]
    parameters = model.get("parameters", {})
    _object(parameters, f"{where}.parameters", _PARAMETERS.get(kind))
    conventions = model.get("conventions", {})
    _object(conventions, f"{where}.conventions", _CONVENTIONS.get(kind))
    for key, value in conventions.items():
        if not _nonempty(value):
            raise ValueError(f"{where}.conventions.{key}: expected an explicit convention string")
        if kind in _CONVENTIONS and value not in _CONVENTIONS[kind][key]:
            raise ValueError(f"{where}.conventions.{key}: unsupported convention {value!r}")
    assumptions = model.get("assumptions", {})
    _object(assumptions, f"{where}.assumptions", ("no_slip", "rigid_contact"))
    for key, value in assumptions.items():
        if type(value) is not bool:
            raise ValueError(f"{where}.assumptions.{key}: expected a boolean assertion")
    if kind not in _PARAMETERS:
        validated = copy.deepcopy(model)
        if "parameters" in model:
            validated["parameters"] = _unknown_json(parameters, f"{where}.parameters")
        return validated
    for key in ("polar_axis_radius", "roller_radius"):
        if key in parameters:
            _converted(parameters[key], _LENGTH_UNITS, f"{where}.parameters.{key}", positive=True)
    if kind == "vogel_vns":
        for key in ("latitude", "sector_yaw"):
            if key in parameters:
                _, angle = _converted(parameters[key], _ANGLE_UNITS, f"{where}.parameters.{key}")
                if key == "latitude" and abs(angle) > math.pi / 2:
                    raise ValueError(f"{where}.parameters.latitude: must lie between -90 and +90 degrees")
                if key == "sector_yaw" and abs(angle) >= math.pi / 2:
                    raise ValueError(f"{where}.parameters.sector_yaw: magnitude must be below 90 degrees")
        if "profile_angles" in parameters:
            if not isinstance(parameters["profile_angles"], list):
                raise ValueError(f"{where}.parameters.profile_angles: expected a list")
            for index, quantity in enumerate(parameters["profile_angles"]):
                _, angle = _converted(quantity, _ANGLE_UNITS, f"{where}.parameters.profile_angles[{index}]")
                if abs(angle) > math.pi / 2:
                    raise ValueError(f"{where}.parameters.profile_angles[{index}]: supported template is the lower half-circle (-90 to +90 degrees)")
    if kind == "measured_effective_lever":
        position_unit = None
        previous = None
        if "samples" in parameters:
            if not isinstance(parameters["samples"], list):
                raise ValueError(f"{where}.parameters.samples: expected a list")
            for index, sample in enumerate(parameters["samples"]):
                sample_where = f"{where}.parameters.samples[{index}]"
                _object(sample, sample_where, ("position", "effective_lever"))
                _, position, unit = _position(sample.get("position"), f"{sample_where}.position")
                _converted(sample.get("effective_lever"), _LEVER_UNITS, f"{sample_where}.effective_lever", positive=True)
                if position_unit is not None and unit != position_unit:
                    raise ValueError(f"{sample_where}.position: mixed position dimensions are unsupported")
                if previous is not None and position <= previous:
                    raise ValueError(f"{sample_where}.position: sample positions must be strictly increasing after unit conversion")
                if previous is not None and not math.isfinite(position - previous):
                    raise ValueError(f"{sample_where}.position: adjacent position span must be representable and finite")
                previous, position_unit = position, unit
        if "query_positions" in parameters:
            if not isinstance(parameters["query_positions"], list):
                raise ValueError(f"{where}.parameters.query_positions: expected a list")
            for index, quantity in enumerate(parameters["query_positions"]):
                _, _, unit = _position(quantity, f"{where}.parameters.query_positions[{index}]")
                if position_unit is not None and unit != position_unit:
                    raise ValueError(f"{where}.parameters.query_positions[{index}]: mixed position dimensions are unsupported")
                position_unit = unit
        if position_unit is not None and "position" in conventions:
            expected = "rad" if conventions["position"] == "polar_rotation" else "m"
            if position_unit != expected:
                raise ValueError(f"{where}: position units do not match the declared physical position convention")
    return copy.deepcopy(model)


def _reference_rotation():
    return {
        "status": "available",
        "reason": "Theoretical uniform rotation anchors, not measured platform or sky-image velocities.",
        "prerequisites": ["A rotation period expressed in SI seconds; no target or camera assumptions."],
        "sidereal_day_s": SIDEREAL_DAY_S,
        "sidereal_angular_speed_rad_s": 2 * math.pi / SIDEREAL_DAY_S,
        "sidereal_angular_speed_arcsec_s": 360 * 3600 / SIDEREAL_DAY_S,
        "mean_solar_day_s": MEAN_SOLAR_DAY_S,
        "mean_solar_angular_speed_rad_s": 2 * math.pi / MEAN_SOLAR_DAY_S,
        "sidereal_over_mean_solar_speed": MEAN_SOLAR_DAY_S / SIDEREAL_DAY_S,
        "source": "Conventional sidereal-day anchor 86164.0905 SI seconds; mean solar day 86400 SI seconds for comparison only.",
        "limitations": [
            "Sidereal rate is rotation about the polar axis, not image-plane motion.",
            "Declination and plate scale are not assumed; no extra projection is applied to directly measured image vectors.",
            "This fixed conventional sidereal period is not a high-precision Earth-orientation ephemeris.",
        ],
    }


def _base(model):
    return {
        "kind": model.get("kind") if model else None,
        "source": model.get("source") if model else None,
        "basis": model.get("basis") if model else None,
        "input_model": copy.deepcopy(model),
        "prerequisites": [],
        "applicability": "Only the explicitly declared design/evidence and contact assumptions; independent of empirical image-motion estimation.",
        "limitations": list(_LIMITATIONS),
    }


def _unavailable(result, reason, missing=()):
    result.update(status="unavailable", reason=reason, missing_prerequisites=list(missing))
    return result


def _missing(model, parameters, conventions, *, contact=False):
    missing = [f"parameters.{key}" for key in parameters if key not in model.get("parameters", {})]
    missing.extend(f"conventions.{key}" for key in conventions if key not in model.get("conventions", {}))
    if contact:
        missing.extend(f"assumptions.{key}=true" for key in ("no_slip", "rigid_contact")
                       if model.get("assumptions", {}).get(key) is not True)
    return missing


def _metric(parameters, key, units):
    return _converted(parameters[key], units, f"model.parameters.{key}")[1]


def _rates(lever_m_per_rad, roller_radius_m):
    """Unsigned no-slip speeds: r*omega_roller = L(q)*omega_polar."""
    ratio = lever_m_per_rad / roller_radius_m
    sidereal_omega = 2 * math.pi / SIDEREAL_DAY_S
    result = {
        "status": "available",
        "reason": "Conditional no-slip rigid-contact speeds for one sidereal polar-axis turn.",
        "prerequisites": ["Positive effective lever and roller radius; no-slip and rigid contact explicitly asserted."],
        "effective_lever_m_per_rad": lever_m_per_rad,
        "roller_radius_m": roller_radius_m,
        "roller_turns_per_polar_turn": ratio,
        "target_polar_angular_speed_rad_s": sidereal_omega,
        "required_drive_surface_speed_m_s": lever_m_per_rad * sidereal_omega,
        "required_roller_angular_speed_rad_s": ratio * sidereal_omega,
        "required_roller_rpm": ratio * (60 / SIDEREAL_DAY_S),
        "mean_solar_comparison_roller_angular_speed_rad_s": ratio * (2 * math.pi / MEAN_SOLAR_DAY_S),
        "equation": "r_roller * abs(omega_roller) = L(q) * abs(omega_polar); omega_polar_sidereal = 2*pi/86164.0905",
        "limitations": ["Unsigned magnitudes only; no drive sign, gear ratio, controller mapping, or safety certification."],
    }
    numeric = [value for value in result.values() if type(value) is float]
    if not all(math.isfinite(value) and value > 0 for value in numeric):
        return {"status": "unavailable", "reason": "Converted radii/rates exceed representable positive finite arithmetic.",
                "prerequisites": result["prerequisites"], "limitations": result["limitations"]}
    return result


def _circular(model):
    result = _base(model)
    result["prerequisites"] = [
        "Explicit positive polar-axis circular-sector radius and drive roller radius with units and provenance.",
        "Drive tangent lies in the circular segment's plane perpendicular to the polar axis (tangent_to_polar_circle).",
        "Rigid contact and no slip explicitly asserted; no gearing or motor mapping assumed.",
    ]
    missing = _missing(model, ("polar_axis_radius", "roller_radius"), ("contact",), contact=True)
    if missing:
        return _unavailable(result, "Circular no-slip speed calculation lacks explicit prerequisites.", missing)
    parameters = model["parameters"]
    radius = _metric(parameters, "polar_axis_radius", _LENGTH_UNITS)
    roller_radius = _metric(parameters, "roller_radius", _LENGTH_UNITS)
    result.update(polar_axis_radius_m=radius, roller_radius_m=roller_radius,
                  effective_lever_m_per_rad=radius, profile_curvature_radius_m=radius,
                  equation="L=R_polar_circle; abs(ds_drive)=R_polar_circle*abs(dtheta_polar); r_roller*abs(dtheta_roller)=abs(ds_drive)",
                  kinematics=_rates(radius, roller_radius))
    if result["kinematics"]["status"] != "available":
        return _unavailable(result, result["kinematics"]["reason"])
    result.update(status="available", reason="Explicit circular tangent geometry gives a constant conditional effective lever; no travel limits inferred.")
    return result


def _measured(model):
    result = _base(model)
    result["prerequisites"] = [
        "At least two measured physical positions and measured local effective-lever magnitudes L(q)=abs(ds_drive/dtheta_polar).",
        "Explicit polar_rotation or marked_travel_coordinate and drive_distance_per_polar_radian conventions.",
        "Positive measured roller radius, rigid contact and no slip explicitly asserted.",
        "Queries lie within the observed position range; elapsed time is not a physical travel coordinate.",
    ]
    missing = _missing(model, ("samples", "roller_radius"), ("position", "lever"), contact=True)
    parameters = model.get("parameters", {})
    samples = parameters.get("samples", [])
    if len(samples) < 2:
        missing.append("at least two measured effective-lever samples")
    if model["basis"] != "measured":
        missing.append("model.basis=measured")
    if "roller_radius" in parameters and parameters["roller_radius"]["basis"] != "measured":
        missing.append("roller_radius.basis=measured")
    for index, sample in enumerate(samples):
        for key in ("position", "effective_lever"):
            if sample[key]["basis"] != "measured":
                missing.append(f"samples[{index}].{key}.basis=measured")
    if missing:
        return _unavailable(result, "Measured effective-lever interpretation lacks required geometry/contact evidence.", missing)
    positions, levers = [], []
    position_unit = None
    for index, sample in enumerate(samples):
        _, position, position_unit = _position(sample["position"], f"model.samples[{index}].position")
        positions.append(position)
        levers.append(_converted(sample["effective_lever"], _LEVER_UNITS, f"model.samples[{index}].effective_lever")[1])
    roller_radius = _metric(parameters, "roller_radius", _LENGTH_UNITS)
    queries = parameters.get("query_positions", [sample["position"] for sample in samples])
    predictions = []
    for index, query in enumerate(queries):
        _, position, _ = _position(query, f"model.query_positions[{index}]")
        row = {"query_index": index, "input_position": dict(query), "position": position,
               "position_unit": position_unit, "prerequisites": ["Query within measured position range."],
               "limitations": ["Piecewise-linear local interpolation; no extrapolation or unobserved travel guarantee."]}
        if not positions[0] <= position <= positions[-1]:
            row.update(status="unavailable", reason="Query lies outside the measured travel range; extrapolation is withheld.")
        else:
            upper = bisect_left(positions, position)
            if upper < len(positions) and positions[upper] == position:
                lever, refs, fraction = levers[upper], [upper], 0.0
            else:
                lower = upper - 1
                fraction = (position - positions[lower]) / (positions[upper] - positions[lower])
                lever = (1 - fraction) * levers[lower] + fraction * levers[upper]
                refs = [lower, upper]
            rates = _rates(lever, roller_radius)
            row.update(status=rates["status"], reason=rates["reason"],
                       effective_lever_m_per_rad=lever, sample_indices=refs,
                       interpolation_fraction=fraction, kinematics=rates)
        predictions.append(row)
    available = sum(row["status"] == "available" for row in predictions)
    result.update(
        status="available" if available else "unavailable",
        reason="Conditional no-slip roller relation at observed/interpolated physical positions." if available else "No query has available in-range conditional kinematics.",
        equation="L(q)=abs(ds_drive/dtheta_polar); r_roller*abs(omega_roller)=L(q)*abs(omega_polar)",
        interpolation="piecewise_linear_within_observed_range_only",
        position_convention=model["conventions"]["position"], position_unit=position_unit,
        observed_range=[positions[0], positions[-1]], roller_radius_m=roller_radius,
        observed_samples=[{"sample_index": index, "position": position, "position_unit": position_unit,
                           "effective_lever_m_per_rad": levers[index]}
                          for index, position in enumerate(positions)],
        predictions=predictions, requested_positions=len(queries), available_positions=available,
        coverage="complete" if available == len(queries) and queries else "partial" if available else "unavailable",
    )
    result["limitations"].append("Measured lever samples constrain only their declared positions/revision/load; linear interpolation and no-slip predictions are not independent measurements of actual tracking.")
    return result


def _vogel(model):
    result = _base(model)
    result["prerequisites"] = [
        "Explicit circular precursor polar-axis radius, geographic latitude, sector yaw, and template-circle profile angles.",
        "North-positive latitude, vertical-axis yaw from the unyawed east-west segment, X-horizontal/Z-up profile axes.",
        "Profile parameter phi=0 at the lower circle midpoint; positive phi increases X, on the lower half-circle.",
    ]
    missing = _missing(model, ("polar_axis_radius", "latitude", "sector_yaw", "profile_angles"),
                       ("latitude", "sector_yaw", "profile_angle", "profile_axes"))
    parameters = model.get("parameters", {})
    if "profile_angles" in parameters and not parameters["profile_angles"]:
        missing.append("at least one explicit profile angle")
    if missing:
        return _unavailable(result, "Vogel template projection lacks explicit geometry/angle conventions.", missing)
    radius = _metric(parameters, "polar_axis_radius", _LENGTH_UNITS)
    latitude = _metric(parameters, "latitude", _ANGLE_UNITS)
    yaw = _metric(parameters, "sector_yaw", _ANGLE_UNITS)
    if latitude < 0 or latitude >= math.pi / 2:
        return _unavailable(result, "Implemented vertical-north template requires a nonnegative latitude below 90 degrees; southern/polar contact geometry is not assumed.",
                            ["applicable vertical-north projection geometry"])
    a, b = radius / math.cos(yaw), radius * math.cos(latitude)
    if not all(math.isfinite(value) and value > 0 for value in (a, b)):
        return _unavailable(result, "Projected semiaxes cannot be represented as positive finite lengths.")
    curve = []
    for index, quantity in enumerate(parameters["profile_angles"]):
        phi = _converted(quantity, _ANGLE_UNITS, f"model.profile_angles[{index}]")[1]
        sine, cosine = math.sin(phi), math.cos(phi)
        tangent_x, tangent_z = a * cosine, b * sine
        arc_derivative = math.hypot(tangent_x, tangent_z)
        # factored form avoids cubing a dimensional length or multiplying a*b.
        curvature_radius = arc_derivative * (arc_derivative / a) * (arc_derivative / b)
        row = {"profile_index": index, "profile_angle_rad": phi,
               "x_m": a * sine, "z_m": -b * cosine,
               "height_above_profile_bottom_m": b * (1 - cosine),
               "tangent_x_m_per_rad": tangent_x, "tangent_z_m_per_rad": tangent_z,
               "profile_arc_derivative_m_per_rad": arc_derivative,
               "profile_curvature_radius_m": curvature_radius}
        if not all(math.isfinite(value) for value in row.values()):
            return _unavailable(result, "Requested template curve exceeds representable finite arithmetic.")
        curve.append(row)
    result.update(
        status="available", reason="Explicit Vogel circle projection and yaw stretch yield a conditional design template, not contact kinematics.",
        source_references=[VOGEL_PLANNING_URL, VOGEL_VNS_URL, VOGEL_DRIVE_URL],
        equations={"profile": "x=R*sin(phi)/cos(beta); z=-R*cos(alpha)*cos(phi)",
                   "ellipse": "(x/a)^2+(z/b)^2=1; a=R/cos(beta); b=R*cos(alpha)",
                   "profile_tangent": "dx/dphi=a*cos(phi); dz/dphi=b*sin(phi)",
                   "curvature_radius": "rho=(a^2*cos(phi)^2+b^2*sin(phi)^2)^(3/2)/(a*b)"},
        polar_axis_radius_m=radius, latitude_rad=latitude, sector_yaw_rad=yaw,
        projection_vertical_factor=math.cos(latitude), yaw_horizontal_stretch=1 / math.cos(yaw),
        profile_horizontal_semiaxis_m=a, profile_vertical_semiaxis_m=b, curve=curve,
        kinematics={"status": "unavailable",
                    "reason": "A projected static template alone does not specify the moving contact's ds_drive/dtheta_polar; profile arc derivative is not an effective rolling lever.",
                    "prerequisites": ["Measured effective lever versus physical travel position, or independently specified complete moving-contact geometry including pivot/contact/roller axes."],
                    "limitations": ["Even asserted no-slip and a roller radius do not identify VNS contact kinematics."]},
    )
    if "roller_radius" in parameters:
        result["roller_radius_m"] = _metric(parameters, "roller_radius", _LENGTH_UNITS)
    result["limitations"].extend([
        "The template-circle parameter is not automatically platform rotation or elapsed travel; splitting, mounting, contact station, finite segment width and clearance are not supplied by this curve.",
        "Opposite signed sector yaws have the same stretch magnitude; mirrored placement and actual drive direction require separate mounting evidence.",
        "Vogel notes position-dependent drive speed; the reference design's quoted deviation is not an as-built or full-travel performance bound.",
    ])
    return result


def analyse_mechanics(platforms):
    """Return explicit conditional mechanics keyed by supplied platform ID.

    ``platforms`` has the validate_platforms schema.  The optional model is
    validated here as well so direct callers cannot bypass unit/convention checks.
    Unknown kind or absent geometry never prevents independent empirical motion
    analysis and never triggers a VNS/P1/radius guess.
    """
    _object(platforms, "platforms")
    results = {}
    implementations = {"circular_segment": _circular, "measured_effective_lever": _measured,
                       "vogel_vns": _vogel}
    for platform_id, platform in platforms.items():
        _object(platform, f"platforms.{platform_id}")
        model = platform.get("model")
        if "model" not in platform:
            result = _base(None)
            result.update(status="not_requested", reason="No explicit platform.model supplied; free-text design and provenance parameters are not interpreted.")
        else:
            model = validate_model(model, f"platforms.{platform_id}.model")
            implementation = implementations.get(model["kind"])
            if implementation is None:
                result = _unavailable(_base(model), f"No implemented conditional mechanics for declared model kind {model['kind']!r}; no design-label or arbitrary-parameter inference is used.",
                                      ["an explicitly supported design model with its own geometric prerequisites"])
            else:
                result = implementation(model)
        results[platform_id] = result
    statuses = [result["status"] for result in results.values()]
    status = "available" if "available" in statuses else "unavailable" if "unavailable" in statuses else "not_requested"
    return {
        "status": status,
        "reason": "Only explicitly declared conditional models are interpreted; empirical image motion remains independent.",
        "prerequisites": ["Explicit model selection, dimensional provenance, angle/contact conventions, and model-specific evidence."],
        "applicability": "Optional design/reference calculations only; not calibration or an actuator.",
        "limitations": list(_LIMITATIONS),
        "reference_rotation": _reference_rotation(),
        "platforms": results,
    }
