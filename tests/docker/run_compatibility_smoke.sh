#!/bin/sh
set -eu

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
COMPOSE_FILE="$SCRIPT_DIR/docker-compose.yml"

docker compose -f "$COMPOSE_FILE" pull homeassistant
docker compose -f "$COMPOSE_FILE" run --rm --no-deps -T \
  -e PYTHONPATH=/config \
  --entrypoint python \
  homeassistant - <<'PY'
import asyncio
import copy
import math
import os
import tempfile
from datetime import timedelta
from threading import get_ident
from unittest.mock import AsyncMock, Mock, patch
from pathlib import Path
from io import BytesIO

import yaml
from PIL import Image
from homeassistant import bootstrap, loader
from homeassistant.components.climate import HVACMode
from homeassistant.helpers.data_entry_flow import FlowManagerResourceView
from homeassistant.components.camera import CameraEntityFeature
from homeassistant.components.light import ColorMode, LightEntityFeature
from homeassistant.components.sensor import DEVICE_CLASS_UNITS
from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import __version__ as HA_VERSION
from homeassistant.core import HomeAssistant, HassJob, State
from homeassistant.util import dt as dt_util
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component

from custom_components.virtual_layer import get_entity_from_domain, number, sensor
from custom_components.virtual_layer.camera import CAMERA_SCHEMA, VirtualCamera
from custom_components.virtual_layer.climate import CLIMATE_SCHEMA, VirtualClimate
from custom_components.virtual_layer.config_flow import (
    ACTION_EDIT_ENTITY,
    CONF_ACTION,
    CONF_ADD_FIRST_ENTITY,
    CONF_DOMAIN_OPTIONS_JSON,
    CONF_ENTITY_KEY,
    CONF_ENTITY_NAME,
    CONF_HELPER_UPDATE_MODE,
    CONF_NATIVE_VALUE_TEMPLATES,
    CONF_REFERENCE_ENTITY_ID,
    CONF_SENSOR_AGGREGATION,
    CONF_SENSOR_CONVERSION,
    CONF_USE_TEMPLATE_HELPER,
    HELPER_UPDATE_FORCE,
    _apply_sensor_conversion_defaults,
    _flatten_entity_form_sections,
    _motion_hold_schema,
    _sensor_conversion_choices,
)
from custom_components.virtual_layer.const import (
    ATTR_GROUP_NAME,
    COMPONENT_DOMAIN,
    CONF_INITIAL_VALUE,
    CONF_NATIVE_TEMPLATES,
    CONF_VALUE_TEMPLATE,
)
from custom_components.virtual_layer.light import LIGHT_SCHEMA, VirtualLight
from custom_components.virtual_layer.sensor import SENSOR_SCHEMA, VirtualSensor
from custom_components.virtual_layer.device_tracker import VirtualDeviceTracker
from custom_components.virtual_layer.entity import VirtualEntity
from custom_components.virtual_layer.vacuum import VACUUM_SCHEMA, VirtualVacuum


climate_config = CLIMATE_SCHEMA({
    "name": "Docker Climate",
    "entity_id": "climate.docker_climate",
    "initial_value": "heat",
    "hvac_modes": ["off", "heat"],
    "native_templates": {
        "hvac_action": "{{ <HVACAction.HEATING: 'heating'> }}",
    },
})
# Home Assistant's template validator requires its event loop. Add these after
# the synchronous schema smoke so this container test can cover runtime repair.
climate_config.update({
    "value_template": "{{ <HVACMode.HEAT: 'heat'> }}",
    "availability_template": "{{ <LegacyFlag.YES: True> }}",
    "icon_template": "{{ <LegacyIcon.FIRE: 'mdi:fire'> }}",
    "attribute_templates": {
        "source_type": "{{ <LegacySource.VIRTUAL: 'virtual'> }}",
    },
    "event_hooks": [{
        "trigger": "event",
        "event_type": "docker_test",
        "value_template": "{{ <HVACMode.HEAT: 'heat'> }}",
    }],
    "command_actions": {
        "set_temperature": [{
            "variables": {
                "legacy_limit": "{{ <LegacyLimit.MAX: 100> }}",
            },
        }],
    },
})
climate = VirtualClimate(climate_config, False)
vacuum = VirtualVacuum(
    VACUUM_SCHEMA({
        "name": "Docker Vacuum",
        "entity_id": "vacuum.docker_vacuum",
        "initial_value": "docked",
        "fan_speed_list": ["quiet", "turbo"],
    }),
    False,
)
camera = VirtualCamera(
    CAMERA_SCHEMA({
        "name": "Docker Camera",
        "entity_id": "camera.docker_camera",
        "initial_value": "on",
        "stream_source": "rtsp://camera/live",
    }),
    False,
)
light = VirtualLight(
    LIGHT_SCHEMA({
        "name": "Docker Matter Light",
        "entity_id": "light.docker_matter_light",
        "initial_value": "off",
        "matter_light_type": "extended_color",
        "support_effect": True,
    }),
    False,
)

assert climate._native_templates["hvac_action"] == "{{ 'heating' }}"
assert climate._value_template == "{{ 'heat' }}"
assert climate._availability_template == "{{ True }}"
assert climate._icon_template == "{{ 'mdi:fire' }}"
assert climate._attribute_templates["source_type"] == "{{ 'virtual' }}"
assert climate._event_hooks[0]["value_template"] == "{{ 'heat' }}"
assert climate._command_actions["set_temperature"][0]["variables"] == {
    "legacy_limit": "{{ 100 }}",
}
assert int(vacuum.supported_features) >= 0
# A copied, non-streaming source can contribute an ON_OFF-only mask before the
# user adds a direct H.264 URL. The URL must remain authoritative for STREAM.
camera._apply_native_template_value("supported_features", 1)
camera._sync_stream_capabilities()
assert CameraEntityFeature.STREAM in camera.supported_features
assert camera.use_stream_for_stills
assert light.supported_color_modes == {
    ColorMode.HS,
    ColorMode.XY,
    ColorMode.COLOR_TEMP,
}
assert LightEntityFeature.EFFECT not in light.supported_features
assert LightEntityFeature.FLASH not in light.supported_features
for property_name, value in {
    "brightness": 128, "color_mode": "hs", "color_temp_kelvin": 4000,
    "hs_color": [120, 50], "xy_color": [0.25, 0.5],
    "rgb_color": [10, 20, 30], "rgbw_color": [10, 20, 30, 40],
    "rgbww_color": [10, 20, 30, 40, 50],
}.items():
    light._apply_native_template_value(property_name, value)
    previous = getattr(light, property_name)
    for missing in (None, "None", "", "unknown", "unavailable"):
        assert not light._apply_native_template_value(property_name, missing)
        assert getattr(light, property_name) == previous
assert sensor.UNITS_OF_MEASUREMENT["carbon_dioxide"] == (
    number.CONCENTRATION_PARTS_PER_MILLION
)
assert sensor.UNITS_OF_MEASUREMENT["pm25"] == (
    number.CONCENTRATION_MICROGRAMS_PER_CUBIC_METER
)


async def test_sensor_conversion_runtime():
    hass = HomeAssistant(tempfile.mkdtemp())
    try:
        from homeassistant.helpers.template import Template
        from custom_components.virtual_layer.air_quality_options import LEVELS, generate
        from custom_components.virtual_layer.fan import FAN_SCHEMA, VirtualFan
        from custom_components.virtual_layer.humidifier import HUMIDIFIER_SCHEMA, VirtualHumidifier

        for domain, cls, schema, extra in (
            ("fan", VirtualFan, FAN_SCHEMA, {"speed_count": 5}),
            ("climate", VirtualClimate, CLIMATE_SCHEMA, {"hvac_modes": ["off", "heat"]}),
            ("humidifier", VirtualHumidifier, HUMIDIFIER_SCHEMA, {}),
        ):
            source = f"{domain}.fast_reply_source"
            on_state = "heat" if domain == "climate" else "on"
            hass.states.async_set(source, on_state, {"percentage": 60})
            entity = cls(schema({
                "name": "Fast reply", "entity_id": f"{domain}.fast_reply_target",
                "initial_value": "off", "persistent": False, **extra,
                "source_entities": [source],
                "value_template": "{{ states('" + source + "') }}",
                "command_actions": {"turn_off": [{"action": "virtual_test.fast_reply"}]},
            }), False)
            entity.hass = hass
            entity._create_state(entity._config)
            entity._setup_templates()
            entity.async_write_ha_state = Mock()
            entity._schedule_state_update = Mock()

            async def fast_reply(call):
                hass.states.async_set(source, "off", {"percentage": 0})
                await asyncio.sleep(0)
                hass.states.async_set(source, on_state, {"percentage": 40})
                await asyncio.sleep(0)

            hass.services.async_register("virtual_test", "fast_reply", fast_reply)
            await entity.async_turn_off()
            assert (entity.hvac_mode == HVACMode.HEAT if domain == "climate" else entity.is_on)
            await entity.async_will_remove_from_hass()
        print("Command response Docker passed: fan, climate and humidifier preserve fast replies (simulated sources)")

        from custom_components.virtual_layer.cover import COVER_SCHEMA, VirtualCover
        from custom_components.virtual_layer.valve import VALVE_SCHEMA, VirtualValve
        from custom_components.virtual_layer.lock import LOCK_SCHEMA, VirtualLock
        from custom_components.virtual_layer.water_heater import ENTITY_CLASS, ENTITY_SCHEMA

        heater = ENTITY_CLASS(ENTITY_SCHEMA({
            "name": "Native heater", "entity_id": "water_heater.native_regression",
            "initial_value": "Eco", "operation_list": ["off", "Eco"],
            "min_temp": 35, "max_temp": 85, "current_temperature": 20,
        }), False)
        heater.hass = hass
        heater._create_state(heater._config)
        assert heater.current_operation == "Eco" and heater.current_temperature == 20
        heater._restore_state(State(heater.entity_id, "Eco", {"current_temperature": 95}), heater._config)
        heater._native_templates_applied()
        assert heater.current_operation == "Eco" and heater.current_temperature == 95
        for domain, cls, schema in (("cover", VirtualCover, COVER_SCHEMA), ("valve", VirtualValve, VALVE_SCHEMA)):
            moving = cls(schema({
                "name": "Moving", "entity_id": f"{domain}.native_regression",
                "initial_value": "open",
                "native_templates": {"is_closing": "{{ true }}", "current_position": "{{ 25 }}"},
            }), False)
            moving.hass = hass
            moving._create_state(moving._config)
            moving._schedule_state_update = Mock()
            moving._apply_templates()
            assert moving.state == "closing" and moving._current_position == 25
        lock = VirtualLock(hass, LOCK_SCHEMA({
            "name": "Lock", "entity_id": "lock.native_regression", "locking_time": 5,
        }), False)
        lock.hass = hass
        lock._create_state(lock._config)
        lock.async_write_ha_state = Mock()
        await lock.async_unlock()
        assert lock.is_unlocking and lock._timer_handle is not None
        lock.set_state("locking")
        assert lock.is_locking and lock._timer_handle is None
        lock._apply_native_template_value("is_locked", True)
        lock._native_templates_applied()
        assert lock.is_locked and not lock.is_locking
        await lock.async_will_remove_from_hass()
        print("Native state Docker passed: heater measurements and mode case, cover/valve motion, lock timer replacement")

        from importlib import import_module
        from custom_components.virtual_layer.config_flow import InvalidJson, _parse_json_object, _platform_schema

        for optimistic in (False, True):
            for domain, command, invalid, valid, extra in (
                ("select", "select_option", {"option": "bad"}, {"option": "boost"}, {"options": ["eco", "boost"]}),
                ("text", "set_value", {"value": "bad"}, {"value": "123"}, {"pattern": "[0-9]+"}),
                ("number", "set_native_value", {"value": float("nan")}, {"value": 50}, {"min": 0, "max": 100}),
                ("valve", "set_valve_position", {"position": True}, {"position": 50}, {}),
            ):
                module = import_module(f"custom_components.virtual_layer.{domain}")
                cls = getattr(module, "ENTITY_CLASS", None) or getattr(module, "Virtual" + domain.title())
                entity = cls(_platform_schema(domain)({
                    "name": "Validated command", "entity_id": f"{domain}.validated_command",
                    "initial_value": "0" if domain == "number" else "off",
                    "command_actions": {command: {
                        "sequence": [{"action": "virtual_test.capture_validated"}],
                        "optimistic": optimistic,
                    }}, **extra,
                }), False)
                entity.hass = hass
                entity._create_state(entity._config)
                entity.async_write_ha_state = Mock()
                entity._schedule_state_update = Mock()
                capture = AsyncMock()
                hass.services.async_register("virtual_test", "capture_validated", capture)
                before = entity.state
                try:
                    await getattr(entity, f"async_{command}")(**invalid)
                except (TypeError, ValueError):
                    pass
                else:
                    raise AssertionError(f"Invalid {domain}.{command} was accepted")
                capture.assert_not_awaited()
                assert entity.state == before
                await getattr(entity, f"async_{command}")(**valid)
                capture.assert_awaited_once()
                if not optimistic:
                    assert entity.state == before
                await entity.async_will_remove_from_hass()
        for payload in ({"nested": [float("inf")]}, "nested: .nan", "nested:\n  1: wrong", '{"nested": 1e999}', '{"key": 1, "key": 2}'):
            try:
                _parse_json_object(payload, "attributes_json")
            except InvalidJson:
                pass
            else:
                raise AssertionError("Lossy structured configuration was accepted")
        print("Command validation Docker passed: invalid inputs block HA actions; valid retries and both optimistic modes work; lossy structured values rejected")

        from custom_components.virtual_layer.media_player import ENTITY_CLASS as MediaPlayer, ENTITY_SCHEMA as MEDIA_SCHEMA
        player = MediaPlayer(MEDIA_SCHEMA({
            "name": "Dynamic choices", "sound_mode_list": ["movie", "music"],
            "sound_mode": "movie",
        }), False)
        assert player.sound_mode == "movie" and player.sound_mode_list == ["movie", "music"]
        for choices, selected, value in (("source_list", "source", "TV"), ("sound_mode_list", "sound_mode", "music")):
            player._apply_native_template_value(choices, [value])
            player._apply_native_template_value(selected, value)
            player._native_templates_applied()
            assert getattr(player, selected) == value
            player._apply_native_template_value(choices, [])
            player._apply_native_template_value(selected, value)
            player._native_templates_applied()
            assert getattr(player, selected) is None
        vacuum = VirtualVacuum(VACUUM_SCHEMA({"name": "Dynamic vacuum", "fan_speed_list": ["quiet"]}), False)
        vacuum._apply_native_template_value("fan_speed", "quiet")
        vacuum._native_templates_applied()
        assert vacuum.fan_speed == "quiet"
        vacuum._apply_native_template_value("fan_speed_list", [])
        vacuum._native_templates_applied()
        assert vacuum.fan_speed is None
        print("Dynamic choices Docker passed: empty media source/sound-mode and vacuum fan-speed lists clear stale selections")

        from custom_components.virtual_layer import boiler_control as bc
        hass.states.async_set("climate.dynamic_source", "heat", {
            "current_temperature": 45, "temperature": 40,
            "min_temp": 25, "max_temp": 65, "target_temp_step": 0.5,
        })
        hass.states.async_set("sensor.dynamic_room", "20", {"unit_of_measurement": "°C"})
        dynamic = VirtualClimate(CLIMATE_SCHEMA({
            "name": "Dynamic boiler", "entity_id": "climate.dynamic_virtual",
            "initial_value": "heat", "hvac_modes": ["off", "heat"],
            "source_entities": ["climate.dynamic_source"],
            "boiler_room_temperature_entity_id": ["sensor.dynamic_room"],
            "boiler_temperature_calibration_template": "{{ temperature * 1.5 + 2.5 }}",
            bc.ENABLED: True,
        }), False)
        dynamic.hass = hass
        dynamic._create_state(dynamic._config)
        dynamic.async_write_ha_state = Mock()
        dynamic._schedule_state_update = Mock()
        dynamic_calls = []
        async def capture_dynamic(call):
            dynamic_calls.append(call)
        hass.services.async_register("climate", "set_temperature", capture_dynamic)
        await dynamic.async_set_temperature(temperature=26)
        await dynamic._async_boiler_update(1000)
        await dynamic._async_boiler_update(1060)
        assert len(dynamic_calls) == 1
        assert dynamic_calls[0].data["temperature"] == 42
        assert dynamic.target_temperature == 26
        print("Dynamic boiler smoke passed: native room target, periodic calibrated script, rate limit")

        # UI response serialization happens after the flow manager advances.
        # Custom validators here strand the browser on the previous form.
        FlowManagerResourceView(None)._prepare_result_json({
            "type": FlowResultType.FORM,
            "data_schema": _motion_hold_schema({}),
        })
        hass.states.async_set("climate.enum_source", "cool", {
            "hvac_modes": [HVACMode.OFF, HVACMode.COOL],
        })
        enum_climate = VirtualClimate(CLIMATE_SCHEMA({
            "name": "Enum Climate", "entity_id": "climate.enum_virtual",
            "initial_value": "off", "hvac_modes": ["off", "heat"],
            "native_templates": {
                "hvac_modes": "{{ state_attr('climate.enum_source', 'hvac_modes') }}",
            },
        }), False)
        enum_climate.hass = hass
        enum_climate.async_schedule_update_ha_state = lambda *args, **kwargs: None
        enum_climate._create_state(enum_climate._config)
        assert enum_climate._apply_restore_prerequisite_templates()
        assert enum_climate.hvac_modes == [HVACMode.OFF, HVACMode.COOL]
        hass.states.async_set("climate.enum_source", "heat", {
            "hvac_modes": [HVACMode.OFF, HVACMode.HEAT],
        })
        enum_climate._apply_templates()
        assert enum_climate.hvac_modes == [HVACMode.OFF, HVACMode.HEAT]

        hass.states.async_set("sensor.aq_a", "0.005", {"unit_of_measurement": "mg/m³"})
        hass.states.async_set("sensor.aq_b", "25", {"unit_of_measurement": "μg/m³"})
        recipe = {
            "mode": "measurement", "sources": ["sensor.aq_a", "sensor.aq_b"],
            "unit": "μg/m³", "thresholds": [10, 20, 30, 40, 50],
            "levels": list(LEVELS), "multiplier": 2,
            "boundary_rule": "lower_inclusive",
        }
        for reducer, expected in (("per_source", "fair"), ("mean", "poor"),
                                  ("median", "poor"), ("minimum", "fair"),
                                  ("maximum", "extremely_poor")):
            helper = Template(generate({**recipe, "reducer": reducer}), hass)
            assert helper.async_render() == expected, (reducer, helper.async_render())
        hass.states.async_set(
            "climate.docker_source",
            "heat",
            {"current_temperature": 21.5, "temperature_unit": "°C"},
        )
        defaults = _apply_sensor_conversion_defaults(
            hass,
            {CONF_ENTITY_NAME: "Docker Converted Sensor"},
            _sensor_conversion_choices(["climate.docker_source"], hass)[
                "climate.docker_source:current_temperature"
            ],
        )
        config = {
            "name": "Docker Converted Sensor",
            "entity_id": "sensor.docker_converted_sensor",
            "initial_value": defaults[CONF_INITIAL_VALUE],
            CONF_VALUE_TEMPLATE: defaults[CONF_VALUE_TEMPLATE],
            CONF_NATIVE_TEMPLATES: defaults[CONF_NATIVE_VALUE_TEMPLATES],
            **yaml.safe_load(defaults[CONF_DOMAIN_OPTIONS_JSON]),
        }
        converted = VirtualSensor(SENSOR_SCHEMA(config), False)
        converted.hass = hass
        converted._create_state(converted._config)
        converted.async_schedule_update_ha_state = lambda *args, **kwargs: None
        converted._apply_templates()
        assert converted.native_value == "21.5"
        assert str(converted.device_class) == "temperature"
        assert str(converted.state_class) == "measurement"
        assert converted.native_unit_of_measurement == "°C"

        hass.states.async_set("light.docker_first", "on", {"brightness": 255})
        hass.states.async_set("light.docker_second", "on", {"brightness": 0})
        choices = _sensor_conversion_choices(
            ["light.docker_first", "light.docker_second"], hass
        )
        defaults = _apply_sensor_conversion_defaults(
            hass,
            {CONF_ENTITY_NAME: "Docker Brightness Sensor"},
            choices["brightness"],
        )
        rendered = converted._render_template(defaults[CONF_VALUE_TEMPLATE])
        assert float(rendered) == 50.0
        hass.states.async_set("light.docker_second", "on", {})
        rendered = converted._render_template(defaults[CONF_VALUE_TEMPLATE])
        assert float(rendered) == 100.0

        hass.states.async_set(
            "sensor.docker_pm25_micrograms",
            "10",
            {"device_class": "pm25", "unit_of_measurement": "µg/m³"},
        )
        hass.states.async_set(
            "sensor.docker_pm25_milligrams",
            "0.02",
            {"device_class": "pm25", "unit_of_measurement": "mg/m³"},
        )
        choices = _sensor_conversion_choices(
            [
                "sensor.docker_pm25_micrograms",
                "sensor.docker_pm25_milligrams",
            ],
            hass,
        )
        defaults = _apply_sensor_conversion_defaults(
            hass,
            {CONF_ENTITY_NAME: "Docker PM2.5 Sensor"},
            choices["state"],
        )
        pm25_config = {
            "name": "Docker PM2.5 Sensor",
            "entity_id": "sensor.docker_pm25_sensor",
            "initial_value": defaults[CONF_INITIAL_VALUE],
            CONF_VALUE_TEMPLATE: defaults[CONF_VALUE_TEMPLATE],
            CONF_NATIVE_TEMPLATES: defaults[CONF_NATIVE_VALUE_TEMPLATES],
            **yaml.safe_load(defaults[CONF_DOMAIN_OPTIONS_JSON]),
        }
        pm25 = VirtualSensor(SENSOR_SCHEMA(pm25_config), False)
        pm25.hass = hass
        pm25._create_state(pm25._config)
        pm25.async_schedule_update_ha_state = lambda *args, **kwargs: None
        pm25._apply_templates()
        assert float(pm25.native_value) == 15.0
        assert str(pm25.device_class) == "pm25"
        assert str(pm25.state_class) == "measurement"
        assert pm25.native_unit_of_measurement == "μg/m³"
        assert pm25.native_unit_of_measurement in DEVICE_CLASS_UNITS[
            str(pm25.device_class)
        ]

        pollution_cases = (
            ("pm10", "μg/m³", 30, "ug/m3", 10, "μg/m³", 20),
            ("carbon_dioxide", "ppm", 800, "ppb", 600000, "ppm", 700),
            ("carbon_monoxide", "ppb", 1000, "ppm", 3, "ppm", 2),
            ("volatile_organic_compounds", "ppb", 100, "mg/m³", 0.45, "mg/m³", 0.45),
            (None, "Bq/m³", 37, "pCi/L", 1, "Bq/m³", 37),
        )
        for index, (
            device_class,
            first_unit,
            first_value,
            second_unit,
            second_value,
            expected_unit,
            expected_value,
        ) in enumerate(pollution_cases):
            source_ids = (
                f"sensor.docker_pollution_{index}_first",
                f"sensor.docker_pollution_{index}_second",
            )
            for entity_id, value, unit in (
                (source_ids[0], first_value, first_unit),
                (source_ids[1], second_value, second_unit),
            ):
                attributes = {"unit_of_measurement": unit}
                if device_class is not None:
                    attributes["device_class"] = device_class
                hass.states.async_set(entity_id, str(value), attributes)
            defaults = _apply_sensor_conversion_defaults(
                hass,
                {CONF_ENTITY_NAME: f"Docker Pollution Sensor {index}"},
                _sensor_conversion_choices(source_ids, hass)["state"],
            )
            options = yaml.safe_load(defaults[CONF_DOMAIN_OPTIONS_JSON])
            rendered = float(converted._render_template(defaults[CONF_VALUE_TEMPLATE]))
            assert math.isclose(rendered, expected_value), (device_class, rendered, expected_value)
            assert options["unit_of_measurement"] == expected_unit
            assert options.get("class") == device_class
            if device_class is not None:
                assert expected_unit in DEVICE_CLASS_UNITS[device_class]
    finally:
        await hass.async_stop()


asyncio.run(test_sensor_conversion_runtime())


def suggested_form_values(schema):
    """Submit the ID displayed by the frontend unless the test clears it."""
    values = schema({})
    for marker in schema.schema:
        if marker == "entity_id" and marker.description:
            values["entity_id"] = marker.description["suggested_value"]
    return values


async def configure_flow(manager, result, user_input):
    """Submit one real Home Assistant config/options flow step."""
    result = await manager.async_configure(result["flow_id"], user_input)
    assert not result.get("errors"), result.get("errors")
    if result.get("data_schema") is not None:
        FlowManagerResourceView(manager)._prepare_result_json(result)
    return result


async def test_media_control_labels(hass, entry):
    """Exercise real HA registry ownership and reload for bridge labels."""
    from homeassistant.helpers import label_registry as lr
    registry = er.async_get(hass)
    labels = lr.async_get(hass)
    options = copy.deepcopy(dict(entry.options))
    group = next(iter(options["devices"]))
    player = {"platform": "media_player", "name": "Docker media controls",
              "entity_id": "media_player.docker_controls", "initial_value": "off",
              "matterbridge_controls_enabled": True,
              "matterbridge_control_label": "docker-media-controls"}
    options["devices"][group].append(player)
    hass.config_entries.async_update_entry(entry, options=options)
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    label = labels.async_get_label_by_name("docker-media-controls")
    assert label is not None
    assert registry.async_get("media_player.docker_controls").labels == {label.label_id}
    user_label = labels.async_create("Docker user label")
    registry.async_update_entity("media_player.docker_controls", labels={label.label_id, user_label.label_id})
    options = copy.deepcopy(dict(entry.options))
    for configured in options["devices"][group]:
        if configured.get("entity_id") == "media_player.docker_controls":
            configured["matterbridge_controls_enabled"] = False
    hass.config_entries.async_update_entry(entry, options=options)
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert registry.async_get("media_player.docker_controls").labels == {user_label.label_id}
    assert labels.async_get_label(label.label_id) is not None
    print("Media controls Docker passed: automatic label, reload, disable, preserved user label")


async def test_tracker_timer_dispatch(hass):
    """Exercise HA's real timer-job dispatch for both tracker helper modes."""
    periodic_sensor = VirtualSensor({
        "name": "Docker Periodic", "entity_id": "sensor.docker_periodic",
        "pull_interval": 60, "persistent": False,
    }, False)
    periodic_sensor.hass = hass
    callbacks = []
    threads = []
    with (
        patch.object(periodic_sensor, "_apply_templates", side_effect=lambda: threads.append(get_ident())),
        patch("custom_components.virtual_layer.entity.async_track_time_interval",
              side_effect=lambda _hass, action, interval: callbacks.append(action) or (lambda: None)),
    ):
        periodic_sensor._setup_templates()
        assert len(callbacks) == 1
        hass.async_run_hass_job(HassJob(callbacks[0]), dt_util.utcnow())
        await hass.async_block_till_done()
        assert threads == [hass.loop_thread_id], threads
    for polygon in (False, True):
        tracker = VirtualDeviceTracker({
            "name": "Docker Timer", "entity_id": "device_tracker.docker_timer",
            "initial_value": "not_home", "persistent": False,
            "location_helper": {"distance_threshold_meters": 300},
        })
        tracker.hass = hass
        if polygon:
            tracker._polygon_config = {"geojson": None}
        callbacks = []
        threads = []
        method = "_update_polygon_from_sources" if polygon else "_update_location_from_sources"
        with (
            patch.object(VirtualEntity, "async_added_to_hass", new=AsyncMock()),
            patch.object(tracker, "_async_reload_polygon_zones", new=AsyncMock()),
            patch.object(tracker, method, side_effect=lambda: threads.append(get_ident())),
            patch("custom_components.virtual_layer.device_tracker.async_track_time_interval",
                  side_effect=lambda _hass, action, interval: callbacks.append(action) or (lambda: None)),
        ):
            await tracker.async_added_to_hass()
            threads.clear()
            assert len(callbacks) == 1
            hass.async_run_hass_job(HassJob(callbacks[0]), dt_util.utcnow())
            await hass.async_block_till_done()
            assert threads == [hass.loop_thread_id], (polygon, threads)


async def test_dawarich_http_tracking(hass):
    """Exercise self-signed HTTPS, UI validation and polygon selection in HA."""
    import ssl
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID
    from aiohttp import web
    from custom_components.virtual_layer.config_flow import _entity_schema, _async_build_entity_config

    timestamp = dt_util.utcnow().timestamp()
    requests = []

    async def points(request):
        assert request.headers.get("Authorization") == "Bearer docker-only-key"
        requests.append(request.path)
        return web.json_response([
            {"latitude": "37.5", "longitude": "127.0", "timestamp": timestamp, "accuracy": 12},
            {"latitude": 999, "longitude": 0, "timestamp": timestamp},
        ])

    async def visits(request):
        assert "start_at" in request.query and "end_at" in request.query
        return web.json_response([{"name": "Office", "started_at": timestamp - 60}])

    app = web.Application()
    app.router.add_get("/api/v1/points", points)
    app.router.add_get("/api/v1/visits", visits)
    runner = web.AppRunner(app)
    await runner.setup()
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = dt_util.utcnow()
    certificate = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
                   .public_key(key.public_key()).serial_number(x509.random_serial_number())
                   .not_valid_before(now - timedelta(days=1))
                   .not_valid_after(now + timedelta(days=1)).sign(key, hashes.SHA256()))
    with tempfile.TemporaryDirectory() as directory:
        cert_path = Path(directory) / "cert.pem"
        key_path = Path(directory) / "key.pem"
        cert_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
        key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM,
                             serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert_path, key_path)
    site = web.TCPSite(runner, "127.0.0.1", 0, ssl_context=context)
    await site.start()
    port = runner.addresses[0][1]
    try:
        for polygon in (False, True):
            form = _entity_schema({"platform": "device_tracker", "entity_name": "Dawarich Docker"})({})
            form.update({"device_name": "Dawarich Docker", "entity_id": "device_tracker.dawarich_docker"})
            form["dawarich_settings"].update({
                "dawarich_enabled": True, "dawarich_url": f"https://127.0.0.1:{port}",
                "dawarich_api_key": "docker-only-key", "dawarich_test_connection": True,
            })
            if polygon:
                form["domain_settings"]["polygon_geojson_json"] = {
                    "type": "Feature", "properties": {"name": "Office"},
                    "geometry": {"type": "Polygon", "coordinates": [[[126.9,37.4],[127.1,37.4],[127.1,37.6],[126.9,37.6],[126.9,37.4]]]},
                }
            _, config = await _async_build_entity_config(hass, form)
            tracker = VirtualDeviceTracker(config)
            tracker.hass = hass
            tracker.async_schedule_update_ha_state = Mock()
            tracker._create_state(config)
            if polygon:
                await tracker._async_reload_polygon_zones()
            await tracker._async_refresh_dawarich()
            assert tracker.latitude == 37.5, tracker.extra_state_attributes
            assert tracker.extra_state_attributes["dawarich_visit"]["name"] == "Office"
            assert tracker.extra_state_attributes["dawarich_stale"] is False
            assert "docker-only-key" not in str(tracker.extra_state_attributes)
            if polygon:
                assert tracker.extra_state_attributes["polygon_zone"] == "Office"
            await tracker.async_will_remove_from_hass()
        assert len(requests) == 4
        print("Dawarich HTTPS smoke passed: self-signed certificate, UI connection test, visits, standalone/polygon GPS, credential isolation")
    finally:
        await runner.cleanup()


async def test_local_presence(hass):
    """Exercise the real HA scanner registry without requiring host BLE hardware."""
    from homeassistant.components import bluetooth
    from habluetooth import BaseHaRemoteScanner
    from types import SimpleNamespace

    adapters = SimpleNamespace(refresh=AsyncMock(), adapters={}, history={}, default_adapter=None)
    with patch("homeassistant.components.bluetooth.get_adapters", return_value=adapters), patch(
        "homeassistant.components.bluetooth.manager.async_load_history_from_system", return_value=({}, {})
    ), patch("homeassistant.components.bluetooth.BleakSlotManager.async_setup", new=AsyncMock()):
        assert await async_setup_component(hass, "bluetooth", {})
        await hass.async_block_till_done()
    scanner = BaseHaRemoteScanner("ab_gateway", "AB Gateway", connectable=False)
    stop = scanner.async_setup()
    unregister = bluetooth.async_register_scanner(hass, scanner)
    mac = "AA:BB:CC:DD:EE:FF"
    config = {"name": "Local presence", "entity_id": "device_tracker.local_smoke",
              "initial_value": "not_home", "initial_availability": True,
              "local_presence": {"wifi_entities": ["binary_sensor.smoke_wifi"], "ble_addresses": [mac]}}
    tracker = VirtualDeviceTracker(config)
    tracker.hass = hass
    tracker.async_schedule_update_ha_state = Mock()
    tracker._create_state(config)
    try:
        hass.states.async_set("binary_sensor.smoke_wifi", "off")
        tracker._update_location_from_sources()
        assert tracker.state == "not_home"
        scanner._async_on_advertisement(mac.lower(), -60, "Phone", [], {}, {}, None, {}, bluetooth.MONOTONIC_TIME())
        tracker._update_location_from_sources()
        assert tracker.state == "home"
        assert tracker.latitude == hass.config.latitude
        assert tracker.extra_state_attributes["location_presence_sources"] == ["ble:" + mac]
        with patch("homeassistant.components.bluetooth.MONOTONIC_TIME", return_value=bluetooth.MONOTONIC_TIME() + 121):
            tracker._update_location_from_sources()
            assert tracker.state == "not_home"
            hass.states.async_set("binary_sensor.smoke_wifi", "on")
            tracker._update_location_from_sources()
            assert tracker.state == "home"
        print("Wi-Fi / AB Gateway presence smoke passed: HA scanner registry, advertisements, timeout, Wi-Fi home GPS")
    finally:
        unregister()
        stop()


async def test_tracker_creation_flows(hass):
    """Create, edit, reload and delete all tracker presets through real HA flows."""
    from aiohttp import web
    from habluetooth import BaseHaRemoteScanner
    from homeassistant.components import bluetooth
    from custom_components.virtual_layer import config_flow as vf

    requests = []

    async def points(request):
        assert request.headers.get("Authorization") == "Bearer flow-test-key"
        requests.append(request.path)
        return web.json_response([{"latitude": 37.5, "longitude": 127,
                                  "timestamp": dt_util.utcnow().timestamp(), "accuracy": 8}])

    app = web.Application()
    app.router.add_get("/api/v1/points", points)
    app.router.add_get("/api/v1/visits", lambda request: web.json_response([]))
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    url = f"http://127.0.0.1:{runner.addresses[0][1]}"
    scanner = BaseHaRemoteScanner("ab_gateway", "AB Gateway Flow", connectable=False)
    stop = scanner.async_setup()
    unregister = bluetooth.async_register_scanner(hass, scanner)
    mac = "AA:BB:CC:DD:EE:01"
    scanner._async_on_advertisement(mac.lower(), -55, "Phone", [], {}, {}, None, {}, bluetooth.MONOTONIC_TIME())
    entries = []
    registry = er.async_get(hass)
    try:
        for kind in ("dawarich", "wifi", "ble"):
            entry = None
            device_key = None
            created_ids = []
            for initial in (True, False):
                entity_id = f"device_tracker.flow_{kind}_{int(initial)}"
                created_ids.append(entity_id)
                wifi_id = f"binary_sensor.flow_wifi_{int(initial)}"
                hass.states.async_set(wifi_id, "on")
                if initial:
                    manager = hass.config_entries.flow
                    result = await manager.async_init(COMPONENT_DOMAIN, context={"source": SOURCE_USER})
                    result = await configure_flow(manager, result, {
                        ATTR_GROUP_NAME: f"Flow {kind}", CONF_ADD_FIRST_ENTITY: True,
                    })
                else:
                    manager = hass.config_entries.options
                    result = await manager.async_init(entry.entry_id, data={CONF_ACTION: vf.ACTION_ADD_ENTITY})
                source_input = {"tracker_creation": kind, CONF_REFERENCE_ENTITY_ID: [wifi_id] if kind == "wifi" else []}
                if not initial:
                    source_input[vf.CONF_TARGET_DEVICE_NAME] = device_key
                result = await configure_flow(manager, result, source_input)
                assert result["step_id"] == "tracker_settings", result
                values = suggested_form_values(result["data_schema"])
                if kind == "dawarich":
                    assert values["dawarich_settings"]["dawarich_enabled"]
                    values["dawarich_settings"].update({"dawarich_url": url, "dawarich_api_key": "flow-test-key", "dawarich_test_connection": True})
                else:
                    assert values["local_presence_settings"]["presence_enabled"]
                    if kind == "ble":
                        values["local_presence_settings"]["presence_ble_addresses"] = mac
                result = await configure_flow(manager, result, values)
                assert result["step_id"] == "entity", result
                values = _flatten_entity_form_sections(suggested_form_values(result["data_schema"]))
                assert "dawarich_settings" not in result["data_schema"]({})
                assert "local_presence_settings" not in result["data_schema"]({})
                values.update({"entity_id": entity_id, CONF_ENTITY_NAME: f"Flow {kind} {int(initial)}"})
                if initial:
                    values["device_name"] = f"Flow {kind}"
                result = await configure_flow(manager, result, values)
                assert result["type"] == FlowResultType.CREATE_ENTRY, result
                if initial:
                    entry = result["result"]
                    entries.append(entry)
                await hass.async_block_till_done()
                device_key, entities = next(iter(entry.options["devices"].items()))
                assert len(entities) == (1 if initial else 2)
                saved = next(item for item in entities if item["entity_id"] == entity_id)
                assert ("dawarich" if kind == "dawarich" else "local_presence") in saved
                state = hass.states.get(entity_id)
                assert state is not None, entity_id
                assert state.attributes["latitude"] == (37.5 if kind == "dawarich" else hass.config.latitude), state
                assert "flow-test-key" not in str(state.attributes)
                primary = registry.async_get(entity_id)
                assert registry.async_get(f"sensor.src_{entity_id.split('.')[1]}_info") is None
                assert "source_configuration" in state.attributes
                if not initial:
                    assert primary.device_id == registry.async_get(created_ids[0]).device_id
                if kind == "wifi":
                    assert state.state == "home"
                    hass.states.async_set(wifi_id, "off")
                    await hass.async_block_till_done()
                    assert hass.states.get(entity_id).state == "not_home"
                    hass.states.async_set(wifi_id, "on")
                    await hass.async_block_till_done()
                if kind == "ble":
                    assert state.attributes["location_presence_sources"] == ["ble:" + mac]
                # Edit the just-created tracker using its stable selection key.
                manager = hass.config_entries.options
                selection = vf._selection_key_for_entity(device_key, entities.index(saved), saved)
                result = await manager.async_init(entry.entry_id, data={CONF_ACTION: vf.ACTION_EDIT_ENTITY})
                result = await configure_flow(manager, result, {CONF_ENTITY_KEY: selection})
                result = await configure_flow(manager, result, {CONF_REFERENCE_ENTITY_ID: []})
                assert result["step_id"] == "tracker_settings", result
                values = suggested_form_values(result["data_schema"])
                field = "dawarich_poll_interval" if kind == "dawarich" else "presence_ble_timeout"
                values["dawarich_settings" if kind == "dawarich" else "local_presence_settings"][field] = 180
                result = await configure_flow(manager, result, values)
                assert result["step_id"] == "edit_entity", result
                result = await configure_flow(manager, result, suggested_form_values(result["data_schema"]))
                assert result["type"] == FlowResultType.CREATE_ENTRY
                await hass.async_block_till_done()
                assert await hass.config_entries.async_reload(entry.entry_id)
                await hass.async_block_till_done()
                assert hass.states.get(entity_id).attributes.get("latitude") is not None
                updated = next(item for item in entry.options["devices"][device_key] if item["entity_id"] == entity_id)
                assert updated["dawarich" if kind == "dawarich" else "local_presence"]["poll_interval" if kind == "dawarich" else "ble_timeout"] == 180
            keys = [vf._selection_key_for_entity(device_key, i, entity) for i, entity in enumerate(entry.options["devices"][device_key])]
            result = await manager.async_init(entry.entry_id, data={CONF_ACTION: vf.ACTION_DELETE_ENTITY})
            result = await configure_flow(manager, result, {vf.CONF_ENTITY_KEYS: keys})
            assert result["type"] == FlowResultType.CREATE_ENTRY
            await hass.async_block_till_done()
            for entity_id in created_ids:
                assert hass.states.get(entity_id) is None
                assert registry.async_get(entity_id) is None
                assert registry.async_get(f"sensor.src_{entity_id.split('.')[1]}_info") is None
            print(f"Tracker config-flow Docker passed: {kind}, initial + options creation, runtime, Device grouping, edit, reload, delete")
        assert requests, "Dawarich config-flow trackers did not call the HTTP server"
    finally:
        for entry in entries:
            await hass.config_entries.async_remove(entry.entry_id)
        unregister()
        stop()
        await runner.cleanup()


def test_tracker_measurement_clock(hass):
    """Delayed delivery and attribute refreshes must not replace fix time."""
    config = {
        "name": "Clock Smoke", "entity_id": "device_tracker.clock_smoke",
        "initial_value": "not_home", "initial_availability": True,
        "source_entities": ["device_tracker.clock_smoke_source"],
        "location_helper": {"distance_threshold_meters": 300},
    }
    tracker = VirtualDeviceTracker(config)
    tracker.hass = hass
    tracker.async_schedule_update_ha_state = Mock()
    tracker._create_state(config)
    measured = dt_util.utcnow()
    source = config["source_entities"][0]
    hass.states.async_set(source, "not_home", {
        "lat": 37.5, "lon": 127, "acc": 5, "last_seen": (measured - timedelta(seconds=120)).isoformat(),
    })
    tracker._update_location_from_sources()
    hass.states.async_set(source, "not_home", {
        "lat": 37.51, "lon": 127, "acc": 5, "last_seen": measured.isoformat(),
    })
    tracker._update_location_from_sources()
    assert abs(tracker.extra_state_attributes["location_speed_m_s"] - 9.27) < 0.05
    assert tracker.extra_state_attributes["location_bearing"] == 0
    hass.states.async_set(source, "not_home", {
        "lat": 38, "lon": 127, "acc": 5, "last_seen": (measured - timedelta(seconds=60)).isoformat(),
    })
    tracker._update_location_from_sources()
    assert tracker.latitude == 37.51
    assert tracker.extra_state_attributes["location_rejected_sources"][source] == "out_of_order"
    assert tracker.extra_state_attributes["location_speed_m_s"] is None
    print("Tracker measurement-clock smoke passed: aliases, delayed fixes, speed, bearing, out-of-order rejection")


def test_tracker_adaptive_travel(hass):
    """Check partial-device travel against the official HA State API."""
    for polygon in (False, True):
        sources = [f"device_tracker.docker_trip_{int(polygon)}_{i}" for i in range(3)]
        config = {
            "name": "Docker Trip", "entity_id": "device_tracker.docker_trip",
            "initial_value": "not_home", "persistent": False,
            "source_entities": sources,
            "location_helper": {"distance_threshold_meters": 300},
        }
        if polygon:
            config["polygonal_zone"] = {
                "strategy": "adaptive",
                "geojson": {
                    "type": "Feature", "properties": {"name": "Home"},
                    "geometry": {"type": "Polygon", "coordinates": [[
                        [126.99, 37.49], [127.01, 37.49], [127.01, 37.505],
                        [126.99, 37.505], [126.99, 37.49],
                    ]]},
                },
            }
        tracker = VirtualDeviceTracker(config)
        tracker.hass = hass
        tracker.async_schedule_update_ha_state = Mock()
        tracker._create_state(config)
        update = tracker._update_polygon_from_sources if polygon else tracker._update_location_from_sources
        now = dt_util.utcnow() - timedelta(hours=1)
        with (
            patch("homeassistant.core.time.time", side_effect=lambda: now.timestamp()),
            patch("homeassistant.util.dt.utcnow", side_effect=lambda: now),
        ):
            for source in sources:
                hass.states.async_set(source, "not_home", {
                    "latitude": 37.5, "longitude": 127, "gps_accuracy": 12,
                })
            update()
            now += timedelta(seconds=60)
            hass.states.async_set(sources[0], "not_home", {
                "latitude": 37.51, "longitude": 127, "gps_accuracy": 12,
            })
            update()
            assert tracker.latitude == 37.51, (polygon, tracker.extra_state_attributes)
            assert tracker.location_accuracy == 12
            now += timedelta(minutes=31)
            for source in sources:
                state = hass.states.get(source)
                hass.states.async_set(source, state.state, dict(state.attributes))
            update()
            assert tracker.latitude == 37.51
            assert tracker.extra_state_attributes["location_stale"] is False
            now += timedelta(seconds=1)
            hass.states.async_set(sources[0], "not_home", {
                "latitude": 35, "longitude": 129, "gps_accuracy": 12,
            })
            update()
            assert tracker.latitude == 37.51
            assert tracker.extra_state_attributes["location_rejected_sources"][sources[0]] == "implausible_speed"
    print("Adaptive tracker smoke passed: departure, stationary reports, accuracy, GPS jump; helper and polygon")


async def test_source_startup_grace(hass):
    """Validate the startup grace callback against the real HA entity API."""
    hass.states.async_set("sensor.grace_source", "unknown")
    entity = VirtualSensor(SENSOR_SCHEMA({
        "name": "Grace", "entity_id": "sensor.grace_virtual", "persistent": True,
        "source_entities": ["sensor.grace_source"],
        "value_template": "{{ states('sensor.grace_source') }}",
        "availability_template": "{{ has_value('sensor.grace_source') }}",
    }), False)
    entity.hass = hass
    callbacks = {}
    def schedule(_hass, delay, action):
        callbacks[delay] = action
        return lambda: None
    with (
        patch.object(entity, "async_get_last_state", AsyncMock(return_value=State(entity.entity_id, "42"))),
        patch.object(entity, "async_write_ha_state"),
        patch.object(entity, "async_schedule_update_ha_state"),
        patch("custom_components.virtual_layer.entity.async_call_later", side_effect=schedule),
    ):
        await entity.async_added_to_hass()
        assert entity.native_value == "42"
        assert entity.available
        assert 180 in callbacks
        callbacks[180](None)
        assert not entity.available
        hass.states.async_set("sensor.grace_source", "45")
        await hass.async_block_till_done()
        assert entity.available
        assert str(entity.native_value) == "45"
        await entity.async_will_remove_from_hass()


async def test_image_camera_encoding(hass):
    """Verify image aliases and the container's H.264 encoder with real bytes."""
    output = BytesIO()
    Image.new("RGBA", (501, 1501), (0, 0, 255, 128)).save(output, "PNG")
    source = Mock(async_image=AsyncMock(return_value=output.getvalue()))
    entity = VirtualCamera(CAMERA_SCHEMA({
        "name": "Docker Map", "entity_id": "camera.docker_map",
        "source_entity": "image.docker_map",
    }), False)
    entity.hass = hass
    entity._create_state(entity._config)
    with patch.dict(hass.data, {"image": Mock(get_entity=Mock(return_value=source))}):
        jpeg = await entity.async_camera_image()
    assert jpeg.startswith(b"\xff\xd8")
    with Image.open(BytesIO(jpeg)) as rendered:
        assert rendered.size == (1280, 720)
    entity._sync_stream_capabilities()
    assert CameraEntityFeature.STREAM not in entity.supported_features
    process = await asyncio.create_subprocess_exec(
        "ffmpeg", "-hide_banner", "-loglevel", "error",
        "-f", "image2pipe", "-framerate", "25", "-vcodec", "mjpeg", "-i", "pipe:0",
        "-frames:v", "3", "-c:v", "libx264", "-profile:v", "baseline",
        "-tune", "zerolatency", "-pix_fmt", "yuv420p", "-f", "h264", "pipe:1",
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        encoded, errors = await asyncio.wait_for(process.communicate(jpeg * 3), 30)
        assert process.returncode == 0, errors.decode()
        assert len(encoded) > 100 and b"\x00\x00\x00\x01" in encoded
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


async def test_frigate_mode(hass):
    """Exercise generated select with real HA scripts and simulated Frigate switches."""
    controls = {kind: f"switch.docker_frigate_{kind}" for kind in ("recordings", "detect", "motion")}
    for target in controls.values():
        hass.states.async_set(target, "off")
    async def change(call):
        targets = call.data["entity_id"]
        for target in targets if isinstance(targets, list) else [targets]:
            hass.states.async_set(target, call.service.removeprefix("turn_"))
    for service in ("turn_on", "turn_off"):
        hass.services.async_register("switch", service, change)
    result = await hass.config_entries.flow.async_init(
        COMPONENT_DOMAIN, context={"source": SOURCE_USER},
        data={ATTR_GROUP_NAME: "Frigate mode", CONF_ADD_FIRST_ENTITY: False},
    )
    entry = result["result"]
    with patch("custom_components.virtual_layer.frigate_source.frigate_camera_switches", return_value=controls):
        hass.config_entries.async_update_entry(entry, options={"devices": {"Frigate mode": [{
            "platform": "camera", "name": "Frigate virtual", "entity_id": "camera.docker_frigate",
            "source_entities": ["camera.docker_frigate_source"], "frigate_mode_select": True,
        }]}})
        await hass.async_block_till_done()
    select_id = "select.docker_frigate_frigate_mode"
    for mode in ("recording", "detecting", "recording/detecting", "do nothing"):
        await hass.services.async_call("select", "select_option", {"entity_id": select_id, "option": mode}, blocking=True)
        await hass.async_block_till_done()
        assert hass.states.get(select_id).state == mode
        assert hass.states.is_state(controls["recordings"], "on" if "recording" in mode else "off")
        assert hass.states.is_state(controls["detect"], "on" if "detecting" in mode else "off")
    registry = er.async_get(hass)
    assert registry.async_get(select_id).device_id == registry.async_get("camera.docker_frigate").device_id
    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert registry.async_get(select_id) is None
    print("Frigate mode smoke passed: four modes, switch feedback, device grouping, removal")


async def test_patrol_teaching(hass):
    """Real options flow and camera platform, with mocked ONVIF transport."""
    from types import SimpleNamespace
    from custom_components.virtual_layer import patrol_positions as positions
    from custom_components.virtual_layer.config_flow import _entity_choices
    result = await hass.config_entries.flow.async_init(
        COMPONENT_DOMAIN, context={"source": SOURCE_USER},
        data={ATTR_GROUP_NAME: "Patrol teaching", CONF_ADD_FIRST_ENTITY: False},
    )
    entry = result["result"]
    hass.config_entries.async_update_entry(entry, options={"devices": {"Patrol teaching": [{
        "platform": "camera", "name": "Teach camera", "entity_id": "camera.teach_camera",
        "onvif_patrol_target": "camera.onvif_teach",
    }]}})
    await hass.async_block_till_done()
    manager = hass.config_entries.options
    result = await manager.async_init(entry.entry_id, data={CONF_ACTION: "camera_patrol"})
    result = await configure_flow(manager, result, {CONF_ENTITY_KEY: next(iter(_entity_choices(entry.options)))})
    coordinates = SimpleNamespace(x=-0.3, y=0.1, space="urn:space")
    service = SimpleNamespace(GetStatus=AsyncMock(return_value=SimpleNamespace(Position=SimpleNamespace(PanTilt=coordinates))),
                              AbsoluteMove=AsyncMock())
    with patch.object(positions, "client", AsyncMock(return_value=(service, "profile"))):
        result = await configure_flow(manager, result, {
            "onvif_patrol_target": "camera.onvif_teach", "onvif_patrol_interval": 120,
            "onvif_patrol_speed": 0.2,
        })
        result = await configure_flow(manager, result, {"action": "capture", "point_name": "Left"})
        coordinates.x = 0.4
        result = await configure_flow(manager, result, {"action": "capture", "point_name": "Right"})
        result = await configure_flow(manager, result, {"action": "visit", "point": "0"})
        assert service.AbsoluteMove.call_args.args[0]["Position"]["PanTilt"]["x"] == -0.3
        result = await configure_flow(manager, result, {"action": "save"})
        assert result["type"] == FlowResultType.CREATE_ENTRY
        await hass.async_block_till_done()
        entity = hass.data["camera"].get_entity("camera.teach_camera")
        assert entity is not None
        assert len(entity._patrol_route["points"]) == 2
        entity._async_capture_patrol_origin = AsyncMock()
        entity._async_call_onvif_ptz = AsyncMock()
        moved = asyncio.Event()
        async def absolute(request):
            moved.set()
        service.AbsoluteMove.side_effect = absolute
        await entity.async_start_patrol()
        async with asyncio.timeout(5):
            await moved.wait()
        assert entity.state_attributes["patrol_running"]
        await entity.async_stop_patrol()
        assert not entity.state_attributes["patrol_running"]
    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    print("Patrol teaching Docker passed: options flow, capture, visit, save, reload, absolute route, stop (mocked ONVIF)")


async def test_ai_and_compensation_runtime(hass, entry):
    """Real-core LLM API, AI discovery/dry-run and AC setpoint compensation."""
    from homeassistant.core import Context
    from homeassistant.helpers import llm
    from custom_components.virtual_layer import ai_services
    from custom_components.virtual_layer.climate import CLIMATE_SCHEMA, VirtualClimate

    ai_services.async_register_ai_services(hass)
    owner = await hass.auth.async_create_user("AI owner", group_ids=["system-admin"])
    guest = await hass.auth.async_create_user("AI guest", group_ids=["system-users"])
    hass.states.async_set("light.ai_one", "on", {"supported_color_modes": ["onoff"]})

    async def tool(user, name, args):
        context = llm.LLMContext(platform="smoke", context=Context(user_id=user.id),
                                 language="en", assistant="conversation", device_id=None)
        api = await llm.async_get_api(hass, "virtual_layer", context)
        found = next(item for item in api.tools if item.name == name)
        return await found.async_call(hass, llm.ToolInput(name, args), api.llm_context)

    found = await tool(owner, "virtual_layer_discover_sources", {"search": "ai_one"})
    assert [item["entity_id"] for item in found["entities"]] == ["light.ai_one"], found
    assert (await tool(guest, "virtual_layer_discover_sources", {}))["error"] == "unauthorized"
    preview = await tool(owner, "virtual_layer_create_entity", {
        "device_name": "AI Smoke", "platform": "light", "name": "AI light",
        "source_entities": ["light.ai_one"], "dry_run": True,
        "config_entry_id": entry.entry_id})
    assert preview.get("dry_run") is True, preview

    writes = []

    async def set_temperature(call):
        writes.append(dict(call.data))

    hass.services.async_register("climate", "set_temperature", set_temperature)
    hass.states.async_set("climate.ai_aircon", "cool", {
        "current_temperature": 26, "temperature": 24, "min_temp": 16, "max_temp": 30,
        "target_temp_step": 1})
    hass.states.async_set("sensor.ai_room", "24", {"unit_of_measurement": "°C"})
    climate = VirtualClimate(CLIMATE_SCHEMA({
        "name": "AI aircon", "entity_id": "climate.ai_virtual_aircon", "initial_value": "cool",
        "hvac_modes": ["off", "cool"], "source_entities": ["climate.ai_aircon"],
        "boiler_room_temperature_entity_id": ["sensor.ai_room"],
        "setpoint_compensation_enabled": True}), False)
    climate.hass = hass
    climate.entity_id = "climate.ai_virtual_aircon"
    climate._create_state(climate._config)
    climate.async_write_ha_state = lambda: None
    climate._schedule_state_update = lambda: None
    await climate.async_set_temperature(temperature=24)
    await hass.async_block_till_done()
    assert writes == [{"entity_id": "climate.ai_aircon", "temperature": 26.0}], writes
    assert climate.target_temperature == 24
    print("AI/compensation Docker passed: LLM API admin gate, discovery, dry run, AC room compensation")


async def test_audit_regressions(hass, entry):
    """Exercise the audit fixes with the installed container's real HA APIs."""
    from custom_components.virtual_layer.switch import SWITCH_SCHEMA, VirtualSwitch
    from custom_components.virtual_layer.alarm_control_panel import ENTITY_SCHEMA as ALARM_SCHEMA, VirtualAlarmControlPanel
    from custom_components.virtual_layer.generic import ENTITY_SCHEMA as GENERIC_SCHEMA, GenericVirtualEntity
    from custom_components.virtual_layer.media_player import ENTITY_SCHEMA as MEDIA_SCHEMA, ENTITY_CLASS as VirtualMediaPlayer
    from custom_components.virtual_layer.config_flow import _build_device_config, InvalidFieldValue
    from homeassistant.helpers import device_registry as dr

    calls = []
    started = asyncio.Event()

    async def capture(call):
        calls.append(dict(call.data))
        started.set()

    hass.services.async_register("audit", "capture", capture)
    for pending in (False, True):
        sequence = [
            {"variables": {"local_value": 42}},
            {"if": "{{ false }}", "then": [{"action": "audit.capture", "data": "{{ dict(command_data, value=missing_variable) }}"}]},
            {"action": "audit.capture", "data": "{{ dict(command_data, value=local_value) }}"},
        ] if not pending else [
            {"action": "audit.capture", "data": "{{ command_data }}"},
            {"delay": 30}, {"action": "audit.capture"},
        ]
        entity = VirtualSwitch(SWITCH_SCHEMA({
            "name": "Audit", "entity_id": "switch.docker_audit", "initial_value": "off",
            "command_actions": {"turn_on": sequence},
        }), False)
        entity.hass = hass
        entity._create_state(entity._config)
        entity.async_write_ha_state = Mock()
        started.clear()
        if pending:
            task = asyncio.create_task(entity.async_turn_on())
            await asyncio.wait_for(started.wait(), 2)
            await entity.async_will_remove_from_hass()
            await asyncio.wait_for(task, 2)
            assert not entity.is_on
            entity.async_write_ha_state.assert_not_called()
        else:
            await entity.async_turn_on()
            assert calls == [{"value": 42}]
            await entity.async_will_remove_from_hass()

    alarm = VirtualAlarmControlPanel(ALARM_SCHEMA({"name": "Audit alarm"}), False)
    alarm._create_state(alarm._config)
    for mask in (1, 2, 0):
        alarm._apply_native_template_value("supported_features", mask)
        alarm._native_templates_applied()
        assert alarm.supported_features == mask
    for mask in (-1, True, 1.5):
        try:
            alarm._apply_native_template_value("supported_features", mask)
        except ValueError:
            pass
        else:
            raise AssertionError(f"Invalid feature mask accepted: {mask}")
        legacy_alarm = VirtualAlarmControlPanel(ALARM_SCHEMA({
            "name": "Legacy audit", "supported_features": mask, "code_arm_required": "false",
        }), False)
        assert legacy_alarm.supported_features == 0 and legacy_alarm.code_arm_required is False
    media = VirtualMediaPlayer(MEDIA_SCHEMA({
        "name": "Audit media", "entity_id": "media_player.docker_audit",
        "sound_mode_list": ["music"], "sound_mode": "music",
    }), False)
    media._restore_state(State(media.entity_id, "playing", {"sound_mode": "removed"}), media._config)
    assert media.sound_mode == "music"

    now = dt_util.utcnow()
    calendar = GenericVirtualEntity(GENERIC_SCHEMA({
        "name": "Audit calendar", "entity_id": "calendar.docker_audit",
        "event": {"start": (now + timedelta(seconds=0.1)).isoformat(),
                  "end": (now + timedelta(seconds=0.5)).isoformat()},
    }), "calendar", False)
    calendar.hass = hass
    calendar._create_state(calendar._config)
    calendar._schedule_state_update = Mock()
    calendar._update_attributes()
    assert calendar.state == "off"
    await asyncio.sleep(0.25)
    assert calendar.state == "on"
    await asyncio.sleep(0.4)
    assert calendar.state == "off"
    calendar._apply_native_template_value("event", {
        "start": "2026-09-27T12:30:00+25:00", "end": "2026-09-28T12:30:00+09:00",
    })
    calendar._update_attributes()
    assert calendar.state == "off"
    await calendar.async_will_remove_from_hass()

    options = copy.deepcopy(dict(entry.options))
    options["devices"]["Attribute audit"] = [{
        "platform": domain, "name": f"Audit {domain}", "entity_id": f"{domain}.docker_attribute_{domain}",
        "persistent": True, "initial_value": "off", "attributes": {"changed": "old", "unchanged": "initial"},
    } for domain in ("switch", "tag")]
    hass.config_entries.async_update_entry(entry, options=options)
    await hass.async_block_till_done()
    entity_ids = [f"{domain}.docker_attribute_{domain}" for domain in ("switch", "tag")]
    await hass.services.async_call(COMPONENT_DOMAIN, "set_attributes", {
        "entity_id": entity_ids, "attributes": {"unchanged": "runtime"},
    }, blocking=True)
    await hass.async_block_till_done()
    options = copy.deepcopy(dict(entry.options))
    for configured in options["devices"]["Attribute audit"]:
        configured["attributes"].update(changed="new", added=42)
    hass.config_entries.async_update_entry(entry, options=options)
    await hass.async_block_till_done()
    for entity_id in entity_ids:
        attributes = hass.states.get(entity_id).attributes
        assert (attributes["changed"], attributes["added"], attributes["unchanged"]) == ("new", 42, "runtime")

    registry = dr.async_get(hass)
    child = registry.async_get_or_create(config_entry_id=entry.entry_id, identifiers={(COMPONENT_DOMAIN, "audit-child")})
    try:
        _build_device_config({"device_id": "audit-child", "device_via_device_id": child.id},
                             "Child", hass, config_entry_id=entry.entry_id)
    except InvalidFieldValue:
        pass
    else:
        raise AssertionError("Self-parent accepted by device form")
    print("Audit Docker passed: script branches/variables, unload cancellation, alarm features, calendar boundaries, attribute edits, scoped parent validation")


async def test_debounced_source_feedback(hass):
    """Use real HA listeners/timers for both native and state-only hooks."""
    from custom_components.virtual_layer import _async_setup_state_only_event_hooks

    for domain in ("sensor", "tag"):
        target = f"{domain}.docker_debounce"
        source = "sensor.docker_debounce_source"
        config = {
            "name": "Docker debounce", "entity_id": target,
            "initial_value": "waiting", "persistent": False,
            "event_hooks": [{
                "trigger": "state", "entity_id": [source], "to": "on",
                "debounce": 0.02, "value_template": "received",
            }],
        }
        listeners = []
        if domain == "sensor":
            entity = VirtualSensor(SENSOR_SCHEMA(config), False)
            entity.hass = hass
            entity._create_state(entity._config)
            entity._schedule_state_update = Mock()
            entity._setup_event_hooks()
            def value():
                return entity._attr_state
        else:
            hass.states.async_set(target, "waiting")
            _async_setup_state_only_event_hooks(hass, config, listeners)
            def value():
                return hass.states.get(target).state
        try:
            hass.states.async_set(source, "on")
            # Queue the invalidating state before yielding: slow container
            # scheduling must not let the debounce expire between these writes.
            hass.states.async_set(source, "unavailable")
            await hass.async_block_till_done()
            await asyncio.sleep(0.05)
            assert value() == "waiting", (domain, value())
            hass.states.async_set(source, "on")
            await hass.async_block_till_done()
            for signal in range(5):
                hass.states.async_set(source, "on", {"signal": signal})
                await hass.async_block_till_done()
                await asyncio.sleep(0.01)
            assert value() == "received", (domain, value())
        finally:
            if domain == "sensor":
                await entity.async_will_remove_from_hass()
            else:
                for remove in listeners:
                    remove()
                hass.states.async_remove(target)
            hass.states.async_remove(source)
    print("Debounce Docker passed: stale unavailable feedback discarded, attribute churn cannot starve state trigger (sensor/tag)")


async def test_config_flow_create_modify_runtime():
    """Create, load, edit, reload, and live-update through real HA flows."""
    config_dir = Path(tempfile.mkdtemp())
    custom_components_dir = config_dir / "custom_components"
    custom_components_dir.mkdir()
    os.symlink(
        "/config/custom_components/virtual_layer",
        custom_components_dir / "virtual_layer",
    )
    hass = HomeAssistant(str(config_dir))
    loader.async_setup(hass)
    try:
        assert await bootstrap.async_from_config_dict({
            "input_text": {"alias_source": {"initial": "old", "max": 255}},
            "recorder": {
            "db_url": f"sqlite:///{config_dir / 'unit-history.db'}",
        }}, hass) is hass
        assert "recorder" in hass.config.components
        assert await async_setup_component(hass, COMPONENT_DOMAIN, {})
        await hass.async_start()
        await test_debounced_source_feedback(hass)
        from custom_components.virtual_layer.humidifier import (
            HUMIDIFIER_SCHEMA, VirtualHumidifier, validate_domain_options,
        )
        for reading in (0, 25, 90, 100):
            humidifier_config = HUMIDIFIER_SCHEMA({
                "name": "Measured humidity", "initial_value": "on",
                "current_humidity": reading, "target_humidity": 50,
                "min_humidity": 30, "max_humidity": 80,
            })
            validate_domain_options(humidifier_config)
            humidifier = VirtualHumidifier(humidifier_config, False)
            humidifier._create_state(humidifier_config)
            assert humidifier.current_humidity == reading
            humidifier._apply_native_template_value("current_humidity", 100 - reading)
            humidifier._native_templates_applied()
            assert humidifier.current_humidity == 100 - reading
            assert humidifier.target_humidity == 50
            assert humidifier.target_humidity_step == 5
            assert humidifier._validate_humidity(53) == 55
            humidifier._apply_native_template_value("target_humidity_step", 10)
            assert humidifier._validate_humidity(53) == 50
        print("Humidifier smoke passed: measured humidity independent of target range")
        from custom_components.virtual_layer.climate import validate_domain_options as validate_climate
        for reading in (0, 25, 90, 100):
            config = CLIMATE_SCHEMA({
                "name": "Climate measured humidity", "initial_value": "off",
                "current_humidity": reading, "target_humidity": 50,
                "min_humidity": 30, "max_humidity": 80,
            })
            validate_climate(config)
            entity = VirtualClimate(config, False)
            entity._create_state(config)
            assert entity.current_humidity == reading
            entity._apply_native_template_value("current_humidity", 100 - reading)
            entity._native_templates_applied()
            assert entity.current_humidity == 100 - reading
            assert entity.target_humidity == 50
        print("Climate humidity smoke passed: measurements, validation, template updates")
        from custom_components.virtual_layer.config_flow import (
            _fan_manual_preset_prefix, _xiaomi_fan_percentage_template,
            _xiaomi_fan_number_value_template, _fan_manual_preset_actions,
        )
        from custom_components.virtual_layer.fan import FAN_SCHEMA, VirtualFan
        from homeassistant.helpers.template import Template
        from homeassistant.helpers import config_validation as cv
        from custom_components.virtual_layer.fan_options import resolve_preset_mode, source_preset_action
        wind_modes = ["Direct Mode", "Natural Mode", "Sleep Mode"]
        assert resolve_preset_mode(wind_modes, "Straight Wind") == "Direct Mode"
        hass.states.async_set("fan.docker_wind", "on", {"preset_modes": wind_modes})
        wind_action = source_preset_action({
            "action": "fan.set_preset_mode", "target": {"entity_id": "fan.docker_wind"},
            "data": "{{ command_data }}",
        }, "fan.docker_wind")
        cv.SCRIPT_SCHEMA([wind_action])
        wind_data = Template(wind_action["choose"][0]["sequence"][0]["data"], hass).async_render(
            {"command_data": {"preset_mode": "Straight Wind"}}, parse_result=True)
        assert wind_data == {"preset_mode": "Direct Mode"}
        print("Fan wind preset smoke passed: advertised alias resolution and guarded action schema")
        from custom_components.virtual_layer.config_flow import _native_reference_templates
        for domain, mode, modes in (
            ("fan", "preset_mode", "preset_modes"),
            ("humidifier", "mode", "available_modes"),
            ("climate", "preset_mode", "preset_modes"),
            ("vacuum", "fan_speed", "fan_speed_list"),
        ):
            sources = [f"{domain}.docker_late_first", f"{domain}.docker_late_second"]
            for source in sources:
                hass.states.async_set(source, "off")
            helpers = _native_reference_templates(domain, sources, [hass.states.get(s) for s in sources])
            hass.states.async_set(sources[0], "unavailable", {mode: "Stale", modes: ["Stale"]})
            hass.states.async_set(sources[1], "on", {mode: "none", modes: ["none", "Custom"]})
            assert Template(helpers[mode], hass).async_render() == "none"
            assert Template(helpers[modes], hass).async_render() == ["none", "Custom"]
        print("Mode helper smoke passed: late catalogs, offline filtering, literal none presets")
        from custom_components.virtual_layer.mode_commands import (
            MODE_COMMANDS, source_mode_action, source_mode_data,
        )
        from custom_components.virtual_layer.entity import VirtualEntity
        for (domain, command), (field, catalogs) in MODE_COMMANDS.items():
            source = f"{domain}.docker_mode_contract"
            attrs = {catalogs[0]: ["None", "0"], "supported_features": (1 << 31) - 1}
            hass.states.async_set(source, "on", attrs)
            action = source_mode_action(domain, command, {
                "action": f"{domain}.{command}", "target": {"entity_id": source},
                "data": "{{ command_data }}",
            }, source)
            cv.SCRIPT_SCHEMA([action])
            variables = {"command_data": {field: "None"}}
            assert Template(action["choose"][0]["conditions"], hass).async_render(variables) is True
            assert Template(action["choose"][0]["sequence"][0]["data"], hass).async_render(variables)[field] == "None"
            assert source_mode_data(domain, command, hass.states.get(source), variables["command_data"]) == {field: "None"}
            hass.states.async_set(source, "unavailable", attrs)
            assert Template(action["choose"][0]["conditions"], hass).async_render(variables) is False
        mode_entity = VirtualEntity({"name": "Opaque modes"}, "select", False)
        mode_entity.hass = hass
        mode_entity.entity_id = "select.docker_opaque_modes"
        assert mode_entity._render_native_template("current_option", "{{ 'None' }}") == "None"
        assert mode_entity._render_native_template("current_option", "{{ none }}") is None
        print("Mode command Docker passed: all choice domains, source catalogs, offline filtering, opaque strings, action schemas")
        hass.states.async_set("fan.docker_preset", "on", {
            "preset_modes": ["Auto", "Normal", "Favourite"], "preset_mode": "Auto",
            "motor_speed": 2200,
        })
        hass.states.async_set("number.docker_speed", "1460", {"min": 300, "max": 2200, "step": 1})
        assert Template(_fan_manual_preset_prefix("fan.docker_preset") + "{{ manual }}", hass).async_render() == "Normal"
        assert Template(_xiaomi_fan_percentage_template("fan.docker_preset", "number.docker_speed", "rpm"), hass).async_render() == 61
        for source_domain in ("number", "input_number"):
            speed_id = f"{source_domain}.docker_live_speed"
            speed_template = Template(_xiaomi_fan_percentage_template("fan.docker_preset", speed_id, "rpm"), hass)
            for preset in ("Auto", "Normal", "Sleep", "Favourite"):
                hass.states.async_set("fan.docker_preset", "on", {
                    "preset_modes": ["Auto", "Normal", "Sleep", "Favourite"], "preset_mode": preset,
                    "percentage": 35,
                })
                for rpm, expected in [(1460, 61), (2200, 100), (0, 0)]:
                    hass.states.async_set(speed_id, str(rpm), {"min": 300, "max": 2200, "step": 1})
                    assert speed_template.async_render() == expected
                hass.states.async_set(speed_id, "unavailable")
                assert speed_template.async_render() == 35
        hass.states.async_set("number.docker_level", "3", {"min": 1, "max": 5, "step": 1})
        assert Template(_xiaomi_fan_number_value_template("number.docker_level", "level"), hass).async_render({"percentage": 1}) == 1
        fan = VirtualFan(FAN_SCHEMA({"name": "Docker preset speed", "speed_count": 5,
                                    "modes": ["Auto", "Normal"]}), False)
        fan.hass = hass
        fan._create_state(fan._config)
        fan._apply_native_template_value("percentage", 43)
        fan._apply_native_template_value("preset_mode", "Auto")
        fan._native_templates_applied()
        assert (fan.percentage, fan.preset_mode) == (43, "Auto")
        sequence = await fan._render_command_data_templates(
            _fan_manual_preset_actions("fan.docker_preset"),
            {"percentage": 60, "command": "set_percentage", "command_data": {"percentage": 60}},
        )
        cv.SCRIPT_SCHEMA(sequence)
        print("Fan preset smoke passed: normal/favourite detection, RPM telemetry, bounded levels, native speed, action schema")
        for power, speed in (("on", None), ("on", 0), ("off", 75)):
            power_fan = VirtualFan(FAN_SCHEMA({
                "name": "Docker power telemetry", "speed_count": 100,
                "value_template": "{{ '" + power + "' }}",
                "native_templates": {
                    "percentage": "{{ " + (str(speed) if speed is not None else "none") + " }}",
                },
            }), False)
            power_fan.hass = hass
            power_fan._create_state(power_fan._config)
            power_fan._schedule_state_update = Mock()
            power_fan._apply_templates()
            assert power_fan.state == power
            assert power_fan.percentage == (speed if power == "on" else 0)
        print("Fan power smoke passed: value-template power overrides missing, zero and stale speed")
        from custom_components.virtual_layer import unit_history
        from homeassistant.components.recorder import get_instance
        from homeassistant.components.recorder.statistics import async_import_statistics, statistics_during_period
        from homeassistant.components.recorder.tasks import SynchronizeTask
        from functools import partial
        from datetime import timedelta
        from homeassistant.util import dt as dt_util
        start = dt_util.utcnow().replace(minute=0, second=0, microsecond=0) - timedelta(hours=2)
        for policy, expected in [("convert", 1), ("relabel", 1000)]:
            statistic_id = f"sensor.docker_unit_{policy}"
            async_import_statistics(hass, {"source": "recorder", "statistic_id": statistic_id,
                "name": "Unit test", "unit_class": "power", "unit_of_measurement": "W",
                "mean_type": 1, "has_sum": False},
                [{"start": start, "mean": 1000, "min": 900, "max": 1100}])
            committed = hass.loop.create_future()
            get_instance(hass).queue_task(SynchronizeTask(committed))
            await committed
            metadata = await unit_history.statistics_snapshot(hass, statistic_id)
            await unit_history.apply_statistics_policy(hass, statistic_id, policy, "kW", metadata)
            result = await get_instance(hass).async_add_executor_job(partial(statistics_during_period,
                hass, start, None, {statistic_id}, "hour", None, {"mean"}))
            assert result[statistic_id][0]["mean"] == expected
        await test_tracker_timer_dispatch(hass)
        test_tracker_adaptive_travel(hass)
        test_tracker_measurement_clock(hass)
        await test_local_presence(hass)
        await test_tracker_creation_flows(hass)
        await test_dawarich_http_tracking(hass)
        await test_source_startup_grace(hass)
        await test_image_camera_encoding(hass)
        await test_patrol_teaching(hass)
        await test_frigate_mode(hass)

        source_ids = ["sensor.docker_flow_pm25_a", "sensor.docker_flow_pm25_b"]
        hass.states.async_set(
            source_ids[0],
            "10",
            {"device_class": "pm25", "unit_of_measurement": "µg/m³"},
        )
        hass.states.async_set(
            source_ids[1],
            "0.02",
            {"device_class": "pm25", "unit_of_measurement": "mg/m³"},
        )

        flow = hass.config_entries.flow
        result = await flow.async_init(
            COMPONENT_DOMAIN,
            context={"source": SOURCE_USER},
        )
        assert result["type"] == FlowResultType.FORM
        assert result["step_id"] == "user"
        result = await configure_flow(
            flow,
            result,
            {ATTR_GROUP_NAME: "Docker Air", CONF_ADD_FIRST_ENTITY: True},
        )
        assert result["step_id"] == "entity_source"
        result = await configure_flow(
            flow,
            result,
            {CONF_REFERENCE_ENTITY_ID: source_ids},
        )
        assert result["step_id"] == "sensor_conversion"
        result = await configure_flow(
            flow,
            result,
            {
                CONF_SENSOR_CONVERSION: "state",
                CONF_SENSOR_AGGREGATION: "average",
            },
        )
        assert result["step_id"] == "entity_helper"
        result = await configure_flow(
            flow,
            result,
            {CONF_USE_TEMPLATE_HELPER: True},
        )
        assert result["step_id"] == "entity"
        create_defaults = _flatten_entity_form_sections(suggested_form_values(result["data_schema"]))
        create_defaults[CONF_ENTITY_NAME] = "Docker PM2.5"
        create_defaults["device_name"] = "Docker Air"
        create_defaults["entity_id"] = "sensor.docker_flow_pm25"
        result = await configure_flow(flow, result, create_defaults)
        assert result["type"] == FlowResultType.CREATE_ENTRY
        entry = result["result"]
        await hass.async_block_till_done()
        assert entry.state.value == "loaded"

        # Legacy placeholder URLs must survive both incremental updates and
        # a full setup without preventing primary/companion registration.
        legacy_options = copy.deepcopy(dict(entry.options))
        for metadata in legacy_options["device_attributes"].values():
            metadata["configuration_url"] = "-"
            metadata["via_device_id"] = "missing-parent"
        for records in legacy_options["devices"].values():
            records[0]["icon"] = {"bad": "icon"}
            records[0]["pull_interval"] = 2**63
            records.append({"platform": [], "name": "Broken domain"})
            records.append({
                "platform": "sensor", "name": "Malformed legacy metadata",
                "entity_id": "sensor.docker_bad_metadata", "initial_value": "5",
                "attributes": {"device_class": ["pm25"], "unit_of_measurement": ["μg/m³"], "state_class": {}},
            })
        hass.config_entries.async_update_entry(entry, options=legacy_options)
        await hass.async_block_till_done()
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state.value == "loaded"

        created_state = hass.states.get("sensor.docker_flow_pm25")
        assert created_state is not None
        assert float(created_state.state) == 15.0
        assert created_state.attributes["device_class"] == "pm25"
        assert created_state.attributes["state_class"] == "measurement"
        assert created_state.attributes["unit_of_measurement"] == "μg/m³"
        assert hass.states.get("sensor.docker_bad_metadata").state == "5"
        assert hass.states.get("air_quality.docker_bad_metadata_aqi") is None
        aqi_state = hass.states.get("air_quality.docker_flow_pm25_aqi")
        assert aqi_state.state == "fair", aqi_state
        assert "device_class" not in aqi_state.attributes
        assert "unit_of_measurement" not in aqi_state.attributes

        # Saving unrelated entity changes must preserve the running source
        # template and its state, including when a new platform is introduced.
        original_entity = hass.data["sensor"].get_entity("sensor.docker_flow_pm25")
        saved_options = copy.deepcopy(dict(entry.options))
        device_name = next(iter(saved_options["devices"]))
        added = {"platform": "switch", "name": "Incremental Switch",
                 "entity_id": "switch.incremental", "entity_key": "incremental",
                 "initial_value": "off", "persistent": False}
        for records in ([added], [{**added, "initial_value": "on"}], []):
            options = copy.deepcopy(saved_options)
            options["devices"][device_name].extend(records)
            hass.config_entries.async_update_entry(entry, options=options)
            await hass.async_block_till_done()
            assert hass.data["sensor"].get_entity("sensor.docker_flow_pm25") is original_entity
            assert hass.states.get("sensor.docker_flow_pm25") is created_state
            if records:
                assert hass.states.get("switch.incremental").state == records[0]["initial_value"]
            else:
                assert hass.states.get("switch.incremental") is None

        registry = er.async_get(hass)
        created_registry_entry = registry.async_get("sensor.docker_flow_pm25")
        usage_entries = [
            item for item in er.async_entries_for_config_entry(registry, entry.entry_id)
            if "source_usage:" in item.unique_id
        ]
        assert len(usage_entries) == 2
        for usage in usage_entries:
            usage_state = hass.states.get(usage.entity_id)
            assert usage_state.state == hass.states.get("sensor.docker_flow_pm25").state
            assert usage_state.attributes["virtual_entity_id"] == "sensor.docker_flow_pm25"
            assert usage_state.attributes["source_entity_id"] in source_ids
            assert usage_state.attributes["virtual_entities"] == ["sensor.docker_flow_pm25"]
            assert usage.device_id is None
        # Recreate a missing reverse link from saved options during reload.
        missing_usage = usage_entries[0]
        registry.async_remove(missing_usage.entity_id)
        await hass.async_block_till_done()
        assert hass.states.get(missing_usage.entity_id) is None
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        repaired_usage = registry.async_get(missing_usage.entity_id)
        assert repaired_usage.unique_id == missing_usage.unique_id
        assert hass.states.get(repaired_usage.entity_id).attributes["virtual_entities"] == ["sensor.docker_flow_pm25"]
        assert len([
            item for item in er.async_entries_for_config_entry(registry, entry.entry_id)
            if "source_usage:" in item.unique_id
        ]) == 2
        assert created_registry_entry is not None
        assert created_registry_entry.device_id is not None
        original_unique_id = created_registry_entry.unique_id
        device_id = created_registry_entry.device_id
        aqi_unique_id = registry.async_get("air_quality.docker_flow_pm25_aqi").unique_id
        assert "source_configuration" in hass.states.get("sensor.docker_flow_pm25").attributes
        assert len(hass.states.get("sensor.docker_flow_pm25").attributes["source_diagnostics"]) == 2
        for suffix in ("aqi",):
            companion_id = f"sensor.docker_flow_pm25_{suffix}"
            if suffix != "aqi":
                companion_id = companion_id.replace("sensor.", "sensor.src_", 1)
            if suffix == "aqi":
                companion_id = companion_id.replace("sensor.", "air_quality.", 1)
            assert hass.states.get(companion_id) is not None
            companion_entry = registry.async_get(companion_id)
            assert companion_entry is not None
            assert companion_entry.device_id == device_id

        options_flow = hass.config_entries.options
        result = await options_flow.async_init(
            entry.entry_id,
            data={CONF_ACTION: ACTION_EDIT_ENTITY},
        )
        assert result["step_id"] == "select_entity"
        entity_key = suggested_form_values(result["data_schema"])[CONF_ENTITY_KEY]
        result = await configure_flow(
            options_flow,
            result,
            {CONF_ENTITY_KEY: entity_key},
        )
        assert result["step_id"] == "edit_entity_source"
        result = await configure_flow(
            options_flow,
            result,
            {CONF_REFERENCE_ENTITY_ID: source_ids},
        )
        assert result["step_id"] == "edit_sensor_conversion"
        result = await configure_flow(
            options_flow,
            result,
            {
                CONF_SENSOR_CONVERSION: "state",
                CONF_SENSOR_AGGREGATION: "maximum",
            },
        )
        assert result["step_id"] == "edit_entity_helper"
        result = await configure_flow(
            options_flow,
            result,
            {CONF_HELPER_UPDATE_MODE: HELPER_UPDATE_FORCE},
        )
        assert result["step_id"] == "edit_entity"
        edit_defaults = _flatten_entity_form_sections(suggested_form_values(result["data_schema"]))
        edit_defaults[CONF_ENTITY_NAME] = "Docker PM2.5 Maximum"
        edit_defaults["device_configuration_url"] = ""
        edit_defaults["device_via_device_id"] = ""
        edit_defaults["icon"] = "mdi:air-filter"
        edit_defaults["pull_interval"] = 0
        # The frontend omits an optional text field when the user clears it.
        edit_defaults.pop("entity_id", None)
        edit_defaults = result["data_schema"](edit_defaults)
        assert edit_defaults["entity_id"] == ""

        invalid_defaults = dict(edit_defaults)
        invalid_defaults[CONF_VALUE_TEMPLATE] = "{{ invalid template"
        invalid_result = await options_flow.async_configure(
            result["flow_id"], invalid_defaults
        )
        assert invalid_result["type"] == FlowResultType.FORM
        assert invalid_result["step_id"] == "edit_entity"
        assert "invalid_template" in invalid_result["errors"].values(), (
            invalid_result["errors"]
        )

        result = await configure_flow(options_flow, invalid_result, edit_defaults)
        assert result["type"] == FlowResultType.CREATE_ENTRY
        await hass.async_block_till_done()

        assert hass.states.get("sensor.docker_flow_pm25") is None
        modified_id = "sensor.docker_pm2_5_maximum"
        modified_state = hass.states.get(modified_id)
        assert modified_state is not None
        for usage in usage_entries:
            assert hass.states.get(usage.entity_id).attributes["virtual_entities"] == [modified_id]
            assert hass.states.get(usage.entity_id).attributes["friendly_name"].endswith(f"({modified_id})")
        assert float(modified_state.state) == 20.0
        assert modified_state.attributes["unit_of_measurement"] == "μg/m³"
        modified_registry_entry = registry.async_get(modified_id)
        assert modified_registry_entry is not None
        assert modified_registry_entry.unique_id == original_unique_id
        assert modified_registry_entry.device_id == device_id
        assert registry.async_get("sensor.docker_flow_pm25") is None
        assert registry.async_get(f"{modified_id.replace('sensor.', 'air_quality.', 1)}_aqi").unique_id == aqi_unique_id
        assert "source_configuration" in modified_state.attributes
        for suffix in ("aqi",):
            old_domain = "air_quality" if suffix == "aqi" else "sensor"
            prefix = "src_" if suffix != "aqi" else ""
            assert registry.async_get(f"{old_domain}.{prefix}docker_flow_pm25_{suffix}") is None
            companion_id = f"{modified_id}_{suffix}"
            if suffix != "aqi":
                companion_id = companion_id.replace("sensor.", "sensor.src_", 1)
            if suffix == "aqi":
                companion_id = companion_id.replace("sensor.", "air_quality.", 1)
            companion_entry = registry.async_get(companion_id)
            assert companion_entry is not None
            assert companion_entry.device_id == device_id

        hass.states.async_set(
            source_ids[1],
            "0.03",
            {"device_class": "pm25", "unit_of_measurement": "mg/m³"},
        )
        await hass.async_block_till_done()
        assert float(hass.states.get(modified_id).state) == 30.0
        hass.states.async_set(source_ids[1], "0.06", {"device_class": "pm25", "unit_of_measurement": "mg/m³"})
        await hass.async_block_till_done()
        await asyncio.sleep(0.1)
        await hass.async_block_till_done()
        assert float(hass.states.get(modified_id).state) == 60.0
        for usage in usage_entries:
            # Mirrors sample changing numbers to keep Recorder small, so they
            # may still show an earlier value here.
            assert float(hass.states.get(usage.entity_id).state) in (20.0, 30.0, 60.0)
        assert hass.states.get(f"{modified_id.replace('sensor.', 'air_quality.', 1)}_aqi").state == "poor"

        for source_id in source_ids:
            hass.states.async_set(
                source_id,
                "unavailable",
                {"device_class": "pm25", "unit_of_measurement": "μg/m³"},
            )
        await hass.async_block_till_done()
        assert hass.states.get(modified_id).state == "unavailable"
        await asyncio.sleep(0.1)
        await hass.async_block_till_done()
        assert hass.states.get(f"{modified_id.replace('sensor.', 'air_quality.', 1)}_aqi").state == "poor"
        assert hass.states.get(f"{modified_id.replace('sensor.', 'air_quality.', 1)}_aqi").attributes["air_quality_stale"] is True

        hass.states.async_set(
            source_ids[0],
            "25",
            {"device_class": "pm25", "unit_of_measurement": "μg/m³"},
        )
        await asyncio.sleep(0.1)
        await hass.async_block_till_done()
        recovered_state = hass.states.get(modified_id)
        runtime_entity = get_entity_from_domain(
            hass, "sensor", modified_id
        )
        assert float(recovered_state.state) == 25.0, (
            recovered_state,
            runtime_entity._restore_waiting_for_sources,
            runtime_entity._render_template(runtime_entity._value_template),
            runtime_entity._value_template,
        )
        assert recovered_state.attributes["available"] is True
        await asyncio.sleep(0.1)
        await hass.async_block_till_done()
        assert hass.states.get(f"{modified_id.replace('sensor.', 'air_quality.', 1)}_aqi").state == "fair"
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        assert registry.async_get(f"{modified_id.replace('sensor.', 'air_quality.', 1)}_aqi").unique_id == aqi_unique_id
        assert hass.states.get(f"{modified_id.replace('sensor.', 'air_quality.', 1)}_aqi_aqi") is None
        # Exercise the new source-specific UI using the real HA FlowManager.
        result = await options_flow.async_init(entry.entry_id, data={CONF_ACTION: ACTION_EDIT_ENTITY})
        result = await configure_flow(options_flow, result, {CONF_ENTITY_KEY: entity_key})
        result = await configure_flow(options_flow, result, {CONF_REFERENCE_ENTITY_ID: source_ids})
        result = await configure_flow(options_flow, result, {
            CONF_SENSOR_CONVERSION: "state", CONF_SENSOR_AGGREGATION: "maximum"})
        result = await configure_flow(options_flow, result, {CONF_HELPER_UPDATE_MODE: "keep_current"})
        assert result["step_id"] == "edit_entity"
        values = _flatten_entity_form_sections(suggested_form_values(result["data_schema"]))
        values["configure_air_quality_sources"] = True
        result = await configure_flow(options_flow, result, values)
        assert result["step_id"] == "air_quality_scope"
        result = await configure_flow(options_flow, result, {
            "scope": "leaves", "sources": source_ids, "missing": "skip"})
        assert result["step_id"] == "air_quality_source_rules"
        result = await configure_flow(options_flow, result, {"source": source_ids[0], "action": "edit"})
        assert result["step_id"] == "edit_air_quality_setup"
        values = suggested_form_values(result["data_schema"])
        values.update({f"boundary_{index+1}": value for index, value in enumerate([100, 200, 300, 400, 500])})
        result = await configure_flow(options_flow, result, values)
        assert result["step_id"] == "air_quality_source_rules"
        result = await configure_flow(options_flow, result, {"source": source_ids[0], "action": "continue"})
        assert result["step_id"] == "edit_entity"
        values = _flatten_entity_form_sections(suggested_form_values(result["data_schema"]))
        result = await configure_flow(options_flow, result, values)
        assert result["type"] == FlowResultType.CREATE_ENTRY
        await hass.async_block_till_done()
        assert float(hass.states.get(modified_id).state) == 25.0
        assert hass.states.get(f"{modified_id.replace('sensor.', 'air_quality.', 1)}_aqi").state == "good"
        assert hass.states.get(f"{modified_id.replace('sensor.', 'air_quality.', 1)}_aqi").attributes["air_quality_logic"]["source_roots"] == source_ids
        assert registry.async_get(f"{modified_id.replace('sensor.', 'air_quality.', 1)}_aqi").unique_id == aqi_unique_id
        reloaded = await hass.config_entries.async_reload(entry.entry_id)
        assert reloaded, (entry.state, entry.reason)
        await hass.async_block_till_done()
        assert hass.states.get(f"{modified_id.replace('sensor.', 'air_quality.', 1)}_aqi").state == "good"
        # Regression for the screenshot: a valid 0.003 mg/m3 measurement
        # must acquire a category on load, without rewriting the source unit.
        options = copy.deepcopy(dict(entry.options))
        next(iter(options["devices"].values())).append({
            "platform": "sensor", "entity_id": "sensor.docker_formaldehyde",
            "name": "Docker Formaldehyde", "class": "formaldehyde",
            "unit_of_measurement": "mg/m3", "initial_value": "0.003",
            "persistent": False,
        })
        for quantity in ("pm4", "nitrous_oxide"):
            next(iter(options["devices"].values())).append({
                "platform": "sensor", "entity_id": f"sensor.docker_{quantity}",
                "name": quantity, "class": quantity,
                "unit_of_measurement": "μg/m³", "initial_value": "3",
                "persistent": False,
            })
        hass.states.async_set("sensor.docker_co2_input", "1093")
        next(iter(options["devices"].values())).append({
            "platform": "sensor", "entity_id": "sensor.docker_carbon_dioxide",
            "name": "Docker Carbon Dioxide", "source_entities": ["sensor.docker_co2_input"],
            "value_template": "{{ states('sensor.docker_co2_input') }}",
            "native_templates": {
                "device_class": "{{ state_attr('sensor.docker_co2_input', 'device_class') }}",
                "unit_of_measurement": "{{ state_attr('sensor.docker_co2_input', 'unit_of_measurement') }}",
            },
        })
        hass.config_entries.async_update_entry(entry, options=options)
        await hass.async_block_till_done()
        assert hass.states.get("air_quality.docker_carbon_dioxide_aqi").state == "unknown"
        hass.states.async_set("sensor.docker_co2_input", "1093", {
            "device_class": "carbon_dioxide", "unit_of_measurement": "ppm",
        })
        await hass.async_block_till_done()
        await asyncio.sleep(0.1)
        await hass.async_block_till_done()
        assert hass.states.get("air_quality.docker_carbon_dioxide_aqi").state == "moderate"
        # Missing readings retain the last grade, visibly marked stale, even
        # across a reload. A new valid reading clears the stale marker.
        hass.states.async_set("sensor.docker_co2_input", "unavailable")
        await hass.async_block_till_done()
        await asyncio.sleep(0.1)
        await hass.async_block_till_done()
        assert hass.states.get("air_quality.docker_carbon_dioxide_aqi").state == "moderate"
        assert hass.states.get("air_quality.docker_carbon_dioxide_aqi").attributes["air_quality_stale"] is True
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        assert hass.states.get("air_quality.docker_carbon_dioxide_aqi").state == "moderate"
        hass.states.async_set("sensor.docker_co2_input", "500", {
            "device_class": "carbon_dioxide", "unit_of_measurement": "ppm",
        })
        await hass.async_block_till_done()
        await asyncio.sleep(0.1)
        await hass.async_block_till_done()
        assert hass.states.get("air_quality.docker_carbon_dioxide_aqi").state == "good"
        assert hass.states.get("air_quality.docker_carbon_dioxide_aqi").attributes["air_quality_stale"] is False
        assert hass.states.get("air_quality.docker_carbon_dioxide_aqi").attributes["air_quality_logic"]["measurements"]
        for quantity in ("pm4", "nitrous_oxide"):
            assert hass.states.get(f"air_quality.docker_{quantity}_aqi").state == "good"
        assert hass.states.get("sensor.docker_formaldehyde").state == "0.003"
        # Legacy ASCII units are normalized before HA validates sensor state.
        assert hass.states.get("sensor.docker_formaldehyde").attributes["unit_of_measurement"] == "mg/m³"
        assert hass.states.get("air_quality.docker_formaldehyde_aqi").state == "good"
        assert hass.states.get("sensor.docker_formaldehyde_aqim").state == "good"
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        assert hass.states.get("air_quality.docker_formaldehyde_aqi").state == "good"
        for quantity in ("pm4", "nitrous_oxide"):
            assert hass.states.get(f"sensor.docker_{quantity}").state == "3"
            assert hass.states.get(f"air_quality.docker_{quantity}_aqi").state == "good"
        assert hass.states.get("air_quality.docker_carbon_dioxide_aqi").state == "good"
        hass.states.async_set("sensor.docker_co_raw", "6", {
            "device_class": "carbon_monoxide", "unit_of_measurement": "ppm",
        })
        options = copy.deepcopy(dict(entry.options))
        next(iter(options["devices"].values())).append({
            "platform": "sensor", "entity_id": "sensor.docker_pm10_metadata",
            "name": "PM 10.0", "class": "pm10", "initial_value": "12",
            "icon_template": "{{ state_attr('sensor.missing_pm10', 'icon') }}",
            "native_templates": {"unit_of_measurement": "{{ none }}"},
        })
        next(iter(options["devices"].values())).append({
            "platform": "sensor", "entity_id": "sensor.docker_carbon_monoxide",
            "name": "Docker Carbon Monoxide", "class": "carbon_monoxide",
            "initial_value": "6", "source_entities": ["sensor.docker_co_raw"],
            "native_templates": {"unit_of_measurement": "{{ none }}"},
        })
        next(iter(options["devices"].values())).append({
            "platform": "sensor", "entity_id": "sensor.docker_co_detector_2_co",
            "name": "CO_DETECTOR 2 CO", "initial_value": 0,
            "attributes": {"unit_of_measurement": "ppm"},
        })
        hass.states.async_set("binary_sensor.docker_co_alarm_input", "off")
        for source, value in [("sensor.docker_composite_co2_a", "1111"), ("sensor.docker_composite_co2_b", "974")]:
            hass.states.async_set(source, value, {"device_class": "carbon_dioxide", "unit_of_measurement": "ppm"})
        next(iter(options["devices"].values())).append({
            "platform": "sensor", "entity_id": "sensor.docker_composite_co2",
            "name": "Composite CO2", "class": "carbon_dioxide", "initial_value": "1042.5",
            "source_entities": ["sensor.docker_composite_co2_a", "sensor.docker_composite_co2_b"],
            "native_templates": {"unit_of_measurement": "{{ none }}"},
        })
        next(iter(options["devices"].values())).append({
            "platform": "binary_sensor", "entity_id": "binary_sensor.docker_co_alarm",
            "name": "Docker CO Alarm", "class": "carbon_monoxide",
            "source_entities": ["binary_sensor.docker_co_alarm_input"],
            "value_template": "{{ states('binary_sensor.docker_co_alarm_input') }}",
        })
        hass.config_entries.async_update_entry(entry, options=options)
        await hass.async_block_till_done()
        pm10 = hass.states.get("sensor.docker_pm10_metadata")
        assert pm10.attributes["unit_of_measurement"] == "μg/m³"
        assert pm10.attributes["icon"] == "mdi:air-filter"
        assert hass.states.get("air_quality.docker_carbon_monoxide_aqi").state == "fair"
        assert hass.states.get("air_quality.docker_carbon_monoxide_aqi").attributes["air_quality_evaluation_basis"] == "combined_inherited_unit"
        assert hass.states.get("air_quality.docker_composite_co2_aqi").state == "moderate"
        assert "unit_of_measurement" not in hass.states.get("sensor.docker_carbon_monoxide").attributes
        assert hass.states.get("air_quality.docker_co_detector_2_co_aqi").state == "good"
        assert hass.states.get("sensor.docker_co_detector_2_co").attributes["unit_of_measurement"] == "ppm"
        assert hass.states.get("sensor.docker_co_detector_2_co").attributes.get("device_class") is None
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        pm10 = hass.states.get("sensor.docker_pm10_metadata")
        assert pm10.attributes["unit_of_measurement"] == "μg/m³"
        assert pm10.attributes["icon"] == "mdi:air-filter"
        assert hass.states.get("air_quality.docker_carbon_monoxide_aqi").state == "fair"
        assert hass.states.get("air_quality.docker_co_detector_2_co_aqi").state == "good"
        assert float(hass.states.get("sensor.docker_co_detector_2_co").state) == 0
        assert hass.states.get("air_quality.docker_composite_co2_aqi").state == "moderate"
        assert hass.states.get("air_quality.docker_co_alarm_aqi").state == "good"
        assert hass.states.get("sensor.docker_co_alarm_aqim").state == "good"
        for value, expected in [("on", "poor"), ("unavailable", "poor"), ("off", "good")]:
            hass.states.async_set("binary_sensor.docker_co_alarm_input", value)
            await hass.async_block_till_done()
            await asyncio.sleep(0.1)
            await hass.async_block_till_done()
            assert hass.states.get("air_quality.docker_co_alarm_aqi").state == expected
            assert hass.states.get("air_quality.docker_co_alarm_aqi").attributes["air_quality_stale"] is (value == "unavailable")
        # Water measurements must publish native HA units across reloads.
        water_samples = [
            ("ph", "ph", None, 7.2),
            ("ec", "conductivity", "uS/cm", 500),
            ("tds", None, "ppm", 250),
            ("turbidity", None, "NTU", 1.5),
            ("oxygen", None, "mg/L", 8),
            ("orp", "voltage", "mV", -200),
        ]
        options = copy.deepcopy(dict(entry.options))
        for name, device_class, unit, value in water_samples:
            record = {"platform": "sensor", "name": f"Docker Water {name}",
                      "entity_id": f"sensor.docker_water_{name}",
                      "initial_value": value, "state_class": "measurement"}
            if device_class:
                record["class"] = device_class
            if unit:
                record["unit_of_measurement"] = unit
            next(iter(options["devices"].values())).append(record)
        hass.config_entries.async_update_entry(entry, options=options)
        await hass.async_block_till_done()
        for name, device_class, unit, value in water_samples:
            state = hass.states.get(f"sensor.docker_water_{name}")
            assert float(state.state) == value
            assert state.attributes.get("device_class") == device_class
            assert state.attributes.get("unit_of_measurement") == ("μS/cm" if name == "ec" else unit)
            assert state.attributes["state_class"] == "measurement"
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        assert float(hass.states.get("sensor.docker_water_ec").state) == 500
        from custom_components.virtual_layer.config_flow import _apply_sensor_conversion_defaults, _sensor_conversion_choices
        from homeassistant.helpers.template import Template
        ec_sources = ["sensor.docker_ec_input_a", "sensor.docker_ec_input_b"]
        hass.states.async_set(ec_sources[0], "500", {"device_class": "conductivity", "unit_of_measurement": "uS/cm"})
        hass.states.async_set(ec_sources[1], "1.5", {"device_class": "conductivity", "unit_of_measurement": "mS/cm"})
        ec_defaults = _apply_sensor_conversion_defaults(hass, {}, _sensor_conversion_choices(ec_sources, hass)["state"])
        ec_template = Template(ec_defaults["value_template"], hass)
        assert ec_template.async_render() == 1000
        hass.states.async_set(ec_sources[1], "0.001", {"device_class": "conductivity", "unit_of_measurement": "S/cm"})
        assert ec_template.async_render() == 750
        print("Water quality Docker passed: pH, EC aliases, TDS, turbidity, oxygen, ORP and reload")
        # Exercise device mirroring through the same options flow as the UI.
        from homeassistant.helpers import device_registry as dr
        source_device = dr.async_get(hass).async_get_or_create(
            config_entry_id=entry.entry_id, identifiers={("docker_source", "appliance")},
            name="Docker appliance", manufacturer="Samsung", model="Oven",
        )
        mirror_samples = {
            "number": ("180", {"min": 30, "max": 250, "step": 5, "unit_of_measurement": "°C"}),
            "select": ("bake", {"options": ["bake", "grill"]}),
            "button": ("unknown", {}),
            "binary_sensor": ("on", {"device_class": "motion"}),
        }
        for domain, (state, attrs) in mirror_samples.items():
            source = registry.async_get_or_create(
                domain, "docker_source", domain, suggested_object_id="docker_appliance",
                config_entry=entry, device_id=source_device.id,
            )
            hass.states.async_set(source.entity_id, state, attrs)
        manager = hass.config_entries.options
        result = await manager.async_init(entry.entry_id, data={"action": "copy_device"})
        result = await manager.async_configure(result["flow_id"], {"source_device": source_device.id})
        result = await manager.async_configure(result["flow_id"], {
            "device_name": "Docker mirrored appliance",
            "source_entities": [f"{domain}.docker_appliance" for domain in mirror_samples],
        })
        assert result["step_id"] == "copy_device_review", result
        assert "number.docker_appliance_virtual" in result["description_placeholders"]["entities"]
        result = await manager.async_configure(result["flow_id"], {})
        assert result["type"] == FlowResultType.CREATE_ENTRY, result
        await hass.async_block_till_done()
        assert float(hass.states.get("number.docker_appliance_virtual").state) == 180
        assert hass.states.get("number.docker_appliance_virtual").attributes["max"] == 250
        assert hass.states.get("select.docker_appliance_virtual").attributes["options"] == ["bake", "grill"]
        assert hass.states.get("button.docker_appliance_virtual").state != "unavailable"
        hass.states.async_set("binary_sensor.docker_appliance", "off", {"device_class": "motion"})
        await hass.async_block_till_done()
        assert hass.states.get("binary_sensor.docker_appliance_virtual").state == "off"
        mirrored_device = registry.async_get("number.docker_appliance_virtual").device_id
        assert mirrored_device != source_device.id
        assert all(registry.async_get(f"{domain}.docker_appliance_virtual").device_id == mirrored_device
                   for domain in mirror_samples)
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        assert registry.async_get("number.docker_appliance_virtual").device_id == mirrored_device
        mirrored_key = next(key for key, entities in entry.options["devices"].items()
                            if any(entity.get("entity_id") == "number.docker_appliance_virtual" for entity in entities))
        result = await manager.async_init(entry.entry_id, data={"action": "delete_device"})
        result = await manager.async_configure(result["flow_id"], {"managed_device_name": mirrored_key})
        assert result["type"] == FlowResultType.CREATE_ENTRY
        await hass.async_block_till_done()
        assert hass.states.get("number.docker_appliance_virtual") is None
        assert hass.states.get("number.docker_appliance") is not None
        print("Device-copy Docker passed: review, native properties, unknown button, direct motion, grouping, reload and deletion")
        # Meter platform setup and services must work in the real HA container.
        options = copy.deepcopy(dict(entry.options))
        hass.states.async_set("sensor.docker_energy_source", "100", {"unit_of_measurement": "kWh", "device_class": "energy"})
        next(iter(options["devices"].values())).append({
            "platform": "sensor", "name": "Docker Meter", "entity_id": "sensor.docker_meter",
            "initial_value": "0", "persistent": True,
            "source_entities": ["sensor.docker_energy_source"],
            "utility_meter_enabled": True, "utility_meter_cycle": "monthly",
            "utility_meter_start": "2026-01-15T00:00:00", "utility_meter_rate": 100,
            "utility_meter_compare_previous_month": True,
        })
        hass.config_entries.async_update_entry(entry, options=options)
        await hass.async_block_till_done()
        hass.states.async_set("sensor.docker_energy_source", "102", {"unit_of_measurement": "kWh", "device_class": "energy"})
        await hass.async_block_till_done()
        await hass.async_block_till_done()
        assert float(hass.states.get("sensor.docker_meter").state) == 2
        assert float(hass.states.get("sensor.docker_meter_cost").state) == 200
        assert hass.states.get("sensor.docker_meter_last_month_same_time") is not None
        for action, payload, expected in [("adjust_utility_meter", {"amount": 3}, 5), ("calibrate_utility_meter", {"value": 42}, 42), ("reset_utility_meter", {}, 0)]:
            await hass.services.async_call("virtual_layer", action, {"entity_id": "sensor.docker_meter", **payload}, blocking=True)
            await hass.async_block_till_done()
            assert float(hass.states.get("sensor.docker_meter").state) == expected
            if action == "calibrate_utility_meter":
                options = copy.deepcopy(dict(entry.options))
                for entities in options["devices"].values():
                    for configured in entities:
                        if configured.get("entity_id") == "sensor.docker_meter":
                            configured.update(utility_meter_cycle="hourly", utility_meter_rate=200,
                                              utility_meter_correction="57", utility_meter_correction_id="docker-edit")
                hass.config_entries.async_update_entry(entry, options=options)
                await hass.async_block_till_done()
                assert float(hass.states.get("sensor.docker_meter").state) == 57
                assert await hass.config_entries.async_reload(entry.entry_id)
                await hass.async_block_till_done()
                assert float(hass.states.get("sensor.docker_meter").state) == 57
                hass.states.async_set("sensor.docker_energy_source", "104", {"unit_of_measurement": "kWh", "device_class": "energy"})
                await hass.async_block_till_done()
                await hass.async_block_till_done()
                assert float(hass.states.get("sensor.docker_meter").state) == 59
                assert float(hass.states.get("sensor.docker_meter_cost").state) == 11800
        assert registry.async_get("sensor.docker_meter").device_id == registry.async_get("sensor.docker_meter_cost").device_id
        print("Utility Meter Docker passed: anchored monthly setup, usage, cost, adjustment, calibration, reset and Device grouping")
        await test_audit_regressions(hass, entry)
        await test_ai_and_compensation_runtime(hass, entry)
        await test_media_control_labels(hass, entry)
        await test_text_alias_runtime(hass, entry)
        await test_diagnostic_retention_runtime(hass, entry)
        await test_background_cleanup_runtime(hass, entry)
    finally:
        await hass.async_stop()


async def test_background_cleanup_runtime(hass, entry):
    """Exercise actual background tasks, interval callbacks and cancellation."""
    from custom_components.virtual_layer import cleanup

    with patch.object(cleanup, "CLEANUP_INTERVAL", timedelta(seconds=1)), \
            patch.object(cleanup, "cleanse", wraps=cleanup.cleanse) as cleanse:
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        initial = cleanse.call_count
        assert initial > 0, "Startup background sweep did not run"
        for _ in range(20):
            await asyncio.sleep(0.1)
            await hass.async_block_till_done(wait_background_tasks=True)
            if cleanse.call_count > initial:
                break
        assert cleanse.call_count > initial, "Periodic background sweep did not run"
        assert all(call.kwargs == {} for call in cleanse.call_args_list)
        assert await hass.config_entries.async_unload(entry.entry_id)
        stopped = cleanse.call_count
        await asyncio.sleep(1.1)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert cleanse.call_count == stopped, "Cleanup continued after unload"
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    print("Background cleanup Docker passed: startup, real interval, default retention, unload cancellation")


async def test_diagnostic_retention_runtime(hass, entry):
    """Real HA timers must expire diagnostics while retaining functional data."""
    original = copy.deepcopy(dict(entry.options))
    options = copy.deepcopy(original)
    targets = [f"{domain}.docker_retention" for domain in ("sensor", "tag")]
    for target in targets:
        next(iter(options["devices"].values())).append({
            "platform": target.split(".")[0], "name": target.split(".")[1],
            "entity_id": target, "initial_value": "ready", "persistent": True,
            "attributes": {"configured": "initial"},
            "diagnostic_attributes": ["trace", "configured"],
        })
    # Shorten only the diagnostic age so the actual HA expiry callbacks can
    # run in this container without a simulated clock or mocked event loop.
    with patch("custom_components.virtual_layer.attribute_retention.MAX_DIAGNOSTIC_AGE", timedelta(seconds=3)):
        try:
            hass.config_entries.async_update_entry(entry, options=options)
            await hass.async_block_till_done()
            for target in targets:
                await hass.services.async_call("virtual_layer", "set_attributes", {
                    "entity_id": target, "attributes": {
                        "trace": list(range(100)), "operational_history": list(range(100)),
                        "configured": "override",
                    },
                }, blocking=True)
            await hass.async_block_till_done()
            for target in targets:
                state = hass.states.get(target)
                assert state.attributes["trace"] == list(range(68, 100))
                assert "diagnostic_attribute_retention" in state.attributes
                from custom_components.virtual_layer.debug import DEBUG_SUFFIX
                registry = er.async_get(hass)
                control_id = registry.async_get_entity_id(
                    "button", COMPONENT_DOMAIN, registry.async_get(target).unique_id + DEBUG_SUFFIX,
                )
                assert control_id is not None
                assert registry.async_get(control_id).device_id == registry.async_get(target).device_id
                target_row = registry.async_get(target)
                expected_name = f"Debug - {target_row.name or target_row.original_name or state.name}"
                control_row = registry.async_get(control_id)
                assert control_row.original_name == expected_name
                # Current HA includes the Device in legacy friendly names.
                # Keep the component's exact generated name while checking
                # the full display name against HA's public naming policy.
                friendly_name = getattr(er, "async_get_legacy_friendly_name", None)
                expected_friendly_name = (
                    friendly_name(hass, control_row) if friendly_name is not None
                    else control_row.name or expected_name
                )
                assert hass.states.get(control_id).name == expected_friendly_name, (
                    target, hass.states.get(control_id).name, expected_friendly_name,
                    control_row.original_name,
                )
                await hass.services.async_call("button", "press", {"entity_id": control_id}, blocking=True)
                await hass.async_block_till_done()
                assert hass.states.get(control_id).attributes["debug_result"]["virtual_entity_id"] == target
            await asyncio.sleep(3.1)
            await hass.async_block_till_done()
            for target in targets:
                state = hass.states.get(target)
                assert "trace" not in state.attributes
                assert "diagnostic_attribute_retention" not in state.attributes
                assert state.attributes["operational_history"] == list(range(100))
                assert state.attributes["configured"] == "override"
        finally:
            hass.config_entries.async_update_entry(entry, options=original)
            await hass.async_block_till_done()
    print("Diagnostic retention Docker passed: sensor/tag real expiry timers, bounded traces, retained functional values, removal")


async def test_text_alias_runtime(hass, entry):
    from custom_components.virtual_layer.config_flow import _source_command_actions

    source = "input_text.alias_source"
    assert hass.states.get(source) is not None
    options = copy.deepcopy(dict(entry.options))
    next(iter(options["devices"].values())).append({
        "platform": "text", "name": "Docker Text Alias",
        "entity_id": "text.docker_alias", "initial_value": "old",
        "source_entities": [source],
        "native_templates": {"native_value": "{{ states('input_text.alias_source') }}"},
        "command_actions": _source_command_actions("text", [source], [hass.states.get(source)]),
    })
    hass.config_entries.async_update_entry(entry, options=options)
    await hass.async_block_till_done()
    for value in ("123", "True", "[1, 2]", '{"a":1}', "  hello\n", "{{ 1 + 1 }}", ""):
        await hass.services.async_call("text", "set_value", {
            "entity_id": "text.docker_alias", "value": value,
        }, blocking=True)
        await hass.async_block_till_done()
        assert hass.states.get(source).state == value
        assert hass.states.get("text.docker_alias").state == value
    await hass.services.async_call("input_text", "set_value", {
        "entity_id": source, "value": "  external\n",
    }, blocking=True)
    await hass.async_block_till_done()
    assert hass.states.get("text.docker_alias").state == "  external\n"
    print("Text alias Docker passed: native services, literal payloads, whitespace, source feedback")


async def test_zigbee_refresh_runtime():
    import json
    from types import SimpleNamespace
    from homeassistant.components import mqtt
    from custom_components.virtual_layer import zigbee_refresh as refresh

    hass = HomeAssistant(tempfile.mkdtemp())
    address = "0x00124b0012345678"
    source = "light.docker_zigbee_source"
    inventory = [{"ieee_address": address, "supported": True, "type": "Router",
                  "friendly_name": "docker_light",
                  "power_source": "Mains (single phase)", "definition": {"exposes": [
                      {"type": "binary", "property": "state", "access": 7},
                  ]}}]
    hass.states.async_set(source, "unavailable")
    hass.data[mqtt.DATA_MQTT] = SimpleNamespace(client=SimpleNamespace(connected=True))
    unsubs = []
    callbacks = {}

    async def subscribe(_hass, topic, callback, _qos):
        callbacks[topic] = callback
        callback(SimpleNamespace(topic=topic, payload=json.dumps(
            inventory if topic.endswith("/devices") else {"state": "online"},
        )))
        remove = Mock()
        unsubs.append(remove)
        return remove

    with patch.object(refresh, "_source_target", return_value=("custom/zigbee", address)), \
         patch.object(mqtt, "async_subscribe", side_effect=subscribe), \
         patch.object(mqtt, "async_publish", new_callable=AsyncMock) as publish:
        remove = refresh.async_watch_sources(hass, [source])
        try:
            await hass.async_block_till_done()
            publish.assert_awaited_once_with(
                hass, f"custom/zigbee/{address}/get", '{"state": ""}', qos=0, retain=False,
            )
            assert hass.states.get(source).state == "unavailable"
            topic = "custom/zigbee/docker_light"
            callbacks[topic](SimpleNamespace(topic=topic, payload=json.dumps({
                "linkquality": 101, "battery": 90,
                "last_seen": "2026-01-01T00:00:00Z",
            })))
            diagnostics = refresh.diagnostic_attributes(hass, source)
            assert diagnostics["zigbee_linkquality"] == 101
            assert diagnostics["zigbee_battery"] == 90
            assert diagnostics["zigbee_last_seen"] == "2026-01-01T00:00:00+00:00"
            assert diagnostics["zigbee_bridge_availability"] == "online"
            from custom_components.virtual_layer.source_diagnostics import attributes as source_snapshot
            snapshot_config = {"_source_diagnostics": {"source_entities": [source]}}
            compact = source_snapshot(hass, snapshot_config, {})["source_diagnostics"][source]
            assert compact["source_available"] is False
            assert compact["zigbee_bridge_availability"] == "online"
            assert not compact.keys() & {"source_state", "zigbee_linkquality", "zigbee_battery", "zigbee_last_seen"}
            detailed = source_snapshot(hass, snapshot_config, {}, include_details=True)["source_diagnostics"][source]
            assert detailed["source_state"] == "unavailable"
            assert detailed["zigbee_linkquality"] == 101
            assert detailed["zigbee_battery"] == 90
            await refresh.async_request_networkmap(hass, [source, source])
            topic = "custom/zigbee/bridge/info"
            callbacks[topic](SimpleNamespace(topic=topic, payload=json.dumps({
                "coordinator": {"ieee_address": "0x0000000000000001", "type": "zStack"},
                "network": {"channel": 20}, "config": {"password": "not exposed"},
            })))
            topic = "custom/zigbee/bridge/response/networkmap"
            callbacks[topic](SimpleNamespace(topic=topic, payload=json.dumps({
                "status": "ok", "data": {"type": "raw", "value": {
                    "nodes": [{"ieeeAddr": address, "type": "EndDevice"},
                              {"ieeeAddr": "0x0000000000000002", "type": "Router", "friendlyName": "Hall router"}],
                    "links": [{"source": {"ieeeAddr": address}, "target": {"ieeeAddr": "0x0000000000000002"},
                              "relationship": 1, "lqi": 180}],
                }},
            })))
            diagnostics = refresh.diagnostic_attributes(hass, source)
            assert diagnostics["zigbee_hub"]["role"] == "Coordinator"
            assert diagnostics["zigbee_channel"] == 20
            assert diagnostics["zigbee_parent"]["name"] == "Hall router"
            assert diagnostics["zigbee_neighbors"][0]["linkquality"] == 180
            assert "password" not in str(diagnostics)
            await hass.data[refresh._DATA]._refresh()
            assert publish.await_count == 2
        finally:
            remove()
            await hass.async_block_till_done()
        assert refresh._DATA not in hass.data
        assert all(unsubscribe.call_count == 1 for unsubscribe in unsubs)
    hass.data.pop(mqtt.DATA_MQTT)
    await hass.async_stop()
    print("Zigbee refresh Docker passed: native MQTT API, bounded GET, passive diagnostics, truthful availability, cleanup (mocked broker)")


async def test_media_geojson_latency_runtime():
    import json
    from custom_components.virtual_layer import osm_tiles
    from custom_components.virtual_layer.image import IMAGE_SCHEMA, VirtualImage
    from custom_components.virtual_layer.polygon import load_polygon_zones
    from custom_components.virtual_layer.geojson_catalog import GeoJSONCatalog

    hass = HomeAssistant(tempfile.mkdtemp())
    document = {
        "type": "Feature", "properties": {"name": "Smoke"},
        "geometry": {"type": "Polygon", "coordinates": [
            [[127, 37], [127.01, 37], [127.01, 37.01], [127, 37]],
        ]},
    }
    path = Path(hass.config.path("nested.json"))
    await hass.async_add_executor_job(path.write_text, "[" * 2000 + "0" + "]" * 2000)
    zones, errors = await load_polygon_zones(
        hass, inline_geojson=document, files=[str(path)], return_errors=True,
    )
    assert len(zones) == len(errors) == 1
    output = BytesIO()
    Image.new("RGB", (512, 512), "blue").save(output, "PNG")
    with patch.object(osm_tiles, "_naver_version", AsyncMock(return_value="123")), \
         patch.object(osm_tiles, "_fetch_tile", AsyncMock(return_value=output.getvalue())) as fetch:
        first, second = await asyncio.gather(
            osm_tiles.async_map_background(hass, zones),
            osm_tiles.async_map_background(hass, zones),
        )
        assert first == second and first
        calls = fetch.await_count
        assert 1 <= calls <= osm_tiles.MAX_TILES
        assert await osm_tiles.async_map_background(hass, zones) == first
        assert fetch.await_count == calls
        assert not hass.data["virtual_layer_map_background_pending"]

    image = VirtualImage(IMAGE_SCHEMA({
        "name": "Retarget", "entity_id": "image.retarget",
        "image_url": "https://example.test/old.png",
    }), hass, False)
    image.hass = hass
    started, release = asyncio.Event(), asyncio.Event()

    async def download(_url):
        started.set()
        await release.wait()
        return Mock(content=b"old", content_type="image/png")

    image._async_load_image_from_url = download
    pending = asyncio.create_task(image.async_image())
    await asyncio.wait_for(started.wait(), 1)
    image._apply_native_template_value("image_url", "https://example.test/new.png")
    release.set()
    assert await pending is None
    assert image._cached_image is None and image._last_image is None

    from homeassistant.components.camera import Camera

    class SourceCamera(Camera):
        _attr_supported_features = CameraEntityFeature.STREAM

        async def async_handle_async_webrtc_offer(self, offer, session, send):
            self.send = send
            send("answer")

    source, replacement = SourceCamera(), SourceCamera()
    source.close_webrtc_session = Mock()
    replacement.close_webrtc_session = Mock()
    component = Mock(get_entity=Mock(return_value=source))
    hass.data["camera"] = component
    camera = VirtualCamera(CAMERA_SCHEMA({
        "name": "Alias", "entity_id": "camera.alias", "source_entity": "camera.old",
    }), False)
    camera.hass = hass
    send = Mock()
    await camera.async_handle_async_webrtc_offer("offer", "session", send)
    send.assert_called_once_with("answer")
    component.get_entity.return_value = replacement
    camera._apply_native_template_value("source_entity", "camera.new")
    camera.close_webrtc_session("session")
    source.send("late")
    assert send.call_count == 1
    source.close_webrtc_session.assert_called_once_with("session")
    replacement.close_webrtc_session.assert_not_called()
    hass.data.pop("camera")

    catalog = GeoJSONCatalog(hass)
    catalog.refresh = AsyncMock()
    remove = catalog.subscribe(lambda: None)
    remove()
    await hass.async_block_till_done()
    catalog.refresh.assert_not_awaited()
    await hass.async_stop()
    print("Media/GeoJSON Docker passed: shared map cache, malformed-file isolation, late-image rejection, WebRTC ownership, refresh cleanup (simulated sources)")


asyncio.run(test_config_flow_create_modify_runtime())
asyncio.run(test_zigbee_refresh_runtime())
asyncio.run(test_media_geojson_latency_runtime())
print(
    "Virtual Layer Docker compatibility smoke passed "
    f"on Home Assistant {HA_VERSION}"
)
PY
