"""Home Assistant light state and restore contracts."""
from unittest.mock import AsyncMock, Mock

import pytest
from homeassistant.components.light import ColorMode
from homeassistant.core import State
from homeassistant.helpers.restore_state import RestoredExtraData

from custom_components.virtual_layer.light import LIGHT_SCHEMA, VirtualLight


def make_light(hass):
    entity = VirtualLight(LIGHT_SCHEMA({
        "name": "Contract", "entity_id": "light.contract",
        "initial_value": "on", "persistent": True,
        "support_color": True, "support_color_temp": True,
    }), False)
    entity.hass = hass
    entity._create_state(entity._config)
    entity.async_write_ha_state = Mock()
    return entity


@pytest.mark.parametrize("values,attribute,expected", [
    ({"hs_color": (123, 45)}, "hs_color", (123, 45)),
    ({"color_temp_kelvin": 3200}, "color_temp_kelvin", 3200),
])
async def test_off_light_extra_data_restores_internal_values(hass, values, attribute, expected):
    entity = make_light(hass)
    await entity.async_turn_on(brightness=73, **values)
    await entity.async_turn_off()
    assert entity.state_attributes["brightness"] is None
    extra = entity.extra_restore_state_data
    assert extra is not None
    restored = make_light(hass)
    restored.async_get_last_state = AsyncMock(return_value=State("light.contract", "off", entity.state_attributes))
    restored.async_get_last_extra_data = AsyncMock(return_value=RestoredExtraData(extra.as_dict()))
    try:
        await restored.async_added_to_hass()
        assert not restored.is_on
        await restored.async_turn_on()
        assert restored.brightness == 73
        assert getattr(restored, attribute) == expected
    finally:
        await restored.async_will_remove_from_hass()


@pytest.mark.parametrize("kelvin,expected", [(900, 1000), (1500, 2000), (9000, 6500)])
async def test_kelvin_commands_are_not_mired_and_obey_limits(hass, kelvin, expected):
    entity = make_light(hass)
    entity._attr_min_color_temp_kelvin = 1000 if kelvin == 900 else 2000
    entity._attr_max_color_temp_kelvin = 6500
    await entity.async_turn_on(color_temp_kelvin=kelvin)
    assert entity.color_temp_kelvin == expected


async def test_standard_color_attributes_belong_to_light_entity(hass):
    entity = make_light(hass)
    entity._attr_hs_color = (123, 45)
    entity._attr_color_temp_kelvin = 3000
    entity._attr_color_mode = ColorMode.COLOR_TEMP
    entity._update_attributes()
    assert not {"brightness", "color_mode", "hs_color", "rgb_color", "xy_color", "color_temp_kelvin"} & entity.extra_state_attributes.keys()
    assert entity.state_attributes["hs_color"] != (123, 45)
    assert entity.state_attributes["color_temp_kelvin"] == 3000


def test_legacy_attribute_restore_still_works(hass):
    entity = make_light(hass)
    entity._restore_state(State("light.contract", "on", {
        "color_mode": "hs", "brightness": 73, "hs_color": (123, 45),
    }), entity._config)
    assert entity.brightness == 73
    assert entity.hs_color == (123, 45)
