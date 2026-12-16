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
