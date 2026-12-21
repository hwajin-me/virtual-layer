"""Read-only discovery of real entities and combination proposals for AI.

An AI agent cannot configure useful virtual entities without knowing which
real entities exist, where they are and what they can do.  These helpers
publish a bounded, capability-focused summary (never arbitrary attributes,
which may hold tokens, addresses or camera URLs) and derive proposals that
follow the composite helper semantics documented in AGENTS.md.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping

from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from .const import COMPONENT_DOMAIN, VIRTUAL_ENTITY_DOMAINS

MAX_LIST_ITEMS = 32
MAX_TEXT = 80
# Capability attributes only: enough to choose platforms and templates.
CAPABILITY_ATTRIBUTES = (
    "supported_features", "device_class", "unit_of_measurement", "state_class",
    "hvac_modes", "fan_modes", "preset_modes", "swing_modes", "min_temp",
    "max_temp", "target_temp_step", "current_temperature", "temperature",
    "supported_color_modes", "color_mode", "min_color_temp_kelvin",
    "max_color_temp_kelvin", "effect_list", "source_list", "sound_mode_list",
    "options", "min", "max", "step", "mode", "available_modes",
    "min_humidity", "max_humidity", "operation_list", "code_format",
    "battery_level", "source_type",
)
SAFETY_CLASSES = ("moisture", "smoke", "gas", "carbon_monoxide", "safety", "problem")
MOTION_CLASSES = ("motion", "occupancy", "presence")


def _bounded(value, depth=0):
    if isinstance(value, str):
        return value[:MAX_TEXT]
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, (int, float)):
        return value if value == value and abs(value) != float("inf") else None
    if isinstance(value, (list, tuple, set)) and depth == 0:
        return [_bounded(item, 1) for item in list(value)[:MAX_LIST_ITEMS]]
    return str(value)[:MAX_TEXT]


def _area_names(hass) -> dict[str, str]:
    return {area.id: area.name for area in ar.async_get(hass).async_list_areas()}


def _index(hass, *, include_virtual=False) -> list[dict]:
    """Return one summary per entity state, joined with registry metadata."""
    entities = er.async_get(hass)
    devices = dr.async_get(hass)
    areas = _area_names(hass)
    result = []
    for state in hass.states.async_all():
        entry = entities.async_get(state.entity_id)
        virtual = entry is not None and entry.platform == COMPONENT_DOMAIN
        if virtual and not include_virtual:
            continue
        if entry is not None and entry.entity_category is not None:
            # Diagnostic/config helpers (firmware, RSSI, identify buttons)
            # are noise for composition.
            continue
        device = devices.async_get(entry.device_id) if entry and entry.device_id else None
        area_id = (entry.area_id if entry else None) or (device.area_id if device else None)
        attributes = state.attributes
        result.append({
            "entity_id": state.entity_id,
            "domain": state.domain,
            "name": _bounded(attributes.get("friendly_name") or state.entity_id),
            "state": _bounded(state.state),
            "area": areas.get(area_id) if area_id else None,
            "area_id": area_id,
            "device": _bounded(device.name_by_user or device.name) if device else None,
            "device_id": device.id if device else None,
            "virtual": virtual,
            "capabilities": {
                key: _bounded(attributes[key])
                for key in CAPABILITY_ATTRIBUTES if key in attributes
            },
        })
    result.sort(key=lambda item: (item["area"] or "~", item["domain"], item["entity_id"]))
    return result


def _matches_area(item, area) -> bool:
    if not area:
        return True
    wanted = area.casefold()
    return item["area_id"] == area or (item["area"] or "").casefold() == wanted


def discover_sources(hass, data: Mapping) -> dict:
    """Filter the entity index for the agent."""
    domains = set(data.get("domains") or ())
    device_class = (data.get("device_class") or "").casefold()
    search = (data.get("search") or "").casefold()
    limit = data.get("limit", 50)
    matches = [
        item for item in _index(hass, include_virtual=data.get("include_virtual", False))
        if (not domains or item["domain"] in domains)
        and _matches_area(item, data.get("area"))
        and (not device_class
             or str(item["capabilities"].get("device_class", "")).casefold() == device_class)
        and (not search or any(
            search in str(item.get(key) or "").casefold()
            for key in ("entity_id", "name", "device", "area")))
    ]
    return {
        "entities": matches[:limit],
        "total": len(matches),
        "truncated": len(matches) > limit,
        "virtual_platforms": list(VIRTUAL_ENTITY_DOMAINS),
    }


def _existing_source_sets(entries: Iterable) -> set[tuple[str, frozenset]]:
    from . import config_flow as flow  # noqa: PLC0415 - avoid import cycle

    existing = set()
    for entry in entries:
        for records in flow._options_devices(entry.options).values():
            for record in flow._entity_list_or_empty(records):
                if isinstance(record, Mapping):
                    sources = frozenset(flow._stored_entity_ids(
                        record.get(flow.CONF_SOURCE_ENTITIES)))
                    if sources:
                        existing.add((record.get("platform"), sources))
    return existing


def _proposal(platform, name, device_name, sources, reason, options=None):
    proposal = {
        "platform": platform,
        "name": name,
        "device_name": device_name,
        "source_entities": sorted(sources),
        "reason": reason,
    }
    if options:
        proposal["options"] = options
    return proposal


def suggest_entities(hass, data: Mapping, entries: Iterable) -> dict:
    """Propose virtual entities that combine real entities sharing an area."""
    index = [item for item in _index(hass) if _matches_area(item, data.get("area"))]
    by_area: dict[str, list[dict]] = defaultdict(list)
    for item in index:
        if item["area"]:
            by_area[item["area"]].append(item)

    def cls(item):
        return item["capabilities"].get("device_class")

    proposals = []
    for area, items in sorted(by_area.items()):
        lights = [i["entity_id"] for i in items if i["domain"] == "light"]
        if len(lights) >= 2:
            proposals.append(_proposal(
                "light", f"{area} lights", area, lights, "combined_light_power_or",
            ))
        for device_class, label in (("temperature", "temperature"), ("humidity", "humidity")):
            sensors = [i["entity_id"] for i in items
                       if i["domain"] == "sensor" and cls(i) == device_class]
            if len(sensors) >= 2:
                proposals.append(_proposal(
                    "sensor", f"{area} {label}", area, sensors, "average_of_available_sensors",
                ))
        motion = [i["entity_id"] for i in items
                  if i["domain"] == "binary_sensor" and cls(i) in MOTION_CLASSES]
        if len(motion) >= 2:
            proposals.append(_proposal(
                "binary_sensor", f"{area} motion", area, motion, "majority_motion_with_hold",
            ))
        for safety in SAFETY_CLASSES:
            alarms = [i["entity_id"] for i in items
                      if i["domain"] == "binary_sensor" and cls(i) == safety]
            if len(alarms) >= 2:
                proposals.append(_proposal(
                    "binary_sensor", f"{area} {safety}", area, alarms, "any_alarm_or",
                ))
        rooms = [i for i in items if i["domain"] == "sensor" and cls(i) == "temperature"]
        for climate in (i for i in items if i["domain"] == "climate"):
            # A room sensor on another device than the climate unit lets the
            # virtual climate correct the unit's own (biased) thermometer.
            room = [i["entity_id"] for i in rooms
                    if climate["device_id"] is None or i["device_id"] != climate["device_id"]]
            if room:
                proposals.append(_proposal(
                    "climate", f"{climate['name']} (room compensated)", area,
                    [climate["entity_id"]], "room_sensor_setpoint_compensation",
                    {"boiler_room_temperature_entity_id": room[:4],
                     "setpoint_compensation_enabled": True},
                ))
    for person in (i for i in index if i["domain"] == "person"):
        state = hass.states.get(person["entity_id"])
        trackers = [t for t in (state.attributes.get("device_trackers") or [])
                    if isinstance(t, str)] if state else []
        if len(trackers) >= 2:
            proposals.append(_proposal(
                "device_tracker", f"{person['name']} location", person["name"],
                trackers[:MAX_LIST_ITEMS], "median_location_with_movement_priority",
            ))
    existing = _existing_source_sets(entries)
    proposals = [
        proposal for proposal in proposals
        if (proposal["platform"], frozenset(proposal["source_entities"])) not in existing
    ]
    limit = data.get("limit", 20)
    return {
        "suggestions": proposals[:limit],
        "total": len(proposals),
        "next_step": "Preview with create_entity dry_run=true, then create.",
    }
