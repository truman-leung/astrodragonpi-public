"""Pure provenance validation for arbitrary platform designs and operating snapshots.

Dimensions retain their supplied names, values and units. They do not identify an
effective drive radius, certify as-built geometry, or imply controller readback.
No mechanical or controller defaults are supplied by this module.
"""
from __future__ import annotations

import math
import re


_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")
_QUANTITY_KEYS = ("value", "unit", "basis", "source", "uncertainty")


def _nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def _finite_number(value):
    # Every Python integer is finite; math.isfinite would overflow on large ints.
    return type(value) is int or (type(value) is float and math.isfinite(value))


def _object(value, where, allowed=None):
    if not isinstance(value, dict):
        raise ValueError(f"{where}: expected an object")
    if not all(_nonempty(key) for key in value):
        raise ValueError(f"{where}: keys must be nonempty strings")
    if allowed is not None:
        unknown = set(value) - set(allowed)
        if unknown:
            raise ValueError(f"{where}: unknown keys {sorted(unknown)}")


def _quantity(value, where, *, named=False):
    keys = _QUANTITY_KEYS + (("name",) if named else ())
    _object(value, where, keys)
    if named and not _nonempty(value.get("name")):
        raise ValueError(f"{where}: name must be a nonempty string")
    if not _finite_number(value.get("value")):
        raise ValueError(f"{where}: value must be a finite number, not bool")
    if not _nonempty(value.get("unit")):
        raise ValueError(f"{where}: unit must be an explicit nonempty string")
    if value.get("basis") not in ("measured", "design", "reported"):
        raise ValueError(f"{where}: basis must be measured, design, or reported")
    if not _nonempty(value.get("source")):
        raise ValueError(f"{where}: source must be a nonempty string")
    if "uncertainty" in value:
        uncertainty = value["uncertainty"]
        if not _finite_number(uncertainty) or uncertainty < 0:
            raise ValueError(f"{where}: uncertainty must be finite and nonnegative in the supplied unit")
    return dict(value)


def validate_platforms(platforms):
    """Return an independent validated JSON object mapping platform IDs to definitions.

    An empty object means that no mechanical context is known or assumed. Each
    definition requires free-text design and source strings; parameters, notes and
    an explicit model are optional. A provenance-only parameter requires name,
    value, unit, basis and source, with optional same-unit uncertainty. Neither
    its unit nor quantity name selects a mechanical model. Only the optional
    model object is dimensionally interpreted by tracking_mechanics; an unknown
    model kind remains metadata and returns unavailable, never a VNS guess.
    Invalid metadata raises ValueError; the input is never mutated.
    """
    _object(platforms, "platforms")
    result = {}
    for platform_id, definition in platforms.items():
        if _ID.fullmatch(platform_id) is None:
            raise ValueError(f"Platform id must be filename-safe: {platform_id!r}")
        where = f"platforms.{platform_id}"
        _object(definition, where, ("design", "source", "parameters", "notes", "model"))
        for key in ("design", "source"):
            if not _nonempty(definition.get(key)):
                raise ValueError(f"{where}: {key} must be a nonempty string")
        if "notes" in definition and not isinstance(definition["notes"], str):
            raise ValueError(f"{where}: notes must be a string")
        validated = dict(definition)
        if "parameters" in definition:
            parameters = definition["parameters"]
            if not isinstance(parameters, list):
                raise ValueError(f"{where}: parameters must be a list")
            names = set()
            validated_parameters = []
            for index, parameter in enumerate(parameters):
                parameter = _quantity(parameter, f"{where}.parameters[{index}]", named=True)
                if parameter["name"] in names:
                    raise ValueError(f"{where}: duplicate parameter name {parameter['name']!r}")
                names.add(parameter["name"])
                validated_parameters.append(parameter)
            validated["parameters"] = validated_parameters
        if "model" in definition:
            # Local import keeps provenance-only callers independent of models
            # and avoids an import cycle with the shared quantity validator.
            from tracking_mechanics import validate_model
            validated["model"] = validate_model(definition["model"], f"{where}.model")
        result[platform_id] = validated
    return result


def validate_operating_state(value):
    """Return a validated nonempty flat JSON snapshot, without asserting readback.

    Keys are arbitrary nonempty strings. Values are strings, booleans, finite
    numbers, or provenance-bearing quantities (value/unit/basis/source, optional
    same-unit uncertainty). Quantity objects have no name: their enclosing key
    identifies them. Nulls, other containers and nested snapshots are unsupported.
    Nothing is converted into a controller setting or mechanical interpretation.
    """
    _object(value, "operating_state")
    if not value:
        raise ValueError("operating_state: an explicit nonempty object is required")
    result = {}
    for key, state in value.items():
        where = f"operating_state.{key}"
        if isinstance(state, dict):
            result[key] = _quantity(state, where)
        elif isinstance(state, (str, bool)) or _finite_number(state):
            result[key] = state
        else:
            raise ValueError(f"{where}: expected a scalar or a provenance-bearing quantity")
    return result
