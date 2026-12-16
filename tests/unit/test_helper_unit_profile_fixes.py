"""Source helpers preserve display units and Matter colour capabilities."""

import pytest
from homeassistant.components.light import ColorMode
from homeassistant.helpers.template import Template
from homeassistant.util import color as color_util
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

from custom_components.virtual_layer import config_flow as cf
from custom_components.virtual_layer.config_flow import CONF_NATIVE_VALUE_TEMPLATES
from custom_components.virtual_layer.const import CONF_SOURCE_ENTITIES
from custom_components.virtual_layer.light import LIGHT_SCHEMA, VirtualLight
from custom_components.virtual_layer.climate import CLIMATE_SCHEMA, VirtualClimate


def render(hass, text):
    return Template(text, hass).async_render(parse_result=True)


@pytest.mark.parametrize("count", [1, 2])
def test_climate_source_helpers_use_display_temperature_unit(hass, count):
    hass.config.units = US_CUSTOMARY_SYSTEM
    attributes = {
        "current_temperature": 68, "temperature": 72,
        "target_temp_high": 75, "target_temp_low": 65,
        "min_temp": 45, "max_temp": 95, "target_temp_step": 1,
    }
    sources = [f"climate.source_{index}" for index in range(count)]
    for source in sources:
        hass.states.async_set(source, "heat", attributes)
    defaults = cf._reference_entity_defaults(hass, sources)
    templates = defaults[CONF_NATIVE_VALUE_TEMPLATES]
    assert render(hass, templates["temperature_unit"]) == "°F"
    for name, value in attributes.items():
        native_name = {
            "temperature": "target_temperature",
            "target_temp_high": "target_temperature_high",
            "target_temp_low": "target_temperature_low",
        }.get(name, name)
        if name != "target_temp_step":
            assert render(hass, templates[native_name]) == value
    climate = VirtualClimate(CLIMATE_SCHEMA({
        "name": "Display", "entity_id": "climate.display",
    }), False)
    climate.hass = hass
    climate._create_state(climate._config)
    for name, text in templates.items():
        climate._apply_native_template_value(name, render(hass, text))
    assert climate.temperature_unit == "°F"
    assert climate.target_temperature_step == 1

    legacy = cf._reference_entity_defaults(hass, sources, _legacy_helpers=True)
    profile = cf._existing_auto_helper_profile(
        hass, {CONF_SOURCE_ENTITIES: sources}, legacy,
    )
    assert profile is not None
    upgraded = cf._reference_edit_defaults(legacy, defaults, profile)
    assert render(hass, upgraded[CONF_NATIVE_VALUE_TEMPLATES]["temperature_unit"]) == "°F"


@pytest.mark.parametrize("mode,channels", [
    ("rgb", (255, 0, 0)), ("rgbw", (255, 0, 0, 40)),
    ("rgbww", (255, 0, 0, 40, 20)),
])
@pytest.mark.parametrize("extra_modes", [[], ["brightness", "color_temp"]])
def test_single_rgb_source_keeps_matter_colour(hass, mode, channels, extra_modes):
    attributes = {
        "supported_color_modes": [mode, *extra_modes], "color_mode": mode,
        "brightness": 100, f"{mode}_color": channels,
    }
    hass.states.async_set("light.source", "on", attributes)
    defaults = cf._reference_entity_defaults(hass, ["light.source"])
    templates = defaults[CONF_NATIVE_VALUE_TEMPLATES]
    modes = render(hass, templates["supported_color_modes"])
    assert "hs" in modes
    if "color_temp" in extra_modes:
        assert "color_temp" in modes
    entity = VirtualLight(LIGHT_SCHEMA({
        "name": "Profile", "entity_id": "light.profile",
        "matter_light_type": "extended_color",
    }), False)
    entity.hass = hass
    entity._create_state(entity._config)
    # Existing persisted raw source helpers must also be safe at runtime.
    entity._apply_native_template_value("supported_color_modes", [mode, *extra_modes])
    assert ColorMode.HS in entity.supported_color_modes
    entity._apply_native_template_value("brightness", 100)
    entity._apply_native_template_value("color_mode", mode)
    entity._apply_native_template_value(f"{mode}_color", channels)
    entity._native_templates_applied()
    rgb = channels
    if mode == "rgbw":
        rgb = color_util.color_rgbw_to_rgb(*channels)
    elif mode == "rgbww":
        rgb = color_util.color_rgbww_to_rgb(*channels, 1000, 40000)
    assert entity.color_mode == ColorMode.HS
    assert entity.brightness == 100
    assert entity.hs_color == pytest.approx(color_util.color_RGB_to_hs(*rgb))
    for name, text in sorted(templates.items(), key=lambda item: entity._native_template_priority(item[0])):
        if name not in {"effect", "effect_list"}:
            entity._apply_native_template_value(name, render(hass, text))
    entity._native_templates_applied()
    assert entity.color_mode == ColorMode.HS
    assert entity.hs_color == pytest.approx(color_util.color_RGB_to_hs(*rgb))

    legacy = cf._reference_entity_defaults(hass, ["light.source"], _legacy_helpers=True)
    profile = cf._existing_auto_helper_profile(
        hass, {CONF_SOURCE_ENTITIES: ["light.source"]}, legacy,
    )
    assert profile is not None
    upgraded = cf._reference_edit_defaults(legacy, defaults, profile)
    assert upgraded[CONF_NATIVE_VALUE_TEMPLATES] == templates


@pytest.mark.parametrize("profile", ["dimmable", "color_temperature"])
def test_rgb_source_preserves_level_in_brightness_profile(hass, profile):
    entity = VirtualLight(LIGHT_SCHEMA({
        "name": "Level", "entity_id": "light.level", "matter_light_type": profile,
    }), False)
    entity.hass = hass
    entity._create_state(entity._config)
    entity._apply_native_template_value("supported_color_modes", ["rgb"])
    entity._apply_native_template_value("color_mode", "rgb")
    entity._apply_native_template_value("brightness", 100)
    entity._native_templates_applied()
    assert entity.supported_color_modes == {ColorMode.BRIGHTNESS}
    assert entity.color_mode == ColorMode.BRIGHTNESS
    assert entity.brightness == 100
