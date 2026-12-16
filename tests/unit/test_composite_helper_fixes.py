"""Render regressions for native and composite source helpers."""

import pytest
import yaml
from homeassistant.helpers.template import Template

from custom_components.virtual_layer import config_flow as cf
from custom_components.virtual_layer.const import (
    CONF_SOURCE_ENTITIES,
    CONF_TEMPLATE_SOURCES,
)


def _native(hass, platform, sources):
    return cf._native_reference_templates(
        platform, sources, [hass.states.get(source) for source in sources],
    )


def _render(hass, text, variables=None):
    return Template(text, hass).async_render(variables, parse_result=True)


def test_three_fan_sources_with_statement_reader(hass):
    sources = ["fan.first", "fan.second", "fan.missing"]
    for source, attributes in zip(sources, [{"percentage": 20}, {"percentage": 40}, {}], strict=True):
        hass.states.async_set(source, "on", attributes)
    text = _native(hass, "fan", sources)["percentage"]
    assert _render(hass, text) == 30
    # The statement reader must not leak its locals between sources/renders.
    hass.states.async_set(sources[2], "on", {"motor_speed": 500, "max_motor_speed": 1000})
    assert _render(hass, text) == pytest.approx((20 + 40 + 50) / 3)


@pytest.mark.parametrize(
    "platform,property_name,attributes,expected",
    [
        ("fan", "percentage", {"percentage": 40}, 40),
        ("fan", "speed_count", {"percentage_step": 25}, 4),
        ("fan", "oscillating", {"oscillating": True}, True),
        ("fan", "current_direction", {"direction": "reverse"}, "reverse"),
        ("climate", "current_temperature", {"current_temperature": 22}, 22),
        ("water_heater", "temperature_unit", {"unit_of_measurement": "°F"}, "°F"),
        ("select", "options", {"options": ["first"]}, ["first"]),
        ("tts", "default_options", {"default_options": {"voice": "a"}}, {"voice": "a"}),
    ],
)
def test_missing_native_properties_read_later_telemetry(hass, platform, property_name, attributes, expected):
    sources = [f"{platform}.first", f"{platform}.second"]
    for source in sources:
        hass.states.async_set(source, "on")
    text = _native(hass, platform, sources)[property_name]
    _render(hass, text)  # Safe before telemetry appears.
    hass.states.async_set(sources[1], "on", attributes)
    assert _render(hass, text) == expected


@pytest.mark.parametrize("bad_state", ["unknown", "unavailable"])
@pytest.mark.parametrize(
    "platform,property_name,good,stale,expected",
    [
        ("climate", "current_temperature", 20, 100, 20),
        ("fan", "preset_mode", "sleep", "turbo", "sleep"),
        ("fan", "oscillating", True, False, True),
        ("select", "options", ["one"], ["stale"], ["one"]),
        ("tts", "default_options", {"voice": "one"}, {"voice": "stale"}, {"voice": "one"}),
    ],
)
def test_native_readers_exclude_stale_attributes(hass, bad_state, platform, property_name, good, stale, expected):
    # Put the unavailable source first to exercise first-known selection too.
    sources = [f"{platform}.stale", f"{platform}.good"]
    hass.states.async_set(sources[0], "on", {property_name: stale})
    hass.states.async_set(sources[1], "on", {property_name: good})
    text = _native(hass, platform, sources)[property_name]
    hass.states.async_set(sources[0], bad_state, {property_name: stale})
    assert _render(hass, text) == expected
    hass.states.async_set(sources[0], "on", {property_name: stale})
    # Recovery remains dynamic using the same generated template.
    assert _render(hass, text) is not None


@pytest.mark.parametrize("values,expected", [([1, 10], 5.5), ([1, 2, 100], 1.5)])
def test_numeric_outliers_require_three_values(hass, values, expected):
    sources = [f"sensor.value_{index}" for index in range(len(values))]
    for source, value in zip(sources, values, strict=True):
        hass.states.async_set(source, str(value))
    text = cf._robust_average_helper_template([f"states({source!r})" for source in sources])
    assert _render(hass, text) == expected
    kept = cf._filtered_numeric_values(values)
    assert sum(kept) / len(kept) == expected


@pytest.mark.parametrize("replacement", ["unavailable", None, ["bad"], 7])
def test_mapping_attribute_merge_rejects_changed_runtime_types(hass, replacement):
    sources = ["sensor.first", "sensor.second"]
    snapshots = [{"first": 1, "shared": "first"}, {"second": 2, "shared": "second"}]
    for source, value in zip(sources, snapshots, strict=True):
        hass.states.async_set(source, "on", {"metadata": value})
    text = cf._merged_attribute_template(sources, "metadata", snapshots)
    assert _render(hass, text) == {"first": 1, "second": 2, "shared": "second"}
    hass.states.async_set(sources[1], "on", {"metadata": replacement})
    assert _render(hass, text) == snapshots[0]


@pytest.mark.parametrize("platform", ["fan", "sensor"])
@pytest.mark.parametrize("saved_profile", [False, True])
def test_previous_helpers_are_recognized_for_automatic_updates(hass, platform, saved_profile):
    sources = [f"{platform}.first", f"{platform}.second"]
    for source in sources:
        hass.states.async_set(source, "1" if platform == "sensor" else "on", {"metadata": {"a": 1}})
    legacy = cf._reference_entity_defaults(hass, sources, _legacy_helpers=True)
    entity = {
        CONF_SOURCE_ENTITIES: sources,
        CONF_TEMPLATE_SOURCES: yaml.safe_load(legacy[cf.CONF_TEMPLATE_SOURCES_JSON]),
    }
    if saved_profile:
        entity[cf.CONF_AUTO_HELPER] = cf._auto_helper_profile(legacy)
    profile = cf._existing_auto_helper_profile(hass, entity, legacy)
    assert profile is not None
    assert cf._auto_helper_templates_match(legacy, profile)
    current = cf._reference_entity_defaults(hass, sources)
    assert profile[cf.CONF_ATTRIBUTE_TEMPLATES_JSON] == legacy[cf.CONF_ATTRIBUTE_TEMPLATES_JSON]
    refreshed = cf._reference_edit_defaults(legacy, current, profile)
    assert refreshed[cf.CONF_NATIVE_VALUE_TEMPLATES] == current[cf.CONF_NATIVE_VALUE_TEMPLATES]
    assert refreshed[cf.CONF_ATTRIBUTE_TEMPLATES_JSON] == current[cf.CONF_ATTRIBUTE_TEMPLATES_JSON]
    if platform == "fan":
        assert profile[cf.CONF_NATIVE_VALUE_TEMPLATES] == legacy[cf.CONF_NATIVE_VALUE_TEMPLATES]
        assert profile[cf.CONF_NATIVE_VALUE_TEMPLATES] != current[cf.CONF_NATIVE_VALUE_TEMPLATES]
        text = refreshed[cf.CONF_NATIVE_VALUE_TEMPLATES]["percentage"]
        hass.states.async_set(sources[1], "on", {"percentage": 50})
        assert _render(hass, text) == 50
        customized = dict(legacy)
        customized[cf.CONF_NATIVE_VALUE_TEMPLATES] = {
            **legacy[cf.CONF_NATIVE_VALUE_TEMPLATES], "speed_count": "{{ 42 }}",
        }
        # Recover the old baseline while retaining one independently edited
        # native field; unchanged siblings must still regenerate automatically.
        recovered = cf._existing_auto_helper_profile(hass, entity, customized)
        updated = cf._reference_edit_defaults(customized, current, recovered)
        assert updated[cf.CONF_NATIVE_VALUE_TEMPLATES]["speed_count"] == "{{ 42 }}"
        assert _render(hass, updated[cf.CONF_NATIVE_VALUE_TEMPLATES]["percentage"]) == 50
    else:
        assert profile[cf.CONF_VALUE_TEMPLATE] != current[cf.CONF_VALUE_TEMPLATE]
