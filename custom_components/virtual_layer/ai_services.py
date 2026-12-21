"""Admin-only, UI-equivalent entity configuration services."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Mapping

import voluptuous as vol
from homeassistant.core import SupportsResponse, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError, Unauthorized
from homeassistant.helpers import config_validation as cv

from . import ai_discovery as discovery
from . import ai_llm
from . import config_flow as flow
from .const import (
    ATTR_ENTITY_KEY,
    ATTR_UNIQUE_ID,
    COMPONENT_DOMAIN,
    CONF_ALARM_CODE,
    CONF_AUTO_HELPER,
    VIRTUAL_ENTITY_DOMAINS,
)

_LOGGER = logging.getLogger(__name__)

# Service payloads come from AI agents/automations: bound them before the
# options-flow pipeline flattens and validates them.
MAX_OPTIONS_BYTES = 64 * 1024
MAX_SOURCE_ENTITIES = 64
MAX_NAME_LENGTH = 255
# Integration-owned identity/profile keys are never caller-editable: a
# caller-supplied entity_key/unique_id could clone another entity's identity.
_RESERVED_OPTION_KEYS = frozenset({ATTR_ENTITY_KEY, ATTR_UNIQUE_ID, CONF_AUTO_HELPER})


def _error(key):
    return ServiceValidationError(translation_domain=COMPONENT_DOMAIN, translation_key=key)


def _entries(hass, entry_id=None):
    return [entry for entry in hass.config_entries.async_entries(COMPONENT_DOMAIN)
            if not entry.data.get("geojson_group") and not entry.data.get("presence_fusion")
            and (entry_id is None or entry.entry_id == entry_id)]


def _records(entry):
    for device, records in flow._options_devices(entry.options).items():
        for index, record in enumerate(flow._entity_list_or_empty(records)):
            if isinstance(record, Mapping):
                yield device, index, record


def _find(entries, data):
    if not data.get("entity_key") and not data.get("entity_id"):
        raise _error("entity_not_found")
    matches = [(entry, device, index, record)
               for entry in entries for device, index, record in _records(entry)
               if (not data.get("entity_key") or record.get(ATTR_ENTITY_KEY) == data["entity_key"])
               and (not data.get("entity_id") or flow._virtual_entity_id(record) == data["entity_id"])]
    if not matches:
        raise _error("entity_not_found")
    if len(matches) > 1:
        raise _error("ambiguous_entity")
    return matches[0]


def _submitted_options(data):
    options = data.get("options", {})
    try:
        size = len(json.dumps(options, allow_nan=False))
    except (TypeError, ValueError, RecursionError) as err:
        raise _error("invalid_json") from err
    if size > MAX_OPTIONS_BYTES:
        raise _error("payload_too_large")
    submitted = flow._flatten_entity_form_sections(options)
    for key in _RESERVED_OPTION_KEYS:
        submitted.pop(key, None)
    return submitted


def _reference(hass, sources, platform):
    if not sources:
        return {}
    try:
        return flow._reference_entity_defaults(hass, sources, platform, (platform,))
    except flow.InvalidEntityReference:
        # As in the UI, valid unloaded sources can still be configured.
        return {}


_SECRET_KEY_PARTS = ("password", "api_key", "token", "secret", CONF_ALARM_CODE)


def redact_secrets(value, depth=0):
    """Return a JSON-safe copy without credentials (for AI-visible previews)."""
    if depth > 12:
        return None
    if isinstance(value, Mapping):
        return {
            str(key): "**REDACTED**"
            if any(part in str(key).lower() for part in _SECRET_KEY_PARTS)
            else redact_secrets(item, depth + 1)
            for key, item in value.items()
            if not str(key).startswith("_")
        }
    if isinstance(value, (list, tuple, set)):
        return [redact_secrets(item, depth + 1) for item in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


async def async_execute(hass, service, data):
    """Run one AI configuration operation; shared by services and LLM tools.

    Authorization is the caller's job.  Operations are serialized so two
    agents can never build options from the same stale snapshot.
    """
    lock = hass.data.setdefault(f"{COMPONENT_DOMAIN}_ai_lock", asyncio.Lock())
    async with lock:
        try:
            return await _dispatch(hass, service, data)
        except ServiceValidationError:
            raise
        except HomeAssistantError as err:
            key = {
                flow.InvalidJson: "invalid_json",
                flow.InvalidTemplate: "invalid_template",
                flow.EntityIdAlreadyUsed: "entity_id_used",
                flow.InvalidEntityId: "invalid_entity_id",
                flow.InvalidEntityReference: "invalid_entity_id",
                flow.InvalidDomainOptions: "invalid_domain_options",
                flow.InvalidEntitySelection: "entity_not_found",
            }.get(type(err), "invalid_field_value")
            raise _error(key) from err
        except (vol.Invalid, ValueError, TypeError, KeyError) as err:
            raise _error("invalid_field_value") from err
        except Exception as err:
            # Never return raw internal errors to an AI caller.
            _LOGGER.exception("Virtual Layer %s operation failed", service)
            raise _error("configuration_failed") from err


async def _dispatch(hass, service, data):
    if service == "discover_sources":
        return discovery.discover_sources(hass, data)
    if service == "suggest_entities":
        return discovery.suggest_entities(hass, data, _entries(hass, data.get("config_entry_id")))
    dry_run = bool(data.get("dry_run"))
    entries = _entries(hass, data.get("config_entry_id"))
    if not entries:
        raise _error("config_entry_not_found")
    if service == "list_entities":
        grouped = {}
        for entry in entries:
            for dev, _, record in _records(entry):
                grouped.setdefault((entry.entry_id, dev), []).append(record)
        return {
            "devices": [
                {"config_entry_id": entry.entry_id,
                 "device": flow._device_display_name(
                     device, flow._get_device_attributes(entry.options, device)),
                 "device_key": device,
                 "entities": [
                     {"entity_id": flow._virtual_entity_id(record),
                      "entity_key": record.get(ATTR_ENTITY_KEY),
                      "platform": record.get("platform"), "name": record.get("name"),
                      "sources": flow._stored_entity_ids(record.get(flow.CONF_SOURCE_ENTITIES))}
                     for record in grouped.get((entry.entry_id, device), ())]}
                for entry in entries for device in flow._options_devices(entry.options)],
            "supported_platforms": list(VIRTUAL_ENTITY_DOMAINS),
            "native_template_properties": {
                domain: list(flow.DOMAIN_NATIVE_TEMPLATE_PROPERTIES.get(domain, ()))
                for domain in VIRTUAL_ENTITY_DOMAINS},
        }
    old = None
    if service != "create_entity":
        entry, old_device, index, old = _find(entries, data)
        if service == "delete_entity":
            device = flow._device_display_name(
                old_device, flow._get_device_attributes(entry.options, old_device))
            selection = flow._entity_key(old_device, index)
            options = flow._delete_ui_entities(entry.options, [selection])
            hass.config_entries.async_update_entry(entry, options=options)
            return {"entity_key": old.get(ATTR_ENTITY_KEY),
                    "entity_id": flow._virtual_entity_id(old), "device": device}
    else:
        if len(entries) > 1 and not data.get("config_entry_id"):
            # Silently picking the first entry created the Device in the
            # wrong config entry; a matching Device name disambiguates.
            named = [entry for entry in entries if any(
                key == data["device_name"] or flow._device_display_name(
                    key, flow._get_device_attributes(entry.options, key),
                ) == data["device_name"]
                for key in flow._options_devices(entry.options))]
            if len(named) != 1:
                raise _error("config_entry_ambiguous")
            entries = named
        entry = entries[0]

    submitted = _submitted_options(data)
    if old is None:
        platform = data["platform"]
        sources = data.get("source_entities", [])
        reference = _reference(hass, sources, platform)
        devices = flow._options_devices(entry.options)
        matching_devices = [key for key in devices if key == data["device_name"]
                            or flow._device_display_name(
                                key, flow._get_device_attributes(entry.options, key)) == data["device_name"]]
        if len(matching_devices) > 1:
            raise _error("invalid_field_value")
        defaults = flow._with_existing_device_defaults(
            reference, entry.options,
            matching_devices[0] if matching_devices else data["device_name"], hass,
            config_entry_id=entry.entry_id,
        )
        submitted.update({flow.CONF_DEVICE_NAME: data["device_name"],
                          flow.CONF_ENTITY_NAME: data["name"], "platform": platform,
                          flow.CONF_SOURCE_ENTITIES_TEXT: "\n".join(sources)})
        if "entity_id" in data:
            submitted["entity_id"] = data["entity_id"]
        form = flow._merge_entity_form_defaults(submitted, defaults)
        form, reference = flow._refresh_add_reference_defaults(hass, form, reference)
        profile = None
    else:
        defaults = flow._entity_form_defaults(old_device, old, entry.options)
        profile = flow._existing_auto_helper_profile(hass, old, defaults)
        # Service patch semantics preserve the explicit ID when omitted.
        submitted.setdefault("entity_id", defaults.get("entity_id", ""))
        if "source_entities" in data:
            submitted[flow.CONF_SOURCE_ENTITIES_TEXT] = "\n".join(data["source_entities"])
        form = flow._merge_entity_form_defaults(submitted, defaults)
        sources = flow._parse_source_entities(form.get(flow.CONF_SOURCE_ENTITIES_TEXT, ""))
        reference = _reference(hass, sources, form["platform"])
        policy = data.get("helper_policy", "automatic")
        form = flow._reference_edit_defaults(
            form, {} if policy == "keep_current" else reference, profile,
            force_template_helper=policy == "force_helper",
            source_entities_text="\n".join(sources),
        )
        if policy == "keep_current":
            reference = {}
        elif sources != flow._stored_entity_ids(old.get(flow.CONF_SOURCE_ENTITIES)) and not reference:
            profile = flow._auto_helper_profile({})
    form = flow._complete_domain_form_defaults(form)
    form = flow._with_hidden_native_template_defaults(form, defaults)
    # Required common controls normally receive these defaults from the form.
    form.setdefault(flow.CONF_INITIAL_VALUE, flow.DEFAULT_ENTITY_VALUE)
    form.setdefault(flow.CONF_INITIAL_AVAILABILITY, True)
    form.setdefault(flow.CONF_PERSISTENT, True)
    device, entity = await flow._async_build_entity_config(
        hass, form, flow._virtual_entity_id(old) if old else None,
    )
    flow._set_auto_helper_profile(entity, form, reference, profile)
    device_config = flow._build_device_config(
        form, device, hass, config_entry_id=entry.entry_id,
    )
    if old is None:
        options = flow._append_ui_entity(entry.options, device, entity, device_config)
    else:
        options = flow._replace_ui_entity(
            entry.options, old_device, index, device, entity, device_config,
        )
    if dry_run:
        # Preview exactly what the UI pipeline would persist, without saving.
        return {"dry_run": True, "device": device,
                "entity_id": flow._virtual_entity_id(entity),
                "entity": redact_secrets(entity)}
    entity_key = entity.get(ATTR_ENTITY_KEY)
    hass.config_entries.async_update_entry(entry, options=options)
    saved = next((record for _, _, record in _records(entry)
                  if entity_key and record.get(ATTR_ENTITY_KEY) == entity_key), None)
    if saved is None:
        saved = next((record for _, _, record in _records(entry)
                      if flow._virtual_entity_id(record) == flow._virtual_entity_id(entity)),
                     entity)
    return {"entity_key": saved[ATTR_ENTITY_KEY],
            "entity_id": flow._virtual_entity_id(saved), "device": device}


_NAME = vol.All(cv.string, vol.Length(min=1, max=MAX_NAME_LENGTH))
_SOURCES = vol.All([cv.entity_id], vol.Length(max=MAX_SOURCE_ENTITIES))
_COMMON = {vol.Optional("config_entry_id"): cv.string}
_IDENTITY = {vol.Optional("entity_id"): cv.entity_id, vol.Optional("entity_key"): _NAME}
_SHORT_TEXT = vol.All(cv.string, vol.Length(max=100))
SERVICE_SCHEMAS = {
    "create_entity": vol.Schema({
        **_COMMON, vol.Required("device_name"): _NAME,
        vol.Required("platform"): vol.In(VIRTUAL_ENTITY_DOMAINS),
        vol.Required("name"): _NAME,
        vol.Optional("entity_id"): cv.entity_id,
        vol.Optional("source_entities"): _SOURCES,
        vol.Optional("options"): dict,
        vol.Optional("dry_run", default=False): cv.boolean,
    }),
    "update_entity": vol.Schema({
        **_COMMON, **_IDENTITY, vol.Optional("options"): dict,
        vol.Optional("source_entities"): _SOURCES,
        vol.Optional("helper_policy"): vol.In(("automatic", "keep_current", "force_helper")),
        vol.Optional("dry_run", default=False): cv.boolean,
    }),
    "delete_entity": vol.Schema({**_COMMON, **_IDENTITY}),
    "list_entities": vol.Schema(_COMMON),
    "discover_sources": vol.Schema({
        vol.Optional("domains"): vol.All(cv.ensure_list, [vol.All(cv.string, vol.Length(max=40))],
                                         vol.Length(max=32)),
        vol.Optional("area"): _SHORT_TEXT,
        vol.Optional("device_class"): _SHORT_TEXT,
        vol.Optional("search"): _SHORT_TEXT,
        vol.Optional("include_virtual", default=False): cv.boolean,
        vol.Optional("limit", default=50): vol.All(vol.Coerce(int), vol.Range(min=1, max=200)),
    }),
    "suggest_entities": vol.Schema({
        **_COMMON,
        vol.Optional("area"): _SHORT_TEXT,
        vol.Optional("limit", default=20): vol.All(vol.Coerce(int), vol.Range(min=1, max=50)),
    }),
}
READ_ONLY_SERVICES = frozenset({"list_entities", "discover_sources", "suggest_entities"})


@callback
def async_register_ai_services(hass):
    """Register once; entry listeners perform the normal incremental reload."""
    if hass.services.has_service(COMPONENT_DOMAIN, "create_entity"):
        return

    async def handle(call):
        # Like Home Assistant admin services, a call without a user (an
        # automation or script) is trusted; a user must be an administrator.
        if call.context.user_id:
            user = await hass.auth.async_get_user(call.context.user_id)
            if user is None or not user.is_admin:
                raise Unauthorized()
        return await async_execute(hass, call.service, dict(call.data))

    for service, schema in SERVICE_SCHEMAS.items():
        hass.services.async_register(
            COMPONENT_DOMAIN, service, handle, schema=schema,
            supports_response=SupportsResponse.ONLY if service in READ_ONLY_SERVICES
            else SupportsResponse.OPTIONAL,
        )
    ai_llm.async_register_llm_api(hass)
