"""Handles Virtual Layer config-entry backed configuration."""

import asyncio
import copy
import json
import logging
import math
import os
import uuid
from collections.abc import Mapping
from importlib import import_module

import aiofiles
import aiofiles.os
import homeassistant.helpers.entity_registry as er
import voluptuous as vol
from homeassistant.const import (
    ATTR_ENTITY_ID,
    ATTR_FRIENDLY_NAME,
    CONF_ICON,
    CONF_PLATFORM,
    CONF_UNIT_OF_MEASUREMENT,
    PERCENTAGE,
    Platform,
)
from homeassistant.helpers import config_validation as cv
from homeassistant.core import State
from homeassistant.util import slugify

from .const import *
from . import air_quality_options as aq_options
from .entity import (
    pull_interval_seconds,
    repair_legacy_enum_template,
    repair_legacy_template_data,
    virtual_schema,
)
from .sensor_units import UNITS_OF_MEASUREMENT
from .frigate_source import frigate_mode_select_config

_LOGGER = logging.getLogger(__name__)

BINARY_SENSOR_DEFAULT_INITIAL_VALUE = 'off'
BINARY_SENSOR_SCHEMA = vol.Schema(virtual_schema(BINARY_SENSOR_DEFAULT_INITIAL_VALUE, {
    vol.Optional(CONF_CLASS): cv.string,
}))

SENSOR_DEFAULT_INITIAL_VALUE = '0'
SENSOR_SCHEMA = vol.Schema(virtual_schema(SENSOR_DEFAULT_INITIAL_VALUE, {
    vol.Optional(CONF_CLASS): cv.string,
    vol.Optional(CONF_UNIT_OF_MEASUREMENT, default=""): cv.string,
}))

_meta_lock = asyncio.Lock()
STORAGE_VERSION = 1
MAX_METADATA_BYTES = 10 * 1024 * 1024
MAX_DIAGNOSTIC_CONFIGURATION_BYTES = 10 * 1024

_CLIMATE_INITIAL_VALUES = {
    "off",
    "heat",
    "cool",
    "heat_cool",
    "auto",
    "dry",
    "fan_only",
}
_DEFAULT_NUMBER_MIN = 0.0
_DEFAULT_NUMBER_MAX = 100.0


def _normalize_event_hooks(value, device_name, index):
    """Keep valid event hooks when loading versioned or damaged UI data."""
    if isinstance(value, Mapping):
        value = [
            {**dict(hook), "name": name}
            if isinstance(hook, Mapping) and "name" not in hook
            else hook
            for name, hook in value.items()
        ]
    if not isinstance(value, list):
        if value is not None:
            _LOGGER.warning(
                "Resetting invalid event hooks for device %s at index %s",
                device_name,
                index,
            )
        return []

    normalized = []
    for hook_index, stored_hook in enumerate(value):
        if not isinstance(stored_hook, Mapping):
            _LOGGER.warning(
                "Ignoring invalid event hook %s for device %s at index %s",
                hook_index,
                device_name,
                index,
            )
            continue

        hook = repair_legacy_template_data(dict(stored_hook))
        trigger = str(hook.get("trigger", "state")).strip().lower()
        if trigger not in {"state", "event"}:
            _LOGGER.warning(
                "Ignoring event hook %s with invalid trigger for device %s at index %s",
                hook_index,
                device_name,
                index,
            )
            continue
        hook["trigger"] = trigger

        if "enabled" in hook:
            try:
                hook["enabled"] = cv.boolean(hook["enabled"])
            except vol.Invalid:
                hook["enabled"] = True

        if trigger == "state":
            entity_ids = hook.get(ATTR_ENTITY_ID, hook.get("entity_ids", []))
            if isinstance(entity_ids, str):
                entity_ids = [entity_ids]
            if not isinstance(entity_ids, list):
                entity_ids = []
            valid_entity_ids = []
            for source_entity_id in entity_ids:
                try:
                    source_entity_id = cv.entity_id(str(source_entity_id).strip())
                except vol.Invalid:
                    continue
                if source_entity_id not in valid_entity_ids:
                    valid_entity_ids.append(source_entity_id)
            if not valid_entity_ids:
                _LOGGER.warning(
                    "Ignoring state event hook %s without valid sources for device %s at index %s",
                    hook_index,
                    device_name,
                    index,
                )
                continue
            hook[ATTR_ENTITY_ID] = valid_entity_ids
            hook.pop("entity_ids", None)

            changed_attributes = hook.get(
                CONF_ATTRIBUTE,
                hook.get("attributes_changed"),
            )
            if isinstance(changed_attributes, str):
                changed_attributes = [changed_attributes]
            if changed_attributes is not None:
                if not isinstance(changed_attributes, list):
                    changed_attributes = []
                hook[CONF_ATTRIBUTE] = [
                    attribute
                    for attribute in changed_attributes
                    if isinstance(attribute, str) and attribute.strip()
                ]
            hook.pop("attributes_changed", None)
        else:
            event_type = str(hook.get("event_type", "")).strip()
            if not event_type:
                _LOGGER.warning(
                    "Ignoring event hook %s without an event type for device %s at index %s",
                    hook_index,
                    device_name,
                    index,
                )
                continue
            hook["event_type"] = event_type
            if "event_data" in hook and not isinstance(hook["event_data"], Mapping):
                hook.pop("event_data")
            elif isinstance(hook.get("event_data"), Mapping):
                hook["event_data"] = dict(hook["event_data"])

        for field_name in (CONF_ATTRIBUTES, CONF_ATTRIBUTE_TEMPLATES):
            field_value = hook.get(field_name)
            if not isinstance(field_value, Mapping):
                hook.pop(field_name, None)
                continue
            normalized_values = {}
            for name, item in field_value.items():
                if (
                    not isinstance(name, str)
                    or not name.strip()
                    or name.strip() in EXCLUDED_VIRTUAL_ATTRIBUTE_NAMES
                    or field_name == CONF_ATTRIBUTE_TEMPLATES
                    and (not isinstance(item, str) or not item.strip())
                    or name.strip() in normalized_values
                ):
                    continue
                normalized_values[name.strip()] = (
                    repair_legacy_enum_template(item)
                    if field_name == CONF_ATTRIBUTE_TEMPLATES
                    else item
                )
            if normalized_values:
                hook[field_name] = normalized_values
            else:
                hook.pop(field_name, None)

        for field_name in (CONF_VALUE_TEMPLATE, CONF_AVAILABILITY_TEMPLATE):
            if field_name in hook and not isinstance(hook[field_name], str):
                hook.pop(field_name)

        if "debounce" in hook:
            try:
                if isinstance(hook["debounce"], bool):
                    raise TypeError
                debounce = float(hook["debounce"])
                if not math.isfinite(debounce):
                    raise ValueError
                hook["debounce"] = max(0, debounce)
            except (TypeError, ValueError, OverflowError):
                hook.pop("debounce")
        if "refresh" in hook:
            try:
                hook["refresh"] = cv.boolean(hook["refresh"])
            except vol.Invalid:
                hook.pop("refresh")

        normalized.append(hook)
    return normalized


def _as_dict(value, label):
    if isinstance(value, Mapping):
        return dict(value)
    if value not in (None, {}):
        _LOGGER.warning("Ignoring invalid %s payload: expected mapping", label)
    return {}


def _meta_payload_and_devices(payload):
    payload = _as_dict(payload, "metadata")
    if not payload:
        return {ATTR_VERSION: STORAGE_VERSION, ATTR_DEVICES: {}}, {}

    devices = payload.get(ATTR_DEVICES)
    if isinstance(devices, Mapping):
        return payload, dict(devices)

    if ATTR_VERSION not in payload and ATTR_DEVICES not in payload:
        return {ATTR_VERSION: STORAGE_VERSION, ATTR_DEVICES: dict(payload)}, dict(payload)

    if devices is not None:
        _LOGGER.warning("Ignoring invalid metadata devices payload: expected mapping")
    payload = dict(payload)
    payload[ATTR_DEVICES] = {}
    return payload, {}


def _meta_group(payload, group_name):
    _, devices = _meta_payload_and_devices(payload)
    group = devices.get(group_name, {})
    if isinstance(group, Mapping):
        return dict(group)
    _LOGGER.warning("Ignoring invalid metadata for group %s: expected mapping", group_name)
    return {}


async def _async_offload(hass, func, value):
    if hass is None:
        return func(value)
    return await hass.async_add_executor_job(func, value)


class _MetadataReadError(Exception):
    """The metadata file exists but cannot be trusted."""


def _parse_json(contents):
    return json.loads(contents, parse_constant=lambda _value: None)


def _serialize_json(data):
    serialized = json.dumps(data, indent=4, allow_nan=False)
    if len(serialized.encode("utf-8")) > MAX_METADATA_BYTES:
        raise ValueError("Metadata file is too large")
    return serialized


async def _async_read_json(file_name, hass=None):
    """Read JSON, raising _MetadataReadError for an existing unusable file."""
    try:
        async with aiofiles.open(file_name, 'rb') as meta_file:
            contents = await meta_file.read(MAX_METADATA_BYTES + 1)
    except FileNotFoundError:
        _LOGGER.debug("json file does not exist: %s", file_name)
        return {}
    except OSError as err:
        raise _MetadataReadError(str(err)) from err
    if len(contents) > MAX_METADATA_BYTES:
        raise _MetadataReadError("Metadata file is too large")
    try:
        # Parsing up to 10 MiB must not stall the event loop.
        return await _async_offload(hass, _parse_json, contents)
    except (ValueError, RecursionError) as err:
        raise _MetadataReadError(str(err)) from err


async def _async_load_json(file_name, hass=None):
    try:
        return await _async_read_json(file_name, hass)
    except _MetadataReadError:
        _LOGGER.exception("Unable to load json file: %s", file_name)
        return {}


async def _async_load_json_for_update(file_name, hass=None):
    """Load before a rewrite; quarantine an unreadable file instead of losing it."""
    try:
        return await _async_read_json(file_name, hass)
    except _MetadataReadError:
        quarantine = f"{file_name}.corrupt-{uuid.uuid4().hex}"
        _LOGGER.error(
            "Metadata file %s is unreadable; preserving it as %s", file_name, quarantine,
        )
        try:
            await aiofiles.os.replace(file_name, quarantine)
        except OSError as err:
            # Never overwrite data that could not be preserved.
            raise _MetadataReadError(str(err)) from err
        return {}


async def _async_save_json(file_name, data, hass=None):
    temporary_file_name = f"{file_name}.{uuid.uuid4().hex}.tmp"
    try:
        serialized = await _async_offload(hass, _serialize_json, data)
        directory = os.path.dirname(file_name)
        if directory:
            await aiofiles.os.makedirs(directory, exist_ok=True)
        async with aiofiles.open(temporary_file_name, 'w') as meta_file:
            await meta_file.write(serialized)
        await aiofiles.os.replace(temporary_file_name, file_name)
    except OSError:
        _LOGGER.exception("Unable to save json file: %s", file_name)
        raise
    finally:
        try:
            await aiofiles.os.remove(temporary_file_name)
        except FileNotFoundError:
            pass


async def _load_meta_data(hass, group_name: str):
    """Read in meta data for a particular group.
    """
    async with _meta_lock:
        data = await _async_load_json(default_meta_file(hass), hass)
        return _meta_group(data, group_name)


async def _save_meta_data(hass, group_name, meta_data):
    """Save meta data for a particular group name.
    """
    async with _meta_lock:

        # Read in current meta data
        try:
            current = await _async_load_json_for_update(default_meta_file(hass), hass)
        except _MetadataReadError:
            _LOGGER.error("Skipping metadata update; the existing file could not be preserved")
            return
        payload, devices = _meta_payload_and_devices(current)

        # Update (or add) the group piece.
        _LOGGER.debug("Updating metadata for Device group %s", group_name)
        devices.update({
            group_name: meta_data
        })

        # Write it back out.
        payload[ATTR_VERSION] = STORAGE_VERSION
        payload[ATTR_DEVICES] = devices
        await _async_save_json(default_meta_file(hass), payload, hass)


async def _delete_meta_data(hass, group_name):
    """Save meta data for a particular group name.
    """
    async with _meta_lock:

        # Read in current meta data
        try:
            current = await _async_load_json_for_update(default_meta_file(hass), hass)
        except _MetadataReadError:
            _LOGGER.error("Skipping metadata update; the existing file could not be preserved")
            return
        payload, devices = _meta_payload_and_devices(current)

        # Delete the group piece.
        _LOGGER.debug("Deleting metadata for Device group %s", group_name)
        devices.pop(group_name, None)

        # Write it back out.
        payload[ATTR_VERSION] = STORAGE_VERSION
        payload[ATTR_DEVICES] = devices
        await _async_save_json(default_meta_file(hass), payload, hass)


async def _rename_meta_data(hass, old_group_name, new_group_name):
    """Move identity metadata when a config entry's group is renamed."""
    if old_group_name == new_group_name:
        return

    async with _meta_lock:
        try:
            current = await _async_load_json_for_update(default_meta_file(hass), hass)
        except _MetadataReadError:
            _LOGGER.error("Skipping metadata update; the existing file could not be preserved")
            return
        payload, devices = _meta_payload_and_devices(current)
        old_group = devices.pop(old_group_name, None)
        if old_group is None:
            return

        new_group = devices.get(new_group_name)
        if isinstance(old_group, Mapping) and isinstance(new_group, Mapping):
            merged_group = dict(new_group)
            for key, value in old_group.items():
                merged_group.setdefault(key, value)
            devices[new_group_name] = merged_group
        else:
            devices[new_group_name] = old_group

        payload[ATTR_VERSION] = STORAGE_VERSION
        payload[ATTR_DEVICES] = devices
        await _async_save_json(default_meta_file(hass), payload, hass)


def _make_original_unique_id(name):
    if name.startswith("+"):
        return slugify(name[1:])
    else:
        return slugify(name)


def _make_name(name):
    name = str(name)
    if name.startswith("+"):
        return name[1:]
    return name


def _device_config_for_key(device_key, device_attributes):
    device = copy.deepcopy(_as_dict(device_attributes, "device attributes").get(device_key, {}))
    device = _as_dict(device, f"device attributes for {device_key}")
    device = _sanitize_stored_value(device)
    for key in (
        ATTR_DEVICE_ID,
        CONF_NAME,
        CONF_MANUFACTURER,
        CONF_MODEL,
        CONF_SW_VERSION,
        CONF_HW_VERSION,
        CONF_SERIAL_NUMBER,
        CONF_CONFIGURATION_URL,
        CONF_SUGGESTED_AREA,
        CONF_VIA_DEVICE_ID,
    ):
        value = device.get(key)
        if value is not None and (
            isinstance(value, bool)
            or not isinstance(value, (str, int, float))
        ):
            _LOGGER.warning("Ignoring invalid %s for device %s", key, device_key)
            device.pop(key, None)
        elif value is not None:
            device[key] = str(value)
    if not device.get(ATTR_DEVICE_ID):
        device[ATTR_DEVICE_ID] = device_key
    if not device.get(CONF_NAME):
        device[CONF_NAME] = _make_name(device_key)
    return device


def _normalize_source_reference(source, default_attribute=None):
    """Return a safe persisted source reference, or ``None`` when invalid."""
    if isinstance(source, str):
        source = source.strip()
        if default_attribute is not None:
            try:
                return {
                    ATTR_ENTITY_ID: cv.entity_id(source),
                    CONF_ATTRIBUTE: default_attribute,
                }
            except vol.Invalid:
                pass
        entity_id, separator, attribute = source.rpartition(".")
        if not separator:
            return None
    elif isinstance(source, Mapping):
        entity_id = source.get(ATTR_ENTITY_ID)
        attribute = source.get(CONF_ATTRIBUTE, default_attribute)
    else:
        return None

    if not isinstance(entity_id, str) or not isinstance(attribute, str):
        return None
    entity_id = entity_id.strip()
    attribute = attribute.strip()
    if not entity_id or not attribute:
        return None
    try:
        entity_id = cv.entity_id(entity_id)
    except vol.Invalid:
        return None
    return {ATTR_ENTITY_ID: entity_id, CONF_ATTRIBUTE: attribute}


def _normalize_common_entity_config(entity, device_name, index):
    """Normalize versioned UI fields before platform validation."""
    entity = _sanitize_stored_value(dict(entity))
    if entity.get(CONF_PLATFORM) == "light":
        from .light import light_command_options

        entity.update(light_command_options(entity, repair=True))
    name = entity.get(CONF_NAME)
    if not isinstance(name, str) or not name.strip():
        entity.pop(CONF_NAME, None)

    if CONF_ICON in entity:
        try:
            if not isinstance(entity[CONF_ICON], str):
                raise vol.Invalid("icon must be text")
            entity[CONF_ICON] = cv.icon(entity[CONF_ICON].strip())
        except vol.Invalid:
            entity.pop(CONF_ICON, None)

    initial_value = entity.get(CONF_INITIAL_VALUE)
    if CONF_INITIAL_VALUE in entity and initial_value is None:
        _LOGGER.warning(
            "Resetting non-finite or null initial value for device %s at index %s",
            device_name,
            index,
        )
        entity[CONF_INITIAL_VALUE] = "unknown"
        initial_value = "unknown"
    if initial_value is not None and not isinstance(initial_value, (str, int, float, bool)):
        _LOGGER.warning(
            "Resetting invalid initial value for device %s at index %s",
            device_name,
            index,
        )
        entity[CONF_INITIAL_VALUE] = "unknown"

    if entity.get(CONF_PLATFORM) == "climate":
        climate_initial_value = str(entity.get(CONF_INITIAL_VALUE, "off")).lower()
        if climate_initial_value not in _CLIMATE_INITIAL_VALUES:
            _LOGGER.warning(
                "Resetting invalid climate initial value for device %s at index %s",
                device_name,
                index,
            )
            entity[CONF_INITIAL_VALUE] = "off"

    if entity.get(CONF_PLATFORM) == "number":
        for key, default in ((CONF_MIN, _DEFAULT_NUMBER_MIN), (CONF_MAX, _DEFAULT_NUMBER_MAX)):
            try:
                if isinstance(entity.get(key, default), bool):
                    raise TypeError
                entity[key] = float(entity.get(key, default))
                if not math.isfinite(entity[key]):
                    raise ValueError
            except (TypeError, ValueError, OverflowError):
                _LOGGER.warning(
                    "Resetting invalid number %s for device %s at index %s",
                    key,
                    device_name,
                    index,
                )
                entity[key] = default
        if entity[CONF_MIN] > entity[CONF_MAX]:
            _LOGGER.warning(
                "Resetting inverted number range for device %s at index %s",
                device_name,
                index,
            )
            entity[CONF_MIN] = _DEFAULT_NUMBER_MIN
            entity[CONF_MAX] = _DEFAULT_NUMBER_MAX

    for key in (CONF_ATTRIBUTES, CONF_ATTRIBUTE_TEMPLATES, CONF_NATIVE_TEMPLATES):
        if key in entity and not isinstance(entity[key], Mapping):
            _LOGGER.warning(
                "Resetting invalid %s for device %s at index %s",
                key,
                device_name,
                index,
            )
            entity[key] = {}

    for key in (CONF_ATTRIBUTES, CONF_ATTRIBUTE_TEMPLATES):
        values = entity.get(key, {})
        if not isinstance(values, Mapping):
            continue
        normalized_values = {}
        for name, item in values.items():
            if (
                not isinstance(name, str)
                or not name.strip()
                or name.strip() in EXCLUDED_VIRTUAL_ATTRIBUTE_NAMES
                or key == CONF_ATTRIBUTE_TEMPLATES
                and (not isinstance(item, str) or not item.strip())
                or name.strip() in normalized_values
            ):
                continue
            normalized_values[name.strip()] = (
                repair_legacy_enum_template(item)
                if key == CONF_ATTRIBUTE_TEMPLATES
                else item
            )
        entity[key] = normalized_values

    native_templates = entity.get(CONF_NATIVE_TEMPLATES, {})
    if isinstance(native_templates, Mapping):
        normalized_templates = {}
        for name, template in native_templates.items():
            if (
                not isinstance(name, str)
                or not name.strip().isidentifier()
                or name.strip().startswith("_")
                or name.strip() in RESERVED_NATIVE_TEMPLATE_NAMES
                or not isinstance(template, str)
                or not template.strip()
                or name.strip() in normalized_templates
            ):
                continue
            normalized_templates[name.strip()] = repair_legacy_enum_template(
                template
            )
        entity[CONF_NATIVE_TEMPLATES] = normalized_templates

    command_actions = entity.get(CONF_COMMAND_ACTIONS)
    if command_actions is not None:
        if not isinstance(command_actions, Mapping):
            _LOGGER.warning(
                "Resetting invalid command actions for device %s at index %s",
                device_name,
                index,
            )
            entity[CONF_COMMAND_ACTIONS] = {}
        else:
            normalized_actions = {}
            valid_commands = _platform_command_names(entity.get(CONF_PLATFORM))
            for command, spec in command_actions.items():
                if not isinstance(command, str) or not command.strip().isidentifier():
                    continue
                if command.strip() not in valid_commands:
                    continue
                spec = repair_legacy_template_data(spec)
                sequence = spec
                if isinstance(spec, Mapping) and "sequence" in spec:
                    if set(spec) - {"sequence", "optimistic"}:
                        continue
                    if not isinstance(spec.get("optimistic", True), bool):
                        continue
                    sequence = spec.get("sequence")
                elif isinstance(spec, Mapping):
                    sequence = [dict(spec)]
                if not isinstance(sequence, list) or not sequence:
                    continue
                try:
                    cv.SCRIPT_SCHEMA(sequence)
                except vol.Invalid:
                    continue
                normalized_actions[command.strip()] = spec
            entity[CONF_COMMAND_ACTIONS] = normalized_actions

    for key, default_attribute in (
        (CONF_ATTRIBUTE_SOURCES, None),
        (CONF_TEMPLATE_SOURCES, "state"),
    ):
        if key not in entity:
            continue
        if not isinstance(entity[key], Mapping):
            _LOGGER.warning(
                "Resetting invalid %s for device %s at index %s",
                key,
                device_name,
                index,
            )
            entity[key] = {}
            continue

        sources = {}
        for name, source in entity[key].items():
            normalized_source = _normalize_source_reference(source, default_attribute)
            if (
                not isinstance(name, str)
                or not name.strip()
                or (
                    key == CONF_ATTRIBUTE_SOURCES
                    and name.strip() in EXCLUDED_VIRTUAL_ATTRIBUTE_NAMES
                )
                or normalized_source is None
            ):
                _LOGGER.warning(
                    "Ignoring invalid %s item for device %s at index %s",
                    key,
                    device_name,
                    index,
                )
                continue
            sources[name.strip()] = normalized_source
        entity[key] = sources

    if CONF_EVENT_HOOKS in entity:
        entity[CONF_EVENT_HOOKS] = _normalize_event_hooks(
            entity[CONF_EVENT_HOOKS],
            device_name,
            index,
        )

    source_entities = entity.get(CONF_SOURCE_ENTITIES)
    if source_entities is not None:
        if not isinstance(source_entities, list):
            source_entities = []
        valid_source_entities = []
        seen_source_entities = set()
        for source_entity_id in source_entities:
            try:
                source_entity_id = cv.entity_id(source_entity_id)
            except vol.Invalid:
                _LOGGER.warning(
                    "Ignoring invalid source entity for device %s at index %s",
                    device_name,
                    index,
                )
                continue
            if source_entity_id not in seen_source_entities:
                seen_source_entities.add(source_entity_id)
                valid_source_entities.append(source_entity_id)
        entity[CONF_SOURCE_ENTITIES] = valid_source_entities

        # Releases before the partial-source availability contract generated
        # an all-sources (``and``) helper. Upgrade only a helper whose saved
        # auto-helper profile proves it was generated; an explicitly authored
        # availability template remains authoritative.
        if len(valid_source_entities) > 1:
            legacy_template = "{{ " + " and ".join(
                f"states({source!r}) not in ['unknown', 'unavailable']"
                for source in valid_source_entities
            ) + " }}"
            current_template = entity.get(CONF_AVAILABILITY_TEMPLATE)
            auto_helper = entity.get(CONF_AUTO_HELPER)
            if (
                current_template == legacy_template
                and isinstance(auto_helper, Mapping)
                and auto_helper.get(CONF_AVAILABILITY_TEMPLATE) == legacy_template
            ):
                available_template = "{{ " + " or ".join(
                    f"states({source!r}) not in ['unknown', 'unavailable']"
                    for source in valid_source_entities
                ) + " }}"
                entity[CONF_AVAILABILITY_TEMPLATE] = available_template
                entity[CONF_AUTO_HELPER] = {
                    **auto_helper,
                    CONF_AVAILABILITY_TEMPLATE: available_template,
                }

    for key in (
        CONF_VALUE_TEMPLATE,
        CONF_AVAILABILITY_TEMPLATE,
        CONF_ICON_TEMPLATE,
    ):
        if key in entity and not isinstance(entity[key], str):
            _LOGGER.warning(
                "Ignoring invalid %s for device %s at index %s",
                key,
                device_name,
                index,
            )
            entity.pop(key, None)
        elif key in entity:
            entity[key] = repair_legacy_enum_template(entity[key])

    polygon = entity.get(CONF_POLYGONAL_ZONE)
    if isinstance(polygon, Mapping):
        entity[CONF_POLYGONAL_ZONE] = repair_legacy_template_data(dict(polygon))

    for key, default in (
        (CONF_PULL_INTERVAL, 0),
        (CONF_DIAGNOSTIC_INTERVAL, DEFAULT_DIAGNOSTIC_INTERVAL),
        (CONF_ATTRIBUTE_CLEANUP_INTERVAL, 0),
    ):
        if key not in entity:
            continue
        try:
            entity[key] = pull_interval_seconds(entity[key])
        except vol.Invalid:
            entity[key] = default

    if CONF_DIAGNOSTIC_ATTRIBUTES in entity:
        from .attribute_retention import diagnostic_names

        try:
            entity[CONF_DIAGNOSTIC_ATTRIBUTES] = diagnostic_names(entity[CONF_DIAGNOSTIC_ATTRIBUTES])
        except vol.Invalid:
            entity[CONF_DIAGNOSTIC_ATTRIBUTES] = []

    for key, default in (
        (CONF_INITIAL_AVAILABILITY, DEFAULT_AVAILABILITY),
        (CONF_PERSISTENT, DEFAULT_PERSISTENT),
        (CONF_DIAGNOSTIC_DETAILS, True),
    ):
        if key not in entity:
            continue
        try:
            entity[key] = cv.boolean(entity[key])
        except vol.Invalid:
            _LOGGER.warning(
                "Resetting invalid %s for device %s at index %s",
                key,
                device_name,
                index,
            )
            entity[key] = default

    return entity


def _platform_command_names(platform) -> set[str]:
    """Return action-capable native commands implemented for a domain."""
    return set(VIRTUAL_ENTITY_COMMANDS.get(platform, ()))


def _sanitize_stored_value(value, _seen=None, _depth=0):
    """Make damaged config-entry values JSON-safe without dropping the entity."""
    if _depth > 100:
        return None
    if _seen is None:
        _seen = set()
    if isinstance(value, Mapping):
        identity = id(value)
        if identity in _seen:
            return None
        _seen.add(identity)
        try:
            return {
                key: _sanitize_stored_value(item, _seen, _depth + 1)
                for key, item in value.items()
                if isinstance(key, str)
            }
        finally:
            _seen.remove(identity)
    if isinstance(value, (list, tuple)):
        identity = id(value)
        if identity in _seen:
            return None
        _seen.add(identity)
        try:
            return [
                _sanitize_stored_value(item, _seen, _depth + 1)
                for item in value
            ]
        finally:
            _seen.remove(identity)
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if (
        isinstance(value, int)
        and not isinstance(value, bool)
        and not -(2**63) <= value <= 2**64 - 1
    ):
        return None
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return None


def _entity_device_info(device_config):
    return {
        key: value
        for key, value in device_config.items()
        if key != CONF_NAME
    }


def _make_entity_id(platform, name):
    object_id = slugify(str(name).removeprefix("+")) or "virtual_entity"
    return f'{platform}.{object_id}'


def _diagnostic_source_entities(entity):
    """Collect every explicit external source used by a virtual entity."""
    sources = []
    presence = entity.get(CONF_LOCAL_PRESENCE)
    if isinstance(presence, Mapping) and isinstance(presence.get("wifi_entities"), list):
        sources.extend(source for source in presence["wifi_entities"] if isinstance(source, str))
    for source_entity_id in entity.get(CONF_SOURCE_ENTITIES, []):
        if isinstance(source_entity_id, str):
            sources.append(source_entity_id)
    for source_group in (CONF_TEMPLATE_SOURCES, CONF_ATTRIBUTE_SOURCES):
        for source in _as_dict(entity.get(source_group), source_group).values():
            if isinstance(source, Mapping) and isinstance(source.get(ATTR_ENTITY_ID), str):
                sources.append(source[ATTR_ENTITY_ID])
    source_entity_id = entity.get("source_entity")
    if isinstance(source_entity_id, str):
        sources.append(source_entity_id)
    polygon = entity.get(CONF_POLYGONAL_ZONE)
    if isinstance(polygon, Mapping):
        anchors = polygon.get(CONF_POLYGON_ESPRESENSE_ANCHORS)
        if isinstance(anchors, Mapping):
            sources.extend(
                entity_id for entity_id in anchors if isinstance(entity_id, str)
            )
    event_hooks = entity.get(CONF_EVENT_HOOKS, [])
    if isinstance(event_hooks, list):
        for hook in event_hooks:
            if not isinstance(hook, Mapping) or hook.get("trigger") != "state":
                continue
            hook_entity_ids = hook.get(ATTR_ENTITY_ID, [])
            if isinstance(hook_entity_ids, str):
                hook_entity_ids = [hook_entity_ids]
            if isinstance(hook_entity_ids, list):
                sources.extend(
                    source_entity_id
                    for source_entity_id in hook_entity_ids
                    if isinstance(source_entity_id, str)
                )
    return list(dict.fromkeys(sources))


def _diagnostic_configuration(entity, platform):
    """Return a serializable summary of the virtual entity's configuration."""
    configuration = {
        "platform": platform,
        "initial_value": entity.get(CONF_INITIAL_VALUE),
        "persistent": entity.get(CONF_PERSISTENT),
        "value_template": entity.get(CONF_VALUE_TEMPLATE),
        "availability_template": entity.get(CONF_AVAILABILITY_TEMPLATE),
        "source_entities": _diagnostic_source_entities(entity),
        "template_sources": copy.deepcopy(entity.get(CONF_TEMPLATE_SOURCES, {})),
        "attribute_sources": copy.deepcopy(entity.get(CONF_ATTRIBUTE_SOURCES, {})),
        "attribute_templates": copy.deepcopy(entity.get(CONF_ATTRIBUTE_TEMPLATES, {})),
        "native_templates": copy.deepcopy(entity.get(CONF_NATIVE_TEMPLATES, {})),
        "command_actions": copy.deepcopy(entity.get(CONF_COMMAND_ACTIONS, {})),
        "attributes": copy.deepcopy(entity.get(CONF_ATTRIBUTES, {})),
        "event_hooks": copy.deepcopy(entity.get(CONF_EVENT_HOOKS, [])),
    }
    if platform == "light":
        configuration.update({
            key: entity.get(key, default)
            for key, default in LIGHT_COMMAND_OPTIONS.items()
        })
    polygon = entity.get(CONF_POLYGONAL_ZONE)
    if isinstance(polygon, Mapping):
        configuration[CONF_POLYGONAL_ZONE] = {
            "inline_geojson": bool(polygon.get(CONF_POLYGON_GEOJSON)),
            CONF_POLYGON_FILES: copy.deepcopy(polygon.get(CONF_POLYGON_FILES, [])),
            CONF_POLYGON_PERSON_ENTITY: polygon.get(CONF_POLYGON_PERSON_ENTITY),
            CONF_POLYGON_STRATEGY: polygon.get(CONF_POLYGON_STRATEGY, "majority"),
            CONF_POLYGON_DISTANCE_METERS: polygon.get(
                CONF_POLYGON_DISTANCE_METERS,
                300,
            ),
            CONF_POLYGON_AWAY_STATE: polygon.get(CONF_POLYGON_AWAY_STATE, "not_home"),
            CONF_POLYGON_TRACKER_RULES: copy.deepcopy(
                polygon.get(CONF_POLYGON_TRACKER_RULES, {}),
            ),
            CONF_POLYGON_ESPRESENSE_ANCHORS: copy.deepcopy(
                polygon.get(CONF_POLYGON_ESPRESENSE_ANCHORS, {}),
            ),
        }
    dawarich = entity.get(CONF_DAWARICH)
    if isinstance(dawarich, Mapping):
        configuration[CONF_DAWARICH] = {
            "configured": True,
            "mode": "family" if dawarich.get(CONF_DAWARICH_MEMBER) or dawarich.get(CONF_DAWARICH_PERSON_ENTITY) else "own",
            CONF_DAWARICH_POLL_INTERVAL: dawarich.get(CONF_DAWARICH_POLL_INTERVAL, 60),
            CONF_DAWARICH_HISTORY_LIMIT: dawarich.get(CONF_DAWARICH_HISTORY_LIMIT, 10),
        }
    # Diagnostic entities are persisted in the recorder too.  Keep their
    # useful shape but never let an unusually large action/template payload
    # exceed Home Assistant's 16 KiB state-attribute limit.
    encoded = json.dumps(configuration, default=str, ensure_ascii=False).encode()
    if len(encoded) <= MAX_DIAGNOSTIC_CONFIGURATION_BYTES:
        return configuration
    compact = {
        "platform": configuration["platform"],
        "initial_value": configuration["initial_value"],
        "persistent": configuration["persistent"],
        "source_entities": configuration["source_entities"],
        "configuration_truncated": True,
    }
    for key in (
        "value_template", "availability_template", "template_sources",
        "attribute_sources", "attribute_templates", "native_templates",
        "command_actions", "attributes", "event_hooks", CONF_POLYGONAL_ZONE,
    ):
        value = configuration.get(key)
        if value in (None, {}, []):
            compact[key] = value
            continue
        preview = json.dumps(value, default=str, ensure_ascii=False)
        compact[key] = preview[:512] + ("…" if len(preview) > 512 else "")
    return compact


def _diagnostic_source_name(hass, entity_id):
    """Return a readable source name without depending on the registry."""
    state = hass.states.get(entity_id)
    if state is not None:
        friendly_name = state.attributes.get(ATTR_FRIENDLY_NAME)
        if isinstance(friendly_name, str) and friendly_name.strip():
            return friendly_name
    return entity_id.split(".", 1)[-1].replace("_", " ").title()


def _make_unique_id():
    return f'{uuid.uuid4()}.{COMPONENT_DOMAIN}'


def make_entity_key():
    return str(uuid.uuid4())


def _make_legacy_entity_key(device_name, index, platform, name):
    return json.dumps([device_name, index, platform, name], separators=(",", ":"))


def _entity_id_matches_platform(entity_id, platform):
    if not entity_id:
        return True
    if not isinstance(entity_id, str):
        return False
    try:
        normalized = cv.entity_id(entity_id)
    except vol.Invalid:
        return False
    return normalized.split(".", 1)[0] == platform


def _platform_entity_validator(platform):
    """Load platform normalization and validation hooks for persisted data."""
    module = import_module(f".{platform}", __package__)
    schema = getattr(module, f"{platform.upper()}_SCHEMA", None) or module.ENTITY_SCHEMA
    return (
        schema,
        getattr(module, "normalize_domain_options", None),
        getattr(module, "validate_domain_options", None),
    )


def _validate_stored_platform_entity(
    schema,
    normalize_domain_options,
    validate_domain_options,
    entity,
):
    """Normalize and validate one stored entity without blocking setup."""
    try:
        normalized_entity = (
            normalize_domain_options(entity)
            if normalize_domain_options is not None
            else entity
        )
        validated_entity = schema(normalized_entity)
        if validate_domain_options is not None:
            validate_domain_options(validated_entity)
    except (OverflowError, TypeError, ValueError, vol.Invalid) as err:
        return None, err
    return normalized_entity, None


def _pop_entity_meta(meta_data, entity_key, name, platform):
    """Return matching meta data from either the current or legacy layout."""
    if entity_key in meta_data:
        values = meta_data[entity_key]
        if isinstance(values, Mapping) and _entity_id_matches_platform(values.get(ATTR_ENTITY_ID), platform):
            return dict(meta_data.pop(entity_key))

    values = meta_data.get(name)
    if isinstance(values, Mapping) and _entity_id_matches_platform(values.get(ATTR_ENTITY_ID), platform):
        return dict(meta_data.pop(name))

    return {}


def _make_suffix(platform, device_class):
    """Make a suitable suffix for an unnamed entity.

    Binary sensors, covers and sensors have a class so we append that,
    everything else gets left as-is.
    """
    if platform in [Platform.BINARY_SENSOR, Platform.COVER, Platform.SENSOR]:
        if device_class is None:
            return platform
        else:
            return f"{device_class}"
    return ""


class BlendedCfg:
    """Helper class to get at Virtual configuration options.

    Reads UI-managed devices from config entry options.
    """

    def __init__(self, hass, flow_data, options=None, config_entry=None):
        self._hass = hass
        self._group_name = flow_data[ATTR_GROUP_NAME]
        self._options = options or {}
        self._config_entry = config_entry

        self._meta_data = {}
        self._orphaned_entities = {}
        self._devices = []
        self._entities = {}
        self._repaired_entity_keys = {}

    @property
    def repaired_entity_keys(self):
        """Identity keys derived for keyless or duplicate legacy entities."""
        return self._repaired_entity_keys

    def options_with_repaired_entity_keys(self):
        """Return options with derived keys persisted, or None if nothing changes.

        Index-derived legacy keys shift when an earlier entity is deleted, so
        they must be stored once to keep unique IDs stable. Idempotent.
        """
        if not self._repaired_entity_keys:
            return None
        options = copy.deepcopy(dict(self._options))
        devices = options.get(ATTR_DEVICES)
        if not isinstance(devices, dict):
            return None
        changed = False
        for device_key, repaired in self._repaired_entity_keys.items():
            entities = devices.get(device_key)
            if not isinstance(entities, list):
                continue
            for index, entity_key in repaired.items():
                if index < len(entities) and isinstance(entities[index], dict):
                    if entities[index].get(ATTR_ENTITY_KEY) != entity_key:
                        entities[index][ATTR_ENTITY_KEY] = entity_key
                        changed = True
        return options if changed else None

    def _reserve_entity_id(self, platform, entity_id, unique_id):
        """Reserve an entity registry id before platform setup can race."""
        if self._config_entry is None:
            return entity_id

        registry = er.async_get(self._hass)
        current_entity_id = registry.async_get_entity_id(
            platform,
            COMPONENT_DOMAIN,
            unique_id,
        )
        if current_entity_id is not None:
            current_entry = registry.async_get(current_entity_id)
            if (
                current_entry is not None
                and current_entry.config_entry_id != self._config_entry.entry_id
            ):
                return None
            if current_entity_id == entity_id:
                return current_entity_id
            try:
                return registry.async_update_entity(
                    current_entity_id,
                    new_entity_id=entity_id,
                ).entity_id
            except ValueError as err:
                _LOGGER.warning(
                    "Unable to restore configured entity id %s for %s: %s",
                    entity_id,
                    current_entity_id,
                    err,
                )
                return current_entity_id

        entity_entry = registry.async_get_or_create(
            platform,
            COMPONENT_DOMAIN,
            unique_id,
            suggested_object_id=entity_id.split(".", 1)[1],
            config_entry=self._config_entry,
        )
        return entity_entry.entity_id

    def _append_companion_entities(self, entity, platform):
        """Add functional companions such as battery, map, cost and controls."""
        if self._config_entry is None:
            return

        entity_id = entity[ATTR_ENTITY_ID]
        unique_id = entity[ATTR_UNIQUE_ID]
        device_id = entity[ATTR_DEVICE_ID]
        object_id = entity_id.split(".", 1)[1]
        if platform == "camera" and entity.get(CONF_ONVIF_PATROL_TARGET):
            patrol_uid = f"{unique_id}{DIAGNOSTIC_UNIQUE_ID_MARKER}patrol"
            self.entities.setdefault("switch", []).append({
                **_entity_device_info({
                    key: entity[key] for key in (
                        ATTR_DEVICE_ID, CONF_MANUFACTURER, CONF_MODEL,
                        CONF_SW_VERSION, CONF_HW_VERSION, CONF_SERIAL_NUMBER,
                        CONF_CONFIGURATION_URL, CONF_SUGGESTED_AREA, CONF_VIA_DEVICE_ID,
                    ) if key in entity
                }),
                CONF_NAME: f"{entity[CONF_NAME]} - Patrol",
                ATTR_ENTITY_ID: self._reserve_entity_id(
                    "switch", f"switch.{object_id}_patrol", patrol_uid,
                ),
                ATTR_UNIQUE_ID: patrol_uid,
                ATTR_DEVICE_ID: device_id,
                CONF_INITIAL_VALUE: "off",
                CONF_INITIAL_AVAILABILITY: True,
                CONF_PERSISTENT: False,
                CONF_ICON: "mdi:cctv",
                CONF_SOURCE_ENTITIES: [entity_id],
                CONF_VALUE_TEMPLATE: (
                    "{{ state_attr(" + repr(entity_id) + ", 'patrol_running') == true }}"
                ),
                CONF_AVAILABILITY_TEMPLATE: (
                    "{{ states(" + repr(entity_id) + ") not in ['unknown', 'unavailable'] }}"
                ),
                CONF_COMMAND_ACTIONS: {
                    command: {
                        "optimistic": False,
                        "sequence": [{
                            "action": f"virtual_layer.{service}_camera_patrol",
                            "target": {ATTR_ENTITY_ID: entity_id},
                        }],
                    }
                    for command, service in (("turn_on", "start"), ("turn_off", "stop"))
                },
                CONF_ATTRIBUTES: {"virtual_entity_id": entity_id},
            })
        source_entities = _diagnostic_source_entities(entity)
        if platform == "camera" and entity.get(CONF_FRIGATE_MODE_SELECT):
            mode_config = frigate_mode_select_config(self._hass, source_entities)
            if mode_config is not None:
                mode_uid = f"{unique_id}{DIAGNOSTIC_UNIQUE_ID_MARKER}frigate_mode"
                self.entities.setdefault("select", []).append({
                    **_entity_device_info({
                        key: entity[key] for key in (
                            ATTR_DEVICE_ID, CONF_MANUFACTURER, CONF_MODEL,
                            CONF_SW_VERSION, CONF_HW_VERSION, CONF_SERIAL_NUMBER,
                            CONF_CONFIGURATION_URL, CONF_SUGGESTED_AREA, CONF_VIA_DEVICE_ID,
                        ) if key in entity
                    }),
                    **mode_config,
                    CONF_NAME: f"{entity[CONF_NAME]} - Frigate mode",
                    ATTR_ENTITY_ID: self._reserve_entity_id(
                        "select", f"select.{object_id}_frigate_mode", mode_uid,
                    ),
                    ATTR_UNIQUE_ID: mode_uid,
                    ATTR_DEVICE_ID: device_id,
                    CONF_ICON: "mdi:cctv",
                    CONF_ATTRIBUTES: {"virtual_entity_id": entity_id},
                })
        sensor_entities = self._entities.setdefault("sensor", [])
        if platform == "sensor" and entity.get("utility_meter_enabled"):
            cost_uid = f"{unique_id}{DIAGNOSTIC_UNIQUE_ID_MARKER}cost"
            cost_id = self._reserve_entity_id("sensor", f"{entity_id}_cost", cost_uid)
            sensor_entities.append({
                CONF_NAME: f"{entity[CONF_NAME]} Cost",
                ATTR_ENTITY_ID: cost_id, ATTR_UNIQUE_ID: cost_uid,
                ATTR_DEVICE_ID: device_id,
                CONF_INITIAL_VALUE: "0", CONF_INITIAL_AVAILABILITY: True,
                CONF_PERSISTENT: False, CONF_CLASS: "monetary",
                "state_class": "total",
                CONF_UNIT_OF_MEASUREMENT: entity.get("utility_meter_currency", "KRW").upper(),
                CONF_SOURCE_ENTITIES: [entity_id],
                CONF_VALUE_TEMPLATE: "{{ state_attr(" + repr(entity_id) + ", 'cost') | float(none) }}",
                CONF_NATIVE_TEMPLATES: {"last_reset": "{{ state_attr(" + repr(entity_id) + ", 'last_reset') }}"},
            })
            comparison_sources = entity.get(CONF_SOURCE_ENTITIES, [])
            comparison_source = (
                comparison_sources[0]
                if isinstance(comparison_sources, list) and comparison_sources
                else ""
            )
            source_state = self._hass.states.get(comparison_source)
            comparison_class = entity.get(CONF_CLASS) or (
                source_state.attributes.get("device_class") if source_state else None
            )
            comparison_unit = entity.get(CONF_UNIT_OF_MEASUREMENT) or (
                source_state.attributes.get("unit_of_measurement") if source_state else None
            )

            def append_meter_companion(suffix, name, attribute, reference):
                comparison_uid = f"{unique_id}{DIAGNOSTIC_UNIQUE_ID_MARKER}{suffix}"
                comparison_id = self._reserve_entity_id(
                    "sensor", f"{entity_id}_{suffix}", comparison_uid
                )
                comparison = {
                    CONF_NAME: f"{entity[CONF_NAME]} {name}",
                    ATTR_ENTITY_ID: comparison_id, ATTR_UNIQUE_ID: comparison_uid,
                    ATTR_DEVICE_ID: device_id,
                    CONF_INITIAL_VALUE: "unknown", CONF_INITIAL_AVAILABILITY: True,
                    CONF_PERSISTENT: False,
                    CONF_SOURCE_ENTITIES: [entity_id],
                    CONF_VALUE_TEMPLATE: (
                        "{{ state_attr(" + repr(entity_id) + ", "
                        + repr(attribute) + ") | float(none) }}"
                    ),
                    CONF_ATTRIBUTES: {"comparison_reference": reference},
                    CONF_NATIVE_TEMPLATES: {
                        "native_unit_of_measurement": "{{ state_attr(" + repr(entity_id) + ", 'unit_of_measurement') }}",
                        "device_class": "{{ state_attr(" + repr(entity_id) + ", 'device_class') }}",
                    },
                }
                # Legacy records may have neither class nor unit. Never pass a
                # null through the sensor schema; the parent still exposes its
                # live unit in the comparison reference attributes.
                if isinstance(comparison_class, str) and comparison_class:
                    comparison[CONF_CLASS] = comparison_class
                if isinstance(comparison_unit, str) and comparison_unit:
                    comparison[CONF_UNIT_OF_MEASUREMENT] = comparison_unit
                sensor_entities.append(comparison)

            if entity.get("utility_meter_compare_previous_month"):
                append_meter_companion(
                    "last_month_same_time",
                    "Last Month Same Time",
                    "last_month_same_time_usage",
                    "last_month_same_local_time",
                )
            if entity.get("utility_meter_compare_previous_period"):
                append_meter_companion(
                    "last_period",
                    "Last Period",
                    "last_period",
                    "last_completed_period",
                )
                append_meter_companion(
                    "previous_period_same_time",
                    "Previous Period Same Time",
                    "previous_period_same_time_usage",
                    "previous_period_same_elapsed_time",
                )
            if entity.get("utility_meter_rolling_window_days"):
                append_meter_companion(
                    "rolling_window",
                    "Rolling Window",
                    "rolling_window_usage",
                    "rolling_calendar_days",
                )
                append_meter_companion(
                    "previous_rolling_window",
                    "Previous Rolling Window",
                    "previous_rolling_window_usage",
                    "previous_rolling_calendar_days",
                )
        if platform in ("sensor", "binary_sensor"):
            # Build from configuration, not startup ordering or a restored state.
            # Existing UI entries receive the same companion on their next load.
            attributes = dict(entity.get(CONF_ATTRIBUTES, {}))
            attributes["friendly_name"] = entity[CONF_NAME]
            device_class = entity.get(CONF_CLASS) or attributes.get("device_class")
            metadata_valid = device_class is None or isinstance(device_class, str)
            attributes["device_class"] = device_class
            unit = entity.get(CONF_UNIT_OF_MEASUREMENT) or attributes.get("unit_of_measurement")
            metadata_valid = metadata_valid and (unit is None or isinstance(unit, str))
            if not unit and metadata_valid:
                unit = UNITS_OF_MEASUREMENT.get(device_class)
            attributes["unit_of_measurement"] = unit
            snapshot = State(entity_id, str(entity.get(CONF_INITIAL_VALUE, "unknown")), attributes)
            if platform == "sensor" and not device_class and aq_options.infer_quantity(snapshot) is None:
                source_states = [self._hass.states.get(source) for source in source_entities]
                quantities = {aq_options.infer_quantity(state) if state else None for state in source_states}
                if len(quantities) == 1 and None not in quantities:
                    # Generic composite names can still represent an unambiguous
                    # pollutant. Do not override a declared parent device class.
                    quantity = next(iter(quantities))
                    attributes["friendly_name"] = quantity
                    snapshot = State(entity_id, snapshot.state, attributes)
            recipe = None
            try:
                if CONF_AIR_QUALITY_LOGIC in entity:
                    recipe = aq_options.rebind_combined(entity[CONF_AIR_QUALITY_LOGIC], entity_id)
            except (TypeError, ValueError, vol.Invalid):
                pass
            eligible = (aq_options.is_air_quality_binary(snapshot) if platform == "binary_sensor"
                        else aq_options.infer_quantity(snapshot) is not None)
            if recipe is not None or (metadata_valid and eligible):
                recipe = recipe or aq_options.automatic_recipe([entity_id], [snapshot])
                companion_unique_id = f"{unique_id}{DIAGNOSTIC_UNIQUE_ID_MARKER}aqi"
                registry = er.async_get(self._hass)
                previous_id = registry.async_get_entity_id("sensor", COMPONENT_DOMAIN, companion_unique_id)
                previous_entry = registry.async_get(previous_id) if previous_id else None
                if previous_entry and previous_entry.config_entry_id != self._config_entry.entry_id:
                    previous_entry = None
                    previous_id = None
                companion_id = self._reserve_entity_id(
                    "air_quality", f"air_quality.{object_id}_aqi", companion_unique_id,
                )
                if companion_id is not None:
                    if previous_entry:
                        registry.async_update_entity(companion_id, name=previous_entry.name,
                            icon=previous_entry.icon, disabled_by=previous_entry.disabled_by,
                            hidden_by=previous_entry.hidden_by)
                    source_fallback = (
                        CONF_AIR_QUALITY_LOGIC not in entity
                        or (recipe.get("mode") == "automatic" and not recipe.get("measurements"))
                    )
                    fallback_sources = source_entities if source_fallback else []
                    self._entities.setdefault("air_quality", []).append({
                        **{key: entity[key] for key in (
                            CONF_MANUFACTURER, CONF_MODEL, CONF_SW_VERSION,
                            CONF_HW_VERSION, CONF_SERIAL_NUMBER, CONF_CONFIGURATION_URL,
                            CONF_SUGGESTED_AREA, CONF_VIA_DEVICE_ID,
                        ) if key in entity},
                        CONF_NAME: f"{entity[CONF_NAME]} AQ",
                        ATTR_ENTITY_ID: companion_id,
                        ATTR_UNIQUE_ID: companion_unique_id,
                        ATTR_DEVICE_ID: device_id,
                        CONF_INITIAL_VALUE: "unknown",
                        CONF_INITIAL_AVAILABILITY: True,
                        CONF_PERSISTENT: True,
                        "_aq_previous_entity_id": previous_id,
                        CONF_SOURCE_ENTITIES: list(dict.fromkeys([
                            *recipe.get("sources", [entity_id]), *fallback_sources,
                            *(source_entities if platform == "binary_sensor" else []),
                        ])),
                        "_air_quality_fallback_sources": fallback_sources,
                        "_air_quality_binary_sources": source_entities if platform == "binary_sensor" else [],
                        "_air_quality_fallback_quantity": aq_options.infer_quantity(snapshot),
                        CONF_VALUE_TEMPLATE: aq_options.generate(recipe),
                        CONF_NATIVE_TEMPLATES: {"air_quality": aq_options.generate(recipe)},
                        CONF_ICON: "mdi:air-filter",
                        CONF_ATTRIBUTES: {
                            "virtual_entity_id": entity_id,
                            "source_entity_id": entity_id,
                            "sensor_type": "matter_air_quality",
                            "air_quality_logic": recipe,
                        },
                    })
                    bridge_uid = f"{unique_id}{DIAGNOSTIC_UNIQUE_ID_MARKER}aqim"
                    bridge_id = self._reserve_entity_id("sensor", f"sensor.{object_id}_aqim", bridge_uid)
                    if bridge_id is not None:
                        sensor_entities.append({
                            **{key: entity[key] for key in (
                                CONF_MANUFACTURER, CONF_MODEL, CONF_SW_VERSION, CONF_HW_VERSION,
                                CONF_SERIAL_NUMBER, CONF_CONFIGURATION_URL, CONF_SUGGESTED_AREA,
                                CONF_VIA_DEVICE_ID,
                            ) if key in entity},
                            CONF_NAME: f"{entity[CONF_NAME]} AQIM",
                            ATTR_ENTITY_ID: bridge_id, ATTR_UNIQUE_ID: bridge_uid,
                            ATTR_DEVICE_ID: device_id, CONF_INITIAL_VALUE: "unknown",
                            CONF_INITIAL_AVAILABILITY: True, CONF_PERSISTENT: True,
                            CONF_SOURCE_ENTITIES: [companion_id], CONF_ICON: "mdi:air-filter",
                            CONF_VALUE_TEMPLATE: "{{ states(" + repr(companion_id) + ") }}",
                            CONF_ATTRIBUTES: {"virtual_entity_id": entity_id,
                                "source_entity_id": companion_id, "sensor_type": "matter_air_quality"},
                        })
        if platform == "air_quality":
            # matterbridge-hass consumes sensor states, not air_quality domain
            # attributes. Keep this categorical: numeric 0..6 is interpreted
            # by that plugin as an AQI score, not as the Matter enum.
            bridge_unique_id = f"{unique_id}{DIAGNOSTIC_UNIQUE_ID_MARKER}air_quality"
            bridge_entity_id = self._reserve_entity_id(
                "sensor", f"sensor.{object_id}_air_quality", bridge_unique_id,
            )
            sensor_entities.append({
                **{key: entity[key] for key in (
                    ATTR_DEVICE_ID, CONF_MANUFACTURER, CONF_MODEL, CONF_SW_VERSION,
                    CONF_HW_VERSION, CONF_SERIAL_NUMBER, CONF_CONFIGURATION_URL,
                    CONF_SUGGESTED_AREA, CONF_VIA_DEVICE_ID,
                ) if key in entity},
                CONF_NAME: f"{entity[CONF_NAME]} - Air Quality",
                ATTR_ENTITY_ID: bridge_entity_id,
                ATTR_UNIQUE_ID: bridge_unique_id,
                ATTR_DEVICE_ID: device_id,
                CONF_INITIAL_VALUE: "unknown",
                CONF_INITIAL_AVAILABILITY: True,
                CONF_PERSISTENT: True,
                CONF_SOURCE_ENTITIES: [entity_id],
                CONF_VALUE_TEMPLATE: (
                    "{% set grade = states(" + repr(entity_id) + ") %}"
                    "{{ grade if grade in ['good', 'fair', 'moderate', 'poor', "
                    "'very_poor', 'extremely_poor'] else 'unknown' }}"
                ),
                CONF_ATTRIBUTES: {
                    "virtual_entity_id": entity_id,
                    "sensor_type": "matter_air_quality",
                },
                CONF_ICON: "mdi:air-filter",
            })
            recipe = entity.get(CONF_AIR_QUALITY_LOGIC, {})
            bridge_sensor = sensor_entities[-1]
            if isinstance(recipe, Mapping) and recipe.get("mode") == "automatic" and recipe.get("per_source") is True:
                try:
                    recipe = aq_options.normalize(recipe)
                except (TypeError, ValueError, vol.Invalid):
                    recipe = {"sources": []}
                for source_id in recipe["sources"]:
                    source_key = source_id.replace(".", "_")
                    child_unique_id = f"{unique_id}{DIAGNOSTIC_UNIQUE_ID_MARKER}air_quality_{source_id}"
                    child_id = self._reserve_entity_id(
                        "sensor", f"sensor.{object_id}_{source_key}_air_quality", child_unique_id,
                    )
                    child_recipe = {"mode": "automatic", "sources": [source_id], "measurements": [
                        item for item in recipe.get("measurements", []) if item["sources"] == [source_id]
                    ]}
                    sensor_entities.append({
                        **bridge_sensor,
                        CONF_NAME: f"{entity[CONF_NAME]} - {_diagnostic_source_name(self._hass, source_id)} - Air Quality",
                        ATTR_ENTITY_ID: child_id,
                        ATTR_UNIQUE_ID: child_unique_id,
                        CONF_SOURCE_ENTITIES: [source_id],
                        CONF_VALUE_TEMPLATE: aq_options.generate(child_recipe),
                        CONF_ATTRIBUTES: {
                            "virtual_entity_id": entity_id,
                            "source_entity_id": source_id,
                            "sensor_type": "matter_air_quality",
                            "air_quality_logic": child_recipe,
                        },
                    })
        if platform == "vacuum" and entity.get("battery_level") is not None:
            battery_unique_id = (
                f"{unique_id}{DIAGNOSTIC_UNIQUE_ID_MARKER}battery"
            )
            battery_entity_id = self._reserve_entity_id(
                "sensor",
                f"sensor.{object_id}_battery",
                battery_unique_id,
            )
            sensor_entities.append({
                CONF_NAME: f"{entity[CONF_NAME]} - Battery",
                ATTR_ENTITY_ID: battery_entity_id,
                ATTR_UNIQUE_ID: battery_unique_id,
                ATTR_DEVICE_ID: device_id,
                CONF_INITIAL_VALUE: entity["battery_level"],
                CONF_INITIAL_AVAILABILITY: True,
                CONF_PERSISTENT: False,
                CONF_CLASS: "battery",
                "state_class": "measurement",
                CONF_UNIT_OF_MEASUREMENT: PERCENTAGE,
                CONF_SOURCE_ENTITIES: [entity_id],
                CONF_VALUE_TEMPLATE: (
                    "{{ state_attr(" + repr(entity_id) + ", 'battery_level') }}"
                ),
                CONF_ATTRIBUTES: {
                    "virtual_entity_id": entity_id,
                    "sensor_type": "battery",
                },
                CONF_ICON: "mdi:battery",
                **_entity_device_info({
                    key: entity[key]
                    for key in (
                        ATTR_DEVICE_ID,
                        CONF_MANUFACTURER,
                        CONF_MODEL,
                        CONF_SW_VERSION,
                        CONF_HW_VERSION,
                        CONF_SERIAL_NUMBER,
                        CONF_CONFIGURATION_URL,
                        CONF_SUGGESTED_AREA,
                        CONF_VIA_DEVICE_ID,
                    )
                    if key in entity
                }),
            })
        if platform == "device_tracker" and isinstance(
            entity.get(CONF_POLYGONAL_ZONE),
            Mapping,
        ):
            image_entities = self._entities.setdefault("image", [])
            map_unique_id = f"{unique_id}{DIAGNOSTIC_UNIQUE_ID_MARKER}map"
            map_entity_id = self._reserve_entity_id(
                "image",
                f"image.{object_id}_map",
                map_unique_id,
            )
            image_entities.append({
                CONF_NAME: f"{entity[CONF_NAME]} - Polygon Map",
                ATTR_ENTITY_ID: map_entity_id,
                ATTR_UNIQUE_ID: map_unique_id,
                ATTR_DEVICE_ID: device_id,
                CONF_INITIAL_VALUE: "unknown",
                CONF_INITIAL_AVAILABILITY: True,
                CONF_PERSISTENT: False,
                CONF_SOURCE_ENTITIES: [entity_id],
                CONF_ATTRIBUTES: {
                    "virtual_entity_id": entity_id,
                    "image_type": "polygon_map",
                },
                CONF_ICON: "mdi:map-outline",
                "content_type": "image/svg+xml",
                CONF_POLYGONAL_ZONE: copy.deepcopy(entity[CONF_POLYGONAL_ZONE]),
                **_entity_device_info({
                    key: entity[key]
                    for key in (
                        ATTR_DEVICE_ID,
                        CONF_MANUFACTURER,
                        CONF_MODEL,
                        CONF_SW_VERSION,
                        CONF_HW_VERSION,
                        CONF_SERIAL_NUMBER,
                        CONF_CONFIGURATION_URL,
                        CONF_SUGGESTED_AREA,
                        CONF_VIA_DEVICE_ID,
                    )
                    if key in entity
                }),
            })

            zone_unique_id = f"{unique_id}{DIAGNOSTIC_UNIQUE_ID_MARKER}zone"
            zone_entity_id = self._reserve_entity_id(
                "sensor",
                f"sensor.{object_id}_zone",
                zone_unique_id,
            )
            sensor_entities.append({
                CONF_NAME: f"{entity[CONF_NAME]} - Polygon Zone",
                ATTR_ENTITY_ID: zone_entity_id,
                ATTR_UNIQUE_ID: zone_unique_id,
                ATTR_DEVICE_ID: device_id,
                CONF_INITIAL_VALUE: entity.get(CONF_INITIAL_VALUE, "not_home"),
                CONF_INITIAL_AVAILABILITY: True,
                CONF_PERSISTENT: False,
                CONF_SOURCE_ENTITIES: [entity_id],
                CONF_TEMPLATE_SOURCES: {
                    "source": {
                        ATTR_ENTITY_ID: entity_id,
                        CONF_ATTRIBUTE: "state",
                    },
                },
                CONF_VALUE_TEMPLATE: "{{ source }}",
                CONF_ATTRIBUTES: {
                    "virtual_entity_id": entity_id,
                    "sensor_type": "polygon_zone",
                },
                CONF_ICON: "mdi:vector-polygon",
                **_entity_device_info({
                    key: entity[key]
                    for key in (
                        ATTR_DEVICE_ID,
                        CONF_MANUFACTURER,
                        CONF_MODEL,
                        CONF_SW_VERSION,
                        CONF_HW_VERSION,
                        CONF_SERIAL_NUMBER,
                        CONF_CONFIGURATION_URL,
                        CONF_SUGGESTED_AREA,
                        CONF_VIA_DEVICE_ID,
                    )
                    if key in entity
                }),
            })

    async def async_load(self):
        meta_data = await _load_meta_data(self._hass, self._group_name)
        loaded_meta_data = copy.deepcopy(meta_data)
        devices = _as_dict(copy.deepcopy(self._options.get(ATTR_DEVICES, {})), "entry devices")
        device_attributes = _as_dict(
            copy.deepcopy(self._options.get(ATTR_DEVICE_ATTRIBUTES, {})),
            "entry device attributes",
        )
        changed = False
        seen_entity_keys = set()
        diagnostic_parents = []

        _LOGGER.debug(
            "Loaded %s metadata records and %s Devices for %s",
            len(meta_data),
            len(devices),
            self._group_name,
        )

        # Let's fix up the devices/entities
        for device_key, entities in devices.items():
            if not isinstance(entities, list):
                _LOGGER.warning(
                    "Skipping invalid entity list for device %s: expected list",
                    device_key,
                )
                changed = True
                continue
            device_config = _device_config_for_key(device_key, device_attributes)
            device_id = device_config[ATTR_DEVICE_ID]
            device_name = device_config[CONF_NAME]

            # Create device. One per all entities.
            self._devices.append(device_config)

            for index, entity in enumerate(entities):
                if not isinstance(entity, Mapping):
                    _LOGGER.warning(
                        "Skipping invalid entity config for device %s at index %s",
                        device_name,
                        index,
                    )
                    changed = True
                    continue
                if not isinstance(entity.get(CONF_PLATFORM), str):
                    _LOGGER.warning(
                        "Skipping invalid entity domain for device %s at index %s",
                        device_name, index,
                    )
                    changed = True
                    continue
                entity = _normalize_common_entity_config(
                    entity,
                    device_name,
                    index,
                )
                if not entity.get(CONF_PLATFORM):
                    _LOGGER.warning(
                        "Skipping entity config for device %s at index %s without a platform",
                        device_name,
                        index,
                    )
                    changed = True
                    continue

                platform = entity.pop(CONF_PLATFORM)
                if platform not in VIRTUAL_ENTITY_DOMAINS:
                    _LOGGER.warning(
                        "Skipping entity config for device %s at index %s with unsupported platform %s",
                        device_name,
                        index,
                        platform,
                    )
                    changed = True
                    continue
                entity_key = entity.pop(ATTR_ENTITY_KEY, None)
                if not isinstance(entity_key, str) or not entity_key:
                    entity_key = None
                    changed = True
                device_class = entity.get(CONF_CLASS, None)

                # Figure out the name. We use the one provided and if that isn't
                # there the device name and, optionally, the class.
                name = entity.get(CONF_NAME, None)
                if name is None:
                    name = f"{device_name} {_make_suffix(platform, device_class)}"
                if entity_key is None:
                    entity_key = _make_legacy_entity_key(device_name, index, platform, name)
                    self._repaired_entity_keys.setdefault(device_key, {})[index] = entity_key
                elif entity_key in seen_entity_keys:
                    _LOGGER.warning(
                        "Duplicate entity key %s for device %s at index %s; repairing metadata identity",
                        entity_key,
                        device_name,
                        index,
                    )
                    entity_key = _make_legacy_entity_key(device_name, index, platform, name)
                    self._repaired_entity_keys.setdefault(device_key, {})[index] = entity_key
                    changed = True
                seen_entity_keys.add(entity_key)

                # Look up unique id for this device. If not there this is a new
                # device.
                entity_meta = _pop_entity_meta(meta_data, entity_key, name, platform)
                unique_id = entity_meta.get(ATTR_UNIQUE_ID, None)
                if not isinstance(unique_id, str) or not unique_id:
                    _LOGGER.debug(f"creating {name}")
                    unique_id = _make_unique_id()
                    changed = True

                # Now copy over the entity id of the device. Not having this is a
                # bug.
                configured_entity_id = entity.get(ATTR_ENTITY_ID)
                entity_id = configured_entity_id or entity_meta.get(ATTR_ENTITY_ID)
                if not _entity_id_matches_platform(entity_id, platform):
                    _LOGGER.warning(
                        "Ignoring stale entity_id %s for %s because the platform is %s",
                        entity_id,
                        name,
                        platform,
                    )
                    entity_id = None
                    changed = True
                entity_id = entity_id or _make_entity_id(platform, name)
                if entity_id is None:
                    _LOGGER.info(f"problem creating {name}, no entity id")
                    continue

                # Add device entry
                if entity_meta and entity_meta.get(ATTR_DEVICE_ID, None) is None:
                    _LOGGER.info(f"problem creating {name}, no device id")
                    changed = True

                if entity_meta.get(ATTR_DEVICE_ID) != device_id:
                    changed = True

                if entity_meta.get(ATTR_ENTITY_ID) != entity_id:
                    changed = True

                entity_meta.update({
                    ATTR_UNIQUE_ID: unique_id,
                    ATTR_ENTITY_ID: entity_id,
                    ATTR_DEVICE_ID: device_id,
                    CONF_NAME: name,
                    CONF_PLATFORM: platform,
                })

                # Update the entity.
                entity.update({
                    CONF_NAME: _make_name(name),
                    ATTR_ENTITY_ID: entity_id,
                    ATTR_UNIQUE_ID: unique_id,
                    ATTR_DEVICE_ID: device_id,
                })
                entity.update(_entity_device_info(device_config))

                # Platform modules are imported lazily to validate historical
                # UI data. Only import off the event loop; Home Assistant
                # template schema validation itself needs the loop context.
                try:
                    (
                        schema,
                        normalize_domain_options,
                        validate_domain_options,
                    ) = await self._hass.async_add_executor_job(
                        _platform_entity_validator,
                        platform,
                    )
                except (AttributeError, ImportError, TypeError, ValueError):
                    schema = None
                    normalize_domain_options = None
                    validate_domain_options = None
                validated_entity, validation_error = (
                    (None, None)
                    if schema is None
                    else _validate_stored_platform_entity(
                        schema,
                        normalize_domain_options,
                        validate_domain_options,
                        entity,
                    )
                )
                if schema is None or validation_error is not None:
                    _LOGGER.warning(
                        "Skipping invalid %s entity for device %s at index %s; "
                        "the stored UI item remains available for repair or removal: %s",
                        platform,
                        device_name,
                        index,
                        validation_error or "platform schema is unavailable",
                    )
                    # Keep identity metadata so repairing the item through the
                    # UI does not produce a duplicate entity or device.
                    self._meta_data[entity_key] = entity_meta
                    continue
                entity = validated_entity

                reserved_entity_id = self._reserve_entity_id(
                    platform,
                    entity_id,
                    unique_id,
                )
                if reserved_entity_id is None:
                    _LOGGER.warning(
                        "Unique id %s belongs to another config entry; generating a new identity for %s",
                        unique_id,
                        name,
                    )
                    unique_id = _make_unique_id()
                    entity[ATTR_UNIQUE_ID] = unique_id
                    entity_meta[ATTR_UNIQUE_ID] = unique_id
                    reserved_entity_id = self._reserve_entity_id(
                        platform,
                        entity_id,
                        unique_id,
                    )
                    changed = True
                if reserved_entity_id != entity_id:
                    _LOGGER.warning(
                        "Entity id %s is already in use; assigned %s for %s",
                        entity_id,
                        reserved_entity_id,
                        name,
                    )
                    entity_id = reserved_entity_id
                    entity[ATTR_ENTITY_ID] = entity_id
                    entity_meta[ATTR_ENTITY_ID] = entity_id
                    changed = True

                _LOGGER.debug("Added virtual entity %s/%s", platform, entity_id)

                # Now store in the correct place. Move off temporary meta
                # data list.
                # _LOGGER.debug(f"entities={self._entities}")
                if platform not in self._entities:
                    self._entities[platform] = []
                self._entities[platform].append(entity)
                diagnostic_parents.append((entity, platform))
                self._meta_data.update({
                    entity_key: entity_meta
                })

        # Reserve every configured entity before generated companions so a
        # companion can never steal a later configured entity's explicit ID.
        for entity, platform in diagnostic_parents:
            entity[CONF_SOURCE_DIAGNOSTICS] = _diagnostic_configuration(entity, platform)
            self._append_companion_entities(entity, platform)

        # Snapshot targets before adding buttons: generated controls never
        # recursively receive another Debug button. Reserve user IDs first.
        if self._config_entry is not None:
            targets = [entity for records in self._entities.values() for entity in records]
            for entity in targets:
                target_id = entity[ATTR_ENTITY_ID]
                uid = f"{entity[ATTR_UNIQUE_ID]}{DIAGNOSTIC_UNIQUE_ID_MARKER}debug_button"
                self._entities.setdefault("button", []).append({
                    CONF_NAME: f"Debug - {entity[CONF_NAME]}",
                    ATTR_ENTITY_ID: self._reserve_entity_id(
                        "button", f"button.debug_{target_id.replace('.', '_')}", uid,
                    ),
                    ATTR_UNIQUE_ID: uid,
                    ATTR_DEVICE_ID: entity[ATTR_DEVICE_ID],
                    CONF_ICON: "mdi:bug-check",
                    CONF_DEBUG_TARGET: entity[ATTR_UNIQUE_ID],
                    CONF_ATTRIBUTES: {"virtual_entity_id": target_id},
                })

        # Create orphaned list. If we have anything here we need to update
        # the saved meta data.
        for switch, values in meta_data.items():
            if not isinstance(values, Mapping):
                changed = True
                continue
            values = dict(values)
            values[CONF_NAME] = switch
            orphan_key = values.get(ATTR_UNIQUE_ID)
            if not isinstance(orphan_key, str) or not orphan_key:
                orphan_key = str(switch)
                changed = True
            self._orphaned_entities.update({
                orphan_key: values
            })
            changed = True

        # Make sure changes are kept.
        # Rewrite only when the stored identities actually differ.
        if changed and self._meta_data != loaded_meta_data:
            await _save_meta_data(self._hass, self._group_name, self._meta_data)

        _LOGGER.debug(
            "Loaded %s Devices, %s entity domains, and %s orphaned entities",
            len(self._devices),
            len(self._entities),
            len(self._orphaned_entities),
        )

    async def async_delete(self):
        _LOGGER.debug(f"deleting {self._group_name}")
        await _delete_meta_data(self._hass, self._group_name)

    @property
    def devices(self):
        return self._devices

    @property
    def entities(self):
        return self._entities

    @property
    def orphaned_entities(self):
        return self._orphaned_entities

    @property
    def binary_sensor_config(self):
        return self._entities.get(Platform.BINARY_SENSOR, [])

    @property
    def sensor_config(self):
        return self._entities.get(Platform.SENSOR, [])

    @property
    def switch_config(self):
        return self._entities.get(Platform.SWITCH, [])
