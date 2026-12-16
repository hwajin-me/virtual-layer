"""Concurrent management of multiple virtual entities."""
import json

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from homeassistant.helpers import entity_registry as er
from homeassistant.data_entry_flow import section
import voluptuous as vol

from custom_components.virtual_layer.config_flow import _entity_choices

pytestmark = pytest.mark.usefixtures("enable_custom_integrations")


def values(schema):
    result = {}
    for key, validator in schema.schema.items():
        if isinstance(validator, section):
            result.update(values(validator.schema))
        elif "suggested_value" in key.description:
            result[key.schema] = key.description["suggested_value"]
        elif key.default is not vol.UNDEFINED:
            result[key.schema] = key.default()
    return result


@pytest.mark.parametrize("action,field", [("edit_entity", "entity_key"), ("copy_entity", "entity_key"), ("delete_entity", "entity_keys")])
async def test_positional_selection_rejects_concurrent_replacement(hass, action, field):
    entry = MockConfigEntry(domain="virtual_layer", data={"group_name": "Room"}, options={"devices": {"Room": [{"platform": "sensor", "name": "First"}]}})
    entry.add_to_hass(hass)
    manager = hass.config_entries.options
    result = await manager.async_init(entry.entry_id, data={"action": action})
    changed = {"devices": {"Room": [{"platform": "sensor", "name": "Replacement"}]}}
    hass.config_entries.async_update_entry(entry, options=changed)
    key = json.dumps(["Room", 0], separators=(",", ":"))
    result = await manager.async_configure(result["flow_id"], {field: [key] if field == "entity_keys" else key})
    assert "entity_changed" in result.get("errors", {}).values()
    assert entry.options == changed


@pytest.mark.parametrize("records", [["malformed", {"name": "Other"}], [{"name": "First", "entity_key": "duplicate"}, {"name": "Other", "entity_key": "duplicate"}]])
async def test_delete_rejects_reordered_malformed_and_duplicate_records(hass, records):
    entry = MockConfigEntry(domain="virtual_layer", data={"group_name": "Room"}, options={"devices": {"Room": records}})
    entry.add_to_hass(hass)
    manager = hass.config_entries.options
    result = await manager.async_init(entry.entry_id, data={"action": "delete_entity"})
    changed = {"devices": {"Room": list(reversed(records))}}
    hass.config_entries.async_update_entry(entry, options=changed)
    result = await manager.async_configure(result["flow_id"], {"entity_keys": ['["Room",0]']})
    assert result["errors"]["base"] == "entity_changed"
    assert entry.options == changed


def test_choice_labels_include_identity():
    choices = _entity_choices({"devices": {"Room": [{"platform": "sensor", "name": "Same", "entity_id": "sensor.second"}]}})
    assert list(choices.values()) == ["Same (sensor.second) · Room"]


async def test_move_menu_preserves_record(hass):
    entity = {"platform": "sensor", "name": "First", "entity_key": "first", "entity_id": "sensor.first"}
    entry = MockConfigEntry(domain="virtual_layer", data={"group_name": "Room"}, options={"devices": {"Room": [entity]}})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    original = er.async_get(hass).async_get("sensor.first")
    original_device, original_unique = original.device_id, original.unique_id
    manager = hass.config_entries.options
    result = await manager.async_init(entry.entry_id, data={"action": "move_entities"})
    assert result["step_id"] == "move_entities"
    key = next(iter(_entity_choices(entry.options)))
    result = await manager.async_configure(result["flow_id"], {"entity_keys": [key], "device_name": "Other"})
    assert result["type"] == "create_entry"
    assert result["data"]["devices"]["Other"] == [entity]
    assert result["data"]["devices"]["Room"] == []
    await hass.async_block_till_done()
    moved = er.async_get(hass).async_get("sensor.first")
    assert moved.device_id != original_device
    assert moved.unique_id == original_unique
    result = await manager.async_init(entry.entry_id, data={"action": "delete_device"})
    result = await manager.async_configure(result["flow_id"], {"managed_device_name": "Room"})
    assert result["type"] == "create_entry"
    assert "Room" not in result["data"]["devices"]


async def test_device_edit_rejects_concurrent_metadata(hass):
    entry = MockConfigEntry(domain="virtual_layer", data={"group_name": "Room"}, options={"devices": {"Room": []}, "device_attributes": {"Room": {"manufacturer": "Old"}}})
    entry.add_to_hass(hass)
    manager = hass.config_entries.options
    result = await manager.async_init(entry.entry_id, data={"action": "manage_devices"})
    result = await manager.async_configure(result["flow_id"], {"managed_device_name": "Room"})
    submitted = values(result["data_schema"])
    changed = {"devices": {"Room": []}, "device_attributes": {"Room": {"manufacturer": "Concurrent"}}}
    hass.config_entries.async_update_entry(entry, options=changed)
    result = await manager.async_configure(result["flow_id"], submitted)
    assert result["errors"]["base"] == "device_changed"
    assert values(result["data_schema"])["device_manufacturer"] == "Concurrent"
    assert entry.options == changed


@pytest.mark.parametrize("action", ["add_entity", "edit_entity"])
async def test_entity_form_updates_shared_device_metadata(hass, action):
    entity = {"platform": "sensor", "name": "First", "entity_key": "first", "entity_id": "sensor.first"}
    entry = MockConfigEntry(domain="virtual_layer", data={"group_name": "Room"}, options={"devices": {"Room": [entity]}, "device_attributes": {"Room": {"device_id": "Room", "manufacturer": "Old"}}})
    entry.add_to_hass(hass)
    manager = hass.config_entries.options
    result = await manager.async_init(entry.entry_id, data={"action": action})
    if action == "edit_entity":
        result = await manager.async_configure(result["flow_id"], {"entity_key": next(iter(_entity_choices(entry.options)))})
    result = await manager.async_configure(result["flow_id"], {"reference_entity_id": [], "target_device_name": "Room"})
    submitted = values(result["data_schema"])
    submitted.update(device_manufacturer="New", entity_name="Edited", device_name="Room")
    result = await manager.async_configure(result["flow_id"], submitted)
    assert result["type"] == "create_entry", result
    assert result["data"]["device_attributes"]["Room"]["manufacturer"] == "New"


async def test_source_error_preserves_submitted_sources_and_device(hass, monkeypatch):
    hass.states.async_set("sensor.temperature", "20", {"device_class": "temperature", "unit_of_measurement": "°C"})
    hass.states.async_set("sensor.humidity", "50", {"device_class": "humidity", "unit_of_measurement": "%"})
    entry = MockConfigEntry(domain="virtual_layer", data={"group_name": "Room"}, options={"devices": {"Room": [{"platform": "sensor", "name": "First", "entity_key": "first"}], "Other": []}})
    entry.add_to_hass(hass)
    manager = hass.config_entries.options
    result = await manager.async_init(entry.entry_id, data={"action": "edit_entity"})
    result = await manager.async_configure(result["flow_id"], {"entity_key": next(iter(_entity_choices(entry.options)))})
    sources = ["sensor.temperature", "sensor.humidity"]
    from custom_components.virtual_layer import config_flow
    def invalid_sources(*args, **kwargs):
        raise config_flow.InvalidEntityReference("reference_entity_id")
    monkeypatch.setattr(config_flow, "_reference_entity_defaults", invalid_sources)
    result = await manager.async_configure(result["flow_id"], {"reference_entity_id": sources, "target_device_name": "Other"})
    assert result["errors"]["reference_entity_id"] == "invalid_entity_id"
    assert values(result["data_schema"])["reference_entity_id"] == sources
    assert values(result["data_schema"])["target_device_name"] == "Other"


async def test_stable_key_selection_rejects_concurrent_update(hass):
    record = {"platform": "sensor", "name": "First", "entity_key": "k1"}
    entry = MockConfigEntry(domain="virtual_layer", data={"group_name": "Room"}, options={"devices": {"Room": [record]}})
    entry.add_to_hass(hass)
    manager = hass.config_entries.options
    result = await manager.async_init(entry.entry_id, data={"action": "delete_entity"})
    changed = {"devices": {"Room": [{**record, "name": "Renamed elsewhere"}]}}
    hass.config_entries.async_update_entry(entry, options=changed)
    result = await manager.async_configure(result["flow_id"], {"entity_keys": ['["key","k1"]']})
    assert result["errors"]["base"] == "entity_changed"
    assert entry.options == changed
