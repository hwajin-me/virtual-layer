"""Unit tests for Virtual Layer config flow helpers."""

import copy
import json
import logging
from datetime import timedelta
from enum import Enum
from itertools import permutations
from types import MappingProxyType
from unittest.mock import Mock

import pytest

from tests.flow_helpers import suggested_form_values
import voluptuous as vol
import yaml
from homeassistant.components.camera import CameraEntityFeature
from homeassistant.components.alarm_control_panel import AlarmControlPanelEntityFeature
from homeassistant.components.climate import ClimateEntityFeature
from homeassistant.components.climate.const import HVACAction
from homeassistant.components.fan import FanEntityFeature
from homeassistant.components.media_player import MediaPlayerEntityFeature
from homeassistant.components.vacuum import VacuumActivity
from homeassistant.const import (
    ATTR_ENTITY_ID,
    ATTR_FRIENDLY_NAME,
    ATTR_RESTORED,
    CONF_ICON,
    CONF_NAME,
    CONF_PLATFORM,
    CONF_UNIT_OF_MEASUREMENT,
)
from homeassistant.data_entry_flow import section
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import selector
from homeassistant.helpers.template import Template
from homeassistant.util import dt as dt_util
from voluptuous_serialize import convert

from custom_components.virtual_layer import boiler_control as bc
from custom_components.virtual_layer import setpoint_compensation as sc
from custom_components.virtual_layer.const import CONF_ALARM_CODE
from custom_components.virtual_layer.config_flow import (
    InvalidDomainOptions,
    InvalidFieldValue,
    CLIMATE_NATIVE_TEMPLATE_PROPERTIES,
    DEFAULT_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE,
    LEGACY_DIRECT_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE,
    CONF_CLIMATE_TEMPERATURE_STEP_INPUT,
    CONF_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE,
    CONF_BOILER_ROOM_TEMPERATURE_ENTITY_ID,
    CONF_ADVANCED_SETTINGS,
    CONF_ATTRIBUTE_SOURCES_JSON,
    CONF_ATTRIBUTE_TEMPLATES_JSON,
    CONF_ATTRIBUTES_JSON,
    CONF_COMMAND_ACTIONS_JSON,
    CONF_DEVICE_CONFIGURATION_URL,
    CONF_DEVICE_DETAILS,
    CONF_DEVICE_HW_VERSION,
    CONF_DEVICE_ID,
    CONF_DEVICE_MANUFACTURER,
    CONF_DEVICE_MODEL,
    CONF_DEVICE_NAME,
    CONF_DEVICE_SERIAL_NUMBER,
    CONF_DEVICE_SUGGESTED_AREA,
    CONF_DEVICE_SW_VERSION,
    CONF_DEVICE_VIA_DEVICE_ID,
    CONF_DOMAIN_OPTIONS_JSON,
    CONF_DOMAIN_SETTINGS,
    CONF_ENTITY_NAME,
    CONF_EVENT_HOOKS_JSON,
    CONF_MATTER_LIGHT_TYPE,
    CONF_MATTER_AIR_QUALITY,
    CONF_NATIVE_TEMPLATES_JSON,
    CONF_NATIVE_VALUE_TEMPLATES,
    CONF_POLYGON_GEOJSON_JSON,
    CONF_POLYGON_ESPRESENSE_ANCHORS_JSON,
    CONF_POLYGON_TRACKER_RULES_JSON,
    CONF_REFERENCE_ENTITY_ID,
    CONF_SENSOR_AGGREGATION,
    CONF_SOURCE_ENTITIES_TEXT,
    CONF_TEMPLATE_SOURCES_JSON,
    CONF_TARGET_ENTITY_TYPE,
    DOMAIN_NATIVE_TEMPLATE_PROPERTIES,
    FAN_NATIVE_TEMPLATE_PROPERTIES,
    HUMIDIFIER_NATIVE_TEMPLATE_PROPERTIES,
    NATIVE_TEMPLATE_ATTRIBUTE_ALIASES,
    NATIVE_TEMPLATE_BITMASK_PROPERTIES,
    NATIVE_TEMPLATE_BOOLEAN_PROPERTIES,
    NATIVE_TEMPLATE_DATETIME_PROPERTIES,
    NATIVE_TEMPLATE_LIST_PROPERTIES,
    NATIVE_TEMPLATE_MAPPING_PROPERTIES,
    NATIVE_TEMPLATE_MAXIMUM_PROPERTIES,
    NATIVE_TEMPLATE_MINIMUM_PROPERTIES,
    NATIVE_TEMPLATE_NUMERIC_PROPERTIES,
    NUMERIC_OUTLIER_THRESHOLD,
    InvalidDomainOptions,
    InvalidEntityId,
    InvalidEntityReference,
    InvalidEntitySelection,
    InvalidJson,
    InvalidTemplate,
    _append_ui_entity,
    _async_build_entity_config,
    _auto_helper_profile,
    _boiler_calibration_form_default,
    _boiler_temperature_calibration_schema,
    _boiler_target_temperature_template,
    _apply_fan_source_roles,
    _apply_media_player_source_priorities,
    _apply_matter_fan_level_helper,
    _apply_matter_fan_percentage_helper,
    _apply_motion_hold_minutes,
    _build_device_config,
    _build_entity_config,
    _default_virtual_entity_id,
    _ENTITY_ID_ABBREVIATIONS,
    _delete_entities_schema,
    _delete_ui_device,
    _delete_ui_entities,
    _device_schema,
    _domain_options_error_field,
    _entity_choices,
    _entity_form_defaults,
    _entity_key,
    _entity_key_from_stable_key,
    _entity_schema,
    _entity_type_schema,
    _apply_sensor_conversion_defaults,
    _formaldehyde_unit_upgrade_choice,
    _sensor_conversion_choices,
    _sensor_conversion_schema,
    _sensor_aggregation_from_defaults,
    _sensor_unit_conversion_profile,
    _existing_auto_helper_profile,
    _fan_number_speed_kind,
    _find_entity_by_selection_key,
    _flatten_entity_form_sections,
    _flow_errors,
    _helper_update_schema,
    _helper_usage_schema,
    _json_default,
    _literal_template,
    _log_unhandled_flow_errors,
    _managed_device_choices,
    _matter_air_quality_schema,
    _matter_air_quality_default,
    _matter_fan_source_levels,
    _merged_native_template,
    _lowest_light_capability,
    _native_reference_templates,
    _native_source_helper_default,
    _native_source_template,
    _media_player_priority_template,
    _media_player_source_priority_schema,
    _needs_domain_specific_form,
    _normalize_attribute_mapping,
    _normalize_reference_entity_ids,
    _options_schema,
    _parse_command_actions,
    _parse_entity_key,
    _parse_json_object,
    _parse_json_value,
    _parse_native_templates,
    _parse_source_entities,
    _plain_options,
    _reference_edit_defaults,
    _reference_entity_defaults,
    _reference_entity_schema,
    _regenerate_entity_ids_schema,
    _regenerate_ui_entity_ids,
    _refresh_add_reference_defaults,
    _replace_ui_device,
    _replace_ui_entity,
    _select_device_schema,
    _select_entity_schema,
    _set_auto_helper_profile,
    _setup_schema,
    _source_command_data_template,
    _source_command_actions,
    _SOURCE_COMMAND_CAPABILITY_ATTRIBUTES,
    _stored_entity_ids,
    _validate_platform_entity,
    _validate_entity_templates,
    _without_template_helpers,
)
from custom_components.virtual_layer.fan import FAN_SCHEMA, VirtualFan
from custom_components.virtual_layer.mode_commands import SOURCE_MODE_COMMANDS
from custom_components.virtual_layer.const import (
    ATTR_DEVICE_ATTRIBUTES,
    ATTR_DEVICE_ID,
    ATTR_DEVICES,
    ATTR_ENTITY_KEY,
    ATTR_UNIQUE_ID,
    CONF_ATTRIBUTE,
    CONF_ATTRIBUTE_SOURCES,
    CONF_ATTRIBUTE_TEMPLATES,
    CONF_ATTRIBUTES,
    CONF_AVAILABILITY_TEMPLATE,
    CONF_CLASS,
    CONF_COMMAND_ACTIONS,
    CONF_CONFIGURATION_URL,
    CONF_EVENT_HOOKS,
    CONF_HW_VERSION,
    CONF_ICON_TEMPLATE,
    CONF_INITIAL_AVAILABILITY,
    CONF_INITIAL_VALUE,
    CONF_LOCATION_HELPER,
    CONF_MANUFACTURER,
    CONF_MAX,
    CONF_MIN,
    CONF_MODEL,
    CONF_MEDIA_PLAYER_SOURCE_PRIORITIES,
    CONF_MEDIA_PLAYER_SOURCE_PRIORITY,
    CONF_MOTION_HOLD_MINUTES,
    CONF_MOTION_DETECTION_LOGIC,
    CONF_NATIVE_TEMPLATES,
    CONF_PERSISTENT,
    CONF_PRESENCE_CLASSIFICATION,
    CONF_POLYGON_AWAY_STATE,
    CONF_POLYGON_DISTANCE_METERS,
    CONF_POLYGON_FILES,
    CONF_POLYGON_STRATEGY,
    CONF_POLYGON_TRACKER_RULES,
    CONF_POLYGON_ESPRESENSE_ANCHORS,
    CONF_POLYGONAL_ZONE,
    CONF_PULL_INTERVAL,
    CONF_SERIAL_NUMBER,
    CONF_SOURCE_ENTITIES,
    CONF_SUGGESTED_AREA,
    CONF_SW_VERSION,
    CONF_TEMPLATE_SOURCES,
    CONF_VALUE_TEMPLATE,
    CONF_VIA_DEVICE_ID,
    VIRTUAL_ENTITY_DOMAINS,
    VIRTUAL_ENTITY_COMMANDS,
    VIRTUAL_ENTITY_NON_SERVICE_COMMANDS,
    VIRTUAL_ENTITY_PROXY_SERVICE_OVERRIDES,
)


def _yaml_value(value):
    """Return either a YAML editor object or serialized YAML."""
    return yaml.safe_load(value) if isinstance(value, str) and value else value


pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "progress",
    [101, pytest.param(10**10000, id="huge-integer")],
)
def test_update_domain_options_reject_out_of_range_progress(progress):
    from custom_components.virtual_layer.update import (
        ENTITY_SCHEMA,
        validate_domain_options,
    )

    with pytest.raises(InvalidDomainOptions):
        _validate_platform_entity(
            {
                CONF_PLATFORM: "update",
                CONF_NAME: "Invalid Update",
                CONF_INITIAL_VALUE: "1.0.0",
                "update_percentage": progress,
            },
            ENTITY_SCHEMA,
            validate_domain_options,
        )


@pytest.mark.parametrize("platform", ["climate", "fan", "humidifier"])
def test_native_domain_validation_errors_are_shown_at_form_level(platform):
    assert _domain_options_error_field({CONF_PLATFORM: platform}) == "base"


def test_advanced_domain_validation_errors_remain_attached_to_options():
    assert _domain_options_error_field({CONF_PLATFORM: "vacuum"}) == (
        CONF_DOMAIN_OPTIONS_JSON
    )


def _entity_input(overrides=None):
    data = {
        CONF_DEVICE_NAME: "Laundry",
        CONF_DEVICE_ID: "",
        CONF_DEVICE_MANUFACTURER: "",
        CONF_DEVICE_MODEL: "",
        CONF_DEVICE_SW_VERSION: "",
        CONF_DEVICE_HW_VERSION: "",
        CONF_DEVICE_SERIAL_NUMBER: "",
        CONF_DEVICE_CONFIGURATION_URL: "",
        CONF_DEVICE_SUGGESTED_AREA: "",
        CONF_DEVICE_VIA_DEVICE_ID: "",
        CONF_ENTITY_NAME: "Washer Phase",
        CONF_ICON: "",
        CONF_ICON_TEMPLATE: "",
        ATTR_ENTITY_ID: "",
        CONF_PLATFORM: "sensor",
        CONF_INITIAL_VALUE: "idle",
        CONF_INITIAL_AVAILABILITY: True,
        CONF_PERSISTENT: True,
        CONF_SOURCE_ENTITIES_TEXT: "",
        CONF_TEMPLATE_SOURCES_JSON: "",
        CONF_PULL_INTERVAL: 0,
        CONF_VALUE_TEMPLATE: "",
        CONF_AVAILABILITY_TEMPLATE: "",
        CONF_EVENT_HOOKS_JSON: "",
        CONF_ATTRIBUTES_JSON: "",
        CONF_ATTRIBUTE_SOURCES_JSON: "",
        CONF_ATTRIBUTE_TEMPLATES_JSON: "",
        CONF_DOMAIN_OPTIONS_JSON: "",
    }
    data.update(overrides or {})
    return data


def test_config_flow_builds_and_reopens_anchor_only_polygon_tracker():
    anchors = {
        "sensor.esp_a": {"latitude": 37.5, "longitude": 126.9999},
        "sensor.esp_b": {"latitude": 37.5001, "longitude": 127.0},
        "sensor.esp_c": {"latitude": 37.5, "longitude": 127.0001},
    }
    geojson = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "properties": {"name": "Living Room"},
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [
                        [
                            [126.999, 37.499],
                            [127.001, 37.499],
                            [127.001, 37.501],
                            [126.999, 37.499],
                        ]
                    ],
                },
            }
        ],
    }
    _device, entity = _build_entity_config(
        _entity_input(
            {
                CONF_PLATFORM: "device_tracker",
                ATTR_ENTITY_ID: "device_tracker.indoor",
                CONF_INITIAL_VALUE: "not_home",
                CONF_DOMAIN_SETTINGS: {
                    CONF_POLYGON_GEOJSON_JSON: geojson,
                    CONF_POLYGON_ESPRESENSE_ANCHORS_JSON: anchors,
                },
            }
        )
    )
    assert entity[CONF_POLYGONAL_ZONE][CONF_POLYGON_ESPRESENSE_ANCHORS] == anchors
    defaults = _entity_form_defaults("Indoor", entity)
    assert _yaml_value(defaults[CONF_POLYGON_ESPRESENSE_ANCHORS_JSON]) == anchors


def test_presence_classification_reopens_only_in_dedicated_control():
    defaults = _entity_form_defaults(
        "Presence",
        {
            CONF_PLATFORM: "device_tracker",
            CONF_NAME: "Family",
            CONF_INITIAL_VALUE: "home",
            CONF_PRESENCE_CLASSIFICATION: True,
        },
    )

    assert defaults[CONF_PRESENCE_CLASSIFICATION] is True
    assert CONF_PRESENCE_CLASSIFICATION not in _yaml_value(
        defaults[CONF_DOMAIN_OPTIONS_JSON]
    )


def _section_validators(schema, section_name):
    outer = {marker.schema: validator for marker, validator in schema.schema.items()}
    section_schema = outer[section_name].schema
    return {
        marker.schema: validator for marker, validator in section_schema.schema.items()
    }


@pytest.mark.parametrize(
    "value",
    [123, {}, ["sensor.valid", 42], ("sensor.valid", None)],
)
def test_source_entity_parser_reports_malformed_payloads_as_field_errors(value):
    with pytest.raises(InvalidEntityReference) as err:
        _parse_source_entities(value)

    assert err.value.field_name == CONF_SOURCE_ENTITIES_TEXT


def test_source_entity_parser_accepts_legacy_sequence_payloads():
    assert _parse_source_entities(
        [" sensor.first ", "sensor.second", "sensor.first"]
    ) == ["sensor.first", "sensor.second"]


@pytest.mark.parametrize("value", [123, {}, ["sensor.valid", 42]])
def test_reference_entity_parser_reports_malformed_payloads_as_field_errors(value):
    with pytest.raises(InvalidEntityReference) as err:
        _normalize_reference_entity_ids(value)

    assert err.value.field_name == CONF_REFERENCE_ENTITY_ID


def test_entity_form_collapses_secondary_fields_and_flattens_submissions():
    schema = _entity_schema({CONF_PLATFORM: "climate"})
    outer = {marker.schema: validator for marker, validator in schema.schema.items()}

    for section_name in (
        CONF_DEVICE_DETAILS,
        CONF_ADVANCED_SETTINGS,
        CONF_NATIVE_VALUE_TEMPLATES,
    ):
        assert outer[section_name].options["collapsed"] is True
    assert outer[CONF_DOMAIN_SETTINGS].options["collapsed"] is False

    flattened = _flatten_entity_form_sections(
        {
            CONF_DEVICE_DETAILS: {CONF_DEVICE_ID: "nested-device"},
            CONF_ADVANCED_SETTINGS: {CONF_ATTRIBUTES_JSON: '{"source": true}'},
            CONF_DOMAIN_SETTINGS: {"fan_mode": "auto"},
            CONF_DEVICE_ID: "flat-device",
        }
    )
    assert flattened[CONF_DEVICE_ID] == "flat-device"
    assert flattened[CONF_ATTRIBUTES_JSON] == {"source": True}
    assert flattened["fan_mode"] == "auto"
    assert CONF_DEVICE_DETAILS not in flattened


def test_entity_form_defaults_to_the_selected_domain_prefix():
    defaults = suggested_form_values(_entity_schema(
        {
            CONF_PLATFORM: "sensor",
            CONF_ENTITY_NAME: "Washer Phase",
        }
    ))

    assert defaults[ATTR_ENTITY_ID] == "sensor.washer_phase"



def test_entity_form_preserves_an_existing_entity_id():
    defaults = suggested_form_values(_entity_schema(
        {
            CONF_PLATFORM: "sensor",
            CONF_ENTITY_NAME: "Washer Phase",
            ATTR_ENTITY_ID: "sensor.custom_washer_phase",
        }
    ))

    assert defaults[ATTR_ENTITY_ID] == "sensor.custom_washer_phase"


def test_cleared_entity_id_does_not_restore_schema_suggestion():
    schema = _entity_schema({
        CONF_PLATFORM: "sensor", CONF_ENTITY_NAME: "Washer Phase",
        ATTR_ENTITY_ID: "sensor.custom_washer_phase",
    })
    marker = next(marker for marker in schema.schema if marker == ATTR_ENTITY_ID)
    assert marker.description["suggested_value"] == "sensor.custom_washer_phase"
    assert schema({})[ATTR_ENTITY_ID] == ""
    assert schema({ATTR_ENTITY_ID: ""})[ATTR_ENTITY_ID] == ""
    assert schema({ATTR_ENTITY_ID: "sensor.explicit"})[ATTR_ENTITY_ID] == "sensor.explicit"



def test_entity_form_uses_icon_and_template_selectors():
    schema = _entity_schema({CONF_PLATFORM: "sensor"})
    validators = {
        marker.schema: validator for marker, validator in schema.schema.items()
    }
    icon_marker = next(
        marker
        for marker in schema.schema
        if isinstance(marker, vol.Marker) and marker.schema == CONF_ICON
    )

    assert isinstance(validators[CONF_ICON], selector.IconSelector)
    assert isinstance(validators[CONF_ICON_TEMPLATE], selector.TemplateSelector)
    assert icon_marker.description["suggested_value"] == ""


def test_structured_advanced_fields_use_visible_yaml_textareas():
    """Structured YAML must not be sent to the frontend as a template selector."""
    schema = _entity_schema(
        {
            CONF_PLATFORM: "sensor",
            CONF_ATTRIBUTES_JSON: {"device_class": "temperature"},
        }
    )
    advanced = _section_validators(schema, CONF_ADVANCED_SETTINGS)

    assert all(
        isinstance(validator, selector.TextSelector)
        for field, validator in advanced.items() if field.endswith("_json")
    )
    defaults = schema({})
    assert defaults[CONF_ADVANCED_SETTINGS][CONF_ATTRIBUTES_JSON] == (
        "device_class: temperature"
    )

    tracker_schema = _entity_schema({CONF_PLATFORM: "device_tracker"})
    domain = _section_validators(tracker_schema, CONF_DOMAIN_SETTINGS)
    assert isinstance(domain[CONF_POLYGON_GEOJSON_JSON], selector.TextSelector)


def test_all_config_flow_forms_are_frontend_serializable():
    options = {
        ATTR_DEVICES: {
            "Laundry": [
                {
                    CONF_PLATFORM: "sensor",
                    CONF_NAME: "Washer Phase",
                    CONF_INITIAL_VALUE: "idle",
                }
            ],
        },
    }
    schemas = [
        *(
            (f"entity:{platform}", _entity_schema({CONF_PLATFORM: platform}))
            for platform in VIRTUAL_ENTITY_DOMAINS
        ),
        ("setup", _setup_schema({})),
        ("options", _options_schema(options)),
        (
            "reference",
            _reference_entity_schema(
                device_options=[{"value": "Laundry", "label": "Laundry"}],
            ),
        ),
        ("helper_update", _helper_update_schema()),
        ("helper_usage", _helper_usage_schema()),
        ("entity_type", _entity_type_schema("switch.source", "switch")),
        (
            "sensor_conversion",
            _sensor_conversion_schema(
                {
                    "climate.source:current_temperature": (
                        ("climate.source",),
                        "current_temperature",
                        "temperature",
                        "temperature_unit",
                        "°C",
                        "direct",
                        (1.0,),
                    ),
                }
            ),
        ),
        ("device", _device_schema()),
        ("select_device", _select_device_schema(options)),
        ("select_entity", _select_entity_schema(options)),
        ("delete_entities", _delete_entities_schema(options)),
        ("regenerate_entity_ids", _regenerate_entity_ids_schema()),
    ]

    for name, schema in schemas:
        assert convert(schema, custom_serializer=cv.custom_serializer), name


def test_regenerate_ui_entity_ids_uses_names_and_avoids_collisions(hass):
    hass.states.async_set("sensor.temp", "21")
    options = {
        ATTR_DEVICES: {
            "Kitchen": [
                    {
                        CONF_PLATFORM: "sensor",
                        CONF_NAME: "Temperature",
                        ATTR_ENTITY_ID: "sensor.old_temperature",
                    },
                    {
                        CONF_PLATFORM: "sensor",
                        CONF_NAME: "Temperature",
                        ATTR_ENTITY_ID: "sensor.other_temperature",
                    },
                    {
                        CONF_PLATFORM: "sensor",
                        CONF_NAME: "",
                        ATTR_ENTITY_ID: "sensor.keep_invalid",
                    },
            ]
        }
    }

    regenerated = _regenerate_ui_entity_ids(hass, options)

    assert [entity[ATTR_ENTITY_ID] for entity in regenerated[ATTR_DEVICES]["Kitchen"]] == [
        "sensor.temp_2",
        "sensor.temp_3",
        "sensor.keep_invalid",
    ]
    assert options[ATTR_DEVICES]["Kitchen"][0][ATTR_ENTITY_ID] == "sensor.old_temperature"


def test_regenerate_ui_entity_ids_changes_no_entity_values_except_ids(hass):
    entity = {
        CONF_PLATFORM: "sensor",
        CONF_NAME: "Laundry Temperature",
        ATTR_ENTITY_ID: "sensor.legacy_laundry_temperature",
        CONF_SOURCE_ENTITIES: ["sensor.washer_temperature"],
        CONF_VALUE_TEMPLATE: "{{ states('sensor.washer_temperature') }}",
        CONF_ATTRIBUTES: {"nested": {"preserve": ["all", "values"]}},
        CONF_COMMAND_ACTIONS: {"turn_on": {"action": "homeassistant.update_entity"}},
    }
    options = {
        ATTR_DEVICES: {"Laundry": [entity]},
        ATTR_DEVICE_ATTRIBUTES: {"Laundry": {ATTR_DEVICE_ID: "laundry-1"}},
        "vendor_extension": {"keep": True},
    }
    expected = copy.deepcopy(options)

    regenerated = _regenerate_ui_entity_ids(hass, options)
    regenerated_entity = regenerated[ATTR_DEVICES]["Laundry"][0]

    assert regenerated_entity[ATTR_ENTITY_ID] == "sensor.laundry_temp"
    expected[ATTR_DEVICES]["Laundry"][0][ATTR_ENTITY_ID] = regenerated_entity[ATTR_ENTITY_ID]
    assert regenerated == expected
    assert options[ATTR_DEVICES]["Laundry"][0][ATTR_ENTITY_ID] == "sensor.legacy_laundry_temperature"


def test_single_switch_source_can_target_fan_with_power_command_helpers(hass):
    hass.states.async_set("switch.source", "on", {"friendly_name": "Desk Fan"})

    defaults = _reference_entity_defaults(
        hass,
        ["switch.source"],
        "fan",
    )

    assert defaults[CONF_PLATFORM] == "fan"
    assert defaults[CONF_INITIAL_VALUE] == "off"
    assert defaults[CONF_VALUE_TEMPLATE]
    assert defaults[CONF_NATIVE_VALUE_TEMPLATES]["is_on"] == (
        "{{ states('switch.source') not in ['off', 'unknown', 'unavailable'] }}"
    )
    assert _yaml_value(defaults[CONF_COMMAND_ACTIONS_JSON]) == {
        "turn_off": [
            {
                "action": "switch.turn_off",
                "target": {ATTR_ENTITY_ID: "switch.source"},
            }
        ],
        "turn_on": [
            {
                "action": "switch.turn_on",
                "target": {ATTR_ENTITY_ID: "switch.source"},
            }
        ],
    }

    type_schema = _entity_type_schema("switch.source", "switch")
    assert type_schema({})[CONF_TARGET_ENTITY_TYPE] == "switch"


def test_conversion_form_restores_individual_generated_measurements(hass):
    sources = ["climate.first", "climate.second"]
    for source in sources:
        hass.states.async_set(source, "heat", {"current_temperature": 20, "temperature": 24})
    choices = _sensor_conversion_choices(sources, hass)
    schema = _sensor_conversion_schema(
        choices,
        current_defaults={
            CONF_VALUE_TEMPLATE: (
                "{{ [state_attr('climate.first', 'temperature'), "
                "state_attr('climate.second', 'current_temperature')] | average }}"
            ),
        },
    )
    defaults = schema({})
    assert defaults["sensor_source_conversion_0"] == "temperature"
    assert defaults["sensor_source_conversion_1"] == "current_temperature"


def test_climate_sensor_conversion_generates_typed_temperature_helper(hass):
    hass.states.async_set(
        "climate.living_room",
        "heat",
        {"current_temperature": 21.5, "temperature_unit": "°F"},
    )

    defaults = _reference_entity_defaults(hass, ["climate.living_room"], "sensor")
    choices = _sensor_conversion_choices(["climate.living_room"])
    converted = _apply_sensor_conversion_defaults(
        hass, defaults, choices["climate.living_room:current_temperature"]
    )

    assert converted[CONF_PLATFORM] == "sensor"
    assert converted[CONF_INITIAL_VALUE] == "0"
    assert converted[CONF_VALUE_TEMPLATE] == (
        "{{ state_attr('climate.living_room', 'current_temperature') | float(none) }}"
    )
    assert _yaml_value(converted[CONF_DOMAIN_OPTIONS_JSON]) == {
        "class": "temperature",
        "state_class": "measurement",
        "unit_of_measurement": "°F",
    }


@pytest.mark.parametrize(
    ("entity_id", "attributes", "choice_key", "expected_template", "expected_value"),
    [
        (
            "water_heater.boiler",
            {"current_temperature": 52, "temperature_unit": "°C"},
            "water_heater.boiler:current_temperature",
            "{{ state_attr('water_heater.boiler', 'current_temperature') | float(none) }}",
            "52.0",
        ),
        (
            "climate.bedroom",
            {"temperature": 23, "temperature_unit": "°C"},
            "climate.bedroom:temperature",
            "{{ state_attr('climate.bedroom', 'temperature') | float(none) }}",
            "23.0",
        ),
        (
            "humidifier.bedroom",
            {"humidity": 55},
            "humidifier.bedroom:humidity",
            None,
            "55.0",
        ),
        (
            "weather.home",
            {"wind_speed": 4, "wind_speed_unit": "m/s"},
            "weather.home:wind_speed",
            "{{ state_attr('weather.home', 'wind_speed') | float(none) }}",
            "4.0",
        ),
        (
            "cover.blind",
            {"current_position": 35},
            "cover.blind:current_position",
            None,
            "35.0",
        ),
        (
            "vacuum.robot",
            {"battery_level": 80},
            "vacuum.robot:battery_level",
            None,
            "80.0",
        ),
        ("light.desk", {"brightness": 128}, "light.desk:brightness", None, "50.2"),
        (
            "media_player.speaker",
            {"volume_level": 0.5},
            "media_player.speaker:volume_level",
            None,
            "50.0",
        ),
        (
            "number.target",
            {"device_class": "temperature", "unit_of_measurement": "°C"},
            "number.target:state",
            "{{ states('number.target') | float(none) }}",
            "21.0",
        ),
    ],
)
def test_native_domains_offer_semantically_safe_sensor_conversions(
    hass, entity_id, attributes, choice_key, expected_template, expected_value
):
    hass.states.async_set(
        entity_id, "21" if entity_id == "number.target" else "on", attributes
    )
    defaults = _reference_entity_defaults(hass, [entity_id], "sensor")
    converted = _apply_sensor_conversion_defaults(
        hass, defaults, _sensor_conversion_choices([entity_id])[choice_key]
    )

    if expected_template is not None:
        assert converted[CONF_VALUE_TEMPLATE] == expected_template
    else:
        assert "float(none)" in converted[CONF_VALUE_TEMPLATE]
    assert converted[CONF_INITIAL_VALUE] == "0"
    assert float(
        Template(converted[CONF_VALUE_TEMPLATE], hass).async_render(parse_result=True)
    ) == pytest.approx(float(expected_value))


def test_sensor_reference_does_not_copy_gas_class_to_mass_concentration(hass):
    hass.states.async_set(
        "sensor.room_hcho",
        "12",
        {"device_class": "gas", "unit_of_measurement": "μg/m³"},
    )

    defaults = _reference_entity_defaults(hass, ["sensor.room_hcho"], "sensor")
    options = _yaml_value(defaults[CONF_DOMAIN_OPTIONS_JSON])

    assert options[CONF_UNIT_OF_MEASUREMENT] == "μg/m³"
    assert "class" not in options


@pytest.mark.parametrize(
    ("power", "attributes", "expected"),
    [
        ("off", {"brightness": 128}, 0.0),
        ("off", {}, 0.0),
        ("on", {"brightness": 128}, 50.2),
        ("on", {}, None),
        ("unavailable", {"brightness": 128}, None),
        ("unknown", {"brightness": 128}, None),
    ],
)
def test_light_percentage_follows_power(hass, power, attributes, expected):
    entity_id = "light.desk"
    hass.states.async_set(entity_id, power, attributes)
    converted = _apply_sensor_conversion_defaults(
        hass,
        _reference_entity_defaults(hass, [entity_id], "sensor"),
        _sensor_conversion_choices([entity_id])["light.desk:brightness"],
    )
    assert converted[CONF_INITIAL_VALUE] == "0"
    template = Template(converted[CONF_VALUE_TEMPLATE], hass)
    availability = Template(converted[CONF_AVAILABILITY_TEMPLATE], hass)
    assert template.async_render(parse_result=True) == expected
    assert availability.async_render(parse_result=True) is (expected is not None)
    # Reuse the saved helper while the light switches off and back on.
    for state, attrs, value in [
        ("on", {"brightness": 204}, 80.0),
        ("off", {"brightness": 204}, 0.0),
        ("off", {}, 0.0),
        ("on", {"brightness": 204}, 80.0),
    ]:
        hass.states.async_set(entity_id, state, attrs)
        assert template.async_render(parse_result=True) == value
        assert availability.async_render(parse_result=True) is True


def test_multiple_climate_sources_convert_one_common_measurement_to_average_sensor(
    hass,
):
    hass.states.async_set(
        "climate.first", "heat", {"current_temperature": 20, "temperature_unit": "°C"}
    )
    hass.states.async_set(
        "climate.second", "heat", {"current_temperature": 24, "temperature_unit": "°C"}
    )
    source_ids = ["climate.first", "climate.second"]
    defaults = _reference_entity_defaults(hass, source_ids, "sensor")
    choices = _sensor_conversion_choices(source_ids)
    converted = _apply_sensor_conversion_defaults(
        hass, defaults, choices["current_temperature"]
    )

    assert converted[CONF_INITIAL_VALUE] == "0"
    assert (
        "state_attr('climate.first', 'current_temperature')"
        in converted[CONF_VALUE_TEMPLATE]
    )
    assert (
        "state_attr('climate.second', 'current_temperature')"
        in converted[CONF_VALUE_TEMPLATE]
    )
    assert (
        Template(converted[CONF_VALUE_TEMPLATE], hass).async_render(parse_result=True)
        == 22
    )


def test_climate_and_temperature_sensor_convert_to_one_average_temperature_sensor(hass):
    """Climate attributes and sensor state share the temperature conversion."""
    hass.states.async_set(
        "climate.living_room",
        "heat",
        {"current_temperature": 68, "temperature_unit": "°F"},
    )
    hass.states.async_set(
        "sensor.hallway_temperature",
        "20",
        {"device_class": "temperature", "unit_of_measurement": "°C"},
    )
    source_ids = ["climate.living_room", "sensor.hallway_temperature"]
    defaults = _reference_entity_defaults(hass, source_ids, "sensor")
    choices = _sensor_conversion_choices(source_ids, hass)

    assert "temperature" in choices
    converted = _apply_sensor_conversion_defaults(
        hass, defaults, choices["temperature"]
    )

    assert converted[CONF_INITIAL_VALUE] == "0"
    assert "state_attr('climate.living_room', 'current_temperature')" in converted[
        CONF_VALUE_TEMPLATE
    ]
    assert "states('sensor.hallway_temperature')" in converted[CONF_VALUE_TEMPLATE]
    assert _yaml_value(converted[CONF_DOMAIN_OPTIONS_JSON]) == {
        "class": "temperature",
        "state_class": "measurement",
        "unit_of_measurement": "°F",
    }
    assert float(
        Template(converted[CONF_VALUE_TEMPLATE], hass).async_render(parse_result=True)
    ) == pytest.approx(68)


def test_humidifier_and_humidity_sensor_convert_to_one_average_sensor(hass):
    """Native humidity and sensor state are safely combined by device class."""
    hass.states.async_set(
        "humidifier.bedroom", "on", {"current_humidity": 40}
    )
    hass.states.async_set(
        "sensor.hallway_humidity",
        "50",
        {"device_class": "humidity", "unit_of_measurement": "%"},
    )
    source_ids = ["humidifier.bedroom", "sensor.hallway_humidity"]
    defaults = _reference_entity_defaults(hass, source_ids, "sensor")
    converted = _apply_sensor_conversion_defaults(
        hass, defaults, _sensor_conversion_choices(source_ids, hass)["humidity"]
    )

    assert converted[CONF_INITIAL_VALUE] == "0"
    assert "state_attr('humidifier.bedroom', 'current_humidity')" in converted[
        CONF_VALUE_TEMPLATE
    ]
    assert "states('sensor.hallway_humidity')" in converted[CONF_VALUE_TEMPLATE]
    assert _yaml_value(converted[CONF_DOMAIN_OPTIONS_JSON]) == {
        "class": "humidity",
        "state_class": "measurement",
        "unit_of_measurement": "%",
    }


def test_cross_domain_sensor_conversion_uses_native_fallback_unit(hass):
    """Missing optional native unit metadata must retain the catalog fallback."""
    hass.states.async_set("climate.living_room", "heat", {"current_temperature": 21})
    hass.states.async_set(
        "sensor.hallway_temperature",
        "22",
        {"device_class": "temperature", "unit_of_measurement": "°C"},
    )

    choice = _sensor_conversion_choices(
        ["climate.living_room", "sensor.hallway_temperature"], hass
    )["temperature"]

    assert choice[4] == "°C"
    assert choice[6] == ((1.0, 0.0), (1.0, 0.0))


@pytest.mark.parametrize(
    ("aggregation", "expected"),
    [
        ("average", 15),
        ("median", 20),
        ("minimum", 10),
        ("maximum", 1000),
        ("sum", 1030),
        ("first_available", 10),
    ],
)
def test_multi_sensor_conversion_supports_selectable_aggregation(
    hass, aggregation, expected
):
    source_ids = ["climate.first", "climate.second", "climate.outlier"]
    for entity_id, temperature in zip(source_ids, (10, 20, 1000), strict=True):
        hass.states.async_set(
            entity_id,
            "heat",
            {"current_temperature": temperature, "temperature_unit": "°C"},
        )
    choices = _sensor_conversion_choices(source_ids, hass)
    schema_defaults = _sensor_conversion_schema(choices)({})
    assert schema_defaults[CONF_SENSOR_AGGREGATION] == "average"

    defaults = _reference_entity_defaults(hass, source_ids, "sensor")
    converted = _apply_sensor_conversion_defaults(
        hass, defaults, choices["current_temperature"], aggregation
    )

    assert converted[CONF_INITIAL_VALUE] == "0"
    assert float(
        Template(converted[CONF_VALUE_TEMPLATE], hass).async_render(parse_result=True)
    ) == pytest.approx(expected)
    assert _sensor_aggregation_from_defaults(converted) == aggregation


def test_multi_sensor_conversion_allows_incompatible_measurements_as_unitless(hass):
    hass.states.async_set(
        "number.temperature",
        "20",
        {"device_class": "temperature", "unit_of_measurement": "°C"},
    )
    hass.states.async_set(
        "number.humidity",
        "50",
        {"device_class": "humidity", "unit_of_measurement": "%"},
    )

    # Number entities retain their source-native contracts, so unrelated
    # measurements are not offered as a shared sensor conversion.
    assert (
        _sensor_conversion_choices(["number.temperature", "number.humidity"], hass)
        == {}
    )

    hass.states.async_set(
        "sensor.temperature",
        "20",
        {"device_class": "temperature", "unit_of_measurement": "°C"},
    )
    hass.states.async_set(
        "sensor.humidity",
        "50",
        {"device_class": "humidity", "unit_of_measurement": "%"},
    )

    source_ids = ["sensor.temperature", "sensor.humidity"]
    choices = _sensor_conversion_choices(source_ids, hass)
    assert set(choices) == {"state"}
    converted = _apply_sensor_conversion_defaults(
        hass,
        _reference_entity_defaults(hass, source_ids, "sensor"),
        choices["state"],
    )

    assert converted[CONF_INITIAL_VALUE] == "0"
    assert _yaml_value(converted[CONF_DOMAIN_OPTIONS_JSON]) == {
        "state_class": "measurement"
    }


@pytest.mark.parametrize(
    ("units", "expected"),
    [
        (("µg/m³", "mg/m³"), ("μg/m³", (1.0, 1000.0))),
        (("µg/m³", "µg/m³"), ("μg/m³", (1.0, 1.0))),
        (("μg/m³", "ug/m3"), ("μg/m³", (1.0, 1.0))),
        (("ppm", "ppb"), ("ppm", (1.0, 0.001))),
        (("Bq/m³", "pCi/L"), ("Bq/m³", (1.0, 37.0))),
        (("µg/m³", "ppm"), None),
    ],
)
def test_sensor_unit_conversion_profile(units, expected):
    assert _sensor_unit_conversion_profile(units) == expected


def test_formaldehyde_unit_recommendation_requires_a_convertible_hcho_source(hass):
    source = "sensor.physical_hcho"
    target = "sensor.legacy_formaldehyde"
    hass.states.async_set(source, "0.05", {
        "device_class": "formaldehyde", "unit_of_measurement": "mg/m³",
    })
    hass.states.async_set(target, "0.05", {"unit_of_measurement": "m³"})
    defaults = {
        CONF_PLATFORM: "sensor", ATTR_ENTITY_ID: target,
        CONF_SOURCE_ENTITIES_TEXT: source,
    }
    choice = _formaldehyde_unit_upgrade_choice(hass, defaults)
    assert choice is not None
    assert choice[2] == "formaldehyde"
    assert choice[4] == "μg/m³"
    hass.states.async_set(source, "0.05", {
        "device_class": "formaldehyde", "unit_of_measurement": "m³",
    })
    assert _formaldehyde_unit_upgrade_choice(hass, defaults) is None


@pytest.mark.parametrize(
    (
        "device_class",
        "first_unit",
        "first_value",
        "second_unit",
        "second_value",
        "expected_unit",
        "expected",
    ),
    [
        ("pm25", "µg/m³", "10", "mg/m³", "0.02", "μg/m³", 15),
        ("pm10", "μg/m³", "30", "ug/m3", "10", "μg/m³", 20),
        ("carbon_dioxide", "ppm", "800", "ppb", "600000", "ppm", 700),
        ("carbon_monoxide", "ppb", "1000", "ppm", "3", "ppm", 2),
        ("volatile_organic_compounds", "ppb", "100", "mg/m³", "0.45", "mg/m³", 0.45),
        (None, "Bq/m³", "37", "pCi/L", "1", "Bq/m³", 37),
    ],
)
def test_multi_pollution_sensors_normalize_units_before_aggregation(
    hass,
    device_class,
    first_unit,
    first_value,
    second_unit,
    second_value,
    expected_unit,
    expected,
):
    source_ids = ["sensor.pollution_first", "sensor.pollution_second"]
    for entity_id, value, unit in (
        (source_ids[0], first_value, first_unit),
        (source_ids[1], second_value, second_unit),
    ):
        attributes = {"unit_of_measurement": unit}
        if device_class:
            attributes["device_class"] = device_class
        hass.states.async_set(entity_id, value, attributes)

    choices = _sensor_conversion_choices(source_ids, hass)
    converted = _apply_sensor_conversion_defaults(
        hass,
        _reference_entity_defaults(hass, source_ids, "sensor"),
        choices["state"],
    )

    assert converted[CONF_INITIAL_VALUE] == "0"
    assert Template(converted[CONF_VALUE_TEMPLATE], hass).async_render(
        parse_result=True
    ) == pytest.approx(expected)
    options = _yaml_value(converted[CONF_DOMAIN_OPTIONS_JSON])
    assert options[CONF_UNIT_OF_MEASUREMENT] == expected_unit
    assert options.get(CONF_CLASS) == device_class
    assert options["state_class"] == "measurement"


def test_scaled_multi_sensor_template_recovers_with_one_available_source(hass):
    source_ids = ["sensor.pm25_micrograms", "sensor.pm25_milligrams"]
    hass.states.async_set(
        source_ids[0],
        "25",
        {"device_class": "pm25", "unit_of_measurement": "μg/m³"},
    )
    hass.states.async_set(
        source_ids[1],
        "0.03",
        {"device_class": "pm25", "unit_of_measurement": "mg/m³"},
    )
    converted = _apply_sensor_conversion_defaults(
        hass,
        _reference_entity_defaults(hass, source_ids, "sensor"),
        _sensor_conversion_choices(source_ids, hass)["state"],
        "maximum",
    )
    value_template = Template(converted[CONF_VALUE_TEMPLATE], hass)
    availability_template = Template(converted[CONF_AVAILABILITY_TEMPLATE], hass)

    assert value_template.async_render(parse_result=True) == 30
    hass.states.async_set(
        source_ids[1],
        "unavailable",
        {"device_class": "pm25", "unit_of_measurement": "mg/m³"},
    )

    assert availability_template.async_render(parse_result=True) is True
    assert value_template.async_render(parse_result=True) == 25


@pytest.mark.parametrize(
    (
        "device_class",
        "first_unit",
        "first_value",
        "second_unit",
        "second_value",
        "expected",
    ),
    [
        ("temperature", "°C", "20", "°F", "68", 20),
        ("power", "W", "1000", "kW", "2", 1500),
        ("distance", "m", "1000", "km", "2", 1500),
    ],
)
def test_multi_sensor_conversion_uses_home_assistant_unit_converters(
    hass,
    device_class,
    first_unit,
    first_value,
    second_unit,
    second_value,
    expected,
):
    """Standard unit families keep their class and normalize to the first unit."""
    source_ids = ["sensor.first", "sensor.second"]
    for entity_id, value, unit in (
        (source_ids[0], first_value, first_unit),
        (source_ids[1], second_value, second_unit),
    ):
        hass.states.async_set(
            entity_id,
            value,
            {"device_class": device_class, "unit_of_measurement": unit},
        )

    choices = _sensor_conversion_choices(source_ids, hass)
    converted = _apply_sensor_conversion_defaults(
        hass,
        _reference_entity_defaults(hass, source_ids, "sensor"),
        choices["state"],
    )

    assert converted[CONF_INITIAL_VALUE] == "0"
    assert Template(converted[CONF_VALUE_TEMPLATE], hass).async_render(
        parse_result=True
    ) == pytest.approx(expected)
    options = _yaml_value(converted[CONF_DOMAIN_OPTIONS_JSON])
    assert options[CONF_CLASS] == device_class
    assert options[CONF_UNIT_OF_MEASUREMENT] == first_unit


def test_air_quality_source_offers_pollutant_sensor_classes(hass):
    hass.states.async_set(
        "air_quality.home",
        "good",
        {
            "particulate_matter_2_5": 12.5,
            "particulate_matter_10": 28,
            "carbon_dioxide": 720,
            "carbon_monoxide": 0.8,
            "unit_of_measurement": "µg/m³",
        },
    )

    choices = _sensor_conversion_choices(["air_quality.home"], hass)
    expected_classes = {
        "particulate_matter_2_5": "pm25",
        "particulate_matter_10": "pm10",
        "carbon_dioxide": None,
        "carbon_monoxide": "carbon_monoxide",
    }
    for attribute, device_class in expected_classes.items():
        key = f"air_quality.home:{attribute}"
        converted = _apply_sensor_conversion_defaults(
            hass,
            _reference_entity_defaults(hass, ["air_quality.home"], "sensor"),
            choices[key],
        )
        assert _yaml_value(converted[CONF_DOMAIN_OPTIONS_JSON]).get(CONF_CLASS) == (
            device_class
        )
        assert Template(converted[CONF_VALUE_TEMPLATE], hass).async_render(
            parse_result=True
        ) == pytest.approx(hass.states.get("air_quality.home").attributes[attribute])


def test_air_quality_helpers_only_copy_valid_matter_quality_levels(hass):
    """A legacy PM2.5 state must not become Matter's quality enum."""
    hass.states.async_set("air_quality.legacy", "12.5")
    hass.states.async_set(
        "air_quality.matter",
        "25",
        {"air_quality": "very poor"},
    )

    templates = _native_reference_templates(
        "air_quality",
        ["air_quality.legacy", "air_quality.matter"],
        [
            hass.states.get("air_quality.legacy"),
            hass.states.get("air_quality.matter"),
        ],
    )

    assert Template(templates["air_quality"], hass).async_render(
        parse_result=True
    ) == "very_poor"


@pytest.mark.parametrize("multiple", [False, True])
def test_air_quality_helper_tracks_live_attributes_and_availability(hass, multiple):
    source = "air_quality.dynamic"
    hass.states.async_set(source, "12.5")
    ids = [source]
    if multiple:
        hass.states.async_set("air_quality.backup", "fair")
        ids.append("air_quality.backup")
    template = Template(_native_reference_templates(
        "air_quality", ids, [hass.states.get(entity_id) for entity_id in ids]
    )["air_quality"], hass)
    fallback = "fair" if multiple else "unknown"
    assert template.async_render() == fallback
    hass.states.async_set(source, "12.5", {"air_quality": " Very Poor "})
    assert template.async_render() == "very_poor"
    hass.states.async_set(source, "unavailable", {"air_quality": "good"})
    assert template.async_render() == fallback
    hass.states.async_set(source, "poor")
    assert template.async_render() == "poor"


def test_scaled_sensor_conversion_keeps_missing_attribute_unknown(hass):
    hass.states.async_set("light.source", "on", {})
    defaults = _reference_entity_defaults(hass, ["light.source"], "sensor")
    converted = _apply_sensor_conversion_defaults(
        hass,
        defaults,
        _sensor_conversion_choices(["light.source"], hass)["light.source:brightness"],
    )

    assert converted[CONF_INITIAL_VALUE] == "0"
    assert (
        Template(converted[CONF_VALUE_TEMPLATE], hass).async_render(parse_result=True)
        is None
    )


def test_multiple_boolean_sources_can_be_converted_to_binary_sensor(hass):
    hass.states.async_set("switch.first", "on")
    hass.states.async_set("light.second", "off")

    defaults = _reference_entity_defaults(
        hass, ["switch.first", "light.second"], "binary_sensor"
    )

    assert defaults[CONF_PLATFORM] == "binary_sensor"
    assert "first | lower" in defaults[CONF_VALUE_TEMPLATE]
    assert "second | lower" in defaults[CONF_VALUE_TEMPLATE]


def test_three_espresense_distance_sources_infer_device_tracker(hass):
    source_ids = [
        "sensor.espresense_kitchen_distance",
        "sensor.espresense_hall_distance",
        "sensor.espresense_bedroom_distance",
    ]
    for index, entity_id in enumerate(source_ids, start=1):
        hass.states.async_set(
            entity_id,
            str(index),
            {"device_class": "distance", "unit_of_measurement": "m"},
        )

    defaults = _reference_entity_defaults(hass, source_ids)

    assert defaults[CONF_PLATFORM] == "device_tracker"
    assert defaults[CONF_INITIAL_VALUE] == "not_home"
    assert defaults[CONF_VALUE_TEMPLATE] == ""
    assert _yaml_value(defaults[CONF_DOMAIN_OPTIONS_JSON])["location_helper"] == {
        "distance_threshold_meters": 300,
        "priority_window_seconds": 1800,
    }


def test_cross_domain_command_helper_is_limited_to_supported_power_commands(hass):
    hass.states.async_set("switch.source", "off")
    state = hass.states.get("switch.source")
    assert state is not None

    assert set(_source_command_actions("fan", ["switch.source"], [state])) == {
        "turn_off",
        "turn_on",
    }


def test_fan_power_actions_do_not_depend_on_delayed_xiaomi_feature_bits(hass):
    """Keep generated power control when a Xiaomi fan reports features late."""
    source = "fan.xiaomi_ha1_c6e5_air_purifier"
    hass.states.async_set(
        source,
        "on",
        {
            "percentage": 33,
            "preset_modes": ["auto", "sleep", "favorite"],
            # Xiaomi Home can briefly expose its native attributes before the
            # complete supported_features mask reaches Home Assistant.
            "supported_features": int(FanEntityFeature.SET_SPEED),
        },
    )
    state = hass.states.get(source)
    assert state is not None

    actions = _source_command_actions("fan", [source], [state])

    assert actions["turn_off"] == [
        {"action": "fan.turn_off", "target": {ATTR_ENTITY_ID: source}, "data": "{{ command_data }}"}
    ]
    power_action = actions["turn_on"][-1]["choose"][0]["sequence"][0]
    assert power_action["action"] == "fan.turn_on"
    assert power_action["target"] == {ATTR_ENTITY_ID: source}


def test_edit_type_schema_preserves_an_existing_nonconversion_domain(hass):
    hass.states.async_set("switch.source", "off")

    type_schema = _entity_type_schema(
        "switch.source",
        "switch",
        "sensor",
    )
    assert type_schema({})[CONF_TARGET_ENTITY_TYPE] == "sensor"
    defaults = _reference_entity_defaults(
        hass,
        ["switch.source"],
        "sensor",
        ("sensor",),
    )

    assert defaults[CONF_PLATFORM] == "sensor"
    assert defaults[CONF_VALUE_TEMPLATE] == "{{ source }}"


def test_add_source_refresh_preserves_selected_compatible_target_type(hass):
    hass.states.async_set("switch.old_power", "off")
    hass.states.async_set("switch.new_power", "on")
    original = _reference_entity_defaults(
        hass,
        ["switch.old_power"],
        "fan",
    )
    submitted = {
        **original,
        CONF_SOURCE_ENTITIES_TEXT: "switch.new_power",
    }

    refreshed, reference = _refresh_add_reference_defaults(
        hass,
        submitted,
        original,
    )

    assert refreshed[CONF_PLATFORM] == "fan"
    assert reference[CONF_PLATFORM] == "fan"
    assert refreshed[CONF_VALUE_TEMPLATE] == "{{ new_power }}"
    assert "switch.new_power" in refreshed[CONF_TEMPLATE_SOURCES_JSON]
    assert "switch.new_power" in refreshed[CONF_COMMAND_ACTIONS_JSON]
    assert "switch.old_power" not in refreshed[CONF_COMMAND_ACTIONS_JSON]


def test_add_form_target_type_change_refreshes_single_source_helpers(hass):
    hass.states.async_set("switch.power", "on")
    original = _reference_entity_defaults(hass, ["switch.power"], "fan")
    submitted = {**original, CONF_PLATFORM: "light"}

    refreshed, reference = _refresh_add_reference_defaults(
        hass,
        submitted,
        original,
    )

    assert refreshed[CONF_PLATFORM] == "light"
    assert reference[CONF_PLATFORM] == "light"
    assert set(refreshed[CONF_NATIVE_VALUE_TEMPLATES]) == set(
        DOMAIN_NATIVE_TEMPLATE_PROPERTIES["light"]
    )
    assert "switch.turn_on" in refreshed[CONF_COMMAND_ACTIONS_JSON]


@pytest.mark.parametrize(
    ("source_platform", "target_platform"),
    [
        ("fan", "switch"),
        ("fan", "light"),
        ("humidifier", "switch"),
        ("humidifier", "fan"),
        ("input_boolean", "switch"),
        ("input_boolean", "fan"),
        ("input_boolean", "light"),
        ("light", "switch"),
        ("light", "fan"),
        ("switch", "fan"),
        ("switch", "light"),
    ],
)
def test_all_supported_cross_domain_power_helpers_are_valid(
    hass,
    source_platform,
    target_platform,
):
    source_entity_id = f"{source_platform}.power_source"
    hass.states.async_set(source_entity_id, "on")

    defaults = _reference_entity_defaults(
        hass,
        [source_entity_id],
        target_platform,
    )
    form_values = _entity_schema(defaults)({})
    _, entity = _build_entity_config(form_values)

    assert entity[CONF_PLATFORM] == target_platform
    for template_value in entity.get(CONF_NATIVE_TEMPLATES, {}).values():
        Template(template_value, hass).ensure_valid()
    command_actions = entity[CONF_COMMAND_ACTIONS]
    assert set(command_actions) == {"turn_off", "turn_on"}
    for command, actions in command_actions.items():
        assert actions == [
            {
                "action": f"{source_platform}.{command}",
                "target": {ATTR_ENTITY_ID: source_entity_id},
            }
        ]


@pytest.mark.parametrize("platform", sorted(VIRTUAL_ENTITY_COMMANDS))
def test_source_command_helpers_cover_every_proxiable_domain_command(hass, platform):
    """Every advertised service command gets a source propagation helper."""
    entity_id = f"{platform}.source"
    attributes = {"supported_features": (1 << 31) - 1}
    for (
        domain,
        _command,
    ), capability_names in _SOURCE_COMMAND_CAPABILITY_ATTRIBUTES.items():
        if domain == platform:
            attributes.update({name: ["supported"] for name in capability_names})
    hass.states.async_set(entity_id, "on", attributes)
    state = hass.states.get(entity_id)
    assert state is not None

    actions = _source_command_actions(platform, [entity_id], [state])
    expected_commands = {
        command
        for command in VIRTUAL_ENTITY_COMMANDS[platform]
        if (platform, command) not in VIRTUAL_ENTITY_NON_SERVICE_COMMANDS
    }
    assert set(actions) == expected_commands
    for command, sequence in actions.items():
        service = VIRTUAL_ENTITY_PROXY_SERVICE_OVERRIDES.get(
            (platform, command),
            command,
        )
        first = sequence[0]
        if (platform, command) in SOURCE_MODE_COMMANDS:
            first = first["choose"][0]["sequence"][0]
        assert first["action"] == f"{platform}.{service}"


def test_alarmo_source_helpers_omit_unadvertised_custom_bypass(hass):
    """Do not generate an Alarmo action Core will reject by feature bit."""
    entity_id = "alarm_control_panel.alarmo"
    hass.states.async_set(
        entity_id,
        "disarmed",
        {"supported_features": int(AlarmControlPanelEntityFeature.ARM_AWAY)},
    )
    state = hass.states.get(entity_id)
    assert state is not None

    actions = _source_command_actions("alarm_control_panel", [entity_id], [state])

    assert set(actions) == {"alarm_arm_away", "alarm_disarm"}
    assert "alarm_arm_custom_bypass" not in actions


@pytest.mark.parametrize("platform", sorted(VIRTUAL_ENTITY_COMMANDS))
def test_source_command_helper_data_templates_render_to_mappings(hass, platform):
    """Every generated source helper produces valid service data on current Core."""
    entity_id = f"{platform}.source"
    attributes = {"supported_features": (1 << 31) - 1}
    for (
        domain,
        _command,
    ), capability_names in _SOURCE_COMMAND_CAPABILITY_ATTRIBUTES.items():
        if domain == platform:
            attributes.update({name: ["supported"] for name in capability_names})
    hass.states.async_set(entity_id, "on", attributes)
    state = hass.states.get(entity_id)
    assert state is not None

    actions = _source_command_actions(platform, [entity_id], [state])
    command_data = {"percentage": 50, "value": 10, "hvac_mode": "cool"}
    for sequence in actions.values():
        for action in sequence:
            data = action.get("data")
            if data is None:
                continue
            if isinstance(data, str):
                data = Template(data, hass).async_render(
                    variables={"command_data": command_data},
                    parse_result=True,
                )
            assert isinstance(data, dict)


def test_native_value_template_sections_match_domain_properties():
    common_template_only_domains = {
        "infrared",
        "radio_frequency",
        "scene",
        "tag",
        "wake_word",
    }
    assert set(DOMAIN_NATIVE_TEMPLATE_PROPERTIES).isdisjoint(
        common_template_only_domains
    )
    assert set(DOMAIN_NATIVE_TEMPLATE_PROPERTIES) | common_template_only_domains == set(
        VIRTUAL_ENTITY_DOMAINS
    )

    for platform, expected_properties in sorted(
        DOMAIN_NATIVE_TEMPLATE_PROPERTIES.items()
    ):
        schema = _entity_schema({CONF_PLATFORM: platform})
        validators = {
            marker.schema: validator for marker, validator in schema.schema.items()
        }
        native_section = validators[CONF_NATIVE_VALUE_TEMPLATES]
        template_validators = {
            marker.schema: validator
            for marker, validator in native_section.schema.schema.items()
        }

        assert set(template_validators) == set(expected_properties), platform
        assert CONF_NATIVE_TEMPLATES_JSON not in validators, platform
        for validator in template_validators.values():
            assert isinstance(validator, selector.TemplateSelector), platform


def test_sensor_details_offer_template_backed_native_properties_and_icon():
    schema = _entity_schema({CONF_PLATFORM: "sensor"})
    outer = {marker.schema: validator for marker, validator in schema.schema.items()}
    assert outer[CONF_NATIVE_VALUE_TEMPLATES].options["collapsed"] is False
    native = _section_validators(schema, CONF_NATIVE_VALUE_TEMPLATES)

    assert isinstance(native["device_class"], selector.TemplateSelector)
    assert isinstance(native["state_class"], selector.TemplateSelector)
    assert isinstance(native["native_unit_of_measurement"], selector.TemplateSelector)

    _device_name, entity = _build_entity_config(
        _entity_input(
            {
                CONF_ICON: "mdi:cash",
                CONF_NATIVE_VALUE_TEMPLATES: {
                    "device_class": "{{ 'monetary' }}",
                    "state_class": "{{ 'total_increasing' }}",
                    "native_unit_of_measurement": "{{ 'KRW' }}",
                },
            }
        )
    )

    assert entity[CONF_ICON] == "mdi:cash"
    assert entity[CONF_NATIVE_TEMPLATES] == {
        "device_class": "{{ 'monetary' }}",
        "state_class": "{{ 'total_increasing' }}",
        "native_unit_of_measurement": "{{ 'KRW' }}",
    }


def test_binary_sensor_display_type_is_editable_and_imported_from_source(hass):
    """Binary-sensor device class drives HA's rendered on/off presentation."""
    source = "binary_sensor.front_door"
    hass.states.async_set(source, "off", {"device_class": "door"})

    defaults = _reference_entity_defaults(hass, [source])
    template = defaults[CONF_NATIVE_VALUE_TEMPLATES]["device_class"]

    assert defaults[CONF_PLATFORM] == "binary_sensor"
    assert Template(template, hass).async_render(parse_result=True) == "door"

    schema = _entity_schema(defaults)
    native = _section_validators(schema, CONF_NATIVE_VALUE_TEMPLATES)
    assert isinstance(native["device_class"], selector.TemplateSelector)

    hass.states.async_set(source, "off", {"device_class": "window"})
    assert Template(template, hass).async_render(parse_result=True) == "window"


def test_binary_sensor_display_type_helper_obeys_source_update_policy(hass):
    """Automatic refresh replaces only an untouched display-type helper."""
    old_source = "binary_sensor.old_door"
    new_source = "binary_sensor.new_window"
    hass.states.async_set(old_source, "off", {"device_class": "door"})
    hass.states.async_set(new_source, "off", {"device_class": "window"})

    generated = _reference_entity_defaults(hass, [old_source])
    replacement = _reference_entity_defaults(hass, [new_source])
    refreshed = _reference_edit_defaults(
        generated,
        replacement,
        _auto_helper_profile(generated),
    )

    assert Template(
        refreshed[CONF_NATIVE_VALUE_TEMPLATES]["device_class"], hass
    ).async_render(parse_result=True) == "window"

    customized = {
        **generated,
        CONF_NATIVE_VALUE_TEMPLATES: {
            **generated[CONF_NATIVE_VALUE_TEMPLATES],
            "device_class": "{{ 'moisture' }}",
        },
    }
    preserved = _reference_edit_defaults(
        customized,
        replacement,
        _auto_helper_profile(generated),
    )
    assert preserved[CONF_NATIVE_VALUE_TEMPLATES]["device_class"] == "{{ 'moisture' }}"


def test_light_form_persists_matter_device_type():
    schema = _entity_schema({CONF_PLATFORM: "light"})
    outer = {marker.schema: validator for marker, validator in schema.schema.items()}
    assert outer[CONF_DOMAIN_SETTINGS].options["collapsed"] is False
    domain = _section_validators(schema, CONF_DOMAIN_SETTINGS)
    assert domain[CONF_MATTER_LIGHT_TYPE].config["options"] == [
        "on_off",
        "dimmable",
        "color_temperature",
        "extended_color",
    ]

    _device_name, entity = _build_entity_config(
        _entity_input(
            {
                CONF_PLATFORM: "light",
                CONF_INITIAL_VALUE: "on",
                CONF_MATTER_LIGHT_TYPE: "extended_color",
                CONF_NATIVE_VALUE_TEMPLATES: {},
            }
        )
    )
    assert entity[CONF_MATTER_LIGHT_TYPE] == "extended_color"


def test_light_command_policies_round_trip_without_raw_json_duplicates():
    policies = {
        "light_state_mode": "bounded_optimistic", "light_optimistic_window": 0.5,
        "light_dispatch_timeout": 3, "light_feedback_timeout": 8,
        "light_command_timeout": 20,
    }
    _, entity = _build_entity_config(_entity_input({
        CONF_PLATFORM: "light", CONF_DOMAIN_SETTINGS: policies,
        CONF_ATTRIBUTES_JSON: '{"vendor_option": "preserved"}',
        CONF_NATIVE_VALUE_TEMPLATES: {"is_on": "{{ false }}"},
    }))
    defaults = _entity_form_defaults("Lights", entity)
    for key, value in policies.items():
        assert defaults[key] == value
        assert key in _section_validators(_entity_schema(defaults), CONF_DOMAIN_SETTINGS)
        assert key not in defaults[CONF_DOMAIN_OPTIONS_JSON]
    _, reopened = _build_entity_config(defaults)
    assert reopened[CONF_ATTRIBUTES]["vendor_option"] == "preserved"
    assert reopened[CONF_NATIVE_TEMPLATES]["is_on"] == "{{ false }}"
    assert all(reopened[key] == value for key, value in policies.items())


@pytest.mark.parametrize("key,value", [
    ("light_state_mode", "forever"), ("light_optimistic_window", 6),
    ("light_dispatch_timeout", True), ("light_feedback_timeout", float("nan")),
    ("light_command_timeout", float("inf")),
])
def test_invalid_light_command_policies_are_rejected_and_legacy_values_repair(key, value):
    with pytest.raises(InvalidDomainOptions):
        _build_entity_config(_entity_input({CONF_PLATFORM: "light", key: value}))
    defaults = _entity_form_defaults("Lights", {
        CONF_PLATFORM: "light", CONF_NAME: "Legacy", key: value,
    })
    assert defaults[key] == ("observed" if key == "light_state_mode" else {
        "light_optimistic_window": 1, "light_dispatch_timeout": 10,
        "light_feedback_timeout": 10, "light_command_timeout": 30,
    }[key])


def test_air_quality_form_offers_and_persists_direct_matter_level():
    schema = _matter_air_quality_schema()
    selector_config = next(iter(schema.schema.values())).config
    assert selector_config["options"] == [
        "source",
        "unknown",
        "good",
        "fair",
        "moderate",
        "poor",
        "very_poor",
        "extremely_poor",
    ]

    _device_name, entity = _build_entity_config(
        _entity_input(
            {
                CONF_PLATFORM: "air_quality",
                CONF_MATTER_AIR_QUALITY: "good",
                CONF_NATIVE_VALUE_TEMPLATES: {"air_quality": "{{ 'poor' }}"},
            }
        )
    )
    assert entity[CONF_NATIVE_TEMPLATES]["air_quality"] == "{{ 'good' }}"
    assert CONF_MATTER_AIR_QUALITY not in entity

    _device_name, source_entity = _build_entity_config(
        _entity_input(
            {
                CONF_PLATFORM: "air_quality",
                CONF_MATTER_AIR_QUALITY: "source",
                CONF_NATIVE_VALUE_TEMPLATES: {"air_quality": "{{ states('sensor.aqi') }}"},
            }
        )
    )
    assert source_entity[CONF_NATIVE_TEMPLATES]["air_quality"] == (
        "{{ states('sensor.aqi') }}"
    )


@pytest.mark.parametrize("template, expected", [
    ("{{ 'good' }}", "good"),
    ('{{ "poor" }}', "poor"),
    ("{{ good }}", "source"),
    ("{{ 'good\" }}", "source"),
    ("{{ states('sensor.quality') }}", "source"),
])
def test_air_quality_editor_only_infers_quoted_literals(template, expected):
    defaults = _entity_form_defaults("Air", {
        CONF_PLATFORM: "air_quality",
        CONF_NAME: "Quality",
        CONF_NATIVE_TEMPLATES: {"air_quality": template},
    })
    assert CONF_MATTER_AIR_QUALITY not in defaults
    assert _needs_domain_specific_form(defaults)
    assert _matter_air_quality_default(defaults) == expected


def _native_helper_sample(platform: str, property_name: str, index: int):
    if property_name in NATIVE_TEMPLATE_DATETIME_PROPERTIES:
        return f"2026-08-{10 + index:02d}T12:00:00+00:00"
    if property_name == "native_value":
        if platform == "number":
            return 10 + index
        if platform == "date":
            return f"2026-08-{10 + index:02d}"
        if platform == "datetime":
            return f"2026-08-{10 + index:02d}T12:00:00+00:00"
        if platform == "time":
            return f"{10 + index:02d}:00:00"
        return f"value-{index}"
    if property_name in NATIVE_TEMPLATE_BOOLEAN_PROPERTIES:
        return index == 0
    if property_name in NATIVE_TEMPLATE_BITMASK_PROPERTIES:
        return 1 << index
    if property_name == "gps":
        return [37.5 + index, 127.0 + index]
    if property_name in {"hs_color", "xy_color"}:
        return [10 + index, 20 + index]
    if property_name == "rgb_color":
        return [10 + index, 20 + index, 30 + index]
    if property_name == "rgbw_color":
        return [10 + index, 20 + index, 30 + index, 40 + index]
    if property_name == "rgbww_color":
        return [10 + index, 20 + index, 30 + index, 40 + index, 50 + index]
    if property_name == "todo_items":
        return [{"summary": f"item-{index}"}]
    if property_name in NATIVE_TEMPLATE_LIST_PROPERTIES:
        return [f"{property_name}-{index}"]
    if property_name in NATIVE_TEMPLATE_MAPPING_PROPERTIES:
        return {f"key_{index}": f"value-{index}"}
    if (
        property_name in NATIVE_TEMPLATE_NUMERIC_PROPERTIES
        or property_name in NATIVE_TEMPLATE_MINIMUM_PROPERTIES
        or property_name in NATIVE_TEMPLATE_MAXIMUM_PROPERTIES
    ):
        return 10 + index
    return f"value-{index}"


def test_all_native_jinja_fields_have_renderable_source_helpers(hass):
    for platform, properties in DOMAIN_NATIVE_TEMPLATE_PROPERTIES.items():
        source = f"{platform}.helper_source"
        hass.states.async_set(
            source,
            "active",
            {property_name: property_name for property_name in properties},
        )
        defaults = _reference_entity_defaults(hass, [source])

        if platform == "device_tracker":
            assert CONF_NATIVE_VALUE_TEMPLATES not in defaults, platform
        else:
            assert set(defaults[CONF_NATIVE_VALUE_TEMPLATES]) == set(properties), (
                platform
            )
            for property_name in properties:
                expected = _native_source_template(
                    source,
                    hass.states.get(source),
                    property_name,
                )
                if (platform, property_name) == ("climate", "temperature_unit"):
                    # Source climate attributes are in HA's display unit.
                    expected = f"{{{{ {str(hass.config.units.temperature_unit)!r} }}}}"
                assert (
                    defaults[CONF_NATIVE_VALUE_TEMPLATES][property_name] == expected
                ), f"{platform}.{property_name}"

        sources = [f"{platform}.helper_first", f"{platform}.helper_second"]
        for index, entity_id in enumerate(sources):
            hass.states.async_set(
                entity_id,
                "active",
                {
                    property_name: _native_helper_sample(platform, property_name, index)
                    for property_name in properties
                },
            )
        templates = _native_reference_templates(
            platform,
            sources,
            [hass.states.get(entity_id) for entity_id in sources],
        )
        assert set(templates) == set(properties), platform
        for property_name, template in templates.items():
            rendered = Template(template, hass).async_render(parse_result=True)
            if platform == "air_quality" and property_name == "unit_of_measurement":
                # The categorical overall state must never inherit a numeric unit.
                assert rendered is None
                continue
            assert rendered is not None, f"{platform}.{property_name}: {template}"

        missing_source = f"{platform}.minimal_source"
        hass.states.async_set(missing_source, "active")
        missing_templates = _native_reference_templates(
            platform,
            [missing_source],
            [hass.states.get(missing_source)],
        )
        assert set(missing_templates) == set(properties), platform
        assert all(missing_templates.values()), platform
        for property_name, template in missing_templates.items():
            Template(template, hass).async_render(parse_result=True)

        missing_sources = [
            f"{platform}.minimal_first",
            f"{platform}.minimal_second",
        ]
        for entity_id in missing_sources:
            hass.states.async_set(entity_id, "active")
        missing_merged_templates = _native_reference_templates(
            platform,
            missing_sources,
            [hass.states.get(entity_id) for entity_id in missing_sources],
        )
        assert set(missing_merged_templates) == set(properties), platform
        for property_name, template in missing_merged_templates.items():
            Template(template, hass).async_render(parse_result=True)

        null_source = f"{platform}.null_source"
        hass.states.async_set(
            null_source,
            "active",
            {property_name: None for property_name in properties},
        )
        null_templates = _native_reference_templates(
            platform,
            [null_source],
            [hass.states.get(null_source)],
        )
        for property_name, template in null_templates.items():
            rendered = Template(template, hass).async_render(parse_result=True)
            fallback = _native_source_helper_default(platform, property_name)
            if fallback is not None:
                assert rendered == _plain_options(fallback), (
                    f"{platform}.{property_name}: {template}"
                )

        for property_name in properties:
            alias = NATIVE_TEMPLATE_ATTRIBUTE_ALIASES.get(property_name)
            if not alias or alias == property_name:
                continue
            alias_sources = [
                f"{platform}.alias_first_{property_name}",
                f"{platform}.alias_second_{property_name}",
            ]
            for index, entity_id in enumerate(alias_sources):
                hass.states.async_set(
                    entity_id,
                    "active",
                    {alias: _native_helper_sample(platform, property_name, index)},
                )
            alias_template = _native_reference_templates(
                platform,
                alias_sources,
                [hass.states.get(entity_id) for entity_id in alias_sources],
            )[property_name]
            Template(alias_template, hass).async_render(parse_result=True)


@pytest.mark.parametrize(
    ("platform", "property_name", "features", "expected"),
    [
        ("lock", "support_open", 1, True),
        ("siren", "support_volume", 8, True),
        ("siren", "support_duration", 8, False),
        ("update", "support_backup", 8, True),
    ],
)
def test_capability_helpers_derive_values_from_supported_features(
    hass,
    platform,
    property_name,
    features,
    expected,
):
    entity_id = f"{platform}.source"
    hass.states.async_set(entity_id, "active", {"supported_features": features})

    template = _native_source_template(
        entity_id,
        hass.states.get(entity_id),
        property_name,
    )

    assert Template(template, hass).async_render(parse_result=True) is expected


def test_missing_climate_mode_attribute_remains_dynamic(hass):
    entity_id = "climate.source"
    hass.states.async_set(entity_id, "cool", {"hvac_modes": ["off", "cool"]})
    template = _native_source_template(
        entity_id,
        hass.states.get(entity_id),
        "fan_mode",
    )

    assert Template(template, hass).async_render(parse_result=True) is None

    hass.states.async_set(
        entity_id,
        "cool",
        {"hvac_modes": ["off", "cool"], "fan_mode": "auto"},
    )
    assert Template(template, hass).async_render(parse_result=True) == "auto"


def test_reference_weather_uses_standard_native_attribute_aliases(hass):
    entity_id = "weather.home"
    hass.states.async_set(
        entity_id,
        "partlycloudy",
        {
            "temperature": 23,
            "apparent_temperature": 24,
            "dew_point": 12,
            "temperature_unit": "°C",
            "pressure": 1012,
            "pressure_unit": "hPa",
            "visibility": 10,
            "visibility_unit": "km",
            "wind_speed": 5,
            "wind_speed_unit": "km/h",
            "wind_gust_speed": 8,
            "wind_bearing": 180,
        },
    )

    templates = _reference_entity_defaults(hass, [entity_id])[
        CONF_NATIVE_VALUE_TEMPLATES
    ]

    assert (
        Template(templates["native_temperature"], hass).async_render(parse_result=True)
        == 23
    )
    assert (
        Template(templates["native_temperature_unit"], hass).async_render(
            parse_result=True
        )
        == "°C"
    )
    assert (
        Template(templates["native_pressure"], hass).async_render(parse_result=True)
        == 1012
    )
    assert (
        Template(templates["native_wind_speed"], hass).async_render(parse_result=True)
        == 5
    )


def test_reference_water_heater_maps_standard_away_mode_attribute(hass):
    entity_id = "water_heater.home"
    hass.states.async_set(
        entity_id,
        "eco",
        {
            "away_mode": "on",
            "operation_list": ["off", "eco"],
            "temperature": 45,
        },
    )

    template = _reference_entity_defaults(hass, [entity_id])[
        CONF_NATIVE_VALUE_TEMPLATES
    ]["is_away_mode_on"]

    assert Template(template, hass).async_render(parse_result=True) == "on"


def test_reference_fan_derives_speed_count_from_percentage_step(hass):
    entity_id = "fan.home"
    hass.states.async_set(
        entity_id,
        "on",
        {"percentage": 50, "percentage_step": 25},
    )

    defaults = _reference_entity_defaults(hass, [entity_id])
    template = defaults[CONF_NATIVE_VALUE_TEMPLATES]["speed_count"]

    assert Template(template, hass).async_render(parse_result=True) == 4
    assert "source_available" in _yaml_value(defaults[CONF_ATTRIBUTE_TEMPLATES_JSON])


def test_multiple_fan_speed_count_helpers_remain_valid_jinja(hass):
    hass.states.async_set("fan.first", "on", {"percentage_step": 25})
    hass.states.async_set("fan.second", "on", {"percentage_step": 20})

    defaults = _reference_entity_defaults(hass, ["fan.first", "fan.second"])
    template = defaults[CONF_NATIVE_VALUE_TEMPLATES]["speed_count"]

    assert Template(template, hass).async_render(parse_result=True) == 4.5
    assert "source_available" in _yaml_value(defaults[CONF_ATTRIBUTE_TEMPLATES_JSON])


def test_reference_calendar_builds_event_from_standard_source_attributes(hass):
    entity_id = "calendar.home"
    hass.states.async_set(
        entity_id,
        "on",
        {
            "message": "Dentist",
            "start_time": "2026-08-14 10:00:00",
            "end_time": "2026-08-14 11:00:00",
            "all_day": False,
            "location": "Clinic",
            "description": "Bring documents",
        },
    )

    defaults = _reference_entity_defaults(hass, [entity_id])
    template = defaults[CONF_NATIVE_VALUE_TEMPLATES]["event"]
    event = Template(template, hass).async_render(parse_result=True)

    assert event == {
        "summary": "Dentist",
        "start": "2026-08-14 10:00:00",
        "end": "2026-08-14 11:00:00",
        "all_day": False,
        "location": "Clinic",
        "description": "Bring documents",
    }
    assert "source_available" in _yaml_value(defaults[CONF_ATTRIBUTE_TEMPLATES_JSON])


def test_reference_event_copies_event_attributes_mapping(hass):
    entity_id = "event.button"
    hass.states.async_set(
        entity_id,
        "pressed",
        {"event_type": "pressed", "button": 1},
    )

    defaults = _reference_entity_defaults(hass, [entity_id])
    template = defaults[CONF_NATIVE_VALUE_TEMPLATES]["event_attributes"]
    attributes = Template(template, hass).async_render(parse_result=True)

    assert attributes["event_type"] == "pressed"
    assert attributes["button"] == 1
    assert "source_available" in _yaml_value(defaults[CONF_ATTRIBUTE_TEMPLATES_JSON])


def test_reference_calendar_keeps_non_event_vendor_attributes(hass):
    hass.states.async_set(
        "calendar.work",
        "on",
        {"message": "Meeting", "vendor_color": "blue"},
    )

    defaults = _reference_entity_defaults(hass, ["calendar.work"])

    assert _yaml_value(defaults[CONF_ATTRIBUTE_TEMPLATES_JSON]) == {
        "vendor_color": "{{ state_attr('calendar.work', 'vendor_color') }}",
    }


def test_reference_image_uses_source_state_for_last_updated(hass):
    entity_id = "image.camera_snapshot"
    timestamp = "2026-08-14T10:15:00+00:00"
    hass.states.async_set(entity_id, timestamp, {"content_type": "image/jpeg"})

    template = _reference_entity_defaults(hass, [entity_id])[
        CONF_NATIVE_VALUE_TEMPLATES
    ]["image_last_updated"]

    assert Template(template, hass).async_render(parse_result=True) == timestamp

    hass.states.async_set(entity_id, "unavailable", {"content_type": "image/jpeg"})
    assert Template(template, hass).async_render(parse_result=True) is None


@pytest.mark.parametrize(
    ("entity_id", "state"),
    [
        ("sensor.radon", "unknown"),
        ("camera.front_door", "on"),
        ("image.vacuum_map", "2026-08-21T10:15:00+00:00"),
    ],
)
def test_reference_ignores_restored_and_media_access_attributes(
    hass,
    entity_id,
    state,
):
    hass.states.async_set(
        entity_id,
        state,
        {
            ATTR_RESTORED: "{{ <RestoredState> }}",
            "access_token": "{{ <rotating-token> }}",
            "entity_picture": "/api/media?token=secret",
            "vendor_status": "ready",
        },
    )

    defaults = _reference_entity_defaults(hass, [entity_id])
    attributes = _yaml_value(defaults[CONF_ATTRIBUTES_JSON])
    attribute_templates = _yaml_value(defaults[CONF_ATTRIBUTE_TEMPLATES_JSON])

    assert set(attributes).isdisjoint({ATTR_RESTORED, "access_token", "entity_picture"})
    assert set(attribute_templates).isdisjoint(
        {ATTR_RESTORED, "access_token", "entity_picture"}
    )
    assert attributes["vendor_status"] == "ready"
    assert (
        Template(
            attribute_templates["vendor_status"],
            hass,
        ).async_render()
        == "ready"
    )
    for template in defaults.get(CONF_NATIVE_VALUE_TEMPLATES, {}).values():
        Template(template, hass).ensure_valid()
        assert "secret" not in template


def test_single_source_native_helper_rejects_nonfinite_snapshot_fallback(hass):
    entity_id = "number.nonfinite_source"
    hass.states.async_set(entity_id, "10", {"native_value": float("inf")})

    template = _native_reference_templates(
        "number",
        [entity_id],
        [hass.states.get(entity_id)],
    )["native_value"]

    hass.states.async_set(entity_id, "10", {"native_value": None})
    assert Template(template, hass).async_render(parse_result=True) == 0


@pytest.mark.parametrize(
    ("platform", "property_name", "expected"),
    [
        ("climate", "target_temperature", None),
        ("fan", "speed_count", 0),
        ("cover", "current_cover_tilt_position", None),
        ("media_player", "shuffle", None),
        ("update", "update_percentage", None),
        ("water_heater", "is_away_mode_on", None),
        ("todo", "todo_items", []),
        ("event", "event_attributes", {}),
    ],
)
def test_multi_source_missing_native_values_use_safe_defaults(
    hass,
    platform,
    property_name,
    expected,
):
    entity_ids = [f"{platform}.first", f"{platform}.second"]
    for entity_id in entity_ids:
        hass.states.async_set(entity_id, "active")

    templates = _native_reference_templates(
        platform,
        entity_ids,
        [hass.states.get(entity_id) for entity_id in entity_ids],
    )

    assert (
        Template(templates[property_name], hass).async_render(parse_result=True)
        == expected
    )


@pytest.mark.parametrize("platform, mode, modes", [
    ("climate", "preset_mode", "preset_modes"),
    ("climate", "fan_mode", "fan_modes"),
    ("climate", "swing_mode", "swing_modes"),
    ("climate", "swing_horizontal_mode", "swing_horizontal_modes"),
    ("fan", "preset_mode", "preset_modes"),
    ("humidifier", "mode", "available_modes"),
    ("vacuum", "fan_speed", "fan_speed_list"),
])
def test_mode_helpers_follow_late_attributes_and_skip_offline_sources(hass, platform, mode, modes):
    sources = [f"{platform}.first", f"{platform}.second"]
    for source in sources:
        hass.states.async_set(source, "off")
    templates = _native_reference_templates(platform, sources, [hass.states.get(s) for s in sources])
    render = lambda key: Template(templates[key], hass).async_render(parse_result=True)
    assert render(mode) is None
    assert render(modes) == []
    hass.states.async_set(sources[1], "on", {mode: "none", modes: ["none", "Custom"]})
    assert render(mode) == "none"
    assert render(modes) == ["none", "Custom"]
    hass.states.async_set(sources[0], "unavailable", {mode: "Stale", modes: ["Stale"]})
    assert render(mode) == "none"
    assert render(modes) == ["none", "Custom"]
    hass.states.async_set(sources[0], "on", {mode: "Custom", modes: ["Custom", "Other"]})
    assert render(mode) == "Custom"
    assert render(modes) == ["Custom", "Other", "none"]
    hass.states.async_set(sources[0], "on", {mode: "", modes: []})
    assert render(mode) == "none"
    hass.states.async_set(sources[1], "unknown", {mode: "none", modes: ["none", "Custom"]})
    assert render(mode) is None
    assert render(modes) == []


def test_sparse_native_attribute_tracks_all_selected_sources(hass):
    first = "light.first"
    second = "light.second"
    hass.states.async_set(first, "on", {"brightness": 100})
    hass.states.async_set(second, "on")

    templates = _native_reference_templates(
        "light",
        [first, second],
        [hass.states.get(first), hass.states.get(second)],
    )

    assert (
        Template(templates["brightness"], hass).async_render(parse_result=True) == 100
    )
    hass.states.async_set(second, "on", {"brightness": 200})
    assert (
        Template(templates["brightness"], hass).async_render(parse_result=True) == 150
    )


def test_combined_light_keeps_brightness_control_when_a_source_is_unavailable(hass):
    """One sleeping bulb must not make an otherwise healthy group unusable."""
    entity_ids = ["light.ready", "light.sleeping"]
    hass.states.async_set(
        entity_ids[0],
        "on",
        {"supported_color_modes": ["color_temp"], "brightness": 128},
    )
    hass.states.async_set(entity_ids[1], "unavailable")

    defaults = _reference_entity_defaults(hass, entity_ids)
    native = defaults[CONF_NATIVE_VALUE_TEMPLATES]
    assert Template(native["is_on"], hass).async_render(parse_result=True) is True
    assert Template(native["brightness"], hass).async_render(parse_result=True) == 128
    assert Template(
        defaults[CONF_AVAILABILITY_TEMPLATE], hass
    ).async_render(parse_result=True) is True


@pytest.mark.parametrize(
    ("first_modes", "second_modes", "expected"),
    [
        (["hs"], ["hs"], "extended_color"),
        (["hs"], ["color_temp"], "color_temperature"),
        (["hs"], ["onoff"], "on_off"),
    ],
)
def test_composite_light_uses_the_least_capable_profile(
    hass, first_modes, second_modes, expected
):
    """RGB+CT becomes CT; a toggle source reduces the whole group to on/off."""
    entity_ids = ["light.rgb", "light.other"]
    hass.states.async_set(entity_ids[0], "on", {"supported_color_modes": first_modes})
    hass.states.async_set(entity_ids[1], "on", {"supported_color_modes": second_modes})
    states = [hass.states.get(entity_id) for entity_id in entity_ids]

    assert _lowest_light_capability(states) == expected
    defaults = _reference_entity_defaults(hass, entity_ids)
    assert defaults[CONF_MATTER_LIGHT_TYPE] == expected
    assert Template(
        defaults[CONF_NATIVE_VALUE_TEMPLATES]["supported_color_modes"], hass
    ).async_render(parse_result=True) == {
        "extended_color": ["hs", "xy", "color_temp"],
        "color_temperature": ["color_temp"],
        "on_off": ["onoff"],
    }[expected]


def test_light_capability_ignores_stale_brightness_when_modes_are_onoff(hass):
    """A stale level value must not turn an explicitly on/off bulb dimmable."""
    entity_id = "light.stale_level"
    hass.states.async_set(
        entity_id,
        "on",
        {"supported_color_modes": ["onoff"], "brightness": 0},
    )

    defaults = _reference_entity_defaults(hass, [entity_id])

    assert _lowest_light_capability([hass.states.get(entity_id)]) == "on_off"
    assert defaults[CONF_MATTER_LIGHT_TYPE] == "on_off"


def test_native_multi_source_helpers_use_property_semantics(hass):
    def render(property_name, values, platform="sensor"):
        templates = [f"{{{{ {value!r} }}}}" for value in values]
        template = _merged_native_template(platform, property_name, templates, values)
        return Template(template, hass).async_render(parse_result=True)

    assert render("is_closed", [True, False]) is False
    assert render("supported_features", [1, 4]) == 5
    assert render("support_open", [False, True]) is True
    assert render("native_min_value", [10, 20]) == 10
    assert render("native_max_value", [10, 20]) == 20
    assert render("native_value", [10, 20], "number") == 15
    assert render("native_value", ["2026-08-10", "2026-08-11"], "date") == (
        "2026-08-11"
    )
    assert render("native_value", ["10:00:00", "11:00:00"], "time") == "11:00:00"
    assert (
        render(
            "native_value",
            ["2026-08-10T12:00:00+00:00", "2026-08-11T12:00:00+00:00"],
            "datetime",
        )
        == "2026-08-11T12:00:00+00:00"
    )
    assert render("native_value", ["hello", " world"], "text") == "hello world"
    assert render("rgb_color", [[1, 2, 3], [4, 5, 6]]) == [1, 2, 3]
    assert render("options", [["eco", "boost"], ["boost", "turbo"]]) == [
        "eco",
        "boost",
        "turbo",
    ]


def test_same_domain_state_helpers_select_first_known_value(hass):
    excluded_domains = {
        "binary_sensor",
        "camera",
        "date",
        "datetime",
        "device_tracker",
        "fan",
        "geolocation",
        "humidifier",
        "image",
        "light",
        "lock",
        "number",
        "remote",
        "select",
        "sensor",
        "siren",
        "switch",
        "text",
        "time",
    }
    for platform in sorted(set(DOMAIN_NATIVE_TEMPLATE_PROPERTIES) - excluded_domains):
        first = f"{platform}.first"
        second = f"{platform}.second"
        hass.states.async_set(first, "unavailable")
        hass.states.async_set(second, "active")

        defaults = _reference_entity_defaults(hass, [first, second])
        variables = {
            name: hass.states.get(entity_id).state
            for name, entity_id in _yaml_value(
                defaults[CONF_TEMPLATE_SOURCES_JSON]
            ).items()
        }

        assert defaults[CONF_PLATFORM] == platform
        assert (
            Template(defaults[CONF_VALUE_TEMPLATE], hass).async_render(
                variables=variables,
                parse_result=False,
            )
            == "active"
        ), platform


def test_attribute_helpers_include_attributes_present_on_only_one_source(hass):
    hass.states.async_set("sensor.first", "ready", {"power": 10})
    hass.states.async_set("sensor.second", "ready", {"battery": 90})

    defaults = _reference_entity_defaults(
        hass,
        ["sensor.first", "sensor.second"],
    )
    templates = _yaml_value(defaults[CONF_ATTRIBUTE_TEMPLATES_JSON])

    assert "state_attr('sensor.first', 'power')" in templates["power"]
    assert "state_attr('sensor.second', 'power')" in templates["power"]
    assert "state_attr('sensor.first', 'battery')" in templates["battery"]
    assert "state_attr('sensor.second', 'battery')" in templates["battery"]

    hass.states.async_set("sensor.second", "ready", {"battery": 90, "power": 30})
    assert Template(templates["power"], hass).async_render(parse_result=True) == 20


def test_numeric_helper_rejects_non_finite_source_states(hass):
    hass.states.async_set("sensor.nan", "nan")
    hass.states.async_set("sensor.infinity", "inf")

    defaults = _reference_entity_defaults(
        hass,
        ["sensor.nan", "sensor.infinity"],
    )

    assert defaults[CONF_INITIAL_VALUE] == "0"
    assert "average" not in defaults[CONF_VALUE_TEMPLATE]


def test_multiple_climate_sources_keep_domain_and_generate_type_aware_helpers(hass):
    attributes = {
        "hvac_modes": ["off", "cool"],
        "fan_modes": ["auto", "high"],
        "current_temperature": 20,
        "temperature": 22,
        "fan_mode": "auto",
        "min_temp": 18,
        "max_temp": 30,
        "supported_features": int(
            ClimateEntityFeature.TARGET_TEMPERATURE | ClimateEntityFeature.FAN_MODE
        ),
    }
    hass.states.async_set(
        "climate.boiler",
        "fan_only",
        {
            **attributes,
            # SiHAS BCM: fan_only is hot-water-only, not room ventilation.
            "hvac_modes": ["auto", "heat", "fan_only", "off"],
            "current_temperature": 31,
            "temperature": 48,
            "min_temp": 0,
            "max_temp": 80,
        },
    )
    hass.states.async_set("switch.hot_water", "on")
    hass.states.async_set(
        "climate.air_conditioner",
        "cool",
        {
            **attributes,
            "current_temperature": 25,
            "temperature": 24,
        },
    )

    defaults = _reference_entity_defaults(
        hass,
        ["climate.boiler", "switch.hot_water", "climate.air_conditioner"],
    )

    assert defaults[CONF_PLATFORM] == "climate"
    templates = defaults[CONF_NATIVE_VALUE_TEMPLATES]
    assert set(templates) == set(CLIMATE_NATIVE_TEMPLATE_PROPERTIES)
    assert "['heat']" in templates["hvac_modes"]
    assert "climate.air_conditioner" in templates["current_temperature"]
    assert "air_conditioner" in templates["hvac_mode"]
    assert all(templates.values())

    hass.states.async_set("climate.boiler", "fan_only")
    hass.states.async_set("climate.air_conditioner", "cool")
    assert Template(templates["hvac_modes"], hass).async_render(parse_result=True) == [
        "off",
        "cool",
        "heat_cool",
        "heat",
    ]
    assert (
        Template(templates["hvac_mode"], hass).async_render(parse_result=True) == "cool"
    )
    # The boiler reports water values (31/48), so active cooling must expose
    # the air conditioner's room values rather than their numeric average.
    assert (
        Template(templates["current_temperature"], hass).async_render(parse_result=True)
        == 25
    )
    assert (
        Template(templates["target_temperature"], hass).async_render(parse_result=True)
        == 24
    )
    assert Template(templates["min_temp"], hass).async_render(parse_result=True) == 18
    assert Template(templates["max_temp"], hass).async_render(parse_result=True) == 30
    hass.states.async_set("climate.air_conditioner", "off")
    assert (
        Template(templates["hvac_mode"], hass).async_render(parse_result=True) == "off"
    )
    assert (
        Template(templates["target_temperature"], hass).async_render(parse_result=True)
        == 48
    )

    command_actions = _yaml_value(defaults[CONF_COMMAND_ACTIONS_JSON])
    # Validate the generated choose/default sequences against Home Assistant's
    # action schema, not just their serialized shape.
    assert (
        _parse_command_actions(defaults[CONF_COMMAND_ACTIONS_JSON], "climate")
        == command_actions
    )
    set_hvac_mode = command_actions["set_hvac_mode"][0]
    assert set_hvac_mode["choose"][0]["conditions"] == "{{ hvac_mode == 'heat' }}"
    simultaneous_choice = set_hvac_mode["choose"][1]
    assert simultaneous_choice["conditions"] == "{{ hvac_mode == 'heat_cool' }}"
    assert simultaneous_choice["sequence"] == [
        {
            "action": "switch.turn_on",
            "target": {ATTR_ENTITY_ID: "switch.hot_water"},
        },
        {
            "action": "climate.set_hvac_mode",
            "target": {ATTR_ENTITY_ID: "climate.boiler"},
            "data": {"hvac_mode": "heat"},
        },
        {
            "action": "climate.set_hvac_mode",
            "target": {ATTR_ENTITY_ID: "climate.air_conditioner"},
            "data": {"hvac_mode": "cool"},
        },
    ]
    cooling_choice = set_hvac_mode["choose"][2]
    assert cooling_choice["conditions"] == "{{ hvac_mode in ['cool'] }}"
    assert cooling_choice["sequence"] == [
        {
            "action": "switch.turn_on",
            "target": {ATTR_ENTITY_ID: "switch.hot_water"},
        },
        {
            "action": "climate.set_hvac_mode",
            "target": {ATTR_ENTITY_ID: "climate.boiler"},
            "data": {"hvac_mode": "fan_only"},
        },
        {
            "action": "climate.set_hvac_mode",
            "target": {ATTR_ENTITY_ID: "climate.air_conditioner"},
            "data": {"hvac_mode": "{{ hvac_mode }}"},
        },
    ]
    turn_on = command_actions["turn_on"][0]
    assert turn_on["choose"][0]["conditions"] == (
        "{{ states('climate.air_conditioner') not in "
        "['unknown', 'unavailable', 'none', ''] }}"
    )
    assert turn_on["choose"][0]["sequence"] == [
        {
            "action": "switch.turn_on",
            "target": {ATTR_ENTITY_ID: "switch.hot_water"},
        },
        {
            "action": "climate.set_hvac_mode",
            "target": {ATTR_ENTITY_ID: "climate.boiler"},
            "data": {"hvac_mode": "fan_only"},
        },
        {
            "action": "climate.set_hvac_mode",
            "target": {ATTR_ENTITY_ID: "climate.air_conditioner"},
            "data": {"hvac_mode": "cool"},
        },
    ]
    assert turn_on["default"][1]["data"] == {"hvac_mode": "heat"}
    fan_action = command_actions["set_fan_mode"]
    assert fan_action[0]["choose"] == [
        {
            "conditions": (
                "{{ states('climate.air_conditioner') not in "
                "['off', 'unknown', 'unavailable', 'none', ''] and fan_mode in "
                "(state_attr('climate.air_conditioner', 'fan_modes') or []) }}"
            ),
            "sequence": [
                {
                    "action": "climate.set_fan_mode",
                    "data": "{{ command_data }}",
                    "target": {ATTR_ENTITY_ID: "climate.air_conditioner"},
                }
            ],
        }
    ]
    assert command_actions["set_temperature"]["optimistic"] is False
    temperature_action = command_actions["set_temperature"]["sequence"][0]
    assert [choice["conditions"] for choice in temperature_action["choose"]] == [
        "{{ hvac_mode is defined and hvac_mode == 'off' }}",
        "{{ hvac_mode is defined and hvac_mode == 'heat_cool' }}",
        "{{ hvac_mode is defined and hvac_mode in ['cool'] }}",
        "{{ hvac_mode is defined and hvac_mode == 'heat' }}",
        "{{ this is not none and this.state == 'heat' and states('climate.air_conditioner') != 'heat' }}",
        "{{ this is not none and this.state in ['cool'] }}",
        "{{ states('climate.air_conditioner') not in ['off', 'unknown', 'unavailable', 'none', ''] }}",
    ]
    simultaneous_sequence = temperature_action["choose"][1]["sequence"]
    assert simultaneous_sequence[1]["data"] == {"hvac_mode": "heat"}
    assert simultaneous_sequence[2]["data"] == {"hvac_mode": "cool"}
    cool_sequence = temperature_action["choose"][2]["sequence"]
    assert cool_sequence[0]["target"] == {ATTR_ENTITY_ID: "switch.hot_water"}
    assert cool_sequence[1]["target"] == {ATTR_ENTITY_ID: "climate.boiler"}
    assert cool_sequence[2]["target"] == {ATTR_ENTITY_ID: "climate.air_conditioner"}
    # An explicit heat setpoint must also stop an active AC auto cycle and
    # enable the boiler.  A temperature-only command is insufficient because
    # Home Assistant callers commonly combine mode and target in one request.
    heat_sequence = temperature_action["choose"][3]["sequence"]
    assert heat_sequence[:3] == [
        {
            "action": "climate.set_hvac_mode",
            "target": {ATTR_ENTITY_ID: "climate.air_conditioner"},
            "data": {"hvac_mode": "off"},
        },
        {
            "action": "switch.turn_on",
            "target": {ATTR_ENTITY_ID: "switch.hot_water"},
        },
        {
            "action": "climate.set_hvac_mode",
            "target": {ATTR_ENTITY_ID: "climate.boiler"},
            "data": {"hvac_mode": "heat"},
        },
    ]
    assert heat_sequence[3]["action"] == "climate.set_temperature"
    assert heat_sequence[3]["target"] == {ATTR_ENTITY_ID: "climate.boiler"}
    assert temperature_action["default"][0] == {
        "action": "switch.turn_on",
        "target": {ATTR_ENTITY_ID: "switch.hot_water"},
    }
    assert temperature_action["default"][1]["target"] == {
        ATTR_ENTITY_ID: "climate.boiler"
    }

    availability = Template(defaults[CONF_AVAILABILITY_TEMPLATE], hass)
    hass.states.async_set("climate.boiler", "unavailable")
    assert availability.async_render(parse_result=True) is True
    hass.states.async_set("climate.boiler", "fan_only")
    hass.states.async_set("climate.air_conditioner", "unavailable")
    assert availability.async_render(parse_result=True) is True
    hass.states.async_set("switch.hot_water", "unavailable")
    assert availability.async_render(parse_result=True) is False


def test_combined_climate_helper_refresh_preserves_custom_jinja_per_field(hass):
    """Automatic edits refresh generated BCM/Nest helpers field by field."""
    boiler_entity_id = "climate.boiler"
    nest_entity_id = "climate.nest"
    hass.states.async_set(
        boiler_entity_id,
        "fan_only",
        {
            "hvac_modes": ["off", "heat", "fan_only"],
            "min_temp": 0,
            "max_temp": 80,
            "temperature": 48,
        },
    )
    hass.states.async_set("switch.hot_water", "on")
    hass.states.async_set(
        nest_entity_id,
        "heat_cool",
        {
            "hvac_modes": ["off", "cool", "heat_cool"],
            "min_temp": 10,
            "max_temp": 32,
            "target_temp_low": 20,
            "target_temp_high": 24,
            "supported_features": int(ClimateEntityFeature.TARGET_TEMPERATURE_RANGE),
        },
    )
    source_ids = [boiler_entity_id, "switch.hot_water", nest_entity_id]
    generated = _reference_entity_defaults(hass, source_ids)
    current = dict(generated)
    current[CONF_NATIVE_VALUE_TEMPLATES] = {
        **generated[CONF_NATIVE_VALUE_TEMPLATES],
        "target_temperature_high": "{{ 26 }}",
    }
    profile = _auto_helper_profile(generated)

    hass.states.async_set(
        nest_entity_id,
        "dry",
        {
            "hvac_modes": ["off", "cool", "dry", "heat_cool"],
            "min_temp": 10,
            "max_temp": 32,
            "target_temp_low": 19,
            "target_temp_high": 25,
            "supported_features": int(ClimateEntityFeature.TARGET_TEMPERATURE_RANGE),
        },
    )
    refreshed_reference = _reference_entity_defaults(hass, source_ids)
    refreshed = _reference_edit_defaults(current, refreshed_reference, profile)

    assert (
        refreshed[CONF_NATIVE_VALUE_TEMPLATES]["hvac_modes"]
        == (refreshed_reference[CONF_NATIVE_VALUE_TEMPLATES]["hvac_modes"])
    )
    assert (
        refreshed[CONF_NATIVE_VALUE_TEMPLATES]["hvac_mode"]
        == (refreshed_reference[CONF_NATIVE_VALUE_TEMPLATES]["hvac_mode"])
    )
    assert refreshed[CONF_NATIVE_VALUE_TEMPLATES]["target_temperature_high"] == (
        "{{ 26 }}"
    )
    assert _yaml_value(refreshed[CONF_COMMAND_ACTIONS_JSON]) == _yaml_value(
        refreshed_reference[CONF_COMMAND_ACTIONS_JSON]
    )

    forced = _reference_edit_defaults(
        current,
        refreshed_reference,
        profile,
        force_template_helper=True,
    )
    assert (
        forced[CONF_NATIVE_VALUE_TEMPLATES]
        == (refreshed_reference[CONF_NATIVE_VALUE_TEMPLATES])
    )


def test_combined_climate_helper_covers_source_order_and_state_matrix(hass):
    """Exercise every helper branch for BCM hot-water plus room HVAC inputs."""
    boiler_entity_id = "climate.boiler"
    hot_water_switch_id = "switch.hot_water"
    air_conditioner_entity_id = "climate.air_conditioner"
    boiler_attributes = {
        "hvac_modes": ["off", "heat", "fan_only", "auto"],
        "min_temp": 0,
        "max_temp": 80,
        "temperature": 48,
        "supported_features": int(ClimateEntityFeature.TARGET_TEMPERATURE),
    }
    air_conditioner_attributes = {
        "hvac_modes": ["off", "cool", "dry", "fan_only", "heat_cool", "auto"],
        "min_temp": 10,
        "max_temp": 32,
        "temperature": 24,
        "target_temp_low": 20,
        "target_temp_high": 24,
        "supported_features": int(
            ClimateEntityFeature.TARGET_TEMPERATURE
            | ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
        ),
    }
    hass.states.async_set(boiler_entity_id, "fan_only", boiler_attributes)
    hass.states.async_set(hot_water_switch_id, "on")
    hass.states.async_set(air_conditioner_entity_id, "cool", air_conditioner_attributes)
    source_ids = (boiler_entity_id, hot_water_switch_id, air_conditioner_entity_id)

    for ordered_source_ids in permutations(source_ids):
        defaults = _reference_entity_defaults(hass, list(ordered_source_ids))
        native_templates = defaults[CONF_NATIVE_VALUE_TEMPLATES]
        assert defaults[CONF_PLATFORM] == "climate"
        assert set(native_templates) == set(CLIMATE_NATIVE_TEMPLATE_PROPERTIES)
        assert (
            Template(native_templates["hvac_mode"], hass).async_render(
                parse_result=True
            )
            == "cool"
        )
        for template in native_templates.values():
            Template(template, hass).ensure_valid()
        actions = _parse_command_actions(defaults[CONF_COMMAND_ACTIONS_JSON], "climate")
        cool_sequence = next(
            choice["sequence"]
            for choice in actions["set_hvac_mode"][0]["choose"]
            if choice["conditions"]
            == "{{ hvac_mode in ['cool', 'dry', 'fan_only', 'heat_cool', 'auto'] }}"
        )
        assert cool_sequence[0]["target"] == {ATTR_ENTITY_ID: hot_water_switch_id}
        assert cool_sequence[1]["target"] == {ATTR_ENTITY_ID: boiler_entity_id}
        assert cool_sequence[2]["target"] == {ATTR_ENTITY_ID: air_conditioner_entity_id}

    defaults = _reference_entity_defaults(hass, list(source_ids))
    mode_template = Template(defaults[CONF_NATIVE_VALUE_TEMPLATES]["hvac_mode"], hass)
    availability_template = Template(defaults[CONF_AVAILABILITY_TEMPLATE], hass)
    active_air_conditioner_modes = {"cool", "dry", "fan_only", "heat_cool", "auto"}
    for boiler_state in ("heat", "fan_only", "off", "unknown", "unavailable"):
        for air_conditioner_state in (
            "cool",
            "dry",
            "fan_only",
            "heat_cool",
            "auto",
            "off",
            "unknown",
            "unavailable",
        ):
            hass.states.async_set(boiler_entity_id, boiler_state, boiler_attributes)
            hass.states.async_set(
                air_conditioner_entity_id,
                air_conditioner_state,
                air_conditioner_attributes,
            )
            expected_mode = (
                "heat_cool"
                if boiler_state == "heat"
                and air_conditioner_state in active_air_conditioner_modes
                else air_conditioner_state
                if air_conditioner_state in active_air_conditioner_modes
                else "heat"
                if boiler_state == "heat"
                else "off"
            )
            assert mode_template.async_render(parse_result=True) == expected_mode
            assert availability_template.async_render(parse_result=True) is (
                boiler_state not in {"unknown", "unavailable"}
                or air_conditioner_state not in {"unknown", "unavailable"}
            )

    hass.states.async_set(boiler_entity_id, "heat", boiler_attributes)
    hass.states.async_set(air_conditioner_entity_id, "unavailable")
    hass.states.async_set(hot_water_switch_id, "unavailable")
    assert availability_template.async_render(parse_result=True) is False


def test_combined_climate_turn_on_honors_heat_cool_simultaneous_mode(hass):
    """Turning on a heat_cool-only Nest must not silently disable the boiler."""
    hass.states.async_set(
        "climate.boiler",
        "fan_only",
        {"hvac_modes": ["off", "heat", "fan_only"]},
    )
    hass.states.async_set("switch.hot_water", "on")
    hass.states.async_set(
        "climate.nest",
        "off",
        {"hvac_modes": ["off", "heat_cool"]},
    )

    defaults = _reference_entity_defaults(
        hass,
        ["climate.boiler", "switch.hot_water", "climate.nest"],
    )
    actions = _yaml_value(defaults[CONF_COMMAND_ACTIONS_JSON])

    turn_on = actions["turn_on"][0]
    assert turn_on["choose"][0]["sequence"] == [
        {
            "action": "switch.turn_on",
            "target": {ATTR_ENTITY_ID: "switch.hot_water"},
        },
        {
            "action": "climate.set_hvac_mode",
            "target": {ATTR_ENTITY_ID: "climate.boiler"},
            "data": {"hvac_mode": "heat"},
        },
        {
            "action": "climate.set_hvac_mode",
            "target": {ATTR_ENTITY_ID: "climate.nest"},
            "data": {"hvac_mode": "heat_cool"},
        },
    ]
    assert turn_on["default"] == [
        {
            "action": "switch.turn_on",
            "target": {ATTR_ENTITY_ID: "switch.hot_water"},
        },
        {
            "action": "climate.set_hvac_mode",
            "target": {ATTR_ENTITY_ID: "climate.boiler"},
            "data": {"hvac_mode": "heat"},
        },
    ]


def test_combined_climate_helper_turns_off_virtual_boiler_alias(hass):
    """Do not send raw-only fan_only to an off/heat virtual boiler source."""
    hass.states.async_set(
        "climate.virtual_boiler",
        "off",
        {
            "hvac_modes": ["off", "heat"],
            "min_temp": 0,
            "max_temp": 80,
            "temperature": 48,
        },
    )
    hass.states.async_set("switch.hot_water", "on")
    hass.states.async_set(
        "climate.air_conditioner",
        "cool",
        {"hvac_modes": ["off", "cool", "dry", "fan_only"]},
    )

    defaults = _reference_entity_defaults(
        hass,
        [
            "climate.virtual_boiler",
            "switch.hot_water",
            "climate.air_conditioner",
        ],
    )
    actions = _yaml_value(defaults[CONF_COMMAND_ACTIONS_JSON])
    cooling_choice = next(
        choice
        for choice in actions["set_hvac_mode"][0]["choose"]
        if choice["conditions"] == "{{ hvac_mode in ['cool', 'dry', 'fan_only'] }}"
    )
    cooling_sequence = cooling_choice["sequence"]

    assert cooling_sequence[0] == {
        "action": "switch.turn_on",
        "target": {ATTR_ENTITY_ID: "switch.hot_water"},
    }
    assert cooling_sequence[1] == {
        "action": "climate.set_hvac_mode",
        "target": {ATTR_ENTITY_ID: "climate.virtual_boiler"},
        "data": {"hvac_mode": "off"},
    }
    assert actions["turn_off"][1]["data"] == {"hvac_mode": "off"}
    assert actions["turn_on"][0]["choose"][0]["sequence"][1]["data"] == {
        "hvac_mode": "off"
    }


def test_multiple_media_players_with_on_off_snapshots_use_state_helper(hass):
    hass.states.async_set("media_player.tv", "off")
    hass.states.async_set("media_player.apple_tv", "on")

    defaults = _reference_entity_defaults(
        hass,
        ["media_player.tv", "media_player.apple_tv"],
    )
    assert defaults[CONF_PLATFORM] == "media_player"
    assert "values[0]" in defaults[CONF_VALUE_TEMPLATE]
    assert (
        Template(defaults[CONF_VALUE_TEMPLATE], hass).async_render(
            {"tv": "off", "apple_tv": "on"}
        )
        == "off"
    )


@pytest.mark.parametrize("source_count", [1, 2])
def test_media_player_helpers_only_advertise_matterbridge_commands(hass, source_count):
    """Do not copy HA-only media capabilities into a Matter player helper."""
    source = "media_player.rich_source"
    source_features = int(
        MediaPlayerEntityFeature.TURN_ON
        | MediaPlayerEntityFeature.PLAY
        | MediaPlayerEntityFeature.VOLUME_MUTE
        | MediaPlayerEntityFeature.VOLUME_STEP
        | MediaPlayerEntityFeature.SEEK
        | MediaPlayerEntityFeature.PLAY_MEDIA
        | MediaPlayerEntityFeature.SELECT_SOURCE
        | MediaPlayerEntityFeature.BROWSE_MEDIA
        | MediaPlayerEntityFeature.GROUPING
    )
    hass.states.async_set(source, "playing", {"supported_features": source_features})
    state = hass.states.get(source)
    assert state is not None

    sources = [source]
    states = [state]
    if source_count == 2:
        sources.append("media_player.second_source")
        hass.states.async_set(sources[-1], "idle", {"supported_features": 0})
        states.append(hass.states.get(sources[-1]))
    template = _native_reference_templates(
        "media_player", sources, states
    )["supported_features"]
    rendered = Template(template, hass).async_render(parse_result=True)

    assert rendered == int(
        MediaPlayerEntityFeature.TURN_ON | MediaPlayerEntityFeature.PLAY
        | MediaPlayerEntityFeature.VOLUME_MUTE | MediaPlayerEntityFeature.VOLUME_STEP
    )

    hass.states.async_set(source, "playing", {"supported_features": 0})
    assert Template(template, hass).async_render(parse_result=True) == 0


@pytest.mark.parametrize("label", [None, [], "bad\nlabel", "x" * 256])
@pytest.mark.parametrize("enabled", [False, True])
def test_media_controls_can_be_disabled_despite_a_damaged_label(label, enabled):
    submitted = _entity_input({
        CONF_PLATFORM: "media_player", CONF_INITIAL_VALUE: "off",
        "matterbridge_controls_enabled": enabled,
        "matterbridge_control_label": label,
    })
    if enabled:
        with pytest.raises(InvalidDomainOptions):
            _build_entity_config(submitted)
    else:
        _, entity = _build_entity_config(submitted)
        assert entity["matterbridge_controls_enabled"] is False
        assert entity["matterbridge_control_label"] == "matterbridge-virtual"


def test_media_player_property_priority_prefers_active_source_then_falls_back(hass):
    hass.states.async_set("media_player.samsung_tv", "on", {"media_title": "TV"})
    hass.states.async_set("media_player.apple_tv", "playing", {"media_title": "Apple"})

    template = _media_player_priority_template(
        "media_title", ["media_player.apple_tv", "media_player.samsung_tv"]
    )
    assert Template(template, hass).async_render() == "Apple"

    hass.states.async_set("media_player.apple_tv", "off", {"media_title": "Apple"})
    assert Template(template, hass).async_render() == "TV"

    applied = _apply_media_player_source_priorities(
        {CONF_NATIVE_VALUE_TEMPLATES: {}},
        {"media_title": ["media_player.apple_tv", "media_player.samsung_tv"]},
        ["media_player.samsung_tv", "media_player.apple_tv"],
    )
    assert applied[CONF_MEDIA_PLAYER_SOURCE_PRIORITIES] == {
        "media_title": ["media_player.apple_tv", "media_player.samsung_tv"]
    }
    assert "media_title" in applied[CONF_NATIVE_VALUE_TEMPLATES]

    # A stale title on an off Apple TV must never eclipse the selected TV.
    assert Template(applied[CONF_NATIVE_VALUE_TEMPLATES]["media_title"], hass).async_render() == "TV"


def test_media_player_priority_schema_limits_each_picker_to_configured_sources():
    schema = _media_player_source_priority_schema(
        ["media_player.samsung_tv", "media_player.apple_tv"]
    )
    media_title_selector = next(
        validator
        for marker, validator in schema.schema.items()
        if getattr(marker, "schema", marker) == "media_title"
    )
    assert media_title_selector.config["include_entities"] == [
        "media_player.samsung_tv",
        "media_player.apple_tv",
    ]


def test_media_player_priority_control_is_exposed_in_domain_settings():
    schema = _entity_schema(
        {
            CONF_PLATFORM: "media_player",
            CONF_SOURCE_ENTITIES_TEXT: (
                "media_player.samsung_tv\nmedia_player.apple_tv\nmedia_player.homepod"
            ),
        }
    )
    domain_settings = next(
        validator
        for marker, validator in schema.schema.items()
        if getattr(marker, "schema", marker) == CONF_DOMAIN_SETTINGS
    )
    settings_fields = {
        getattr(marker, "schema", marker)
        for marker in domain_settings.schema.schema
    }
    assert CONF_MEDIA_PLAYER_SOURCE_PRIORITY in settings_fields


def test_clearing_media_player_priority_resets_only_generated_helper():
    generated = _media_player_priority_template(
        "media_title", ["media_player.apple_tv", "media_player.samsung_tv"]
    )
    reset = _apply_media_player_source_priorities(
        {CONF_NATIVE_VALUE_TEMPLATES: {"media_title": generated}},
        {"media_title": []},
        ["media_player.samsung_tv", "media_player.apple_tv"],
    )
    assert reset[CONF_MEDIA_PLAYER_SOURCE_PRIORITIES] == {}
    assert "media_player.samsung_tv" in reset[CONF_NATIVE_VALUE_TEMPLATES]["media_title"]

def test_xiaomi_fan_uses_selected_number_speed_in_every_mode(hass):
    fan_entity_id = "fan.air_purifier_purifier_1"
    number_entity_id = "number.air_purifier_favorite_level"
    hass.states.async_set(
        fan_entity_id,
        "on",
        {
            "friendly_name": "Air Purifier",
            "percentage": 35,
            "percentage_step": 1,
            "preset_mode": "Favorite",
            "preset_modes": ["Favorite", "Manual", "Auto", "Silent"],
            "supported_features": 57,
        },
    )
    hass.states.async_set(
        number_entity_id,
        "72",
        {"min": 0, "max": 100, "step": 1, "mode": "slider"},
    )

    defaults = _reference_entity_defaults(
        hass,
        [fan_entity_id, number_entity_id],
    )

    assert defaults[CONF_PLATFORM] == "fan"
    assert defaults[CONF_INITIAL_VALUE] == "off"
    assert "source_available" in _yaml_value(defaults[CONF_ATTRIBUTE_TEMPLATES_JSON])
    percentage_template = defaults[CONF_NATIVE_VALUE_TEMPLATES]["percentage"]
    Template(percentage_template, hass).ensure_valid()
    assert Template(percentage_template, hass).async_render(parse_result=True) == 72

    hass.states.async_set(
        fan_entity_id,
        "on",
        {
            "percentage": 35,
            "percentage_step": 1,
            "preset_mode": "Auto",
            "preset_modes": ["Favorite", "Manual", "Auto", "Silent"],
            "supported_features": 57,
        },
    )
    assert Template(percentage_template, hass).async_render(parse_result=True) == 72

    actions = _yaml_value(defaults[CONF_COMMAND_ACTIONS_JSON])
    speed_choice = actions["set_percentage"][0]
    assert speed_choice["choose"][0]["sequence"][-1]["target"] == {
        ATTR_ENTITY_ID: number_entity_id,
    }
    assert speed_choice["default"][-1]["target"] == {ATTR_ENTITY_ID: fan_entity_id}


@pytest.mark.parametrize(
    (
        "number_entity_id",
        "attributes",
        "state",
        "expected_kind",
        "expected_percentage",
        "expected_count",
        "expected_source_value",
    ),
    [
        (
            "number.air_purifier_favorite_speed",
            {"min": 300, "max": 2200, "step": 1},
            "1460",
            "rpm",
            61,
            100,
            1452,
        ),
        (
            "input_number.air_purifier_favorite_level",
            {"min": 1, "max": 5, "step": 1},
            "3",
            "level",
            60,
            5,
            3,
        ),
        (
            "number.air_purifier_favorite_percentage",
            {"min": 0, "max": 100, "step": 5, "unit_of_measurement": "%"},
            "65",
            "percentage",
            65,
            20,
            65,
        ),
    ],
)
def test_fan_speed_number_scale_is_detected_and_normalized(
    hass,
    number_entity_id,
    attributes,
    state,
    expected_kind,
    expected_percentage,
    expected_count,
    expected_source_value,
):
    fan_entity_id = "fan.air_purifier"
    hass.states.async_set(
        fan_entity_id,
        "on",
        {
            "preset_mode": "Favorite",
            "preset_modes": ["Auto", "Sleep", "Favorite"],
            "supported_features": 56,
        },
    )
    hass.states.async_set(number_entity_id, state, attributes)

    defaults = _reference_entity_defaults(
        hass,
        [fan_entity_id, number_entity_id],
    )

    assert defaults[CONF_PLATFORM] == "fan"
    templates = defaults[CONF_NATIVE_VALUE_TEMPLATES]
    assert (
        Template(templates["percentage"], hass).async_render(parse_result=True)
        == expected_percentage
    )
    assert (
        Template(templates["speed_count"], hass).async_render(parse_result=True)
        == expected_count
    )
    assert (
        _fan_number_speed_kind(
            number_entity_id,
            hass.states.get(number_entity_id),
        )
        == expected_kind
    )

    actions = _yaml_value(defaults[CONF_COMMAND_ACTIONS_JSON])
    speed_action = actions["set_percentage"][0]["choose"][0]["sequence"][-1]
    assert speed_action["action"] == f"{number_entity_id.split('.', 1)[0]}.set_value"
    value_template = speed_action["data"]["value"]
    Template(value_template, hass).ensure_valid()
    assert (
        Template(value_template, hass).async_render(
            {"percentage": expected_percentage},
            parse_result=True,
        )
        == expected_source_value
    )


@pytest.mark.parametrize("name", ["Air Quality", "Living AQI", "PM2.5", "CO₂", "TVOC", "거실 공기질", "초미세먼지"])
def test_air_quality_name_defaults_to_unified_icon(name):
    values = _entity_input({CONF_ENTITY_NAME: name})
    assert _entity_schema(values)({})[CONF_ICON] == "mdi:air-filter"
    _, entity = _build_entity_config(values)
    assert entity[CONF_ICON] == "mdi:air-filter"
    _, custom = _build_entity_config({**values, CONF_ICON: "mdi:leaf", CONF_ICON_TEMPLATE: "{{ 'mdi:tree' }}"})
    assert custom[CONF_ICON] == "mdi:leaf"
    assert custom[CONF_ICON_TEMPLATE] == "{{ 'mdi:tree' }}"


def test_air_quality_source_icon_is_consistent(hass):
    hass.states.async_set("sensor.living_pm25", "12", {CONF_ICON: "mdi:cloud"})
    defaults = _reference_entity_defaults(hass, ["sensor.living_pm25"])
    assert defaults[CONF_ICON] == "mdi:air-filter"
    assert Template(defaults[CONF_ICON_TEMPLATE], hass).async_render() == ""


@pytest.mark.parametrize("name", ["Score", "Company", "Temperature", "Acoustic"])
def test_unrelated_names_do_not_receive_air_quality_icon(name):
    _, entity = _build_entity_config(_entity_input({CONF_ENTITY_NAME: name}))
    assert CONF_ICON not in entity


def test_build_entity_config_supports_composite_templates_and_attributes():
    device_name, entity = _build_entity_config(
        _entity_input(
            {
                ATTR_ENTITY_ID: "sensor.washer_phase",
                CONF_SOURCE_ENTITIES_TEXT: "sensor.washer_power, binary_sensor.washer_door",
                CONF_VALUE_TEMPLATE: "{{ states('sensor.washer_power') }}",
                CONF_AVAILABILITY_TEMPLATE: "{{ is_state('sensor.washer_power', 'on') }}",
                CONF_ATTRIBUTES_JSON: '{"source": "simulation"}',
                CONF_ATTRIBUTE_TEMPLATES_JSON: '{"door": "{{ states(\\"binary_sensor.washer_door\\") }}"}',
            }
        )
    )

    assert device_name == "Laundry"
    assert entity == {
        CONF_PLATFORM: "sensor",
        CONF_NAME: "Washer Phase",
        ATTR_ENTITY_ID: "sensor.washer_phase",
        CONF_INITIAL_VALUE: "idle",
        CONF_INITIAL_AVAILABILITY: True,
        CONF_PERSISTENT: True,
        CONF_SOURCE_ENTITIES: [
            "sensor.washer_power",
            "binary_sensor.washer_door",
        ],
        CONF_VALUE_TEMPLATE: "{{ states('sensor.washer_power') }}",
        CONF_AVAILABILITY_TEMPLATE: "{{ is_state('sensor.washer_power', 'on') }}",
        CONF_ATTRIBUTES: {"source": "simulation"},
        CONF_ATTRIBUTE_TEMPLATES: {
            "door": '{{ states("binary_sensor.washer_door") }}',
        },
    }


def test_build_entity_config_supports_custom_event_hooks():
    _, entity = _build_entity_config(
        _entity_input(
            {
                ATTR_ENTITY_ID: "sensor.washer_phase",
                CONF_EVENT_HOOKS_JSON: json.dumps(
                    {
                        "door_hook": {
                            "trigger": "state",
                            "entity_ids": ["binary_sensor.washer_door"],
                            "attribute": "battery",
                            "value_template": "{{ trigger.to }}",
                            "attribute_templates": {
                                "source_battery": "{{ trigger.to_state.attributes.battery }}",
                            },
                            "debounce": 0.5,
                            "enabled": "false",
                        },
                        "manual_event": {
                            "trigger": "event",
                            "event_type": "virtual_layer_manual_update",
                            "event_data": {"target": "washer"},
                            "attributes": {"hooked": True},
                            "refresh": "no",
                        },
                    }
                ),
            }
        )
    )

    assert entity[CONF_EVENT_HOOKS] == [
        {
            "trigger": "state",
            ATTR_ENTITY_ID: ["binary_sensor.washer_door"],
            CONF_ATTRIBUTE: ["battery"],
            CONF_VALUE_TEMPLATE: "{{ trigger.to }}",
            CONF_ATTRIBUTE_TEMPLATES: {
                "source_battery": "{{ trigger.to_state.attributes.battery }}",
            },
            "debounce": 0.5,
            "enabled": False,
            CONF_NAME: "door_hook",
        },
        {
            "trigger": "event",
            "event_type": "virtual_layer_manual_update",
            "event_data": {"target": "washer"},
            CONF_ATTRIBUTES: {"hooked": True},
            "refresh": False,
            CONF_NAME: "manual_event",
        },
    ]


def test_build_entity_config_rejects_invalid_custom_event_hooks():
    with pytest.raises(InvalidEntityReference) as err:
        _build_entity_config(
            _entity_input(
                {
                    CONF_EVENT_HOOKS_JSON: '[{"trigger": "state", "entity_id": ["not-an-entity"]}]',
                }
            )
        )

    assert err.value.field_name == CONF_EVENT_HOOKS_JSON

    with pytest.raises(InvalidJson) as err:
        _build_entity_config(
            _entity_input(
                {
                    CONF_EVENT_HOOKS_JSON: json.dumps(
                        [
                            {
                                "trigger": "event",
                                "event_type": "virtual_layer_manual_update",
                                "enabled": "sometimes",
                            }
                        ]
                    ),
                }
            )
        )

    assert err.value.field_name == CONF_EVENT_HOOKS_JSON

    with pytest.raises(InvalidJson) as err:
        _build_entity_config(
            _entity_input(
                {
                    CONF_EVENT_HOOKS_JSON: '[{"trigger": "event"}]',
                }
            )
        )

    assert err.value.field_name == CONF_EVENT_HOOKS_JSON

    with pytest.raises(InvalidEntityReference) as err:
        _build_entity_config(
            _entity_input(
                {
                    ATTR_ENTITY_ID: "sensor.washer_phase",
                    CONF_EVENT_HOOKS_JSON: '[{"trigger": "state", "entity_id": ["sensor.washer_phase"]}]',
                }
            )
        )

    assert err.value.field_name == CONF_EVENT_HOOKS_JSON


@pytest.mark.parametrize("constant", ["NaN", "Infinity", "-Infinity"])
def test_build_entity_config_rejects_non_standard_json_numbers(constant):
    with pytest.raises(InvalidJson) as err:
        _build_entity_config(
            _entity_input(
                {
                    CONF_ATTRIBUTES_JSON: f'{{"bad": {constant}}}',
                }
            )
        )

    assert err.value.field_name == CONF_ATTRIBUTES_JSON


def test_build_entity_config_rejects_json_integer_outside_ha_range():
    with pytest.raises(InvalidJson) as err:
        _build_entity_config(
            _entity_input(
                {
                    CONF_ATTRIBUTES_JSON: '{"too_large": 18446744073709551616}',
                }
            )
        )

    assert err.value.field_name == CONF_ATTRIBUTES_JSON


def test_plain_options_isolates_recursive_and_excessively_deep_values():
    recursive = {}
    recursive["self"] = recursive
    deeply_nested = "leaf"
    for _ in range(150):
        deeply_nested = [deeply_nested]

    result = _plain_options(
        {
            "recursive": recursive,
            "deep": deeply_nested,
            "healthy": {"nested": True},
        }
    )

    assert result["recursive"] == {"self": None}
    assert result["healthy"] == {"nested": True}
    value = result["deep"]
    depth = 0
    while isinstance(value, list):
        value = value[0]
        depth += 1
    assert value is None
    assert 0 < depth <= 101


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (HVACAction.HEATING, "heating"),
        (VacuumActivity.CLEANING, "cleaning"),
        (CameraEntityFeature.STREAM, int(CameraEntityFeature.STREAM)),
    ],
)
def test_native_literal_templates_normalize_home_assistant_enums(
    hass,
    value,
    expected,
):
    template = _literal_template(value)

    assert "<" not in template
    assert _plain_options(value) == expected
    assert Template(template, hass).async_render(parse_result=True) == expected


def test_climate_source_helper_does_not_restore_stale_enum_activity(hass):
    hass.states.async_set(
        "climate.boiler",
        "heat",
        {"hvac_action": HVACAction.HEATING},
    )
    template = _native_source_template(
        "climate.boiler",
        hass.states.get("climate.boiler"),
        "hvac_action",
        "climate",
    )

    assert "<HVACAction" not in template
    hass.states.async_set("climate.boiler", "heat", {"hvac_action": None})
    assert Template(template, hass).async_render(parse_result=True) is None


def test_native_template_parser_repairs_legacy_enum_repr(hass):
    templates = _parse_native_templates(
        json.dumps(
            {
                "hvac_action": "{{ <HVACAction.HEATING: 'heating'> }}",
                "supported_features": ("{{ <CameraEntityFeature.ON_OFF|STREAM: 3> }}"),
                "vendor_label": ("{{ \"<HVACAction.HEATING: 'heating'>\" }}"),
            }
        )
    )

    assert templates["hvac_action"] == "{{ 'heating' }}"
    assert templates["supported_features"] == "{{ 3 }}"
    assert templates["vendor_label"] == ("{{ \"<HVACAction.HEATING: 'heating'>\" }}")
    assert (
        Template(
            templates["hvac_action"],
            hass,
        ).async_render(parse_result=True)
        == "heating"
    )


def test_attribute_template_parser_repairs_legacy_enum_repr(hass):
    templates = _normalize_attribute_mapping(
        {
            "device_trackers": ("{{ <DeviceTrackerSourceType.GPS: 'gps'> }}"),
            "max": "{{ <LegacyLimit.MAX: 100> }}",
            "vendor_label": '{{ "<LegacyLimit.MAX: 100>" }}',
        },
        CONF_ATTRIBUTE_TEMPLATES_JSON,
        templates=True,
    )

    assert templates["device_trackers"] == "{{ 'gps' }}"
    assert templates["max"] == "{{ 100 }}"
    assert templates["vendor_label"] == '{{ "<LegacyLimit.MAX: 100>" }}'
    assert Template(templates["device_trackers"], hass).async_render() == "gps"
    assert Template(templates["max"], hass).async_render() == 100


def test_build_entity_config_repairs_legacy_enum_repr_attribute_template(hass):
    _, entity = _build_entity_config(
        _entity_input(
            {
                CONF_PLATFORM: "device_tracker",
                CONF_ATTRIBUTE_TEMPLATES_JSON: json.dumps(
                    {
                        "device_trackers": (
                            "{{ [<TrackerSource.GPS: 'gps'>, "
                            "<TrackerSource.ROUTER: 'router'>] }}"
                        ),
                        "vendor_label": "{{ \"<TrackerSource.GPS: 'gps'>\" }}",
                    }
                ),
            }
        )
    )

    assert entity[CONF_ATTRIBUTE_TEMPLATES] == {
        "device_trackers": "{{ ['gps', 'router'] }}",
        "vendor_label": "{{ \"<TrackerSource.GPS: 'gps'>\" }}",
    }
    assert Template(
        entity[CONF_ATTRIBUTE_TEMPLATES]["device_trackers"],
        hass,
    ).async_render(parse_result=True) == ["gps", "router"]


def test_build_entity_config_repairs_legacy_repr_in_nested_template_fields(hass):
    legacy_string = "{{ <LegacyMode.ACTIVE: 'active'> }}"
    legacy_number = "{{ <LegacyLimit.MAX: 100> }}"
    _, entity = _build_entity_config(
        _entity_input(
            {
                CONF_PLATFORM: "switch",
                CONF_VALUE_TEMPLATE: legacy_string,
                CONF_AVAILABILITY_TEMPLATE: "{{ <LegacyFlag.YES: True> }}",
                CONF_ICON_TEMPLATE: "{{ <LegacyIcon.HOME: 'mdi:home'> }}",
                CONF_EVENT_HOOKS_JSON: json.dumps(
                    [
                        {
                            "trigger": "event",
                            "event_type": "legacy_event",
                            CONF_VALUE_TEMPLATE: legacy_string,
                            CONF_AVAILABILITY_TEMPLATE: "{{ <LegacyFlag.YES: True> }}",
                            CONF_ATTRIBUTE_TEMPLATES: {"limit": legacy_number},
                        }
                    ]
                ),
                CONF_COMMAND_ACTIONS_JSON: json.dumps(
                    {
                        "turn_on": [
                            {
                                "variables": {"limit": legacy_number},
                            }
                        ],
                    }
                ),
            }
        )
    )

    assert entity[CONF_VALUE_TEMPLATE] == "{{ 'active' }}"
    assert entity[CONF_AVAILABILITY_TEMPLATE] == "{{ True }}"
    assert entity[CONF_ICON_TEMPLATE] == "{{ 'mdi:home' }}"
    hook = entity[CONF_EVENT_HOOKS][0]
    assert hook[CONF_VALUE_TEMPLATE] == "{{ 'active' }}"
    assert hook[CONF_AVAILABILITY_TEMPLATE] == "{{ True }}"
    assert hook[CONF_ATTRIBUTE_TEMPLATES]["limit"] == "{{ 100 }}"
    assert entity[CONF_COMMAND_ACTIONS]["turn_on"][0]["variables"]["limit"] == (
        "{{ 100 }}"
    )
    for template in (
        entity[CONF_VALUE_TEMPLATE],
        entity[CONF_AVAILABILITY_TEMPLATE],
        entity[CONF_ICON_TEMPLATE],
        hook[CONF_VALUE_TEMPLATE],
        hook[CONF_AVAILABILITY_TEMPLATE],
        hook[CONF_ATTRIBUTE_TEMPLATES]["limit"],
    ):
        Template(template, hass).ensure_valid()


def test_build_device_tracker_repairs_legacy_polygon_condition_template(hass):
    _, entity = _build_entity_config(
        _entity_input(
            {
                CONF_PLATFORM: "device_tracker",
                CONF_SOURCE_ENTITIES_TEXT: "device_tracker.phone",
                CONF_POLYGON_GEOJSON_JSON: json.dumps(
                    {
                        "type": "FeatureCollection",
                        "features": [
                            {
                                "type": "Feature",
                                "properties": {"name": "Home"},
                                "geometry": {
                                    "type": "Polygon",
                                    "coordinates": [
                                        [
                                            [126.9, 37.5],
                                            [127.0, 37.5],
                                            [127.0, 37.6],
                                            [126.9, 37.5],
                                        ]
                                    ],
                                },
                            }
                        ],
                    }
                ),
                CONF_POLYGON_TRACKER_RULES_JSON: json.dumps(
                    {
                        "device_tracker.phone": {
                            "condition_template": "{{ <LegacyFlag.YES: True> }}",
                        },
                    }
                ),
            }
        )
    )

    template = entity[CONF_POLYGONAL_ZONE][CONF_POLYGON_TRACKER_RULES][
        "device_tracker.phone"
    ]["condition_template"]
    assert template == "{{ True }}"
    Template(template, hass).ensure_valid()


@pytest.mark.parametrize("platform", VIRTUAL_ENTITY_DOMAINS)
def test_edit_defaults_repair_legacy_enum_repr_for_every_entity_domain(platform):
    legacy_template = "{{ <LegacyMode.ACTIVE: 'active'> }}"
    entity = {
        CONF_PLATFORM: platform,
        CONF_NAME: "Legacy",
        CONF_INITIAL_VALUE: "unknown",
        CONF_VALUE_TEMPLATE: legacy_template,
        CONF_AVAILABILITY_TEMPLATE: legacy_template,
        CONF_ICON_TEMPLATE: legacy_template,
        CONF_ATTRIBUTE_TEMPLATES: {"legacy_attribute": legacy_template},
        CONF_EVENT_HOOKS: [
            {
                "trigger": "event",
                "event_type": "legacy_event",
                CONF_VALUE_TEMPLATE: legacy_template,
                CONF_AVAILABILITY_TEMPLATE: legacy_template,
                CONF_ATTRIBUTE_TEMPLATES: {"legacy_hook": legacy_template},
            }
        ],
        CONF_COMMAND_ACTIONS: {
            "legacy_command": {
                "sequence": [
                    {
                        "variables": {"legacy_value": legacy_template},
                    }
                ],
            },
        },
    }
    native_properties = DOMAIN_NATIVE_TEMPLATE_PROPERTIES.get(platform, ())
    if native_properties:
        entity[CONF_NATIVE_TEMPLATES] = {
            native_properties[0]: legacy_template,
        }
    if platform == "device_tracker":
        entity[CONF_POLYGONAL_ZONE] = {
            CONF_POLYGON_TRACKER_RULES: {
                "device_tracker.phone": {
                    "condition_template": legacy_template,
                },
            },
        }

    defaults = _entity_form_defaults("Legacy Device", entity)

    for field_name in (
        CONF_VALUE_TEMPLATE,
        CONF_AVAILABILITY_TEMPLATE,
        CONF_ICON_TEMPLATE,
    ):
        assert defaults[field_name] == "{{ 'active' }}", (platform, field_name)
    assert _yaml_value(defaults[CONF_ATTRIBUTE_TEMPLATES_JSON]) == {
        "legacy_attribute": "{{ 'active' }}",
    }
    event_hook = _yaml_value(defaults[CONF_EVENT_HOOKS_JSON])[0]
    assert event_hook[CONF_VALUE_TEMPLATE] == "{{ 'active' }}"
    assert event_hook[CONF_AVAILABILITY_TEMPLATE] == "{{ 'active' }}"
    assert event_hook[CONF_ATTRIBUTE_TEMPLATES]["legacy_hook"] == "{{ 'active' }}"
    command = _yaml_value(defaults[CONF_COMMAND_ACTIONS_JSON])["legacy_command"]
    assert command["sequence"][0]["variables"]["legacy_value"] == "{{ 'active' }}"
    if native_properties:
        assert defaults[CONF_NATIVE_VALUE_TEMPLATES][native_properties[0]] == (
            "{{ 'active' }}"
        )
    if platform == "device_tracker":
        rules = _yaml_value(defaults[CONF_POLYGON_TRACKER_RULES_JSON])
        assert rules["device_tracker.phone"]["condition_template"] == ("{{ 'active' }}")


def test_json_default_sanitizes_values_that_cannot_be_saved_by_home_assistant():
    result = _yaml_value(
        _json_default(
            {
                "object": object(),
                "set": {"one", "two"},
                "too_large": 10**10000,
                "not_finite": float("nan"),
            }
        )
    )

    assert result["object"].startswith("<object object at ")
    assert sorted(result["set"]) == ["one", "two"]
    assert result["too_large"] is None
    assert result["not_finite"] == "nan"


def test_json_default_normalizes_string_enum_attributes():
    class CameraAttribute(str, Enum):
        MOTION_DETECTION = "motion_detection"

    result = _yaml_value(_json_default({"attribute": CameraAttribute.MOTION_DETECTION}))

    assert result == {"attribute": "motion_detection"}


def test_json_default_normalizes_string_enum_attribute_keys():
    """YAML defaults must not retain StrEnum keys accepted by json.dumps."""

    class VacuumAttribute(str, Enum):
        FAN_SPEED_LIST = "fan_speed_list"

    result = _yaml_value(
        _json_default({VacuumAttribute.FAN_SPEED_LIST: ["quiet", "turbo"]})
    )

    assert result == {"fan_speed_list": ["quiet", "turbo"]}


def test_json_default_normalizes_str_subclass_keys_for_yaml():
    """json accepts str subclasses that PyYAML SafeDumper rejects."""

    class HomeAssistantAttribute(str):
        pass

    result = _yaml_value(_json_default({HomeAssistantAttribute("device_class"): ""}))

    assert result == {"device_class": ""}


def test_literal_template_serializes_nested_enum_values_without_python_repr(hass):
    value = {
        "list": [HVACAction.HEATING],
        "mapping": {"action": HVACAction.COOLING},
        "set": {HVACAction.IDLE},
    }

    template = _literal_template(value)

    assert "<HVACAction" not in template
    assert Template(template, hass).async_render(parse_result=True) == {
        "list": ["heating"],
        "mapping": {"action": "cooling"},
        "set": ["idle"],
    }


@pytest.mark.parametrize("debounce", ["Infinity", True])
def test_build_entity_config_rejects_invalid_event_hook_debounce(debounce):
    with pytest.raises(InvalidJson) as err:
        _build_entity_config(
            _entity_input(
                {
                    CONF_EVENT_HOOKS_JSON: json.dumps(
                        [
                            {
                                "trigger": "event",
                                "event_type": "virtual_layer_update",
                                "debounce": debounce,
                            }
                        ]
                    ),
                }
            )
        )

    assert err.value.field_name == CONF_EVENT_HOOKS_JSON

    with pytest.raises(InvalidDomainOptions):
        _build_entity_config(
            _entity_input(
                {
                    CONF_PLATFORM: "number",
                    CONF_INITIAL_VALUE: "1",
                    CONF_DOMAIN_OPTIONS_JSON: '{"min": "NaN", "max": 100}',
                }
            )
        )


def test_climate_schema_rejects_unknown_hvac_modes():
    from custom_components.virtual_layer.climate import CLIMATE_SCHEMA

    with pytest.raises(vol.Invalid):
        CLIMATE_SCHEMA(
            {
                CONF_NAME: "Invalid climate",
                "hvac_modes": ["off", "removed_mode"],
            }
        )


def test_climate_schema_accepts_persisted_boiler_room_temperature_sensor():
    """Keep legacy and multiple boiler room sensors valid after saving."""
    from custom_components.virtual_layer.climate import CLIMATE_SCHEMA

    config = CLIMATE_SCHEMA(
        {
            CONF_NAME: "Virtual boiler",
            CONF_BOILER_ROOM_TEMPERATURE_ENTITY_ID: [
                "sensor.boiler_room_temperature",
                "sensor.boiler_room_temperature_2",
            ],
        }
    )

    assert config[CONF_BOILER_ROOM_TEMPERATURE_ENTITY_ID] == [
        "sensor.boiler_room_temperature",
        "sensor.boiler_room_temperature_2",
    ]

    legacy = CLIMATE_SCHEMA(
        {
            CONF_NAME: "Legacy virtual boiler",
            CONF_BOILER_ROOM_TEMPERATURE_ENTITY_ID: "sensor.legacy_room_temperature",
        }
    )
    assert legacy[CONF_BOILER_ROOM_TEMPERATURE_ENTITY_ID] == [
        "sensor.legacy_room_temperature"
    ]


def test_build_boiler_climate_averages_selected_room_temperature_sensors():
    """All selected sensors drive the native current-temperature template."""
    _, entity = _build_entity_config(
        _entity_input(
            {
                CONF_PLATFORM: "climate",
                CONF_INITIAL_VALUE: "off",
                CONF_BOILER_ROOM_TEMPERATURE_ENTITY_ID: [
                    "sensor.room_a",
                    "sensor.room_b",
                ],
            }
        )
    )

    assert entity[CONF_BOILER_ROOM_TEMPERATURE_ENTITY_ID] == [
        "sensor.room_a",
        "sensor.room_b",
    ]
    assert Template(
        entity[CONF_NATIVE_TEMPLATES]["current_temperature"],
    ).template == (
        "{% set values = [states('sensor.room_a') | float(none), "
        "states('sensor.room_b') | float(none)] | select('is_number') "
        "| map('float') | list %}{{ (values | average) if values else none }}"
    )
    assert set(entity[CONF_TEMPLATE_SOURCES]) >= {
        "boiler_room_temperature_1",
        "boiler_room_temperature_2",
    }


@pytest.mark.parametrize(
    "domain_options",
    [
        {"support_color": True, "initial_color": [120]},
        {
            "support_effect": True,
            "initial_effect": "removed",
            "initial_effect_list": ["none", "rainbow"],
        },
    ],
)
def test_build_entity_config_rejects_malformed_light_options(domain_options):
    with pytest.raises(InvalidDomainOptions):
        _build_entity_config(
            _entity_input(
                {
                    CONF_PLATFORM: "light",
                    CONF_DOMAIN_OPTIONS_JSON: json.dumps(domain_options),
                }
            )
        )


@pytest.mark.parametrize(
    "domain_options",
    [
        {"battery_level": 101},
        {"activity": "teleporting"},
        {"fan_speed": "turbo", "fan_speed_list": ["normal"]},
    ],
)
def test_build_entity_config_rejects_malformed_vacuum_options(domain_options):
    with pytest.raises(InvalidDomainOptions):
        _build_entity_config(
            _entity_input(
                {
                    CONF_PLATFORM: "vacuum",
                    CONF_DOMAIN_OPTIONS_JSON: json.dumps(domain_options),
                }
            )
        )


def test_build_entity_config_deduplicates_sources_and_rejects_invalid_template_variables():
    _, entity = _build_entity_config(
        _entity_input(
            {
                CONF_SOURCE_ENTITIES_TEXT: "sensor.power, sensor.power\nsensor.door",
                CONF_TEMPLATE_SOURCES_JSON: '{"power": "sensor.power"}',
            }
        )
    )

    assert entity[CONF_SOURCE_ENTITIES] == ["sensor.power", "sensor.door"]

    with pytest.raises(InvalidJson) as err:
        _build_entity_config(
            _entity_input(
                {
                    CONF_TEMPLATE_SOURCES_JSON: '{"not-valid": "sensor.power"}',
                }
            )
        )

    assert err.value.field_name == CONF_TEMPLATE_SOURCES_JSON


def test_entity_template_validation_rejects_invalid_embedded_action_jinja(hass):
    """Action payload templates must be compiled before an entity is saved."""
    with pytest.raises(InvalidTemplate) as err:
        _validate_entity_templates(
            hass,
            {
                CONF_PLATFORM: "switch",
                ATTR_ENTITY_ID: "switch.action_template",
                CONF_COMMAND_ACTIONS: {
                    "turn_on": [
                        {
                            "action": "switch.turn_on",
                            "data": {"note": "{{ an_unclosed_expression"},
                        }
                    ],
                },
            },
        )

    assert err.value.field_name == CONF_COMMAND_ACTIONS_JSON
    assert err.value.template_name == "turn_on[0].data.note"


async def test_async_build_reports_jinja_error_before_platform_schema(hass):
    """Invalid common Jinja must remain attached to its visible form field."""
    form = _entity_input(
        {
            CONF_PLATFORM: "sensor",
            CONF_VALUE_TEMPLATE: "{{ invalid template",
            CONF_DOMAIN_OPTIONS_JSON: {
                "class": "pm25",
                "state_class": "measurement",
                "unit_of_measurement": "μg/m³",
            },
        }
    )

    with pytest.raises(InvalidTemplate) as err:
        await _async_build_entity_config(hass, form)

    assert err.value.field_name == CONF_VALUE_TEMPLATE


@pytest.mark.parametrize("platform", VIRTUAL_ENTITY_DOMAINS)
def test_every_entity_domain_rejects_invalid_common_and_native_templates(
    hass, platform
):
    """Every advertised domain uses the same pre-save Jinja validation path."""
    entity_id = f"{platform}.template_validation"
    with pytest.raises(InvalidTemplate) as common_error:
        _validate_entity_templates(
            hass,
            {
                CONF_PLATFORM: platform,
                ATTR_ENTITY_ID: entity_id,
                CONF_VALUE_TEMPLATE: "{{ missing_closing_delimiter",
            },
        )
    assert common_error.value.field_name == CONF_VALUE_TEMPLATE

    native_properties = DOMAIN_NATIVE_TEMPLATE_PROPERTIES.get(platform, ())
    if native_properties:
        property_name = native_properties[0]
        with pytest.raises(InvalidTemplate) as native_error:
            _validate_entity_templates(
                hass,
                {
                    CONF_PLATFORM: platform,
                    ATTR_ENTITY_ID: entity_id,
                    CONF_NATIVE_TEMPLATES: {
                        property_name: "{% if true %}",
                    },
                },
            )
        assert native_error.value.template_name == property_name


def test_build_entity_config_rejects_duplicate_yaml_mapping_keys():
    with pytest.raises(InvalidJson) as err:
        _build_entity_config(
            _entity_input(
                {
                    CONF_ATTRIBUTES_JSON: "device_class: temperature\ndevice_class: humidity",
                }
            )
        )

    assert err.value.field_name == CONF_ATTRIBUTES_JSON


def test_build_entity_config_normalizes_attribute_names_and_rejects_bad_templates():
    _, entity = _build_entity_config(
        _entity_input(
            {
                CONF_ATTRIBUTES_JSON: '{" summary ": "ready"}',
                CONF_ATTRIBUTE_TEMPLATES_JSON: (
                    '{" detail ": "{{ states(\\"sensor.detail\\") }}"}'
                ),
            }
        )
    )

    assert entity[CONF_ATTRIBUTES] == {"summary": "ready"}
    assert entity[CONF_ATTRIBUTE_TEMPLATES] == {
        "detail": '{{ states("sensor.detail") }}',
    }

    _, cleaned = _build_entity_config(
        _entity_input(
            {
                CONF_ATTRIBUTES_JSON: ('{"restored": true, "vendor": "kept"}'),
                CONF_ATTRIBUTE_SOURCES_JSON: (
                    '{"access_token": "camera.source.access_token", '
                    '"battery": "sensor.source.battery_level"}'
                ),
                CONF_ATTRIBUTE_TEMPLATES_JSON: (
                    '{"entity_picture": "{{ <legacy-picture> }}", '
                    '"detail": "{{ states(\\"sensor.detail\\") }}"}'
                ),
            }
        )
    )
    assert cleaned[CONF_ATTRIBUTES] == {"vendor": "kept"}
    assert set(cleaned[CONF_ATTRIBUTE_SOURCES]) == {"battery"}
    assert cleaned[CONF_ATTRIBUTE_TEMPLATES] == {
        "detail": '{{ states("sensor.detail") }}',
    }

    for field_name, payload in (
        (CONF_ATTRIBUTE_TEMPLATES_JSON, '{"detail": 42}'),
        (CONF_ATTRIBUTES_JSON, '{"name": 1, " name ": 2}'),
        (CONF_TEMPLATE_SOURCES_JSON, '{"power": "sensor.a", " power ": "sensor.b"}'),
        (
            CONF_ATTRIBUTE_SOURCES_JSON,
            '{"power": "sensor.a.state", " power ": "sensor.b.state"}',
        ),
    ):
        with pytest.raises(InvalidJson) as err:
            _build_entity_config(_entity_input({field_name: payload}))
        assert err.value.field_name == field_name


def test_build_entity_config_rejects_non_string_event_attribute_templates():
    with pytest.raises(InvalidJson) as err:
        _build_entity_config(
            _entity_input(
                {
                    CONF_EVENT_HOOKS_JSON: json.dumps(
                        [
                            {
                                "trigger": "event",
                                "event_type": "virtual_layer_update",
                                "attribute_templates": {"value": {"not": "jinja"}},
                            }
                        ]
                    ),
                }
            )
        )

    assert err.value.field_name == CONF_EVENT_HOOKS_JSON

    with pytest.raises(InvalidJson) as err:
        _build_entity_config(
            _entity_input(
                {
                    CONF_ATTRIBUTES_JSON: '{"available": false}',
                }
            )
        )

    assert err.value.field_name == CONF_ATTRIBUTES_JSON

    with pytest.raises(InvalidJson) as err:
        _build_entity_config(
            _entity_input(
                {
                    CONF_TEMPLATE_SOURCES_JSON: '{"none": "sensor.power"}',
                }
            )
        )

    assert err.value.field_name == CONF_TEMPLATE_SOURCES_JSON


def test_reference_entity_defaults_avoids_jinja_reserved_source_variable_names(hass):
    entity_ids = [
        "sensor.none",
        "sensor.true",
        "sensor.states",
        "sensor.state_attr",
        "sensor.this",
        "sensor.trigger",
        "sensor.namespace",
    ]
    for index, entity_id in enumerate(entity_ids):
        hass.states.async_set(entity_id, f"value-{index}")

    defaults = _reference_entity_defaults(hass, entity_ids)

    template_sources = _yaml_value(defaults[CONF_TEMPLATE_SOURCES_JSON])
    assert template_sources == {
        "source_none": "sensor.none",
        "source_true": "sensor.true",
        "source_states": "sensor.states",
        "source_state_attr": "sensor.state_attr",
        "source_this": "sensor.this",
        "source_trigger": "sensor.trigger",
        "source_namespace": "sensor.namespace",
    }
    assert "values | join('')" in defaults[CONF_VALUE_TEMPLATE]
    assert "source_none, source_true, source_states" in defaults[CONF_VALUE_TEMPLATE]
    variables = {
        name: hass.states.get(entity_id).state
        for name, entity_id in template_sources.items()
    }
    assert Template(defaults[CONF_VALUE_TEMPLATE], hass).async_render(
        variables=variables,
        parse_result=False,
    ) == "".join(f"value-{index}" for index in range(len(entity_ids)))
    assert (
        Template(defaults[CONF_AVAILABILITY_TEMPLATE], hass).async_render(
            variables=variables,
            parse_result=True,
        )
        is True
    )


def test_build_entity_config_preserves_domain_options_and_normalizes_climate_default():
    _, entity = _build_entity_config(
        _entity_input(
            {
                CONF_PLATFORM: "climate",
                CONF_INITIAL_VALUE: "unknown",
                CONF_DOMAIN_OPTIONS_JSON: '{"hvac_modes": ["off", "heat"], "target_temperature": 21}',
            }
        )
    )

    assert entity[CONF_INITIAL_VALUE] == "off"
    assert entity["hvac_modes"] == ["off", "heat"]
    assert entity["target_temperature"] == 21


def test_climate_mode_fields_override_or_clear_advanced_json_values():
    _, overridden = _build_entity_config(
        _entity_input(
            {
                CONF_PLATFORM: "climate",
                CONF_INITIAL_VALUE: "cool",
                CONF_DOMAIN_OPTIONS_JSON: json.dumps(
                    {
                        "hvac_modes": ["off", "cool"],
                        "fan_modes": ["old"],
                        "fan_mode": "old",
                    }
                ),
                "fan_modes": ["auto", "turbo"],
                "fan_mode": "auto",
            }
        )
    )
    assert overridden["fan_modes"] == ["auto", "turbo"]
    assert overridden["fan_mode"] == "auto"

    _, cleared = _build_entity_config(
        _entity_input(
            {
                CONF_PLATFORM: "climate",
                CONF_INITIAL_VALUE: "cool",
                CONF_DOMAIN_OPTIONS_JSON: json.dumps(
                    {
                        "hvac_modes": ["off", "cool"],
                        "fan_modes": ["old"],
                        "fan_mode": "old",
                    }
                ),
                "fan_modes": [],
                "fan_mode": "",
            }
        )
    )
    assert cleared["fan_modes"] == []
    assert "fan_mode" not in cleared


@pytest.mark.parametrize(
    "overrides",
    [
        {
            CONF_INITIAL_VALUE: "cool",
            "hvac_modes": [],
        },
        {
            CONF_INITIAL_VALUE: "cool",
            "hvac_modes": ["off", "cool"],
            "fan_modes": ["auto"],
            "fan_mode": "turbo",
        },
        {
            CONF_INITIAL_VALUE: "cool",
            "hvac_modes": ["off", "cool", "cool"],
        },
        {
            CONF_INITIAL_VALUE: "cool",
            "hvac_modes": ["off", "cool"],
            "preset_modes": ["none", ""],
        },
    ],
)
def test_build_entity_config_rejects_invalid_climate_mode_relationships(overrides):
    with pytest.raises(InvalidDomainOptions):
        _build_entity_config(
            _entity_input(
                {
                    CONF_PLATFORM: "climate",
                    **overrides,
                }
            )
        )


def test_reference_climate_promotes_native_modes_and_temperature_options(hass):
    hass.states.async_set(
        "climate.living_room",
        "cool",
        {
            ATTR_FRIENDLY_NAME: "Living Room AC",
            "current_temperature": 24.0,
            "fan_mode": "auto",
            "fan_modes": ["medium", "high", "turbo", "auto"],
            "hvac_modes": ["off", "cool", "dry", "fan_only"],
            "max_temp": 30.0,
            "min_temp": 18.0,
            "preset_mode": "none",
            "preset_modes": ["none", "sleep", "quiet", "speed", "ai_comfort"],
            "supported_features": 441,
            "swing_mode": None,
            "swing_modes": [],
            "target_temp_step": 1.0,
            "temperature": 23.0,
            "vendor_attribute": "preserved",
        },
    )

    defaults = _reference_entity_defaults(hass, ["climate.living_room"])

    assert defaults[CONF_PLATFORM] == "climate"
    assert defaults[CONF_INITIAL_VALUE] == "off"
    assert defaults["current_temperature"] == 24.0
    assert defaults["max_temp"] == 30.0
    assert defaults["min_temp"] == 18.0
    assert defaults["target_temperature"] == 23.0
    assert defaults["target_temperature_step"] == 1.0
    assert CONF_DOMAIN_OPTIONS_JSON not in defaults
    assert defaults["hvac_modes"] == ["off", "cool", "dry", "fan_only"]
    assert defaults["fan_mode"] == "auto"
    assert defaults["fan_modes"] == ["medium", "high", "turbo", "auto"]
    assert defaults["preset_mode"] == "none"
    assert defaults["preset_modes"] == [
        "none",
        "sleep",
        "quiet",
        "speed",
        "ai_comfort",
    ]
    assert defaults["swing_modes"] == []
    native_templates = defaults[CONF_NATIVE_VALUE_TEMPLATES]
    assert native_templates["hvac_mode"] == "{{ states('climate.living_room') }}"
    assert Template(native_templates["hvac_modes"], hass).async_render(
        parse_result=True
    ) == ["off", "cool", "dry", "fan_only"]
    target_template = native_templates["target_temperature"]
    assert Template(target_template, hass).async_render(parse_result=True) == 23.0
    source_attributes = dict(hass.states.get("climate.living_room").attributes)
    source_attributes["temperature"] = None
    hass.states.async_set("climate.living_room", "cool", source_attributes)
    assert Template(target_template, hass).async_render(parse_result=True) == 23.0
    assert _yaml_value(defaults[CONF_ATTRIBUTES_JSON]) == {
        "vendor_attribute": "preserved",
    }
    command_actions = _yaml_value(defaults[CONF_COMMAND_ACTIONS_JSON])
    assert set(command_actions) == {
        "set_fan_mode",
        "set_hvac_mode",
        "set_preset_mode",
        "set_temperature",
        "turn_off",
        "turn_on",
    }
    assert command_actions["set_fan_mode"][0]["choose"][0]["sequence"] == [
        {
            "action": "climate.set_fan_mode",
            "data": "{{ dict(command_data) }}",
            "target": {ATTR_ENTITY_ID: "climate.living_room"},
        }
    ]
    assert command_actions["set_hvac_mode"][0]["choose"][0]["sequence"] == [
        {
            "action": "climate.set_hvac_mode",
            "data": "{{ dict(command_data) }}",
            "target": {ATTR_ENTITY_ID: "climate.living_room"},
        }
    ]
    assert "set_swing_mode" not in command_actions

    _, entity = _build_entity_config(_entity_input(defaults))
    assert entity["fan_modes"] == ["medium", "high", "turbo", "auto"]
    assert entity["preset_modes"] == [
        "none",
        "sleep",
        "quiet",
        "speed",
        "ai_comfort",
    ]
    assert entity["target_temperature"] == 23.0
    assert entity["target_temperature_step"] == 1.0
    assert "supported_features" not in entity[CONF_ATTRIBUTES]


def test_reference_heating_only_climate_builds_heat_off_boiler_helper(hass):
    hass.states.async_set(
        "climate.boiler",
        "heat",
        {
            ATTR_FRIENDLY_NAME: "Boiler",
            "current_temperature": 29.0,
            "temperature": 26.0,
            "hvac_modes": ["auto", "heat", "fan_only", "off"],
            "min_temp": 10.0,
            "max_temp": 35.0,
        },
    )
    defaults = _reference_entity_defaults(hass, ["climate.boiler"])

    assert defaults[CONF_PLATFORM] == "climate"
    assert defaults[CONF_INITIAL_VALUE] == "off"
    assert defaults["hvac_modes"] == ["off", "heat"]
    assert defaults[CONF_VALUE_TEMPLATE] == (
        "{{ 'heat' if states('climate.boiler') == 'heat' else 'off' }}"
    )
    assert defaults[CONF_NATIVE_VALUE_TEMPLATES]["hvac_modes"] == (
        "{{ ['off', 'heat'] }}"
    )
    assert (
        defaults[CONF_NATIVE_VALUE_TEMPLATES]["hvac_mode"]
        == (defaults[CONF_VALUE_TEMPLATE])
    )
    actions = _yaml_value(defaults[CONF_COMMAND_ACTIONS_JSON])
    assert set(actions) == {
        "set_hvac_mode",
        "set_temperature",
        "turn_off",
        "turn_on",
    }
    assert actions["turn_off"] == [
        {
            "action": "climate.set_hvac_mode",
            "data": {"hvac_mode": "fan_only"},
            "target": {ATTR_ENTITY_ID: "climate.boiler"},
        }
    ]
    assert all(
        action.get("target", {}).get(ATTR_ENTITY_ID) != "switch.hot_water"
        for sequence in (actions["turn_on"], actions["turn_off"])
        for action in sequence
    )
    assert CONF_COMMAND_ACTIONS_JSON not in _without_template_helpers(defaults)


@pytest.mark.parametrize(
    ("source_modes", "expected_standby_mode"),
    [
        (["off", "heat", "fan_only", "auto"], "fan_only"),
        (["off", "heat", "fan_only"], "fan_only"),
        (["off", "heat"], "off"),
    ],
)
def test_boiler_standby_helper_prefers_fan_only_with_safe_fallbacks(
    hass, source_modes, expected_standby_mode
):
    """Use fan_only for boiler standby without breaking source contracts."""
    hass.states.async_set(
        "climate.boiler",
        "heat",
        {"hvac_modes": source_modes, "temperature": 48},
    )

    defaults = _reference_entity_defaults(hass, ["climate.boiler"])
    actions = _yaml_value(defaults[CONF_COMMAND_ACTIONS_JSON])

    assert actions["turn_off"] == [
        {
            "action": "climate.set_hvac_mode",
            "data": {"hvac_mode": expected_standby_mode},
            "target": {ATTR_ENTITY_ID: "climate.boiler"},
        }
    ]


def test_boiler_temperature_calibration_helper_maps_before_source_clamp(hass):
    """The config-flow formula must alter only the boiler setpoint action."""
    hass.states.async_set(
        "climate.boiler",
        "heat",
        {
            "hvac_modes": ["off", "heat", "fan_only"],
            "min_temp": 0,
            "max_temp": 80,
            "target_temp_step": 1,
            "temperature": 48,
        },
    )
    calibration = "{{ 35 + ((temperature | float(0) - 18) * 3) }}"
    defaults = _reference_entity_defaults(
        hass,
        ["climate.boiler"],
        boiler_temperature_calibration_template=calibration,
        boiler_temperature_calibration_enabled=True,
    )

    assert defaults[CONF_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE] == calibration
    actions = _parse_command_actions(defaults[CONF_COMMAND_ACTIONS_JSON], "climate")
    sequence = actions["set_temperature"][0]["choose"][0]["sequence"]
    data_template = Template(sequence[0]["data"], hass)
    command_data = data_template.async_render(
        {
            "temperature": 20,
            "command_data": {"temperature": 20},
        },
        parse_result=True,
    )
    assert command_data["temperature"] == 41


def test_boiler_calibration_keeps_room_target_when_source_reports_water_target(hass):
    """A 27°C room request remains 27°C after a boiler reports 52°C water."""
    hass.states.async_set("climate.boiler", "heat", {"temperature": 52})

    target_template = Template(
        _boiler_target_temperature_template(
            "climate.boiler", "{{ temperature | float(0) + 25 }}"
        ),
        hass,
    )

    assert target_template.async_render({"this": None}, parse_result=True) == 27.0


def test_new_boiler_defaults_pass_through_temperature_until_conversion_is_selected(hass):
    """A new boiler must not generate a room-to-water adjustment by default."""
    hass.states.async_set(
        "climate.boiler",
        "heat",
        {
            "hvac_modes": ["off", "heat", "fan_only"],
            "min_temp": 0,
            "max_temp": 80,
            "target_temp_step": 1,
            "temperature": 48,
        },
    )

    defaults = _reference_entity_defaults(hass, ["climate.boiler"])

    assert defaults[bc.CALIBRATION_ENABLED] is False
    assert _boiler_temperature_calibration_schema()({
        bc.CALIBRATION_ENABLED: False
    })[bc.CALIBRATION_ENABLED] is False
    native_templates = defaults[CONF_NATIVE_VALUE_TEMPLATES]
    assert Template(native_templates["target_temperature"], hass).async_render(
        parse_result=True
    ) == 48
    assert Template(native_templates["min_temp"], hass).async_render(
        parse_result=True
    ) == 0
    actions = _parse_command_actions(defaults[CONF_COMMAND_ACTIONS_JSON], "climate")
    sequence = actions["set_temperature"][0]["choose"][0]["sequence"]
    command_data = Template(sequence[0]["data"], hass).async_render(
        {"temperature": 27, "command_data": {"temperature": 27}},
        parse_result=True,
    )
    assert command_data["temperature"] == 27


def test_boiler_calibration_edit_default_replaces_only_legacy_direct_formula():
    """Editing proposes recovery without replacing an explicit calibration."""
    assert (
        _boiler_calibration_form_default(
            LEGACY_DIRECT_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE
        )
        == DEFAULT_BOILER_TEMPERATURE_CALIBRATION_TEMPLATE
    )
    custom_formula = "{{ temperature | float(0) + 5 }}"
    assert _boiler_calibration_form_default(custom_formula) == custom_formula


@pytest.mark.parametrize(
    ("room_temperature", "water_temperature"),
    ((25, 40), (27, 43), (30, 48), (33, 52)),
)
def test_default_boiler_temperature_calibration_maps_room_to_water(
    hass, room_temperature, water_temperature
):
    """The boiler helper's default follows the documented room/water anchors."""
    hass.states.async_set(
        "climate.boiler",
        "heat",
        {
            "hvac_modes": ["off", "heat", "fan_only"],
            "min_temp": 0,
            "max_temp": 80,
            "target_temp_step": 1,
            "temperature": 48,
        },
    )
    hass.states.async_set(
        "climate.virtual_boiler",
        "heat",
        {"current_temperature": room_temperature},
    )

    defaults = _reference_entity_defaults(
        hass, ["climate.boiler"], boiler_temperature_calibration_enabled=True
    )
    actions = _parse_command_actions(defaults[CONF_COMMAND_ACTIONS_JSON], "climate")
    sequence = actions["set_temperature"][0]["choose"][0]["sequence"]
    command_data = Template(sequence[0]["data"], hass).async_render(
        {
            "temperature": room_temperature,
            "command_data": {"temperature": room_temperature},
            "entity_id": "climate.virtual_boiler",
        },
        parse_result=True,
    )

    assert command_data["temperature"] == water_temperature


def test_default_boiler_temperature_calibration_is_not_room_temperature_dependent(hass):
    """A room request has one deterministic boiler-water target."""
    hass.states.async_set(
        "climate.boiler",
        "heat",
        {
            "hvac_modes": ["off", "heat", "fan_only"],
            "min_temp": 0,
            "max_temp": 80,
            "target_temp_step": 1,
            "temperature": 48,
        },
    )
    hass.states.async_set(
        "climate.virtual_boiler", "heat", {"current_temperature": 22}
    )

    defaults = _reference_entity_defaults(
        hass, ["climate.boiler"], boiler_temperature_calibration_enabled=True
    )
    actions = _parse_command_actions(defaults[CONF_COMMAND_ACTIONS_JSON], "climate")
    sequence = actions["set_temperature"][0]["choose"][0]["sequence"]
    command_data = Template(sequence[0]["data"], hass).async_render(
        {
            "temperature": 27,
            "command_data": {"temperature": 27},
            "entity_id": "climate.virtual_boiler",
        },
        parse_result=True,
    )

    assert command_data["temperature"] == 43


def test_reference_virtual_boiler_off_does_not_send_unsupported_fan_only(hass):
    """A nested virtual boiler must retain its own valid off command."""
    hass.states.async_set(
        "climate.virtual_boiler",
        "off",
        {"hvac_modes": ["off", "heat"], "temperature": 48},
    )

    defaults = _reference_entity_defaults(hass, ["climate.virtual_boiler"])

    assert _yaml_value(defaults[CONF_COMMAND_ACTIONS_JSON])["turn_off"] == [
        {
            "action": "climate.set_hvac_mode",
            "data": {"hvac_mode": "off"},
            "target": {ATTR_ENTITY_ID: "climate.virtual_boiler"},
        }
    ]


def test_climate_entity_form_exposes_temperature_step_and_jinja_native_controls():
    schema = _entity_schema(
        {
            CONF_PLATFORM: "climate",
            "hvac_modes": ["off", "cool"],
            "fan_modes": ["auto", "turbo"],
            "fan_mode": "auto",
            "preset_modes": ["none", "sleep"],
            "preset_mode": "none",
            "swing_modes": ["off", "vertical"],
            "swing_mode": "off",
            "swing_horizontal_modes": ["off", "horizontal"],
            "swing_horizontal_mode": "off",
        }
    )
    outer = {marker.schema: validator for marker, validator in schema.schema.items()}
    domain_validators = _section_validators(schema, CONF_DOMAIN_SETTINGS)
    from custom_components.virtual_layer import boiler_control as bc

    assert set(domain_validators) == {
        CONF_BOILER_ROOM_TEMPERATURE_ENTITY_ID,
        "boiler_dynamic_control",
        "boiler_dynamic_template",
        *bc.FLOOR_DEFAULTS,
        *sc.OPTION_KEYS,
    }
    assert isinstance(
        domain_validators[CONF_BOILER_ROOM_TEMPERATURE_ENTITY_ID],
        selector.EntitySelector,
    )
    assert domain_validators[CONF_BOILER_ROOM_TEMPERATURE_ENTITY_ID].config[
        "multiple"
    ]
    validators = _section_validators(schema, CONF_NATIVE_VALUE_TEMPLATES)
    assert set(validators) == set(CLIMATE_NATIVE_TEMPLATE_PROPERTIES)
    assert all(
        isinstance(value, selector.TemplateSelector) for value in validators.values()
    )

    submitted = schema({})[CONF_NATIVE_VALUE_TEMPLATES]
    assert submitted["hvac_modes"] == "{{ ['off', 'cool'] }}"
    assert submitted["fan_modes"] == "{{ ['auto', 'turbo'] }}"
    assert submitted["fan_mode"] == "{{ 'auto' }}"
    assert all(
        submitted[property_name] for property_name in CLIMATE_NATIVE_TEMPLATE_PROPERTIES
    )


def test_camera_entity_form_exposes_h264_stream_source_as_native_value():
    """Expose the Home Assistant H.264/RTSP input where users expect it."""
    schema = _entity_schema({CONF_PLATFORM: "camera"})
    outer = {marker.schema: validator for marker, validator in schema.schema.items()}
    native_section = outer[CONF_NATIVE_VALUE_TEMPLATES]
    validators = _section_validators(schema, CONF_NATIVE_VALUE_TEMPLATES)

    assert "stream_source" in validators
    assert isinstance(validators["stream_source"], selector.TemplateSelector)
    assert native_section.options["collapsed"] is False

    form_values = schema({})
    form_values[CONF_NATIVE_VALUE_TEMPLATES]["stream_source"] = (
        "{{ 'rtsp://camera.example.test/h264' }}"
    )
    _, entity = _build_entity_config(form_values)

    assert entity[CONF_NATIVE_TEMPLATES]["stream_source"] == (
        "{{ 'rtsp://camera.example.test/h264' }}"
    )


def test_climate_entity_form_does_not_offer_fractional_temperature_steps():
    form_values = _entity_schema({CONF_PLATFORM: "climate"})({})
    assert CONF_CLIMATE_TEMPERATURE_STEP_INPUT not in form_values[CONF_DOMAIN_SETTINGS]


def test_saving_climate_removes_legacy_matter_half_degree_step():
    form_values = _entity_schema({CONF_PLATFORM: "climate"})({})
    form_values[CONF_NATIVE_TEMPLATES_JSON] = {
        "target_temperature_step": "{{ 0.5 }}",
    }
    form_values[CONF_DOMAIN_OPTIONS_JSON] = {"target_temperature_step": 0.5}
    _, entity = _build_entity_config(form_values)
    assert "target_temperature_step" not in entity.get(CONF_NATIVE_TEMPLATES, {})
    assert "target_temperature_step" not in entity


def test_build_climate_config_uses_all_native_hvac_fields():
    _, entity = _build_entity_config(
        _entity_input(
            {
                CONF_PLATFORM: "climate",
                CONF_INITIAL_VALUE: "cool",
                "hvac_modes": ["off", "cool", "dry", "fan_only"],
                "fan_modes": ["auto", "turbo"],
                "fan_mode": "auto",
                "preset_modes": ["none", "sleep"],
                "preset_mode": "none",
                "swing_modes": ["off", "vertical"],
                "swing_mode": "off",
                "swing_horizontal_modes": ["left", "right"],
                "swing_horizontal_mode": "left",
                "current_temperature": 24,
                "target_temperature": 23,
                "min_temp": 18,
                "max_temp": 30,
                "target_temperature_step": 1,
                "current_humidity": 55,
                "target_humidity": 50,
                "min_humidity": 30,
                "max_humidity": 80,
                "target_humidity_step": 1,
                "hvac_action": "cooling",
                "temperature_unit": "°C",
            }
        )
    )

    assert entity["hvac_modes"] == ["off", "cool", "dry", "fan_only"]
    assert entity["fan_modes"] == ["auto", "turbo"]
    assert entity["preset_modes"] == ["none", "sleep"]
    assert entity["swing_modes"] == ["off", "vertical"]
    assert entity["swing_horizontal_modes"] == ["left", "right"]
    assert entity["current_temperature"] == 24
    assert entity["target_temperature"] == 23
    assert entity["target_humidity"] == 50
    assert entity["hvac_action"] == "cooling"
    assert entity["temperature_unit"] == "°C"


@pytest.mark.parametrize(
    "options",
    [
        {"min_temp": 30, "max_temp": 20},
        {"min_humidity": 70, "max_humidity": 30},
        {"min_temp": 10, "max_temp": 30, "target_temperature": 31},
        {
            "min_temp": 10,
            "max_temp": 30,
            "target_temperature_low": 25,
            "target_temperature_high": 20,
        },
        {"temperature_unit": "rankine"},
        {"hvac_action": "teleporting"},
    ],
)
def test_build_entity_config_rejects_invalid_climate_scalar_options(options):
    with pytest.raises(InvalidDomainOptions):
        _build_entity_config(
            _entity_input(
                {
                    CONF_PLATFORM: "climate",
                    CONF_INITIAL_VALUE: "off",
                    "hvac_modes": ["off", "cool"],
                    **options,
                }
            )
        )


def test_humidifier_entity_form_migrates_static_values_to_jinja_controls():
    form = _entity_schema(
        {
            CONF_PLATFORM: "humidifier",
            "class": "dehumidifier",
            "action": "drying",
            "current_humidity": 65,
            "min_humidity": 30,
            "max_humidity": 80,
            "target_humidity": 50,
            "target_humidity_step": 1,
            "modes": ["auto", "sleep"],
            "mode": "auto",
        }
    )
    outer = {marker.schema: validator for marker, validator in form.schema.items()}
    assert CONF_DOMAIN_SETTINGS not in outer
    templates = form({})[CONF_NATIVE_VALUE_TEMPLATES]
    assert templates["device_class"] == "{{ 'dehumidifier' }}"
    assert templates["available_modes"] == "{{ ['auto', 'sleep'] }}"
    assert templates["mode"] == "{{ 'auto' }}"
    assert all(templates[name] for name in HUMIDIFIER_NATIVE_TEMPLATE_PROPERTIES)

    _, entity = _build_entity_config(
        _entity_input(
            {
                CONF_PLATFORM: "humidifier",
                CONF_INITIAL_VALUE: "on",
                "class": "dehumidifier",
                "action": "drying",
                "current_humidity": 65,
                "min_humidity": 30,
                "max_humidity": 80,
                "target_humidity": 50,
                "target_humidity_step": 1,
                "modes": ["auto", "sleep"],
                "mode": "auto",
            }
        )
    )
    assert entity["class"] == "dehumidifier"
    assert entity["action"] == "drying"
    assert entity["target_humidity"] == 50
    assert entity["modes"] == ["auto", "sleep"]
    assert entity["mode"] == "auto"


def test_humidifier_entity_form_defaults_to_35_70_range_and_five_percent_step():
    """New humidifiers expose editable, safe setpoint defaults in the UI."""
    form = _entity_schema({CONF_PLATFORM: "humidifier"})

    templates = form({})[CONF_NATIVE_VALUE_TEMPLATES]

    assert templates["min_humidity"] == "{{ 35 }}"
    assert templates["max_humidity"] == "{{ 70 }}"
    assert templates["target_humidity_step"] == "{{ 5 }}"


@pytest.mark.parametrize(
    "options",
    [
        {CONF_INITIAL_VALUE: "idle"},
        {"min_humidity": 80, "max_humidity": 30},
        {"min_humidity": 30, "max_humidity": 80, "target_humidity": 90},
        {"target_humidity_step": 0},
        {"current_humidity": -1},
        {"current_humidity": 101},
        {"modes": ["auto", "auto"]},
        {"modes": ["auto"], "mode": "sleep"},
        {"action": "cooling"},
    ],
)
def test_build_entity_config_rejects_invalid_humidifier_options(options):
    with pytest.raises(InvalidDomainOptions):
        _build_entity_config(
            _entity_input(
                {
                    CONF_PLATFORM: "humidifier",
                    CONF_INITIAL_VALUE: "off",
                    **options,
                }
            )
        )


def test_fan_entity_form_migrates_static_values_to_jinja_controls():
    schema = _entity_schema(
        {
            CONF_PLATFORM: "fan",
            "speed_count": 4,
            "oscillate": True,
            "direction": True,
            "modes": ["eco", "boost"],
            "percentage": 25,
            "preset_mode": "eco",
            "oscillating": True,
            "current_direction": "reverse",
        }
    )
    outer = {marker.schema: validator for marker, validator in schema.schema.items()}
    assert CONF_DOMAIN_SETTINGS not in outer
    templates = schema({})[CONF_NATIVE_VALUE_TEMPLATES]
    assert templates["speed_count"] == "{{ 4 }}"
    assert templates["preset_modes"] == "{{ ['eco', 'boost'] }}"
    assert templates["preset_mode"] == "{{ 'eco' }}"
    assert templates["current_direction"] == "{{ 'reverse' }}"
    assert all(templates[name] for name in FAN_NATIVE_TEMPLATE_PROPERTIES)


def test_build_fan_config_uses_native_fields_and_normalizes_default_state():
    _, entity = _build_entity_config(
        _entity_input(
            {
                CONF_PLATFORM: "fan",
                CONF_INITIAL_VALUE: "unknown",
                CONF_DOMAIN_OPTIONS_JSON: json.dumps(
                    {"speed_count": 2, "modes": ["old"]}
                ),
                "speed_count": 4,
                "oscillate": True,
                "direction": True,
                "modes": ["eco", "boost"],
                "percentage": 25,
                "preset_mode": "eco",
                "oscillating": True,
                "current_direction": "reverse",
            }
        )
    )

    assert entity[CONF_INITIAL_VALUE] == "off"
    assert entity["speed_count"] == 4
    assert entity["modes"] == ["eco", "boost"]
    assert entity["percentage"] == 25
    assert entity["preset_mode"] == "eco"
    assert entity["oscillate"] is True
    assert entity["oscillating"] is True
    assert entity["direction"] is True
    assert entity["current_direction"] == "reverse"


def test_build_default_fan_form_accepts_disabled_optional_features():
    _, entity = _build_entity_config(
        _entity_input(
            {
                CONF_PLATFORM: "fan",
                CONF_INITIAL_VALUE: "unknown",
                "speed_count": 0,
                "oscillate": False,
                "direction": False,
                "modes": [],
                "oscillating": False,
            }
        )
    )

    assert entity[CONF_INITIAL_VALUE] == "off"
    assert entity["oscillate"] is False
    assert entity["oscillating"] is False


@pytest.mark.parametrize(
    "fan_options",
    [
        {CONF_INITIAL_VALUE: "idle"},
        {"modes": ["eco", "eco"]},
        {"modes": ["eco", ""]},
        {"modes": ["eco"], "preset_mode": "boost"},
        {"direction": False, "current_direction": "reverse"},
        {"oscillate": False, "oscillating": True},
    ],
)
def test_build_entity_config_rejects_invalid_fan_feature_relationships(fan_options):
    with pytest.raises(InvalidDomainOptions):
        _build_entity_config(
            _entity_input(
                {
                    CONF_PLATFORM: "fan",
                    CONF_INITIAL_VALUE: "off",
                    **fan_options,
                }
            )
        )


def test_reference_fan_promotes_native_speed_preset_and_motion_options(hass):
    hass.states.async_set(
        "fan.bedroom",
        "on",
        {
            ATTR_FRIENDLY_NAME: "Bedroom Fan",
            "percentage": 50,
            "percentage_step": 25.0,
            "preset_mode": "eco",
            "preset_modes": ["eco", "boost"],
            "oscillating": True,
            "direction": "reverse",
            "supported_features": 15,
            "vendor": "kept",
        },
    )

    defaults = _reference_entity_defaults(hass, ["fan.bedroom"])
    assert defaults[CONF_PLATFORM] == "fan"
    assert defaults["speed_count"] == 4
    assert defaults["modes"] == ["eco", "boost"]
    assert defaults["percentage"] == 50
    assert defaults["preset_mode"] == "eco"
    assert defaults["oscillate"] is True
    assert defaults["oscillating"] is True
    assert defaults["direction"] is True
    assert defaults["current_direction"] == "reverse"
    assert _yaml_value(defaults[CONF_ATTRIBUTES_JSON]) == {"vendor": "kept"}
    command_actions = _yaml_value(defaults[CONF_COMMAND_ACTIONS_JSON])
    assert set(command_actions) == {
        "oscillate",
        "set_direction",
        "set_percentage",
        "set_preset_mode",
        "turn_off",
        "turn_on",
    }
    percentage_action = command_actions["set_percentage"][0]
    assert percentage_action["action"] == "fan.set_percentage"
    assert percentage_action["target"] == {ATTR_ENTITY_ID: "fan.bedroom"}
    assert "percentage_step" in percentage_action["data"]


@pytest.mark.parametrize(
    ("requested", "expected"),
    [(0, 0), (1, 20), (29, 20), (30, 40), (91, 100)],
)
def test_fan_source_command_fixer_rounds_to_nearest_speed_step(
    hass,
    requested,
    expected,
):
    hass.states.async_set("fan.matter", "on", {"percentage_step": 20})
    helper = _source_command_data_template(
        "fan",
        "set_percentage",
        "fan.matter",
    )

    assert Template(helper, hass).async_render(
        variables={"command_data": {"percentage": requested}},
        parse_result=True,
    ) == {"percentage": expected}


def test_numeric_source_command_fixer_clamps_and_rounds_to_advertised_grid(hass):
    hass.states.async_set(
        "number.matter",
        "10",
        {"min": 10, "max": 20, "step": 2.5},
    )
    helper = _source_command_data_template(
        "number",
        "set_native_value",
        "number.matter",
    )

    assert Template(helper, hass).async_render(
        variables={"command_data": {"value": 14, "vendor": "kept"}},
        parse_result=True,
    ) == {"value": 15.0, "vendor": "kept"}


def test_fan_turn_on_source_fixer_preserves_optional_percentage(hass):
    hass.states.async_set("fan.matter", "off", {"percentage_step": 20})
    helper = _source_command_data_template("fan", "turn_on", "fan.matter")
    template = Template(helper, hass)

    assert (
        template.async_render(
            variables={"command_data": {}},
            parse_result=True,
        )
        == {}
    )
    assert template.async_render(
        variables={"command_data": {"percentage": 51}},
        parse_result=True,
    ) == {"percentage": 60}


def test_camera_motion_actions_do_not_require_on_off_support(hass):
    hass.states.async_set(
        "camera.motion_only",
        "idle",
        {"supported_features": 0, "motion_detection": True},
    )

    defaults = _reference_entity_defaults(hass, ["camera.motion_only"])
    command_actions = _yaml_value(defaults[CONF_COMMAND_ACTIONS_JSON])

    assert "enable_motion_detection" in command_actions
    assert "disable_motion_detection" in command_actions
    assert "turn_on" not in command_actions
    assert "turn_off" not in command_actions


def test_fan_edit_form_migrates_legacy_native_attributes():
    defaults = _entity_form_defaults(
        "Bedroom",
        {
            CONF_PLATFORM: "fan",
            CONF_NAME: "Legacy Fan",
            CONF_INITIAL_VALUE: "on",
            "speed_count": 0,
            "modes": [],
            CONF_ATTRIBUTES: {
                "percentage": 50,
                "percentage_step": 25.0,
                "preset_modes": ["eco", "boost"],
                "preset_mode": "eco",
                "oscillating": True,
                "direction": "reverse",
                "vendor": "preserved",
            },
        },
    )

    assert defaults["speed_count"] == 4
    assert defaults["modes"] == ["eco", "boost"]
    assert defaults["percentage"] == 50
    assert defaults["preset_mode"] == "eco"
    assert defaults["oscillate"] is True
    assert defaults["oscillating"] is True
    assert defaults["direction"] is True
    assert defaults["current_direction"] == "reverse"
    assert _yaml_value(defaults[CONF_ATTRIBUTES_JSON]) == {"vendor": "preserved"}


def test_climate_edit_form_migrates_legacy_fan_attributes_over_empty_fields():
    defaults = _entity_form_defaults(
        "Bedroom",
        {
            CONF_PLATFORM: "climate",
            CONF_NAME: "Legacy AC",
            CONF_INITIAL_VALUE: "cool",
            "hvac_modes": ["off", "cool"],
            "fan_modes": [],
            "fan_mode": "",
            CONF_ATTRIBUTES: {
                "fan_modes": ["auto", "turbo"],
                "fan_mode": "auto",
                "supported_features": 441,
                "vendor_attribute": "preserved",
            },
        },
    )

    assert defaults["fan_modes"] == ["auto", "turbo"]
    assert defaults["fan_mode"] == "auto"
    assert _yaml_value(defaults[CONF_ATTRIBUTES_JSON]) == {
        "vendor_attribute": "preserved"
    }


def test_reference_humidifier_promotes_native_options(hass):
    hass.states.async_set(
        "humidifier.basement",
        "on",
        {
            ATTR_FRIENDLY_NAME: "Basement Dehumidifier",
            "action": "drying",
            "available_modes": ["auto", "sleep"],
            "current_humidity": 65,
            "device_class": "dehumidifier",
            "humidity": 50,
            "max_humidity": 80,
            "min_humidity": 30,
            "mode": "auto",
            "target_humidity_step": 1,
            "supported_features": 1,
            "vendor": "preserved",
        },
    )

    defaults = _reference_entity_defaults(hass, ["humidifier.basement"])
    assert defaults[CONF_PLATFORM] == "humidifier"
    assert defaults[CONF_INITIAL_VALUE] == "off"
    assert defaults["class"] == "dehumidifier"
    assert defaults["action"] == "drying"
    assert defaults["current_humidity"] == 65
    assert defaults["target_humidity"] == 50
    assert defaults["modes"] == ["auto", "sleep"]
    assert defaults["mode"] == "auto"
    assert _yaml_value(defaults[CONF_ATTRIBUTES_JSON]) == {"vendor": "preserved"}


def test_mixed_humidifier_components_offer_type_and_generate_helpers(hass):
    entity_ids = [
        "number.dressing_room_dehumidifier_target_humidity",
        "switch.dressing_room_dehumidifier_power",
        "select.dressing_room_dehumidifier_operating_mode",
        "sensor.dressing_room_dehumidifier_humidity",
    ]
    hass.states.async_set(
        entity_ids[0],
        "50",
        {"min": 30, "max": 70, "step": 5, "mode": "slider"},
    )
    hass.states.async_set(entity_ids[1], "on")
    hass.states.async_set(
        entity_ids[2],
        "Medium",
        {"options": ["Low", "Medium", "High"]},
    )
    hass.states.async_set(
        entity_ids[3],
        "52",
        {"device_class": "humidity", "unit_of_measurement": "%"},
    )

    inferred = _reference_entity_defaults(hass, entity_ids)
    type_schema = _entity_type_schema(entity_ids, inferred[CONF_PLATFORM])
    type_selector = next(iter(type_schema.schema.values()))

    assert inferred[CONF_PLATFORM] == "sensor"
    assert {option["value"] for option in type_selector.config["options"]} == {
        "humidifier",
        "sensor",
    }

    defaults = _reference_entity_defaults(hass, entity_ids, "humidifier")
    templates = defaults[CONF_NATIVE_VALUE_TEMPLATES]
    assert defaults[CONF_PLATFORM] == "humidifier"
    assert defaults[CONF_INITIAL_VALUE] == "off"
    assert Template(templates["is_on"], hass).async_render(parse_result=True) is True
    assert (
        Template(templates["device_class"], hass).async_render(parse_result=True)
        == "dehumidifier"
    )
    assert Template(templates["available_modes"], hass).async_render(
        parse_result=True
    ) == ["Low", "Medium", "High"]
    assert Template(templates["mode"], hass).async_render(parse_result=True) == "Medium"
    assert (
        Template(templates["current_humidity"], hass).async_render(parse_result=True)
        == 52
    )
    assert (
        Template(templates["target_humidity"], hass).async_render(parse_result=True)
        == 50
    )
    assert (
        Template(templates["min_humidity"], hass).async_render(parse_result=True) == 30
    )
    assert (
        Template(templates["max_humidity"], hass).async_render(parse_result=True) == 70
    )
    assert (
        Template(templates["target_humidity_step"], hass).async_render(
            parse_result=True
        )
        == 5
    )
    attribute_templates = _yaml_value(
        defaults.get(CONF_ATTRIBUTE_TEMPLATES_JSON, "{}") or "{}"
    )
    assert not {"max", "min", "mode", "options", "step"} & set(attribute_templates)
    for template in attribute_templates.values():
        Template(template, hass).ensure_valid()
    availability = Template(defaults[CONF_AVAILABILITY_TEMPLATE], hass)
    assert availability.async_render(parse_result=True) is True
    hass.states.async_set(entity_ids[3], "unavailable")
    assert availability.async_render(parse_result=True) is True
    for entity_id in entity_ids[:-1]:
        hass.states.async_set(entity_id, "unavailable")
    assert availability.async_render(parse_result=True) is False
    assert _yaml_value(defaults[CONF_COMMAND_ACTIONS_JSON]) == {
        "set_humidity": [
            {
                "action": "number.set_value",
                "data": {"value": "{{ humidity }}"},
                "target": {ATTR_ENTITY_ID: entity_ids[0]},
            }
        ],
        "set_mode": [
            {
                "action": "select.select_option",
                "data": {"option": "{{ mode }}"},
                "target": {ATTR_ENTITY_ID: entity_ids[2]},
            }
        ],
        "turn_off": [
            {
                "action": "switch.turn_off",
                "target": {ATTR_ENTITY_ID: entity_ids[1]},
            }
        ],
        "turn_on": [
            {
                "action": "switch.turn_on",
                "target": {ATTR_ENTITY_ID: entity_ids[1]},
            }
        ],
    }


def test_humidifier_edit_form_migrates_legacy_native_attributes():
    defaults = _entity_form_defaults(
        "Basement",
        {
            CONF_PLATFORM: "humidifier",
            CONF_NAME: "Legacy Dehumidifier",
            CONF_INITIAL_VALUE: "on",
            "modes": [],
            "mode": "",
            CONF_ATTRIBUTES: {
                "action": "drying",
                "available_modes": ["auto", "sleep"],
                "current_humidity": 65,
                "device_class": "dehumidifier",
                "humidity": 50,
                "mode": "auto",
                "vendor": "preserved",
            },
        },
    )

    assert defaults["class"] == "dehumidifier"
    assert defaults["action"] == "drying"
    assert defaults["current_humidity"] == 65
    assert defaults["target_humidity"] == 50
    assert defaults["modes"] == ["auto", "sleep"]
    assert defaults["mode"] == "auto"
    assert _yaml_value(defaults[CONF_ATTRIBUTES_JSON]) == {"vendor": "preserved"}


def test_build_entity_config_validates_location_helper_options():
    _, entity = _build_entity_config(
        _entity_input(
            {
                CONF_PLATFORM: "device_tracker",
                CONF_INITIAL_VALUE: "not_home",
                CONF_SOURCE_ENTITIES_TEXT: "device_tracker.first, person.second",
                CONF_DOMAIN_OPTIONS_JSON: (
                    '{"location_helper": {'
                    '"distance_threshold_meters": 300, '
                    '"priority_window_seconds": 1800}}'
                ),
            }
        )
    )

    assert entity[CONF_LOCATION_HELPER]["distance_threshold_meters"] == 300

    with pytest.raises(InvalidDomainOptions):
        _build_entity_config(
            _entity_input(
                {
                    CONF_PLATFORM: "device_tracker",
                    CONF_DOMAIN_OPTIONS_JSON: '{"location_helper": {"distance_threshold_meters": 0}}',
                }
            )
        )


def test_build_entity_config_rejects_reserved_domain_options():
    with pytest.raises(InvalidJson) as err:
        _build_entity_config(
            _entity_input(
                {
                    CONF_DOMAIN_OPTIONS_JSON: '{"name": "must not override"}',
                }
            )
        )

    assert err.value.field_name == CONF_DOMAIN_OPTIONS_JSON

    with pytest.raises(InvalidJson) as err:
        _build_entity_config(
            _entity_input(
                {
                    CONF_DOMAIN_OPTIONS_JSON: '{"friendly_name": "must not override"}',
                }
            )
        )

    assert err.value.field_name == CONF_DOMAIN_OPTIONS_JSON


def test_reference_entity_defaults_combines_boolean_sources_with_and_template(hass):
    hass.states.async_set("binary_sensor.front_door", "on")
    hass.states.async_set("switch.alarm_ready", "on")

    defaults = _reference_entity_defaults(
        hass,
        ["binary_sensor.front_door", "switch.alarm_ready"],
    )

    assert defaults[CONF_PLATFORM] == "binary_sensor"
    assert defaults[CONF_INITIAL_VALUE] == "off"
    assert (
        defaults[CONF_SOURCE_ENTITIES_TEXT]
        == "binary_sensor.front_door\nswitch.alarm_ready"
    )
    assert _yaml_value(defaults[CONF_TEMPLATE_SOURCES_JSON]) == {
        "front_door": "binary_sensor.front_door",
        "alarm_ready": "switch.alarm_ready",
    }
    assert " and " in defaults[CONF_VALUE_TEMPLATE]
    assert "front_door | lower" in defaults[CONF_VALUE_TEMPLATE]
    assert "alarm_ready | lower" in defaults[CONF_VALUE_TEMPLATE]


def test_reference_entity_defaults_avoids_source_id_for_a_single_entity_copy(hass):
    hass.states.async_set(
        "sensor.kitchen_lamp",
        "on",
        {ATTR_FRIENDLY_NAME: "Kitchen Lamp"},
    )

    defaults = _reference_entity_defaults(hass, ["sensor.kitchen_lamp"])

    assert suggested_form_values(_entity_schema(defaults))[ATTR_ENTITY_ID] == "sensor.room_k_lamp"



def test_reference_entity_defaults_copy_id_keeps_suffix_after_slug_limit(hass):
    source_id = "sensor." + "a" * 80
    hass.states.async_set(source_id, "on")

    defaults = _reference_entity_defaults(hass, [source_id])

    entity_id = suggested_form_values(_entity_schema(defaults))[ATTR_ENTITY_ID]
    assert len(entity_id.split(".", 1)[1]) <= 80
    assert entity_id != source_id



@pytest.mark.parametrize(("name", "expected"), [
    ("Living Room", "room_lv"), ("Dressing Room", "room_dr"),
    ("Bathroom", "room_bt"), ("Bedroom", "room_bed"),
    ("Kitchen", "room_k"), ("Laundry Room", "room_ld"),
    ("Entrance", "room_e"), ("Doorstep", "area_d"),
    ("Server Room", "room_s"), ("Hallway", "area_h"),
    ("Camera", "cctv"), ("CCTV", "cctv"), ("Robot Vacuum", "rvcu"),
    ("Carbon Dioxide", "co2"), ("Carbon Monoxide", "co"),
    ("Formaldehyde", "h2ho"), ("Particulate Matter", "pm"),
    ("Radon", "radon"), ("Smoke", "smoke"),
    ("Volatile Organic Compound", "voc"), ("Illumination", "ill"),
    ("Humidity", "humi"), ("Temperature", "temp"), ("Vibration", "vib"),
    ("Air Conditioner", "airc"),
    ("Heating and Air Conditioning System", "hvac"),
    ("Lightling Controller", "light"), ("Lighting Controller", "light"),
    ("Presence", "pres"),
    ("Indirect", "ind"), ("Bulb", "bb"), ("Ceiling Light", "clight"),
    ("Powder", "pd"), ("Focused Light", "fclight"),
])
@pytest.mark.parametrize("separator", [" ", "_", "-"])
def test_generated_entity_id_abbreviates_phrases(name, expected, separator):
    assert _default_virtual_entity_id(
        "sensor", name.replace(" ", separator)
    ) == f"sensor.{expected}"


def test_generated_entity_id_preserves_boundaries_and_domain():
    assert _default_virtual_entity_id(
        "camera", "Kitchenette Camera 2 TemperatureOffset", "Living Room"
    ) == "camera.kitchenette_cctv_2_temperatureoffset"
    assert _default_virtual_entity_id("sensor", "room_lv_temp") == "sensor.room_lv_temp"


@pytest.mark.parametrize(("name", "expected"), [
    ("Master Bedroom Ceiling Lamp", "room_mbed_clight"),
    ("Primary Bedroom Light Bulb", "room_mbed_bb"),
    ("Guest Bedroom Table Lamp", "room_gbed_tlamp"),
    ("Dining Room Pendant Light", "room_dn_plight"),
    ("Home Office Desk Lamp", "room_off_dlamp"),
    ("Walk In Closet LED Strip", "room_wc_strip"),
    ("Powder Room Relative Humidity", "room_pd_rhumi"),
    ("Utility Room Washing Machine Remaining Time", "room_ut_wm_remain"),
    ("Storage Room Robot Vacuum Cleaner Battery Level", "room_str_rvcu_batt_lvl"),
    ("Kitchen Refrigerator Power Consumption", "room_k_frdg_pwr"),
    ("Kitchen Dishwasher Water Consumption", "room_k_dwash_wuse"),
    ("Bathroom Exhaust Fan", "room_bt_efan"),
    ("Living Room Air Purifier Filter Remaining", "room_lv_apur_flt_remain"),
    ("Bedroom Colour Temperature", "room_bed_ctemp"),
    ("Bedroom Color Temperature", "room_bed_ctemp"),
    ("Living Room Air Quality Index", "room_lv_aqi"),
    ("Total Volatile Organic Compounds", "tvoc"),
    ("Volatile Organic Compounds", "voc"),
    ("Garden Soil Moisture", "area_gdn_soil_moist"),
    ("Terrace Wind Speed", "area_ter_wspd"),
    ("Garage Door Battery Low", "gdoor_batt_low"),
    ("Server Room Uninterruptible Power Supply", "room_s_ups"),
    ("Server Room Network Attached Storage", "room_s_nas"),
    ("Access Point Signal Strength", "ap_sig"),
    ("Living Room Television Smart Plug", "room_lv_tv_plug"),
    ("Front Door Door Lock", "fdoor_dlock"),
    ("Water Heater Water Pressure", "whtr_wpres"),
    ("Balcony Roller Shutter", "area_bal_rshutter"),
    ("Ceiling Light 2 Brightness", "clight_2_bri"),
    ("BatteryBackup VoltageOffset", "batterybackup_voltageoffset"),
])
@pytest.mark.parametrize("separator", [" ", "_", "-"])
def test_extended_abbreviations_compose_and_prefer_complete_phrases(name, expected, separator):
    assert _default_virtual_entity_id(
        "sensor", name.upper().replace(" ", separator)
    ) == f"sensor.{expected}"


@pytest.mark.parametrize("abbreviation", sorted(set(_ENTITY_ID_ABBREVIATIONS.values())))
def test_generated_abbreviations_are_stable_when_reused(abbreviation):
    assert _default_virtual_entity_id("sensor", abbreviation) == f"sensor.{abbreviation}"


def test_entity_schema_keeps_explicit_unabbreviated_id():
    assert suggested_form_values(_entity_schema({
        CONF_PLATFORM: "sensor", CONF_DEVICE_NAME: "Living Room",
        CONF_ENTITY_NAME: "Temperature", ATTR_ENTITY_ID: "sensor.living_room_temperature",
    }))[ATTR_ENTITY_ID] == "sensor.living_room_temperature"



def test_entity_id_defaults_use_only_virtual_entity_name():
    assert _default_virtual_entity_id(
        "sensor", "Living Room Temperature Sensor", "Temperature Sensor"
    ) == "sensor.room_lv_temp_sensor"
    assert _default_virtual_entity_id("sensor", "", "Temperature Sensor") == ""


def test_unnamed_entity_form_leaves_id_blank():
    defaults = _entity_schema({
        CONF_PLATFORM: "sensor", CONF_DEVICE_NAME: "Temperature Sensor",
        CONF_ENTITY_NAME: "",
    })({})
    assert defaults[ATTR_ENTITY_ID] == ""



def test_presence_motion_helper_uses_majority_and_delayed_all_off_clear(
    hass, monkeypatch
):
    source_ids = [
        "binary_sensor.hall_motion",
        "binary_sensor.kitchen_motion",
        "binary_sensor.garage_motion",
    ]
    for entity_id, state in zip(source_ids, ("on", "on", "off"), strict=True):
        hass.states.async_set(entity_id, state, {"device_class": "motion"})

    defaults = _reference_entity_defaults(hass, source_ids)

    assert defaults[CONF_PLATFORM] == "binary_sensor"
    assert defaults[CONF_INITIAL_VALUE] == "off"
    assert _yaml_value(defaults[CONF_DOMAIN_OPTIONS_JSON]) == {CONF_CLASS: "motion"}
    assert "(active | count) > 3 / 2" in defaults[CONF_VALUE_TEMPLATE]
    assert "all_off" in defaults[CONF_VALUE_TEMPLATE]
    assert "this.state == 'on'" in defaults[CONF_VALUE_TEMPLATE]
    assert "< 300" in defaults[CONF_VALUE_TEMPLATE]

    single_source_defaults = _reference_entity_defaults(hass, source_ids[:1])
    assert _yaml_value(single_source_defaults[CONF_DOMAIN_OPTIONS_JSON]) == {
        CONF_CLASS: "motion",
    }
    assert "this.state == 'on'" in single_source_defaults[CONF_VALUE_TEMPLATE]

    hass.states.async_set("binary_sensor.combined_motion", "on")
    template = Template(defaults[CONF_VALUE_TEMPLATE], hass)
    template_sources = _yaml_value(defaults[CONF_TEMPLATE_SOURCES_JSON])

    def render_template():
        variables = {
            "this": hass.states.get("binary_sensor.combined_motion"),
            **{
                name: hass.states.get(entity_id).state
                for name, entity_id in template_sources.items()
            },
        }
        return template.async_render(variables=variables, parse_result=False).strip()

    # A minority is still enough to keep a detected aggregate on until every
    # source has reported off.
    hass.states.async_set(source_ids[0], "off", {"device_class": "motion"})
    future = dt_util.now() + timedelta(minutes=10)
    monkeypatch.setattr(
        "homeassistant.helpers.template.extensions.datetime.dt_util.now",
        lambda: future,
    )
    assert render_template() == "true"

    hass.states.async_set(source_ids[1], "off", {"device_class": "motion"})
    cleared_at = hass.states.get(source_ids[1]).last_changed
    monkeypatch.setattr(
        "homeassistant.helpers.template.extensions.datetime.dt_util.now",
        lambda: dt_util.as_local(cleared_at + timedelta(seconds=299)),
    )
    assert render_template() == "true"

    monkeypatch.setattr(
        "homeassistant.helpers.template.extensions.datetime.dt_util.now",
        lambda: dt_util.as_local(cleared_at + timedelta(seconds=301)),
    )
    assert render_template() == "false"


def test_presence_helper_uses_current_majority_without_motion_hold(hass):
    """Presence is a current majority vote; only motion retains detections."""
    source_ids = [
        "binary_sensor.entry_presence",
        "binary_sensor.office_presence",
        "binary_sensor.guest_presence",
    ]
    for entity_id, state in zip(source_ids, ("on", "on", "off"), strict=True):
        hass.states.async_set(entity_id, state, {"device_class": "presence"})

    defaults = _reference_entity_defaults(hass, source_ids)

    assert _yaml_value(defaults[CONF_DOMAIN_OPTIONS_JSON]) == {
        CONF_CLASS: "presence",
    }
    assert "this.state == 'on'" not in defaults[CONF_VALUE_TEMPLATE]
    assert "all_off_since" not in defaults[CONF_VALUE_TEMPLATE]

    template = Template(defaults[CONF_VALUE_TEMPLATE], hass)
    template_sources = _yaml_value(defaults[CONF_TEMPLATE_SOURCES_JSON])

    def render_template():
        return template.async_render(
            variables={
                name: hass.states.get(entity_id).state
                for name, entity_id in template_sources.items()
            },
            parse_result=False,
        ).strip()

    assert render_template() == "true"
    hass.states.async_set(source_ids[0], "off", {"device_class": "presence"})
    assert render_template() == "false"


def test_motion_hold_minutes_reopen_as_a_dedicated_binary_sensor_setting():
    defaults = _entity_form_defaults(
        "Security",
        {
            CONF_PLATFORM: "binary_sensor",
            CONF_NAME: "Combined Motion",
            CONF_CLASS: "motion",
            CONF_MOTION_HOLD_MINUTES: 12,
        },
    )

    assert defaults[CONF_MOTION_HOLD_MINUTES] == 12
    assert CONF_MOTION_HOLD_MINUTES not in _yaml_value(
        defaults[CONF_DOMAIN_OPTIONS_JSON]
    )


def test_motion_settings_step_regenerates_the_automatic_helper_logic(hass):
    source_ids = [
        "binary_sensor.entry_motion",
        "binary_sensor.office_motion",
        "binary_sensor.guest_motion",
    ]
    for entity_id, state in zip(source_ids, ("on", "off", "off"), strict=True):
        hass.states.async_set(entity_id, state, {"device_class": "motion"})

    configured = _apply_motion_hold_minutes(
        _reference_entity_defaults(hass, source_ids), 9, "any_active"
    )

    assert configured[CONF_MOTION_HOLD_MINUTES] == 9
    assert configured[CONF_MOTION_DETECTION_LOGIC] == "any_active"
    assert "(active | count) > 0" in configured[CONF_VALUE_TEMPLATE]
    assert "< 540" in configured[CONF_VALUE_TEMPLATE]


def test_mixed_binary_device_classes_can_use_any_active_logic(hass):
    source_ids = ["binary_sensor.front_door", "binary_sensor.hall_smoke"]
    hass.states.async_set(source_ids[0], "off", {"device_class": "door"})
    hass.states.async_set(source_ids[1], "on", {"device_class": "smoke"})

    defaults = _reference_entity_defaults(hass, source_ids)
    configured = _apply_motion_hold_minutes(defaults, 0, "any_active")

    assert defaults[CONF_PLATFORM] == "binary_sensor"
    assert " and " in defaults[CONF_VALUE_TEMPLATE]
    assert "(active | count) > 0" in configured[CONF_VALUE_TEMPLATE]


@pytest.mark.parametrize("value", [True, False, 1.5, "2.5", -1, 1441, float("nan"), float("inf"), [], {}])
def test_detection_hold_rejects_invalid_minutes(value):
    from custom_components.virtual_layer.binary_options import detection_minutes

    with pytest.raises(vol.Invalid):
        detection_minutes(value)
    with pytest.raises(InvalidDomainOptions):
        _apply_motion_hold_minutes({}, value)


@pytest.mark.parametrize("logic", [[], {}, None, 17])
def test_detection_step_recovers_malformed_stored_logic(logic):
    from custom_components.virtual_layer.config_flow import _motion_hold_schema

    defaults = _motion_hold_schema({CONF_MOTION_DETECTION_LOGIC: logic})({})
    assert defaults[CONF_MOTION_DETECTION_LOGIC] == "all_active"
    with pytest.raises(InvalidDomainOptions):
        _apply_motion_hold_minutes({}, 0, logic)


@pytest.mark.parametrize("first_logic", ["majority", "two_thirds", "one_third", "any_active", "all_active"])
def test_binary_logic_can_be_changed_repeatedly(hass, first_logic):
    sources = ["binary_sensor.first", "binary_sensor.second", "binary_sensor.third"]
    for source in sources:
        hass.states.async_set(source, "on")
    defaults = _reference_entity_defaults(hass, sources)
    first = _apply_motion_hold_minutes(defaults, 0, first_logic)
    second = _apply_motion_hold_minutes(first, 0, "all_active")
    variables = {name: "on" for name in _yaml_value(second[CONF_TEMPLATE_SOURCES_JSON])}
    template = Template(second[CONF_VALUE_TEMPLATE], hass)
    assert template.async_render(variables=variables) is True
    variables[next(iter(variables))] = "off"
    assert template.async_render(variables=variables) is False


def test_presence_motion_helper_requires_binary_sensor_sources(hass):
    hass.states.async_set(
        "light.invalid_motion_source", "on", {"device_class": "motion"}
    )
    hass.states.async_set(
        "switch.invalid_motion_source", "on", {"device_class": "motion"}
    )

    defaults = _reference_entity_defaults(
        hass,
        ["light.invalid_motion_source", "switch.invalid_motion_source"],
    )

    assert defaults[CONF_PLATFORM] == "binary_sensor"
    assert "this.state == 'on'" not in defaults[CONF_VALUE_TEMPLATE]
    assert CONF_DOMAIN_OPTIONS_JSON not in defaults


def test_reference_entity_defaults_combines_number_sources_with_average_template(hass):
    hass.states.async_set("sensor.living_room_temp", "20")
    hass.states.async_set("number.target_temp", "24")

    defaults = _reference_entity_defaults(
        hass,
        ["sensor.living_room_temp", "number.target_temp"],
    )

    assert defaults[CONF_PLATFORM] == "sensor"
    assert defaults[CONF_INITIAL_VALUE] == "0"
    assert "float(none)" in defaults[CONF_VALUE_TEMPLATE]
    assert "values | average" in defaults[CONF_VALUE_TEMPLATE]
    assert (
        f"set threshold = {NUMERIC_OUTLIER_THRESHOLD}" in defaults[CONF_VALUE_TEMPLATE]
    )


def test_reference_entity_availability_stays_true_while_any_source_responds(hass):
    source_entities = ["sensor.study_temperature", "sensor.living_temperature"]
    hass.states.async_set(source_entities[0], "21")
    hass.states.async_set(source_entities[1], "unavailable")

    defaults = _reference_entity_defaults(hass, source_entities)
    availability = Template(defaults[CONF_AVAILABILITY_TEMPLATE], hass)

    assert availability.async_render(parse_result=True) is True

    hass.states.async_set(source_entities[0], "unavailable")
    assert availability.async_render(parse_result=True) is False

    hass.states.async_set(source_entities[1], "22")
    assert availability.async_render(parse_result=True) is True


def test_legacy_numeric_helper_is_upgraded_to_the_spike_safe_template(hass):
    source_entities = ["sensor.co2_one", "sensor.co2_two"]
    hass.states.async_set(source_entities[0], "500")
    hass.states.async_set(source_entities[1], "600")

    reference = _reference_entity_defaults(hass, source_entities)
    template_sources = _yaml_value(reference[CONF_TEMPLATE_SOURCES_JSON])
    legacy_template = (
        "{% set values = ["
        + ", ".join(template_sources)
        + "] | select('is_number') | map('float') | list %}"
        "{{ (values | average) if values else 'unknown' }}"
    )
    legacy_defaults = {
        **reference,
        CONF_VALUE_TEMPLATE: legacy_template,
        CONF_AVAILABILITY_TEMPLATE: (
            "{{ states('sensor.co2_one') not in ['unknown', 'unavailable'] "
            "and states('sensor.co2_two') not in ['unknown', 'unavailable'] }}"
        ),
    }
    entity = {
        CONF_SOURCE_ENTITIES: source_entities,
        CONF_TEMPLATE_SOURCES: {
            variable_name: {ATTR_ENTITY_ID: entity_id, CONF_ATTRIBUTE: "state"}
            for variable_name, entity_id in template_sources.items()
        },
        CONF_VALUE_TEMPLATE: legacy_template,
    }

    profile = _existing_auto_helper_profile(hass, entity, legacy_defaults)
    refreshed = _reference_edit_defaults(
        legacy_defaults,
        reference,
        profile,
    )

    assert profile is not None
    assert refreshed[CONF_VALUE_TEMPLATE] == reference[CONF_VALUE_TEMPLATE]
    assert "set threshold" in refreshed[CONF_VALUE_TEMPLATE]
    assert (
        refreshed[CONF_AVAILABILITY_TEMPLATE] == reference[CONF_AVAILABILITY_TEMPLATE]
    )


def test_reference_entity_defaults_treats_zero_one_sensors_as_numbers(hass):
    hass.states.async_set("sensor.failed_jobs", "0")
    hass.states.async_set("sensor.pending_jobs", "1")

    defaults = _reference_entity_defaults(
        hass,
        ["sensor.failed_jobs", "sensor.pending_jobs"],
    )

    assert defaults[CONF_PLATFORM] == "sensor"
    assert defaults[CONF_INITIAL_VALUE] == "0"
    assert "values | average" in defaults[CONF_VALUE_TEMPLATE]


def test_reference_entity_defaults_ignores_unknown_number_in_initial_average(hass):
    hass.states.async_set("number.first_reading", "unknown")
    hass.states.async_set("sensor.second_reading", "30")

    defaults = _reference_entity_defaults(
        hass,
        ["number.first_reading", "sensor.second_reading"],
    )

    assert defaults[CONF_PLATFORM] == "sensor"
    assert defaults[CONF_INITIAL_VALUE] == "0"


def test_number_helper_ignores_invalid_runtime_values(hass):
    hass.states.async_set("sensor.first", "10")
    hass.states.async_set("sensor.second", "20")

    defaults = _reference_entity_defaults(hass, ["sensor.first", "sensor.second"])
    template = Template(defaults[CONF_VALUE_TEMPLATE], hass)

    assert (
        template.async_render(
            variables={"first": "bad", "second": "20"},
            parse_result=True,
        )
        == 20.0
    )
    assert (
        template.async_render(
            variables={"first": "unknown", "second": "unavailable"},
            parse_result=False,
        ).strip()
        == "unknown"
    )

    hass.states.async_set("sensor.first", "unknown")
    hass.states.async_set("sensor.second", "unavailable")
    assert (
        Template(defaults[CONF_AVAILABILITY_TEMPLATE], hass).async_render(
            parse_result=True
        )
        is False
    )


def test_number_helper_is_generated_with_one_temporarily_invalid_sensor(hass):
    hass.states.async_set("sensor.first", "unknown")
    hass.states.async_set("sensor.second", "20")

    defaults = _reference_entity_defaults(hass, ["sensor.first", "sensor.second"])

    assert defaults[CONF_INITIAL_VALUE] == "0"
    assert "float(none)" in defaults[CONF_VALUE_TEMPLATE]
    assert (
        Template(defaults[CONF_VALUE_TEMPLATE], hass).async_render(
            variables={"first": "unknown", "second": "20"}, parse_result=True
        )
        == 20.0
    )


def test_number_helper_rejects_non_finite_values(hass):
    hass.states.async_set("number.nan_reading", "nan")
    hass.states.async_set("number.infinite_reading", "inf")
    hass.states.async_set("number.valid_reading", "400")

    defaults = _reference_entity_defaults(
        hass,
        ["number.nan_reading", "number.infinite_reading", "number.valid_reading"],
    )

    assert defaults[CONF_INITIAL_VALUE] == "0"
    assert (
        Template(defaults[CONF_VALUE_TEMPLATE], hass).async_render(
            variables={
                "nan_reading": "nan",
                "infinite_reading": "inf",
                "valid_reading": "400",
            },
            parse_result=True,
        )
        == 400.0
    )


@pytest.mark.parametrize(
    ("states", "expected"),
    [
        (("400", "410", "420"), 410.0),
        (("400", "410", "1000000"), 405.0),
        (("390", "400", "410", "1000000"), 400.0),
        (("400", "1000000"), 500200.0),
        (("unknown", "400", "420"), 410.0),
        (("-10", "0", "10"), 0.0),
    ],
)
def test_number_helper_filters_positive_spikes(hass, states, expected):
    entity_ids = [f"sensor.reading_{index}" for index in range(len(states))]
    for entity_id, state in zip(entity_ids, states, strict=True):
        hass.states.async_set(entity_id, state)

    defaults = _reference_entity_defaults(hass, entity_ids)
    variables = {
        name: state
        for name, state in zip(
            _yaml_value(defaults[CONF_TEMPLATE_SOURCES_JSON]), states, strict=True
        )
    }

    assert (
        Template(defaults[CONF_VALUE_TEMPLATE], hass).async_render(
            variables=variables, parse_result=True
        )
        == expected
    )
    assert defaults[CONF_INITIAL_VALUE] == "0"


@pytest.mark.parametrize("bad_unit", [None, "None", "none", "", "unavailable", "unknown"])
def test_reference_metadata_skips_invalid_units_and_offline_sources(hass, bad_unit):
    hass.states.async_set("sensor.bad", "1", {"unit_of_measurement": bad_unit, "icon": "mdi:close"})
    hass.states.async_set("sensor.offline", "unavailable", {"unit_of_measurement": "W", "icon": "mdi:close"})
    hass.states.async_set("sensor.good", "20", {"unit_of_measurement": "°C", "icon": "mdi:thermometer"})
    defaults = _reference_entity_defaults(hass, ["sensor.bad", "sensor.offline", "sensor.good"])
    templates = defaults[CONF_NATIVE_VALUE_TEMPLATES]
    unit = Template(templates["native_unit_of_measurement"], hass)
    icon = Template(defaults[CONF_ICON_TEMPLATE], hass)
    assert unit.async_render() == "°C"
    assert icon.async_render() == "mdi:thermometer"
    assert defaults[CONF_ICON] == "mdi:thermometer"
    hass.states.async_set("sensor.good", "unavailable", {"unit_of_measurement": "°C"})
    assert unit.async_render() == "°C"
    hass.states.async_set("sensor.bad", "3", {"unit_of_measurement": "°F", "icon": "mdi:thermometer-lines"})
    assert unit.async_render() == "°F"
    assert icon.async_render() == "mdi:thermometer-lines"


def test_reference_metadata_infers_explicit_unit_from_name(hass):
    hass.states.async_set("sensor.room", "20", {"friendly_name": "거실 온도 (°C)"})
    defaults = _reference_entity_defaults(hass, ["sensor.room"])
    templates = defaults[CONF_NATIVE_VALUE_TEMPLATES]
    assert Template(templates["native_unit_of_measurement"], hass).async_render() == "°C"
    assert defaults[CONF_ICON] == "mdi:thermometer"


def test_auto_helper_source_update_keeps_explicit_unit_when_source_is_offline(hass):
    """An offline replacement source must not persist a unitless helper."""
    current = {
        CONF_PLATFORM: "sensor",
        CONF_SOURCE_ENTITIES_TEXT: "sensor.old",
        CONF_NATIVE_VALUE_TEMPLATES: {
            "native_unit_of_measurement": _literal_template("W"),
        },
    }
    reference = {
        CONF_PLATFORM: "sensor",
        CONF_SOURCE_ENTITIES_TEXT: "sensor.replacement",
        CONF_NATIVE_VALUE_TEMPLATES: {
            "native_unit_of_measurement": (
                "{% set ns = namespace(value=none) %}{{ ns.value if ns.value "
                "is not none else none }}"
            ),
        },
    }

    merged = _reference_edit_defaults(
        current,
        reference,
        _auto_helper_profile(current),
    )

    template = merged[CONF_NATIVE_VALUE_TEMPLATES]["native_unit_of_measurement"]
    assert template.endswith("else 'W' }}")


def test_reference_entity_defaults_preserves_water_usage_class_and_unit(hass):
    hass.states.async_set(
        "sensor.water_meter_one",
        "12",
        {"device_class": "water", "unit_of_measurement": "L"},
    )
    hass.states.async_set(
        "sensor.water_meter_two",
        "8",
        {"device_class": "water", "unit_of_measurement": "L"},
    )

    defaults = _reference_entity_defaults(
        hass,
        [
            "sensor.water_meter_one",
            "sensor.water_meter_two",
        ],
    )

    assert _yaml_value(defaults[CONF_DOMAIN_OPTIONS_JSON]) == {
        "class": "water",
        "unit_of_measurement": "L",
    }


@pytest.mark.parametrize("source_id,state,device_class,unit,platform", [
    ("sensor.air_pressure", "1013.25", "atmospheric_pressure", "hPa", "sensor"),
    ("binary_sensor.pir", "on", "motion", None, "binary_sensor"),
])
def test_environment_context_keeps_native_pressure_and_pir_helpers(hass, source_id, state, device_class, unit, platform):
    attrs = {"device_class": device_class}
    if unit:
        attrs.update(unit_of_measurement=unit, state_class="measurement")
    hass.states.async_set(source_id, state, attrs)
    original = hass.states.get(source_id)
    defaults = _reference_entity_defaults(hass, [source_id])
    assert defaults[CONF_PLATFORM] == platform
    options = _yaml_value(defaults[CONF_DOMAIN_OPTIONS_JSON])
    assert options["class"] == device_class
    if unit:
        assert options["unit_of_measurement"] == unit
    Template(defaults[CONF_VALUE_TEMPLATE], hass).ensure_valid()
    assert hass.states.get(source_id) is original


def test_reference_entity_defaults_accepts_standard_energy_sensor(hass):
    """Copying a normal Energy dashboard sensor must not fail the source step."""
    hass.states.async_set(
        "sensor.energy_monitor",
        "12.5",
        {
            ATTR_FRIENDLY_NAME: "Energy",
            "device_class": "energy",
            "state_class": "total_increasing",
            "unit_of_measurement": "kWh",
            CONF_ICON: "mdi:flash",
        },
    )

    defaults = _reference_entity_defaults(hass, ["sensor.energy_monitor"])

    assert defaults[CONF_PLATFORM] == "sensor"
    assert defaults[CONF_INITIAL_VALUE] == "0"
    assert defaults[CONF_DOMAIN_OPTIONS_JSON]


@pytest.mark.parametrize("state_class", ["total", "total_increasing"])
def test_converted_energy_alias_preserves_cumulative_state_class(hass, state_class):
    hass.states.async_set("sensor.energy", "12.5", {
        "device_class": "energy", "state_class": state_class,
        "unit_of_measurement": "kWh",
    })
    hass.states.async_set("sensor.energy_two", "7.5", {
        "device_class": "energy", "state_class": state_class,
        "unit_of_measurement": "kWh",
    })
    sources = ["sensor.energy", "sensor.energy_two"]
    choices = _sensor_conversion_choices(sources, hass)
    converted = _apply_sensor_conversion_defaults(
        hass, _reference_entity_defaults(hass, sources), choices["state"], "sum",
    )
    assert _yaml_value(converted[CONF_DOMAIN_OPTIONS_JSON])["state_class"] == state_class
    assert Template(converted[CONF_NATIVE_VALUE_TEMPLATES]["state_class"], hass).async_render() == state_class
    assert Template(converted[CONF_VALUE_TEMPLATE], hass).async_render() == 20
    hass.states.async_set("sensor.energy_two", "unavailable")
    assert Template(converted[CONF_AVAILABILITY_TEMPLATE], hass).async_render() is False


def test_config_flow_validation_errors_are_logged_at_error(caplog):
    errors = _flow_errors(object(), "entity")

    with caplog.at_level(
        logging.ERROR,
        logger="custom_components.virtual_layer.config_flow",
    ):
        errors["value_template"] = "invalid_template"

    assert "config-flow validation error" in caplog.text
    assert "step=entity" in caplog.text
    assert "field=value_template" in caplog.text
    assert "error=invalid_template" in caplog.text


async def test_unhandled_config_flow_errors_include_traceback(caplog):
    @_log_unhandled_flow_errors
    class BrokenFlow:
        async def async_step_entity(self, user_input=None):
            raise RuntimeError("source defaults exploded")

    with (
        caplog.at_level(
            logging.ERROR,
            logger="custom_components.virtual_layer.config_flow",
        ),
        pytest.raises(RuntimeError, match="source defaults exploded"),
    ):
        await BrokenFlow().async_step_entity({"source_entities": []})

    record = next(
        record
        for record in caplog.records
        if record.name == "custom_components.virtual_layer.config_flow"
    )
    assert record.levelno == logging.ERROR
    assert record.exc_info is not None
    assert "Unhandled Virtual Layer config-flow error" in record.message
    assert "input_keys=['source_entities']" in record.getMessage()


def test_reference_entity_defaults_combines_string_sources_with_concat_template(hass):
    hass.states.async_set("sensor.washer_phase", "wash")
    hass.states.async_set("sensor.washer_mode", "eco")

    defaults = _reference_entity_defaults(
        hass,
        ["sensor.washer_phase", "sensor.washer_mode"],
    )

    assert defaults[CONF_PLATFORM] == "sensor"
    assert defaults[CONF_INITIAL_VALUE] == "0"
    assert "values | join('')" in defaults[CONF_VALUE_TEMPLATE]
    assert "washer_phase, washer_mode" in defaults[CONF_VALUE_TEMPLATE]
    assert _yaml_value(defaults[CONF_ATTRIBUTE_TEMPLATES_JSON]) == {
        "washer_phase": "{{ washer_phase }}",
        "washer_mode": "{{ washer_mode }}",
    }


def test_reference_entity_defaults_generates_dynamic_single_source_attributes(hass):
    hass.states.async_set(
        "climate.office",
        "cool",
        {
            "hvac_modes": ["off", "cool"],
            "temperature": 23,
            "vendor_status": "healthy",
        },
    )

    defaults = _reference_entity_defaults(hass, ["climate.office"])
    templates = _yaml_value(defaults[CONF_ATTRIBUTE_TEMPLATES_JSON])

    assert templates == {
        "vendor_status": "{{ state_attr('climate.office', 'vendor_status') }}",
    }
    assert "temperature" not in templates
    assert Template(templates["vendor_status"], hass).async_render() == "healthy"


def test_reference_entity_defaults_merges_common_attributes_by_type(hass):
    hass.states.async_set(
        "sensor.first_process",
        "wash",
        {
            "active": True,
            "label": "washer",
            "load": 10,
            "metadata": {1: "first", "shared": "first"},
            "steps": [{"name": "wash"}],
            "tags": ["laundry", "wet"],
        },
    )
    hass.states.async_set(
        "sensor.second_process",
        "dry",
        {
            "active": False,
            "label": "dryer",
            "load": 20,
            "metadata": {2: "second", "shared": "second"},
            "steps": [{"name": "wash"}, {"name": "dry"}],
            "tags": ["laundry", "dry"],
        },
    )

    defaults = _reference_entity_defaults(
        hass,
        ["sensor.first_process", "sensor.second_process"],
    )
    templates = _yaml_value(defaults[CONF_ATTRIBUTE_TEMPLATES_JSON])

    assert Template(templates["active"], hass).async_render() is False
    assert Template(templates["load"], hass).async_render() == 15.0
    assert Template(templates["label"], hass).async_render() == "washerdryer"
    assert Template(templates["tags"], hass).async_render() == [
        "laundry",
        "wet",
        "dry",
    ]
    assert Template(templates["metadata"], hass).async_render() == {
        1: "first",
        2: "second",
        "shared": "second",
    }
    assert Template(templates["steps"], hass).async_render() == [
        {"name": "wash"},
        {"name": "dry"},
    ]
    assert "first_process" in templates
    assert "second_process" in templates


def test_reference_camera_defaults_create_image_and_stream_alias(hass):
    hass.states.async_set("camera.front_door", "on", {"friendly_name": "Front Door"})

    defaults = _reference_entity_defaults(hass, ["camera.front_door"])

    assert defaults[CONF_PLATFORM] == "camera"
    assert defaults[CONF_INITIAL_VALUE] == "off"
    assert defaults[CONF_SOURCE_ENTITIES_TEXT] == "camera.front_door"
    assert defaults[CONF_VALUE_TEMPLATE] == "{{ front_door }}"
    assert _yaml_value(defaults[CONF_DOMAIN_OPTIONS_JSON]) == {
        "source_entity": "camera.front_door",
    }
    assert defaults[CONF_NATIVE_VALUE_TEMPLATES]["source_entity"] == (
        "{{ 'camera.front_door' }}"
    )


def test_reference_light_generates_boolean_and_brightness_templates(hass):
    hass.states.async_set(
        "light.desk",
        "on",
        {"brightness": 128, CONF_ICON: "mdi:desk-lamp"},
    )

    defaults = _reference_entity_defaults(hass, ["light.desk"])

    assert defaults[CONF_NATIVE_VALUE_TEMPLATES]["is_on"] == (
        "{{ states('light.desk') not in ['off', 'unknown', 'unavailable'] }}"
    )
    brightness_template = defaults[CONF_NATIVE_VALUE_TEMPLATES]["brightness"]
    assert Template(brightness_template, hass).async_render(parse_result=True) == 128
    hass.states.async_set("light.desk", "on", {"brightness": None})
    assert Template(brightness_template, hass).async_render(parse_result=True) == 128
    assert defaults[CONF_AVAILABILITY_TEMPLATE] == (
        "{{ states('light.desk') not in ['unknown', 'unavailable'] }}"
    )
    assert defaults[CONF_ICON] == "mdi:desk-lamp"
    assert defaults[CONF_ICON_TEMPLATE] == (
        "{{ state_attr('light.desk', 'icon') | default('', true) }}"
    )
    _, entity = _build_entity_config(_entity_input(defaults))
    assert entity[CONF_ICON] == "mdi:desk-lamp"
    assert entity[CONF_ICON_TEMPLATE] == (
        "{{ state_attr('light.desk', 'icon') | default('', true) }}"
    )
    assert CONF_ICON not in entity.get(CONF_ATTRIBUTES, {})


def test_reference_icon_uses_source_registry_original_icon_as_fallback(hass):
    """Sources without a state icon still seed a usable dynamic alias icon."""
    source_entry = er.async_get(hass).async_get_or_create(
        "switch",
        "test",
        "registry-icon-source",
        suggested_object_id="registry_icon_source",
        original_icon="mdi:toggle-switch-off-outline",
    )
    source_entity_id = source_entry.entity_id
    hass.states.async_set(source_entity_id, "off")

    defaults = _reference_entity_defaults(hass, [source_entity_id])

    assert defaults[CONF_ICON] == "mdi:toggle-switch-off-outline"
    assert defaults[CONF_ICON_TEMPLATE] == (
        f"{{{{ state_attr({source_entity_id!r}, 'icon') | default('', true) }}}}"
    )


@pytest.mark.parametrize(
    "domain,active_state,inactive_state,active_icon,inactive_icon",
    [
        ("light", "on", "off", "mdi:lightbulb", "mdi:lightbulb-off"),
        ("switch", "on", "off", "mdi:toggle-switch", "mdi:toggle-switch-off"),
        ("fan", "on", "off", "mdi:fan", "mdi:fan-off"),
        ("lock", "locked", "unlocked", "mdi:lock", "mdi:lock-open"),
        ("cover", "closed", "open", "mdi:window-shutter", "mdi:window-shutter-open"),
        ("media_player", "playing", "paused", "mdi:play-circle", "mdi:pause-circle"),
    ],
)
def test_reference_default_icon_branches_follow_state(
    hass, domain, active_state, inactive_state, active_icon, inactive_icon
):
    entity_id = f"{domain}.example"
    hass.states.async_set(entity_id, active_state)
    defaults = _reference_entity_defaults(hass, [entity_id])
    template = Template(defaults[CONF_ICON_TEMPLATE], hass)
    assert "{% if " in template.template
    assert "{% else %}" in template.template
    for state, expected in [
        (active_state, active_icon), (inactive_state, inactive_icon),
        ("unavailable", "mdi:help-circle-outline"),
        ("unknown", "mdi:help-circle-outline"), (active_state, active_icon),
    ]:
        hass.states.async_set(entity_id, state)
        assert template.async_render().strip() == expected


def test_reference_default_icon_includes_recovering_sources(hass):
    hass.states.async_set("light.one", "on")
    hass.states.async_set("light.two", "unavailable")
    defaults = _reference_entity_defaults(hass, ["light.one", "light.two"])
    template = Template(defaults[CONF_ICON_TEMPLATE], hass)
    assert template.async_render().strip() == "mdi:help-circle-outline"
    hass.states.async_set("light.two", "off")
    assert template.async_render().strip() == "mdi:lightbulb-off"
    hass.states.async_set("light.two", "on")
    assert template.async_render().strip() == "mdi:lightbulb"


def test_reference_dynamic_icon_edit_policies(hass):
    hass.states.async_set("switch.old", "on")
    hass.states.async_set("switch.new", "off")
    generated = _reference_entity_defaults(hass, ["switch.old"])
    reference = _reference_entity_defaults(hass, ["switch.new"])
    _, entity = _build_entity_config(_entity_input(generated))
    assert entity[CONF_ICON_TEMPLATE] == generated[CONF_ICON_TEMPLATE]
    profile = _auto_helper_profile(generated)
    refreshed = _reference_edit_defaults(generated, reference, profile)
    assert refreshed[CONF_ICON_TEMPLATE] == reference[CONF_ICON_TEMPLATE]
    customized = {**generated, CONF_ICON_TEMPLATE: "{{ 'mdi:star' }}"}
    refreshed = _reference_edit_defaults(customized, reference, profile)
    assert refreshed[CONF_ICON_TEMPLATE] == customized[CONF_ICON_TEMPLATE]
    forced = _reference_edit_defaults(
        customized, reference, profile, force_template_helper=True
    )
    assert forced[CONF_ICON_TEMPLATE] == reference[CONF_ICON_TEMPLATE]


def test_reference_ventilation_name_generates_stateful_icon_helper(hass):
    hass.states.async_set("fan.air_ventilator", "on")

    defaults = _reference_entity_defaults(hass, ["fan.air_ventilator"])

    assert defaults[CONF_ICON] == "mdi:hvac"
    assert defaults[CONF_ICON_TEMPLATE] == (
        "{{ 'mdi:hvac' if is_state('fan.air_ventilator', 'on') else "
        "'mdi:hvac-off' }}"
    )
    hass.states.async_set("fan.air_ventilator", "off")
    assert Template(defaults[CONF_ICON_TEMPLATE], hass).async_render() == "mdi:hvac-off"


def test_reference_icon_helper_ignores_unknown_sources_when_matching_types(hass):
    hass.states.async_set("fan.ventilator_one", "unknown", {CONF_ICON: "mdi:close"})
    hass.states.async_set("fan.ventilator_two", "on", {CONF_ICON: "mdi:hvac"})

    defaults = _reference_entity_defaults(
        hass, ["fan.ventilator_one", "fan.ventilator_two"]
    )

    assert defaults[CONF_ICON] == "mdi:hvac"
    assert "ventilator_one" not in defaults[CONF_ICON_TEMPLATE]
    assert Template(defaults[CONF_ICON_TEMPLATE], hass).async_render() == "mdi:hvac"


def test_reference_icon_helper_does_not_merge_incompatible_live_types(hass):
    hass.states.async_set("fan.air_ventilator", "on")
    hass.states.async_set("switch.air_ventilator", "on")

    defaults = _reference_entity_defaults(
        hass, ["fan.air_ventilator", "switch.air_ventilator"]
    )

    assert defaults[CONF_ICON_TEMPLATE] != (
        "{{ 'mdi:hvac' if is_state('fan.air_ventilator', 'on') or "
        "is_state('switch.air_ventilator', 'on') else 'mdi:hvac-off' }}"
    )


def test_reference_tts_generates_language_and_option_templates(hass):
    hass.states.async_set(
        "tts.house_voice",
        "ready",
        {
            "friendly_name": "House Voice",
            "supported_languages": ["en", "ko"],
            "default_language": "ko",
            "supported_options": ["voice"],
            "default_options": {"voice": "female"},
        },
    )

    defaults = _reference_entity_defaults(hass, ["tts.house_voice"])
    native_templates = defaults[CONF_NATIVE_VALUE_TEMPLATES]

    assert defaults[CONF_PLATFORM] == "tts"
    assert {
        property_name: Template(template, hass).async_render(parse_result=True)
        for property_name, template in native_templates.items()
    } == {
        "supported_languages": ["en", "ko"],
        "default_language": "ko",
        "supported_options": ["voice"],
        "default_options": {"voice": "female"},
    }


def test_reference_entity_defaults_combines_date_sources_with_latest_template(hass):
    hass.states.async_set("date.started", "2026-08-01")
    hass.states.async_set("date.finished", "2026-08-04")

    defaults = _reference_entity_defaults(
        hass,
        ["date.started", "date.finished"],
    )

    assert defaults[CONF_PLATFORM] == "date"
    assert defaults[CONF_INITIAL_VALUE] == "unknown"
    assert "sort | last" in defaults[CONF_VALUE_TEMPLATE]


def test_reference_entity_defaults_combines_time_sources_with_latest_template(hass):
    hass.states.async_set("time.morning", "08:30:00")
    hass.states.async_set("time.evening", "21:15:00")

    defaults = _reference_entity_defaults(
        hass,
        ["time.morning", "time.evening"],
    )

    assert defaults[CONF_PLATFORM] == "time"
    assert defaults[CONF_INITIAL_VALUE] == "unknown"
    assert "sort | last" in defaults[CONF_VALUE_TEMPLATE]


def test_reference_entity_defaults_combines_datetime_sources_with_latest_template(hass):
    # Lexicographic order picks first_seen, but last_seen is the later instant.
    hass.states.async_set("datetime.first_seen", "2026-08-04T00:30:00+09:00")
    hass.states.async_set("datetime.last_seen", "2026-08-03T20:00:00+00:00")

    defaults = _reference_entity_defaults(
        hass,
        ["datetime.first_seen", "datetime.last_seen"],
    )

    assert defaults[CONF_PLATFORM] == "datetime"
    assert defaults[CONF_INITIAL_VALUE] == "unknown"
    assert "as_timestamp" in defaults[CONF_VALUE_TEMPLATE]
    assert (
        Template(defaults[CONF_VALUE_TEMPLATE], hass).async_render(
            variables={
                "first_seen": "2026-08-04T00:30:00+09:00",
                "last_seen": "2026-08-03T20:00:00+00:00",
            },
            parse_result=False,
        )
        == "2026-08-03T20:00:00+00:00"
    )


def test_reference_entity_defaults_combines_enum_sources_with_first_available_template(
    hass,
):
    hass.states.async_set("select.primary_mode", "unknown")
    hass.states.async_set("input_select.fallback_mode", "eco")

    defaults = _reference_entity_defaults(
        hass,
        ["select.primary_mode", "input_select.fallback_mode"],
    )

    assert defaults[CONF_PLATFORM] == "select"
    assert defaults[CONF_INITIAL_VALUE] == "unknown"
    assert "values[0] if values else 'unknown'" in defaults[CONF_VALUE_TEMPLATE]


def test_reference_entity_defaults_creates_location_median_helper(hass):
    hass.states.async_set(
        "device_tracker.phone",
        "home",
        {"latitude": 37.5, "longitude": 127.0},
    )
    hass.states.async_set(
        "person.owner",
        "not_home",
        {"latitude": 37.6, "longitude": 127.1},
    )

    defaults = _reference_entity_defaults(
        hass,
        ["device_tracker.phone", "person.owner"],
    )

    assert defaults[CONF_PLATFORM] == "device_tracker"
    assert defaults[CONF_INITIAL_VALUE] == "not_home"
    assert defaults[CONF_VALUE_TEMPLATE] == ""
    assert _yaml_value(defaults[CONF_DOMAIN_OPTIONS_JSON]) == {
        CONF_LOCATION_HELPER: {
            "distance_threshold_meters": 300,
            "priority_window_seconds": 1800,
        },
    }
    assert defaults.get(CONF_ATTRIBUTES_JSON, "") == ""
    assert CONF_NATIVE_VALUE_TEMPLATES not in defaults


def test_multiple_geolocation_sources_use_device_tracker_location_helper(hass):
    hass.states.async_set(
        "geolocation.first",
        "Near home",
        {"latitude": 37.5, "longitude": 127.0},
    )
    hass.states.async_set(
        "geolocation.second",
        "Near work",
        {"latitude": 37.6, "longitude": 127.1},
    )

    defaults = _reference_entity_defaults(
        hass,
        ["geolocation.first", "geolocation.second"],
    )

    assert defaults[CONF_PLATFORM] == "device_tracker"
    assert defaults[CONF_VALUE_TEMPLATE] == ""
    assert CONF_LOCATION_HELPER in _yaml_value(defaults[CONF_DOMAIN_OPTIONS_JSON])


def test_reference_entity_defaults_uses_location_helper_for_single_location_source(
    hass,
):
    hass.states.async_set(
        "device_tracker.phone",
        "home",
        {
            ATTR_FRIENDLY_NAME: "Hwajin's iPhone 14 Pro (iCloud)",
            "latitude": 37.5,
            "longitude": 127.0,
            "battery_level": 55,
        },
    )

    defaults = _reference_entity_defaults(hass, ["device_tracker.phone"])

    assert defaults[CONF_PLATFORM] == "device_tracker"
    assert defaults[CONF_VALUE_TEMPLATE] == ""
    assert _yaml_value(defaults[CONF_DOMAIN_OPTIONS_JSON]) == {
        CONF_LOCATION_HELPER: {
            "distance_threshold_meters": 300,
            "priority_window_seconds": 1800,
        },
    }
    assert defaults.get(CONF_ATTRIBUTES_JSON, "") == ""
    assert CONF_NATIVE_VALUE_TEMPLATES not in defaults


def test_reference_entity_defaults_shortens_generated_combined_location_names(hass):
    long_name = (
        "Hwajin's iPhone 14 Pro (iCloud) "
        "(hwajin_s_iphone_14_pro_icloud) "
        "Hwajin's Apple Watch Ultra 2 (iCloud)"
    )
    hass.states.async_set(
        "device_tracker.phone",
        "home",
        {
            ATTR_FRIENDLY_NAME: long_name,
            "latitude": 37.5,
            "longitude": 127.0,
            "device_configuration": "large blob",
        },
    )
    hass.states.async_set(
        "person.owner",
        "not_home",
        {
            ATTR_FRIENDLY_NAME: "Hwajin Lee",
            "latitude": 37.6,
            "longitude": 127.1,
        },
    )

    defaults = _reference_entity_defaults(
        hass, ["device_tracker.phone", "person.owner"]
    )

    assert defaults[CONF_ENTITY_NAME].startswith(
        "Combined Hwajin's iPhone 14 Pro (iCloud)",
    )
    assert defaults[CONF_ENTITY_NAME].endswith("...")
    assert len(defaults[CONF_ENTITY_NAME]) <= 80
    assert "Apple Watch" not in defaults[CONF_ENTITY_NAME]
    assert defaults.get(CONF_ATTRIBUTES_JSON, "") == ""


def test_default_virtual_entity_id_shortens_generated_slug():
    entity_id = _default_virtual_entity_id(
        "device_tracker",
        "Combined " + ("very long source name " * 10),
    )

    assert entity_id.startswith("device_tracker.combined_very_long_source_name")
    assert len(entity_id.split(".", 1)[1]) <= 80


def test_build_device_config_supports_device_registry_metadata():
    device = _build_device_config(
        _entity_input(
            {
                CONF_DEVICE_ID: "laundry-appliance-1",
                CONF_DEVICE_MANUFACTURER: "Acme",
                CONF_DEVICE_MODEL: "Washer 9000",
                CONF_DEVICE_SW_VERSION: "2026.8",
                CONF_DEVICE_HW_VERSION: "rev-a",
                CONF_DEVICE_SERIAL_NUMBER: "SN-123",
                CONF_DEVICE_CONFIGURATION_URL: "https://example.test/laundry",
                CONF_DEVICE_SUGGESTED_AREA: "Laundry Room",
                CONF_DEVICE_VIA_DEVICE_ID: "parent-device-id",
            }
        ),
        "Laundry",
    )

    assert device == {
        ATTR_DEVICE_ID: "laundry-appliance-1",
        CONF_NAME: "Laundry",
        CONF_MANUFACTURER: "Acme",
        CONF_MODEL: "Washer 9000",
        CONF_SW_VERSION: "2026.8",
        CONF_HW_VERSION: "rev-a",
        CONF_SERIAL_NUMBER: "SN-123",
        CONF_CONFIGURATION_URL: "https://example.test/laundry",
        CONF_SUGGESTED_AREA: "Laundry Room",
        CONF_VIA_DEVICE_ID: "parent-device-id",
    }


@pytest.mark.parametrize("url", ["-", "example.test", "https://", "ftp://example.test"])
def test_build_device_config_rejects_invalid_configuration_url(url):
    from custom_components.virtual_layer.config_flow import InvalidConfigurationUrl

    with pytest.raises(InvalidConfigurationUrl):
        _build_device_config({CONF_DEVICE_CONFIGURATION_URL: url}, "Laundry")


@pytest.mark.parametrize("url", ["", "  ", "http://example.test", "https://example.test/path", "homeassistant://config/devices"])
def test_build_device_config_accepts_optional_configuration_url(url):
    device = _build_device_config({CONF_DEVICE_CONFIGURATION_URL: url}, "Laundry")
    assert device.get(CONF_CONFIGURATION_URL) == (url.strip() or None)


@pytest.mark.parametrize("url,expected", [
    ("-", ""), ("https://", ""), (None, ""),
    (" https://example.test/device ", "https://example.test/device"),
    ("homeassistant://config/devices", "homeassistant://config/devices"),
])
def test_existing_device_url_prefill_does_not_block_entity_add(url, expected):
    from copy import deepcopy
    from custom_components.virtual_layer.config_flow import _with_existing_device_defaults

    options = {ATTR_DEVICES: {"Device": []}, ATTR_DEVICE_ATTRIBUTES: {"Device": {
        ATTR_DEVICE_ID: "stable-id", CONF_CONFIGURATION_URL: url,
    }}}
    snapshot = deepcopy(options)
    defaults = _with_existing_device_defaults({}, options, "Device")
    assert defaults[CONF_DEVICE_CONFIGURATION_URL] == expected
    assert _build_device_config(defaults, "Device").get(CONF_CONFIGURATION_URL) == (expected or None)
    assert options == snapshot


@pytest.mark.parametrize("url,collapsed", [("-", False), ("https://", False), ("", True), ("https://example.test", True)])
def test_invalid_device_url_is_visible_in_entity_form(url, collapsed):
    schema = _entity_schema(_entity_input({CONF_DEVICE_CONFIGURATION_URL: url}))
    sections = {key.schema: value for key, value in schema.schema.items()}
    assert sections[CONF_DEVICE_DETAILS].options["collapsed"] is collapsed


def test_build_device_config_generates_device_id_independently_from_name():
    first = _build_device_config(_entity_input(), "Laundry")
    second = _build_device_config(_entity_input(), "Laundry")

    assert first[CONF_NAME] == second[CONF_NAME] == "Laundry"
    assert first[ATTR_DEVICE_ID] != "Laundry"
    assert first[ATTR_DEVICE_ID] != second[ATTR_DEVICE_ID]


def test_build_entity_config_requires_entity_id_domain_to_match_platform():
    with pytest.raises(InvalidEntityId):
        _build_entity_config(
            _entity_input(
                {
                    ATTR_ENTITY_ID: "switch.washer_phase",
                    CONF_PLATFORM: "sensor",
                }
            )
        )


def test_build_entity_config_rejects_non_object_json_fields():
    with pytest.raises(InvalidJson) as err:
        _build_entity_config(
            _entity_input(
                {
                    CONF_ATTRIBUTES_JSON: '["not", "object"]',
                }
            )
        )

    assert err.value.field_name == CONF_ATTRIBUTES_JSON


def test_build_entity_config_adds_number_defaults():
    _, entity = _build_entity_config(
        _entity_input(
            {
                CONF_PLATFORM: "number",
                CONF_INITIAL_VALUE: "10",
            }
        )
    )

    assert entity[CONF_MIN] == 0
    assert entity[CONF_MAX] == 100


@pytest.mark.parametrize(("field", "value"), [
    (CONF_ICON, "-"), (CONF_ICON, {"icon": "mdi:test"}),
    (CONF_PULL_INTERVAL, -1), (CONF_PULL_INTERVAL, True),
    (CONF_PULL_INTERVAL, False), (CONF_PULL_INTERVAL, 1.5),
    (CONF_PULL_INTERVAL, 2**63), (CONF_PULL_INTERVAL, float("inf")),
    (CONF_PULL_INTERVAL, "NaN"), (CONF_PULL_INTERVAL, []),
])
def test_build_entity_config_rejects_unusable_common_values(field, value):
    from custom_components.virtual_layer.config_flow import InvalidFieldValue

    with pytest.raises(InvalidFieldValue) as err:
        _build_entity_config(_entity_input({field: value}))
    assert err.value.field_name == field


def test_build_entity_config_supports_attribute_sources_and_pull_interval():
    _, entity = _build_entity_config(
        _entity_input(
            {
                CONF_PULL_INTERVAL: 30,
                CONF_ATTRIBUTE_SOURCES_JSON: (
                    '{"battery": "sensor.remote.battery_level", '
                    '"phase": {"entity_id": "sensor.washer", "attribute": "state"}}'
                ),
            }
        )
    )

    assert entity[CONF_PULL_INTERVAL] == 30
    assert entity[CONF_ATTRIBUTE_SOURCES] == {
        "battery": {
            ATTR_ENTITY_ID: "sensor.remote",
            CONF_ATTRIBUTE: "battery_level",
        },
        "phase": {
            ATTR_ENTITY_ID: "sensor.washer",
            CONF_ATTRIBUTE: "state",
        },
    }


@pytest.mark.parametrize("interval", [0, 60, 3600])
def test_attribute_retention_settings_roundtrip_in_advanced_form(interval):
    values = _entity_input({
        "diagnostic_interval": interval,
        "attribute_cleanup_interval": interval,
        "diagnostic_details": False,
        "diagnostic_attributes": "trace, service_debug\ntrace",
    })
    _, entity = _build_entity_config(values)
    for field in ("diagnostic_interval", "attribute_cleanup_interval"):
        assert entity.get(field, 0 if field == "attribute_cleanup_interval" else 300) == interval
    assert entity["diagnostic_details"] is False
    defaults = _entity_form_defaults("Laundry", entity)
    schema_defaults = _flatten_entity_form_sections(_entity_schema(defaults)({}))
    assert schema_defaults["diagnostic_interval"] == interval
    assert schema_defaults["attribute_cleanup_interval"] == interval
    assert schema_defaults["diagnostic_details"] is False
    assert entity["diagnostic_attributes"] == ["trace", "service_debug"]
    assert schema_defaults["diagnostic_attributes"] == "trace\nservice_debug"


@pytest.mark.parametrize("field", ["diagnostic_interval", "attribute_cleanup_interval"])
@pytest.mark.parametrize("value", [-1, True, 1.5, float("nan"), float("inf"), 2**63, "invalid"])
def test_attribute_retention_rejects_unschedulable_intervals(field, value):
    with pytest.raises(InvalidFieldValue) as error:
        _build_entity_config(_entity_input({field: value}))
    assert error.value.field_name == field


def test_build_entity_config_supports_template_sources_for_composite_values():
    _, entity = _build_entity_config(
        _entity_input(
            {
                CONF_TEMPLATE_SOURCES_JSON: (
                    '{"power": "sensor.washer_power", '
                    '"door": "binary_sensor.washer_door.state", '
                    '"humidity": {"entity_id": "sensor.laundry", "attribute": "humidity"}}'
                ),
                CONF_VALUE_TEMPLATE: (
                    "{% if power|float(0) > 10 and door == 'off' %}"
                    "running"
                    "{% else %}"
                    "idle"
                    "{% endif %}"
                ),
            }
        )
    )

    assert entity[CONF_TEMPLATE_SOURCES] == {
        "power": {
            ATTR_ENTITY_ID: "sensor.washer_power",
            CONF_ATTRIBUTE: "state",
        },
        "door": {
            ATTR_ENTITY_ID: "binary_sensor.washer_door",
            CONF_ATTRIBUTE: "state",
        },
        "humidity": {
            ATTR_ENTITY_ID: "sensor.laundry",
            CONF_ATTRIBUTE: "humidity",
        },
    }
    assert "power|float" in entity[CONF_VALUE_TEMPLATE]


def test_build_camera_alias_adds_source_subscription_and_state_template():
    _, entity = _build_entity_config(
        _entity_input(
            {
                CONF_PLATFORM: "camera",
                CONF_INITIAL_VALUE: "off",
                CONF_DOMAIN_OPTIONS_JSON: '{"source_entity": "camera.front_door"}',
            }
        )
    )

    assert entity["source_entity"] == "camera.front_door"
    assert entity[CONF_SOURCE_ENTITIES] == ["camera.front_door"]
    assert entity[CONF_VALUE_TEMPLATE] == "{{ states('camera.front_door') }}"


def test_build_entity_config_accepts_common_icon_and_template_for_native_domains():
    _, entity = _build_entity_config(
        _entity_input(
            {
                CONF_PLATFORM: "binary_sensor",
                CONF_ICON: "mdi:door-open",
                CONF_ICON_TEMPLATE: (
                    "{{ 'mdi:door-open' if this.state == 'on' else 'mdi:door-closed' }}"
                ),
            }
        )
    )

    assert entity[CONF_ICON] == "mdi:door-open"
    assert entity[CONF_ICON_TEMPLATE] == (
        "{{ 'mdi:door-open' if this.state == 'on' else 'mdi:door-closed' }}"
    )


def test_build_camera_alias_rejects_non_camera_source():
    with pytest.raises(InvalidDomainOptions):
        _build_entity_config(
            _entity_input(
                {
                    CONF_PLATFORM: "camera",
                    CONF_DOMAIN_OPTIONS_JSON: '{"source_entity": "sensor.front_door"}',
                }
            )
        )


def test_build_entity_config_rejects_explicit_self_references():
    with pytest.raises(InvalidEntityReference) as err:
        _build_entity_config(
            _entity_input(
                {
                    ATTR_ENTITY_ID: "sensor.self_referencing",
                    CONF_SOURCE_ENTITIES_TEXT: "sensor.self_referencing",
                }
            )
        )

    assert err.value.field_name == CONF_SOURCE_ENTITIES_TEXT


def test_build_camera_alias_rejects_itself_as_source():
    with pytest.raises(InvalidEntityReference) as err:
        _build_entity_config(
            _entity_input(
                {
                    ATTR_ENTITY_ID: "camera.self_alias",
                    CONF_PLATFORM: "camera",
                    CONF_DOMAIN_OPTIONS_JSON: '{"source_entity": "camera.self_alias"}',
                }
            )
        )

    assert err.value.field_name == CONF_DOMAIN_OPTIONS_JSON


def test_build_generic_entity_keeps_direct_domain_options():
    _, entity = _build_entity_config(
        _entity_input(
            {
                CONF_PLATFORM: "weather",
                CONF_DOMAIN_OPTIONS_JSON: (
                    '{"temperature": 21.5, "humidity": 48, '
                    '"forecast_provider": "virtual"}'
                ),
            }
        )
    )

    assert entity["temperature"] == 21.5
    assert entity["humidity"] == 48
    assert entity["forecast_provider"] == "virtual"


def test_entity_form_preserves_generic_direct_domain_options_for_editing():
    defaults = _entity_form_defaults(
        "Weather",
        {
            CONF_PLATFORM: "weather",
            CONF_NAME: "Virtual Forecast",
            "temperature": 21.5,
            "humidity": 48,
        },
    )

    assert _yaml_value(defaults[CONF_DOMAIN_OPTIONS_JSON]) == {
        "humidity": 48,
        "temperature": 21.5,
    }


def test_auto_helper_refresh_replaces_only_generated_helper_fields():
    current = {
        CONF_DEVICE_NAME: "Custom Device",
        CONF_ENTITY_NAME: "Custom Name",
        CONF_PLATFORM: "sensor",
        CONF_INITIAL_VALUE: "10",
        CONF_SOURCE_ENTITIES_TEXT: "sensor.old",
        CONF_TEMPLATE_SOURCES_JSON: '{"old": "sensor.old"}',
        CONF_VALUE_TEMPLATE: "{{ old }}",
        CONF_ATTRIBUTES_JSON: '{"battery": 50}',
        CONF_ATTRIBUTE_SOURCES_JSON: "",
        CONF_ATTRIBUTE_TEMPLATES_JSON: '{"old": "{{ old }}"}',
        CONF_DOMAIN_OPTIONS_JSON: '{"old_option": true}',
    }
    reference = {
        CONF_PLATFORM: "sensor",
        CONF_INITIAL_VALUE: "20",
        CONF_SOURCE_ENTITIES_TEXT: "sensor.new",
        CONF_TEMPLATE_SOURCES_JSON: '{"new": "sensor.new"}',
        CONF_VALUE_TEMPLATE: "{{ new }}",
        CONF_ATTRIBUTES_JSON: '{"battery": 90}',
    }

    refreshed = _reference_edit_defaults(current, reference, auto_helper=True)

    assert refreshed[CONF_DEVICE_NAME] == "Custom Device"
    assert refreshed[CONF_ENTITY_NAME] == "Custom Name"
    assert refreshed[CONF_SOURCE_ENTITIES_TEXT] == "sensor.new"
    assert refreshed[CONF_VALUE_TEMPLATE] == "{{ new }}"
    assert refreshed[CONF_ATTRIBUTES_JSON] == '{"battery": 90}'
    assert refreshed[CONF_ATTRIBUTE_TEMPLATES_JSON] == ""
    assert CONF_DOMAIN_OPTIONS_JSON not in refreshed


def test_custom_template_fields_are_preserved_while_generated_fields_refresh():
    generated = {
        CONF_PLATFORM: "sensor",
        CONF_SOURCE_ENTITIES_TEXT: "sensor.old",
        CONF_TEMPLATE_SOURCES_JSON: '{"old": "sensor.old"}',
        CONF_VALUE_TEMPLATE: "{{ old }}",
        CONF_ATTRIBUTES_JSON: "",
        CONF_ATTRIBUTE_SOURCES_JSON: "",
        CONF_ATTRIBUTE_TEMPLATES_JSON: "",
        CONF_DOMAIN_OPTIONS_JSON: "",
        CONF_INITIAL_VALUE: "10",
    }
    current = {
        **generated,
        CONF_VALUE_TEMPLATE: "{{ old | float(0) * 2 }}",
    }
    reference = {
        CONF_PLATFORM: "sensor",
        CONF_SOURCE_ENTITIES_TEXT: "sensor.new",
        CONF_TEMPLATE_SOURCES_JSON: '{"new": "sensor.new"}',
        CONF_VALUE_TEMPLATE: "{{ new }}",
        CONF_ATTRIBUTES_JSON: "",
        CONF_INITIAL_VALUE: "20",
    }
    entity = {}
    generated_profile = _auto_helper_profile(generated)

    refreshed = _reference_edit_defaults(current, reference, generated_profile)

    assert refreshed[CONF_SOURCE_ENTITIES_TEXT] == "sensor.new"
    assert refreshed[CONF_TEMPLATE_SOURCES_JSON] == current[CONF_TEMPLATE_SOURCES_JSON]
    assert refreshed[CONF_VALUE_TEMPLATE] == current[CONF_VALUE_TEMPLATE]
    assert refreshed[CONF_INITIAL_VALUE] == reference[CONF_INITIAL_VALUE]
    _set_auto_helper_profile(entity, current, reference, generated_profile)

    assert entity["auto_helper"] == _auto_helper_profile(reference)


def test_unrelated_custom_field_does_not_block_generated_template_refresh():
    generated = {
        CONF_PLATFORM: "sensor",
        CONF_INITIAL_VALUE: "10",
        CONF_SOURCE_ENTITIES_TEXT: "sensor.old",
        CONF_TEMPLATE_SOURCES_JSON: '{"old": "sensor.old"}',
        CONF_VALUE_TEMPLATE: "{{ old }}",
        CONF_ATTRIBUTES_JSON: '{"battery": 50}',
    }
    current = {
        **generated,
        CONF_INITIAL_VALUE: "manually-set",
        CONF_ATTRIBUTES_JSON: '{"battery": 75}',
    }
    reference = {
        CONF_PLATFORM: "sensor",
        CONF_INITIAL_VALUE: "20",
        CONF_SOURCE_ENTITIES_TEXT: "sensor.new",
        CONF_TEMPLATE_SOURCES_JSON: '{"new": "sensor.new"}',
        CONF_VALUE_TEMPLATE: "{{ new }}",
        CONF_ATTRIBUTES_JSON: '{"battery": 90}',
    }

    refreshed = _reference_edit_defaults(
        current,
        reference,
        _auto_helper_profile(generated),
    )

    assert refreshed[CONF_SOURCE_ENTITIES_TEXT] == "sensor.new"
    assert refreshed[CONF_TEMPLATE_SOURCES_JSON] == '{"new": "sensor.new"}'
    assert refreshed[CONF_VALUE_TEMPLATE] == "{{ new }}"
    assert refreshed[CONF_INITIAL_VALUE] == "manually-set"
    assert refreshed[CONF_ATTRIBUTES_JSON] == '{"battery": 75}'


def test_auto_helper_refreshes_generated_climate_modes_but_preserves_custom_modes():
    generated = {
        CONF_PLATFORM: "climate",
        CONF_INITIAL_VALUE: "cool",
        CONF_SOURCE_ENTITIES_TEXT: "climate.old",
        CONF_TEMPLATE_SOURCES_JSON: '{"old": "climate.old"}',
        CONF_VALUE_TEMPLATE: "{{ old }}",
        "hvac_modes": ["off", "cool"],
        "fan_modes": ["auto", "turbo"],
        "fan_mode": "auto",
        "preset_modes": ["none", "sleep"],
        "preset_mode": "none",
        "swing_modes": [],
    }
    reference = {
        CONF_PLATFORM: "climate",
        CONF_INITIAL_VALUE: "heat",
        CONF_SOURCE_ENTITIES_TEXT: "climate.new",
        CONF_TEMPLATE_SOURCES_JSON: '{"new": "climate.new"}',
        CONF_VALUE_TEMPLATE: "{{ new }}",
        "hvac_modes": ["off", "heat"],
        "fan_modes": ["low", "high"],
        "fan_mode": "low",
        "preset_modes": ["none", "eco"],
        "preset_mode": "eco",
    }

    refreshed = _reference_edit_defaults(
        generated,
        reference,
        _auto_helper_profile(generated),
    )
    assert refreshed["hvac_modes"] == ["off", "heat"]
    assert refreshed["fan_modes"] == ["low", "high"]
    assert refreshed["fan_mode"] == "low"
    assert refreshed["preset_mode"] == "eco"
    assert "swing_modes" not in refreshed

    customized = {
        **generated,
        "fan_modes": ["auto", "quiet"],
        "fan_mode": "quiet",
    }
    refreshed_custom = _reference_edit_defaults(
        customized,
        reference,
        _auto_helper_profile(generated),
    )
    assert refreshed_custom["fan_modes"] == ["auto", "quiet"]
    assert refreshed_custom["fan_mode"] == "quiet"
    assert refreshed_custom["preset_modes"] == ["none", "eco"]


def test_auto_helper_refreshes_generated_boiler_actions_but_preserves_custom_actions():
    old_generated_actions = {
        "turn_on": [
            {
                "action": "switch.turn_off",
                "target": {ATTR_ENTITY_ID: "switch.hot_water"},
            },
            {
                "action": "climate.set_hvac_mode",
                "data": {"hvac_mode": "heat"},
                "target": {ATTR_ENTITY_ID: "climate.boiler"},
            },
        ],
        "turn_off": [
            {
                "action": "climate.set_hvac_mode",
                "data": {"hvac_mode": "off"},
                "target": {ATTR_ENTITY_ID: "climate.boiler"},
            },
            {
                "action": "switch.turn_on",
                "target": {ATTR_ENTITY_ID: "switch.hot_water"},
            },
        ],
    }
    current_generated_actions = {
        "turn_on": [
            {
                "action": "switch.turn_on",
                "target": {ATTR_ENTITY_ID: "switch.hot_water"},
            },
            {
                "action": "climate.set_hvac_mode",
                "data": {"hvac_mode": "heat"},
                "target": {ATTR_ENTITY_ID: "climate.boiler"},
            },
        ],
        "turn_off": [
            {
                "action": "switch.turn_on",
                "target": {ATTR_ENTITY_ID: "switch.hot_water"},
            },
            {
                "action": "climate.set_hvac_mode",
                "data": {"hvac_mode": "fan_only"},
                "target": {ATTR_ENTITY_ID: "climate.boiler"},
            },
        ],
    }
    generated = {
        CONF_PLATFORM: "climate",
        CONF_SOURCE_ENTITIES_TEXT: "climate.boiler\nswitch.hot_water",
        CONF_COMMAND_ACTIONS_JSON: json.dumps(old_generated_actions),
    }
    reference = {
        CONF_PLATFORM: "climate",
        CONF_SOURCE_ENTITIES_TEXT: "climate.boiler\nswitch.hot_water",
        CONF_COMMAND_ACTIONS_JSON: json.dumps(current_generated_actions),
    }

    refreshed = _reference_edit_defaults(
        generated,
        reference,
        _auto_helper_profile(generated),
    )
    assert _yaml_value(refreshed[CONF_COMMAND_ACTIONS_JSON]) == (
        current_generated_actions
    )

    customized = {
        **generated,
        CONF_COMMAND_ACTIONS_JSON: json.dumps(
            {
                "turn_on": old_generated_actions["turn_on"],
                "turn_off": [{"action": "script.custom_boiler_off"}],
            }
        ),
    }
    refreshed_custom = _reference_edit_defaults(
        customized,
        reference,
        _auto_helper_profile(generated),
    )
    assert _yaml_value(refreshed_custom[CONF_COMMAND_ACTIONS_JSON]) == {
        "turn_on": current_generated_actions["turn_on"],
        "turn_off": [{"action": "script.custom_boiler_off"}],
    }

    forced = _reference_edit_defaults(
        customized,
        reference,
        _auto_helper_profile(generated),
        force_template_helper=True,
    )
    assert _yaml_value(forced[CONF_COMMAND_ACTIONS_JSON]) == (current_generated_actions)


def test_auto_helper_refreshes_native_jinja_per_field_and_preserves_custom_values():
    generated = {
        CONF_PLATFORM: "climate",
        CONF_SOURCE_ENTITIES_TEXT: "climate.old",
        CONF_AVAILABILITY_TEMPLATE: "{{ states('climate.old') != 'unavailable' }}",
        CONF_ICON_TEMPLATE: "{{ state_attr('climate.old', 'icon') }}",
        CONF_NATIVE_VALUE_TEMPLATES: {
            "hvac_mode": "{{ states('climate.old') }}",
            "fan_mode": "{{ state_attr('climate.old', 'fan_mode') }}",
        },
    }
    current = {
        **generated,
        CONF_AVAILABILITY_TEMPLATE: "{{ true }}",
        CONF_NATIVE_VALUE_TEMPLATES: {
            **generated[CONF_NATIVE_VALUE_TEMPLATES],
            "fan_mode": "{{ 'quiet' }}",
        },
    }
    reference = {
        CONF_PLATFORM: "climate",
        CONF_SOURCE_ENTITIES_TEXT: "climate.new",
        CONF_AVAILABILITY_TEMPLATE: "{{ states('climate.new') != 'unavailable' }}",
        CONF_ICON_TEMPLATE: "{{ state_attr('climate.new', 'icon') }}",
        CONF_NATIVE_VALUE_TEMPLATES: {
            "hvac_mode": "{{ states('climate.new') }}",
            "fan_mode": "{{ state_attr('climate.new', 'fan_mode') }}",
            "preset_mode": "{{ state_attr('climate.new', 'preset_mode') }}",
        },
    }

    refreshed = _reference_edit_defaults(
        current,
        reference,
        _auto_helper_profile(generated),
    )

    assert refreshed[CONF_NATIVE_VALUE_TEMPLATES] == {
        "hvac_mode": "{{ states('climate.new') }}",
        "fan_mode": "{{ 'quiet' }}",
        "preset_mode": "{{ state_attr('climate.new', 'preset_mode') }}",
    }
    assert refreshed[CONF_AVAILABILITY_TEMPLATE] == "{{ true }}"
    assert refreshed[CONF_ICON_TEMPLATE] == "{{ state_attr('climate.new', 'icon') }}"

    forced = _reference_edit_defaults(
        current,
        reference,
        _auto_helper_profile(generated),
        force_template_helper=True,
    )
    assert forced[CONF_NATIVE_VALUE_TEMPLATES] == reference[CONF_NATIVE_VALUE_TEMPLATES]


def test_auto_helper_refreshes_icon_and_availability_per_field():
    generated = {
        CONF_PLATFORM: "sensor",
        CONF_SOURCE_ENTITIES_TEXT: "sensor.old",
        CONF_AVAILABILITY_TEMPLATE: "{{ states('sensor.old') != 'unavailable' }}",
        CONF_ICON: "mdi:old-source",
        CONF_ICON_TEMPLATE: "{{ state_attr('sensor.old', 'icon') }}",
    }
    reference = {
        CONF_PLATFORM: "sensor",
        CONF_SOURCE_ENTITIES_TEXT: "sensor.new",
        CONF_AVAILABILITY_TEMPLATE: "{{ states('sensor.new') != 'unavailable' }}",
        CONF_ICON: "mdi:new-source",
        CONF_ICON_TEMPLATE: "{{ state_attr('sensor.new', 'icon') }}",
    }
    customized = {
        **generated,
        CONF_AVAILABILITY_TEMPLATE: "{{ true }}",
    }

    refreshed = _reference_edit_defaults(
        customized,
        reference,
        _auto_helper_profile(generated),
    )
    assert refreshed[CONF_AVAILABILITY_TEMPLATE] == "{{ true }}"
    assert refreshed[CONF_ICON] == reference[CONF_ICON]
    assert refreshed[CONF_ICON_TEMPLATE] == reference[CONF_ICON_TEMPLATE]

    customized_icon = {
        **customized,
        CONF_ICON: "mdi:account-edit",
    }
    refreshed_custom_icon = _reference_edit_defaults(
        customized_icon,
        reference,
        _auto_helper_profile(generated),
    )
    assert refreshed_custom_icon[CONF_ICON] == "mdi:account-edit"

    forced = _reference_edit_defaults(
        customized,
        reference,
        _auto_helper_profile(generated),
        force_template_helper=True,
    )
    assert forced[CONF_AVAILABILITY_TEMPLATE] == reference[CONF_AVAILABILITY_TEMPLATE]
    assert forced[CONF_ICON] == reference[CONF_ICON]
    assert forced[CONF_ICON_TEMPLATE] == reference[CONF_ICON_TEMPLATE]


def test_auto_helper_refreshes_attribute_jinja_per_key_and_removes_stale_helpers():
    generated = {
        CONF_PLATFORM: "sensor",
        CONF_SOURCE_ENTITIES_TEXT: "sensor.old",
        CONF_ATTRIBUTE_TEMPLATES_JSON: json.dumps(
            {
                "generated": "{{ state_attr('sensor.old', 'generated') }}",
                "removed": "{{ state_attr('sensor.old', 'removed') }}",
                "customized": "{{ state_attr('sensor.old', 'customized') }}",
            }
        ),
    }
    current = {
        **generated,
        CONF_ATTRIBUTE_TEMPLATES_JSON: json.dumps(
            {
                "generated": "{{ state_attr('sensor.old', 'generated') }}",
                "removed": "{{ state_attr('sensor.old', 'removed') }}",
                "customized": "{{ 42 }}",
            }
        ),
    }
    reference = {
        CONF_PLATFORM: "sensor",
        CONF_SOURCE_ENTITIES_TEXT: "sensor.new",
        CONF_ATTRIBUTE_TEMPLATES_JSON: json.dumps(
            {
                "generated": "{{ state_attr('sensor.new', 'generated') }}",
                "added": "{{ state_attr('sensor.new', 'added') }}",
                "customized": "{{ state_attr('sensor.new', 'customized') }}",
            }
        ),
    }

    refreshed = _reference_edit_defaults(
        current,
        reference,
        _auto_helper_profile(generated),
    )

    assert _yaml_value(refreshed[CONF_ATTRIBUTE_TEMPLATES_JSON]) == {
        "added": "{{ state_attr('sensor.new', 'added') }}",
        "customized": "{{ 42 }}",
        "generated": "{{ state_attr('sensor.new', 'generated') }}",
    }

    forced = _reference_edit_defaults(
        current,
        reference,
        _auto_helper_profile(generated),
        force_template_helper=True,
    )
    assert _yaml_value(forced[CONF_ATTRIBUTE_TEMPLATES_JSON]) == _yaml_value(
        reference[CONF_ATTRIBUTE_TEMPLATES_JSON]
    )


def test_auto_helper_profile_normalizes_stored_template_source_references():
    generated = {
        CONF_PLATFORM: "binary_sensor",
        CONF_INITIAL_VALUE: "off",
        CONF_SOURCE_ENTITIES_TEXT: "binary_sensor.door_5\nbinary_sensor.door_6",
        CONF_TEMPLATE_SOURCES_JSON: (
            '{"door_5": "binary_sensor.door_5", "door_6": "binary_sensor.door_6"}'
        ),
        CONF_VALUE_TEMPLATE: "{{ door_5 and door_6 }}",
    }
    stored = {
        **generated,
        CONF_TEMPLATE_SOURCES_JSON: (
            '{"door_5": {"attribute": "state", '
            '"entity_id": "binary_sensor.door_5"}, '
            '"door_6": {"attribute": "state", '
            '"entity_id": "binary_sensor.door_6"}}'
        ),
    }

    assert _auto_helper_profile(generated) == _auto_helper_profile(stored)


def test_auto_helper_refresh_updates_entity_id_domain_with_platform():
    current = {
        ATTR_ENTITY_ID: "sensor.combined_doors",
        CONF_PLATFORM: "sensor",
        CONF_SOURCE_ENTITIES_TEXT: "sensor.old",
    }
    reference = {
        CONF_PLATFORM: "binary_sensor",
        CONF_SOURCE_ENTITIES_TEXT: "binary_sensor.new",
    }

    refreshed = _reference_edit_defaults(current, reference, auto_helper=True)

    assert refreshed[CONF_PLATFORM] == "binary_sensor"
    assert refreshed[ATTR_ENTITY_ID] == "binary_sensor.combined_doors"


def test_entity_edit_defaults_recover_legacy_scalar_and_null_values():
    defaults = _entity_form_defaults(
        "Legacy",
        {
            CONF_PLATFORM: "device_tracker",
            CONF_NAME: None,
            ATTR_ENTITY_ID: None,
            CONF_INITIAL_VALUE: None,
            CONF_INITIAL_AVAILABILITY: "not-a-boolean",
            CONF_PERSISTENT: None,
            CONF_SOURCE_ENTITIES: "device_tracker.phone",
            CONF_PULL_INTERVAL: -10,
            CONF_VALUE_TEMPLATE: None,
            CONF_POLYGONAL_ZONE: {
                CONF_POLYGON_FILES: "/config/zones/home.geojson",
                CONF_POLYGON_STRATEGY: "broken",
                CONF_POLYGON_DISTANCE_METERS: "not-a-number",
                CONF_POLYGON_AWAY_STATE: None,
            },
        },
        {
            ATTR_DEVICE_ATTRIBUTES: {
                "Legacy": {
                    ATTR_DEVICE_ID: None,
                    CONF_MANUFACTURER: None,
                    CONF_VIA_DEVICE_ID: None,
                },
            },
        },
    )

    assert defaults[CONF_ENTITY_NAME] == "Virtual Entity"
    assert defaults[CONF_DEVICE_ID] == "Legacy"
    assert defaults[CONF_DEVICE_MANUFACTURER] == ""
    assert defaults[CONF_INITIAL_VALUE] == "unknown"
    assert defaults[CONF_INITIAL_AVAILABILITY] is True
    assert defaults[CONF_PERSISTENT] is True
    assert defaults[CONF_SOURCE_ENTITIES_TEXT] == "device_tracker.phone"
    assert defaults[CONF_PULL_INTERVAL] == 0
    assert defaults["polygon_files_text"] == "/config/zones/home.geojson"
    assert defaults["polygon_strategy"] == "majority"
    assert defaults["polygon_distance_meters"] == 300
    assert defaults["polygon_away_state"] == "not_home"
    assert _entity_schema(defaults)({})[CONF_PLATFORM] == "device_tracker"


def test_stored_entity_ids_keeps_valid_legacy_sources_and_drops_bad_values():
    assert _stored_entity_ids(
        "sensor.first, not-an-entity\nbinary_sensor.second",
    ) == ["sensor.first", "binary_sensor.second"]


def test_build_entity_config_rejects_invalid_template_source_entity_id():
    with pytest.raises(InvalidEntityReference) as err:
        _build_entity_config(
            _entity_input(
                {
                    CONF_TEMPLATE_SOURCES_JSON: '{"power": "not_an_entity"}',
                }
            )
        )

    assert err.value.field_name == CONF_TEMPLATE_SOURCES_JSON


def test_build_entity_config_rejects_invalid_attribute_source_shape():
    with pytest.raises(InvalidJson) as err:
        _build_entity_config(
            _entity_input(
                {
                    CONF_ATTRIBUTE_SOURCES_JSON: '{"battery": {"entity_id": "sensor.remote"}}',
                }
            )
        )

    assert err.value.field_name == CONF_ATTRIBUTE_SOURCES_JSON


def test_build_entity_config_rejects_invalid_attribute_source_entity_id():
    with pytest.raises(InvalidEntityReference) as err:
        _build_entity_config(
            _entity_input(
                {
                    CONF_ATTRIBUTE_SOURCES_JSON: '{"battery": "not_an_entity.battery_level"}',
                }
            )
        )

    assert err.value.field_name == CONF_ATTRIBUTE_SOURCES_JSON


def test_append_ui_entity_keeps_existing_options_immutable():
    original = {
        ATTR_DEVICES: {
            "Existing": [
                {CONF_PLATFORM: "sensor", CONF_NAME: "Existing Sensor"},
            ],
        },
        "other": "kept",
    }
    next_options = _append_ui_entity(
        original,
        "Laundry",
        {CONF_PLATFORM: "sensor", CONF_NAME: "Washer Phase"},
    )

    assert original[ATTR_DEVICES].keys() == {"Existing"}
    assert next_options["other"] == "kept"
    assert next_options[ATTR_DEVICES]["Laundry"][0].pop(ATTR_ENTITY_KEY)
    assert next_options[ATTR_DEVICES]["Laundry"] == [
        {CONF_PLATFORM: "sensor", CONF_NAME: "Washer Phase"},
    ]


def test_append_ui_entity_stores_device_attributes():
    next_options = _append_ui_entity(
        {ATTR_DEVICES: {}},
        "Laundry",
        {CONF_PLATFORM: "sensor", CONF_NAME: "Washer Phase"},
        {
            ATTR_DEVICE_ID: "laundry-1",
            CONF_NAME: "Laundry Device",
            CONF_MANUFACTURER: "Acme",
        },
    )

    assert next_options[ATTR_DEVICE_ATTRIBUTES] == {
        "laundry-1": {
            ATTR_DEVICE_ID: "laundry-1",
            CONF_NAME: "Laundry Device",
            CONF_MANUFACTURER: "Acme",
        },
    }


def test_append_ui_entity_reuses_existing_device_with_matching_device_id():
    options = {
        ATTR_DEVICES: {
            "Refrigerator Door": [{CONF_PLATFORM: "binary_sensor"}],
        },
        ATTR_DEVICE_ATTRIBUTES: {
            "Refrigerator Door": {
                ATTR_DEVICE_ID: "refrigerator-door-1",
                CONF_NAME: "Refrigerator Door",
            },
        },
    }

    next_options = _append_ui_entity(
        options,
        "A Different Display Name",
        {CONF_PLATFORM: "sensor", CONF_NAME: "Temperature"},
        {
            ATTR_DEVICE_ID: "refrigerator-door-1",
            CONF_NAME: "A Different Display Name",
        },
    )

    assert list(next_options[ATTR_DEVICES]) == ["Refrigerator Door"]
    assert len(next_options[ATTR_DEVICES]["Refrigerator Door"]) == 2
    assert next_options[ATTR_DEVICE_ATTRIBUTES]["Refrigerator Door"][CONF_NAME] == (
        "Refrigerator Door"
    )


def test_append_ui_entity_accepts_home_assistant_read_only_options():
    original = MappingProxyType(
        {
            ATTR_DEVICES: MappingProxyType(
                {
                    "Existing": [
                        MappingProxyType(
                            {
                                CONF_PLATFORM: "sensor",
                                CONF_NAME: "Existing Sensor",
                            }
                        ),
                    ],
                }
            ),
        }
    )

    next_options = _append_ui_entity(
        original,
        "Laundry",
        MappingProxyType(
            {
                CONF_PLATFORM: "sensor",
                CONF_NAME: "Washer Phase",
            }
        ),
    )

    assert next_options[ATTR_DEVICES]["Laundry"][0].pop(ATTR_ENTITY_KEY)
    assert next_options == {
        ATTR_DEVICES: {
            "Existing": [
                {CONF_PLATFORM: "sensor", CONF_NAME: "Existing Sensor"},
            ],
            "Laundry": [
                {CONF_PLATFORM: "sensor", CONF_NAME: "Washer Phase"},
            ],
        },
    }


def test_append_ui_entity_recovers_from_invalid_devices_options():
    next_options = _append_ui_entity(
        {ATTR_DEVICES: "bad-shape"},
        "Laundry",
        {CONF_PLATFORM: "sensor", CONF_NAME: "Washer Phase"},
    )

    assert next_options[ATTR_DEVICES]["Laundry"][0].pop(ATTR_ENTITY_KEY)
    assert next_options[ATTR_DEVICES] == {
        "Laundry": [
            {CONF_PLATFORM: "sensor", CONF_NAME: "Washer Phase"},
        ],
    }


def test_append_ui_entity_recovers_from_invalid_target_list_and_device_attributes():
    next_options = _append_ui_entity(
        {
            ATTR_DEVICES: {"Laundry": "bad-entity-list"},
            ATTR_DEVICE_ATTRIBUTES: "bad-device-attributes",
        },
        "Laundry",
        {CONF_PLATFORM: "sensor", CONF_NAME: "Washer Phase"},
        {ATTR_DEVICE_ID: "laundry-1", CONF_NAME: "Laundry"},
    )

    assert next_options[ATTR_DEVICES]["laundry-1"][0].pop(ATTR_ENTITY_KEY)
    assert next_options[ATTR_DEVICES]["laundry-1"] == [
        {CONF_PLATFORM: "sensor", CONF_NAME: "Washer Phase"},
    ]
    assert next_options[ATTR_DEVICE_ATTRIBUTES] == {
        "laundry-1": {ATTR_DEVICE_ID: "laundry-1", CONF_NAME: "Laundry"},
    }


def test_entity_choices_ignores_invalid_stored_options():
    assert _entity_choices({ATTR_DEVICES: "bad-shape"}) == {}
    assert _entity_choices(
        {
            ATTR_DEVICES: {
                "Laundry": [
                    "bad-entity",
                    {CONF_PLATFORM: "sensor", CONF_NAME: "Washer Phase"},
                ],
                "Broken": "not-a-list",
            },
        }
    ) == {
        _entity_key("Laundry", 1): "Washer Phase (sensor.washer_phase) · Laundry",
    }


def test_options_schema_allows_deleting_but_not_editing_invalid_stored_entity():
    schema = _options_schema(
        {
            ATTR_DEVICES: {"Broken": ["bad-entity"]},
        }
    )
    action_selector = next(iter(schema.schema.values()))

    assert action_selector.config["translation_key"] == "options_action"
    assert action_selector.config["options"] == [
        "add_entity",
        "delete_entity",
        "copy_device",
        "manage_devices",
        "delete_device",
        "finish",
    ]


def test_options_schema_groups_entity_and_device_management_actions_first():
    schema = _options_schema(
        {
            ATTR_DEVICES: {
                "Kitchen": [{CONF_PLATFORM: "sensor", CONF_NAME: "Temperature"}],
            },
        }
    )
    action_selector = next(iter(schema.schema.values()))

    assert action_selector.config["options"][:7] == [
        "add_entity",
        "edit_entity",
        "move_entities",
        "delete_entity",
        "copy_device",
        "manage_devices",
        "delete_device",
    ]
    assert action_selector.config["options"][7:] == [
        "copy_entity",
        "regenerate_entity_ids",
        "finish",
    ]


def test_managed_device_choices_show_stable_id_and_entity_count():
    choices = _managed_device_choices(
        {
            ATTR_DEVICES: {
                "Laundry": [
                    {CONF_PLATFORM: "sensor"},
                    {CONF_PLATFORM: "binary_sensor"},
                ],
            },
            ATTR_DEVICE_ATTRIBUTES: {
                "Laundry": {ATTR_DEVICE_ID: "laundry-1"},
            },
        }
    )

    assert choices == {"Laundry": "Laundry (laundry-1, 2 entities)"}


def test_replace_ui_device_renames_group_and_updates_shared_metadata():
    original = {
        ATTR_DEVICES: {
            "Laundry": [
                {CONF_PLATFORM: "sensor", CONF_NAME: "Washer Phase"},
                {CONF_PLATFORM: "binary_sensor", CONF_NAME: "Washer Door"},
            ],
        },
        ATTR_DEVICE_ATTRIBUTES: {
            "Laundry": {ATTR_DEVICE_ID: "laundry-old", CONF_NAME: "Laundry"},
        },
    }

    next_options = _replace_ui_device(
        original,
        "Laundry",
        "Laundry Room",
        {
            ATTR_DEVICE_ID: "laundry-new",
            CONF_NAME: "Laundry Room",
            CONF_MANUFACTURER: "Acme",
        },
    )

    assert "Laundry" not in next_options[ATTR_DEVICES]
    assert len(next_options[ATTR_DEVICES]["laundry-new"]) == 2
    assert next_options[ATTR_DEVICES]["laundry-new"] == original[ATTR_DEVICES]["Laundry"]
    assert next_options[ATTR_DEVICE_ATTRIBUTES]["laundry-new"] == {
        ATTR_DEVICE_ID: "laundry-new",
        CONF_NAME: "Laundry Room",
        CONF_MANUFACTURER: "Acme",
    }
    assert original[ATTR_DEVICE_ATTRIBUTES]["Laundry"][ATTR_DEVICE_ID] == "laundry-old"


def test_device_rename_preserves_custom_ids_and_invalid_records():
    original = {
        ATTR_DEVICES: {"device-1": [
            {CONF_PLATFORM: "sensor", CONF_NAME: "Temperature", ATTR_ENTITY_ID: "sensor.custom", ATTR_ENTITY_KEY: "one"},
            {CONF_PLATFORM: "sensor", CONF_NAME: "Temperature", ATTR_ENTITY_ID: "sensor.other", ATTR_ENTITY_KEY: "two"},
            "broken",
        ]},
        ATTR_DEVICE_ATTRIBUTES: {"device-1": {ATTR_DEVICE_ID: "device-1", CONF_NAME: "Old"}},
    }
    result = _replace_ui_device(original, "device-1", "New Room", {
        ATTR_DEVICE_ID: "device-1", CONF_NAME: "New Room",
    })
    entities = result[ATTR_DEVICES]["device-1"]
    assert entities[0][ATTR_ENTITY_ID] == "sensor.custom"
    assert entities[1][ATTR_ENTITY_ID] == "sensor.other"
    assert [item[ATTR_ENTITY_KEY] for item in entities[:2]] == ["one", "two"]
    assert entities[2] == "broken"
    assert original[ATTR_DEVICES]["device-1"][0][ATTR_ENTITY_ID] == "sensor.custom"
    assert _replace_ui_device(result, "device-1", "New Room", {
        ATTR_DEVICE_ID: "device-1", CONF_NAME: "New Room", CONF_MANUFACTURER: "Acme",
    })[ATTR_DEVICES] == result[ATTR_DEVICES]


def test_replace_ui_device_merges_matching_stable_device_id_without_overwrite():
    original = {
        ATTR_DEVICES: {
            "Washer": [{CONF_PLATFORM: "sensor", CONF_NAME: "Phase"}],
            "Laundry": [{CONF_PLATFORM: "binary_sensor", CONF_NAME: "Door"}],
        },
        ATTR_DEVICE_ATTRIBUTES: {
            "Washer": {ATTR_DEVICE_ID: "washer-1", CONF_NAME: "Washer"},
            "Laundry": {
                ATTR_DEVICE_ID: "laundry-1",
                CONF_NAME: "Laundry",
                CONF_MANUFACTURER: "TCL",
            },
        },
    }

    next_options = _replace_ui_device(
        original,
        "Washer",
        "Washer Renamed",
        {ATTR_DEVICE_ID: "laundry-1", CONF_NAME: "Washer Renamed"},
    )

    assert "Washer" not in next_options[ATTR_DEVICES]
    assert [entity[CONF_NAME] for entity in next_options[ATTR_DEVICES]["Laundry"]] == [
        "Door",
        "Phase",
    ]
    assert next_options[ATTR_DEVICE_ATTRIBUTES]["Laundry"][CONF_MANUFACTURER] == "TCL"


def test_replace_ui_device_merges_matching_id_when_device_name_is_unchanged():
    original = {
        ATTR_DEVICES: {
            "Washer": [{CONF_PLATFORM: "sensor", CONF_NAME: "Phase"}],
            "Laundry": [{CONF_PLATFORM: "binary_sensor", CONF_NAME: "Door"}],
        },
        ATTR_DEVICE_ATTRIBUTES: {
            "Washer": {ATTR_DEVICE_ID: "washer-1", CONF_NAME: "Washer"},
            "Laundry": {ATTR_DEVICE_ID: "laundry-1", CONF_NAME: "Laundry"},
        },
    }

    next_options = _replace_ui_device(
        original,
        "Washer",
        "Washer",
        {ATTR_DEVICE_ID: "laundry-1", CONF_NAME: "Washer"},
    )

    assert "Washer" not in next_options[ATTR_DEVICES]
    assert len(next_options[ATTR_DEVICES]["Laundry"]) == 2


def test_replace_ui_entity_updates_existing_entity_without_mutating_options():
    original = {
        ATTR_DEVICES: {
            "Laundry": [
                {CONF_PLATFORM: "sensor", CONF_NAME: "Washer Phase"},
                {CONF_PLATFORM: "binary_sensor", CONF_NAME: "Washer Door"},
            ],
        },
    }

    next_options = _replace_ui_entity(
        original,
        "Laundry",
        0,
        "Laundry",
        {
            CONF_PLATFORM: "sensor",
            CONF_NAME: "Washer Status",
            CONF_INITIAL_VALUE: "running",
        },
    )

    assert original[ATTR_DEVICES]["Laundry"][0][CONF_NAME] == "Washer Phase"
    assert next_options[ATTR_DEVICES]["Laundry"][0].pop(ATTR_ENTITY_KEY)
    assert next_options[ATTR_DEVICES]["Laundry"] == [
        {
            CONF_PLATFORM: "sensor",
            CONF_NAME: "Washer Status",
            CONF_INITIAL_VALUE: "running",
        },
        {CONF_PLATFORM: "binary_sensor", CONF_NAME: "Washer Door"},
    ]


def test_replace_ui_entity_updates_device_attributes():
    original = {
        ATTR_DEVICES: {
            "Laundry": [
                {CONF_PLATFORM: "sensor", CONF_NAME: "Washer Phase"},
            ],
        },
        ATTR_DEVICE_ATTRIBUTES: {
            "Laundry": {
                ATTR_DEVICE_ID: "old-laundry",
                CONF_NAME: "Laundry",
            },
        },
    }

    next_options = _replace_ui_entity(
        original,
        "Laundry",
        0,
        "Laundry",
        {CONF_PLATFORM: "sensor", CONF_NAME: "Washer Status"},
        {
            ATTR_DEVICE_ID: "new-laundry",
            CONF_NAME: "Laundry",
            CONF_MODEL: "Washer 9000",
        },
    )

    assert original[ATTR_DEVICE_ATTRIBUTES]["Laundry"][ATTR_DEVICE_ID] == "old-laundry"
    assert next_options[ATTR_DEVICE_ATTRIBUTES]["new-laundry"] == {
        ATTR_DEVICE_ID: "new-laundry",
        CONF_NAME: "Laundry",
        CONF_MODEL: "Washer 9000",
    }


def test_replace_ui_entity_can_move_entity_to_another_device():
    original = {
        ATTR_DEVICES: {
            "Laundry": [
                {CONF_PLATFORM: "sensor", CONF_NAME: "Washer Phase"},
            ],
            "HVAC": [],
        },
    }

    next_options = _replace_ui_entity(
        original,
        "Laundry",
        0,
        "HVAC",
        {CONF_PLATFORM: "climate", CONF_NAME: "Thermostat"},
    )

    assert "Laundry" not in next_options[ATTR_DEVICES]
    assert next_options[ATTR_DEVICES]["HVAC"][0].pop(ATTR_ENTITY_KEY)
    assert next_options[ATTR_DEVICES]["HVAC"] == [
        {CONF_PLATFORM: "climate", CONF_NAME: "Thermostat"},
    ]


def test_replace_ui_entity_preserves_existing_internal_entity_key():
    original = {
        ATTR_DEVICES: {
            "Laundry": [
                {
                    CONF_PLATFORM: "sensor",
                    CONF_NAME: "Washer Phase",
                    ATTR_ENTITY_KEY: "stable-key",
                },
            ],
        },
    }

    next_options = _replace_ui_entity(
        original,
        "Laundry",
        0,
        "Laundry",
        {CONF_PLATFORM: "sensor", CONF_NAME: "Washer Status"},
    )

    assert next_options[ATTR_DEVICES]["Laundry"][0][ATTR_ENTITY_KEY] == "stable-key"


def test_replace_ui_entity_moves_device_attributes():
    original = {
        ATTR_DEVICES: {
            "Laundry": [
                {CONF_PLATFORM: "sensor", CONF_NAME: "Washer Phase"},
            ],
        },
        ATTR_DEVICE_ATTRIBUTES: {
            "Laundry": {
                ATTR_DEVICE_ID: "laundry-1",
                CONF_NAME: "Laundry",
            },
        },
    }

    next_options = _replace_ui_entity(
        original,
        "Laundry",
        0,
        "HVAC",
        {CONF_PLATFORM: "climate", CONF_NAME: "Thermostat"},
        {
            ATTR_DEVICE_ID: "hvac-1",
            CONF_NAME: "HVAC",
            CONF_MODEL: "Thermostat",
        },
    )

    assert "Laundry" not in next_options[ATTR_DEVICE_ATTRIBUTES]
    assert next_options[ATTR_DEVICE_ATTRIBUTES]["hvac-1"] == {
        ATTR_DEVICE_ID: "hvac-1",
        CONF_NAME: "HVAC",
        CONF_MODEL: "Thermostat",
    }


def test_replace_ui_entity_recovers_from_invalid_device_attributes_and_target_list():
    next_options = _replace_ui_entity(
        {
            ATTR_DEVICES: {
                "Laundry": [{CONF_PLATFORM: "sensor", CONF_NAME: "Washer"}],
                "HVAC": "bad-target-list",
            },
            ATTR_DEVICE_ATTRIBUTES: "bad-device-attributes",
        },
        "Laundry",
        0,
        "HVAC",
        {CONF_PLATFORM: "climate", CONF_NAME: "Thermostat"},
        {ATTR_DEVICE_ID: "hvac-1", CONF_NAME: "HVAC"},
    )

    assert "Laundry" not in next_options[ATTR_DEVICES]
    assert next_options[ATTR_DEVICES]["hvac-1"][0].pop(ATTR_ENTITY_KEY)
    assert next_options[ATTR_DEVICES]["hvac-1"] == [
        {CONF_PLATFORM: "climate", CONF_NAME: "Thermostat"},
    ]
    assert next_options[ATTR_DEVICE_ATTRIBUTES] == {
        "hvac-1": {ATTR_DEVICE_ID: "hvac-1", CONF_NAME: "HVAC"},
    }


def test_replace_ui_entity_allows_existing_device_name_with_different_id():
    original = {
        ATTR_DEVICES: {
            "Laundry": [{CONF_PLATFORM: "sensor", CONF_NAME: "Washer"}],
            "HVAC": [{CONF_PLATFORM: "climate", CONF_NAME: "Thermostat"}],
        },
        ATTR_DEVICE_ATTRIBUTES: {
            "Laundry": {ATTR_DEVICE_ID: "laundry-1", CONF_NAME: "Laundry"},
            "HVAC": {ATTR_DEVICE_ID: "hvac-1", CONF_NAME: "HVAC"},
        },
    }

    next_options = _replace_ui_entity(
        original,
        "Laundry",
        0,
        "HVAC",
        {CONF_PLATFORM: "sensor", CONF_NAME: "Washer"},
        {ATTR_DEVICE_ID: "different-id", CONF_NAME: "HVAC"},
    )

    assert original[ATTR_DEVICE_ATTRIBUTES]["HVAC"][ATTR_DEVICE_ID] == "hvac-1"
    assert set(next_options[ATTR_DEVICES]) == {"HVAC", "different-id"}
    assert next_options[ATTR_DEVICE_ATTRIBUTES]["different-id"][CONF_NAME] == "HVAC"


def test_replace_ui_device_allows_name_collision_with_different_id():
    original = {
        ATTR_DEVICES: {
            "Laundry": [{CONF_PLATFORM: "sensor", CONF_NAME: "Washer"}],
            "HVAC": [{CONF_PLATFORM: "climate", CONF_NAME: "Thermostat"}],
        },
        ATTR_DEVICE_ATTRIBUTES: {
            "Laundry": {ATTR_DEVICE_ID: "laundry-1", CONF_NAME: "Laundry"},
            "HVAC": {ATTR_DEVICE_ID: "hvac-1", CONF_NAME: "HVAC"},
        },
    }

    next_options = _replace_ui_device(
        original,
        "Laundry",
        "HVAC",
        {ATTR_DEVICE_ID: "different-id", CONF_NAME: "HVAC"},
    )

    assert set(next_options[ATTR_DEVICES]) == {"HVAC", "different-id"}
    assert next_options[ATTR_DEVICE_ATTRIBUTES]["HVAC"][ATTR_DEVICE_ID] == "hvac-1"
    assert next_options[ATTR_DEVICE_ATTRIBUTES]["different-id"] == {
        ATTR_DEVICE_ID: "different-id",
        CONF_NAME: "HVAC",
    }


def test_delete_ui_entities_removes_multiple_entities_and_empty_device_metadata():
    original = {
        ATTR_DEVICES: {
            "Laundry": [
                {CONF_PLATFORM: "sensor", CONF_NAME: "Washer Phase"},
                {CONF_PLATFORM: "binary_sensor", CONF_NAME: "Washer Door"},
            ],
            "HVAC": [
                {CONF_PLATFORM: "climate", CONF_NAME: "Thermostat"},
            ],
        },
        ATTR_DEVICE_ATTRIBUTES: {
            "Laundry": {
                ATTR_DEVICE_ID: "laundry-1",
                CONF_NAME: "Laundry",
            },
            "HVAC": {
                ATTR_DEVICE_ID: "hvac-1",
                CONF_NAME: "HVAC",
            },
        },
    }

    next_options = _delete_ui_entities(
        original,
        [
            _entity_key("Laundry", 1),
            _entity_key("HVAC", 0),
        ],
    )

    assert original[ATTR_DEVICES]["Laundry"][1][CONF_NAME] == "Washer Door"
    assert next_options[ATTR_DEVICES] == {
        "Laundry": [
            {CONF_PLATFORM: "sensor", CONF_NAME: "Washer Phase"},
        ],
    }
    assert next_options[ATTR_DEVICE_ATTRIBUTES] == {
        "Laundry": {
            ATTR_DEVICE_ID: "laundry-1",
            CONF_NAME: "Laundry",
        },
    }


def test_delete_ui_entities_can_remove_malformed_entity_and_metadata():
    options = {
        ATTR_DEVICES: {"Broken": ["bad-entity"]},
        ATTR_DEVICE_ATTRIBUTES: "bad-device-attributes",
    }

    next_options = _delete_ui_entities(
        options,
        [_entity_key("Broken", 0)],
    )

    assert next_options[ATTR_DEVICES] == {}
    assert next_options[ATTR_DEVICE_ATTRIBUTES] == {}


def test_delete_ui_device_removes_entities_metadata_and_malformed_groups():
    options = {
        ATTR_DEVICES: {
            "Laundry": [{CONF_PLATFORM: "sensor", CONF_NAME: "Washer"}],
            "Broken": "not-an-entity-list",
        },
        ATTR_DEVICE_ATTRIBUTES: {
            "Laundry": {ATTR_DEVICE_ID: "laundry-1"},
            "Broken": {ATTR_DEVICE_ID: "broken-1"},
        },
    }

    without_broken = _delete_ui_device(options, "Broken")
    without_laundry = _delete_ui_device(without_broken, "Laundry")

    assert without_broken[ATTR_DEVICES] == {
        "Laundry": [{CONF_PLATFORM: "sensor", CONF_NAME: "Washer"}],
    }
    assert without_broken[ATTR_DEVICE_ATTRIBUTES] == {
        "Laundry": {ATTR_DEVICE_ID: "laundry-1"},
    }
    assert without_laundry[ATTR_DEVICES] == {}
    assert without_laundry[ATTR_DEVICE_ATTRIBUTES] == {}


def test_entity_form_defaults_round_trips_stored_entity_config():
    defaults = _entity_form_defaults(
        "Laundry",
        {
            CONF_PLATFORM: "sensor",
            CONF_NAME: "Washer Phase",
            CONF_ICON: "mdi:washing-machine",
            CONF_ICON_TEMPLATE: "{{ 'mdi:washing-machine-alert' if power == 'on' else 'mdi:washing-machine' }}",
            ATTR_ENTITY_ID: "sensor.washer_phase",
            CONF_INITIAL_VALUE: "idle",
            CONF_INITIAL_AVAILABILITY: False,
            CONF_PERSISTENT: False,
            CONF_SOURCE_ENTITIES: ["sensor.washer_power"],
            CONF_TEMPLATE_SOURCES: {
                "power": {
                    ATTR_ENTITY_ID: "sensor.washer_power",
                    CONF_ATTRIBUTE: "state",
                },
            },
            CONF_PULL_INTERVAL: 30,
            CONF_VALUE_TEMPLATE: "{{ power }}",
            CONF_EVENT_HOOKS: [
                {
                    "trigger": "event",
                    "event_type": "virtual_layer_manual_update",
                    CONF_VALUE_TEMPLATE: "{{ trigger.data.value }}",
                }
            ],
            CONF_ATTRIBUTES: {
                "source": "simulation",
                ATTR_RESTORED: "legacy",
            },
            CONF_ATTRIBUTE_SOURCES: {
                "battery": {
                    ATTR_ENTITY_ID: "sensor.washer_power",
                    CONF_ATTRIBUTE: "battery_level",
                },
                "access_token": {
                    ATTR_ENTITY_ID: "camera.legacy",
                    CONF_ATTRIBUTE: "access_token",
                },
            },
            CONF_ATTRIBUTE_TEMPLATES: {
                "detail": "{{ power }}",
                "entity_picture": "{{ <legacy-picture> }}",
            },
        },
        {
            ATTR_DEVICE_ATTRIBUTES: {
                "Laundry": {
                    ATTR_DEVICE_ID: "laundry-1",
                    CONF_MANUFACTURER: "Acme",
                    CONF_MODEL: "Washer 9000",
                    CONF_SW_VERSION: "2026.8",
                    CONF_HW_VERSION: "rev-a",
                    CONF_SERIAL_NUMBER: "SN-123",
                    CONF_CONFIGURATION_URL: "https://example.test/laundry",
                    CONF_SUGGESTED_AREA: "Laundry Room",
                    CONF_VIA_DEVICE_ID: "parent-device-id",
                },
            },
        },
    )

    assert defaults[CONF_DEVICE_NAME] == "Laundry"
    assert defaults[CONF_DEVICE_ID] == "laundry-1"
    assert defaults[CONF_DEVICE_MANUFACTURER] == "Acme"
    assert defaults[CONF_DEVICE_MODEL] == "Washer 9000"
    assert defaults[CONF_DEVICE_SW_VERSION] == "2026.8"
    assert defaults[CONF_DEVICE_HW_VERSION] == "rev-a"
    assert defaults[CONF_DEVICE_SERIAL_NUMBER] == "SN-123"
    assert defaults[CONF_DEVICE_CONFIGURATION_URL] == "https://example.test/laundry"
    assert defaults[CONF_DEVICE_SUGGESTED_AREA] == "Laundry Room"
    assert defaults[CONF_DEVICE_VIA_DEVICE_ID] == "parent-device-id"
    assert defaults[CONF_ENTITY_NAME] == "Washer Phase"
    assert defaults[CONF_ICON] == "mdi:washing-machine"
    assert defaults[CONF_ICON_TEMPLATE] == (
        "{{ 'mdi:washing-machine-alert' if power == 'on' else 'mdi:washing-machine' }}"
    )
    assert defaults[ATTR_ENTITY_ID] == "sensor.washer_phase"
    assert defaults[CONF_INITIAL_AVAILABILITY] is False
    assert defaults[CONF_PERSISTENT] is False
    assert defaults[CONF_SOURCE_ENTITIES_TEXT] == "sensor.washer_power"
    assert "power:" in defaults[CONF_TEMPLATE_SOURCES_JSON]
    assert defaults[CONF_PULL_INTERVAL] == 30
    assert defaults[CONF_VALUE_TEMPLATE] == "{{ power }}"
    assert _yaml_value(defaults[CONF_EVENT_HOOKS_JSON]) == [
        {
            "trigger": "event",
            "event_type": "virtual_layer_manual_update",
            CONF_VALUE_TEMPLATE: "{{ trigger.data.value }}",
        }
    ]
    assert _yaml_value(defaults[CONF_ATTRIBUTES_JSON]) == {"source": "simulation"}
    assert _yaml_value(defaults[CONF_ATTRIBUTE_SOURCES_JSON]) == {
        "battery": {
            CONF_ATTRIBUTE: "battery_level",
            ATTR_ENTITY_ID: "sensor.washer_power",
        },
    }
    assert _yaml_value(defaults[CONF_ATTRIBUTE_TEMPLATES_JSON]) == {
        "detail": "{{ power }}",
    }


def test_entity_key_is_json_selection_key():
    assert _entity_key("Laundry", 2) == '["Laundry",2]'


def test_entity_choices_use_stable_entity_key_when_available():
    options = {
        ATTR_DEVICES: {
            "Laundry": [
                {
                    CONF_PLATFORM: "sensor",
                    CONF_NAME: "Washer Phase",
                    ATTR_ENTITY_KEY: "stable-key",
                },
            ],
        },
    }

    selection_key = _entity_key_from_stable_key("stable-key")

    assert _entity_choices(options) == {
        selection_key: "Washer Phase (sensor.washer_phase) · Laundry",
    }
    assert _find_entity_by_selection_key(options, selection_key) == ("Laundry", 0)


def test_entity_choices_keep_malformed_and_duplicate_stable_keys_removable():
    options = {
        ATTR_DEVICES: {
            "Laundry": [
                {
                    CONF_PLATFORM: "sensor",
                    CONF_NAME: "Malformed Key",
                    ATTR_ENTITY_KEY: ["not", "a", "string"],
                },
                {
                    CONF_PLATFORM: "sensor",
                    CONF_NAME: "Duplicate One",
                    ATTR_ENTITY_KEY: "duplicate-key",
                },
                {
                    CONF_PLATFORM: "sensor",
                    CONF_NAME: "Duplicate Two",
                    ATTR_ENTITY_KEY: "duplicate-key",
                },
            ],
        },
    }

    choices = _entity_choices(options, include_invalid=True)

    assert choices == {
        _entity_key("Laundry", 0): "Malformed Key (sensor.malformed_key) · Laundry",
        _entity_key("Laundry", 1): "Duplicate One (sensor.duplicate_one) · Laundry",
        _entity_key("Laundry", 2): "Duplicate Two (sensor.duplicate_two) · Laundry",
    }
    next_options = _delete_ui_entities(
        options,
        [_entity_key("Laundry", 2)],
    )
    assert [entity[CONF_NAME] for entity in next_options[ATTR_DEVICES]["Laundry"]] == [
        "Malformed Key",
        "Duplicate One",
    ]


def test_stable_selection_rejects_ambiguous_keys_and_boolean_indexes():
    options = {
        ATTR_DEVICES: {
            "Laundry": [
                {CONF_NAME: "One", ATTR_ENTITY_KEY: "duplicate-key"},
                {CONF_NAME: "Two", ATTR_ENTITY_KEY: "duplicate-key"},
            ],
        },
    }

    with pytest.raises(InvalidEntitySelection):
        _find_entity_by_selection_key(
            options,
            _entity_key_from_stable_key("duplicate-key"),
        )
    with pytest.raises(InvalidEntitySelection):
        _parse_entity_key('["Laundry",true]')


def test_delete_ui_entities_uses_stable_key_after_entity_order_changes():
    options = {
        ATTR_DEVICES: {
            "Laundry": [
                {
                    CONF_PLATFORM: "sensor",
                    CONF_NAME: "First",
                    ATTR_ENTITY_KEY: "first-key",
                },
                {
                    CONF_PLATFORM: "sensor",
                    CONF_NAME: "Second",
                    ATTR_ENTITY_KEY: "second-key",
                },
            ],
        },
    }

    options[ATTR_DEVICES]["Laundry"].reverse()
    next_options = _delete_ui_entities(
        options,
        [_entity_key_from_stable_key("second-key")],
    )

    assert next_options[ATTR_DEVICES]["Laundry"] == [
        {
            CONF_PLATFORM: "sensor",
            CONF_NAME: "First",
            ATTR_ENTITY_KEY: "first-key",
        },
    ]


def test_native_templates_and_command_actions_parse_complex_values():
    native_templates = _parse_native_templates(
        json.dumps(
            {
                "fan_modes": "{{ ['auto', 'turbo'] }}",
                "target_temperature": "{{ states('sensor.target') | float }}",
            }
        )
    )
    command_actions = _parse_command_actions(
        json.dumps(
            {
                "set_temperature": {
                    "optimistic": False,
                    "sequence": [
                        {
                            "action": "climate.set_temperature",
                            "target": {"entity_id": "climate.real"},
                            "data": {"temperature": "{{ temperature }}"},
                        }
                    ],
                }
            }
        )
    )

    assert native_templates["fan_modes"] == "{{ ['auto', 'turbo'] }}"
    assert command_actions["set_temperature"]["optimistic"] is False


@pytest.mark.parametrize(
    ("parser", "payload"),
    [
        (_parse_native_templates, '{"entity_id": "{{ states(\'sensor.bad\') }}"}'),
        (_parse_native_templates, '{"fan_modes": ["auto"]}'),
        (_parse_native_templates, '{"mode": "{{ 1 }}", " mode ": "{{ 2 }}"}'),
        (_parse_command_actions, '{"set-temperature": []}'),
        (_parse_command_actions, '{"turn_on": {"sequence": [], "optimistic": true}}'),
        (_parse_command_actions, '{"turn_on": {"sequence": [{"action": 1}]}}'),
    ],
)
def test_native_template_and_command_action_bad_input_is_rejected(parser, payload):
    with pytest.raises(InvalidJson):
        parser(payload)


@pytest.mark.parametrize("parser", [_parse_json_object, _parse_json_value])
def test_json_fields_reject_excessive_nesting(parser):
    payload = "[" * 1100 + "0" + "]" * 1100

    with pytest.raises(InvalidJson):
        parser(payload, "deep_json")


def test_command_actions_reject_commands_not_implemented_by_selected_domain():
    with pytest.raises(InvalidJson):
        _parse_command_actions(
            '{"set_percentage": [{"action": "fan.turn_on"}]}',
            "climate",
        )

    assert _parse_command_actions(
        '{"set_fan_mode": [{"action": "climate.set_fan_mode"}]}',
        "climate",
    )


def test_command_action_keys_are_normalized_without_silent_collisions():
    actions = _parse_command_actions(
        '{" turn_on ": [{"action": "switch.turn_on"}]}',
        "switch",
    )
    assert actions == {
        "turn_on": [{"action": "switch.turn_on"}],
    }

    with pytest.raises(InvalidJson):
        _parse_command_actions(
            """
turn_on:
  - action: switch.turn_on
" turn_on ":
  - action: switch.turn_on
""",
            "switch",
        )


def test_entity_form_round_trips_native_templates_and_command_actions():
    entity = {
        CONF_PLATFORM: "climate",
        CONF_NAME: "Linked HVAC",
        CONF_INITIAL_VALUE: "off",
        CONF_NATIVE_TEMPLATES: {
            "fan_modes": "{{ state_attr('climate.real', 'fan_modes') }}",
        },
        CONF_COMMAND_ACTIONS: {
            "set_fan_mode": [
                {
                    "action": "climate.set_fan_mode",
                    "target": {"entity_id": "climate.real"},
                    "data": {"fan_mode": "{{ fan_mode }}"},
                }
            ],
        },
    }

    defaults = _entity_form_defaults("HVAC", entity)
    built = _build_entity_config(
        _entity_input(
            {
                CONF_PLATFORM: "climate",
                CONF_ENTITY_NAME: "Linked HVAC",
                CONF_INITIAL_VALUE: "off",
                CONF_NATIVE_TEMPLATES_JSON: defaults[CONF_NATIVE_TEMPLATES_JSON],
                CONF_NATIVE_VALUE_TEMPLATES: defaults[CONF_NATIVE_VALUE_TEMPLATES],
                CONF_COMMAND_ACTIONS_JSON: defaults[CONF_COMMAND_ACTIONS_JSON],
            }
        )
    )[1]

    assert built[CONF_NATIVE_TEMPLATES] == entity[CONF_NATIVE_TEMPLATES]
    assert built[CONF_COMMAND_ACTIONS] == entity[CONF_COMMAND_ACTIONS]


def test_clearing_dedicated_native_template_removes_only_that_property():
    built = _build_entity_config(
        _entity_input(
            {
                CONF_PLATFORM: "climate",
                CONF_INITIAL_VALUE: "off",
                CONF_NATIVE_TEMPLATES_JSON: json.dumps(
                    {
                        "fan_mode": "{{ 'stale' }}",
                        "vendor_property": "{{ 'kept' }}",
                    }
                ),
                CONF_NATIVE_VALUE_TEMPLATES: {
                    "fan_mode": "",
                    "target_temperature": "{{ 23 }}",
                },
            }
        )
    )[1]

    assert built[CONF_NATIVE_TEMPLATES] == {
        "target_temperature": "{{ 23 }}",
        "vendor_property": "{{ 'kept' }}",
    }


def test_domain_form_promotes_managed_templates_from_json_defaults():
    form_data = _entity_schema(
        {
            CONF_PLATFORM: "climate",
            CONF_NATIVE_TEMPLATES_JSON: json.dumps(
                {
                    "fan_mode": "{{ 'auto' }}",
                    "vendor_property": "{{ 'kept' }}",
                }
            ),
        }
    )({})

    templates = form_data[CONF_NATIVE_VALUE_TEMPLATES]
    assert set(templates) == set(CLIMATE_NATIVE_TEMPLATE_PROPERTIES)
    assert templates["fan_mode"] == "{{ 'auto' }}"
    assert all(templates.values())
    assert CONF_NATIVE_TEMPLATES_JSON not in form_data


def test_unstructured_domain_keeps_advanced_native_template_json_input():
    schema = _entity_schema({CONF_PLATFORM: "scene"})
    validators = {
        marker.schema: validator for marker, validator in schema.schema.items()
    }

    advanced = validators[CONF_ADVANCED_SETTINGS]
    advanced_fields = {marker.schema for marker in advanced.schema.schema}
    assert CONF_NATIVE_TEMPLATES_JSON in advanced_fields


def test_generated_helpers_are_editable_values_and_yaml_suggestions(hass):
    fan_entity_id = "fan.air_purifier"
    number_entity_id = "number.air_purifier_favorite_speed"
    hass.states.async_set(
        fan_entity_id,
        "on",
        {
            "preset_mode": "Favorite",
            "preset_modes": ["Auto", "Favorite"],
            "supported_features": 56,
        },
    )
    hass.states.async_set(
        number_entity_id,
        "1460",
        {"min": 300, "max": 2200, "step": 1},
    )
    generated = _reference_entity_defaults(
        hass,
        [fan_entity_id, number_entity_id],
    )
    schema = _entity_schema(generated)
    outer = {marker.schema: (marker, value) for marker, value in schema.schema.items()}
    advanced = outer[CONF_ADVANCED_SETTINGS][1]
    advanced_fields = {
        marker.schema: (marker, value)
        for marker, value in advanced.schema.schema.items()
    }
    command_marker, command_selector = advanced_fields[CONF_COMMAND_ACTIONS_JSON]

    assert isinstance(command_selector, selector.TextSelector)
    assert _yaml_value(command_marker.description["suggested_value"]) == _yaml_value(
        generated[CONF_COMMAND_ACTIONS_JSON]
    )

    form_data = _flatten_entity_form_sections(schema({}))
    actions = form_data[CONF_COMMAND_ACTIONS_JSON]
    assert actions == _yaml_value(command_marker.description["suggested_value"])
    assert actions["set_percentage"][0]["choose"][0]["sequence"][-1]["target"] == {
        ATTR_ENTITY_ID: number_entity_id
    }

    native_section = outer[CONF_NATIVE_VALUE_TEMPLATES][1]
    percentage_marker = next(
        marker
        for marker in native_section.schema.schema
        if marker.schema == "percentage"
    )
    assert (
        percentage_marker.description["suggested_value"]
        == form_data[CONF_NATIVE_VALUE_TEMPLATES]["percentage"]
    )


@pytest.mark.parametrize("platform", VIRTUAL_ENTITY_DOMAINS)
def test_every_entity_domain_exposes_advanced_logic_as_yaml_editors(platform):
    schema = _entity_schema({CONF_PLATFORM: platform})
    schema({})
    sections = {
        marker.schema: validator
        for marker, validator in schema.schema.items()
        if isinstance(marker, vol.Marker) and isinstance(validator, section)
    }
    advanced = sections[CONF_ADVANCED_SETTINGS].schema
    advanced_fields = {
        marker.schema: validator
        for marker, validator in advanced.schema.items()
        if isinstance(marker, vol.Marker)
    }

    assert advanced_fields
    assert all(
        isinstance(validator, selector.TextSelector)
        for field, validator in advanced_fields.items() if field.endswith("_json")
    )


def test_source_defaults_generate_all_editable_advanced_helpers(hass):
    hass.states.async_set("sensor.primary", "42", {"friendly_name": "Primary"})
    defaults = _reference_entity_defaults(hass, ["sensor.primary"])

    assert _yaml_value(defaults[CONF_TEMPLATE_SOURCES_JSON]) == {
        "primary": "sensor.primary"
    }
    assert _yaml_value(defaults[CONF_ATTRIBUTE_SOURCES_JSON]) == {
        "source_state": "sensor.primary.state"
    }
    attribute_templates = _yaml_value(defaults[CONF_ATTRIBUTE_TEMPLATES_JSON])
    assert "source_available" in attribute_templates
    assert "states('sensor.primary')" in attribute_templates["source_available"]
    event_hooks = _yaml_value(defaults[CONF_EVENT_HOOKS_JSON])
    assert event_hooks[0]["enabled"] is False
    assert event_hooks[0][CONF_ATTRIBUTE_TEMPLATES]["last_triggered_state"]


def test_entity_sections_carry_actual_values_and_every_marker_has_a_suggestion(hass):
    hass.states.async_set(
        "fan.air_purifier",
        "on",
        {
            "friendly_name": "Air Purifier",
            "preset_mode": "Favorite",
            "preset_modes": ["Auto", "Favorite"],
            "supported_features": 56,
        },
    )
    hass.states.async_set(
        "number.air_purifier_speed",
        "1460",
        {"min": 300, "max": 2200, "step": 1},
    )
    generated = _reference_entity_defaults(
        hass,
        ["fan.air_purifier", "number.air_purifier_speed"],
    )
    schema = _entity_schema(generated)
    form = schema({})

    assert form[CONF_DEVICE_DETAILS][CONF_DEVICE_MODEL] == ""
    assert _yaml_value(form[CONF_ADVANCED_SETTINGS][CONF_COMMAND_ACTIONS_JSON])[
        "set_percentage"
    ]
    assert (
        form[CONF_NATIVE_VALUE_TEMPLATES]["percentage"]
        == generated[CONF_NATIVE_VALUE_TEMPLATES]["percentage"]
    )

    def _assert_suggestions(current_schema):
        for marker, validator in current_schema.schema.items():
            if not isinstance(marker, vol.Marker):
                continue
            assert marker.description is not None
            assert "suggested_value" in marker.description
            nested_schema = (
                validator
                if isinstance(validator, vol.Schema)
                else validator.schema
                if isinstance(validator, section)
                else None
            )
            if nested_schema is not None:
                _assert_suggestions(nested_schema)

    _assert_suggestions(schema)

    outer = {marker.schema: marker for marker in schema.schema}
    details_marker = next(
        marker
        for marker in schema.schema[outer[CONF_DEVICE_DETAILS]].schema.schema
        if marker.schema == CONF_DEVICE_MODEL
    )
    assert details_marker.description["suggested_value"] == ""


def test_yaml_editor_accepts_yaml_and_legacy_json_for_command_actions():
    yaml_actions = """
set_preset_mode:
  - choose:
      - conditions: "{{ preset_mode == 'sleep' }}"
        sequence:
          - action: input_select.select_option
            target:
              entity_id: input_select.real_fan_mode
            data:
              option: quiet
"""
    parsed_yaml = _parse_command_actions(yaml_actions, "fan")
    parsed_json = _parse_command_actions(json.dumps(parsed_yaml), "fan")

    assert parsed_yaml == parsed_json
    assert parsed_yaml["set_preset_mode"][0]["choose"][0]["sequence"][0]["target"] == {
        ATTR_ENTITY_ID: "input_select.real_fan_mode"
    }


def test_vacuum_domain_selection_reopens_with_dedicated_jinja_fields():
    first_submission = _entity_input({CONF_PLATFORM: "vacuum"})

    assert _needs_domain_specific_form(first_submission)

    vacuum_defaults = _entity_schema(first_submission)({})
    assert set(vacuum_defaults[CONF_NATIVE_VALUE_TEMPLATES]) == {
        "activity",
        "battery_level",
        "fan_speed_list",
        "fan_speed",
        "supported_features",
    }
    assert not _needs_domain_specific_form(vacuum_defaults)


async def test_matter_onoff_fan_maps_all_nonzero_percentages_to_power(hass):
    """A Matter percentage command must never reach an on/off-only source."""
    source = "fan.onoff"
    hass.states.async_set(source, "on")

    generated = _reference_entity_defaults(hass, [source])
    native = generated[CONF_NATIVE_VALUE_TEMPLATES]
    assert generated["speed_count"] == 100
    assert Template(native["percentage"], hass).async_render(parse_result=True) == 100
    hass.states.async_set(source, "off")
    assert Template(native["percentage"], hass).async_render(parse_result=True) == 0

    # Exercise the generated actions through the entity as Matterbridge does.
    calls = []

    async def capture(call):
        calls.append((call.service, dict(call.data)))

    hass.services.async_register("fan", "turn_on", capture)
    hass.services.async_register("fan", "turn_off", capture)
    entity = VirtualFan(
        FAN_SCHEMA(
            {
                CONF_NAME: "Matter on/off fan",
                ATTR_ENTITY_ID: "fan.matter_onoff",
                ATTR_UNIQUE_ID: "matter-onoff-fan",
                CONF_INITIAL_VALUE: "off",
                CONF_SOURCE_ENTITIES: [source],
                CONF_NATIVE_TEMPLATES: native,
                CONF_COMMAND_ACTIONS: _parse_command_actions(
                    generated[CONF_COMMAND_ACTIONS_JSON], "fan"
                ),
            }
        ),
        False,
    )
    entity.hass = hass
    entity._create_state(entity._config)
    entity._setup_templates()
    entity._apply_templates()
    entity.async_write_ha_state = Mock()

    await entity.async_set_percentage(1)
    await entity.async_set_percentage(100)
    await entity.async_set_percentage(0)

    assert calls == [
        ("turn_on", {ATTR_ENTITY_ID: [source]}),
        ("turn_on", {ATTR_ENTITY_ID: [source]}),
        ("turn_off", {ATTR_ENTITY_ID: [source]}),
    ]


def test_matter_fan_helper_reduces_stepped_source_and_writes_selected_levels(hass):
    hass.states.async_set(
        "fan.stepped", "on", {"percentage_step": 20, "percentage": 40}
    )

    assert _matter_fan_source_levels(hass, ["fan.stepped"], "fan") == (
        20,
        40,
        60,
        80,
        100,
    )
    assert not _matter_fan_source_levels(hass, ["fan.stepped"], "light")
    hass.states.async_set("fan.continuous", "on", {"percentage_step": 1})
    hass.states.async_set("fan.three_speed", "on", {"percentage_step": 50})
    assert not _matter_fan_source_levels(hass, ["fan.continuous"], "fan")
    assert not _matter_fan_source_levels(hass, ["fan.three_speed"], "fan")

    generated = _apply_matter_fan_level_helper(
        {
            CONF_PLATFORM: "fan",
            CONF_COMMAND_ACTIONS_JSON: _json_default(
                {
                    "turn_off": [
                        {
                            "action": "fan.turn_off",
                            "target": {ATTR_ENTITY_ID: "fan.stepped"},
                        }
                    ],
                    "set_percentage": [{"action": "fan.set_percentage"}],
                }
            ),
        },
        "fan.stepped",
        (20, 60, 100),
    )
    native = generated[CONF_NATIVE_VALUE_TEMPLATES]
    assert native["speed_count"] == "{{ 3 }}"
    assert generated["speed_count"] == 3
    assert Template(native["percentage"], hass).async_render() == 67
    assert Template(native["preset_modes"], hass).async_render(
        parse_result=True
    ) == ["low", "medium", "high"]
    assert Template(native["preset_mode"], hass).async_render() == "medium"
    actions = _parse_command_actions(generated[CONF_COMMAND_ACTIONS_JSON], "fan")
    assert actions["turn_off"][0]["action"] == "fan.turn_off"
    command_template = actions["set_percentage"][0]["data"]["percentage"]
    assert (
        Template(command_template, hass).async_render(
            variables={"percentage": 33}, parse_result=True
        )
        == 20
    )
    assert (
        Template(command_template, hass).async_render(
            variables={"percentage": 34}, parse_result=True
        )
        == 60
    )
    assert (
        Template(command_template, hass).async_render(
            variables={"percentage": 67}, parse_result=True
        )
        == 60
    )
    assert (
        Template(command_template, hass).async_render(
            variables={"percentage": 68}, parse_result=True
        )
        == 100
    )
    assert (
        Template(command_template, hass).async_render(
            variables={"percentage": 100}, parse_result=True
        )
        == 100
    )
    preset_action = actions["set_preset_mode"][0]
    assert preset_action["action"] == "fan.set_percentage"
    assert (
        Template(preset_action["data"]["percentage"], hass).async_render(
            variables={"preset_mode": "low"}, parse_result=True
        )
        == 20
    )
    assert (
        Template(preset_action["data"]["percentage"], hass).async_render(
            variables={"preset_mode": "medium"}, parse_result=True
        )
        == 60
    )
    assert (
        Template(preset_action["data"]["percentage"], hass).async_render(
            variables={"preset_mode": "high"}, parse_result=True
        )
        == 100
    )
    turn_on_template = actions["turn_on"][0]["default"][0]["data"]
    assert Template(turn_on_template, hass).async_render(
        variables={"command_data": {"percentage": 67}}, parse_result=True
    ) == {"percentage": 60}
    assert Template(turn_on_template, hass).async_render(
        variables={"command_data": {"percentage": 68}}, parse_result=True
    ) == {"percentage": 100}
    assert (
        Template(turn_on_template, hass).async_render(
            variables={"command_data": {}}, parse_result=True
        )
        == {}
    )

    with pytest.raises(vol.Invalid):
        _apply_matter_fan_level_helper({}, "fan.stepped", (60, 20, 100))


def test_matter_fan_percentage_helper_preserves_the_full_percentage_range(hass):
    """The Matter profile must not quantize a stepped source to three values."""
    source = "fan.xiaomi_speed"
    hass.states.async_set(source, "on", {"percentage": 40, "percentage_step": 20})
    generated = _apply_matter_fan_percentage_helper(
        {
            CONF_PLATFORM: "fan",
            CONF_COMMAND_ACTIONS_JSON: _json_default(
                {
                    "turn_on": [
                        {
                            "action": "fan.turn_on",
                            "target": {ATTR_ENTITY_ID: "fan.miot_main"},
                            "data": "{{ command_data }}",
                        }
                    ],
                }
            ),
        },
        source,
    )

    native = generated[CONF_NATIVE_VALUE_TEMPLATES]
    assert native["speed_count"] == "{{ 100 }}"
    assert generated["speed_count"] == 100
    assert Template(native["percentage"], hass).async_render() == 40

    actions = _parse_command_actions(generated[CONF_COMMAND_ACTIONS_JSON], "fan")
    command_template = actions["set_percentage"][0]["data"]["percentage"]
    assert (
        Template(command_template, hass).async_render(
            variables={"percentage": 1}, parse_result=True
        )
        == 1
    )
    assert (
        Template(command_template, hass).async_render(
            variables={"percentage": 34}, parse_result=True
        )
        == 34
    )
    assert (
        Template(command_template, hass).async_render(
            variables={"percentage": 100}, parse_result=True
        )
        == 100
    )

    # With distinct power and speed sources, never pass an unsupported
    # percentage to the power source; issue it only to the speed source.
    main_turn_on = actions["turn_on"][0]
    assert (
        Template(main_turn_on["data"], hass).async_render(
            variables={"command_data": {"percentage": 34}}, parse_result=True
        )
        == {}
    )
    speed_choose = actions["turn_on"][1]["choose"][0]
    assert speed_choose["sequence"][0]["target"] == {ATTR_ENTITY_ID: source}


async def test_matter_percentage_helper_routes_full_values_to_separate_speed_source(
    hass,
):
    """A composed fan must send power and speed commands to their own source."""
    main = "fan.miot_main"
    speed = "fan.xiaomi_speed"
    hass.states.async_set(main, "off")
    hass.states.async_set(speed, "off", {"percentage": 20})
    generated = _apply_matter_fan_percentage_helper(
        {
            CONF_PLATFORM: "fan",
            CONF_COMMAND_ACTIONS_JSON: _json_default(
                {
                    "turn_on": [
                        {
                            "action": "fan.turn_on",
                            "target": {ATTR_ENTITY_ID: main},
                            "data": "{{ command_data }}",
                        }
                    ],
                }
            ),
        },
        speed,
    )
    calls = []

    def register(service):
        async def capture(call):
            calls.append((service, dict(call.data)))

        hass.services.async_register("fan", service, capture)

    for service in ("turn_on", "set_percentage"):
        register(service)
    entity = VirtualFan(
        FAN_SCHEMA(
            {
                CONF_NAME: "Matter percentage fan",
                ATTR_ENTITY_ID: "fan.matter_percentage",
                ATTR_UNIQUE_ID: "matter-percentage-fan",
                CONF_INITIAL_VALUE: "off",
                CONF_SOURCE_ENTITIES: [main, speed],
                CONF_NATIVE_TEMPLATES: generated[CONF_NATIVE_VALUE_TEMPLATES],
                CONF_COMMAND_ACTIONS: _parse_command_actions(
                    generated[CONF_COMMAND_ACTIONS_JSON], "fan"
                ),
            }
        ),
        False,
    )
    entity.hass = hass
    entity._create_state(entity._config)
    entity._setup_templates()
    entity._apply_templates()
    entity.async_write_ha_state = Mock()

    await entity.async_turn_on(percentage=34)
    await entity.async_set_percentage(67)

    assert calls == [
        ("turn_on", {ATTR_ENTITY_ID: [main]}),
        ("set_percentage", {"percentage": 34, ATTR_ENTITY_ID: [speed]}),
        ("set_percentage", {"percentage": 67, ATTR_ENTITY_ID: [speed]}),
    ]


async def test_matter_fan_helper_delivers_power_preset_and_selected_speeds(hass):
    """Exercise generated actions through VirtualFan, not only Jinja rendering."""
    source = "fan.stepped"
    hass.states.async_set(
        source,
        "on",
        {"percentage": 40, "percentage_step": 20, "preset_modes": ["eco"]},
    )
    generated = _apply_matter_fan_level_helper(
        {
            CONF_PLATFORM: "fan",
            CONF_COMMAND_ACTIONS_JSON: _json_default(
                {
                    "turn_off": [
                        {
                            "action": "fan.turn_off",
                            "target": {ATTR_ENTITY_ID: source},
                        }
                    ],
                    "set_preset_mode": [
                        {
                            "action": "fan.set_preset_mode",
                            "target": {ATTR_ENTITY_ID: source},
                            "data": "{{ command_data }}",
                        }
                    ],
                }
            ),
        },
        source,
        (20, 60, 100),
    )
    calls = []

    def register(service):
        async def capture(call):
            calls.append((service, dict(call.data)))

        hass.services.async_register("fan", service, capture)

    for service in ("turn_off", "turn_on", "set_percentage", "set_preset_mode"):
        register(service)
    native_templates = {
        **generated[CONF_NATIVE_VALUE_TEMPLATES],
        "preset_modes": "{{ ['eco'] }}",
    }
    entity = VirtualFan(
        FAN_SCHEMA(
            {
                CONF_NAME: "Matter fan",
                ATTR_ENTITY_ID: "fan.matter",
                ATTR_UNIQUE_ID: "matter-fan",
                CONF_INITIAL_VALUE: "off",
                CONF_SOURCE_ENTITIES: [source],
                CONF_NATIVE_TEMPLATES: native_templates,
                CONF_COMMAND_ACTIONS: _parse_command_actions(
                    generated[CONF_COMMAND_ACTIONS_JSON], "fan"
                ),
                "modes": ["eco"],
            }
        ),
        False,
    )
    entity.hass = hass
    entity._create_state(entity._config)
    entity._setup_templates()
    entity._apply_templates()
    entity.async_write_ha_state = Mock()

    await entity.async_set_percentage(33)
    await entity.async_set_percentage(34)
    await entity.async_set_percentage(68)
    await entity.async_turn_on(percentage=67)
    await entity.async_set_preset_mode("eco")
    await entity.async_turn_off()

    assert calls == [
        ("set_percentage", {"percentage": 20, ATTR_ENTITY_ID: [source]}),
        ("set_percentage", {"percentage": 60, ATTR_ENTITY_ID: [source]}),
        ("set_percentage", {"percentage": 100, ATTR_ENTITY_ID: [source]}),
        ("turn_on", {"percentage": 60, ATTR_ENTITY_ID: [source]}),
        ("set_preset_mode", {"preset_mode": "eco", ATTR_ENTITY_ID: [source]}),
        ("turn_off", {ATTR_ENTITY_ID: [source]}),
    ]


async def test_fan_source_roles_route_each_command_to_its_selected_source(hass):
    """Combined fan roles must affect runtime services, not only the form."""
    main = "fan.miot"
    speed = "fan.xiaomi_home"
    hass.states.async_set(
        main,
        "on",
        {
            "preset_mode": "auto",
            "preset_modes": ["auto"],
            "oscillating": False,
            "current_direction": "forward",
        },
    )
    hass.states.async_set(speed, "on", {"percentage": 40})
    generated = _apply_fan_source_roles(
        {
            CONF_PLATFORM: "fan",
            CONF_COMMAND_ACTIONS_JSON: _json_default(
                {
                    "turn_on": [
                        {"action": "fan.turn_on", "target": {ATTR_ENTITY_ID: main}}
                    ],
                    "turn_off": [
                        {"action": "fan.turn_off", "target": {ATTR_ENTITY_ID: main}}
                    ],
                    "set_percentage": [
                        {
                            "action": "fan.set_percentage",
                            "target": {ATTR_ENTITY_ID: speed},
                            "data": "{{ command_data }}",
                        }
                    ],
                    "set_preset_mode": [
                        {
                            "action": "fan.set_preset_mode",
                            "target": {ATTR_ENTITY_ID: main},
                            "data": "{{ command_data }}",
                        }
                    ],
                    "oscillate": [
                        {
                            "action": "fan.oscillate",
                            "target": {ATTR_ENTITY_ID: main},
                            "data": "{{ command_data }}",
                        }
                    ],
                    "set_direction": [
                        {
                            "action": "fan.set_direction",
                            "target": {ATTR_ENTITY_ID: main},
                            "data": "{{ command_data }}",
                        }
                    ],
                }
            ),
        },
        {
            "main": main,
            "speed": speed,
            "preset": main,
            "oscillation": main,
            "direction": main,
        },
    )
    calls = []

    def register(service):
        async def capture(call):
            calls.append((service, dict(call.data)))

        hass.services.async_register("fan", service, capture)

    for service in (
        "turn_on",
        "turn_off",
        "set_percentage",
        "set_preset_mode",
        "oscillate",
        "set_direction",
    ):
        register(service)
    entity = VirtualFan(
        FAN_SCHEMA(
            {
                CONF_NAME: "Combined fan",
                ATTR_ENTITY_ID: "fan.combined",
                ATTR_UNIQUE_ID: "combined-fan",
                CONF_INITIAL_VALUE: "off",
                CONF_SOURCE_ENTITIES: [main, speed],
                CONF_NATIVE_TEMPLATES: {
                    **generated[CONF_NATIVE_VALUE_TEMPLATES],
                    "preset_modes": "{{ ['auto'] }}",
                },
                CONF_COMMAND_ACTIONS: _parse_command_actions(
                    generated[CONF_COMMAND_ACTIONS_JSON], "fan"
                ),
                "modes": ["auto"],
            }
        ),
        False,
    )
    entity.hass = hass
    entity._create_state(entity._config)
    entity._setup_templates()
    entity._apply_templates()
    entity.async_write_ha_state = Mock()

    await entity.async_turn_on()
    await entity.async_set_percentage(60)
    await entity.async_set_preset_mode("auto")
    await entity.async_oscillate(True)
    await entity.async_set_direction("reverse")
    await entity.async_turn_off()

    assert calls == [
        ("turn_on", {ATTR_ENTITY_ID: [main]}),
        ("set_percentage", {"percentage": 60, ATTR_ENTITY_ID: [speed]}),
        ("set_preset_mode", {"preset_mode": "auto", ATTR_ENTITY_ID: [main]}),
        ("oscillate", {"oscillating": True, ATTR_ENTITY_ID: [main]}),
        ("set_direction", {"direction": "reverse", ATTR_ENTITY_ID: [main]}),
        ("turn_off", {ATTR_ENTITY_ID: [main]}),
    ]


async def test_matter_turn_on_with_separate_speed_source_calls_both_sources(hass):
    """A Matter turn-on percentage must not be sent to the power-only fan."""
    main = "fan.miot"
    speed = "fan.xiaomi_home"
    hass.states.async_set(main, "off")
    hass.states.async_set(speed, "off", {"percentage": 0, "percentage_step": 20})
    role_defaults = _apply_fan_source_roles(
        {
            CONF_PLATFORM: "fan",
            CONF_COMMAND_ACTIONS_JSON: _json_default(
                {
                    "turn_on": [
                        {"action": "fan.turn_on", "target": {ATTR_ENTITY_ID: main}}
                    ],
                    "turn_off": [
                        {"action": "fan.turn_off", "target": {ATTR_ENTITY_ID: main}}
                    ],
                    "set_percentage": [
                        {
                            "action": "fan.set_percentage",
                            "target": {ATTR_ENTITY_ID: speed},
                            "data": "{{ command_data }}",
                        }
                    ],
                }
            ),
        },
        {
            "main": main,
            "speed": speed,
            "preset": "",
            "oscillation": "",
            "direction": "",
        },
    )
    generated = _apply_matter_fan_level_helper(role_defaults, speed, (20, 60, 100))
    calls = []

    def register(service):
        async def capture(call):
            calls.append((service, dict(call.data)))

        hass.services.async_register("fan", service, capture)

    register("turn_on")
    register("set_percentage")
    entity = VirtualFan(
        FAN_SCHEMA(
            {
                CONF_NAME: "Combined Matter fan",
                ATTR_ENTITY_ID: "fan.combined_matter",
                ATTR_UNIQUE_ID: "combined-matter-fan",
                CONF_INITIAL_VALUE: "off",
                CONF_SOURCE_ENTITIES: [main, speed],
                CONF_NATIVE_TEMPLATES: generated[CONF_NATIVE_VALUE_TEMPLATES],
                CONF_COMMAND_ACTIONS: _parse_command_actions(
                    generated[CONF_COMMAND_ACTIONS_JSON], "fan"
                ),
            }
        ),
        False,
    )
    entity.hass = hass
    entity._create_state(entity._config)
    entity._setup_templates()
    entity._apply_templates()
    entity.async_write_ha_state = Mock()

    await entity.async_turn_on(percentage=67)

    assert calls == [
        ("turn_on", {ATTR_ENTITY_ID: [main]}),
        ("set_percentage", {"percentage": 60, ATTR_ENTITY_ID: [speed]}),
    ]


def test_matter_fan_helper_keeps_a_stale_source_percentage_off(hass):
    """An off source must win over its last reported non-zero speed."""
    source = "fan.stepped"
    hass.states.async_set(source, "off", {"percentage": 60, "percentage_step": 20})
    generated = _apply_matter_fan_level_helper(
        _reference_entity_defaults(hass, [source]), source, (20, 60, 100)
    )
    entity = VirtualFan(
        FAN_SCHEMA(
            {
                CONF_NAME: "Matter fan",
                ATTR_ENTITY_ID: "fan.matter_off",
                ATTR_UNIQUE_ID: "matter-fan-off",
                CONF_INITIAL_VALUE: "on",
                CONF_SOURCE_ENTITIES: [source],
                CONF_NATIVE_TEMPLATES: generated[CONF_NATIVE_VALUE_TEMPLATES],
                CONF_COMMAND_ACTIONS: _parse_command_actions(
                    generated[CONF_COMMAND_ACTIONS_JSON], "fan"
                ),
            }
        ),
        False,
    )
    entity.hass = hass
    entity._create_state(entity._config)
    entity._setup_templates()
    entity._apply_templates()

    assert entity.is_on is False
    assert entity.percentage == 0


@pytest.mark.parametrize(
    ("submitted", "stored"),
    [(" 1234 ", "1234"), ("", None), (None, None)],
)
def test_alarm_code_is_saved_reopened_and_cleared(submitted, stored):
    _device, entity = _build_entity_config(
        _entity_input(
            {
                CONF_PLATFORM: "alarm_control_panel",
                ATTR_ENTITY_ID: "alarm_control_panel.house",
                CONF_INITIAL_VALUE: "disarmed",
                CONF_DOMAIN_SETTINGS: {CONF_ALARM_CODE: submitted},
            }
        )
    )
    assert entity.get(CONF_ALARM_CODE) == stored
    defaults = _entity_form_defaults("House", entity)
    assert defaults.get(CONF_ALARM_CODE) == stored


@pytest.mark.parametrize("bad", ["9" * 65, True, ["1234"]])
def test_alarm_code_rejects_invalid_values(bad):
    with pytest.raises(InvalidDomainOptions):
        _build_entity_config(
            _entity_input(
                {
                    CONF_PLATFORM: "alarm_control_panel",
                    ATTR_ENTITY_ID: "alarm_control_panel.house",
                    CONF_INITIAL_VALUE: "disarmed",
                    CONF_DOMAIN_SETTINGS: {CONF_ALARM_CODE: bad},
                }
            )
        )
