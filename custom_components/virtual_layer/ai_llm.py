"""Expose Virtual Layer configuration to Home Assistant conversation agents.

Registering an LLM API lets any Assist agent (OpenAI, Anthropic, Ollama, ...)
that the user points at "Virtual Layer" discover real entities, propose
combinations, preview them and create/update/delete virtual entities through
the same UI-equivalent pipeline as the admin services.

Security: unlike the services, a conversation can be started by any user or
satellite, so every tool requires an authenticated administrator.  The
discovery tools reveal entities beyond Assist's "exposed" set, which is only
appropriate for an administrator configuring the system.
"""

from __future__ import annotations

import logging

import voluptuous as vol
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from .const import COMPONENT_DOMAIN, VIRTUAL_ENTITY_DOMAINS

_LOGGER = logging.getLogger(__name__)
API_ID = COMPONENT_DOMAIN

API_PROMPT = """You can configure Virtual Layer, which builds virtual devices and entities
from the user's real Home Assistant entities. Work in this order:
1. virtual_layer_discover_sources or virtual_layer_suggest_entities to find real entities
   (filter by area, domain, device_class or search text).
2. virtual_layer_list_entities to avoid duplicating existing virtual entities.
3. virtual_layer_create_entity with dry_run=true to preview the generated helpers.
4. Create it with dry_run=false only when the user asked for the change.
Combining semantics: lights OR power, safety sensors OR, motion majority with hold,
numbers average, locations median. Never invent entity IDs; use discovered ones.
Ask before deleting. Report errors returned in "error" and adjust the request."""


def _tool_classes():
    from homeassistant.helpers import llm  # noqa: PLC0415 - optional at import

    from . import ai_services  # noqa: PLC0415 - circular at module import

    class VirtualLayerTool(llm.Tool):
        """One admin-only Virtual Layer operation."""

        def __init__(self, service: str, description: str, parameters: vol.Schema):
            self.service = service
            self.name = f"{COMPONENT_DOMAIN}_{service}"
            self.description = description
            self.parameters = parameters

        async def async_call(self, hass, tool_input, llm_context):
            context = getattr(llm_context, "context", None)
            user_id = getattr(context, "user_id", None)
            user = await hass.auth.async_get_user(user_id) if user_id else None
            if user is None or not user.is_admin:
                return {"error": "unauthorized",
                        "message": "Only an administrator can configure Virtual Layer."}
            try:
                data = ai_services.SERVICE_SCHEMAS[self.service](dict(tool_input.tool_args))
                result = await ai_services.async_execute(hass, self.service, data)
            except vol.Invalid as err:
                return {"error": "invalid_arguments", "message": str(err)[:300]}
            except ServiceValidationError as err:
                return {"error": err.translation_key or "invalid_field_value"}
            except HomeAssistantError as err:
                _LOGGER.debug("Virtual Layer tool %s failed: %s", self.name, err)
                return {"error": "configuration_failed"}
            return result if isinstance(result, dict) else {"result": result}

    return llm, VirtualLayerTool


def _tool_specs():
    text = vol.All(str, vol.Length(min=1, max=255))
    sources = vol.All([str], vol.Length(max=64))
    identity = {
        vol.Optional("entity_id", description="Virtual entity ID"): str,
        vol.Optional("entity_key", description="Stable key from list_entities"): str,
        vol.Optional("config_entry_id"): str,
    }
    return (
        ("discover_sources",
         "Find real Home Assistant entities with area, device and capabilities.",
         vol.Schema({
             vol.Optional("domains", description="e.g. ['light','sensor']"): [str],
             vol.Optional("area", description="Area name or ID"): str,
             vol.Optional("device_class"): str,
             vol.Optional("search", description="Text in entity ID, name, device or area"): str,
             vol.Optional("limit", description="1-200, default 50"): int,
         })),
        ("suggest_entities",
         "Propose virtual entities that combine real entities sharing an area.",
         vol.Schema({vol.Optional("area"): str, vol.Optional("limit"): int})),
        ("list_entities",
         "List existing Virtual Layer devices and entities with their sources.",
         vol.Schema({vol.Optional("config_entry_id"): str})),
        ("create_entity",
         "Create (or preview with dry_run) a virtual entity from source entities.",
         vol.Schema({
             vol.Required("device_name", description="Virtual Device name"): text,
             vol.Required("platform", description="One of: " + ", ".join(VIRTUAL_ENTITY_DOMAINS)): str,
             vol.Required("name"): text,
             vol.Optional("entity_id"): str,
             vol.Optional("source_entities", description="Real entity IDs to combine"): sources,
             vol.Optional("options", description="Entity form fields, e.g. icon or templates"): dict,
             vol.Optional("dry_run", description="Preview without saving"): bool,
             vol.Optional("config_entry_id"): str,
         })),
        ("update_entity",
         "Update (or preview with dry_run) a virtual entity; omitted fields are kept.",
         vol.Schema({
             **identity,
             vol.Optional("source_entities"): sources,
             vol.Optional("options"): dict,
             vol.Optional("helper_policy", description="automatic, keep_current or force_helper"): str,
             vol.Optional("dry_run"): bool,
         })),
        ("delete_entity", "Delete a virtual entity. Ask the user first.", vol.Schema(identity)),
    )


@callback
def async_register_llm_api(hass) -> None:
    """Register the API once per Home Assistant run (idempotent)."""
    key = f"{COMPONENT_DOMAIN}_llm_api"
    if hass.data.get(key):
        return
    try:
        llm, tool_class = _tool_classes()
    except ImportError:  # pragma: no cover - very old cores
        return
    tools = [tool_class(*spec) for spec in _tool_specs()]

    class VirtualLayerAPI(llm.API):
        async def async_get_api_instance(self, llm_context):
            return llm.APIInstance(
                api=self, api_prompt=API_PROMPT, llm_context=llm_context, tools=tools,
            )

    try:
        hass.data[key] = llm.async_register_api(
            hass, VirtualLayerAPI(hass=hass, id=API_ID, name="Virtual Layer"),
        )
    except HomeAssistantError:
        hass.data[key] = True
