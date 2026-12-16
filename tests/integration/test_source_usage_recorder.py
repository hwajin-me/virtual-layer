"""Source-usage mirrors stay enabled while writing few Recorder rows."""

import asyncio

import pytest
from homeassistant.const import EVENT_STATE_CHANGED

from custom_components.virtual_layer import source_usage
from tests.integration.test_source_usage import setup_virtual, usage_entries, virtual_config


@pytest.fixture
async def mirror(hass):
    """Return the mirror's entity ID and its recorded writes."""
    hass.states.async_set("sensor.physical", "10")
    entry = await setup_virtual(hass, "Aliases", [virtual_config("sensor.alias", ["sensor.physical"])])
    (usage,) = usage_entries(hass, entry)
    assert usage.disabled_by is None
    writes = []
    hass.bus.async_listen(EVENT_STATE_CHANGED, lambda event: (
        writes.append(event.data["new_state"].state)
        if event.data["entity_id"] == usage.entity_id else None
    ))
    return usage.entity_id, writes


async def set_target(hass, value, **attributes):
    hass.states.async_set("sensor.alias", value, attributes)
    await hass.async_block_till_done()


async def test_numeric_stream_is_sampled_and_latest_value_is_kept(hass, mirror, monkeypatch):
    entity_id, writes = mirror
    monkeypatch.setattr(source_usage, "MIRROR_WINDOW_SECONDS", 0.5)
    await asyncio.sleep(0.6)
    for value in range(100, 160):
        await set_target(hass, str(value))
    assert writes == ["100"]
    await asyncio.sleep(0.7)
    await hass.async_block_till_done()
    assert writes == ["100", "159"]
    assert hass.states.get(entity_id).state == "159"


async def test_discrete_and_availability_changes_are_immediate_but_bounded(hass, mirror):
    entity_id, writes = mirror
    for value in ("on", "off", "unavailable", "on"):
        await set_target(hass, value)
        assert hass.states.get(entity_id).state == value
    writes.clear()
    for index in range(100):
        await set_target(hass, f"text {index}")
    assert len(writes) <= source_usage.MIRROR_DISCRETE_WRITES_PER_WINDOW


async def test_attribute_only_updates_write_nothing(hass, mirror):
    _, writes = mirror
    await set_target(hass, "10")
    writes.clear()
    for index in range(20):
        await set_target(hass, "10", counter=index)
    assert writes == []
