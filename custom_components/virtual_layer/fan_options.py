"""Fan option migration and source-attribute helpers."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from typing import Any

from homeassistant.components.fan import FanEntityFeature

from .const import CONF_ATTRIBUTES

FAN_MODE_LIST_FIELD = "modes"

# Only explicit manual-speed families belong here. Auto/smart/nature/sleep,
# eco/pet/turbo/boost and named speed presets have device-specific behavior.
# VeSync uses normal; Xiaomi uses favorite. Keep vendor spelling for writes.
MANUAL_PRESET_PRIORITY = {
    "manual": 0, "manual mode": 0, "manual preset": 0, "수동": 0, "수동 모드": 0,
    "normal": 1, "normal mode": 1, "일반": 1, "일반 모드": 1,
    "favorite": 2, "favourite": 2, "fav": 2, "즐겨찾기": 2,
}


def _preset_key(mode: str) -> str:
    return re.sub(r"[\s_-]+", " ", mode.strip().lower())


# These wind names are used by different Xiaomi fan integrations. Do not
# conflate generic Normal/Manual/Auto presets with vendor wind modes.
WIND_PRESET_FAMILIES = (
    ("direct mode", "straight wind"),
    ("natural mode", "natural wind"),
)


def resolve_preset_mode(modes, requested):
    """Resolve a known wind alias to an advertised command, exact match first."""
    if not isinstance(modes, (list, tuple)) or not isinstance(requested, str):
        return None
    if requested in modes:
        return requested
    family = next((values for values in WIND_PRESET_FAMILIES
                   if _preset_key(requested) in values), ())
    return next((mode for mode in modes if isinstance(mode, str)
                 and _preset_key(mode) in family), None)


def source_preset_action(action: dict, entity_id: str) -> dict:
    """Guard a generated fan action and resolve wind names at execution time."""
    prefix = (
        "{% set requested = command_data.get('preset_mode') %}"
        f"{{% set modes = state_attr({entity_id!r}, 'preset_modes') %}}"
        f"{{% set features = state_attr({entity_id!r}, 'supported_features') %}}"
        "{% if features is not none and (features is boolean or features | int(0) "
        f"| bitwise_and({int(FanEntityFeature.PRESET_MODE)}) == 0) %}}"
        "{% set modes = none %}{% endif %}"
        "{% set selection = namespace(mode=none) %}"
        "{% if modes is sequence and modes is not string and modes is not mapping %}"
        "{% if requested in modes %}{% set selection.mode = requested %}"
        "{% elif requested is string %}"
        "{% set key = requested | trim | lower | regex_replace('[\\\\s_-]+', ' ') %}"
        f"{{% for family in {WIND_PRESET_FAMILIES!r} if key in family %}}"
        "{% for candidate in modes if candidate is string %}"
        "{% if selection.mode is none and "
        "candidate | trim | lower | regex_replace('[\\\\s_-]+', ' ') in family %}"
        "{% set selection.mode = candidate %}"
        "{% endif %}{% endfor %}{% endfor %}{% endif %}{% endif %}"
    )
    resolved = dict(action)
    # The supplied payload is a generated whole-data template. Retain its
    # percentage rounding while substituting the source-specific preset.
    resolved["data"] = (
        prefix
        + "{% set fan_command_data = dict(command_data, preset_mode=selection.mode) "
        "if requested is not none else command_data %}"
        + action["data"].replace("command_data", "fan_command_data")
    )
    optional = action.get("action", action.get("service")) == "fan.turn_on"
    return {"choose": [{
        "conditions": prefix + f"{{{{ states({entity_id!r}) not in ['unknown', 'unavailable'] "
        + "and (selection.mode is not none"
        + (" or requested is none" if optional else "") + ") }}",
        "sequence": [resolved],
    }]}


def normalize_preset_modes(modes) -> list[str]:
    """Return distinct, command-safe preset names in their advertised order.

    Source integrations occasionally include leading/trailing whitespace, and
    older Virtual Layer records can contain the same mode more than once after
    two fan sources were combined.  Home Assistant displays every entry in the
    list, so normalize those presentation duplicates without translating or
    otherwise changing the vendor command value.
    """
    if not isinstance(modes, (list, tuple)):
        return []
    result: list[str] = []
    for mode in modes:
        if not isinstance(mode, str):
            continue
        mode = mode.strip()
        if mode and mode not in result:
            result.append(mode)
    return result


def manual_preset_mode(modes, current=None):
    """Find an advertised manual preset without changing its spelling."""
    if not isinstance(modes, (list, tuple)):
        return None
    candidates = [mode for mode in modes if isinstance(mode, str)
                  and _preset_key(mode) in MANUAL_PRESET_PRIORITY]
    if current in candidates:
        return current
    return min(candidates, key=lambda mode: MANUAL_PRESET_PRIORITY[_preset_key(mode)], default=None)


FAN_FORM_FIELDS = (
    "speed_count",
    "oscillate",
    "direction",
    FAN_MODE_LIST_FIELD,
    "percentage",
    "preset_mode",
    "oscillating",
    "current_direction",
)

FAN_NATIVE_ATTRIBUTE_FIELDS = frozenset(
    {
        "current_direction",
        "direction",
        "oscillating",
        "percentage",
        "percentage_step",
        "preset_mode",
        "preset_modes",
        "supported_features",
    }
)


def _speed_count_from_step(value: Any) -> int | None:
    """Convert Home Assistant's percentage step to a speed count."""
    if isinstance(value, bool):
        return None
    try:
        step = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(step) or step <= 0:
        return None
    speed_count = 100 / step
    if not math.isfinite(speed_count) or not 0.5 <= speed_count <= 100:
        return None
    return max(1, round(speed_count))


def extract_fan_options(attributes: Mapping) -> tuple[dict[str, Any], set[str]]:
    """Convert Home Assistant fan state attributes to native options."""
    options: dict[str, Any] = {}
    consumed = set(FAN_NATIVE_ATTRIBUTE_FIELDS & attributes.keys())

    preset_modes = attributes.get("preset_modes")
    if isinstance(preset_modes, (list, tuple)):
        options[FAN_MODE_LIST_FIELD] = normalize_preset_modes(preset_modes)
    if attributes.get("preset_mode") is not None:
        options["preset_mode"] = attributes["preset_mode"]
    if attributes.get("percentage") is not None:
        options["percentage"] = attributes["percentage"]
    if isinstance(attributes.get("oscillating"), bool):
        options["oscillating"] = attributes["oscillating"]
    direction = attributes.get("current_direction", attributes.get("direction"))
    if direction in {"forward", "reverse"}:
        options["current_direction"] = direction

    speed_count = _speed_count_from_step(attributes.get("percentage_step"))
    if speed_count is not None:
        options["speed_count"] = speed_count

    configured_features = attributes.get("supported_features", 0)
    try:
        if isinstance(configured_features, bool):
            raise TypeError
        supported_features = FanEntityFeature(int(configured_features))
    except (TypeError, ValueError, OverflowError):
        supported_features = FanEntityFeature(0)
    options["oscillate"] = (
        "oscillating" in attributes
        or FanEntityFeature.OSCILLATE in supported_features
    )
    options["direction"] = (
        direction is not None or FanEntityFeature.DIRECTION in supported_features
    )
    if speed_count is None and (
        "percentage" in attributes
        or FanEntityFeature.SET_SPEED in supported_features
    ):
        options["speed_count"] = 100

    return options, consumed


def migrate_legacy_fan_attributes(config: Mapping) -> dict[str, Any]:
    """Promote fan options previously copied as virtual attributes."""
    migrated = dict(config)
    # This also repairs persisted configurations created before native fan
    # templates owned preset lists.  Keep the first spelling because it is the
    # value that command actions must send back to the source integration.
    if isinstance(migrated.get(FAN_MODE_LIST_FIELD), (list, tuple)):
        migrated[FAN_MODE_LIST_FIELD] = normalize_preset_modes(
            migrated[FAN_MODE_LIST_FIELD]
        )
        resolved = resolve_preset_mode(migrated[FAN_MODE_LIST_FIELD], migrated.get("preset_mode"))
        if resolved is not None:
            migrated["preset_mode"] = resolved
    attributes = migrated.get(CONF_ATTRIBUTES)
    if not isinstance(attributes, Mapping):
        return migrated

    options, consumed = extract_fan_options(attributes)
    for key, value in options.items():
        current = migrated.get(key)
        if key in {FAN_MODE_LIST_FIELD, "speed_count", "oscillate", "direction"}:
            if not current and value:
                migrated[key] = value
        elif key in {"preset_mode", "current_direction"}:
            if current in (None, "") and value not in (None, ""):
                migrated[key] = value
        elif key not in migrated or current is None:
            migrated[key] = value

    remaining_attributes = {
        key: value for key, value in attributes.items() if key not in consumed
    }
    if remaining_attributes:
        migrated[CONF_ATTRIBUTES] = remaining_attributes
    else:
        migrated.pop(CONF_ATTRIBUTES, None)
    return migrated
