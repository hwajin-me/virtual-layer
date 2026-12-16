"""Regression coverage for climate units, modes, measurements and idle control."""

from datetime import timedelta
from unittest.mock import AsyncMock, Mock

import pytest
from homeassistant.const import EVENT_STATE_CHANGED
from homeassistant.core import State
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.virtual_layer import boiler_control as bc
from custom_components.virtual_layer.climate import (
    CLIMATE_SCHEMA,
    VirtualClimate,
    validate_domain_options,
)


def climate(hass, **extra):
    entity = VirtualClimate(CLIMATE_SCHEMA({
        "name": "Contract", "entity_id": "climate.contract",
        "initial_value": "off", "persistent": True,
        "hvac_modes": ["off", "heat", "cool"],
        **extra,
    }), False)
    entity.hass = hass
    entity._create_state(entity._config)
    entity.async_write_ha_state = Mock()
    return entity


def test_climate_restore_converts_display_temperatures_and_limits(hass):
    hass.config.units = US_CUSTOMARY_SYSTEM
    entity = climate(hass)
    entity._restore_state(State(entity.entity_id, "heat", {
        "temperature": 68, "current_temperature": 41,
        "target_temp_low": 64.4, "target_temp_high": 75.2,
        "min_temp": 44.6, "max_temp": 95,
    }), entity._config)
    assert entity.target_temperature == pytest.approx(20)
    assert entity.current_temperature == pytest.approx(5)
    assert entity.target_temperature_low == pytest.approx(18)
    assert entity.target_temperature_high == pytest.approx(24)
    assert entity.min_temp == pytest.approx(7)
    assert entity.max_temp == pytest.approx(35)


def test_climate_restore_missing_temperature_uses_native_config(hass):
    hass.config.units = US_CUSTOMARY_SYSTEM
    entity = climate(hass, target_temperature=20)
    entity._restore_state(State(entity.entity_id, "off"), entity._config)
    assert entity.target_temperature == 20


@pytest.mark.parametrize("off_method", ["async_turn_off", "async_set_hvac_mode", "async_set_temperature", "set_state", "template"])
async def test_climate_turn_on_remembers_last_non_off_mode(hass, off_method):
    entity = climate(hass)
    await entity.async_set_hvac_mode("cool")
    if off_method == "async_turn_off":
        await entity.async_turn_off()
    elif off_method == "async_set_hvac_mode":
        await entity.async_set_hvac_mode("off")
    elif off_method == "async_set_temperature":
        await entity.async_set_temperature(hvac_mode="off")
    elif off_method == "set_state":
        entity.set_state("off")
    else:
        entity._apply_native_template_value("hvac_mode", "off")
    restored = climate(hass)
    restored._restore_state(State(entity.entity_id, "off", entity.state_attributes), restored._config)
    await entity.async_turn_on()
    await restored.async_turn_on()
    assert entity.hvac_mode == restored.hvac_mode == "cool"
    await restored.async_turn_off()
    restored._apply_native_template_value("hvac_modes", ["off", "heat"])
    await restored.async_turn_on()
    assert restored.hvac_mode == "heat"


@pytest.mark.parametrize("reading", [-10, 50])
def test_climate_measured_temperature_is_not_a_setpoint(hass, reading):
    entity = climate(hass, current_temperature=reading)
    validate_domain_options(entity._config)
    assert entity.current_temperature == reading
    entity._apply_native_template_value("current_temperature", str(reading))
    entity._native_templates_applied()
    assert entity.current_temperature == reading
    entity._restore_state(State(entity.entity_id, "off", {"current_temperature": reading}), entity._config)
    assert entity.current_temperature == reading


@pytest.mark.parametrize("reading", ["NaN", "inf", True])
def test_climate_measured_temperature_rejects_nonfinite_values(hass, reading):
    entity = climate(hass)
    with pytest.raises(ValueError):
        entity._apply_native_template_value("current_temperature", reading)
    entity._restore_state(State(entity.entity_id, "off", {"current_temperature": reading}), entity._config)
    assert entity.current_temperature is None


def test_climate_restored_target_range_is_ordered(hass):
    entity = climate(hass)
    entity._restore_state(State(entity.entity_id, "heat", {
        "target_temp_low": 30, "target_temp_high": 15,
    }), entity._config)
    assert entity.target_temperature_low == 15
    assert entity.target_temperature_high == 30


@pytest.mark.parametrize("name,value", [
    ("min_humidity", -1), ("max_humidity", 101),
    ("min_humidity", 100), ("max_humidity", 20),
    ("min_humidity", "NaN"),
])
def test_climate_invalid_dynamic_humidity_limits_are_ignored(hass, name, value):
    entity = climate(hass, native_templates={name: "{{ " + str(value) + " }}"})
    with pytest.raises(ValueError):
        entity._apply_native_template_value(name, value)
    entity._apply_templates()
    assert entity.min_humidity == 30
    assert entity.max_humidity == 99


def test_climate_dynamic_humidity_limits_accept_physical_boundaries(hass):
    entity = climate(hass, native_templates={
        "min_humidity": "{{ 0 }}", "max_humidity": "{{ 100 }}",
    })
    entity._apply_templates()
    assert entity.min_humidity == 0
    assert entity.max_humidity == 100


async def test_climate_idle_boiler_has_no_state_changes_for_ten_minutes(hass, freezer):
    entity = climate(hass, **{bc.ENABLED: True, "source_entities": ["climate.boiler"]})
    hass.states.async_set("climate.boiler", "off")
    # A cooling boiler still decays internally without publishing history churn.
    entity._boiler_history.accumulation = 100
    entity._boiler_history.timestamp = dt_util.utcnow().timestamp()
    # Keep the real HA state writer and timer so the assertion measures events.
    del entity.async_write_ha_state
    await entity._async_boiler_tick(dt_util.utcnow())
    entity.async_write_ha_state()
    await hass.async_block_till_done()
    changes = []
    remove_listener = hass.bus.async_listen(EVENT_STATE_CHANGED, lambda event: changes.append(event)
        if event.data["entity_id"] == entity.entity_id else None)
    remove_timer = async_track_time_interval(hass, entity._async_boiler_tick, timedelta(minutes=1))
    try:
        for _ in range(10):
            freezer.tick(timedelta(minutes=1))
            async_fire_time_changed(hass)
            await hass.async_block_till_done()
        assert entity._boiler_history.timestamp == dt_util.utcnow().timestamp()
        assert 0 < entity._boiler_history.accumulation < 100
        assert changes == []
    finally:
        remove_timer()
        remove_listener()


async def test_climate_boiler_extra_history_restores_without_state_attributes(hass):
    entity = climate(hass, **{bc.ENABLED: True})
    now = dt_util.utcnow().timestamp()
    entity._boiler_history.accumulation = 100
    entity._boiler_history.timestamp = now - 1800
    assert "boiler_history_timestamp" not in entity.state_attributes
    restored = climate(hass, **{bc.ENABLED: True})
    restored.async_get_last_state = AsyncMock(return_value=State(entity.entity_id, "off", entity.state_attributes))
    restored.async_get_last_extra_data = AsyncMock(return_value=entity.extra_restore_state_data)
    try:
        await restored.async_added_to_hass()
        assert restored._boiler_history.accumulation == pytest.approx(100 / 2.7182818, rel=0.01)
        assert restored._boiler_history.heating_minutes == 0
    finally:
        await restored.async_will_remove_from_hass()
