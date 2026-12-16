"""Render the live composite climate helper contract."""
from homeassistant.helpers.template import Template
from custom_components.virtual_layer import config_flow as cf
from custom_components.virtual_layer.climate import CLIMATE_SCHEMA, VirtualClimate
from unittest.mock import Mock
import pytest


def test_composite_climate_action_and_intersection(hass):
    sources = ["climate.first", "climate.second"]
    for source, action, low, high, step in zip(sources, ["idle", "heating"], [5, 16], [30, 25], [0.5, 1]):
        hass.states.async_set(source, "heat", {"hvac_action": action, "min_temp": low,
            "max_temp": high, "target_temp_step": step})
    templates = cf._native_reference_templates("climate", sources, [hass.states.get(s) for s in sources])
    for name, expected in {"hvac_action": "heating", "min_temp": 16, "max_temp": 25}.items():
        assert Template(templates[name], hass).async_render(parse_result=True) == expected


@pytest.mark.asyncio
async def test_idle_boiler_does_not_record_heating(hass):
    hass.states.async_set("climate.boiler", "heat", {"hvac_action": "idle",
        "current_temperature": 45, "temperature": 40, "min_temp": 25, "max_temp": 65})
    hass.states.async_set("sensor.room", "20", {"unit_of_measurement": "°C"})
    config = CLIMATE_SCHEMA({"name": "Floor", "entity_id": "climate.floor",
        "initial_value": "heat", "hvac_modes": ["heat", "off"],
        "source_entities": ["climate.boiler"], "boiler_dynamic_control": True,
        "boiler_dynamic_template": "{{ 40 }}",
        "boiler_room_temperature_entity_id": ["sensor.room"],
        "boiler_temperature_calibration_template": "{{ 40 }}"})
    entity = VirtualClimate(config, False)
    entity.hass = hass
    entity._create_state(config)
    entity._boiler_room_target = 22
    entity.async_write_ha_state = Mock()
    await entity._async_boiler_update(1000)
    await entity._async_boiler_update(1060)
    assert entity._boiler_history.heating_minutes == 0
    assert entity._boiler_history.accumulation == 0
