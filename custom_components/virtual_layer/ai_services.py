"""Admin-only, UI-equivalent entity configuration services."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping

import voluptuous as vol
from homeassistant.core import SupportsResponse, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError, Unauthorized
from homeassistant.helpers import config_validation as cv

from . import config_flow as flow
from .const import ATTR_ENTITY_KEY, COMPONENT_DOMAIN, VIRTUAL_ENTITY_DOMAINS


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
    if len(matches) != 1:
        raise _error("entity_not_found")
    return matches[0]


def _reference(hass, sources, platform):
    if not sources:
        return {}
    try:
        return flow._reference_entity_defaults(hass, sources, platform, (platform,))
    except flow.InvalidEntityReference:
        # As in the UI, valid unloaded sources can still be configured.
        return {}


@callback
def async_register_ai_services(hass):
    """Register once; entry listeners perform the normal incremental reload."""
    if hass.services.has_service(COMPONENT_DOMAIN, "create_entity"):
        return
    lock = asyncio.Lock()

    async def handle(call):
        if call.context.user_id:
            user = await hass.auth.async_get_user(call.context.user_id)
            if user is None or not user.is_admin:
                raise Unauthorized()
        async with lock:
            try:
                return await dispatch(call)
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

    async def dispatch(call):
        data = call.data
        entries = _entries(hass, data.get("config_entry_id"))
        if not entries:
            raise _error("config_entry_not_found")
        if call.service == "list_entities":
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
                         for dev, _, record in _records(entry) if dev == device]}
                    for entry in entries for device in flow._options_devices(entry.options)],
                "supported_platforms": list(VIRTUAL_ENTITY_DOMAINS),
                "native_template_properties": {
                    domain: list(flow.DOMAIN_NATIVE_TEMPLATE_PROPERTIES.get(domain, ()))
                    for domain in VIRTUAL_ENTITY_DOMAINS},
            }
        old = None
        if call.service != "create_entity":
            entry, old_device, index, old = _find(entries, data)
            if call.service == "delete_entity":
                device = flow._device_display_name(
                    old_device, flow._get_device_attributes(entry.options, old_device))
                selection = flow._entity_key(old_device, index)
                options = flow._delete_ui_entities(entry.options, [selection])
                hass.config_entries.async_update_entry(entry, options=options)
                return {"entity_key": old.get(ATTR_ENTITY_KEY),
                        "entity_id": flow._virtual_entity_id(old), "device": device}
        else:
            entry = entries[0]

        submitted = flow._flatten_entity_form_sections(data.get("options", {}))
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
        hass.config_entries.async_update_entry(entry, options=options)
        saved = next(record for _, _, record in _records(entry)
                     if flow._virtual_entity_id(record) == flow._virtual_entity_id(entity))
        return {"entity_key": saved[ATTR_ENTITY_KEY],
                "entity_id": flow._virtual_entity_id(saved), "device": device}

    common = {vol.Optional("config_entry_id"): cv.string}
    identity = {vol.Optional("entity_id"): cv.string, vol.Optional("entity_key"): cv.string}
    schemas = {
        "create_entity": {**common, vol.Required("device_name"): cv.string,
                          vol.Required("platform"): vol.In(VIRTUAL_ENTITY_DOMAINS),
                          vol.Required("name"): cv.string,
                          vol.Optional("entity_id"): cv.string,
                          vol.Optional("source_entities"): [cv.entity_id],
                          vol.Optional("options"): dict},
        "update_entity": {**common, **identity, vol.Optional("options"): dict,
                          vol.Optional("source_entities"): [cv.entity_id],
                          vol.Optional("helper_policy"): vol.In(("automatic", "keep_current", "force_helper"))},
        "delete_entity": {**common, **identity},
        "list_entities": common,
    }
    for name, schema in schemas.items():
        hass.services.async_register(
            COMPONENT_DOMAIN, name, handle, schema=vol.Schema(schema),
            supports_response=SupportsResponse.ONLY if name == "list_entities" else SupportsResponse.OPTIONAL,
        )
