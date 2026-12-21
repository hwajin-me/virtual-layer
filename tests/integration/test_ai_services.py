"""Exercise entity management through the Home Assistant service API."""

import pytest
from homeassistant.core import Context
from homeassistant.exceptions import ServiceValidationError, Unauthorized
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.virtual_layer import ai_services
from custom_components.virtual_layer import config_flow as flow
from custom_components.virtual_layer.const import ATTR_DEVICES, ATTR_GROUP_NAME, COMPONENT_DOMAIN

pytestmark = pytest.mark.integration


@pytest.fixture
async def entry(hass, tmp_path, monkeypatch):
    monkeypatch.setattr("custom_components.virtual_layer.cfg.default_meta_file",
                        lambda _hass: str(tmp_path / "virtual_layer.meta.json"))
    entry = MockConfigEntry(domain=COMPONENT_DOMAIN, title="Service Device",
                            data={ATTR_GROUP_NAME: "Service Device"}, options={ATTR_DEVICES: {}})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    ai_services.async_register_ai_services(hass)
    return entry


async def invoke(hass, service, **data):
    return await hass.services.async_call(COMPONENT_DOMAIN, service, data,
                                         blocking=True, return_response=True)


async def test_create_list_update_delete(hass, entry):
    result = await invoke(hass, "create_entity", device_name="Service Device",
                          platform="sensor", name="Reading", entity_id="sensor.ai_reading")
    assert result["entity_key"]
    assert result["entity_id"] == "sensor.ai_reading"
    listed = await invoke(hass, "list_entities")
    assert "sensor" in listed["supported_platforms"]
    assert "sensor" in listed["native_template_properties"]
    assert listed["devices"][0]["entities"][0]["entity_key"] == result["entity_key"]
    await invoke(hass, "create_entity", device_name="Service Device", platform="sensor",
                 name="Second Reading")
    assert len(entry.options[ATTR_DEVICES]) == 1
    updated = await invoke(hass, "update_entity", entity_key=result["entity_key"],
                           helper_policy="keep_current", options={"value_template": "{{ 42 }}"})
    assert updated["entity_id"] == result["entity_id"]
    record = next(ai_services._records(entry))[2]
    assert record["value_template"] == "{{ 42 }}"
    await invoke(hass, "delete_entity", entity_key=result["entity_key"])
    assert len(list(ai_services._records(entry))) == 1


async def test_source_helper_and_keep_current(hass, entry):
    hass.states.async_set("sensor.original", "12", {"unit_of_measurement": "°C"})
    reference = flow._reference_entity_defaults(hass, ["sensor.original"], "sensor", ("sensor",))
    result = await invoke(hass, "create_entity", device_name="Service Device", platform="sensor",
                          name="Source Reading", source_entities=["sensor.original"])
    record = next(ai_services._records(entry))[2]
    assert record["value_template"] == reference["value_template"]
    await invoke(hass, "update_entity", entity_key=result["entity_key"],
                 options={"value_template": "{{ 99 }}"}, helper_policy="keep_current")
    hass.states.async_set("sensor.other", "15")
    await invoke(hass, "update_entity", entity_key=result["entity_key"],
                 source_entities=["sensor.other"], helper_policy="keep_current")
    assert next(ai_services._records(entry))[2]["value_template"] == "{{ 99 }}"


async def test_entity_id_collision(hass, entry):
    hass.states.async_set("sensor.occupied", "1")
    with pytest.raises(ServiceValidationError) as err:
        await invoke(hass, "create_entity", device_name="Service Device", platform="sensor",
                     name="Collision", entity_id="sensor.occupied")
    assert err.value.translation_key == "entity_id_used"


async def test_delete_malformed_and_idempotence(hass, entry):
    ai_services.async_register_ai_services(hass)
    hass.config_entries.async_update_entry(entry, options={ATTR_DEVICES: {
        "Broken": [{"entity_key": "broken", "entity_id": "sensor.broken", "platform": "bad"}],
    }})
    await invoke(hass, "delete_entity", entity_key="broken")
    assert not list(ai_services._records(entry))


async def test_automatic_and_force_helpers(hass, entry):
    hass.states.async_set("sensor.first", "12")
    hass.states.async_set("sensor.second", "24")
    result = await invoke(hass, "create_entity", device_name="Service Device", platform="sensor",
                          name="Automatic", source_entities=["sensor.first"])
    await invoke(hass, "update_entity", entity_key=result["entity_key"],
                 source_entities=["sensor.second"])
    reference = flow._reference_entity_defaults(hass, ["sensor.second"], "sensor", ("sensor",))
    assert next(ai_services._records(entry))[2]["value_template"] == reference["value_template"]
    await invoke(hass, "update_entity", entity_key=result["entity_key"],
                 options={"value_template": "{{ 99 }}"})
    await invoke(hass, "update_entity", entity_key=result["entity_key"],
                 source_entities=["sensor.first"])
    assert next(ai_services._records(entry))[2]["value_template"] == "{{ 99 }}"
    await invoke(hass, "update_entity", entity_key=result["entity_key"], helper_policy="force_helper")
    reference = flow._reference_entity_defaults(hass, ["sensor.first"], "sensor", ("sensor",))
    assert next(ai_services._records(entry))[2]["value_template"] == reference["value_template"]


async def test_invalid_template_and_admin(hass, entry):
    with pytest.raises(ServiceValidationError) as err:
        await invoke(hass, "create_entity", device_name="Service Device", platform="sensor",
                     name="Invalid", options={"value_template": "{{ invalid"})
    assert err.value.translation_key == "invalid_template"
    await hass.auth.async_create_user("Owner")
    user = await hass.auth.async_create_user("Non admin")
    with pytest.raises(Unauthorized):
        await hass.services.async_call(COMPONENT_DOMAIN, "list_entities", {}, blocking=True,
                                       return_response=True, context=Context(user_id=user.id))


async def test_reserved_keys_payload_cap_and_entry_ambiguity(hass, entry):
    first = await invoke(hass, "create_entity", device_name="Service Device",
                         platform="sensor", name="First", entity_id="sensor.ai_first")
    # A caller cannot clone another entity's stable identity.
    second = await invoke(hass, "create_entity", device_name="Service Device",
                          platform="sensor", name="Second", entity_id="sensor.ai_second",
                          options={"entity_key": first["entity_key"],
                                   "unique_id": "stolen"})
    assert second["entity_key"] != first["entity_key"]
    assert (await invoke(hass, "update_entity", entity_key=first["entity_key"],
                         options={"name": "First"}))["entity_id"] == "sensor.ai_first"
    with pytest.raises(ServiceValidationError) as err:
        await invoke(hass, "create_entity", device_name="Service Device",
                     platform="sensor", name="Huge", options={"x": "a" * 70_000})
    assert err.value.translation_key == "payload_too_large"

    other = MockConfigEntry(domain=COMPONENT_DOMAIN, title="Other Device",
                            data={ATTR_GROUP_NAME: "Other Device"}, options={ATTR_DEVICES: {}})
    other.add_to_hass(hass)
    with pytest.raises(ServiceValidationError) as err:
        await invoke(hass, "create_entity", device_name="Nowhere",
                     platform="sensor", name="Lost")
    assert err.value.translation_key == "config_entry_ambiguous"
    # An existing Device name selects its entry without config_entry_id.
    created = await invoke(hass, "create_entity", device_name="Service Device",
                           platform="sensor", name="Third", entity_id="sensor.ai_third")
    assert created["entity_id"] == "sensor.ai_third"


def _place(hass, entity_id, area_id, attributes, *, state="on", device=None):
    from homeassistant.helpers import entity_registry as er

    domain, object_id = entity_id.split(".", 1)
    registry = er.async_get(hass)
    entry = registry.async_get_or_create(
        domain, "test", object_id, suggested_object_id=object_id,
        device_id=device,
    )
    registry.async_update_entity(entry.entity_id, area_id=area_id)
    hass.states.async_set(entry.entity_id, state, attributes)
    return entry.entity_id


@pytest.fixture
def living_room(hass):
    from homeassistant.helpers import area_registry as ar

    area = ar.async_get(hass).async_create("Living Room")
    ids = {
        "lamp": _place(hass, "light.lamp", area.id, {"supported_color_modes": ["hs"]}),
        "ceiling": _place(hass, "light.ceiling", area.id, {"supported_color_modes": ["onoff"]}),
        "t1": _place(hass, "sensor.temp_one", area.id,
                     {"device_class": "temperature", "unit_of_measurement": "°C",
                      "access_token": "secret"}, state="21"),
        "t2": _place(hass, "sensor.temp_two", area.id,
                     {"device_class": "temperature", "unit_of_measurement": "°C"}, state="22"),
        "ac": _place(hass, "climate.aircon", area.id,
                     {"hvac_modes": ["off", "cool"], "min_temp": 16, "max_temp": 30},
                     state="cool"),
    }
    return area, ids


async def test_discover_sources_is_bounded_and_capability_only(hass, entry, living_room):
    area, ids = living_room
    result = await invoke(hass, "discover_sources", area="living room", domains=["sensor"])
    assert [item["entity_id"] for item in result["entities"]] == sorted([ids["t1"], ids["t2"]])
    first = result["entities"][0]
    assert first["area"] == "Living Room"
    assert first["capabilities"]["device_class"] == "temperature"
    # Arbitrary attributes (tokens, URLs) are never published to the agent.
    assert "access_token" not in str(result)
    limited = await invoke(hass, "discover_sources", limit=1)
    assert len(limited["entities"]) == 1 and limited["truncated"]
    searched = await invoke(hass, "discover_sources", search="aircon")
    assert [item["entity_id"] for item in searched["entities"]] == [ids["ac"]]


async def test_suggest_preview_create_and_skip_existing(hass, entry, living_room):
    _area, ids = living_room
    result = await invoke(hass, "suggest_entities", area="Living Room")
    by_reason = {item["reason"]: item for item in result["suggestions"]}
    lights = by_reason["combined_light_power_or"]
    assert lights["source_entities"] == sorted([ids["lamp"], ids["ceiling"]])
    assert by_reason["average_of_available_sensors"]["platform"] == "sensor"
    assert by_reason["room_sensor_setpoint_compensation"]["source_entities"] == [ids["ac"]]

    preview = await invoke(hass, "create_entity", device_name=lights["device_name"],
                           platform="light", name=lights["name"],
                           source_entities=lights["source_entities"], dry_run=True)
    assert preview["dry_run"] is True
    assert preview["entity"]["platform"] == "light"
    assert (await invoke(hass, "list_entities"))["devices"] == []  # nothing saved

    await invoke(hass, "create_entity", device_name=lights["device_name"], platform="light",
                 name=lights["name"], source_entities=lights["source_entities"])
    await hass.async_block_till_done()
    again = await invoke(hass, "suggest_entities", area="Living Room")
    assert "combined_light_power_or" not in {item["reason"] for item in again["suggestions"]}


async def test_dry_run_redacts_secrets():
    redacted = ai_services.redact_secrets({
        "alarm_code": "1234", "nested": {"api_key": "k", "ok": 1}, "_private": 2,
    })
    assert redacted == {"alarm_code": "**REDACTED**",
                        "nested": {"api_key": "**REDACTED**", "ok": 1}}


async def test_llm_api_tools_require_an_administrator(hass, entry, living_room):
    from homeassistant.helpers import llm

    async def instance(user_id):
        context = llm.LLMContext(
            platform="test", context=Context(user_id=user_id), language="en",
            assistant="conversation", device_id=None,
        )
        return await llm.async_get_api(hass, COMPONENT_DOMAIN, context)

    async def call(api, name, args):
        # APIInstance.async_call_tool needs the conversation component (hassil),
        # which the test environment does not install; dispatch the same way.
        tool = next(tool for tool in api.tools if tool.name == name)
        return await tool.async_call(hass, llm.ToolInput(name, args), api.llm_context)

    owner = await hass.auth.async_create_user("Owner", group_ids=["system-admin"])
    guest = await hass.auth.async_create_user("Guest", group_ids=["system-users"])
    api = await instance(owner.id)
    names = {tool.name for tool in api.tools}
    assert {"virtual_layer_discover_sources", "virtual_layer_create_entity"} <= names
    found = await call(api, "virtual_layer_discover_sources", {"domains": ["light"]})
    assert len(found["entities"]) == 2
    bad = await call(api, "virtual_layer_create_entity",
                     {"device_name": "X", "platform": "not_a_platform", "name": "Y"})
    assert bad["error"] == "invalid_arguments"

    for user_id in (guest.id, None):
        denied = await call(await instance(user_id), "virtual_layer_discover_sources", {})
        assert denied["error"] == "unauthorized"
